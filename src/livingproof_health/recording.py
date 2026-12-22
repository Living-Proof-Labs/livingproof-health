# SPDX-License-Identifier: Apache-2.0
"""Explicit adapters for MCAP pose, simulator observation, and robot observation channels."""

import json
import math
from pathlib import Path
from typing import Protocol

from mcap.records import Channel, Message, Schema

from .bounds import Limits, Meter, json_payload, records, replay_json
from .snapshots import Replay, snapshot, snapshot_to_wire

BASE_POSE_TOPIC = "/base_pose"
BASE_POSE_SCHEMA = "foxglove.PoseInFrame"

SIM_OBSERVATION_TOPIC = "/sim/observation"
SIM_OBSERVATION_SCHEMA = "livingproof.SimulationObservation"

ROBOT_OBSERVATION_TOPIC = "/robot/observation"
ROBOT_OBSERVATION_SCHEMA = "livingproof.RobotObservation"

OBSERVATION_SIGNALS = (
    "base_pose",
    "joints",
    "sensors",
    "contacts",
    "actuator_targets",
)

UNRECORDED_HARDWARE_SIGNALS = (
    "torque",
    "current",
    "temperature",
    "battery",
)


class ObservationAdapter(Protocol):
    """Live or recorded producers can map one timestamped payload to a snapshot."""

    def observe(self, time_ns: int, payload: dict) -> dict: ...


def finite_number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _finite_scalar_or_vector(value):
    if finite_number(value):
        return value, True
    if isinstance(value, list) and len(value) > 0 and all(finite_number(v) for v in value):
        return list(value), True
    return None, False


def _parse_sim_base_pose(raw):
    if not isinstance(raw, dict):
        return None, "missing"
    pos = raw.get("position")
    quat = raw.get("quaternion")
    pos_ok = isinstance(pos, list) and len(pos) == 3 and all(finite_number(v) for v in pos)
    quat_ok = isinstance(quat, list) and len(quat) == 4 and all(finite_number(v) for v in quat)
    if not pos_ok and not quat_ok:
        return None, "missing"
    item = {"frame_id": "world", "unit": "m"}
    if pos_ok:
        item["position"] = {"x": pos[0], "y": pos[1], "z": pos[2]}
    if quat_ok:
        # livingproof-sim values.schema.json specifies scalar-first [w, x, y, z].
        item["orientation"] = {"w": quat[0], "x": quat[1], "y": quat[2], "z": quat[3]}
    return item, ("present" if (pos_ok and quat_ok) else "partial")


def _parse_joints(raw):
    if not isinstance(raw, dict) or not raw:
        return None, "missing"
    parsed = {}
    any_valid = False
    partial = False
    for name, entry in raw.items():
        if not isinstance(name, str) or not name:
            partial = True
            continue
        if not isinstance(entry, dict):
            parsed[name] = None
            partial = True
            continue
        pos, pos_ok = _finite_scalar_or_vector(entry.get("position"))
        vel, vel_ok = _finite_scalar_or_vector(entry.get("velocity"))
        joint = {"position": pos, "velocity": vel}
        eff_ok = True
        has_effort = "effort" in entry
        if has_effort:
            eff, eff_ok = _finite_scalar_or_vector(entry.get("effort"))
            joint["effort"] = eff
        if not pos_ok or not vel_ok or not eff_ok:
            partial = True
        if pos_ok or vel_ok or (has_effort and eff_ok):
            parsed[name] = joint
            any_valid = True
        else:
            parsed[name] = None
    if not any_valid:
        return None, "missing"
    return parsed, ("partial" if partial else "present")


def _parse_sensors(raw):
    if not isinstance(raw, dict) or not raw:
        return None, "missing"
    parsed = {}
    any_valid = False
    partial = False
    for name, reading in raw.items():
        if not isinstance(name, str) or not name:
            partial = True
            continue
        val, ok = _finite_scalar_or_vector(reading)
        if ok:
            parsed[name] = val
            any_valid = True
        else:
            parsed[name] = None
            partial = True
    if not any_valid:
        return None, "missing"
    return parsed, ("partial" if partial else "present")


