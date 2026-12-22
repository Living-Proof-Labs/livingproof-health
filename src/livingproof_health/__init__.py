# SPDX-License-Identifier: Apache-2.0
"""Robot wellness and health observation package for Living Proof Labs."""

from .adapters import (
    ENTRY_POINT_GROUP,
    AdapterLookup,
    HealthItem,
    HealthItemResult,
    HealthObservation,
    Threshold,
    available_health_adapters,
    evaluate_health,
    load_health_adapter,
    replay_health,
)
from .host_vitals import HOST_HEALTH_FILENAME, HostVitalsAdapter
from .recording import (
    BASE_POSE_SCHEMA,
    BASE_POSE_TOPIC,
    OBSERVATION_SIGNALS,
    ROBOT_OBSERVATION_SCHEMA,
    ROBOT_OBSERVATION_TOPIC,
    SIM_OBSERVATION_SCHEMA,
    SIM_OBSERVATION_TOPIC,
    UNRECORDED_HARDWARE_SIGNALS,
    BasePoseAdapter,
    RobotObservationAdapter,
    SimulationObservationAdapter,
    read_mcap,
    summarize_availability,
)
from .version import current_version

__all__ = [
    "ENTRY_POINT_GROUP",
    "HOST_HEALTH_FILENAME",
    "AdapterLookup",
    "HealthItem",
    "HealthItemResult",
    "HealthObservation",
    "HostVitalsAdapter",
    "Threshold",
    "available_health_adapters",
    "evaluate_health",
    "load_health_adapter",
    "replay_health",
    "BASE_POSE_SCHEMA",
    "BASE_POSE_TOPIC",
    "OBSERVATION_SIGNALS",
    "ROBOT_OBSERVATION_SCHEMA",
    "ROBOT_OBSERVATION_TOPIC",
    "SIM_OBSERVATION_SCHEMA",
    "SIM_OBSERVATION_TOPIC",
    "UNRECORDED_HARDWARE_SIGNALS",
    "BasePoseAdapter",
    "RobotObservationAdapter",
    "SimulationObservationAdapter",
    "current_version",
    "read_mcap",
    "summarize_availability",
]
