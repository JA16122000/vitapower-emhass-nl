"""Read-only counterfactual at the transition from manual to automatic.

No state store, network client, plan publisher or device code is used here.
Results describe an existing row. They cannot be submitted as a plan.
"""
from datetime import datetime
from hashlib import sha256
import json
import math
import re


MODE = "input_select.vp_mode"
MANUAL = ("Laden", "Ontladen", "Stand-by", "Verkopen", "NOM")
PROFILE = re.compile(r"(plug|fixed)_(4|8|12|16)(?:@(single|L[123])-(16|20|25|32|35|40|50|63))?")
STEP = 900
WINDOW = 5
SOC_STEP = 0.4
LOAD_CHANGE_W = 500  # Same threshold as update_current_net_load in emhass_plan.


class _Rejected(Exception):
    pass


def _check(ok, reason):
    if not ok:
        raise _Rejected(reason)


def _number(value, lo=0, hi=math.inf):
    _check(type(value) in (int, float) and math.isfinite(value) and lo <= value <= hi,
           "invalid_number")
    return value


def _stamp(text):
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    _check(dt.utcoffset() is not None, "invalid_timestamp")
    return _number(dt.timestamp())


def _setting(bindings, key, low, high):
    # HA helper states are strings. Never interpret a JSON boolean as 0 or 1.
    value = bindings["input_number.vp_" + key]["state"]
    return _number(float(value) if isinstance(value, str) else value, low, high)


def _context(stored, current, live, plan, start, generated, now):
    before = stored["bindings"]
    after = current["bindings"]
    session = _stamp(stored["session_id"])
    _check(session > 0 and stored["session_id"] == current["session_id"] == plan["session_id"]
           == before["input_text.vp_plan_session"]["state"]
           == before["input_text.vp_release_session"]["state"]
           and before["input_boolean.vp_control_enabled"]["state"] == "on", "session")
    _check(stored["price_source"] == current["price_source"] == plan["price_source"]
           == before["input_select.vp_price_source"]["state"]
           and stored["price_source"] not in ("", "unknown", "unavailable", None)
           and stored["prices_updated_at"] == current["prices_updated_at"] == plan["prices_updated_at"]
           and 0 < _stamp(stored["prices_updated_at"]) <= start, "prices")
    _check(re.fullmatch("[0-9a-f]{64}", stored["config_revision"])
           and stored["config_revision"] == current["config_revision"], "configuration")
    # The single exception here is the actual, observed mode edge. Every
    # other binding, including its original change time, must still match.
    _check(before.keys() == after.keys() and all(
        after[key] == value and _number(after[key]["changed"]) <= start
        for key, value in before.items() if key != MODE), "settings_changed")
    _check(session <= _number(before["input_text.vp_release_session"]["changed"]) <= start,
           "session")
    previous = before[MODE]
    edge = _number(after[MODE]["changed"])
    _check(previous["state"] in MANUAL and previous["state"] == live["previous_mode"]
           and after[MODE]["state"] == "Automatisch"
           and session <= _number(previous["changed"]) == _number(live["previous_changed"]) <= start
           and start <= generated <= edge <= now and previous["changed"] < edge, "mode_history")
    _check(now - edge < WINDOW, "window_closed")
    return after, session, edge


