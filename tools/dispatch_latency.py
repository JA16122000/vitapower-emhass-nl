"""Offline analysis of one controller's dispatch_trace, in HA watts (+ charge).

Run python -IB tools/dispatch_latency.py - < trace.json. Accepts recent rows as
a JSON array, or an HA diagnostics object. No I/O with HA or the inverter.
The sensor aliases allow a partial recording, but missing phases stay unknown.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import math
from pathlib import Path
from statistics import median
import sys


PHASES = ("bus_wait_ms", "pre_read_ms", "checks_ms", "write_ms", "readback_ms")
TIMES = (*PHASES, "elapsed_ms", "wait_plus_elapsed_ms", "unallocated_ms")
ALIASES = {"at": "ack_time", "outcome": "result", "requested_w": "ack_w",
           "elapsed_ms": "total_ms", "bus_wait_ms": "wait_ms", "readback_ms": "read_ms"}
OUTCOMES = {"accepted", "released", "already_inactive", "failed", "soc_stop",
            "ev_stop", "nom_stop", "plan_stop"}
# Offline scenario based on vp_bundle_regulate's fast tick, vp_apply_control's
# renewal interval and VitaPowerController.WRITE_TIMEOUT. No lease is extended.
TICK_MS, RENEWAL_MS, WRITE_TIMEOUT_MS = 1000, 5000, 3000
HEADROOM_MS = TICK_MS + RENEWAL_MS + WRITE_TIMEOUT_MS


def _rows(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        data = payload.get("data", payload)
        if isinstance(data, dict):
            trace = data.get("dispatch_trace", data)
            if isinstance(trace, dict) and isinstance(trace.get("recent"), list):
                extra = trace.get("anomalies", [])
                if isinstance(extra, list):
                    return trace["recent"] + extra
    raise ValueError("Verwacht een lijst met metingen of een dispatch_trace.")


def _number(value):
    return type(value) in (float, int) and abs(value) < 1e15


def _parse(raw):
    if not isinstance(raw, dict):
        return None
    data = raw.get("attributes", raw)
    if not isinstance(data, dict):
        return None
    row = {key: data.get(key, data.get(alias)) for key, alias in ALIASES.items()}
    if not isinstance(row["at"], str):
        return None
    try:
        at = datetime.fromisoformat(row["at"])
        if at.tzinfo is None:
            return None
        row["at"] = at.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (ValueError, OverflowError):
        return None
    for key in (*PHASES, "elapsed_ms"):
        value = row.get(key, data.get(key))
        if value is not None and (not _number(value) or value < 0):
            return None
        row[key] = value
    elapsed, wait = row["elapsed_ms"], row["bus_wait_ms"]
    if elapsed is None:
        return None
    row["wait_plus_elapsed_ms"] = round(wait + elapsed, 3) if wait is not None else None
    # Never attribute an unobserved phase to the pre-read or the inverter.
    remainder = elapsed - sum(row[k] for k in PHASES[1:] if row[k] is not None)
    if remainder < -0.26:  # Four phases and the total rounded to 0.1 ms each.
        return None
    row["unallocated_ms"] = round(max(0, remainder), 3)
    # Single deadline includes queue + pre-read + checks; a missing phase
    # stays unknown. This is diagnostic only, never a new timeout or permit.
    before_write = [row[k] for k in PHASES[:3]]
    row["pre_write_budget_ms"] = (
        round(WRITE_TIMEOUT_MS - sum(before_write), 3)
        if all(v is not None for v in before_write) else None)

    if not isinstance(row["outcome"], str) or row["outcome"] not in OUTCOMES:
        row["outcome"] = "unknown"
    for key in ("requested_w", "previous_w"):
        value = row.get(key, data.get(key))
        row[key] = value if _number(value) else None
    for key in ("since_ack_ms", "previous_duration_s", "pre_duration_s", "post_duration_s",
                "post_w", "pre_w", "pre_target_pct", "post_target_pct"):
        row[key] = data.get(key) if _number(data.get(key)) else None
    row["post_active"] = data.get("post_active") is True
    row["wrote"] = data.get("write_attempted") is True
    row["blocked_before_write"] = data.get("write_attempted") is False
    row["kind"] = "other"
    if (row["outcome"] == "accepted" and row["requested_w"] is not None
            and row["previous_w"] is not None and data.get("write_attempted") is not False):
        if row["requested_w"] != row["previous_w"]:
            row["kind"] = "change"
        elif (data.get("same_power_target") is True and data.get("pre_active") is True
              and data.get("pre_w", row["previous_w"]) == row["previous_w"]
              and data.get("requested_target_pct") == data.get("target_pct")):
            row["kind"] = "renewal"
    return row


def _stats(values):
    values = sorted(x for x in values if x is not None)
    if not values:
        return {"n": 0, "median": None, "p95": None, "max": None}
    return {"n": len(values), "median": round(median(values), 3),
            "p95": values[math.ceil(0.95 * len(values)) - 1], "max": values[-1]}


def _register_margin(ack, renewal):
    """Conservative estimate at the pre-read, before the renewal took effect.

    The ACK interval is monotonic. Subtract the entire preceding bus operation
    as the old command could have taken effect before its ACK. Check both wall
    timestamps too, so missing events and discontinuous clocks fail closed.
    """
    duration = renewal["previous_duration_s"]
    age = renewal["since_ack_ms"]
    if (not ack or ack["outcome"] != "accepted" or not ack["post_active"]
            or type(duration) is not int or not 1 <= duration <= 21
            or duration != renewal["pre_duration_s"] or duration != ack["post_duration_s"]
            or ack["post_w"] != renewal["pre_w"] or ack["post_w"] != ack["requested_w"]
            or ack["post_w"] != renewal["requested_w"] or not ack["post_w"]
            or ack["post_target_pct"] is None or ack["post_target_pct"] != renewal["pre_target_pct"]
            or age is None or age < 0 or renewal["pre_read_ms"] is None):
        return None
    delta = datetime.fromisoformat(renewal["at"]) - datetime.fromisoformat(ack["at"])
    pre_read_delta_ms = delta.total_seconds() * 1000 - renewal["elapsed_ms"] + renewal["pre_read_ms"]
    if abs(pre_read_delta_ms - age) > 2:
        return None
    return math.floor(1000 * duration - age - ack["elapsed_ms"] - 1)


def _plan_pauses(rows):
    """Report ACK-to-ACK spans only, never infer an inverter idle duration.

    Require a vetoed renewal, a confirmed zero, and actual readback on every
    subsequent renewal through resumption. A release or break ends the chain.
    """
    spans = []
    for i, stop in enumerate(rows):
        watts = stop["previous_w"]
        if (stop["outcome"] != "plan_stop" or not stop["blocked_before_write"]
                or not watts or watts != stop["pre_w"] or watts != stop["requested_w"]):
            continue
        previous, zero, repeats = stop, None, 0
        for event in rows[i + 1:]:
            delta = datetime.fromisoformat(event["at"]) - datetime.fromisoformat(previous["at"])
            expected = 0 if zero else watts
            duration = event["previous_duration_s"]
            if (event["outcome"] != "accepted" or not event["wrote"] or not event["post_active"]
                    or event["pre_w"] != expected or event["previous_w"] != expected
                    or event["requested_w"] is None or event["requested_w"] != event["post_w"]
                    or type(duration) is not int or not 1 <= duration <= 21
                    or delta.total_seconds() >= duration):
                break
            if event["requested_w"] != 0:
                if zero and event["requested_w"] * watts > 0:
                    span = datetime.fromisoformat(event["at"]) - datetime.fromisoformat(zero["at"])
                    spans.append({"stop_at": stop["at"], "zero_ack_at": zero["at"],
                                  "resume_ack_at": event["at"], "from_w": watts,
                                  "to_w": event["requested_w"], "zero_repeats": repeats,
                                  "ack_span_ms": round(span.total_seconds() * 1000, 3)})
                break
            if zero is None:
                zero = event
            else:
                repeats += 1
            previous = event
    return spans


def _priority_review(rows):
    # control.py takes its own lock before ManagedBus.submit starts measuring.
    # A short gap identifies a pair to inspect, not queueing or recoverable time.
    pairs = []
    for i, (prev, new) in enumerate(zip(rows, rows[1:])):
        if (prev["kind"] != "renewal" or new["kind"] != "change"
                or prev["requested_w"] != new["previous_w"]
                or new["wait_plus_elapsed_ms"] is None):
            continue
        distance = datetime.fromisoformat(new["at"]) - datetime.fromisoformat(prev["at"])
        gap = distance.total_seconds() * 1000 - new["wait_plus_elapsed_ms"]
        if -1.2 <= gap <= TICK_MS:  # Driver wall clock precision is 1 ms.
            margin = _register_margin(rows[i-1] if i else None, prev)
            pairs.append({"renewal_at": prev["at"], "change_at": new["at"],
                          "renewal_elapsed_ms": prev["elapsed_ms"],
                          "approx_gap_to_next_submit_ms": round(max(0, gap), 1),
                          "old_register_margin_ms": margin,
                          "register_covers_scenario": None if margin is None else margin > HEADROOM_MS,
                          "previous_w": new["previous_w"], "requested_w": new["requested_w"]})
    return pairs


def simulate_queue(pair, snapshot):
    """Offline counterfactual at the last HA check *before* number.set_value.

    The historical register estimate is only an additional veto. Ordinary traces
    do not contain this independent snapshot. All times are remaining budgets at
    the decision, including the previous controller's _duration() before mutation.
    Never interrupt an in-flight transaction or grant any power from a snapshot.
    """
    if not isinstance(snapshot, dict) or not isinstance(pair, dict):
        return "missing_snapshot"
    if (snapshot.get("mode") not in ("Automatisch", "NOM")
            or snapshot.get("before_service") is not True
            or snapshot.get("same_session_and_intent") is not True
            or snapshot.get("healthy_and_owned") is not True
            or snapshot.get("release_or_stop_pending") is not False
            or snapshot.get("fresh_change_already_queued") is not True):
        return "no_eligible_queue"
    old, new = pair.get("previous_w"), pair.get("requested_w")
    if (type(old) is not int or type(new) is not int or not 0 < abs(new) < abs(old) <= 3680
            or type(snapshot.get("confirmed_w")) is not int or type(snapshot.get("fresh_advice_w")) is not int
            or old * new <= 0 or snapshot.get("confirmed_w") != old
            or snapshot.get("fresh_advice_w") != new):
        return "outside_reduction_scenario"
    budgets = [pair.get("old_register_margin_ms"), snapshot.get("driver_budget_ms"),
               snapshot.get("remaining_plan_and_operation_ms")]
    if not all(_number(ms) and ms > HEADROOM_MS for ms in budgets):
        return "unproven_headroom"
    # Recompute using current and permitted, then both driver permits as usual.
    # No wait for hypothetical new demand, synthetic ACK or change to retry_age.
    return "reassess_queued_reduction"


def analyze(payload, threshold_ms=1000.0):
    """Deduplicate overlapping snapshots. Discard conflicting ACK timestamps."""
    if not _number(threshold_ms) or threshold_ms <= 0:
        raise ValueError("De signaleringsgrens moet positief en eindig zijn.")
    by_at = {}
    invalid = duplicates = 0
    conflicts = set()
    for raw in _rows(payload):
        row = _parse(raw)
        if row is None:
            invalid += 1
            continue
        at = row["at"]
        if at not in by_at:
            by_at[at] = row
        elif by_at[at] == row:
            duplicates += 1
        else:
            conflicts.add(at)
    rows = [by_at[at] for at in sorted(by_at.keys() - conflicts)]
    accepted = [r for r in rows if r["outcome"] == "accepted"]
    slow = []
    for row in rows:
        total = row["wait_plus_elapsed_ms"]
        if (total if total is not None else row["elapsed_ms"]) >= threshold_ms:
            phases = [k for k in PHASES if row[k] is not None and row[k] >= threshold_ms]
            slow.append(dict(row, phases_over_threshold=phases))
    return {
        "records": len(rows), "invalid": invalid, "duplicates": duplicates,
        "conflicting_timestamps": len(conflicts),
        "outcomes": dict(Counter(r["outcome"] for r in rows)),
        "accepted_kinds": dict(Counter(r["kind"] for r in accepted)),
        "accepted_ms": {k: _stats(r[k] for r in accepted) for k in TIMES},
        "threshold_ms": threshold_ms, "slow": slow,
        "plan_pause_ack_spans": _plan_pauses(rows) if not invalid and not conflicts else [],
        "scenario_headroom_ms": HEADROOM_MS, "priority_review": _priority_review(rows),
        "scope": ("Bus wait starts after the controller lock. Elapsed excludes bus wait. "
                  "Priority review shows adjacent recorded events within one second. "
                  "Register margin is estimated at the pre-read and cannot prove HA lease, "
                  "plan validity, earlier arrival of a new intent or physical response."),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", help="JSON-bestand of - voor standaardinvoer")
    parser.add_argument("--threshold-ms", type=float, default=1000.0)
    args = parser.parse_args(argv)
    try:
        text = sys.stdin.read() if args.source == "-" else Path(args.source).read_text(encoding="utf-8-sig")
        report = analyze(json.loads(text), args.threshold_ms)
        print(json.dumps(report, allow_nan=False, sort_keys=True))
    except (OSError, ValueError, OverflowError) as err:
        parser.error(str(err))


if __name__ == "__main__":
    main()
