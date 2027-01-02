"""Kwartierplanning voor één AC-gekoppelde batterij. Geen actuator wordt aangeroepen."""
from __future__ import annotations

import fcntl
import json
import math
import sqlite3
import sys
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
from pathlib import Path
from statistics import mean, median
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

if __package__:
    from . import appliance_forecast
else:
    import appliance_forecast

UTC = timezone.utc
STEP = 900
ACTION = "naive-mpc-optim"
DRY_RUN_PATH = "/api/v1/dry-run/" + ACTION
BUSY_BACKOFF = (1, 2)
BUSY_WINDOW = 6

# These changes revoke an old plan even when a replacement calculation fails.
PLAN_BINDINGS = (
    "input_text.vp_plan_session", "input_text.vp_release_session",
    "input_boolean.vp_control_enabled", "input_select.vp_mode",
    "input_select.vp_price_source", "input_select.vp_strategy",
    "input_number.vp_avondbuffer_kwh", "input_number.vp_main_limit_a",
    "input_number.vp_branch_limit_a", "input_number.vp_charge_limit_w",
    "input_number.vp_discharge_limit_w",
)
# Optional planning hints from Energy Life, independent of physical controls.
APP_LIMITS = {
    "input_number.vp_app_charge_limit_w": "charge_w",
    "input_number.vp_app_discharge_limit_w": "discharge_w",
}
PLAN_ERRORS = (OSError, ValueError, KeyError, TypeError, IndexError,
               AttributeError, OverflowError, sqlite3.Error)

# Nominal capacity (Wh) and maximum local setpoint (W) for a confirmed single-phase tower.
INSTALLATION_PROFILES = {
    "plug_4": (4000, 800), "plug_8": (8000, 800),
    "plug_12": (12000, 800), "plug_16": (16000, 800),
    "fixed_4": (4000, 2000), "fixed_8": (8000, 3680),
    "fixed_12": (12000, 3680), "fixed_16": (16000, 3680),
}

FUSE_RATINGS = (16, 20, 25, 32, 35, 40, 50, 63)
INSTALLATION_PROFILES.update({
    f"{base}@{phase}-{amps}": spec
    for base, spec in INSTALLATION_PROFILES.items()
    for phase in ("single", "L1", "L2", "L3") for amps in FUSE_RATINGS
})



class PlanError(ValueError):
    pass


class MissingState(PlanError):
    """A state endpoint returned 404, e.g. before the new helpers are installed."""


class DryRunBusy(PlanError):
    """Only the side-effect-free EMHASS solve may be retried."""

    def __init__(self, retry_after):
        super().__init__(f"EMHASS: HTTP 429 bij {DRY_RUN_PATH}")
        if retry_after is None:
            self.delay = 0
            return
        value = retry_after.strip()
        if value.isascii() and value.isdigit():
            self.delay = float(value)
            return
        try:
            until = parsedate_to_datetime(value)
            self.delay = (until - datetime.now(UTC)).total_seconds()
        except (ValueError, OverflowError, TypeError):
            self.delay = math.inf  # Never guess an earlier time for a malformed header.


def number(value, label, lo=-math.inf, hi=math.inf):
    try:
        result = float(value)
    except (ValueError, TypeError):
        raise PlanError(f"{label}: getal ontbreekt") from None
    if isinstance(value, bool) or not math.isfinite(result) or not lo <= result <= hi:
        raise PlanError(f"{label}: ongeldige waarde")
    return result


