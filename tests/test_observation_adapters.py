# SPDX-License-Identifier: Apache-2.0
"""Functional tests for /sim/observation and /robot/observation MCAP adapters."""

import json
from pathlib import Path

import pytest
from click.testing import CliRunner
from mcap.writer import CompressionType, Writer

from livingproof_health.assessment import assess_base_height
from livingproof_health.cli import health
from livingproof_health.recording import (
    BASE_POSE_SCHEMA,
    BASE_POSE_TOPIC,
    OBSERVATION_SIGNALS,
    ROBOT_OBSERVATION_SCHEMA,
    ROBOT_OBSERVATION_TOPIC,
    SIM_OBSERVATION_SCHEMA,
    SIM_OBSERVATION_TOPIC,
    UNRECORDED_HARDWARE_SIGNALS,
    RobotObservationAdapter,
    SimulationObservationAdapter,
    read_mcap,
    summarize_availability,
)
from livingproof_health.snapshots import Replay

FIXTURES = Path(__file__).parent / "fixtures"
OBS_FIXTURES = FIXTURES / "observations"

REAL_RECORDINGS = [
    ("mujoco-g1", 29),
    ("mujoco-go1", 12),
    ("mujoco-t1", 23),
    ("gazebo-g1", 29),
    ("gazebo-go1", 12),
    ("gazebo-t1", 23),
]


def _write_mcap(path: Path, records_by_channel, *, compression=CompressionType.ZSTD):
    with path.open("wb") as stream:
        writer = Writer(stream, compression=compression)
        writer.start()
        for topic, schema_name, encoding, messages in records_by_channel:
            schema_id = writer.register_schema(schema_name, "jsonschema", b'{"type":"object"}')
            channel_id = writer.register_channel(topic, encoding, schema_id)
            for time_ns, payload in messages:
                raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                writer.add_message(channel_id, time_ns, raw, time_ns)
        writer.finish()


@pytest.mark.parametrize("recording,expected_joints", REAL_RECORDINGS)
def test_real_sim_observation_recordings_produce_health_snapshots(recording, expected_joints):
    path = OBS_FIXTURES / f"{recording}-sim.mcap"
    replay = read_mcap(path, topic=SIM_OBSERVATION_TOPIC)
    auto_replay = read_mcap(path, topic=None)
    assert replay.to_json() == auto_replay.to_json()

    samples = list(replay)
    assert len(samples) == 3

    for sample in samples:
        assert sample["observation"]["kind"] == "simulator"
        assert sample["source"]["origin"] == "simulator"
        assert sample["source"]["topic"] == SIM_OBSERVATION_TOPIC
        assert sample["source"]["schema"] == SIM_OBSERVATION_SCHEMA
        assert sample["source"]["adapter"] == "sim-observation-json/1"

        items = sample["items"]
        assert set(items) == set(OBSERVATION_SIGNALS)
        assert items["base_pose"]["frame_id"] == "world"
        assert items["base_pose"]["unit"] == "m"
        assert set(items["base_pose"]["position"]) == {"x", "y", "z"}
        assert set(items["base_pose"]["orientation"]) == {"w", "x", "y", "z"}
        assert len(items["joints"]) == expected_joints
        assert len(items["sensors"]) >= 3
        assert isinstance(items["contacts"], list)
        assert items["actuator_targets"] is None

        avail = sample["availability"]
        assert avail["base_pose"] == "present"
        assert avail["joints"] == "present"
        assert avail["sensors"] == "present"
        assert avail["contacts"] == "present"
        assert avail["actuator_targets"] == "missing"

    summary = summarize_availability(replay)
    assert summary["sample_count"] == 3
    assert summary["origins"] == ["simulator"]
    assert summary["topics"] == [SIM_OBSERVATION_TOPIC]
    assert summary["signals"]["base_pose"]["status"] == "present"
    assert summary["signals"]["joints"]["status"] == "present"
    assert summary["signals"]["sensors"]["status"] == "present"
    assert summary["signals"]["contacts"]["status"] == "present"
    assert summary["signals"]["actuator_targets"]["status"] == "not_checked"
    assert "actuator_targets" in summary["not_checked_signals"]
    for hw_sig in UNRECORDED_HARDWARE_SIGNALS:
        assert hw_sig in summary["not_checked_signals"]

    # Round-trip portable JSON and verify base-height assessment works directly.
    roundtripped = Replay.from_json(replay.to_json())
    assert list(roundtripped) == samples
    verdict = assess_base_height(roundtripped, minimum_m=0.1, frame_id="world")
    assert verdict["status"] == "PASS"
    assert verdict["minimum_m"] > 0.1


