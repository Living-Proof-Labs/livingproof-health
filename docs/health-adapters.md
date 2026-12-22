# Pluggable health adapters (`livingproof.health_adapters`)

Implements [issue #155](https://github.com/Living-Proof-Labs/livingproof-health/issues/155),
Phase 2 of the [Health epic](https://github.com/Living-Proof-Labs/livingproof-evaluator-health/issues/311).
Each robot repository plugs in its own named health items (for example the
[Unitree G1 adapter](https://github.com/Living-Proof-Labs/livingproof-unitree-g1/issues/267)),
and a built-in adapter reports common host/runtime vitals recorded by the
[verifier](https://github.com/Living-Proof-Labs/livingproof-verifier/issues/163).

Health stays **advisory**: adapters never produce or change a Scenario or Run
verdict, and the output carries `health_adapters.advisory: true`.
**Missing data is not healthy**: absent, stale, partial, failed or undeclared
signals are `unknown`, `not_checked`, `stale` or `partial`, never `nominal`.

## Entry-point contract

A robot package registers one adapter under its robot name:

~~~toml
[project.entry-points."livingproof.health_adapters"]
lpl_g1 = "lpl_g1.health:G1HealthAdapter"
~~~

The entry point loads an adapter instance, an adapter class (instantiated with no
arguments), or a zero-argument factory returning an adapter. An adapter provides:

~~~python
class HealthAdapter(Protocol):
    def declared_items(self) -> Sequence[HealthItem]: ...
    def evaluate(self, observation: HealthObservation) -> Iterable[HealthItemResult]: ...
~~~

- `HealthItem(id, description, unit=None, thresholds=(), real_robot_only=False, stale_after_ns=None)`
  declares one named item. `id` is the stable item identity. Each
  `Threshold(name, value, unit, comparison, source)` is a nominal bound such as
  upright / base height; `comparison` is one of `>=`, `<=`, `>`, `<`, and
  `source` names where the bound came from. A threshold without a source is rejected.
- `HealthObservation(time_ns, snapshot=None, observation_dir=None, behavior=None, origin=None, clock=None)`
  is one timestamped observation. `snapshot` is a `livingproof-health/1`
  snapshot with Python integer times (for example from `read_mcap`),
  `observation_dir` is the run evidence root or its `observation` directory,
  `behavior` is scenario context (what the robot was doing), `origin` labels
  simulator or robot data, and `clock` names the clock of `time_ns`.
- `HealthItemResult(id, status, value=None, observed_at_ns=None, reason=None)`
  reports one item. `status` is one of `nominal`, `attention`, `unknown`,
  `not_checked`, `stale`, `partial`.

The same `evaluate` call serves live and replay evaluation: a live caller
passes the newest observation; `replay_health` builds one
`HealthObservation` per recorded snapshot (`observations_from_replay`) and
uses the same `health_snapshot` path.

### Normalization rules

The framework, not the adapter, enforces missing-data honesty:

- A declared item the adapter does not report is `not_checked`, or `unknown`
  when declared `real_robot_only=True` (real-robot topics absent in sim).
- `nominal`/`attention` without a value, with a non-finite value, without
  `observed_at_ns`, or with an observed-at time after the evaluation time
  becomes `unknown`.
- `nominal`/`attention` older than the item's `stale_after_ns` becomes `stale`.
- An adapter that raises during `evaluate` yields `unknown` for all its declared items.
- An item the adapter reports but did not declare is kept as `unknown`.

## Discovery API

~~~python
from livingproof_health import load_health_adapter, available_health_adapters, evaluate_health, replay_health

available_health_adapters()        # sorted registered entry-point names
lookup = load_health_adapter("lpl_g1")
lookup.found, lookup.coverage, lookup.reason, lookup.declared_items
~~~

`load_health_adapter(name)` returns an `AdapterLookup`. A missing, duplicate,
or unloadable adapter has `found == False` and `coverage == "none"` with a
reason: no robot-specific coverage, not healthy.

`evaluate_health(observation, adapter_names=(), include_host_vitals=True)` and
`replay_health(replay, adapter_names=(), observation_dir=None, behavior=None, origin=None)`
discover each name and return `livingproof-health/1` snapshots.

## Output in `livingproof-health/1` snapshots

Existing snapshot fields and items are preserved. Each adapter adds one item
group `items["health/<adapter>"]` keyed by item id, plus a top-level
`health_adapters` summary:

~~~json
{
  "time_ns": "20000000",
  "items": {
    "base_pose": {"...": "unchanged existing item"},
    "health/lpl_g1": {
      "upright": {
        "id": "upright",
        "description": "Base upright with nominal playground base height",
        "unit": "m",
        "thresholds": [{"name": "nominal_base_height", "value": 0.73, "unit": "m", "comparison": ">=", "source": "g1.playground"}],
        "real_robot_only": false,
        "stale_after_ns": "1000000000",
        "status": "nominal",
        "value": 0.7412,
        "observed_at_ns": "20000000",
        "age_ns": "0",
        "reason": null,
        "behavior": {"scenario": "hallway"}
      },
      "battery": {"id": "battery", "status": "unknown", "value": null, "real_robot_only": true, "...": "..."}
    }
  },
  "health_adapters": {
    "contract": "livingproof.health_adapters/1",
    "advisory": true,
    "behavior": {"scenario": "hallway"},
    "origin": null,
    "adapters": {
      "lpl_g1": {"coverage": "partial", "reason": null, "items": {"upright": "nominal", "battery": "unknown"}},
      "host-vitals": {"coverage": "none", "reason": "host-health.json not found", "items": {"host.cpu": "unknown"}}
    }
  }
}
~~~

Item timestamps (`observed_at_ns`, `age_ns`, `stale_after_ns`) are canonical
decimal strings, like every other defined timestamp. Adapter coverage is
`covered` when every reported item is `nominal` or `attention`,
`partial` when some are, and `none` otherwise or when the adapter is missing.
Existing `livingproof-health/1` readers ignore the added keys; documents
produced without adapters are unchanged.

## Host/runtime vitals adapter

`host-vitals` is registered by `livingproof-health` itself and is included by
default. It reads `host-health.json` from the observation directory
(`<dir>/host-health.json`, `<dir>/observation/host-health.json`, or the file
itself). Schema, aligned with livingproof-verifier#163:

~~~json
{
  "format": "livingproof-host-health/1",
  "clock": "mcap-log-time",
  "samples": [
    {"time_ns": "0", "phase": "start", "cpu_percent": 5.0, "memory_percent": 40.0, "disk_percent": 61.0, "disk_free_bytes": 123456789},
    {"time_ns": "2000000000", "phase": "periodic", "cpu_percent": 42.0, "memory_percent": 55.0, "disk_percent": 61.0, "disk_free_bytes": 123456000},
    {"time_ns": "4000000000", "phase": "end", "cpu_percent": 9.0, "memory_percent": 41.0, "disk_percent": 61.1, "disk_free_bytes": 123455000}
  ],
  "errors": [{"time_ns": "3000000000", "reason": "metrics unavailable"}]
}
~~~

- Only `samples` is required. `format`, when present, must be
  `livingproof-host-health/1`. `time_ns` is a canonical decimal string
  (preferred, lossless in JavaScript) or a nonnegative integer.
- `clock` names the sample clock. When absent, samples are assumed to use the
  recording clock (`mcap-log-time`). Replay observations take their clock from
  `source.clock`.
- Items: `host.cpu` and `host.memory` (value in `percent`) and `host.disk`
  (value `{"used_percent": ..., "free_bytes": ...}`, unit `percent`).
- When clocks match, the latest sample at or before the observation time is used.
  A reading is `nominal` (a fresh reading is present; no universal host
  threshold is applied) until it is older than 1 s, then `stale`.
- When clocks differ or the observation clock is unknown, the latest sample is
  reported as `partial` with unknown freshness (`age_ns: null`).
- A metric missing or invalid in the chosen sample is `unknown`.
- A missing, unreadable, malformed, or empty `host-health.json`, no sample at
  or before the observation time, or no observation directory yields `unknown`
  for all three items, with a `reason`.

## Tests

`tests/test_health_adapters.py` covers discovery, missing/duplicate/unloadable
adapters, declared-but-unreported items, downgrading dishonest statuses,
adapter failures, live/replay parity on real G1 MuJoCo and Gazebo recordings,
host vitals mapping, freshness and staleness, missing/unreadable/partial host
files, clock alignment, and unchanged existing `livingproof-health/1` output.
~~~