def _row(plan, now):
    _check(plan["state"] == "ready" and plan["valid"] is True, "plan_invalid")
    # Verify the immutable SQLite candidate, before publication diagnostics.
    content = {key: value for key, value in plan.items() if key != "plan_revision"}
    digest = sha256(json.dumps(content, sort_keys=True, allow_nan=False).encode()).hexdigest()[:16]
    _check(plan["plan_revision"] == digest, "plan_revision")
    start, generated = _stamp(plan["solve_started_at"]), _stamp(plan["generated_at"])
    quarter = int(now // STEP) * STEP
    end = _stamp(plan["valid_until"])
    # A handover across quarters is intentionally outside this experiment.
    _check(quarter <= start <= generated <= now < end == quarter + STEP, "quarter")
    slots = plan["slots"]
    _check(isinstance(slots, list) and len(slots) >= 2, "slots")
    for index, slot in enumerate(slots):
        at = quarter + STEP * index
        _check(_stamp(slot["start"]) == at and _stamp(slot["end"]) == at + STEP, "slots")
    return slots[0], start, generated, end


def _measurements(live, now, session, edge):
    # The observer deliberately omits readings while a blocker is active.
    # Keep the specific cause instead of hiding it behind the aggregate flag.
    for key in ("warning", "paused", "ev_hold", "job_active", "override", "sale_active"):
        _check(live.get(key) is False, key)
    _check(live.get("owned") is True, "not_owned")
    _check(live.get("remote") is True, "remote_off")
    _check(not live.get("waiting_for_meters"), "waiting_for_meters")
    _check(live.get("healthy") is True, "measurement_or_limit")
    for key, age in (("grid_at", 2.5), ("ac_at", 2.5), ("soc_at", 20), ("limits_at", 16)):
        at = _number(live[key])
        _check(session <= at and 0 <= now-at <= age, "stale_" + key)
    _check(min(live["grid_at"], live["ac_at"]) >= edge, "pre_transition_sample")
    _check(abs(live["grid_at"] - live["ac_at"]) <= 2, "sample_skew")
    ac = _number(live["ac_w"], -4500, 4500)
    grid = _number(live["grid_w"], -25300, 25300)
    return ac, grid + ac, _number(live["soc_pct"], 0, 100)


def _power_limits(plan, live, config, power):
    profile = PROFILE.fullmatch(plan["installation_profile"])
    _check(profile and plan["installation_profile"] == live["profile"], "profile")
    ceiling = 800 if profile[1] == "plug" else (2000 if profile[2] == "4" else 3680)
    branch = _setting(config, "branch_limit_a", 0.1, 16)
    _setting(config, "main_limit_a", 0.6, 63)
    _setting(config, "avondbuffer_kwh", 0, 20)
    for direction, requested in (("charge", power), ("discharge", -power)):
        key = direction + "_limit_w"
        planned = _number(plan["planned_" + key], 1, 3680)
        limit = _setting(config, key, 1, 3680)
        app = _setting(config, "app_" + key, 0, 3680)
        _check(planned <= min(ceiling, limit, app or ceiling, branch*230), "profile_limits")
        _check(requested <= min(planned, _number(live[key], 0, 3680)), direction + "_limit")


def _compare(row, live, config, power, net, soc, start, end, now):
    strategy = config["input_select.vp_strategy"]["state"]
    ahead = strategy == "Vooruit plannen"
    band = row["band"]
    _check(strategy in ("Prijsbanden", "Vooruit plannen")
           and row.get("lookahead", False) is ahead and band in ("high", "middle", "low"), "strategy")
    expected_net = _number(row["load_w"]) - _number(row["pv_w"])
    # Compare with the corrected first row, not its pre-correction forecast.
    _check(abs(net-expected_net) < LOAD_CHANGE_W, "load_changed")
    begin = _number(row["soc_start_pct"], 0, 100)
    finish = _number(row["soc_end_pct"], 0, 100)
    expected_soc = begin + (finish-begin) * (now-start) / (end-start)
    _check(abs(soc-expected_soc) <= SOC_STEP + 1e-6, "soc_changed")
    floor = max(_number(config["sensor.vp_bediening"]["state"], 10, 99),
                _number(live["minimum_pct"], 0, 100))
    low = math.ceil(floor*2.5)/2.5
    high = math.floor(_number(live["maximum_pct"], 0, 100)*2.5)/2.5
    _check(low < high and low <= soc <= high and low <= finish <= high, "soc_limits")
    _check(not power or abs(power) >= 10, "below_step")
    if power < 0:
        _check(soc > low and (ahead or band == "high"), "discharge_block")
        _check(-power <= min(net, expected_net)+1, "export_risk")
    if power > 0:
        _check(soc < high and (ahead or band != "high"), "charge_block")
        if not ahead and band == "middle":
            _check(power <= -net-25, "solar_shortfall")
    return round(expected_soc, 2), round(net-expected_net, 1)


def assess_resume(record, context, live, now):
    """Assess the last validated manual record against an actual return event.

    Inputs are the original SQLite record, a new plan_context(), the observed
    manual → automatic transition with fresh measurements, and UTC seconds.
    Caller supplies *effective* directional ceilings, including inverter, BMS,
    connection and live P1 headroom. Unknown evidence must stay unknown.
    No completed job, sale offer, old limits or authorization can be replayed.
    """
    try:
        now = _number(now)
        plan = record["plan"]
        row, start, generated, end = _row(plan, now)
        bindings, session, edge = _context(record["context"], context, live, plan, start, generated, now)
        ac, net, soc = _measurements(live, now, session, edge)
        power = _number(row["power_w"], -3680, 3680)
        _check(int(power) == power, "invalid_power")
        _power_limits(plan, live, bindings, power)
        _check(not (power > 0 and ac > 45 or power < 0 and ac < -45), "direction_change")
        expected, delta = _compare(row, live, bindings, power, net, soc, start, end, now)
        return dict(shadow=True, eligible=True, reason="candidate_matches",
                    direction="charge" if power > 0 else "discharge" if power < 0 else "idle",
                    planned_w=int(power), expected_soc_pct=expected, net_delta_w=delta)
    except _Rejected as err:
        reason = str(err)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError, RecursionError):
        reason = "missing_or_invalid_evidence"
    return dict(shadow=True, eligible=False, reason=reason, direction=None, planned_w=None)