@pytest.mark.parametrize("recording,expected_actuators", REAL_RECORDINGS)
def test_real_robot_observation_recordings_produce_health_snapshots(recording, expected_actuators):
    path = OBS_FIXTURES / f"{recording}-robot.mcap"
    replay = read_mcap(path, topic=ROBOT_OBSERVATION_TOPIC)
    auto_replay = read_mcap(path, topic=None)
    assert replay.to_json() == auto_replay.to_json()

    samples = list(replay)
    assert len(samples) == 3

    for sample in samples:
        assert sample["observation"]["kind"] == "robot"
        assert sample["source"]["origin"] == "robot"
        assert sample["source"]["topic"] == ROBOT_OBSERVATION_TOPIC
        assert sample["source"]["schema"] == ROBOT_OBSERVATION_SCHEMA
        assert sample["source"]["adapter"] == "robot-observation-json/1"
        assert sample["items"]["base_pose"] is None
        assert sample["items"]["joints"] is None
        assert sample["items"]["sensors"] is None
        assert sample["items"]["contacts"] is None

    # Tick 0 has empty actuator_targets ({}), flagged missing; later ticks have full targets.
    assert samples[0]["items"]["actuator_targets"] is None
    assert samples[0]["availability"]["actuator_targets"] == "missing"
    assert len(samples[1]["items"]["actuator_targets"]) == expected_actuators
    assert samples[1]["availability"]["actuator_targets"] == "present"

    summary = summarize_availability(replay)
    assert summary["origins"] == ["robot"]
    assert summary["signals"]["actuator_targets"]["status"] == "partial"
    assert summary["signals"]["actuator_targets"]["missing"] == 1
    assert summary["signals"]["actuator_targets"]["present"] == 2
    for key in ("base_pose", "joints", "sensors", "contacts"):
        assert summary["signals"][key]["status"] == "not_checked"
        assert key in summary["not_checked_signals"]
    for hw_sig in UNRECORDED_HARDWARE_SIGNALS:
        assert hw_sig in summary["not_checked_signals"]

    # Missing base_pose must never be assessed as PASS.
    verdict = assess_base_height(replay, minimum_m=0.1, frame_id="world")
    assert verdict["status"] == "INSUFFICIENT_EVIDENCE"


def test_simulation_adapter_maps_scalar_first_quaternion_and_optional_efforts():
    adapter = SimulationObservationAdapter()
    snap = adapter.observe(
        20_000_000,
        {
            "step": 1,
            "time_s": 0.02,
            "values": {
                "base_pose": {"position": [1.0, 2.0, 0.75], "quaternion": [0.9, 0.1, 0.2, 0.3]},
                "joints": {
                    "hip": {"position": 0.5, "velocity": -0.2, "effort": 12.5},
                    "ball": {"position": [1.0, 0.0, 0.0, 0.0], "velocity": [0.0, 0.1, 0.2]},
                },
                "sensors": {"gyro": [0.01, -0.02, 0.03]},
                "contacts": [],
                "actuator_targets": {"hip": 0.45},
            },
        },
    )
    assert snap["items"]["base_pose"] == {
        "frame_id": "world",
        "unit": "m",
        "position": {"x": 1.0, "y": 2.0, "z": 0.75},
        "orientation": {"w": 0.9, "x": 0.1, "y": 0.2, "z": 0.3},
    }
    assert snap["items"]["joints"]["hip"] == {"position": 0.5, "velocity": -0.2, "effort": 12.5}
    assert snap["items"]["joints"]["ball"]["position"] == [1.0, 0.0, 0.0, 0.0]
    assert snap["items"]["contacts"] == []
    assert snap["items"]["actuator_targets"] == {"hip": 0.45}
    assert all(snap["availability"][k] == "present" for k in OBSERVATION_SIGNALS)
    assert snap["observation"] == {"kind": "simulator", "step": 1, "time_s": 0.02}


def test_missing_and_partial_signals_are_flagged_never_healthy():
    sim_adapter = SimulationObservationAdapter()

    # Empty values -> every signal explicitly null and missing.
    empty_snap = sim_adapter.observe(0, {"step": 0, "time_s": 0.0, "values": {}})
    for key in OBSERVATION_SIGNALS:
        assert empty_snap["items"][key] is None
        assert empty_snap["availability"][key] == "missing"

    # Partial values: position without quaternion, joint with NaN velocity, bad sensor, bad contact.
    partial_snap = sim_adapter.observe(
        10,
        {
            "step": 1,
            "time_s": 0.01,
            "values": {
                "base_pose": {"position": [0.0, 0.0, 0.8]},
                "joints": {
                    "ok_joint": {"position": 0.1, "velocity": 0.2},
                    "bad_vel": {"position": 0.3, "velocity": float("nan")},
                },
                "sensors": {
                    "gyro": [0.0, 0.0, 0.0],
                    "bad_imu": [float("inf"), 0.0, 0.0],
                },
                "contacts": [
                    {"geom_a": "floor", "geom_b": "foot", "depth": 0.001},
                    {"geom_a": "floor", "geom_b": "knee", "depth": float("nan")},
                ],
                "actuator_targets": {"ok": 0.5, "bad": True},
            },
        },
    )
    assert partial_snap["availability"] == {
        "base_pose": "partial",
        "joints": "partial",
        "sensors": "partial",
        "contacts": "partial",
        "actuator_targets": "partial",
    }
    assert "orientation" not in partial_snap["items"]["base_pose"]
    assert partial_snap["items"]["joints"]["bad_vel"] == {"position": 0.3, "velocity": None}
    assert partial_snap["items"]["sensors"]["bad_imu"] is None
    assert len(partial_snap["items"]["contacts"]) == 1
    assert partial_snap["items"]["actuator_targets"] == {"ok": 0.5, "bad": None}

    summary = summarize_availability(Replay([empty_snap, partial_snap]))
    for key in OBSERVATION_SIGNALS:
        assert summary["signals"][key]["status"] == "partial"
        assert summary["signals"][key]["missing"] == 1
        assert summary["signals"][key]["partial"] == 1