def _parse_contacts(raw):
    if not isinstance(raw, list):
        return None, "missing"
    if not raw:
        # An explicit empty list records zero contacts (distinct from missing channel/field).
        return [], "present"
    parsed = []
    partial = False
    for entry in raw:
        if (
            isinstance(entry, dict)
            and isinstance(entry.get("geom_a"), str)
            and isinstance(entry.get("geom_b"), str)
            and finite_number(entry.get("depth"))
        ):
            parsed.append(
                {
                    "geom_a": entry["geom_a"],
                    "geom_b": entry["geom_b"],
                    "depth": entry["depth"],
                }
            )
        else:
            partial = True
    if not parsed:
        return None, "missing"
    return parsed, ("partial" if partial else "present")


def _parse_actuator_targets(raw):
    if not isinstance(raw, dict) or not raw:
        return None, "missing"
    parsed = {}
    any_valid = False
    partial = False
    for name, value in raw.items():
        if isinstance(name, str) and name and finite_number(value):
            parsed[name] = value
            any_valid = True
        else:
            if isinstance(name, str) and name:
                parsed[name] = None
            partial = True
    if not any_valid:
        return None, "missing"
    return parsed, ("partial" if partial else "present")


def _parse_observation_values(values):
    if not isinstance(values, dict):
        items = {key: None for key in OBSERVATION_SIGNALS}
        availability = {key: "missing" for key in OBSERVATION_SIGNALS}
        return items, availability

    parsers = {
        "base_pose": _parse_sim_base_pose,
        "joints": _parse_joints,
        "sensors": _parse_sensors,
        "contacts": _parse_contacts,
        "actuator_targets": _parse_actuator_targets,
    }
    items = {}
    availability = {}
    for key in OBSERVATION_SIGNALS:
        if key not in values:
            items[key] = None
            availability[key] = "missing"
        else:
            parsed, state = parsers[key](values[key])
            items[key] = parsed
            availability[key] = state
    return items, availability


class BasePoseAdapter:
    """Reports position in metres and orientation; never labels it upright/fallen.

    Caller selects this adapter only for a recorder whose position unit is metres.
    No robot type, limb count, or implicit frame is supplied.
    """

    def observe(self, time_ns, payload):
        if not isinstance(payload, dict):
            raise ValueError("Base pose payload must be a JSON object")
        item = None
        frame = payload.get("frame_id")
        pose = payload.get("pose")
        if isinstance(frame, str) and frame and isinstance(pose, dict):
            position = pose.get("position")
            if isinstance(position, dict) and all(
                finite_number(position.get(axis)) for axis in ("x", "y", "z")
            ):
                item = {"frame_id": frame, "unit": "m", "position": position}
                orientation = pose.get("orientation")
                if isinstance(orientation, dict) and all(
                    finite_number(orientation.get(axis)) for axis in ("x", "y", "z", "w")
                ):
                    item["orientation"] = orientation
        return snapshot({"time_ns": time_ns, "items": {"base_pose": item}})


class SimulationObservationAdapter:
    """Maps livingproof.SimulationObservation (/sim/observation) to health/1 snapshots.

    Missing or malformed signals are explicitly recorded as null with availability
    'missing' or 'partial' — never as healthy.
    """

    def observe(self, time_ns, payload):
        if not isinstance(payload, dict):
            raise ValueError("SimulationObservation payload must be a JSON object")
        items, availability = _parse_observation_values(payload.get("values"))
        obs_meta = {"kind": "simulator"}
        step = payload.get("step")
        if type(step) is int and step >= 0:
            obs_meta["step"] = step
        time_s = payload.get("time_s")
        if finite_number(time_s):
            obs_meta["time_s"] = time_s
        return snapshot(
            {
                "time_ns": time_ns,
                "items": items,
                "availability": availability,
                "observation": obs_meta,
            }
        )


