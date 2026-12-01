"""Read-only onboarding checks and optional local dashboard entity bindings."""
from __future__ import annotations

import math
import time
from collections.abc import Mapping
from datetime import datetime, time as clock_time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


SETTINGS = "/config/integrations/integration/vitapower_setup"
INTEGRATIONS = "/config/integrations"
STATES = "/developer-tools/state"
DRIVER = "/local/vitapower-hulp/index.html#driver"
EMHASS = "https://emhass.readthedocs.io/en/latest/"
ZONNEPLAN = "https://github.com/fsaris/home-assistant-zonneplan-one"
TIBBER = "https://www.home-assistant.io/integrations/tibber/"
NORDPOOL = "https://www.home-assistant.io/integrations/nordpool/"

METER_FIELDS = {
    "grid": ("sensor.vp_grid_power", "netvermogen", "W", 10),
    "voltage": ("sensor.vp_voltage", "fasespanning", "V", 10),
    "current": ("sensor.vp_grid_current", "fasestroom", "A", 10),
    "battery": ("sensor.vp_battery_power", "AC-accuvermogen", "W", 16),
    "confirmed": ("sensor.vp_confirmed_setpoint", "teruggelezen opdracht", "W", 16),
    "soc": ("sensor.vp_soc", "acculading", "%", 20),
}
HARDWARE_LABELS = {
    "writer_number": "schrijfbaar setpoint", "writer_select": "bedrijfsstand",
    "remote_active": "dispatch actief", "charge_limit": "BMS-laadgrens",
    "discharge_limit": "BMS-ontlaadgrens", "soc_min": "SOC-ondergrens",
    "soc_max": "SOC-bovengrens", "battery_fault": "batterijfout",
    "battery_warning": "batterijwaarschuwing", "inverter_fault": "omvormerfout",
    "system_fault": "systeemfout", "inverter_voltage": "AC-spanning van de omvormer",
}
LIMITS = {
    "input_number.vp_main_limit_a": ("hoofdaansluiting", 0.5, 63),
    "input_number.vp_branch_limit_a": ("accugroep", 0, 16),
    "input_number.vp_charge_limit_w": ("laadvermogen", 0, 3680),
    "input_number.vp_discharge_limit_w": ("ontlaadvermogen", 0, 3680),
}
DAILY_ENERGY = {"charged_ac": "energy_charged_from_grid_today", "discharged": "energy_discharged_today"}
UNKNOWN = ("unknown", "unavailable", "", None)


