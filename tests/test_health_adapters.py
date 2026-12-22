# SPDX-License-Identifier: Apache-2.0
"""Functional tests for the livingproof.health_adapters contract and host vitals."""

import json
from pathlib import Path

import pytest

from livingproof_health import (
    HealthItem,
    HealthItemResult,
    HealthObservation,
    Threshold,
    available_health_adapters,
    evaluate_health,
    load_health_adapter,
    replay_health,
)
from livingproof_health.adapters import health_snapshot
from livingproof_health.recording import SIM_OBSERVATION_TOPIC, read_mcap
from livingproof_health.snapshots import Replay

FIXTURES = Path(__file__).parent / "fixtures"
OBS_FIXTURES = FIXTURES / "observations"
S = 1_000_000_000


class FakeEntryPoint:
    def __init__(self, name, loader):
        self.name = name
        self._loader = loader
        self.dist = None

    def load(self):
        return self._loader()


class G1LikeAdapter:
    """Stand-in for the G1 reference adapter (livingproof-unitree-g1#267)."""

    def declared_items(self):
        return (
            HealthItem(
                "upright",
                "Base upright with nominal playground base height",
                unit="m",
                thresholds=(Threshold("nominal_base_height", 0.73, "m", ">=", "g1.playground"),),
                stale_after_ns=S,
            ),
            HealthItem(
                "imu.orientation_pelvis", "Pelvis IMU orientation freshness", stale_after_ns=S
            ),
            HealthItem(
                "battery", "Unitree /lowstate BMS battery", unit="percent", real_robot_only=True
            ),
        )

    def evaluate(self, observation):
        snap = observation.snapshot or {}
        pose = (snap.get("items") or {}).get("base_pose")
        results = []
        if isinstance(pose, dict) and isinstance(pose.get("position"), dict):
            z = pose["position"]["z"]
            results.append(
                HealthItemResult(
                    "upright", "nominal" if z >= 0.73 else "attention", z, snap["time_ns"]
                )
            )
        return results


@pytest.fixture
def registry(monkeypatch):
    entries = []

    def install(*pairs):
        entries[:] = [FakeEntryPoint(name, loader) for name, loader in pairs]
        monkeypatch.setattr(
            "livingproof_health.adapters._entry_points",
            lambda: [*entries, *_real()],
        )

    from livingproof_health import adapters

    real = adapters._entry_points
    _real = real
    install()
    return install


def _host_file(directory, doc):
    obs = Path(directory) / "observation"
    obs.mkdir(parents=True, exist_ok=True)
    path = obs / "host-health.json"
    if isinstance(doc, (bytes, str)):
        path.write_bytes(doc if isinstance(doc, bytes) else doc.encode())
    else:
        path.write_text(json.dumps(doc))
    return path


def _host_doc(samples, **extra):
    return {"format": "livingproof-host-health/1", "samples": samples, **extra}


def _sample(time_ns, cpu=10.0, mem=50.0, disk=60.0, free=1000, phase="periodic"):
    sample = {"time_ns": str(time_ns), "phase": phase}
    if cpu is not None:
        sample["cpu_percent"] = cpu
    if mem is not None:
        sample["memory_percent"] = mem
    if disk is not None:
        sample["disk_percent"] = disk
    if free is not None:
        sample["disk_free_bytes"] = free
    return sample


# --- discovery -------------------------------------------------------------


def test_builtin_host_vitals_is_registered_entry_point():
    assert "host-vitals" in available_health_adapters()
    lookup = load_health_adapter("host-vitals")
    assert lookup.found and lookup.coverage == "covered"
    assert [item.id for item in lookup.declared_items] == ["host.cpu", "host.memory", "host.disk"]


def test_missing_adapter_is_no_coverage_not_healthy(registry):
    lookup = load_health_adapter("lpl_g1")
    assert not lookup.found
    assert lookup.coverage == "none"
    assert "not healthy" in lookup.reason

    snap = evaluate_health(HealthObservation(time_ns=0), ["lpl_g1"], include_host_vitals=False)
    summary = snap["health_adapters"]["adapters"]["lpl_g1"]
    assert summary["coverage"] == "none"
    assert summary["items"] == {}
    assert snap["items"]["health/lpl_g1"] == {}
    assert "nominal" not in json.dumps(snap)


def test_unloadable_and_duplicate_adapters_are_no_coverage(registry):
    def broken():
        raise ImportError("boom")

    registry(("broken", broken), ("dup", G1LikeAdapter), ("dup", G1LikeAdapter), ("bad", lambda: 3))
    for name in ("broken", "dup", "bad"):
        lookup = load_health_adapter(name)
        assert not lookup.found and lookup.coverage == "none", name


