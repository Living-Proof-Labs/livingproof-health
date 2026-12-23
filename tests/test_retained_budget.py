# SPDX-License-Identifier: Apache-2.0
"""Default replay retention must hold long robot recordings such as 2701-snapshot FAIL runs."""

import json
from pathlib import Path

from mcap.stream_reader import StreamReader
from mcap.records import Message
from mcap.writer import CompressionType, Writer
import pytest

from livingproof_health.bounds import BudgetError, Limits
from livingproof_health.recording import SIM_OBSERVATION_TOPIC, read_mcap
from livingproof_health.snapshots import snapshot_to_wire

FIXTURE = Path(__file__).parent / "fixtures" / "observations" / "mujoco-g1-sim.mcap"
SNAPSHOTS = 2701
OLD_DEFAULT_RETAINED_BYTES = 8 << 20
SIM_SCHEMA = (
    b'{"type": "object", "properties": {"step": {"type": "integer", "minimum": 0}, '
    b'"time_s": {"type": "number"}, "values": {"type": "object"}}, '
    b'"required": ["step", "time_s", "values"]}'
)


def write_long_g1_recording(path, count=SNAPSHOTS):
    """Repeat a genuine G1 MuJoCo /sim/observation payload (full joints, sensors, contacts)."""
    with FIXTURE.open("rb") as stream:
        template = json.loads(
            [record for record in StreamReader(stream).records if isinstance(record, Message)][
                1
            ].data
        )
    with path.open("wb") as stream:
        writer = Writer(stream, compression=CompressionType.ZSTD)
        writer.start(library="livingproof-health-test")
        schema = writer.register_schema(
            "livingproof.SimulationObservation", "jsonschema", SIM_SCHEMA
        )
        channel = writer.register_channel(SIM_OBSERVATION_TOPIC, "json", schema)
        for index in range(count):
            payload = dict(template, step=index, time_s=index * 0.02)
            time_ns = index * 20_000_000
            writer.add_message(
                channel, time_ns, json.dumps(payload).encode(), time_ns, sequence=index
            )
        writer.finish()
    return path


def retained_bytes(replay):
    return sum(
        len(
            json.dumps(
                snapshot_to_wire(sample), sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode()
        )
        for sample in replay
    )


def test_default_retained_budget_is_64_mib():
    assert Limits().retained_bytes == 64 << 20


def test_2701_snapshot_g1_recording_exceeds_old_budget_but_replays_by_default(tmp_path):
    path = write_long_g1_recording(tmp_path / "sim-observations.mcap")

    with pytest.raises(BudgetError, match="retained_bytes exceeded \\(limit 8388608\\)"):
        read_mcap(path, topic=None, limits=Limits(retained_bytes=OLD_DEFAULT_RETAINED_BYTES))

    replay = read_mcap(path, topic=None)
    samples = list(replay)
    assert len(samples) == SNAPSHOTS
    retained = retained_bytes(replay)
    assert OLD_DEFAULT_RETAINED_BYTES < retained < Limits().retained_bytes
    # Realistic G1 simulator snapshots carry the full joint set, well above pose-only samples.
    assert retained / SNAPSHOTS > 3000
    assert "joints" in samples[0]["items"]