class RobotObservationAdapter:
    """Maps livingproof.RobotObservation (/robot/observation) to health/1 snapshots.

    Missing or empty signals (e.g. empty actuator_targets on tick 0) are recorded
    as null with availability 'missing' or 'partial' — never as healthy.
    """

    def observe(self, time_ns, payload):
        if not isinstance(payload, dict):
            raise ValueError("RobotObservation payload must be a JSON object")
        values = payload.get("values")
        items, availability = _parse_observation_values(values)
        obs_meta = {"kind": "robot"}
        if isinstance(values, dict):
            tick = values.get("tick")
            if type(tick) is int and tick >= 0:
                obs_meta["tick"] = tick
            if type(values.get("standing")) is bool:
                obs_meta["standing"] = values["standing"]
        time_s = payload.get("time_s")
        if finite_number(time_s):
            obs_meta["time_s"] = time_s
        return snapshot(
            {
                "time_ns": time_ns,
                "items": items,
                "availability": availability,
                "observation": obs_meta,
            }
        )


_SCHEMA_DISPATCH = {
    BASE_POSE_SCHEMA: (BasePoseAdapter, "base-pose-json/1", None),
    SIM_OBSERVATION_SCHEMA: (SimulationObservationAdapter, "sim-observation-json/1", "simulator"),
    ROBOT_OBSERVATION_SCHEMA: (RobotObservationAdapter, "robot-observation-json/1", "robot"),
}

_TOPIC_REQUIRED_SCHEMA = {
    BASE_POSE_TOPIC: BASE_POSE_SCHEMA,
    SIM_OBSERVATION_TOPIC: SIM_OBSERVATION_SCHEMA,
    ROBOT_OBSERVATION_TOPIC: ROBOT_OBSERVATION_SCHEMA,
}


def _select_adapter(channel, schema, *, topic):
    if (
        schema is None
        or schema.encoding != "jsonschema"
        or channel.message_encoding != "json"
        or schema.name not in _SCHEMA_DISPATCH
    ):
        expected = _TOPIC_REQUIRED_SCHEMA.get(topic)
        if expected == BASE_POSE_SCHEMA:
            raise ValueError("Selected topic requires foxglove.PoseInFrame JSON schema/messages")
        if expected is not None:
            raise ValueError(f"Selected topic requires {expected} JSON schema/messages")
        raise ValueError(
            "Selected topic requires a supported JSON observation schema "
            f"({', '.join(_SCHEMA_DISPATCH)})"
        )
    expected = _TOPIC_REQUIRED_SCHEMA.get(topic)
    if expected is not None and schema.name != expected:
        if expected == BASE_POSE_SCHEMA:
            raise ValueError("Selected topic requires foxglove.PoseInFrame JSON schema/messages")
        raise ValueError(f"Selected topic requires {expected} JSON schema/messages")
    adapter_cls, adapter_name, origin = _SCHEMA_DISPATCH[schema.name]
    return adapter_cls(), adapter_name, origin


def summarize_availability(replay: Replay) -> dict:
    """Summarize signal availability across a Replay; absent signals are not_checked."""
    samples = list(replay)
    counts = {key: {"present": 0, "partial": 0, "missing": 0} for key in OBSERVATION_SIGNALS}
    origins = set()
    topics = set()
    for sample in samples:
        source = sample.get("source")
        if isinstance(source, dict):
            if isinstance(source.get("origin"), str):
                origins.add(source["origin"])
            elif source.get("adapter") == "base-pose-json/1":
                origins.add("base_pose")
            if isinstance(source.get("topic"), str):
                topics.add(source["topic"])
        obs = sample.get("observation")
        if isinstance(obs, dict) and isinstance(obs.get("kind"), str):
            origins.add(obs["kind"])

        avail = sample.get("availability")
        items = sample.get("items") if isinstance(sample.get("items"), dict) else {}
        for key in OBSERVATION_SIGNALS:
            if isinstance(avail, dict) and avail.get(key) in ("present", "partial", "missing"):
                counts[key][avail[key]] += 1
            elif items.get(key) is not None:
                counts[key]["present"] += 1
            else:
                counts[key]["missing"] += 1

    signals = {}
    not_checked = []
    for key in OBSERVATION_SIGNALS:
        c = counts[key]
        if not samples or (c["present"] == 0 and c["partial"] == 0):
            state = "not_checked"
            not_checked.append(key)
        elif c["missing"] == 0 and c["partial"] == 0:
            state = "present"
        else:
            state = "partial"
        signals[key] = {"status": state, **c}

    for hw_key in UNRECORDED_HARDWARE_SIGNALS:
        not_checked.append(hw_key)

    return {
        "sample_count": len(samples),
        "origins": sorted(origins),
        "topics": sorted(topics),
        "signals": signals,
        "not_checked_signals": not_checked,
    }


