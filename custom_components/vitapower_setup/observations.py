"""Read-only single-phase observations. No Home Assistant action or Modbus access."""
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime, time, timedelta
from math import floor, isfinite, sqrt

POWER = ("power", "W", None)
FIELDS = {
    "ac_power_w": ("power", "W", "measurement"),
    "soc_pct": ("battery", "%", "measurement"),
    "soh_pct": (None, "%", "measurement"),
    "charge_room_w": POWER, "discharge_room_w": POWER, "app_charge_w": POWER,
    "reason": ("enum", None, None), "planned_w": POWER,
    "estimated_price_band": ("enum", None, None),
}
REASONS = ["missing_or_stale_measurement", "invalid_voltage", "inconsistent_measurement",
           "nonactive_current_limit", "no_current_plan", "within_limits", "plan_limited"]
BANDS = ["negative", "low", "normal", "high"]
UNITS = {"power": {"W": 1, "kW": 1000}, "percent": {"%": 1},
         "current": {"A": 1, "mA": 0.001}, "voltage": {"V": 1}}


def numeric(value):
    try:
        n = float(value)
        return n if not isinstance(value, bool) and isfinite(n) else None
    except (TypeError, ValueError, OverflowError):
        return None


def instant(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    return value.timestamp() if isinstance(value, datetime) and value.utcoffset() is not None else None


def usable(state):
    return state is not None and state.state not in ("unknown", "unavailable") and not state.attributes.get("restored")


def reading(state, kind, now, age):
    if not usable(state):
        return None
    value = numeric(state.state)
    factor = UNITS[kind].get(state.attributes.get("unit_of_measurement"))
    reported = (numeric(state.attributes["source_reported_ts"]) if "source_reported_ts" in state.attributes
                else instant(state.last_reported))
    if value is None or factor is None or reported is None or not 0 <= now - reported <= age:
        return None
    result = value * factor
    if not isfinite(result) or (kind == "percent" and not 0 <= result <= 100):
        return None
    return result


def plan_power(state, now, session, reverse=False):
    if not usable(state):
        return None
    attrs = state.attributes
    if "slots" in attrs:
        expiry = instant(attrs.get("valid_until"))
        started = instant(attrs.get("solve_started_at"))
        if (state.state != "ready" or attrs.get("valid") is not True or not session or session == "pending"
                or attrs.get("session_id") != session or started is None or expiry is None
                or not floor(now / 900) * 900 <= started <= now < expiry):
            return None
        slots = attrs.get("slots")
        if not isinstance(slots, Sequence) or isinstance(slots, str):
            return None
        for row in slots:
            if not isinstance(row, Mapping):
                continue
            begins, ends = instant(row.get("start")), instant(row.get("end"))
            if begins is not None and ends == begins + 900 and begins <= now < ends:
                return numeric(row.get("power_w"))   # Package slots always use charge-positive.
        return None
    for key in ("geldig_vanaf", "geldig_tot"):
        if key in attrs:
            bound = instant(attrs[key])
            if bound is None or (key == "geldig_vanaf" and bound > now) or (key == "geldig_tot" and bound <= now):
                return None
    value = reading(state, "power", now, 900)
    return -value if value is not None and reverse else value


def observations(states, config, now, session):
    """Signed battery input is discharge-positive, grid input is import-positive."""
    age = config.get("max_age_s", 15)
    battery = reading(states.get("battery"), "power", now, age)
    if config.get("reverse_battery") and battery is not None:
        battery = -battery
    out = {"ac_power_w": battery, "soc_pct": reading(states.get("soc"), "percent", now, 900),
           "soh_pct": reading(states.get("soh"), "percent", now, 900)}
    grid = reading(states.get("grid"), "power", now, age)
    if config.get("reverse_grid") and grid is not None:
        grid = -grid
    amps = reading(states.get("current"), "current", now, age)
    volts = reading(states.get("voltage"), "voltage", now, age)
    current_cap, charge_cap, discharge_cap = (numeric(config.get(k)) for k in ("limit_a", "charge_w", "discharge_w"))
    if (None in (grid, battery, amps, volts, current_cap, charge_cap, discharge_cap)
            or current_cap <= 0 or min(charge_cap, discharge_cap) < 0):
        return {**out, "reason": "missing_or_stale_measurement"}
    if volts <= 0:
        return {**out, "reason": "invalid_voltage"}
    apparent = abs(amps) * volts
    active = abs(grid)
    if active - apparent > volts:
        return {**out, "reason": "inconsistent_measurement"}  # Allow P1 to round down one whole ampere.
    apparent = max(active, apparent)
    phase_limit = current_cap * volts
    remaining_sq = phase_limit * phase_limit - (apparent - active) * (apparent + active)
    house = grid + battery
    if not isfinite(remaining_sq) or not isfinite(house):
        return {**out, "reason": "inconsistent_measurement"}
    target = plan_power(states.get("plan"), now, session, config.get("reverse_plan", False))
    if remaining_sq < 0:
        return {**out, "charge_room_w": 0, "discharge_room_w": 0, "app_charge_w": 0,
                "planned_w": None if target is None else 0, "reason": "nonactive_current_limit"}
    available = sqrt(remaining_sq)
    charge = floor(min(charge_cap, max(0, available - house)))
    discharge = floor(min(discharge_cap, max(0, available + house)))
    out.update(charge_room_w=charge, discharge_room_w=discharge, app_charge_w=floor(min(charge, max(0, -battery))))
    if target is None:
        return {**out, "reason": "no_current_plan"}
    bounded = int(max(-discharge, min(charge, target)))
    return {**out, "planned_w": bounded, "reason": "within_limits" if bounded == int(target) else "plan_limited"}


def estimated_bands(state, now, zone, low, high):
    """Classify whole price groups per real local day. Ambiguous ranks remain unknown."""
    if not usable(state) or not 0 <= low <= 100 - high <= 100:
        return None, []
    attrs = state.attributes
    native = "slots" not in attrs
    rows = attrs.get("forecast" if native else "slots")
    if not isinstance(rows, (list, tuple)):
        return None, []
    today = datetime.fromtimestamp(now, zone).date()
    days = [datetime.combine(today + timedelta(days=i), time.min, zone).timestamp() for i in range(3)]
    prices = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        t = instant(row.get("start_date" if native else "start"))
        end = instant(row.get("end_date" if native else "end"))
        if t is None or not days[0] <= t < days[-1] or t % 900 or end != t + 900:
            continue
        if native:
            item = row.get("price_tax_included")
            raw = item.get("amount") if isinstance(item, Mapping) else None
            if isinstance(raw, str):
                try:
                    raw = int(raw)
                except ValueError:
                    continue
            if type(raw) is not int or raw.bit_length() > 63:
                continue
            price = raw  # Compare duplicate prices and rank before converting 64-bit amounts to euros.
        else:
            price = numeric(row.get("price"))
            if price is None:
                continue
        prices[t] = price if t not in prices or prices[t] == price else None
    quarters = []
    current = None
    for start, end in zip(days, days[1:]):
        records = sorted((t, p) for t, p in prices.items() if start <= t < end and p is not None)
        total = (end - start) // 900
        bands = {}
        if len(records) == total:
            left = 0
            for price, count in sorted(Counter(p for _, p in records).items()):
                right = left + count
                if right * 100 <= low * total:
                    bands[price] = "low"
                elif left * 100 >= (100 - high) * total:
                    bands[price] = "high"
                elif low * total <= left * 100 and right * 100 <= (100 - high) * total:
                    bands[price] = "normal"
                left = right
        for t, price in records:
            if now < t + 900:
                band = "negative" if price < 0 else bands.get(price)
                quarters.append({"start": datetime.fromtimestamp(t, zone).isoformat(),
                                 "eur_kwh": price / 10_000_000 if native else price, "band": band})
                if t <= now:
                    current = band
    return current, quarters
