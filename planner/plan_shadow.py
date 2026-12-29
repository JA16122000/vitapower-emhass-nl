"""A passive comparison against a completed, unmodified planner invocation.

The only output is diagnostic. One local row retains the latest manual
candidate, queue fingerprint and counters. Neither the writer nor the live
plan cache opens this database. No credentials, raw requests or household
history are stored here.
"""
from contextlib import closing
from datetime import datetime
import json
from math import isfinite
import sqlite3

if __package__:
    from .queue_shadow import observe_queue
    from .resume_shadow import assess_resume, MANUAL, MODE
else:
    from queue_shadow import observe_queue
    from resume_shadow import assess_resume, MANUAL, MODE


def _epoch(value):
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.strip())
            value = dt.timestamp() if dt.utcoffset() is not None else None
        except (ValueError, OverflowError, OSError):
            return None
    if type(value) in (int, float) and isfinite(value) and value > 0:
        return value
    return None


def _ms(seconds):
    return round(seconds * 1000)


def _direction(plan):
    watts = plan["slots"][0]["power_w"]
    return "idle" if not watts else "charge" if watts > 0 else "discharge"


def _compare(stored, state, edge, trace, now, probe, candidate):
    """Replay only the first observation for this exact return.

    A new calculation still runs as usual. Compare with its accepted row,
    never with a retained result or a failed calculation.
    """
    transition = probe.get("transition") or {}
    same = transition.get("changed") == edge
    at = _epoch(transition.get("sampled_at")) if same else None
    live = transition.get("live") if same else None
    previous = stored.get("record")
    if previous is None and not same:
        return None
    if edge is None or edge > now or edge == stored.get("handled"):
        return None
    if previous and edge < previous["context"]["bindings"][MODE]["changed"]:
        return None
    # A delayed heartbeat can still complete a missing sample after a
    # failed solve. Never wait or sleep in the planner to obtain it.
    if not candidate and now-edge < 5 and not (isinstance(live, dict) and live.get("healthy") is True):
        return None
    outcome = dict(at=edge, eligible=False, reason="no_transition_sample",
                   direction=None, fresh_direction=None, time_to_plan_ms=None, lead_ms=None)
    if candidate and _epoch(candidate["solve_started_at"]) >= edge:
        outcome.update(fresh_direction=_direction(candidate), time_to_plan_ms=_ms(now-edge))
    if not previous:
        outcome["reason"] = "no_manual_plan"
    elif at and edge <= at <= now and isinstance(live, dict):
        checked = assess_resume(previous, trace["context"], live, at)
        outcome.update(eligible=checked["eligible"], reason=checked["reason"],
                       direction=checked["direction"], sample_ms=_ms(at-edge))
        if checked["eligible"] and candidate:
            outcome["same_direction"] = outcome["fresh_direction"] == checked["direction"]
            outcome["same_watts"] = candidate["slots"][0]["power_w"] == checked["planned_w"]
            # The difference is a timing observation, not a promised saving.
            outcome["lead_ms"] = _ms(now-at)
    outcome["evidence_missing"] = outcome["reason"] in {
        "missing_or_invalid_evidence", "no_transition_sample", "no_manual_plan",
        "waiting_for_meters", "pre_transition_sample"}
    # Log the raw difference even if the new plan beat both meters.
    # These observations never count towards eligibility or potential savings.
    if previous and same and outcome["fresh_direction"] and isinstance(live, dict):
        old, origin = previous["plan"], previous["context"]["bindings"][MODE]
        if (live.get("previous_changed") == origin["changed"] and live.get("previous_mode") == origin["state"]
                and origin["changed"] <= _epoch(old["solve_started_at"]) <= _epoch(old["generated_at"])
                <= edge < _epoch(old["valid_until"]) == _epoch(candidate["valid_until"])):
            outcome["observed_w"] = [old["slots"][0]["power_w"], candidate["slots"][0]["power_w"]]
    state["handled"] = edge
    state.pop("record", None)
    return outcome


