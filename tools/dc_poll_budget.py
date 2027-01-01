"""Offline Modbus/TCP traffic comparison. Run python tools/dc_poll_budget.py [diagnostics.json].

Steady-state reads only. Excludes commands, optional reads, setup, settings,
retries and transport overhead below Modbus/TCP. Onsmam 0.7.0 block sizes:
HA-Alphaess-vitapower@ab5c5a4566ebf345ada0b2bc41d84a900c98983f,
library/tests/test_read_patterns.py and custom_components/.../const.py.

An extra full battery poll two AC ticks after each complete NL round is
modelled, never sent. Arrival intervals and phase delays are not device
sample times. No assumptions about command deadlines or free bus time.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from statistics import median
import sys

WINDOW_MS = 90_000  # whole cycles of 0.9, 4.5, 2 and 5 seconds
NL_AC = (65,)
NL_SLOW = (46, 9, 2)
UPSTREAM_FULL = (48, 72, 4, 9, 2)
UPSTREAM_LIVE = (39, 2)


def _budget(groups, full_battery_gaps_ms):
    calls = words = 0
    for interval, widths in groups:
        samples, rest = divmod(WINDOW_MS, interval)
        if rest:
            raise ValueError("Incomplete cycle")
        calls += samples * len(widths)
        words += samples * sum(widths)
    # FC03: 12-byte request + 9-byte response header/function/byte count.
    return {
        "reads": calls,
        "words": words,
        "modbus_tcp_bytes": 21 * calls + 2 * words,
        "max_full_battery_gap_ms": max(full_battery_gaps_ms),
        # Uniform event phase in a perfectly periodic schedule, zero I/O time.
        "mean_wait_for_full_battery_ms": (
            sum(g*g for g in full_battery_gaps_ms) / (2 * sum(full_battery_gaps_ms))
        ),
    }


def compare():
    nl = ((900, NL_AC), (4500, NL_SLOW))
    live = ((2000, UPSTREAM_LIVE),)
    return {
        "window_ms": WINDOW_MS,
        "nl": _budget(nl, [4500]),
        "onsmam_070": _budget(((5000, UPSTREAM_FULL),) + live, [5000]),
        "nl_plus_live": _budget(nl + live, [4500]),
        "nl_plus_midcycle_battery": _budget(nl + ((4500, (46,)),), [1800, 2700]),
    }


def measured(payload):
    """Summarize successful poll calls. Elapsed time excludes waiting for the bus lock."""
    data = payload.get("data", payload)
    rows = data["recent_reads"]
    durations = []
    failed = 0
    for row in rows:
        if (row["start_register"], row["words"]) != (0x0100, 46):
            continue
        if row["ok"] is not True:
            failed += 1
            continue
        ms = row["elapsed_ms"]
        if type(ms) not in (int, float) or not math.isfinite(ms) or ms < 0:
            raise ValueError("Invalid battery read duration")
        durations.append(ms)
    return {
        "poll_rows": len(rows),
        "full_battery_ok": len(durations),
        "full_battery_failed": failed,
        "median_battery_read_ms": round(median(durations), 3) if durations else None,
        "max_battery_read_ms": max(durations, default=None),
    }


if __name__ == "__main__":
    result = compare()
    if len(sys.argv) > 1:
        result["observed"] = measured(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
    print(json.dumps(result, indent=2, allow_nan=False))
