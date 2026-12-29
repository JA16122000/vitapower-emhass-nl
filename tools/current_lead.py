"""Compare VitaPower AC and 0x0101 reception times from one offline recording.

python -IB tools/current_lead.py - reads a chronological JSON list from stdin.
ac_at and i_at are separate epoch timestamps. Positive ac (W) and amps (A)
mean discharge. ack is the controller's signed setpoint, negative on discharge.
Rows may be objects or compact [ac_at,ac,i_at,amps,ack] arrays with a common
time origin in seconds. A missing current has both i_at and amps set to null.
The first row showing a changed ACK is only a time origin, never an ACK time.
We infer order at the midpoint of a sustained step, without interpolation.
This does not establish a physical sensor delay or justify changing control.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
from statistics import median
import sys
from typing import NamedTuple


class Reading(NamedTuple):
    t: float
    ac: float
    it: float | None
    amps: float | None
    target: float | None


def _number(x, limit):
    return type(x) in (float, int) and abs(x) <= limit


def _read(rows):
    if not isinstance(rows, list):
        raise ValueError("Verwacht een lijst van meetmomenten.")
    last_ac = last_i = -1
    for data in rows:
        if isinstance(data, list) and len(data) == 5:
            data = dict(zip(("ac_at", "ac", "i_at", "amps", "ack"), data))
        if not isinstance(data, dict):
            raise ValueError("Ongeldige meetrij.")
        t, ac = data.get("ac_at"), data.get("ac", data.get("ac_w"))
        it, amps = data.get("i_at"), data.get("amps", data.get("i_a"))
        ack = data.get("ack", data.get("ack_w"))
        if not (_number(t, 1e11) and t >= 0 and t > last_ac and _number(ac, 4500)):
            raise ValueError("Ongeldige of niet-oplopende AC-meting.")
        last_ac = t
        if it is not None or amps is not None:
            if not (_number(it, 1e11) and it >= 0 and it > last_i and abs(it-t) <= 1
                    and _number(amps, 300)):
                raise ValueError("Ongeldige of niet-oplopende stroommeting.")
            last_i = it
        if ack is not None and not _number(ack, 3680):
            raise ValueError("Ongeldige bevestiging.")
        yield Reading(t, ac, it, amps, None if ack is None else -ack)


def _bracket(before, transition, after):
    # Work in the rising direction for both charge and discharge. Widen
    # the midpoint to cover the full observed spread of both plateaus.
    low = (min(before) + min(after)) / 2
    high = (max(before) + max(after)) / 2
    if max(before) >= low or min(after) <= high:
        return None
    first = next((k for k, (_, value) in enumerate(transition) if value >= low), None)
    if not first or any(value < low for _, value in transition[first:]):
        return None
    upper = next((t for t, value in transition[first:] if value >= high), None)
    return (transition[first - 1][0], upper) if upper is not None else None


def _event(data, index):
    row, previous = data[index], data[index-1]
    start, end = previous.target, row.target
    delta, t = abs(end - start), row.t
    direction = 1 if end > start else -1
    drift = min(125, max(30, delta * .10))
    # Select both plateaus from ACKs, independently of signal arrival order.
    left, right = index - 1, index
    while left > 0:
        r = data[left-1]
        if t-r.t > 7 or r.target is None or abs(r.target-start) > drift:
            break
        left -= 1
    while right + 1 < len(data):
        r = data[right+1]
        if r.t-t > 15 or r.target is None or abs(r.target-end) > drift:
            break
        right += 1
    if t-data[left].t < 2 or data[right].t-t < 5:
        return "short_or_changing_target"
    segment = data[left:right+1]
    if any(b.t-a.t > 3 for a, b in zip(segment, segment[1:])):
        return "ac_gap"
    finish = max(t+3, data[right].t-6)
    bounds = []
    for signal in ("ac", "amps"):
        if signal == "ac":
            points = [(r.t, r.ac * direction) for r in segment]
        else:
            points = [(r.it, r.amps * direction) for r in segment if r.it is not None]
        before = [v for when, v in points if when < t]
        after = [v for when, v in points if when >= finish]
        if min(len(before), len(after)) < 2:
            return "sparse_" + signal
        if any(b[0]-a[0] > 6 for a, b in zip(points, points[1:])):
            return "gap_" + signal
        change = median(after) - median(before)
        if change < (80 if signal == "ac" else 2):
            return "weak_or_reversed_" + signal
        if any(max(side)-min(side) > .20 * change for side in (before, after)):
            return "unstable_" + signal
        if signal == "ac" and (abs(median(before)*direction-start) > drift + 15
                                or abs(median(after)*direction-end) > drift + 15):
            return "ac_off_target"
        bracket = _bracket(before, points, after)
        if bracket is None:
            return "ambiguous_" + signal
        bounds.append(bracket)
    ac, current = bounds
    # Positive differences favor current. Require a strict separation even
    # after accounting for timestamp rounding to the nearest millisecond.
    low, high = ac[0] - current[1], ac[1] - current[0]
    order = "current_first" if low > .001 else "ac_first" if high < -.001 else "overlap"
    return {"at": t, "from_w": start, "to_w": end, "order": order,
            "ac_s": [round(x-t, 4) for x in ac],
            "current_s": [round(x-t, 4) for x in current],
            "observed_delta_s": round(ac[1]-current[1], 4)}


def _hints(data):
    # Raw, exploratory coincidences only. The current may have been read just
    # after AC, and the next AC poll may be delayed. Never count these as proof.
    for a, b, c in zip(data, data[1:], data[2:]):
        if a.it is None or b.it is None or not a.it < b.t <= b.it < c.t:
            continue
        if b.t-a.t > 2 or c.t-b.t > 2 or b.it-b.t > .4:
            continue
        di, dw = b.amps-a.amps, c.ac-b.ac
        if abs(b.ac-a.ac) <= 45 and abs(di) >= 3 and abs(dw) >= 100 and di*dw > 0:
            yield {"ac_at": b.t, "ac_w": b.ac, "i_at": b.it, "amps": b.amps,
                   "change_a": round(di, 2), "next_ac_at": c.t, "next_ac_w": c.ac}


def analyze(rows):
    data = list(_read(rows))
    counts = dict(current_first=0, ac_first=0, overlap=0)
    excluded, events = Counter(), []
    for index in range(1, len(data)):
        a, b = data[index-1], data[index]
        if a.target is None or b.target is None or abs(b.target-a.target) < 100:
            continue
        result = _event(data, index)
        if isinstance(result, str):
            excluded[result] += 1
        else:
            events.append(result)
            counts[result["order"]] += 1
    return {"samples": len(data), "amp_samples": sum(r.it is not None for r in data),
            "steps": len(events) + sum(excluded.values()), "excluded": dict(excluded),
            "counts": counts, "events": events, "hints_only": list(_hints(data))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", help="JSON-bestand of - voor standaardinvoer")
    args = parser.parse_args()
    try:
        raw = sys.stdin.read() if args.input == "-" else Path(args.input).read_text(encoding="utf-8-sig")
        print(json.dumps(analyze(json.loads(raw)), separators=(",", ":"), allow_nan=False))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