def observe(stored, trace, finished_at):
    """Advance the simulation without mutating any input or emitting a command."""
    state = dict(stored)
    context = trace.get("context") or {}
    selection = context.get("bindings", {}).get(MODE, {})
    mode = selection.get("state")
    edge = _epoch(selection.get("changed"))
    candidate = trace.get("candidate")
    probe = trace.get("probe") or {}
    totals = dict(state.get("totals", {}))
    def count(key, amount=1):
        totals[key] = totals.get(key, 0) + int(amount)

    state.update(totals=totals, version=1)
    count("runs")
    count("emhass_requests", trace["attempts"])
    count("http_429", trace["busy"])
    count("recovered_429", bool(candidate and trace["busy"]))
    count("without_new_plan", not candidate)
    comparison = None
    if context and state.get("session") != context.get("session_id"):
        for key in ("record", "handled", "queue", "last_return"):
            state.pop(key, None)
        state["session"] = context.get("session_id")
    if mode in MANUAL:
        if candidate:
            state["record"] = dict(plan=candidate, context=context)
            count("manual_plans")
        elif state.get("record", {}).get("context") != context:
            state.pop("record", None)
    elif mode == "Automatisch":
        comparison = _compare(dict(state), state, edge, trace, finished_at, probe, candidate)
        if (not comparison and candidate and edge and edge <= finished_at
                and _epoch(candidate["solve_started_at"]) >= edge):
            # A later heartbeat must never turn the next periodic solve
            # into a fictitious multi-minute wait for this first answer.
            state["handled"] = edge
        if comparison:
            state["last_return"] = comparison
            count("returns")
            count("eligible", comparison["eligible"])
            count("incomplete", comparison["evidence_missing"])
            count("blocked", not comparison["eligible"] and not comparison["evidence_missing"])
            count("different_direction", comparison.get("same_direction") is False)
            count("same_direction", comparison.get("same_direction") is True)
            if not comparison["eligible"]:
                reasons = dict(state.get("blocks", {}))
                key = comparison["reason"]
                reasons[key] = reasons.get(key, 0) + 1
                state["blocks"] = reasons
        last = state.get("last_return")
        if (last and last["at"] == edge and last["time_to_plan_ms"] is None and candidate
                and _epoch(candidate["solve_started_at"]) >= edge):
            # The first pass may have hit a persistent 429. Never count the
            # same return or the failed calculation as a second success.
            state["last_return"] = dict(last, time_to_plan_ms=_ms(finished_at-edge),
                                        fresh_direction=_direction(candidate), delayed=True)
    request = probe.get("request") or {}
    at = _epoch(request.get("requested_at"))
    started = trace["started_at"]
    reason = request.get("reason")
    if not at or not 0 <= started-at <= 5 or at <= (state.get("queue", {}).get("finished_at") or 0):
        at = None
    queue = observe_queue(state.get("queue"), reason=reason, requested_at=at,
                          started_at=started, finished_at=finished_at,
                          context=context, inputs=trace.get("inputs"), accepted=bool(candidate),
                          busy_count=trace["busy"], resumed=bool(comparison and comparison["eligible"]))
    state["queue"] = queue
    count("would_coalesce", queue["avoided"])
    count("unknown_queue", queue["action"] == "unknown")
    count("background", queue["action"] == "background")
    shown = {k: queue[k] for k in ("action", "reason", "avoided", "busy_count")}
    triggered = _epoch(request.get("triggered_at"))
    if triggered and at and 0 <= at-triggered <= 120:
        shown["queued_ms"] = _ms(at-triggered)
    view = dict(shadow=True, status="observed", at=finished_at, queue=shown,
                elapsed_ms=_ms(finished_at-started), totals=totals, blocks=state.get("blocks", {}),
                manual_plan_stored="record" in state, last_return=state.get("last_return"))
    return state, view


def report(config_path, trace, finished_at):
    """Update a bounded, separate store inside the existing process lock."""
    path = config_path.with_name("plan_schaduw.sqlite3")
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("invalid shadow store")
    with closing(sqlite3.connect(path, timeout=0)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS shadow (id INTEGER PRIMARY KEY, data TEXT)")
        row = db.execute("SELECT data FROM shadow WHERE id=1").fetchone()
        stored = json.loads(row[0]) if row else {}
        if not isinstance(stored, dict) or stored.get("version", 1) != 1:
            raise ValueError("unknown shadow format")
        updated, view = observe(stored, trace, finished_at)
        raw = json.dumps(updated, allow_nan=False, separators=(",", ":"))
        if len(raw) > 1_000_000:
            raise ValueError("oversized shadow store")
        db.execute("INSERT OR REPLACE INTO shadow VALUES (1,?)", (raw,))
        return view
