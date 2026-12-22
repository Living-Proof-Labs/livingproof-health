# SPDX-License-Identifier: Apache-2.0
"""Built-in host/runtime vitals adapter (CPU, memory, disk) from host-health.json.

Reads ``<observation_dir>/host-health.json``, written by the verifier
(livingproof-verifier#163) with start, periodic and end samples. The file is::

    {
      "format": "livingproof-host-health/1",
      "clock": "mcap-log-time" | "<other named clock>",
      "samples": [
        {"time_ns": "<decimal string or int>", "phase": "start" | "periodic" | "end",
         "cpu_percent": 12.5, "memory_percent": 40.0,
         "disk_percent": 71.2, "disk_free_bytes": 123456789}
      ],
      "errors": [{"time_ns": "...", "reason": "..."}]
    }

Only ``samples`` is required; ``format``, when present, must be
``livingproof-host-health/1``. An absent ``clock`` means the recording clock
(``mcap-log-time``). Each metric is optional per sample; a missing or
non-finite metric is ``unknown``. A missing, unreadable, or malformed file yields
``unknown`` items for CPU, memory and disk. Host timestamps are matched to health
snapshots when the clocks match (or the file declares none); otherwise
the latest sample is used and the items are ``partial`` with unknown freshness.
``nominal`` here means a fresh recorded reading is present; no universal host
threshold is applied.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

from .adapters import (
    DEFAULT_STALE_AFTER_NS,
    HealthItem,
    HealthItemResult,
)
from .snapshots import timestamp_from_wire

HOST_HEALTH_FILENAME = "host-health.json"
HOST_HEALTH_FORMAT = "livingproof-host-health/1"
MAX_HOST_HEALTH_BYTES = 16 * 1024 * 1024

HOST_ITEMS = (
    HealthItem(
        "host.cpu",
        "Host CPU utilization recorded during the run",
        unit="percent",
        stale_after_ns=DEFAULT_STALE_AFTER_NS,
    ),
    HealthItem(
        "host.memory",
        "Host memory utilization recorded during the run",
        unit="percent",
        stale_after_ns=DEFAULT_STALE_AFTER_NS,
    ),
    HealthItem(
        "host.disk",
        "Host disk space used on the filesystem holding the run",
        unit="percent",
        stale_after_ns=DEFAULT_STALE_AFTER_NS,
    ),
)
_METRIC_KEYS = {
    "host.cpu": ("cpu_percent",),
    "host.memory": ("memory_percent",),
    "host.disk": ("disk_percent",),
}


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def _time(value):
    if type(value) is int and value >= 0:
        return value
    try:
        return timestamp_from_wire(value)
    except ValueError:
        return None


def host_health_path(observation_dir):
    """Resolve host-health.json from an observation directory or evidence root."""
    base = Path(observation_dir)
    if base.name == HOST_HEALTH_FILENAME:
        return base
    if (base / HOST_HEALTH_FILENAME).exists() or base.name == "observation":
        return base / HOST_HEALTH_FILENAME
    return base / "observation" / HOST_HEALTH_FILENAME


def read_host_health(path):
    """Return (document, error). Any read or validation failure returns an error string."""
    path = Path(path)
    try:
        if not path.is_file():
            return None, f"{HOST_HEALTH_FILENAME} not found"
        if path.stat().st_size > MAX_HOST_HEALTH_BYTES:
            return None, f"{HOST_HEALTH_FILENAME} exceeds {MAX_HOST_HEALTH_BYTES} bytes"
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"{HOST_HEALTH_FILENAME} unreadable: {type(exc).__name__}"
    try:
        doc = json.loads(text)
    except ValueError:
        return None, f"{HOST_HEALTH_FILENAME} is not valid JSON"
    if not isinstance(doc, dict):
        return None, f"{HOST_HEALTH_FILENAME} must be a JSON object"
    if "format" in doc and doc["format"] != HOST_HEALTH_FORMAT:
        return None, f"{HOST_HEALTH_FILENAME} format is not {HOST_HEALTH_FORMAT!r}"
    if not isinstance(doc.get("samples"), list):
        return None, f"{HOST_HEALTH_FILENAME} has no samples array"
    return doc, None


def _samples(doc):
    parsed = []
    for index, raw in enumerate(doc["samples"]):
        if not isinstance(raw, dict):
            continue
        time_ns = _time(raw.get("time_ns"))
        if time_ns is None:
            continue
        parsed.append((time_ns, index, raw))
    parsed.sort(key=lambda entry: (entry[0], entry[1]))
    return parsed


class HostVitalsAdapter:
    """Maps host vitals samples to advisory health items with freshness."""

    name = "host-vitals"

    def declared_items(self):
        return HOST_ITEMS

    def evaluate(self, observation):
        if observation.observation_dir is None:
            return self._all_unknown("no observation directory supplied for host vitals")
        doc, error = read_host_health(host_health_path(observation.observation_dir))
        if error is not None:
            return self._all_unknown(error)
        samples = _samples(doc)
        if not samples:
            reason = f"{HOST_HEALTH_FILENAME} contains no usable samples"
            errors = doc.get("errors")
            if isinstance(errors, list) and errors:
                reason += f" ({len(errors)} recorded capture error(s))"
            return self._all_unknown(reason)

        clock = doc.get("clock")
        # No declared clock means the writer used the recording clock (MCAP log time).
        aligned = clock is None or (
            isinstance(clock, str)
            and isinstance(observation.clock, str)
            and clock == observation.clock
        )
        if aligned:
            candidates = [s for s in samples if s[0] <= observation.time_ns]
            if not candidates:
                return self._all_unknown("no host vitals sample at or before this time")
            time_ns, _, sample = candidates[-1]
        else:
            # Clocks cannot be compared: use the latest recorded sample and say so.
            time_ns, _, sample = samples[-1]

        results = []
        for item in HOST_ITEMS:
            (key,) = _METRIC_KEYS[item.id]
            value = sample.get(key)
            if not _finite(value) or value < 0:
                results.append(
                    HealthItemResult(
                        item.id, "unknown", None, time_ns, f"{key} missing or invalid in sample"
                    )
                )
                continue
            if item.id == "host.disk":
                free = sample.get("disk_free_bytes")
                value = {
                    "used_percent": value,
                    "free_bytes": free if type(free) is int and free >= 0 else None,
                }
            if not aligned:
                results.append(
                    HealthItemResult(
                        item.id,
                        "partial",
                        value,
                        None,
                        "host-health clock "
                        f"{clock!r} not aligned with observation clock {observation.clock!r}; "
                        "freshness unknown",
                    )
                )
                continue
            results.append(HealthItemResult(item.id, "nominal", value, time_ns))
        return results

    @staticmethod
    def _all_unknown(reason):
        return [HealthItemResult(item.id, "unknown", None, None, reason) for item in HOST_ITEMS]