def read_mcap(path, *, topic=BASE_POSE_TOPIC, limits=None):
    """Bounded, CRC-checked file-order input; stable log-time output, no decimation.

    Supports:
    - /base_pose (foxglove.PoseInFrame JSON)
    - /sim/observation (livingproof.SimulationObservation JSON)
    - /robot/observation (livingproof.RobotObservation JSON)
    Pass topic=None to auto-select when the recording has exactly one supported topic.
    """
    limits = limits or Limits()
    path = Path(path)
    samples, schemas, channels = [], {}, {}
    adapters = {}
    selected_topics = set()
    meter = Meter(limits)
    with records(path, limits) as (entries, digest):
        for record in entries:
            if isinstance(record, Schema):
                if record.id in schemas and schemas[record.id] != record:
                    raise ValueError("Conflicting MCAP schema id")
                schemas[record.id] = record
            elif isinstance(record, Channel):
                if record.id in channels and channels[record.id] != record:
                    raise ValueError("Conflicting MCAP channel id")
                if record.schema_id and record.schema_id not in schemas:
                    raise ValueError("MCAP channel refers to an unknown schema")
                channels[record.id] = record
            elif isinstance(record, Message):
                channel = channels.get(record.channel_id)
                if channel is None:
                    raise ValueError("MCAP message refers to an unknown channel")
                schema = schemas.get(channel.schema_id)
                if topic is None:
                    if (
                        schema is None
                        or schema.encoding != "jsonschema"
                        or channel.message_encoding != "json"
                        or schema.name not in _SCHEMA_DISPATCH
                    ):
                        continue
                    selected_topics.add(channel.topic)
                    if len(selected_topics) > 1:
                        found = ", ".join(sorted(selected_topics))
                        raise ValueError(
                            f"Multiple supported observation topics found ({found}); "
                            "choose --topic explicitly"
                        )
                elif channel.topic != topic:
                    continue

                cache_key = (channel.id, channel.topic, schema.id if schema else None)
                if cache_key not in adapters:
                    adapters[cache_key] = _select_adapter(channel, schema, topic=topic)
                adapter, adapter_name, origin = adapters[cache_key]

                meter.add("snapshots", 1)
                sample = adapter.observe(record.log_time, json_payload(record.data, limits))
                source = {
                    "sha256": "0" * 64,
                    "topic": channel.topic,
                    "clock": "mcap-log-time",
                    "publish_time_ns": record.publish_time,
                    "sequence": record.sequence,
                    "adapter": adapter_name,
                    "evidence": "recorded-observation; hardware origin not established",
                }
                if origin is not None:
                    source["origin"] = origin
                    source["schema"] = schema.name
                sample["source"] = source
                retained = json.dumps(
                    snapshot_to_wire(sample), sort_keys=True, separators=(",", ":"), allow_nan=False
                ).encode()
                meter.add("retained_bytes", len(retained))
                samples.append(sample)
        source_hash = digest.hexdigest()
    if not samples:
        if topic == BASE_POSE_TOPIC:
            raise ValueError(
                f"No pose messages on selected topic {topic!r}; choose --topic explicitly"
            )
        if topic is None:
            raise ValueError(
                "No supported observation messages found in recording; choose --topic explicitly"
            )
        raise ValueError(
            f"No observation messages on selected topic {topic!r}; choose --topic explicitly"
        )
    for sample in samples:
        sample["source"]["sha256"] = source_hash
    replay = Replay(samples)
    # API callers get the same output guarantee as the CLI, before a result is returned.
    with replay_json(replay, limits):
        pass
    return replay