def test_registered_adapter_discovered_by_name(registry):
    registry(("lpl_g1", G1LikeAdapter))
    lookup = load_health_adapter("lpl_g1")
    assert lookup.found
    assert isinstance(lookup.adapter, G1LikeAdapter)


# --- item semantics --------------------------------------------------------


def test_declared_items_not_reported_are_not_checked_or_unknown(registry):
    registry(("lpl_g1", G1LikeAdapter))
    snap = evaluate_health(
        HealthObservation(time_ns=5, behavior={"scenario": "hallway", "trial": "trial-01"}),
        ["lpl_g1"],
        include_host_vitals=False,
    )
    items = snap["items"]["health/lpl_g1"]
    assert items["upright"]["status"] == "not_checked"
    assert items["imu.orientation_pelvis"]["status"] == "not_checked"
    assert items["battery"]["status"] == "unknown"
    assert items["battery"]["real_robot_only"] is True
    for item in items.values():
        assert item["value"] is None
        assert item["behavior"] == {"scenario": "hallway", "trial": "trial-01"}
    assert items["upright"]["thresholds"] == [
        {
            "name": "nominal_base_height",
            "value": 0.73,
            "unit": "m",
            "comparison": ">=",
            "source": "g1.playground",
        }
    ]
    assert items["upright"]["unit"] == "m"
    assert snap["health_adapters"]["advisory"] is True
    assert snap["health_adapters"]["adapters"]["lpl_g1"]["coverage"] == "none"


def test_known_status_without_value_or_time_or_fresh_is_downgraded():
    class Lying:
        def __init__(self, result):
            self.result = result

        def declared_items(self):
            return (HealthItem("x", "x", stale_after_ns=10),)

        def evaluate(self, observation):
            return [self.result]

    cases = [
        (HealthItemResult("x", "nominal", None, 5), "unknown"),
        (HealthItemResult("x", "nominal", 1.0, None), "unknown"),
        (HealthItemResult("x", "nominal", float("nan"), 5), "unknown"),
        (HealthItemResult("x", "nominal", 1.0, 101), "unknown"),
        (HealthItemResult("x", "nominal", 1.0, 0), "stale"),
        (HealthItemResult("x", "attention", 1.0, 100), "attention"),
    ]
    for result, expected in cases:
        snap = health_snapshot(HealthObservation(time_ns=100), {"a": Lying(result)})
        assert snap["items"]["health/a"]["x"]["status"] == expected, result


def test_failing_adapter_yields_unknown_items():
    class Explodes:
        def declared_items(self):
            return (HealthItem("x", "x"),)

        def evaluate(self, observation):
            raise RuntimeError("sensor bus down")

    snap = health_snapshot(HealthObservation(time_ns=1), {"a": Explodes()})
    item = snap["items"]["health/a"]["x"]
    assert item["status"] == "unknown"
    assert "sensor bus down" in item["reason"]


def test_threshold_requires_source():
    with pytest.raises(ValueError):
        Threshold("nominal_base_height", 0.73, "m", ">=", "")


# --- real recordings: live and replay share one path -----------------------


@pytest.mark.parametrize("recording", ["mujoco-g1", "gazebo-g1"])
def test_robot_adapter_on_real_g1_recordings_matches_live_path(registry, recording):
    registry(("lpl_g1", G1LikeAdapter))
    replay = read_mcap(OBS_FIXTURES / f"{recording}-sim.mcap", topic=SIM_OBSERVATION_TOPIC)
    out = replay_health(replay, ["lpl_g1"], behavior={"scenario": "walk"})
    samples = list(replay)
    enriched = list(out)
    assert len(enriched) == len(samples)
    for before, after in zip(samples, enriched):
        # Existing snapshot content is preserved unchanged.
        for key, value in before.items():
            if key != "items":
                assert after[key] == value
        for key, value in before["items"].items():
            assert after["items"][key] == value
        live = evaluate_health(
            HealthObservation(
                time_ns=before["time_ns"],
                snapshot=before,
                behavior={"scenario": "walk"},
                clock=before["source"]["clock"],
            ),
            ["lpl_g1"],
        )
        assert live == after
        upright = after["items"]["health/lpl_g1"]["upright"]
        assert upright["status"] in ("nominal", "attention")
        assert upright["observed_at_ns"] == str(before["time_ns"])
        assert upright["age_ns"] == "0"
        assert after["items"]["health/lpl_g1"]["battery"]["status"] == "unknown"
    # Round trips through the existing livingproof-health/1 reader.
    assert Replay.from_json(out.to_json()).to_json() == out.to_json()


# --- host vitals -----------------------------------------------------------


def _host_items(snap):
    return snap["items"]["health/host-vitals"]


