"""Counterfactual planner queue. No scheduler, I/O or control authority.

Observe one completed, serialised planner invocation at a time. The first
successful solve is the anchor. Suppressing a redundant wake-up in this
simulation cannot refresh that anchor or extend the life of any real plan.
"""

from datetime import datetime
from hashlib import sha256
import json
from math import isfinite


_STEP = 900
_WINDOW = 5  # Seconds from the ORIGINAL start, never from a skipped wake-up.
_WAKEUPS = ("periodiek", "inhalen")
_FORCED = ("automatisch", "volgend_kwartier", "einde_huispiek", "gewijzigde_vraag",
           "reserve", "prijzen", "prijsbron", "sessie_of_instelling",
           "sturing_ingeschakeld", "handmatig")
_REQUIRED = (
    "input_text.vp_plan_session", "input_text.vp_release_session",
    "input_boolean.vp_control_enabled", "input_select.vp_mode",
    "input_select.vp_price_source", "input_select.vp_strategy",
    "input_number.vp_avondbuffer_kwh", "input_number.vp_main_limit_a",
    "input_number.vp_branch_limit_a", "input_number.vp_charge_limit_w",
    "input_number.vp_discharge_limit_w",
)


def _number(value):
    return type(value) in (int, float) and -1e20 < value < 1e20 and isfinite(value)


def _stamp(value):
    if isinstance(value, str):
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.utcoffset() is not None:
            return dt.timestamp()
    return None


def _complete(context, inputs, start):
    """A published plan alone cannot reconstruct the original solver input."""
    bindings = context["bindings"]
    if not isinstance(bindings, dict) or not all(key in bindings for key in _REQUIRED):
        return False
    for entry in bindings.values():
        if (entry["state"] in (None, "", "unknown", "unavailable")
                or not _number(entry["changed"]) or not 0 <= entry["changed"] <= start):
            return False
    if not (isinstance(context["config_revision"], str) and context["config_revision"]
            and 0 < _stamp(context["session_id"]) <= start
            and 0 < _stamp(context["prices_updated_at"]) <= start
            and context["session_id"] == bindings["input_text.vp_plan_session"]["state"]
            and context["price_source"] == bindings["input_select.vp_price_source"]["state"]
            and bindings["input_select.vp_strategy"]["state"] in ("Vooruit plannen", "Prijsbanden")):
        return False
    model, rows, soc = inputs["model"], inputs["rows"], inputs["soc"]
    if not (_number(soc) and 0 <= soc <= 100 and isinstance(rows, list) and len(rows) >= 2
            and isinstance(model["installation_profile"], str) and model["installation_profile"]
            and all(_number(model[k]) and model[k] > 0 for k in
                    ("capacity_wh", "charge_w", "discharge_w", "grid_w",
                     "charge_efficiency", "discharge_efficiency"))
            and _number(model["soc_min"]) and _number(model["soc_max"])
            and 0 <= model["soc_min"] < model["soc_max"] <= 100):
        return False
    first = int(start // _STEP) * _STEP
    return all(row["t"] == first + i * _STEP and row["band"] in ("low", "middle", "high")
               and "power_w" not in row and "modeled_seconds" not in row
               and all(_number(row[k]) for k in ("price", "sell", "load_w", "pv_w"))
               for i, row in enumerate(rows))


def observe_queue(previous, *, reason, requested_at, started_at, finished_at,
                  context, inputs, accepted, busy_count=0, resumed=False):
    """Return JSON state for the next invocation, never a live decision.

    Pass UTC epoch seconds and the validated planner context, full input rows,
    effective model and starting SOC *before* the elapsed-quarter adjustment.
    A match estimates a potentially redundant solve, not identical output or
    an avoided HTTP 429. Only action, reason, avoided and busy_count are public.
    """
    def stamp(value):
        return value if _number(value) and value > 0 else None

    old = previous if isinstance(previous, dict) else {}
    prior_end = stamp(old.get("finished_at"))
    prior_request = stamp(old.get("requested_at"))
    request, start, end = map(stamp, (requested_at, started_at, finished_at))
    busy = busy_count if type(busy_count) is int and busy_count >= 0 else None

    def result(action, why, anchor=None, key=None):
        return dict(action=action, reason=why, avoided=int(action == "coalesce"),
                    busy_count=busy, requested_at=request, started_at=start,
                    finished_at=max(prior_end or 0, end or 0) or None,
                    anchor_at=anchor, fingerprint=key)

    if None in (request, start, end) or not request <= start <= end:
        return result("unknown", "missing_timing")
    if prior_end and start < prior_end:
        return result("unknown", "overlap")
    if prior_request and request <= prior_request:
        return result("unknown", "replayed_request")
    if reason not in _WAKEUPS + _FORCED or type(accepted) is not bool or busy is None:
        return result("unknown", "missing_request")
    if not accepted or busy:
        return result("solve", "busy" if busy else "not_accepted")
    if request // _STEP != end // _STEP or end % _STEP >= _STEP - 30:
        return result("solve", "quarter_boundary")
    try:
        if not _complete(context, inputs, start):
            return result("unknown", "incomplete_inputs")
        # Hash the entire context, including change timestamps. A setting
        # changed back to the previous value still invalidates the match.
        data = json.dumps([context, inputs], sort_keys=True, allow_nan=False,
                          separators=(",", ":")).encode()
        key = sha256(data).hexdigest()
    except (KeyError, TypeError, ValueError, OverflowError, OSError, RecursionError):
        return result("unknown", "incomplete_inputs")
    bindings = context["bindings"]
    if (bindings["input_select.vp_mode"]["state"] != "Automatisch"
            or bindings["input_boolean.vp_control_enabled"]["state"] != "on"
            or bindings["input_text.vp_release_session"]["state"] != context["session_id"]):
        return result("solve", "manual_or_inactive")
    if resumed is True:
        return result("background", "resume_recheck", start, key)
    if reason in _FORCED:
        return result("solve", "required_refresh", start, key)
    anchor = stamp(old.get("anchor_at"))
    prior_start = stamp(old.get("started_at"))
    if (old.get("action") not in ("solve", "background", "coalesce")
            or not all((anchor, prior_start, prior_request, prior_end))
            or not anchor <= prior_start <= prior_end <= start
            or prior_request > prior_start or old.get("busy_count") != 0):
        return result("solve", "no_success", start, key)
    if start - anchor > _WINDOW or anchor // _STEP != start // _STEP:
        return result("solve", "window_elapsed", start, key)
    if key != old.get("fingerprint"):
        return result("solve", "inputs_changed", start, key)
    return result("coalesce", "same_inputs", anchor, key)