def test_robot_adapter_preserves_tick_and_standing_metadata():
    snap = RobotObservationAdapter().observe(
        50,
        {"time_s": 0.05, "values": {"tick": 2, "standing": True, "actuator_targets": {"a": 1.0}}},
    )
    assert snap["observation"] == {"kind": "robot", "tick": 2, "standing": True, "time_s": 0.05}
    assert snap["items"]["actuator_targets"] == {"a": 1.0}
    assert snap["availability"]["actuator_targets"] == "present"


def test_multi_topic_mcap_requires_explicit_topic_and_isolates_sources(tmp_path):
    path = tmp_path / "combined.mcap"
    _write_mcap(
        path,
        [
            (
                SIM_OBSERVATION_TOPIC,
                SIM_OBSERVATION_SCHEMA,
                "json",
                [
                    (
                        0,
                        {
                            "step": 0,
                            "time_s": 0.0,
                            "values": {
                                "base_pose": {
                                    "position": [0.0, 0.0, 0.7],
                                    "quaternion": [1.0, 0.0, 0.0, 0.0],
                                }
                            },
                        },
                    )
                ],
            ),
            (
                ROBOT_OBSERVATION_TOPIC,
                ROBOT_OBSERVATION_SCHEMA,
                "json",
                [(0, {"time_s": 0.0, "values": {"tick": 1, "actuator_targets": {"j": 0.2}}})],
            ),
        ],
    )
    with pytest.raises(ValueError, match="Multiple supported observation topics"):
        read_mcap(path, topic=None)

    sim = list(read_mcap(path, topic=SIM_OBSERVATION_TOPIC))
    rob = list(read_mcap(path, topic=ROBOT_OBSERVATION_TOPIC))
    assert len(sim) == 1 and sim[0]["source"]["origin"] == "simulator"
    assert len(rob) == 1 and rob[0]["source"]["origin"] == "robot"


def test_wrong_schema_for_observation_topic_is_rejected(tmp_path):
    path = tmp_path / "wrong-schema.mcap"
    _write_mcap(
        path,
        [
            (
                SIM_OBSERVATION_TOPIC,
                ROBOT_OBSERVATION_SCHEMA,
                "json",
                [(0, {"time_s": 0.0, "values": {}})],
            )
        ],
    )
    with pytest.raises(ValueError, match=SIM_OBSERVATION_SCHEMA):
        read_mcap(path, topic=SIM_OBSERVATION_TOPIC)


def test_cli_replay_supports_sim_robot_and_auto_topics():
    runner = CliRunner()
    sim_path = OBS_FIXTURES / "mujoco-g1-sim.mcap"
    rob_path = OBS_FIXTURES / "gazebo-go1-robot.mcap"

    res_sim = runner.invoke(health, ["replay", str(sim_path), "--topic", SIM_OBSERVATION_TOPIC])
    assert res_sim.exit_code == 0, res_sim.output
    sim_replay = Replay.from_json(res_sim.output)
    assert len(list(sim_replay)) == 3

    res_auto = runner.invoke(health, ["replay", str(rob_path), "--topic", "auto"])
    assert res_auto.exit_code == 0, res_auto.output
    rob_replay = Replay.from_json(res_auto.output)
    assert list(rob_replay)[0]["source"]["origin"] == "robot"


def test_base_pose_regression_preserves_existing_snapshot_shape():
    replay = read_mcap(FIXTURES / "simulation-pose.mcap")
    samples = list(replay)
    assert samples
    first = samples[0]
    assert set(first["items"]) == {"base_pose"}
    assert "availability" not in first
    assert "observation" not in first
    assert first["source"]["topic"] == BASE_POSE_TOPIC
    assert first["source"]["adapter"] == "base-pose-json/1"
    assert "origin" not in first["source"]
    assert "schema" not in first["source"]

    summary = summarize_availability(replay)
    assert summary["origins"] == ["base_pose"]
    assert summary["signals"]["base_pose"]["status"] == "present"
    assert summary["signals"]["joints"]["status"] == "not_checked"
    assert BASE_POSE_SCHEMA == "foxglove.PoseInFrame"