def number(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def timestamp(value):
    stamp = number(value)
    if stamp is not None:
        return stamp
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return value.timestamp() if isinstance(value, datetime) and value.tzinfo else None


def alive(entity):
    return entity is not None and entity.state not in UNKNOWN and not entity.attributes.get("restored")


def check(key, label, status, action, url=SETTINGS):
    return {"id": key, "label": label, "status": status, "action": action, "url": url}


def _map(value):
    return value if isinstance(value, Mapping) else {}


def daily_energy_entities(registry, config):
    """Resolve enabled native counters under their actual entity IDs, including user renames."""
    result = dict.fromkeys(DAILY_ENERGY)
    eid = _map(_map(config).get("hardware")).get("writer_number")
    writer = registry.async_get(eid) if isinstance(eid, str) and eid.startswith("number.") else None
    if (not writer or writer.platform != "alphaess_modbus_vitapower" or writer.disabled_by
            or not writer.device_id or not writer.config_entry_id or not writer.unique_id.endswith("_power_setpoint")):
        return result
    serial = writer.unique_id.removesuffix("_power_setpoint")
    for name, key in DAILY_ENERGY.items():
        eid = registry.async_get_entity_id("sensor", writer.platform, f"{serial}_{key}")
        counter = registry.async_get(eid) if eid else None
        if (counter and not counter.disabled_by and counter.device_id == writer.device_id
                and counter.config_entry_id == writer.config_entry_id):
            result[name] = eid
    return result


def _current_slots(rows, now):
    if not isinstance(rows, list):
        return []
    active = []
    for row in rows:
        if isinstance(row, Mapping):
            start, end = timestamp(row.get("start")), timestamp(row.get("end"))
            if start is not None and end is not None and start <= now < end:
                active.append(row)
    return active


def _current_plan(entity, session, source, prices, now):
    if not all(alive(s) for s in (entity, session, source, prices)) or entity.state != "ready":
        return False
    a = entity.attributes
    boot, started = timestamp(session.state), timestamp(a.get("solve_started_at"))
    generated, until = timestamp(a.get("generated_at")), timestamp(a.get("valid_until"))
    selected = timestamp(source.last_changed)
    updated = timestamp(prices.last_updated)
    quarter = int(now // 900) * 900
    slots = _current_slots(a.get("slots"), now)
    return (a.get("valid") is True and a.get("session_id") == session.state
            and source.state == a.get("price_source") == prices.attributes.get("source")
            and None not in (boot, started, generated, selected, updated)
            and timestamp(a.get("prices_updated_at")) == updated
            and 0 < boot <= started and max(quarter, selected, updated) <= started <= generated <= now
            and until == quarter + 900
            and len(slots) == 1 and timestamp(slots[0].get("start")) == quarter
            and timestamp(slots[0].get("end")) == until and slots[0].get("band") in ("low", "middle", "high")
            and number(slots[0].get("power_w")) is not None)


def _full_price_day(entity, supplier, now, zone):
    if not alive(entity) or entity.attributes.get("status") != "ok" or entity.attributes.get("source") != supplier:
        return False
    rows = entity.attributes.get("slots")
    if not isinstance(rows, list):
        return False
    day = datetime.fromtimestamp(now, zone).date()
    first = int(datetime.combine(day, clock_time.min, zone).timestamp())
    after = int(datetime.combine(day + timedelta(days=1), clock_time.min, zone).timestamp())
    times = []
    for row in rows:
        if not isinstance(row, Mapping):
            return False
        begin = timestamp(row.get("start"))
        if begin is None:
            return False
        if first <= begin < after:
            if timestamp(row.get("end")) != begin + 900 or number(row.get("price")) is None:
                return False
            times.append(begin)
    return sorted(times) == list(range(first, after, 900))


def _meter_problem(hass, fields, now, age_override=None, since=None):
    missing, stale = [], []
    for field in fields:
        entity_id, label, unit, age = METER_FIELDS[field]
        state = hass.states.get(entity_id)
        value = number(state.state) if alive(state) else None
        if (value is None or state.attributes.get("unit_of_measurement") != unit
                or field == "soc" and not 0 <= value <= 100):
            missing.append(label)
            continue
        at = timestamp(state.attributes.get("source_reported_ts"))
        if at is None or (since is not None and at < since) or not 0 <= now - at <= (age_override or age):
            stale.append(label)
    if missing:
        return "ontbreekt", "Koppel of controleer " + ", ".join(missing) + " in de wizard bij Meetbronnen."
    if stale:
        return "wachten", "Controleer of de meetbron nieuwe berichten geeft voor " + ", ".join(stale) + "."
    return "ok", "De gekoppelde bronnen geven actuele metingen."


def _price_instruction(supplier, entity):
    if entity and entity.attributes.get("source_entity") == "sensor.vp_contracttarief":
        return "Controleer de Nord Pool-integratie, contractperiode en geldigheid van het bevestigde tariefblad.", NORDPOOL
    if supplier == "Zonneplan":
        return "Koppel je account aan Zonneplan One en kies de kwartiersensor met het forecast-attribuut.", ZONNEPLAN
    if supplier == "Tibber (EUR)":
        return "Koppel je woning aan Tibber en controleer de Tibber-adapter, woningnaam en prijsvaluta.", TIBBER
    return "Koppel de all-in prijssensor van je contract of configureer Nord Pool met je eigen tariefblad.", SETTINGS


def _planner_hint(reason):
    # Planner errors may contain deployment details. Do not copy raw endpoint URLs, tokens or exceptions.
    msg = reason.lower() if isinstance(reason, str) else ""
    if "401" in msg or "403" in msg:
        if "emhass" in msg:
            return "Controleer het EMHASS-API-token en voer het bij de planner opnieuw in.", SETTINGS
        return "Controleer het Home Assistant-token en de leesrechten voor de gekozen entiteiten.", SETTINGS
    if "historie" in msg or "huismeter" in msg:
        return "Controleer de huismeter en Recorder. Kies op een nieuwe installatie een eigen 24-uursprofiel.", SETTINGS
    if "kwartieren" in msg or "prognose" in msg:
        return "Controleer de volledige prijsdag en de verbruiks- en zonneprognoses in de planner.", SETTINGS
    if "soc" in msg or "acculading" in msg:
        return "Controleer of de gekoppelde SOC-bron verse waarden tussen 0 en 100% geeft.", SETTINGS
    if "home assistant:" in msg:
        return "Controleer het lokale Home Assistant-adres, de bereikbaarheid en het toegangstoken.", SETTINGS
    if "emhass:" in msg:
        return "Controleer of EMHASS draait en of Home Assistant het opgegeven API-adres kan bereiken.", EMHASS
    return "Richt EMHASS in en controleer de adressen en tokens in de wizard. De planner probeert elke vijf minuten opnieuw.", EMHASS


def _forecast_check(hass, planner, plan_ok):
    load, pv = _map(planner.get("load")), _map(planner.get("pv"))
    if plan_ok:
        return check("forecasts", "Verbruik en zon", "ok", "De planner heeft een actueel schema met de prognoses berekend.")
    if load.get("mode") == "history":
        load_sensor = hass.states.get(load.get("history_entity")) if isinstance(load.get("history_entity"), str) else None
        load_ok = alive(load_sensor) and load_sensor.attributes.get("unit_of_measurement") == "W"
    elif load.get("mode") == "slots":
        state = hass.states.get(load.get("entity")) if isinstance(load.get("entity"), str) else None
        load_ok = alive(state) and bool(state.attributes.get("slots"))
    else:
        profile = load.get("hourly_w")
        load_ok = (load.get("mode") == "hourly_profile" and isinstance(profile, list) and len(profile) == 24
                   and all(number(v) is not None and number(v) >= 0 for v in profile))
    if not load_ok:
        return check("forecasts", "Verbruik en zon", "ontbreekt",
                     "Kies een huismeter in watt met Recorder-historie, een prognose of 24 eigen uurwaarden.")
    if pv.get("mode") == "forecast_solar":
        entry_id = pv.get("config_entry")
        entry = hass.config_entries.async_get_entry(entry_id) if isinstance(entry_id, str) else None
        if not entry or entry.domain != "forecast_solar" or entry.state != "loaded":
            return check("forecasts", "Verbruik en zon", "ontbreekt",
                         "Koppel Forecast.Solar en selecteer de installatie, of kies een eigen prognose of geen zonnepanelen.",
                         "https://www.home-assistant.io/integrations/forecast_solar/")
    elif pv.get("mode") == "slots":
        state = hass.states.get(pv.get("entity")) if isinstance(pv.get("entity"), str) else None
        if not alive(state) or not state.attributes.get("slots"):
            return check("forecasts", "Verbruik en zon", "ontbreekt", "Koppel een actuele zonneprognose met kwartieren.")
    elif pv.get("mode") != "no_pv":
        return check("forecasts", "Verbruik en zon", "ontbreekt", "Kies je zonneprognose of geef aan dat je geen zonnepanelen hebt.")
    return check("forecasts", "Verbruik en zon", "ok", "De prognosebronnen zijn ingericht. Het eerstvolgende plan toetst de dekking.")


def check_installation(hass, *, config=None, now=None, daily_energy=None):
    """Observe HA state without calling services, opening files or contacting equipment."""
    now = time.time() if now is None else now
    settings = _map(config)
    get = hass.states.get
    try:
        tz = ZoneInfo(hass.config.time_zone)
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        tz = ZoneInfo("UTC")
    enabled = get("input_boolean.vp_control_enabled")
    armed = alive(enabled) and enabled.state == "on"
    selector = get("input_select.vp_price_source")
    supplier = selector.state if alive(selector) else None
    plan = get("sensor.vp_plan")
    session = get("input_text.vp_plan_session")
    start = timestamp(session.state) if alive(session) else None
    prices = get("sensor.vp_prices")
    plan_ok = _current_plan(plan, session, selector, prices, now)
    prices_ok = _full_price_day(prices, supplier, now, tz)
    packages = all(get(key) is not None for key in (
        "sensor.vp_soc", "sensor.vp_prices", "sensor.vp_plan", "input_select.vp_mode",
        "input_select.vp_price_source", "input_boolean.vp_control_enabled", "input_text.vp_plan_session",
        "input_text.vp_release_session"))
    checks = [check("packages", "Home Assistant-pakketten", "ok" if packages else "ontbreekt",
                    "De metingen, prijzen, planner en bediening zijn geladen." if packages else
                    "Plaats de projectbestanden, activeer de pakketmap, controleer de configuratie en herstart Home Assistant Core.")]
    required_files = ("vitapower/meters.yaml", "vitapower/hardware.yaml", "vitapower/prijsbronnen.yaml",
                      "vitapower/leveranciers.yaml", "planner/config.example.json")
    missing_files = [path for path in required_files if path in (settings.get("missing_files") or [])]
    if missing_files:
        checks.append(check("missing_files", "Bestanden uit de distributie", "ontbreekt",
                            "Plaats deze bestanden uit de ZIP in je HA-configuratiemap: " + ", ".join(missing_files) + "."))
    if settings.get("warnings"):
        checks.append(check("files", "Instelbestanden", "ontbreekt",
                            "Controleer de instelbestanden en de melding in de wizard voordat je opnieuw opslaat."))
    login_configured = settings.get("has_ha_token") is True and settings.get("has_emhass_token") is True
    if plan_ok:
        connection_status = "ok"
        connection_msg, connection_url = "De laatste geldige EMHASS-berekening is nog actueel.", SETTINGS
    elif settings and not login_configured:
        connection_status = "ontbreekt"
        connection_msg, connection_url = "Installeer of start EMHASS en vul de adressen en de tokens voor Home Assistant en EMHASS in.", EMHASS
    else:
        reason = plan.attributes.get("reason") if plan else None
        if isinstance(reason, str) and reason.startswith(("EMHASS:", "Home Assistant:")):
            connection_status = "ontbreekt"
            connection_msg, connection_url = _planner_hint(reason)
        else:
            connection_status = "wachten"
            connection_msg = ("Een verse berekening bevestigt de EMHASS-verbinding. "
                              "Controleer de andere openstaande stappen en wacht op de volgende berekening.")
            connection_url = SETTINGS
    checks.append(check("emhass", "EMHASS en toegang", connection_status, connection_msg, connection_url))
    state, action = _meter_problem(hass, ["soc"], now, age_override=300, since=start)
    checks.append(check("soc", "SOC voor de planning", state, action))
    if prices_ok:
        checks.append(check("prices", "Contractprijzen", "ok", "De geselecteerde leverancier heeft alle kwartieren van vandaag."))
    elif not supplier:
        checks.append(check("prices", "Contractprijzen", "ontbreekt", "Kies je leverancier bij de prijsbron van het pakket."))
    else:
        action, url = _price_instruction(supplier, prices)
        checks.append(check("prices", "Contractprijzen", "ontbreekt", action + " De volledige dag moet beschikbaar zijn.", url))
    checks.append(_forecast_check(hass, _map(settings.get("planner")), plan_ok))
    if not plan_ok:
        message, url = _planner_hint(plan.attributes.get("reason") if plan else None)
        if plan and plan.state == "ready":
            message, url = "Wacht op het nieuwe kwartierplan. Controleer de bronkeuze en de berekentijd als het plan verlopen blijft.", STATES
    else:
        message, url = "Er is een geldig plan voor dit kwartier en de gekozen leverancier.", STATES
    checks.append(check("plan", "Actueel kwartierplan", "ok" if plan_ok else "wachten", message, url))
    planning = list(checks)

    entries = hass.config_entries.async_entries("alphaess_modbus_vitapower")
    driver_ok = any(e.state == "loaded" for e in entries)
    checks.append(check("driver", "AlphaESS VitaPower (Modbus)", "ok" if driver_ok else "ontbreekt",
                        "De lokale Modbus-integratie is geladen." if driver_ok else
                        "Volg de driverinstallatie uit de ZIP, verbind de LAN-poort van de VitaPower en voeg de integratie toe met het lokale IP-adres.", DRIVER))
    state, action = _meter_problem(hass, ["grid", "voltage", "current"], now, since=start)
    if state == "ok":
        power, voltage, current = (get(METER_FIELDS[field][0]) for field in ("grid", "voltage", "current"))
        stamps = [timestamp(s.attributes.get("source_reported_ts")) for s in (power, voltage, current)]
        w, v, a = map(float, (power.state, voltage.state, current.state))
        if max(stamps) - min(stamps) > 0.6:
            state, action = "wachten", "De drie P1-berichten liggen meer dan 0,6 seconde uiteen. Kies metingen uit hetzelfde telegram."
        elif not (207 <= v <= 253 and a >= 0 and abs(w) <= (a + 1) * v):
            state, action = "wachten", "De P1-waarden vallen buiten de samenhang of spanning die dit eenfaseprofiel ondersteunt. Controleer de fase en eenheden."
    else:
        action += " Voeg zo nodig de integratie voor jouw P1-lezer toe bij Apparaten & diensten."
    checks.append(check("p1", "P1 op de accufase", state, action, INTEGRATIONS))
    state, action = _meter_problem(hass, ["battery", "confirmed", "soc"], now, since=start)
    checks.append(check("battery", "Accuvermogen en terugmelding", state, action))
    hardware = _map(settings.get("hardware"))
    advice = get("sensor.vp_control_advice")
    advice_ok = alive(advice) and number(advice.state) is not None
    writer_id = hardware.get("writer_number")
    writer = get(writer_id) if isinstance(writer_id, str) and writer_id else None
    marker = writer.attributes.get("opstartbeveiliging") if alive(writer) else None
    guarded = type(marker) in (int, float) and marker == 1 and number(writer.state) is not None
    checks.append(check("driver_guard", "Opstartbeveiliging van de driver", "ok" if guarded else "ontbreekt",
                        "Het setpoint meldt opstartbeveiliging 1." if guarded else
                        "Koppel het schrijfbare setpoint van de meegeleverde driver. Ontbreekt daarop opstartbeveiliging 1? Volg de upgrade-instructie en herstart Core.", DRIVER))
    voltage_id = hardware.get("inverter_voltage")
    voltage = get(voltage_id) if isinstance(voltage_id, str) and voltage_id else None
    v = number(voltage.state) if alive(voltage) else None
    at = timestamp(voltage.last_reported) if v is not None else None
    if v is None or voltage.attributes.get("unit_of_measurement") != "V":
        state, action = "ontbreekt", "Selecteer bij Lokale accubediening de netspanning van de omvormer zelf in volt, naast de aparte P1-fasespanning."
    elif not (207 <= v <= 253 and at is not None and start is not None and start <= at <= now and now - at <= 16):
        state, action = "wachten", "Laden wacht op een nieuwe omvormermeting tussen 207 en 253 V. Controleer de verbinding en de leeftijd van de meting (maximaal 16 seconden)."
    else:
        state, action = "ok", "De omvormer rapporteert een actuele AC-spanning voor de laadgrens van de accugroep."
    checks.append(check("inverter_voltage", "Omvormerspanning voor laden", state, action))
    missing_hw = []
    for key, label in HARDWARE_LABELS.items():
        eid = hardware.get(key)
        if not isinstance(eid, str) or not alive(get(eid)):
            missing_hw.append(label)
    alarms = [label for key, label in HARDWARE_LABELS.items() if key in
              ("battery_fault", "battery_warning", "inverter_fault", "system_fault")
              and isinstance(hardware.get(key), str) and alive(get(hardware[key]))
              and get(hardware[key]).state == "on"]
    if alarms:
        action = "Controleer de alarmmelding op de accu vóór de proef: " + ", ".join(alarms) + "."
    elif missing_hw:
        action = "Koppel of activeer de volgende entiteiten van dezelfde accu: " + ", ".join(missing_hw) + "."
    else:
        action = "De gekoppelde bedienings- en bewakingsentiteiten zijn beschikbaar."
    checks.append(check("hardware", "Bedienings- en bewakingsentiteiten", "ontbreekt" if (missing_hw or alarms) else "ok", action))
    unset = []
    for key, (label, low, high) in LIMITS.items():
        s = get(key)
        value = number(s.state) if alive(s) else None
        if value is None or not low < value <= high:
            unset.append(label)
    checks.append(check("limits", "Installatiegrenzen", "ontbreekt" if unset else "ok",
                        "Vul je eigen grenzen in bij de pakkethelpers voor " + ", ".join(unset) + "." if unset else
                        "De vier lokale stroom- en vermogensgrenzen zijn ingesteld.", STATES))
    checks.append(check("advice", "Regeladvies", "ok" if advice_ok else "wachten",
                        "Een numeriek regeladvies is beschikbaar." if advice_ok else
                        "Controleer de tijdstippen van de P1-metingen, de BMS-grenzen en de storingssignalen. Bij Automatisch is een geldig plan nodig.", STATES))
    release = get("input_text.vp_release_session")
    released = (guarded and start is not None and 0 < start <= now and alive(release)
                and release.state == session.state and start <= release.last_changed.timestamp() <= now)
    mode = get("input_select.vp_mode")
    if armed and released and alive(mode) and mode.state == "Automatisch" and plan_ok:
        started = timestamp(plan.attributes.get("solve_started_at"))
        eligible = started >= max(s.last_changed.timestamp() for s in (release, enabled, mode))
    else:
        eligible = True
    if not released:
        action = "Controleer of de accu bereikbaar is. De regeling wacht op een fysieke nulopdracht en vrijgave uit deze Core-sessie."
    elif not eligible:
        action = "De accu is vrijgegeven. Wacht op een berekening na de vrijgave en de laatste omschakeling naar Automatisch."
    else:
        action = "De driver heeft in deze Core-sessie een neutrale stand bevestigd."
    checks.append(check("release", "Vrijgave na de herstart", "ok" if released and eligible else ("wachten" if armed else "optioneel"), action))
    counters = daily_energy or dict.fromkeys(DAILY_ENERGY)
    available = all(eid and alive(get(eid)) and number(get(eid).state) is not None
                    and get(eid).attributes.get("unit_of_measurement") == "kWh" for eid in counters.values())
    checks.append(check("daily_energy", "Dagtellers van de accu", "ok" if available else "optioneel",
                        "De gekoppelde accu rapporteert geladen AC-energie (inclusief zonneoverschot) en ontladen energie in kWh." if available else
                        "Voor de optionele dagkaart: koppel het schrijfbare setpoint en controleer bij hetzelfde apparaat de twee ingeschakelde dagtellers (kWh).", DRIVER))
    checks.append(check("switch", "Fysieke bediening", "ok" if armed else "optioneel",
                        "De hoofdschakelaar staat aan. Controleer de fysieke terugmelding op het dashboard." if armed else
                        "De hoofdschakelaar staat uit. Bekijk eerst het plan en volg de ingebruiknameproef."))
    pending = [c for c in checks if c["status"] in ("ontbreekt", "wachten")]
    # Concrete missing dependencies are more helpful than a "waiting for plan" symptom.
    pending.sort(key=lambda item: item["status"] != "ontbreekt")
    planning_missing = any(c["status"] != "ok" for c in planning)
    if planning_missing or (armed and pending):
        status, summary = "ontbreekt", "De installatie vraagt nog aandacht."
    elif not armed or pending:
        status, summary = "proefbedrijf", "Het kwartierplan is gereed voor gebruik in proefbedrijf."
    else:
        status, summary = "gereed", "De planner en de lokale regeling leveren actuele gegevens."
    return {"status": status, "summary": summary, "next_step": pending[0]["action"] if pending else
            ("Controleer het bevestigde en gemeten accuvermogen op je dashboard." if armed else
             "Controleer de aansluiting en voer de eerste fysieke proef uit wanneer je daarvoor klaar bent."),
            "checks": checks, "daily_energy": counters}