def timestamp(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise PlanError("Ongeldig tijdstip") from None
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise PlanError("Tijdstip zonder tijdzone")
    return value.timestamp()


def stamp(value):
    seconds = timestamp(value)
    if seconds % 1:
        raise PlanError("Kwartier met fractie van een seconde")
    return int(seconds)


def iso(seconds):
    return datetime.fromtimestamp(seconds, UTC).isoformat()


def midnight(day: date, tz):
    return stamp(datetime.combine(day, time.min, tzinfo=tz))


class Client:
    def __init__(self, url, token, label):
        self.url, self.token, self.label = url.rstrip("/"), token, label

    def request(self, path, data=None, timeout=10):
        req = Request(self.url + path, headers={"Content-Type": "application/json"},
                      data=json.dumps(data, allow_nan=False).encode() if data is not None else None)
        req.add_unredirected_header("Authorization", f"Bearer {self.token}")
        try:
            with urlopen(req, timeout=timeout) as response:
                return json.load(response)
        except HTTPError as exc:
            if (exc.code == 429 and self.label == "EMHASS"
                    and path == DRY_RUN_PATH and data is not None):
                raise DryRunBusy((exc.headers or {}).get("Retry-After")) from None
            if exc.code == 404 and path.startswith("/api/states/"):
                raise MissingState(f"{self.label}: HTTP 404 bij {path}") from None
            raise PlanError(f"{self.label}: HTTP {exc.code} bij {path.split('?')[0]}") from None
        except (URLError, TimeoutError, OSError, ValueError):
            raise PlanError(f"{self.label}: geen geldig antwoord") from None

    def state(self, entity):
        return self.request("/api/states/" + quote(entity, safe=""))

    def service(self, service, params):
        result = self.request("/api/services/" + service + "?return_response", params)
        return result["service_response"]


def ranked_slots(slots, start, tz, interval_minutes=15):
    """Alleen volledige lokale dagen; gelijke tarieven zijn op tijd geordend."""
    if interval_minutes not in (15, 60):
        raise PlanError("Onbekende afrekenperiode")
    quarters = interval_minutes // 15
    start_day = datetime.fromtimestamp(start, tz).date()
    by_time = {}
    for row in slots:
        t = stamp(row["start"])
        if stamp(row["end"]) != t + STEP or t % STEP or t in by_time:
            raise PlanError("Dubbel of ongeldig prijskwartier")
        by_time[t] = number(row["price"], "Inkooptarief")
    result = []
    for offset in (0, 1):
        day = start_day + timedelta(days=offset)
        times = list(range(midnight(day, tz), midnight(day + timedelta(days=1), tz), STEP))
        if any(t not in by_time for t in times):
            break
        periods = times[::quarters]
        order = sorted(periods, key=lambda t: (by_time[t], t))
        low_count = (len(periods) * 35 + 50) // 100
        high_count = (len(periods) * 30 + 50) // 100
        low, high = set(order[:low_count]), set(order[-high_count:])
        if quarters > 1 and by_time[order[0]] == by_time[order[-1]]:
            low, high = set(), set()
        for first in periods:
            band = "low" if first in low else "high" if first in high else "middle"
            for t in range(first, first + quarters * STEP, STEP):
                if by_time[t] != by_time[first]:
                    raise PlanError("Meerdere tarieven binnen hetzelfde contractuur")
                if t >= start:
                    result.append({"t": t, "price": by_time[t], "band": band})
    if len(result) < 2:
        raise PlanError("Minder dan twee beschikbare kwartieren uit complete prijsdagen")
    return result


def series(ha, entity, field, signed=False, *, attribute="slots", start_field="start", end_field="end", scale=1):
    raw = ha.state(entity)
    if raw["state"] in ("unknown", "unavailable"):
        raise PlanError(f"{entity} is onbeschikbaar")
    result = {}
    for item in raw["attributes"][attribute]:
        t = stamp(item[start_field])
        if t % STEP or stamp(item[end_field]) != t + STEP or t in result:
            raise PlanError(f"{entity} bevat een ongeldig of dubbel kwartier")
        value = item
        for part in field.split("."):
            value = value[part]
        result[t] = number(value, entity, -math.inf if signed else 0) * scale
    return result


def solcast_quarters(ha, entities):
    """Expand Solcast's half-hour average kW into two quarter-hour powers in W."""
    if not isinstance(entities, list) or not entities or len(set(entities)) != len(entities):
        raise PlanError("Selecteer afzonderlijke Solcast-dagsensoren")
    result = {}
    for entity in entities:
        sensor = ha.state(entity)
        rows = sensor.get("attributes", {}).get("detailedForecast")
        if sensor.get("state") in ("unknown", "unavailable") or not isinstance(rows, list) or not rows:
            raise PlanError(f"{entity}: zet de halfuurdetails van Solcast aan")
        for row in rows:
            t = stamp(row["period_start"])
            watts = number(row["pv_estimate"], "Solcast kW", 0) * 1000
            if t % 1800 or t in result:
                raise PlanError("Dubbel of ongeldig Solcast-halfuur")
            result[t] = result[t + STEP] = watts
    return result


def house_history(ha, entity, start, transition=None):
    sensor = ha.state(entity)
    if sensor["attributes"].get("unit_of_measurement") != "W":
        raise PlanError("Historische huismeter moet in watt meten")
    begin = start - 9 * 86400
    sources = [(entity, begin, start, True)]
    if transition is not None:
        previous = transition.get("previous_entity") if isinstance(transition, dict) else None
        if not isinstance(previous, str) or not previous.strip():
            raise PlanError("Geef de vorige huismeter op voor de historische overgang")
        until = stamp(transition.get("previous_until"))
        since = stamp(transition.get("current_from"))
        if until > since:
            raise PlanError("De oude en nieuwe meetperiode overlappen")
        sources = [(entity, max(begin, since), start, True)]
        if begin < until:
            sources.append((previous, begin, min(start, until), False))

    query = {"statistic_ids": list(dict.fromkeys(source for source, _, _, _ in sources)),
             "start_time": iso(begin), "end_time": iso(start), "period": "5minute", "types": ["mean"]}
    if transition is not None:
        # Recorder can convert a retired power meter even if it no longer has a live entity.
        query["units"] = {"power": "W"}
    response = ha.service("recorder/get_statistics", query)
    samples = {}
    for source, first, end, corrected in sources:
        for point in response["statistics"].get(source, []):
            if point.get("mean") is None:
                continue
            at = stamp(point["start"])
            if at % 300 == 0 and first <= at < end:
                value = number(point["mean"], "Historisch huisvermogen", 0)
                samples[at] = (round(value, 1) if transition is not None else value, corrected)
    quarters = defaultdict(list)
    for t, sample in samples.items():
        quarters[t - t % STEP].append(sample)
    # De basis mag een gedeeltelijk kwartier gebruiken. Kookpieken vereisen drie nieuwe metingen.
    available = {t: mean(v for v, _ in values) for t, values in quarters.items()}
    complete = {t: available[t] for t, values in quarters.items()
                if len(values) == 3 and all(corrected for _, corrected in values)}
    return complete, available


def past_quarters(t, tz, history, method="day_type", *, allow_missing=False):
    local = datetime.fromtimestamp(t, tz)
    if method == "previous_three_days":
        observations = [history[earlier] for back in (1, 2, 3)
                        if (earlier := stamp(local - timedelta(days=back))) in history]
        if not observations:
            if allow_missing:
                return None
            raise PlanError("Geen huishoudmetingen uit de drie voorgaande kalenderdagen")
        return mean(observations)
    workday = local.weekday() < 5
    same, other = [], []
    for back in range(1, 9):
        earlier = local - timedelta(days=back)
        when = stamp(earlier)
        if when in history:
            (same if (earlier.weekday() < 5) == workday else other).append(history[when])
    if not same and not other:
        if allow_missing:
            return None
        raise PlanError("Onvoldoende gemeten huishoudhistorie voor dit kwartier")
    return mean((same or other)[:3])


def provisional_house_profile(ha, entity, available, start, tz):
    """Estimate missing slots from the same clock hour, recent demand, or a fresh live meter."""
    by_hour = defaultdict(list)
    for t, watts in available.items():
        by_hour[datetime.fromtimestamp(t, tz).hour].append(watts)
    hourly = {hour: median(values) for hour, values in by_hour.items()}
    recent = [watts for t, watts in available.items() if start - 86400 <= t < start]
    if recent:
        baseline = median(recent), "recente huismetingen"
    elif available:
        baseline = median(available.values()), "beschikbare huismetingen"
    else:
        sensor = ha.state(entity)
        reported = sensor.get("last_reported") or sensor.get("last_updated")
        if (not reported or not 0 <= datetime.now(UTC).timestamp() - timestamp(reported) <= 300
                or sensor.get("attributes", {}).get("restored")):
            raise PlanError("Wachten op een actuele huismeting in watt of een ingesteld dagprofiel")
        baseline = number(sensor["state"], "Actuele huismeting", 0), "actuele huismeting"
    return hourly, baseline


def cooking_margin(rows, history, tz, window):
    """Vergelijk gelijke dure tijdvakken van werkelijke, volledige eerdere avonden."""
    groups = defaultdict(list)
    for row in rows:
        local = datetime.fromtimestamp(row["t"], tz)
        if row["band"] == "high" and window[0] <= local.hour < window[1]:
            groups[local.date()].append(row)
    length = (window[1] - window[0]) * 4
    for day, targets in groups.items():
        # Zoek de kloktijd ook op een zomer-/wintertijdwissel op.
        begin = stamp(datetime.combine(day, time(window[0]), tzinfo=tz))
        indices = [(r["t"] - begin) // STEP for r in targets]
        profiles = []
        for n in range(1, 8):
            earlier = stamp(datetime.combine(day - timedelta(days=n), time(window[0]), tzinfo=tz))
            vals = [history.get(earlier + i * STEP) for i in range(length)]
            if all(v is not None for v in vals):
                profiles.append([vals[i] for i in indices])
        if len(profiles) < 2:
            continue
        profile = max(profiles, key=sum)
        budget = max(0, sum(profile) - sum(r["load_w"] for r in targets))
        gaps = [max(0, p - r["load_w"]) for p, r in zip(profile, targets)]
        if budget and sum(gaps):
            for row, gap in zip(targets, gaps):
                row["cooking_w"] = round(budget * gap / sum(gaps), 1)
                row["load_w"] += row["cooking_w"]


def contract_export_series(ha, cfg, tz, start):
    """Combineer de opgegeven marktprijs per kwartier met de contractvoorwaarden."""
    entity = cfg["entity"]
    scale = number(cfg.get("scale_to_eur_kwh", 1), "Schaal marktprijs")
    if scale <= 0:
        raise PlanError("Schaal marktprijs moet positief zijn")
    prices = series(ha, entity, cfg.get("price_field", "price"), signed=True,
                    attribute=cfg.get("attribute", "slots"), start_field=cfg.get("start_field", "start"),
                    end_field=cfg.get("end_field", "end"), scale=scale)
    year_allowance = cfg.get("add_eur_kwh_by_year", {})
    if not isinstance(year_allowance, dict) or any(
            not isinstance(year, str) or not year.isascii() or not year.isdecimal() or len(year) != 4
            for year in year_allowance):
        raise PlanError("Kies een viercijferig kalenderjaar per teruglevercomponent")
    year_allowance = {year: number(value, "Teruglevercomponent per jaar") for year, value in year_allowance.items()}
    bonus = number(cfg.get("daylight_positive_fraction", 0), "Daglichtopslag", 0)
    if bonus:
        sun = ha.state("sun.sun")
        if sun["state"] not in ("above_horizon", "below_horizon"):
            raise PlanError("Zonstand ontbreekt voor de terugleververgoeding")
        rise = timestamp(sun["attributes"]["next_rising"])
        setting = timestamp(sun["attributes"]["next_setting"])
        if not all(start < event <= start + 2 * 86400 for event in (rise, setting)):
            raise PlanError("Onbruikbare zonsopkomst of zonsondergang voor de terugleververgoeding")
        # De HA-zonentiteit geeft voor beide gebeurtenissen alleen de eerstvolgende.
        if rise > setting:
            rise -= 86400
        if not 0 < setting - rise < 86400:
            raise PlanError("Ongeldig daglichtvenster")
    for t, price in prices.items():
        year = str(datetime.fromtimestamp(t, tz).year)
        daylight = bonus and (t + STEP / 2 - rise) % 86400 < setting - rise
        prices[t] = price + year_allowance.get(year, 0) + (max(price, 0) * bonus if daylight else 0)
    return prices


def enrich(ha, cfg, rows, tz, start, config_dir=None):
    load = cfg["load"]
    kind = load["mode"]
    if kind == "history":
        method = load.get("history_method", "day_type")
        if method not in ("day_type", "previous_three_days"):
            raise PlanError("Onbekende methode voor huishoudhistorie")
        transition = load.get("history_transition")
        if transition is not None and method != "previous_three_days":
            raise PlanError("Een historieovergang vereist de drie voorgaande kalenderdagen")
        complete, available = house_history(ha, load["history_entity"], start, transition)
        hist = available if method == "previous_three_days" else complete
        provisional = None
    load_slots = series(ha, load["entity"], "power_w") if kind == "slots" else {}
    if kind not in ("history", "slots", "hourly_profile"):
        raise PlanError("Kies een huisprognose")
    profile = load.get("hourly_w", [])
    if kind == "hourly_profile" and len(profile) != 24:
        raise PlanError("Stel 24 lokale uurvermogens in")
    pv = cfg["pv"]
    pv_slots, solar_hours = {}, {}
    if pv["mode"] == "slots":
        pv_slots = series(ha, pv["entity"], "power_w")
    elif pv["mode"] == "solcast":
        pv_slots = solcast_quarters(ha, pv["entities"])
    elif pv["mode"] == "forecast_solar":
        sun = ha.service("forecast_solar/get_forecast",
                         {"config_entry": pv["config_entry"], "resolution": "hourly"})
        solar_hours = {stamp(t): number(v, "Zonprognose", 0) for t, v in sun["wh_period"].items()}
    elif pv["mode"] != "no_pv":
        raise PlanError("Kies een zonneprognose of no_pv")
    sun_days = {datetime.fromtimestamp(t, tz).date() for t in solar_hours}
    export = cfg["export_price"]
    if export["mode"] == "fixed":
        fixed = number(export["eur_kwh"], "Vast teruglevertarief")
    elif export["mode"] == "slots":
        sale = series(ha, export["entity"], "price", signed=True)
    elif export["mode"] == "components":
        sale = contract_export_series(ha, export, tz, start)
    else:
        raise PlanError("Kies een teruglevertarief")
    extras = [series(ha, e, "power_w") for e in cfg.get("additional_load_entities", [])]
    good = []
    for row in rows:
        t = row["t"]
        local = datetime.fromtimestamp(t, tz)
        if kind == "slots" and t not in load_slots or pv["mode"] in ("slots", "solcast") and t not in pv_slots:
            break
        if (pv["mode"] == "forecast_solar" and local.date() not in sun_days
                or export["mode"] != "fixed" and t not in sale):
            break
        # Forecast.Solar publiceert uitsluitend zonnige uren; binnen een gepubliceerde dag ontbreken nachturen.
        hour = stamp(local.replace(minute=0))
        row["pv_w"] = solar_hours.get(hour, 0) if solar_hours else pv_slots.get(t, 0)
        if kind == "history":
            value = past_quarters(t, tz, hist, method, allow_missing=True)
            if value is None and method == "previous_three_days":
                value = past_quarters(t, tz, complete, "day_type", allow_missing=True)
                if value is not None:
                    row["load_estimate"] = "oudere metingen op hetzelfde kwartier"
            if value is None:
                if provisional is None:
                    provisional = provisional_house_profile(ha, load["history_entity"], available, start, tz)
                hourly, baseline = provisional
                value, row["load_estimate"] = ((hourly[local.hour], "metingen op hetzelfde uur")
                                               if local.hour in hourly else baseline)
            row["load_w"] = round(value, 1) if transition is not None else value
            previous = [complete.get(stamp(local - timedelta(days=days))) for days in range(1, 8)]
            observed = sorted(w for w in previous if w is not None)
            if len(observed) >= 3:
                row["upside_w"] = max(0, observed[math.ceil(0.8 * len(observed)) - 1] - value)
        elif kind == "slots":
            row["load_w"] = load_slots[t]
        else:
            row["load_w"] = number(profile[local.hour], "Uurprofiel", 0)
        row["sell"] = fixed if export["mode"] == "fixed" else sale[t]
        row["cooking_w"] = 0
        good.append(row)
    if len(good) < 2:
        raise PlanError("Prognoses dekken geen twee opeenvolgende actuele kwartieren")
    if config_dir is not None:
        try:
            appliance_forecast.apply(ha, good, config_dir)
        except appliance_forecast.ForecastError as exc:
            raise PlanError(str(exc)) from exc
    for row in good:
        row["load_w"] += sum(x.get(row["t"], 0) for x in extras)
    window = load.get("cooking_hours")
    if window and kind == "history":
        if len(window) != 2 or not all(isinstance(h, int) for h in window) or not 4 <= window[0] < window[1] <= 24:
            raise PlanError("Ongeldig kookvenster (04:00–24:00)")
        # In the transition profile the current quarter has already begun.
        cooking_margin(good[1:] if transition is not None else good, complete, tz, window)
    return good


def model_config(ha, cfg, control_enabled=False):
    m = dict(cfg)
    name = m.get("installation_profile")
    profile = INSTALLATION_PROFILES.get(name) if isinstance(name, str) else None
    if control_enabled and profile is None:
        raise PlanError("Kies een ondersteund installatieprofiel voor fysieke bediening")
    if profile is not None:
        capacity, watts = profile
        for key, ceiling in (("capacity_wh", capacity), ("charge_w", watts), ("discharge_w", watts)):
            m[key] = min(number(m.get(key), key, 1), ceiling)
    for key, lower, upper in [
        ("capacity_wh", 1, 1000000), ("charge_w", 1, 3680), ("discharge_w", 1, 3680),
        ("grid_w", 1, 1000000), ("soc_min", 0, 99.99), ("soc_max", 0.01, 100),
        ("charge_efficiency", 0.01, 1), ("discharge_efficiency", 0.01, 1)]:
        m[key] = number(m[key], key, lower, upper)
    if m["soc_min"] >= m["soc_max"]:
        raise PlanError("SOC-ondergrens moet lager zijn dan bovengrens")
    if not isinstance(m.get("use_control_limits", False), bool):
        raise PlanError("use_control_limits moet true of false zijn")
    if control_enabled or m.get("use_control_limits", False):
        def limit(key):
            return number(ha.state("input_number.vp_" + key)["state"], key, 0)
        # Reken met een nominale single-phase aansluiting. De fysieke
        # regelaar begrenst elke opdracht nogmaals op actuele voltages en last.
        rating = int(name.rsplit("-", 1)[1]) if profile and "@" in name else 25
        main_w = (min(rating, limit("main_limit_a")) - 0.5) * 230
        branch_w = min(16, limit("branch_limit_a")) * 230
        m["grid_w"] = min(m["grid_w"], main_w)
        m["charge_w"] = min(m["charge_w"], branch_w, limit("charge_limit_w"))
        m["discharge_w"] = min(m["discharge_w"], branch_w, limit("discharge_limit_w"))
        if min(m["grid_w"], m["charge_w"], m["discharge_w"]) <= 0:
            raise PlanError("Vul de vier fysieke limieten in, of kies expliciet simulatiegrenzen")
    return m


def app_bindings(ha):
    """Include both the value and change time in the plan validity check."""
    bindings = {}
    for entity in APP_LIMITS:
        try:
            state = ha.state(entity)
        except MissingState:
            # Existing installations may still have the previous YAML loaded.
            continue
        if state.get("attributes", {}).get("restored"):
            raise PlanError("Wachten op actuele Energy Life-invoer")
        watts = number(state.get("state"), entity, 0, 3680)
        if not watts.is_integer():
            raise PlanError("Vul het vermogen in hele watt in")
        bindings[entity] = {"state": int(watts), "changed": timestamp(state["last_changed"])}
    return bindings


def planning_model(model, bindings):
    """Narrow only the optimizer model. Zero leaves that direction unchanged."""
    result = dict(model)
    if "sensor.vp_bediening" in bindings:
        result["soc_min"] = max(model["soc_min"], bindings["sensor.vp_bediening"]["state"])
        if result["soc_min"] >= result["soc_max"]:
            raise PlanError("De minimumreserve moet onder de laadgrens liggen")
    for entity, key in APP_LIMITS.items():
        watts = bindings.get(entity, {}).get("state", 0)
        if watts:
            result[key] = min(result[key], watts)
    return result


def reserve_credit(previous, model, soc, at, automatic_since):
    """Credit measured extra charging and spend it on demand beyond the last ordinary plan."""
    if not previous or previous["profile"] != model.get("installation_profile") or previous["cap"] != model["capacity_wh"]:
        return 0.0
    cap = model["capacity_wh"]
    delta = (soc - previous["soc"]) * cap / 100
    balance = previous["credit"]
    # A gap or manual operation can consume the reserve but can never earn it.
    hours = (min(at, previous["until"]) - max(previous["at"], previous["started"])) / 3600
    if automatic_since is None or automatic_since > previous["at"] or hours <= 0 or at > previous["until"] + 20:
        balance += min(0, delta)
    elif delta > 0:
        ordinary = max(0, previous["base_w"]) * hours * model["charge_efficiency"]
        extra = previous["extra_w"] * hours * model["charge_efficiency"]
        balance += min(extra, max(0, delta - ordinary))
    else:
        ordinary = max(0, -previous["base_w"]) * hours / model["discharge_efficiency"]
        balance += min(0, delta + ordinary)
    return max(0, min(balance, (soc - model["soc_min"]) * cap / 100, 0.20 * cap))


def reserve_record(path, record=None):
    """One local checkpoint, independent of cloud access and restart. Newest solve wins."""
    with closing(sqlite3.connect(path, timeout=3)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS reserve (id INTEGER PRIMARY KEY, started REAL, data TEXT)")
        if record is not None:
            db.execute("INSERT INTO reserve VALUES (1, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                       "started=excluded.started, data=excluded.data WHERE excluded.started > reserve.started",
                       (record["started"], json.dumps(record, allow_nan=False)))
        row = db.execute("SELECT data FROM reserve WHERE id=1").fetchone()
        return json.loads(row[0]) if row else None


def add_reserve_charge(rows, slots, model, credit, started):
    """Augment only spare charge headroom in an already validated ordinary schedule."""
    cap = model["capacity_wh"]
    ce, de = model["charge_efficiency"], model["discharge_efficiency"]
    levels = [s["soc_end_pct"] * cap / 100 for s in slots]
    extra = [0] * len(rows)
    candidates = []
    i = 0
    while i < len(rows):
        r, slot = rows[i], slots[i]
        net = r["load_w"] - r["pv_w"]
        solar = max(0, -net - max(0, slot["power_w"]))
        if slot["power_w"] >= 0 and (r["band"] == "low" or solar > 0):
            headroom = max(0, min(model["charge_w"], model["grid_w"] - net) - slot["power_w"])
            pv = min(solar, headroom)
            if pv >= 1:
                candidates.append((0, r["sell"], i, pv))
            if r["band"] == "low" and headroom - pv >= 1:
                candidates.append((1, r["price"], i, headroom))
            i += 1
            continue
        # Size this buffer for the stretch until the next low-price or solar quarter.
        end = i + 1
        while end < len(rows):
            f = rows[end]
            if slots[end]["power_w"] >= 0 and (f["band"] == "low" or f["pv_w"] > f["load_w"] + slots[end]["power_w"]):
                break
            end += 1
        demand = [f for f in rows[i:end] if f["load_w"] > f["pv_w"]]
        if demand and candidates:
            errors = sorted((f.get("upside_w", 0) for f in demand), reverse=True)[:4]
            target_wh = min(0.20 * cap, (500 + sum(errors)/4) / de)
            need = target_wh + model["soc_min"] * cap / 100 - min(levels[i:end])
            avoided = max(f["price"] for f in demand)
            for kind, price, j, limit in sorted(candidates, key=lambda c: (c[0], c[1], -c[2])):
                if need <= 0:
                    break
                if price >= avoided * ce * de:
                    continue
                if kind and rows[j]["pv_w"] > rows[j]["load_w"] + slots[j]["power_w"] + extra[j] + 1:
                    continue
                hours = (rows[j]["t"] + STEP - max(started, rows[j]["t"])) / 3600
                if hours <= 0:
                    continue
                # Leave room for every subsequent ordinary charge, including forecast solar.
                room = cap * model["soc_max"]/100 - max(levels[j:])
                watts = math.floor(min(limit - extra[j], min(need, room) / (hours * ce)))
                if watts <= 0:
                    continue
                extra[j] += watts
                added = watts * hours * ce
                need -= added
                for k in range(j, len(levels)):
                    levels[k] += added
        i = end
    for i, slot in enumerate(slots):
        slot["ordinary_power_w"] = slot["power_w"]
        slot["ordinary_soc_end_pct"] = slot["soc_end_pct"]
        slot["reserve_charge_w"] = extra[i]
        free_solar = max(0, rows[i]["pv_w"] - rows[i]["load_w"] - max(0, slot["power_w"]))
        slot["reserve_grid_w"] = max(0, extra[i] - math.floor(free_solar))
        slot["power_w"] += extra[i]
        hours = (rows[i]["t"] + STEP - max(started, rows[i]["t"])) / 3600
        credit += extra[i] * ce * hours
        slot["soc_end_pct"] = round(100 * levels[i] / cap, 2)
        slot["peak_reserve_soc_pct"] = round(model["soc_min"] + 100 * credit / cap, 2)


def solve_body(rows, m, soc, lookahead=False, *, first_step_fraction=1.0):
    fraction = number(first_step_fraction, "Resterend deel van het kwartier", 1 / STEP, 1)
    cap = m["capacity_wh"]
    minimum, maximum = m["soc_min"] / 100, m["soc_max"] / 100
    grid, charge, discharge = m["grid_w"], m["charge_w"], m["discharge_w"]
    ce, de = m["charge_efficiency"], m["discharge_efficiency"]
    net = [r["load_w"] - r["pv_w"] for r in rows]
    imports, avail, discharge_avail, weights = [], [], [], []
    weight = 2 + 3 * max(max(abs(r["price"]), abs(r["sell"])) for r in rows)
    energy = min(max(soc / 100, minimum), maximum) * cap
    for i, (r, demand) in enumerate(zip(rows, net)):
        hours = STEP / 3600 * (fraction if i == 0 else 1)
        high, low = r["band"] == "high", r["band"] == "low"
        imports.append(max(grid if low or lookahead else 0, demand))
        avail.append(0 if not lookahead and high and demand <= 0 else 1)
        discharge_avail.append(int(high or lookahead))
        weights.append(-weight if high and not lookahead else 0)
        if high:
            watts = min(max(0, demand), discharge, max(0, energy - cap * minimum) * de / hours)
            energy -= watts * hours / de
        else:
            watts = min(charge, max(0, (grid if low else 0) - demand))
            energy = min(cap * maximum, energy + watts * ce * hours)
    body = {
        "prediction_horizon": len(rows), "optimization_time_step": 15, "method_ts_round": "first",
        "soc_init": soc / 100, "soc_final": minimum if lookahead else min(maximum, max(minimum, min(soc / 100, energy / cap))),
        "battery_minimum_state_of_charge": minimum, "battery_maximum_state_of_charge": maximum,
        "battery_nominal_energy_capacity": cap, "battery_charge_power_max": charge,
        "battery_discharge_power_max": discharge, "battery_charge_efficiency": ce,
        "battery_discharge_efficiency": de, "weight_battery_discharge": weights,
        "number_of_deferrable_loads": 0, "number_of_batteries": 1, "set_use_battery": True,
        "set_use_pv": True, "set_use_adjusted_pv": False, "set_nocharge_from_grid": False, "set_nodischarge_to_grid": True,
        "inverter_is_hybrid": False, "inverter_ac_input_max": charge, "inverter_ac_output_max": discharge,
        "maximum_power_from_grid": imports, "battery_discharge_availability": discharge_avail,
        "battery_availability": avail, "maximum_power_to_grid": max(grid, max(r["pv_w"] for r in rows)),
        "entity_save": False, "continual_publish": False, "load_power_forecast": [r["load_w"] for r in rows],
        "pv_power_forecast": [r["pv_w"] for r in rows], "load_cost_forecast": [r["price"] for r in rows],
        "prod_price_forecast": [r["sell"] for r in rows],
        # This adapter models one AC battery and linear energy costs. Do not
        # inherit unrelated server settings whose units are not time-normalized.
        "costfun": "profit", "optimization_backend": "cvxpy", "site": [], "number_of_inverters": 1,
        "set_use_battery_identification": False, "inverter_efficiency_dc_ac": 1.0,
        "inverter_efficiency_ac_dc": 1.0, "inverter_power_curve_dc_ac": [], "inverter_power_curve_ac_dc": [],
        "set_total_pv_sell": False, "set_battery_dynamic": False, "set_battery_first_priority": False,
        "compute_curtailment": False, "battery_stress_cost": 0, "inverter_stress_cost": 0,
        "battery_soc_deficit_cost": 0, "battery_soc_surplus_cost": 0, "capacity_cost_per_kw": 0,
        "battery_charge_power_derating": []}
    # EMHASS has a fixed 15-minute grid. Average the remaining first interval
    # over that grid so energy and cost cover only time still available.
    # Its availability ceilings are battery-side while a separate charge cap
    # is AC-side: a plain fraction would allow fraction*charge/efficiency.
    # Multiplying availability by ce and dividing the virtual discharge max
    # by ce preserves every full-row AC limit and scales the first exactly.
    for key in ("load_power_forecast", "pv_power_forecast", "maximum_power_from_grid"):
        body[key][0] *= fraction
    export_limit = body["maximum_power_to_grid"]
    body["maximum_power_to_grid"] = [export_limit * fraction] + [export_limit] * (len(rows) - 1)
    body["battery_availability"] = [a * ce * (fraction if i == 0 else 1) for i, a in enumerate(avail)]
    body["battery_discharge_power_max"] = discharge / ce
    return body


def sale_opportunities(rows, model, tz, buffer_wh, slots):
    """Protect the house through midnight and the next usable low-price charging window.

    A separate export allowance supplements the solver's household-only schedule.
    Replacement headroom is an SOC floor so repeated solves cannot reuse the same energy.
    """
    capacity = model["capacity_wh"]
    charge_eff = model["charge_efficiency"]
    discharge_eff = model["discharge_efficiency"]
    roundtrip = charge_eff * discharge_eff
    choices = [{} for _ in rows]
    for i, current in enumerate(rows):
        if slots[i]["power_w"] > 0:
            continue
        day = datetime.fromtimestamp(current["t"], tz).date()
        tomorrow = midnight(day + timedelta(days=1), tz)
        demand_wh = 0.0
        refill_wh = 0.0
        refill_at = None
        for future in rows[i:]:
            net = future["load_w"] - future["pv_w"]
            charge_w = min(model["charge_w"], max(0, model["grid_w"] - max(0, net)))
            # Use the all-in purchase tariff and the actual battery export compensation.
            # A positive sale and enough spread to replace losses are both required.
            affordable = (future["t"] >= tomorrow and future["band"] == "low" and charge_w > 0
                          and current["sell"] > max(0, future["price"] / roundtrip) + 0.00001)
            if affordable:
                if refill_at is None:
                    refill_at = future["t"]
                refill_wh += charge_w * charge_eff / 4
            elif refill_at is not None:
                break
            else:
                # No solar credit for the evening reserve. Include the entire current quarter.
                demand_wh += future["load_w"] / 4
        if refill_at is None:
            continue
        house_wh = (demand_wh + buffer_wh) / discharge_eff
        refill_floor = max(0, model["soc_max"] - 100 * refill_wh / capacity)
        reserve = max(model["soc_min"] + 100 * house_wh / capacity, refill_floor)
        if reserve >= model["soc_max"]:
            continue
        choices[i] = {"house_reserve_pct": 100 * house_wh / capacity, "floor_pct": reserve,
                      "ac_wh_per_pct": capacity * discharge_eff / 100,
                      "refill_at": iso(refill_at), "sell": current["sell"]}
    # An automatic sale waits for the best remaining eligible price that evening.
    best = {}
    for i in reversed(range(len(rows))):
        option = choices[i]
        if option:
            day = datetime.fromtimestamp(rows[i]["t"], tz).date()
            best[day] = max(option["sell"], best.get(day, option["sell"]))
            option["automatic"] = option["sell"] >= best[day]
    return choices


def validate(result, rows, body, started, finished, lookahead=False, *, physical_model, first_step_fraction=1.0):
    fraction = number(first_step_fraction, "Resterend deel van het kwartier", 1 / STEP, 1)
    if (result.get("dry_run") is not True or result.get("status") != "ok"
            or result.get("action") != ACTION or len(result.get("plan") or []) != len(rows)):
        raise PlanError("EMHASS leverde geen volledig optimaal dry-runplan")
    response_time = datetime.fromisoformat(result["timestamp"].replace("Z", "+00:00"))
    if response_time.utcoffset() is None or not int(started) <= response_time.timestamp() <= finished + 2:
        raise PlanError("Tijdstempel EMHASS is niet actueel; controleer de klokken")
    if not rows[0]["t"] <= started <= finished < rows[0]["t"] + STEP:
        raise PlanError("Nieuw kwartier begonnen tijdens de berekening")
    slots = []
    for i, (source, actual) in enumerate(zip(rows, result["plan"])):
        t, band = source["t"], source["band"]
        if stamp(actual["timestamp"]) != t or actual["optim_status"] not in ("Optimal", "Optimal_Inaccurate", "Optimal (Incumbent)"):
            raise PlanError("Tijden of solverstatus wijken af")
        factor = fraction if i == 0 else 1
        for field, original, tolerance in [("unit_load_cost", "price", 0.00001),
                ("unit_prod_price", "sell", 0.00001), ("P_PV", "pv_w", 1), ("P_Load", "load_w", 1)]:
            scale = factor if field in ("P_PV", "P_Load") else 1
            if abs(number(actual[field], field) - source[original] * scale) > tolerance * scale:
                raise PlanError("EMHASS-prognose of tarief wijkt af van de invoer")
        power = -number(actual["P_batt"], "Accuvermogen") / factor
        net = source["load_w"] - source["pv_w"]
        # Validate physical watts against the original model, never the
        # optimizer-only discharge parameter used for time normalization.
        if (power > physical_model["charge_w"] + 1 or -power > physical_model["discharge_w"] + 1
                or -power > max(0, net) + 1
                or not lookahead and (band != "high" and power < -1
                                      or band == "middle" and power > max(0, -net) + 1
                                      or band == "high" and power > 1)
                or net + power > body["maximum_power_from_grid"][i] / factor + 1):
            raise PlanError("Het voorgestelde vermogen overschrijdt een band- of netgrens")
        soc = number(actual["SOC_opt"], "Geplande SOC", -0.0001, 1.0001)
        # EMHASS mag een aanvankelijke onderschrijding/overschrijding geleidelijk inlopen.
        low = min(body["soc_init"], body["battery_minimum_state_of_charge"])
        high = max(body["soc_init"], body["battery_maximum_state_of_charge"])
        if not low - 0.001 <= soc <= high + 0.001:
            raise PlanError("Geplande SOC ligt buiten het toegestane bereik")
        slots.append({"start": iso(t), "end": iso(t + STEP), "band": band, "power_w": round(power),
                      "price": source["price"], "export_price": source["sell"], "load_w": round(source["load_w"]),
                      "pv_w": round(source["pv_w"]), "cooking_w": round(source["cooking_w"]),
                      "soc_end_pct": round(100 * soc, 2)})
        if "load_estimate" in source:
            slots[-1]["load_estimate"] = source["load_estimate"]
    return {"state": "ready", "valid": True, "reason": "", "solve_started_at": iso(started),
            "generated_at": iso(finished), "valid_until": iso(rows[0]["t"] + STEP), "slots": slots}


def rest_choice(rows, slots, result, model, body, reference, source, session, now):
    """Move the whole marginal discharge, or nothing. No extra solve or writer.

    P_batt is already scaled to 15 minutes, including the partial first slot.
    Keep raw Wh throughout. Only move into unused, equally or better priced
    house demand before any charge, export or reserve action. The cumulative
    SOC difference must return to zero before leaving this simple prefix.
    """
    if not isinstance(reference, dict) or not slots or slots[0]["power_w"] >= 0:
        return None
    ref, price = reference, rows[0]["price"]
    end = rows[0]["t"] + STEP
    prof = model.get("installation_profile")
    if (ref.get("origin") not in ("regular", "restart") or not prof or ref.get("profile") != prof
            or ref.get("source") != source or not isinstance(ref.get("revision"), str)
            or len(ref["revision"]) != 16 or any(c not in "0123456789abcdef" for c in ref["revision"])
            or ref.get("end") != end or not rows[0]["t"] <= now < end
            or not timestamp(session) <= ref["seen"] <= now < ref["until"] <= end
            or now - ref["seen"] > 10 or price < 0
            or body["set_nodischarge_to_grid"] is not True or body["number_of_batteries"] != 1
            or body["number_of_deferrable_loads"] or any(body["weight_battery_discharge"])
            or slots[0].get("reserve_credit_wh") != 0 or slots[0].get("reserve_status")):
        return None
    plan = result["plan"]
    initial = number(plan[0]["P_batt"], "Ontlading")
    if initial <= 0:
        return None
    remaining = initial
    cap, eta = model["capacity_wh"], model["discharge_efficiency"]
    delta, changes, saving = 0., [], 0.
    soc = body["soc_init"]
    for i, slot in enumerate(slots):
        raw = number(plan[i]["P_batt"], "Ontlading")
        net = body["load_power_forecast"][i] - body["pv_power_forecast"][i]
        if ("sale" in slot or slot["reserve_charge_w"] or raw < -1e-6
                or net <= 0 or body["battery_discharge_availability"][i] != 1
                or plan[i]["optim_status"] != "Optimal"
                or net > body["maximum_power_from_grid"][i] + 1e-6
                or not slot.get("lookahead") or raw > net + .01):
            return None
        # Check the solver's actual energy accounting. A model with different
        # conversion losses must stay with its original answer.
        soc -= raw / (4 * cap * eta)
        if abs(soc - number(plan[i]["SOC_opt"], "SOC")) > .0001:
            return None
        if not i:
            delta = initial
            watts = 0
        else:
            room = max(0., min(net, model["discharge_w"] * eta) - raw)
            take = min(remaining, room) if rows[i]["price"] >= price else 0.
            remaining -= take
            saving += take * (rows[i]["price"] - price) / 4000
            delta -= take
            watts = -round(raw + take)
        level = soc + delta / (4 * cap * eta)
        if not model["soc_min"]/100 - 1e-7 <= level <= model["soc_max"]/100 + 1e-7:
            return None
        changes.append((watts, round(100 * level, 2) if remaining else slot["soc_end_pct"]))
        if not remaining:
            break
    if remaining or abs(delta) > 1e-7 or saving < 0:
        return None
    alternative = [dict(s) for s in slots]
    for s, (watts, pct) in zip(alternative, changes):
        s.update(power_w=watts, ordinary_power_w=watts, soc_end_pct=pct, ordinary_soc_end_pct=pct)
    alternative[0].update(sleep_choice=ref["origin"], sleep_revision=ref["revision"],
                          solver_power_w=slots[0]["power_w"], moved_wh=round(initial / 4, 6),
                          saving_eur=round(saving, 10), moved_until=slots[len(changes)-1]["end"])
    return alternative


def sleeping_alternative(ha, rows, slots, response, model, body, source, session, tz, buffer_wh):
    """A missing hint cannot invalidate or authorize an otherwise valid plan."""
    try:
        panel = ha.state("sensor.vp_bediening")
        attrs = panel["attributes"]
        if (panel["state"] in ("unknown", "unavailable") or attrs.get("restored")
                or attrs.get("active") is not False or attrs.get("recovery_w") != 0):
            return None
        alt = rest_choice(rows, slots, response, model, body, attrs.get("sleeping_reference"),
                          source, session, datetime.now(UTC).timestamp())
        if alt:
            # Reject a different sale/reserve decision, even in a future slot.
            ordinary = [dict(s, power_w=s["ordinary_power_w"], soc_end_pct=s["ordinary_soc_end_pct"])
                        for s in alt]
            add_reserve_charge(rows, ordinary, model, 0, timestamp(slots[0]["start"]) +
                               STEP - slots[0]["modeled_seconds"])
            if any(a["reserve_charge_w"] != b["reserve_charge_w"] for a, b in zip(ordinary, slots)):
                return None
            offers = sale_opportunities(rows, model, tz, buffer_wh, alt)
            for s, offer in zip(alt, offers):
                if offer:
                    offer["floor_pct"] = max(offer["floor_pct"], s["peak_reserve_soc_pct"])
                if (offer or None) != s.get("sale"):
                    return None
            alt[0]["solar_charge_soc_limit"] = solar_charge_ceiling(alt, model, 100 * body["soc_init"])
            return alt
    except PLAN_ERRORS:
        return None
    return None


def solar_charge_ceiling(slots, model, soc):
    """Room for unexpected PV in the idle quarter, valued against later grid purchases."""
    current = slots[0]
    if current["power_w"] != 0:
        return soc
    capacity = model["capacity_wh"]
    efficiency = model["charge_efficiency"] * model["discharge_efficiency"]
    room = max(0, model["soc_max"] - soc)
    useful_wh = 0.0
    for future in slots[1:]:
        if future["power_w"] > 0:
            break  # The next scheduled refill can replace today's surplus.
        if future["price"] * efficiency > current["export_price"]:
            demand = max(0, future["load_w"] - future["pv_w"] + future["power_w"])
            spare = max(0, model["discharge_w"] + future["power_w"])
            useful_wh += min(demand, spare) * STEP / 3600
    extra = 100 * useful_wh / (capacity * model["discharge_efficiency"])
    return soc + min(room, extra)


def update_current_net_load(row, grid, battery, now):
    """Correct only this quarter with coherent AC readings; future loads retain their forecasts."""
    readings = []
    times = []
    for sensor in (grid, battery):
        attrs = sensor.get("attributes", {})
        if attrs.get("restored") or attrs.get("unit_of_measurement") != "W":
            return
        try:
            watts = number(sensor.get("state"), "AC-vermogen")
            at = number(attrs.get("source_reported_ts"), "AC-meettijd")
        except PlanError:
            return
        if not 0 <= now - at <= 16:
            return
        readings.append(watts)
        times.append(at)
    net = sum(readings)  # grid import and battery discharge both have positive polarity.
    if abs(times[0] - times[1]) > 5 or abs(net - (row["load_w"] - row["pv_w"])) < 500:
        return
    # The meter pair measures net house demand. Preserve forecast PV where compatible.
    row["pv_w"] = max(row["pv_w"], -net)
    row["load_w"] = net + row["pv_w"]
    row["load_estimate"] = "actueel netto huisvermogen"


def run(config_path, *, reserve_updates=None, bindings=None, solve_deadline=None, observation=None):
    cfg = json.loads(config_path.read_text())
    ha = Client(cfg["ha_url"], cfg["ha_token"], "Home Assistant")
    emhass = Client(cfg["emhass_url"], cfg["emhass_token"], "EMHASS")
    tz = ZoneInfo(ha.request("/api/config")["time_zone"])
    started = datetime.now(UTC).timestamp()
    start = int(started // STEP) * STEP
    session = ha.state("input_text.vp_plan_session")
    session_id = session["state"]
    if (session_id in ("pending", "stopped", "unknown", "unavailable")
            or session.get("attributes", {}).get("restored")
            or not 0 < timestamp(session_id) <= started):
        raise PlanError("Wachten op de startsessie van Home Assistant")
    soc_entity = ha.state("sensor.vp_soc")
    soc = number(soc_entity["state"], "Acculading", 0, 100)
    soc_at = number(soc_entity["attributes"].get("source_reported_ts"), "SOC-meettijd")
    observed = datetime.now(UTC).timestamp()
    if (soc_entity["attributes"].get("restored") or soc_at < timestamp(session_id)
            or not 0 <= observed - soc_at <= 300):
        raise PlanError("Wachten op een verse SOC-meting na starten van Home Assistant")
    prices = ha.state("sensor.vp_prices")
    source = prices["attributes"].get("source")
    if (prices["state"] in ("unknown", "unavailable") or prices["attributes"].get("restored")
            or prices["attributes"].get("status") != "ok" or not source
            or not 0 < timestamp(prices["last_updated"]) <= started
            or source != ha.state("input_select.vp_price_source")["state"]):
        raise PlanError("Prijsbron is niet beschikbaar of wijkt af van de selectie")
    rows = ranked_slots(prices["attributes"]["slots"], start, tz, prices["attributes"].get("interval_minutes", 15))
    rows = enrich(ha, cfg, rows, tz, start, config_path.parent)
    control = ha.state("input_boolean.vp_control_enabled")
    enabled = control["state"] == "on"
    model = planning_model(model_config(ha, cfg["model"], enabled),
                           app_bindings(ha) if bindings is None else bindings)
    lookahead = ha.state("input_select.vp_strategy")["state"] == "Vooruit plannen"
    forecast_net = rows[0]["load_w"] - rows[0]["pv_w"]
    if lookahead and enabled:
        grid = ha.state("sensor.vp_grid_power")
        battery = ha.state("sensor.vp_battery_power")
        update_current_net_load(rows[0], grid, battery, datetime.now(UTC).timestamp())
    credit = 0
    automatic_since = None
    reserve_available = True
    checkpoint = config_path.with_name("piekreserve.sqlite3")
    if lookahead and enabled:
        mode = ha.state("input_select.vp_mode")
        if mode["state"] == "Automatisch":
            automatic_since = max(timestamp(session_id), timestamp(control["last_changed"]), timestamp(mode["last_changed"]))
        try:
            previous = reserve_record(checkpoint)
        except (OSError, sqlite3.Error, ValueError):
            previous = None
            reserve_available = False
        owned = ha.state("input_boolean.vp_remote_owned")
        since = max(automatic_since, timestamp(owned["last_changed"])) if automatic_since and owned["state"] == "on" else None
        credit = reserve_credit(previous, model, soc, soc_at, since)
    # Only measured, separately charged energy can sit outside the ordinary budget.
    solver_model = dict(model, soc_min=min(model["soc_max"] - 0.00001,
                                           model["soc_min"] + credit * 100 / model["capacity_wh"]))
    fraction = (start + STEP - started) / STEP
    body = solve_body(rows, solver_model, soc, lookahead, first_step_fraction=fraction)
    remaining = 45 if solve_deadline is None else min(45, solve_deadline - monotonic())
    if remaining <= 0:
        raise PlanError("Tijdbudget voor de EMHASS-berekening verstreken")
    if observation is not None:
        # References to the original inputs. The observer only runs after
        # the normal decision and never changes the POST or the retry policy.
        observation.update(inputs=dict(rows=rows, model=solver_model, soc=soc),
                           attempts=observation["attempts"] + 1)
    response = emhass.request(DRY_RUN_PATH, body, timeout=remaining)
    if solve_deadline is not None and monotonic() >= solve_deadline:
        raise PlanError("Tijdbudget voor de EMHASS-berekening verstreken")
    if ha.state("input_text.vp_plan_session")["state"] != session_id:
        raise PlanError("De startsessie van Home Assistant is tijdens de berekening veranderd")
    if (source != ha.state("input_select.vp_price_source")["state"]
            or ha.state("sensor.vp_prices")["last_updated"] != prices["last_updated"]):
        raise PlanError("De prijsbron of tarieven zijn tijdens de berekening veranderd")
    result = validate(response, rows, body, started, datetime.now(UTC).timestamp(), lookahead,
                      physical_model=model, first_step_fraction=fraction)
    result["slots"][0]["modeled_seconds"] = round(fraction * STEP, 3)
    result["slots"][0]["soc_start_pct"] = soc
    if lookahead:
        slots = result["slots"]
        if reserve_available:
            add_reserve_charge(rows, slots, model, credit, started)
        else:
            for slot in slots:
                slot.update(ordinary_power_w=slot["power_w"], ordinary_soc_end_pct=slot["soc_end_pct"],
                            reserve_charge_w=0, reserve_grid_w=0, peak_reserve_soc_pct=model["soc_min"])
            slots[0]["reserve_status"] = "reserveboekhouding niet beschikbaar"
        result["slots"][0]["forecast_net_w"] = round(forecast_net)
        result["slots"][0]["peak_min_soc_pct"] = model["soc_min"]
        result["slots"][0]["solver_min_soc_pct"] = round(solver_model["soc_min"], 4)
        result["slots"][0]["reserve_credit_wh"] = round(credit, 2)
        result["slots"][0]["solar_charge_soc_limit"] = solar_charge_ceiling(result["slots"], model, soc)
        buffer_wh = 1000 * number(ha.state("input_number.vp_avondbuffer_kwh")["state"], "Avondbuffer", 0, 20)
        offers = sale_opportunities(rows, model, tz, buffer_wh, result["slots"])
        for slot, offer in zip(result["slots"], offers):
            slot["lookahead"] = True
            if offer:
                offer["floor_pct"] = max(offer["floor_pct"], slot["peak_reserve_soc_pct"])
                slot["sale"] = offer
        if enabled and reserve_available:
            if automatic_since and credit == 0 and slots[0]["power_w"] < 0:
                alt = sleeping_alternative(ha, rows, slots, response, model, body, source, session_id, tz, buffer_wh)
                if alt:
                    result["slots"] = alt
            first = result["slots"][0]
            record = dict(profile=model.get("installation_profile"), cap=model["capacity_wh"],
                          credit=credit, started=started, at=soc_at, soc=soc, until=start+STEP,
                          base_w=first["ordinary_power_w"], extra_w=first["reserve_charge_w"] if automatic_since else 0)
            if reserve_updates is not None:
                # The publication wrapper writes this only after the candidate wins.
                reserve_updates.append((checkpoint, record))
            else:
                try:
                    reserve_record(checkpoint, record)
                except (OSError, sqlite3.Error):
                    first["reserve_status"] = "reservemeting niet opgeslagen"
    result.update(session_id=session_id, price_source=source, prices_updated_at=prices["last_updated"],
                  planned_charge_limit_w=model["charge_w"], planned_discharge_limit_w=model["discharge_w"],
                  installation_profile=model.get("installation_profile"))
    return result


def plan_context(config_path, *, observation=None):
    """Small, secret-free binding to the inputs which authorize plan publication."""
    raw = config_path.read_bytes()
    cfg = json.loads(raw)
    ha = Client(cfg["ha_url"], cfg["ha_token"], "Home Assistant")
    bindings = {}
    for entity in PLAN_BINDINGS:
        state = ha.state(entity)
        if (state.get("state") in (None, "unknown", "unavailable")
                or state.get("attributes", {}).get("restored")):
            raise PlanError("Planinstelling is niet beschikbaar: " + entity)
        changed = timestamp(state["last_changed"])
        bindings[entity] = {"state": state["state"], "changed": changed}
    bindings.update(app_bindings(ha))
    try:
        panel = ha.state("sensor.vp_bediening")
    except MissingState:
        pass  # older integration or a planning-only installation
    else:
        attrs = panel.get("attributes", {})
        if attrs.get("restored"):
            raise PlanError("Wachten op de actuele minimale reserve")
        if observation is not None and isinstance(attrs.get("plan_probe"), dict):
            # Never add heartbeat data to the actual authorization context.
            observation["probe"] = attrs["plan_probe"]
        bindings["sensor.vp_bediening"] = {
            "state": number(attrs.get("minimum_pct"), "Minimumreserve", 10, 99),
            "changed": number(attrs.get("minimum_changed_ts"), "Reservetijd", 0),
        }
    session = bindings["input_text.vp_plan_session"]["state"]
    if session in ("pending", "stopped") or timestamp(session) <= 0:
        raise PlanError("Wachten op de startsessie van Home Assistant")
    prices = ha.state("sensor.vp_prices")
    attrs = prices.get("attributes", {})
    source = bindings["input_select.vp_price_source"]["state"]
    if (prices.get("state") in (None, "unknown", "unavailable")
            or attrs.get("restored") or attrs.get("status") != "ok"
            or attrs.get("source") != source or not source):
        raise PlanError("Prijsbron is niet beschikbaar of wijkt af van de selectie")
    updated = prices["last_updated"]
    timestamp(updated)
    return {"config_revision": sha256(raw).hexdigest(), "bindings": bindings,
            "session_id": session, "price_source": source, "prices_updated_at": updated}


def active_plan_usable(record, context, now):
    """Keep the original lease, with one bounded minute for a replacement solve."""
    try:
        if not record or record["context"] != context:
            return False
        active = record["plan"]
        began, generated, until = (timestamp(active[key])
                                    for key in ("solve_started_at", "generated_at", "valid_until"))
        quarter = int(now // STEP) * STEP
        session = timestamp(context["session_id"])
        bindings = context["bindings"]
        current = quarter <= began <= generated < until == quarter + STEP
        bridge = until == quarter and quarter - STEP <= began <= generated < quarter and now < quarter + 60
        if (active.get("state") != "ready" or active.get("valid") is not True
                or not (current or bridge) or not session <= began <= generated <= now
                or max(value["changed"] for value in bindings.values()) > began
                or any(active.get(key) != context[key]
                       for key in ("session_id", "price_source", "prices_updated_at"))
                or not 0 < timestamp(context["prices_updated_at"]) <= began):
            return False
        target = quarter - STEP if bridge else quarter
        slots = active["slots"]
        if not isinstance(slots, list) or not slots:
            return False
        for expected in ((target, target + STEP) if bridge else (target,)):
            matching = [row for row in slots if timestamp(row["start"]) <= expected < timestamp(row["end"])]
            if len(matching) != 1:
                return False
            row = matching[0]
            if (timestamp(row["start"]) != expected or timestamp(row["end"]) != expected + STEP
                    or row.get("band") not in ("low", "middle", "high", "unknown")):
                return False
            number(row.get("power_w"), "Planvermogen", -3680, 3680)
        return True
    except PLAN_ERRORS:
        return False


def activate_plan(path, candidate, context, now):
    """Atomically adopt the newest valid result; a late result cannot roll it back."""
    with closing(sqlite3.connect(path, timeout=3)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS active_plan (id INTEGER PRIMARY KEY, data TEXT)")
        row = db.execute("SELECT data FROM active_plan WHERE id=1").fetchone()
        try:
            active = json.loads(row[0]) if row else None
            if active and not active_plan_usable(active, active["context"], timestamp(active["plan"]["generated_at"])):
                active = None
        except PLAN_ERRORS:
            # A malformed record can never authorize fallback. A newly validated
            # candidate may replace it without deleting or recreating the database.
            active = None
        usable = active_plan_usable(active, context, now)
        if candidate is not None:
            record = {"context": context, "plan": candidate}
            if not active_plan_usable(record, context, now):
                raise PlanError("Kandidaatplan is niet meer geldig bij de overdracht")
            if active and timestamp(candidate["solve_started_at"]) <= timestamp(active["plan"]["solve_started_at"]):
                if usable:
                    return active["plan"], False
                raise PlanError("Een nieuwere berekening heeft dit kandidaatplan ingehaald")
            data = json.dumps(record, allow_nan=False, separators=(",", ":"))
            db.execute("INSERT INTO active_plan VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET data=excluded.data", (data,))
            return candidate, True
        if usable:
            return active["plan"], False
        raise PlanError("Geen nog geldig actief plan om vast te houden")


def failure_reason(exc):
    if isinstance(exc, PlanError):
        return str(exc)
    if isinstance(exc, FileNotFoundError):
        return "Maak planner/config.json op basis van het voorbeeld"
    if isinstance(exc, KeyError):
        return f"Ontbrekend veld of tijdzone: {exc}"
    return f"Controleer lokale configuratie, invoer en netwerk ({type(exc).__name__})"


def invalid_plan(reason, now):
    return {"state": "invalid", "valid": False, "reason": reason, "price_source": None,
            "installation_profile": None, "session_id": None, "solve_started_at": None,
            "prices_updated_at": None, "generated_at": iso(now), "valid_until": None,
            "slots": [], "plan_revision": None, "candidate_status": "rejected",
            "candidate_reason": reason, "candidate_generated_at": iso(now),
            "activation_reason": "no_valid_active_plan"}


def _published_plan(config_path, observation):
    """Calculate a candidate independently; failure does not erase a usable active plan."""
    path = config_path.with_name("plan_actief.sqlite3")
    try:
        # A concurrent dry run can occupy EMHASS briefly. Keep the existing
        # process lock, publish only once and never extend the previous lease.
        started = monotonic()
        solve_deadline = started + 45
        retry_deadline = started + BUSY_WINDOW
        context = plan_context(config_path, observation=observation)
        observation["context"] = context
        retries = 0
        while True:
            reserve_updates = []
            try:
                candidate = run(config_path, reserve_updates=reserve_updates,
                                bindings=context["bindings"], solve_deadline=solve_deadline, observation=observation)
                break
            except DryRunBusy as busy:
                observation["busy"] += 1
                if retries >= len(BUSY_BACKOFF):
                    raise
                wait = max(BUSY_BACKOFF[retries], busy.delay)
                if monotonic() + wait >= retry_deadline:
                    raise
                sleep(wait)
                # Rebuild from current SOC, grid readings and quarter. A new
                # session, price, setting or user mode revokes the old request.
                if plan_context(config_path, observation=observation) != context:
                    raise PlanError("Planinstellingen gewijzigd na HTTP 429") from None
                if monotonic() >= retry_deadline:
                    raise
                retries += 1
        if plan_context(config_path, observation=observation) != context:
            raise PlanError("Sessie, tarieven of instellingen zijn tijdens de berekening veranderd")
        now = datetime.now(UTC).timestamp()
        candidate["plan_revision"] = sha256(json.dumps(candidate, sort_keys=True, allow_nan=False).encode()).hexdigest()[:16]
        active, adopted = activate_plan(path, candidate, context, now)
        if adopted:
            observation["candidate"] = candidate
            for checkpoint, record in reserve_updates:
                try:
                    reserve_record(checkpoint, record)
                except (OSError, sqlite3.Error):
                    # No unearned reserve is credited; the next solve uses its last checkpoint.
                    active["slots"][0]["reserve_status"] = "reservemeting niet opgeslagen"
        reason = "candidate_accepted_after_429" if retries else "candidate_accepted"
        return dict(active, candidate_status="accepted" if adopted else "superseded", candidate_reason="",
                    candidate_generated_at=iso(now),
                    activation_reason=reason if adopted else "newer_candidate_retained")
    except PLAN_ERRORS as exc:
        reason = failure_reason(exc)
        now = datetime.now(UTC).timestamp()
        try:
            # Never use the pre-solve snapshot to authorize fallback after a change.
            context = plan_context(config_path, observation=observation)
            observation["context"] = context
            now = datetime.now(UTC).timestamp()
            active, _ = activate_plan(path, None, context, now)
            return dict(active, candidate_status="rejected", candidate_reason=reason,
                        candidate_generated_at=iso(now), activation_reason="active_retained")
        except PLAN_ERRORS:
            return invalid_plan(reason, now)


def published_plan(config_path):
    """Run the real planner unconditionally. Append non-authoritative telemetry."""
    observation = {"started_at": datetime.now(UTC).timestamp(), "busy": 0, "attempts": 0}
    result = _published_plan(config_path, observation)
    try:
        if __package__:
            from .plan_shadow import report
        else:
            from plan_shadow import report
        shadow = report(config_path, observation, datetime.now(UTC).timestamp())
        json.dumps(shadow, allow_nan=False)
    except Exception:
        # An unavailable diagnostic store or an invalid observation may
        # never suppress the original plan, trigger a retry or extend a lease.
        shadow = {"shadow": True, "status": "observation_unavailable"}
    return dict(result, plan_shadow=shadow)


def main():
    config_path = Path(__file__).with_name("config.json")
    # Hold the process lock through stdout publication, not merely the SQL write:
    # an older process must not print its result after a newer process has printed.
    try:
        with config_path.with_name("plan_actief.lock").open("a") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            result = published_plan(config_path)
            print(json.dumps(result, allow_nan=False, separators=(",", ":")), flush=True)
    except OSError:
        result = invalid_plan("De planner kan zijn publicatievergrendeling niet gebruiken", datetime.now(UTC).timestamp())
        print(json.dumps(result, allow_nan=False, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    main()
