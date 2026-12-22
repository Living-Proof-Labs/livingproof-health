# SPDX-License-Identifier: Apache-2.0
"""Pluggable health adapters (entry-point group ``livingproof.health_adapters``).

A robot repository registers one adapter under its robot name, for example::

    [project.entry-points."livingproof.health_adapters"]
    lpl_g1 = "lpl_g1.health:G1HealthAdapter"

The loaded object is an adapter instance, an adapter class, or a zero-argument
factory returning one. An adapter declares its named health items (including
real-robot-only items) and maps one timestamped observation to items::

    adapter.declared_items() -> Sequence[HealthItem]
    adapter.evaluate(observation: HealthObservation) -> Iterable[HealthItemResult]

The same ``evaluate`` call serves live and replay evaluation: live callers pass
the newest observation, replay callers pass each recorded snapshot in time order.
Health is advisory; nothing here produces or changes a scenario or run verdict.
Missing data is never healthy: absent, stale, partial, or failed signals become
``unknown``, ``not_checked``, ``stale`` or ``partial`` items.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
import importlib.metadata
import math
from pathlib import Path

from .snapshots import Replay, snapshot, timestamp, timestamp_to_wire

ENTRY_POINT_GROUP = "livingproof.health_adapters"
HOST_VITALS_ADAPTER = "host-vitals"
ADAPTER_CONTRACT = "livingproof.health_adapters/1"

STATUSES = ("nominal", "attention", "unknown", "not_checked", "stale", "partial")
KNOWN_STATUSES = ("nominal", "attention")

# Host vitals default: verifier samples periodically; a reading older than 1 s is stale.
DEFAULT_STALE_AFTER_NS = 1_000_000_000


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


@dataclass(frozen=True)
class Threshold:
    """One nominal bound declared by the robot or scenario, never inferred.

    ``source`` records where the bound came from (for example
    ``parameters.fall_base_height``). A threshold without a source is rejected
    so an adapter cannot silently apply a default.
    """

    name: str
    value: float
    unit: str
    comparison: str
    source: str

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("threshold name must be a nonempty string")
        if not _finite(self.value):
            raise ValueError("threshold value must be a finite number")
        if not isinstance(self.unit, str) or not self.unit:
            raise ValueError("threshold unit must be a nonempty string")
        if self.comparison not in (">=", "<=", ">", "<"):
            raise ValueError("threshold comparison must be one of >=, <=, >, <")
        if not isinstance(self.source, str) or not self.source:
            raise ValueError("threshold source must name where the bound came from")

    def satisfied(self, value):
        if self.comparison == ">=":
            return value >= self.value
        if self.comparison == "<=":
            return value <= self.value
        if self.comparison == ">":
            return value > self.value
        return value < self.value

    def to_wire(self):
        return {
            "name": self.name,
            "value": self.value,
            "unit": self.unit,
            "comparison": self.comparison,
            "source": self.source,
        }


@dataclass(frozen=True)
class HealthItem:
    """Declaration of one named health item an adapter can report."""

    id: str
    description: str
    unit: str | None = None
    thresholds: tuple[Threshold, ...] = ()
    real_robot_only: bool = False
    stale_after_ns: int | None = None

    def __post_init__(self):
        if not isinstance(self.id, str) or not self.id:
            raise ValueError("health item id must be a nonempty string")
        if not isinstance(self.description, str) or not self.description:
            raise ValueError(f"health item {self.id!r} needs a description")
        if self.unit is not None and (not isinstance(self.unit, str) or not self.unit):
            raise ValueError(f"health item {self.id!r} unit must be a nonempty string or None")
        if self.stale_after_ns is not None:
            timestamp(self.stale_after_ns)
        object.__setattr__(self, "thresholds", tuple(self.thresholds))
        for bound in self.thresholds:
            if not isinstance(bound, Threshold):
                raise ValueError(f"health item {self.id!r} thresholds must be Threshold values")

    def to_wire(self):
        wire = {
            "id": self.id,
            "description": self.description,
            "unit": self.unit,
            "thresholds": [bound.to_wire() for bound in self.thresholds],
            "real_robot_only": bool(self.real_robot_only),
        }
        if self.stale_after_ns is not None:
            wire["stale_after_ns"] = timestamp_to_wire(self.stale_after_ns)
        return wire


@dataclass(frozen=True)
class HealthItemResult:
    """What an adapter reports for one declared item at one observation."""

    id: str
    status: str
    value: object = None
    observed_at_ns: int | None = None
    reason: str | None = None

    def __post_init__(self):
        if not isinstance(self.id, str) or not self.id:
            raise ValueError("health item result id must be a nonempty string")
        if self.status not in STATUSES:
            raise ValueError(f"health item status must be one of {', '.join(STATUSES)}")
        if self.observed_at_ns is not None:
            timestamp(self.observed_at_ns)


@dataclass(frozen=True)
class HealthObservation:
    """One timestamped observation, identical for live and replay evaluation.

    ``time_ns`` is the evaluation instant on the recording/live clock.
    ``snapshot`` is a ``livingproof-health/1`` snapshot (Python integer times) or
    None when no observation is available. ``observation_dir`` optionally points
    at the run's ``observation`` directory (host vitals read
    ``host-health.json`` there). ``behavior`` carries scenario context.
    ``clock`` names the clock of ``time_ns`` (for example ``mcap-log-time``) so
    adapters reading other files can tell whether timestamps are comparable.
    """

    time_ns: int
    snapshot: Mapping | None = None
    observation_dir: Path | None = None
    behavior: Mapping | None = None
    origin: str | None = None
    clock: str | None = None

    def __post_init__(self):
        timestamp(self.time_ns)
        if self.observation_dir is not None:
            object.__setattr__(self, "observation_dir", Path(self.observation_dir))


@dataclass
class AdapterLookup:
    """Result of discovering one adapter by entry-point name."""

    name: str
    adapter: object | None
    coverage: str
    reason: str | None = None
    distribution: str | None = None
    declared_items: tuple = field(default_factory=tuple)

    @property
    def found(self):
        return self.adapter is not None


def _entry_points():
    return list(importlib.metadata.entry_points(group=ENTRY_POINT_GROUP))


def available_health_adapters():
    """Sorted entry-point names registered under ``livingproof.health_adapters``."""
    return sorted({ep.name for ep in _entry_points()})


def _coerce_adapter(loaded):
    if isinstance(loaded, type):
        loaded = loaded()
    elif callable(loaded) and not hasattr(loaded, "evaluate"):
        loaded = loaded()
    if not callable(getattr(loaded, "declared_items", None)) or not callable(
        getattr(loaded, "evaluate", None)
    ):
        raise TypeError("health adapter must provide declared_items() and evaluate(observation)")
    return loaded


def _declared(adapter):
    declared = tuple(adapter.declared_items())
    seen = set()
    for item in declared:
        if not isinstance(item, HealthItem):
            raise TypeError("declared_items() must return HealthItem values")
        if item.id in seen:
            raise ValueError(f"duplicate declared health item {item.id!r}")
        seen.add(item.id)
    return declared


def load_health_adapter(name):
    """Discover an adapter by entry-point name.

    A missing, duplicate, or unloadable adapter yields ``coverage: "none"`` with
    a reason and no items. It is reported as no coverage, never as healthy.
    """
    if not isinstance(name, str) or not name:
        raise ValueError("adapter name must be a nonempty entry-point name")
    matches = [ep for ep in _entry_points() if ep.name == name]
    if not matches:
        return AdapterLookup(
            name,
            None,
            "none",
            f"No health adapter registered under {ENTRY_POINT_GROUP!r} as {name!r}; "
            "no coverage from this adapter (not healthy)",
        )
    if len(matches) > 1:
        return AdapterLookup(
            name,
            None,
            "none",
            f"{len(matches)} health adapters registered as {name!r}; ambiguous, so no coverage",
        )
    entry = matches[0]
    distribution = getattr(getattr(entry, "dist", None), "name", None)
    try:
        adapter = _coerce_adapter(entry.load())
        declared = _declared(adapter)
    except Exception as exc:  # adapter code is third-party; failure is missing coverage
        return AdapterLookup(
            name,
            None,
            "none",
            f"Health adapter {name!r} could not be loaded: {type(exc).__name__}: {exc}",
            distribution,
        )
    return AdapterLookup(name, adapter, "covered", None, distribution, declared)


def _behavior_wire(behavior):
    if behavior is None:
        return None
    if not isinstance(behavior, Mapping):
        raise ValueError("behavior context must be an object")
    return deepcopy(dict(behavior))


def _unknown(item, status, reason):
    return {"item": item, "status": status, "value": None, "observed_at_ns": None, "reason": reason}


def _normalize_result(item, result, observation):
    if result is None:
        if item.real_robot_only:
            return _unknown(
                item, "unknown", "declared real-robot-only item not reported by this observation"
            )
        return _unknown(item, "not_checked", "adapter did not report this declared item")
    status = result.status
    value = result.value
    observed = result.observed_at_ns
    reason = result.reason
    if status in KNOWN_STATUSES or status in ("stale", "partial"):
        if value is None:
            return _unknown(item, "unknown", reason or "no value reported")
        if isinstance(value, float) and not math.isfinite(value):
            return _unknown(item, "unknown", "non-finite value reported")
    if status in KNOWN_STATUSES:
        if observed is None:
            return _unknown(item, "unknown", reason or "observed-at time not reported")
        if observed > observation.time_ns:
            return _unknown(item, "unknown", "observed-at time is after the evaluation time")
        limit = item.stale_after_ns
        if limit is not None and observation.time_ns - observed > limit:
            status = "stale"
            reason = reason or f"observation older than {limit} ns"
    if status in ("unknown", "not_checked"):
        value = None
    return {
        "item": item,
        "status": status,
        "value": deepcopy(value),
        "observed_at_ns": observed,
        "reason": reason,
    }


def _item_wire(normalized, observation):
    item = normalized["item"]
    observed = normalized["observed_at_ns"]
    wire = item.to_wire()
    wire["status"] = normalized["status"]
    wire["value"] = normalized["value"]
    wire["observed_at_ns"] = timestamp_to_wire(observed) if observed is not None else None
    wire["age_ns"] = (
        timestamp_to_wire(observation.time_ns - observed)
        if observed is not None and observed <= observation.time_ns
        else None
    )
    wire["reason"] = normalized["reason"]
    return wire


def _coverage(wires):
    if not wires:
        return "none"
    known = [w for w in wires if w["status"] in KNOWN_STATUSES]
    if len(known) == len(wires):
        return "covered"
    return "partial" if known else "none"


def _evaluate_one(adapter, declared, observation):
    reported = {}
    failure = None
    try:
        results = adapter.evaluate(observation)
        for result in results if results is not None else ():
            if not isinstance(result, HealthItemResult):
                raise TypeError("evaluate() must return HealthItemResult values")
            if result.id in reported:
                raise ValueError(f"adapter reported health item {result.id!r} twice")
            reported[result.id] = result
    except Exception as exc:  # a failing adapter is missing data, not health
        reported = {}
        failure = f"adapter evaluation failed: {type(exc).__name__}: {exc}"

    declared_ids = {item.id for item in declared}
    wires = []
    for item in declared:
        if failure is not None:
            normalized = _unknown(item, "unknown", failure)
        else:
            normalized = _normalize_result(item, reported.get(item.id), observation)
        wires.append(_item_wire(normalized, observation))
    if failure is None:
        for extra_id in sorted(set(reported) - declared_ids):
            # Undeclared items are kept but cannot be interpreted without a declaration.
            result = reported[extra_id]
            observed = result.observed_at_ns
            wires.append(
                {
                    "id": extra_id,
                    "description": "Item not declared by the adapter",
                    "unit": None,
                    "thresholds": [],
                    "real_robot_only": False,
                    "status": "unknown",
                    "value": None,
                    "observed_at_ns": timestamp_to_wire(observed) if observed is not None else None,
                    "age_ns": None,
                    "reason": "adapter reported an item it did not declare",
                }
            )
    return wires


def health_snapshot(observation, adapters):
    """Evaluate named adapters on one observation and return a health/1 snapshot.

    ``adapters`` maps entry-point names to loaded adapters, ``AdapterLookup``
    results, or None to discover the name. Output snapshots stay
    ``livingproof-health/1``: each adapter's items live under
    ``items["health/<adapter>"]`` keyed by item id, and adapter coverage is
    summarized under ``health_adapters``. Existing snapshot fields are preserved.
    """
    if not isinstance(observation, HealthObservation):
        raise ValueError("observation must be a HealthObservation")
    base = observation.snapshot
    result = deepcopy(dict(base)) if isinstance(base, Mapping) else {}
    result["time_ns"] = observation.time_ns
    items = result.get("items")
    if not isinstance(items, dict):
        if "items" in result and items is not None:
            raise ValueError("items must be an object; use null values for unavailable items")
        items = {}
    result["items"] = items
    behavior = _behavior_wire(observation.behavior)
    summary = {}
    for name, loaded in adapters.items():
        if isinstance(loaded, AdapterLookup):
            lookup = loaded
        elif loaded is None:
            lookup = load_health_adapter(name)
        else:
            adapter = _coerce_adapter(loaded)
            lookup = AdapterLookup(name, adapter, "covered", None, None, _declared(adapter))
        if lookup.adapter is None:
            items[f"health/{name}"] = {}
            summary[name] = {"coverage": "none", "reason": lookup.reason, "items": {}}
            continue
        wires = _evaluate_one(lookup.adapter, lookup.declared_items, observation)
        for wire in wires:
            wire["behavior"] = deepcopy(behavior)
        items[f"health/{name}"] = {w["id"]: w for w in wires}
        summary[name] = {
            "coverage": _coverage(wires),
            "reason": None,
            "items": {w["id"]: w["status"] for w in wires},
        }
        if lookup.distribution:
            summary[name]["distribution"] = lookup.distribution
    result["health_adapters"] = {
        "contract": ADAPTER_CONTRACT,
        "advisory": True,
        "behavior": behavior,
        "origin": observation.origin,
        "adapters": summary,
    }
    return snapshot(result)


def _resolve(adapter_names, include_host_vitals):
    names = list(dict.fromkeys(adapter_names))
    if include_host_vitals and HOST_VITALS_ADAPTER not in names:
        names.append(HOST_VITALS_ADAPTER)
    return {name: load_health_adapter(name) for name in names}


def evaluate_health(observation, adapter_names=(), *, include_host_vitals=True):
    """Discover adapters by entry-point name and evaluate one observation.

    Live callers pass the newest observation; replay callers use ``replay_health``,
    which calls this same path for every recorded snapshot.
    """
    return health_snapshot(observation, _resolve(adapter_names, include_host_vitals))


def replay_health(
    replay,
    adapter_names=(),
    *,
    observation_dir=None,
    behavior=None,
    origin=None,
    include_host_vitals=True,
):
    """Evaluate adapters on every snapshot of a replay, on the same path as live."""
    lookups = _resolve(adapter_names, include_host_vitals)
    samples = []
    for sample in replay:
        observation = HealthObservation(
            time_ns=sample["time_ns"],
            snapshot=sample,
            observation_dir=observation_dir,
            behavior=behavior,
            origin=origin,
            clock=snapshot_clock(sample),
        )
        samples.append(health_snapshot(observation, lookups))
    return Replay(samples)


def snapshot_clock(sample):
    """Clock name recorded by the MCAP adapters in ``source.clock``, if any."""
    source = sample.get("source") if isinstance(sample, Mapping) else None
    clock = source.get("clock") if isinstance(source, Mapping) else None
    return clock if isinstance(clock, str) else None


def observations_from_replay(replay, *, observation_dir=None, behavior=None, origin=None):
    """Yield the HealthObservation for each replay snapshot (live uses the same type)."""
    for sample in replay:
        yield HealthObservation(
            time_ns=sample["time_ns"],
            snapshot=sample,
            observation_dir=observation_dir,
            behavior=behavior,
            origin=origin,
            clock=snapshot_clock(sample),
        )


__all__ = [
    "ADAPTER_CONTRACT",
    "ENTRY_POINT_GROUP",
    "HOST_VITALS_ADAPTER",
    "STATUSES",
    "AdapterLookup",
    "HealthItem",
    "HealthItemResult",
    "HealthObservation",
    "Threshold",
    "available_health_adapters",
    "evaluate_health",
    "health_snapshot",
    "load_health_adapter",
    "observations_from_replay",
    "snapshot_clock",
    "replay_health",
]