def test_host_vitals_maps_samples_with_freshness(tmp_path):
    _host_file(
        tmp_path,
        _host_doc(
            [
                _sample(0, cpu=5.0, phase="start"),
                _sample(2 * S, cpu=42.0, mem=61.0, disk=70.0, free=2048),
                _sample(4 * S, cpu=9.0, phase="end"),
            ]
        ),
    )
    snap = evaluate_health(
        HealthObservation(time_ns=2 * S + S // 2, observation_dir=tmp_path, clock="mcap-log-time"),
        [],
    )
    items = _host_items(snap)
    assert items["host.cpu"]["status"] == "nominal"
    assert items["host.cpu"]["value"] == 42.0
    assert items["host.cpu"]["unit"] == "percent"
    assert items["host.cpu"]["observed_at_ns"] == str(2 * S)
    assert items["host.cpu"]["age_ns"] == str(S // 2)
    assert items["host.memory"]["value"] == 61.0
    assert items["host.disk"]["value"] == {"used_percent": 70.0, "free_bytes": 2048}
    assert snap["health_adapters"]["adapters"]["host-vitals"]["coverage"] == "covered"

    stale = evaluate_health(
        HealthObservation(time_ns=3 * S + 1, observation_dir=tmp_path, clock="mcap-log-time"), []
    )
    assert _host_items(stale)["host.cpu"]["status"] == "stale"
    assert _host_items(stale)["host.cpu"]["value"] == 42.0


def test_host_vitals_accepts_observation_directory_itself(tmp_path):
    path = _host_file(tmp_path, _host_doc([_sample(0)]))
    snap = evaluate_health(
        HealthObservation(time_ns=0, observation_dir=path.parent, clock="mcap-log-time"), []
    )
    assert _host_items(snap)["host.cpu"]["status"] == "nominal"


@pytest.mark.parametrize(
    "content",
    [
        None,
        "{not json",
        b"\xff\xfe",
        json.dumps([1, 2]),
        json.dumps({"format": "other/9", "samples": []}),
        json.dumps({"format": "livingproof-host-health/1"}),
        json.dumps({"samples": []}),
        json.dumps({"samples": [{"cpu_percent": 1.0}]}),
        json.dumps({"samples": [], "errors": [{"reason": "psutil unavailable"}]}),
    ],
)
def test_missing_or_unreadable_host_health_yields_unknown(tmp_path, content):
    if content is not None:
        _host_file(tmp_path, content)
    snap = evaluate_health(
        HealthObservation(time_ns=0, observation_dir=tmp_path, clock="mcap-log-time"), []
    )
    items = _host_items(snap)
    assert set(items) == {"host.cpu", "host.memory", "host.disk"}
    for item in items.values():
        assert item["status"] == "unknown"
        assert item["value"] is None
        assert item["reason"]
    assert snap["health_adapters"]["adapters"]["host-vitals"]["coverage"] == "none"


def test_no_observation_dir_yields_unknown_host_items():
    snap = evaluate_health(HealthObservation(time_ns=0), [])
    assert all(i["status"] == "unknown" for i in _host_items(snap).values())


def test_partial_host_sample_marks_missing_metric_unknown(tmp_path):
    _host_file(tmp_path, _host_doc([_sample(0, mem=None, disk=None)]))
    items = _host_items(
        evaluate_health(
            HealthObservation(time_ns=0, observation_dir=tmp_path, clock="mcap-log-time"), []
        )
    )
    assert items["host.cpu"]["status"] == "nominal"
    assert items["host.memory"]["status"] == "unknown"
    assert items["host.disk"]["status"] == "unknown"


def test_unaligned_host_clock_is_partial_with_unknown_freshness(tmp_path):
    _host_file(tmp_path, _host_doc([_sample(0)], clock="unix-epoch-ns"))
    items = _host_items(
        evaluate_health(
            HealthObservation(time_ns=0, observation_dir=tmp_path, clock="mcap-log-time"), []
        )
    )
    for item in items.values():
        assert item["status"] == "partial"
        assert item["age_ns"] is None


def test_replay_health_reads_host_vitals_from_evidence_root(tmp_path):
    _host_file(tmp_path, _host_doc([_sample(0)]))
    replay = read_mcap(OBS_FIXTURES / "mujoco-g1-sim.mcap", topic=SIM_OBSERVATION_TOPIC)
    out = replay_health(replay, [], observation_dir=tmp_path)
    for sample in out:
        assert "host.cpu" in _host_items(sample)
    missing = replay_health(replay, [], observation_dir=tmp_path / "nowhere")
    assert all(s["status"] == "unknown" for s in _host_items(list(missing)[0]).values())


# --- compatibility ---------------------------------------------------------


def test_existing_health1_documents_unchanged_without_adapters():
    replay = read_mcap(FIXTURES / "simulation-pose.mcap")
    text = replay.to_json()
    assert "health_adapters" not in text
    assert Replay.from_json(text).to_json() == text
