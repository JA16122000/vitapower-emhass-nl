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
DRIVER = SETTINGS
EMHASS = "https://emhass.readthedocs.io/en/stable/installation_methods.html"
EMHASS_REPOSITORY = ("https://my.home-assistant.io/redirect/supervisor_add_addon_repository/"
                     "?repository_url=https%3A%2F%2Fgithub.com%2Fdavidusb-geek%2Femhass-add-on")
SETUP_FLOW = "https://my.home-assistant.io/redirect/config_flow_start/?domain="
ZONNEPLAN = ("https://my.home-assistant.io/redirect/marketplace_repository/"
             "?owner=fsaris&repository=home-assistant-zonneplan-one&category=integration")
METER_HELP = "https://github.com/JA16122000/vitapower-emhass-nl/blob/main/docs/onderdelen.md#p1-meter"
TIBBER = SETUP_FLOW + "tibber"
NORDPOOL = SETUP_FLOW + "nordpool"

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
    window = (None not in (started, generated, until) and
              ((quarter <= started <= generated < until and until == quarter + 900 and now < until)
               or (until == quarter and quarter - 90 <= started <= generated < quarter
                   and quarter <= now < quarter + 60)))
    return (a.get("valid") is True and a.get("session_id") == session.state
            and source.state == a.get("price_source") == prices.attributes.get("source")
            and None not in (boot, started, generated, selected, updated)
            and timestamp(a.get("prices_updated_at")) == updated
            and window and 0 < boot <= started and max(selected, updated) <= started <= generated <= now
            and len(slots) == 1 and timestamp(slots[0].get("start")) == quarter
            and timestamp(slots[0].get("end")) == quarter + 900 and slots[0].get("band") in ("low", "middle", "high")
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


def _meter_problem(hass, fields, now, age_override=None, since=None, require_report=False):
    missing, stale, not_reported = [], [], []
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
        elif require_report:
            reported = timestamp(getattr(state, "last_reported", None))
            if reported is None or not 0 <= now - reported <= (age_override or age):
                not_reported.append(label)
    if missing:
        return "ontbreekt", "Koppel of controleer " + ", ".join(missing) + " in de wizard bij Meetbronnen."
    if stale or not_reported:
        problems = []
        if stale:
            problems.append("Geen geldige recente brontijd voor " + ", ".join(stale) + ".")
        if not_reported:
            problems.append("Home Assistant mist een recente melding voor " + ", ".join(not_reported) + ".")
        if age_override:
            problems.append(f"Maximale leeftijd {age_override} seconden.")
        return "wachten", " ".join(problems)
    return "ok", "De gekoppelde bronnen geven actuele metingen."


def _integration_step(hass, domain, label, setup, target, configured):
    """Use an existing entry, including disabled or failed setups, before suggesting a new one."""
    entries = [entry for entry in hass.config_entries.async_entries(domain)
               if getattr(entry, "source", None) != "ignore"]
    if any(entry.state.value == "loaded" for entry in entries):
        return configured, SETTINGS
    if entries:
        return (f"Open de bestaande koppeling {label} en controleer de status.",
                f"{INTEGRATIONS}/integration/{domain}")
    return setup, target


def _price_instruction(hass, supplier, entity, settings):
    source = _map(_map(settings.get("price_profiles")).get(supplier)).get("entity")
    if not source and entity and entity.attributes.get("source") == supplier:
        source = entity.attributes.get("source_entity")
    if source == "sensor.vp_contracttarief":
        return _integration_step(hass, "nordpool", "Nord Pool",
                                 "Voeg Nord Pool toe voor je Nederlandse tariefblad.", NORDPOOL,
                                 "Selecteer de Nord Pool-koppeling en controleer de geldigheid van je tariefblad.")
    if supplier == "Zonneplan" and source in (None, "", "sensor.zonneplan_current_quarter_hourly_electricity_tariff"):
        return _integration_step(hass, "zonneplan_one", "Zonneplan",
                                 "Open Zonneplan in de Marktplaats en koppel je account.", ZONNEPLAN,
                                 "Kies je Zonneplan-kwartiersensor met het forecast-attribuut.")
    if supplier == "Tibber (EUR)" and source in (None, "", "sensor.vp_tibber_raw"):
        return _integration_step(hass, "tibber", "Tibber",
                                 "Open de Tibber-installatie en koppel je woning.", TIBBER,
                                 "Selecteer je bestaande Tibber-woning en de bijbehorende prijssensor in de wizard.")
    return "Koppel de all-in prijssensor van je contract of kies het Nederlandse tariefblad in de wizard.", SETTINGS


def _emhass_setup(hass, settings):
    if settings.get("has_ha_token") or settings.get("has_emhass_token"):
        return "Vul de ontbrekende tokens voor de bestaande plannerverbinding in bij EMHASS en prognoses.", SETTINGS
    if "hassio" in getattr(hass.config, "components", ()):
        return ("Draait EMHASS al? Vul het adres en beide tokens in bij EMHASS en prognoses. "
                "Anders opent de link de app-repository. Voeg deze toe, installeer EMHASS en kies Starten.", EMHASS_REPOSITORY)
    return ("Koppel een bestaande EMHASS-server en vul beide tokens in bij EMHASS en prognoses. "
            "De installatiehandleiding beschrijft ook EMHASS als aparte dienst voor Home Assistant Container.", EMHASS)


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
        if not entry or entry.domain != "forecast_solar" or entry.state.value != "loaded":
            action, url = _integration_step(
                hass, "forecast_solar", "Forecast.Solar",
                "Voeg Forecast.Solar toe voor de gekozen zonneprognose, of kies in de wizard een andere bron.",
                SETUP_FLOW + "forecast_solar", "Selecteer je bestaande Forecast.Solar-installatie in de wizard.")
            return check("forecasts", "Verbruik en zon", "ontbreekt", action, url)
    elif pv.get("mode") == "solcast":
        sources = pv.get("entities", [])
        if not sources or any(not alive(state := hass.states.get(e)) or not state.attributes.get("detailedForecast")
                              for e in sources):
            return check("forecasts", "Verbruik en zon", "ontbreekt",
                         "Koppel Solcast PV Forecast, zet de halfuurdetails aan en kies de dagsensoren.",
                         "https://github.com/BJReplay/ha-solcast-solar")
    elif pv.get("mode") == "slots":
        state = hass.states.get(pv.get("entity")) if isinstance(pv.get("entity"), str) else None
        if not alive(state) or not state.attributes.get("slots"):
            return check("forecasts", "Verbruik en zon", "ontbreekt", "Koppel een actuele zonneprognose met kwartieren.")
    elif pv.get("mode") != "no_pv":
        return check("forecasts", "Verbruik en zon", "ontbreekt", "Kies je zonneprognose of geef aan dat je geen zonnepanelen hebt.")
    return check("forecasts", "Verbruik en zon", "ok", "De prognosebronnen zijn ingericht. Het eerstvolgende plan toetst de dekking.")


def _monitor_report(hass, daily_energy, reader=None):
    entries = [entry for entry in hass.config_entries.async_entries("alphaess_modbus_vitapower")
               if getattr(entry, "source", None) != "ignore"]
    loaded = any(entry.state.value == "loaded" for entry in entries)
    summary = "Je hebt het statusdashboard gekozen."
    if reader:
        summary = "Alleen uitlezen zonder EMHASS"
    if reader and any(entry.data.get("read_only") is not True for entry in entries):
        item = check("driver", "Controleer de bestaande koppeling", "wachten",
                     "De bestaande koppeling is niet ingesteld voor alleen uitlezen. De wizard heeft die niet gewijzigd.",
                     f"{INTEGRATIONS}/integration/alphaess_modbus_vitapower")
    elif reader and not entries:
        if reader.get("read_only_pending"):
            action = "Controleer de configuratie en herstart Home Assistant. De accu wordt bij het opstarten gekoppeld."
        elif reader.get("read_only_error") == "not_a_vitapower":
            action = "Op dit adres is geen VitaPower gevonden. Kies Opnieuw configureren en controleer het IP-adres."
        else:
            action = ("Koppelen is niet gelukt. Controleer het IP-adres en de vrije Modbus-verbinding. "
                      "Kies Opnieuw configureren in de installatiehulp.")
        item = check("driver", "VitaPower installatiehulp", "wachten", action)
    elif entries and not loaded:
        item = check("driver", "Bestaande VitaPower-koppeling", "wachten",
                     "Open je bestaande VitaPower-koppeling en controleer de verbindingsstatus.",
                     f"{INTEGRATIONS}/integration/alphaess_modbus_vitapower")
    else:
        item = check("driver", "VitaPower-metingen", "ok" if loaded else "optioneel",
                     "De lokale VitaPower-koppeling is geladen. Beschikbare metingen verschijnen op je dashboard."
                     if loaded else "Accumetingen verschijnen zodra je lokale VitaPower-koppeling gegevens levert.")
    pending = item["status"] == "wachten"
    return {"status": "meekijken", "summary": summary,
            "next_step": item["action"], "next_title": item["label"] if pending else None,
            "next_url": item["url"] if pending else None, "checks": [item], "confirmed_profile": None,
            "daily_energy": daily_energy or dict.fromkeys(DAILY_ENERGY)}


def check_installation(hass, *, config=None, now=None, daily_energy=None, installation_mode=None,
                       supported_profiles=(), reader=None):
    """Observe HA state without calling services, opening files or contacting equipment."""
    if installation_mode == "monitor":
        return _monitor_report(hass, daily_energy, reader)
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
                    "Wil je gaan plannen? Kies in de installatiehulp ‘Planning en lokale sturing voorbereiden’. "
                    "De wizard plaatst de pakketmap. Controleer daarna de configuratie en herstart Home Assistant Core.")]
    required_files = ("vitapower/meters.yaml", "vitapower/hardware.yaml", "vitapower/prijsbronnen.yaml",
                      "vitapower/leveranciers.yaml", "planner/config.example.json")
    missing_files = [path for path in required_files if path in (settings.get("missing_files") or [])]
    if missing_files:
        checks.append(check("missing_files", "Bestanden uit de distributie", "ontbreekt",
                            "Gebruik de installatiehulp om de pakketbestanden te plaatsen of bij te werken. Ontbrekend: "
                            + ", ".join(missing_files) + "."))
    if settings.get("warnings"):
        checks.append(check("files", "Instelbestanden", "ontbreekt",
                            "Controleer de instelbestanden en de melding in de wizard voordat je opnieuw opslaat."))
    login_configured = settings.get("has_ha_token") is True and settings.get("has_emhass_token") is True
    if plan_ok:
        connection_status = "ok"
        connection_msg, connection_url = "De laatste geldige EMHASS-berekening is nog actueel.", SETTINGS
    elif settings and not login_configured:
        connection_status = "ontbreekt"
        connection_msg, connection_url = _emhass_setup(hass, settings)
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
        action, url = _price_instruction(hass, supplier, prices, settings)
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

    hardware = _map(settings.get("hardware"))
    profile = hardware.get("installation_profile")
    planner_profile = _map(_map(settings.get("planner")).get("model")).get("installation_profile")
    confirmed_profile = (profile if isinstance(profile, str) and profile in supported_profiles
                         and profile == planner_profile == settings.get("confirmed_profile")
                         and not settings.get("profile_change_pending") else None)
    shadow = profile == planner_profile == "monitor_only"
    mode = get("input_select.vp_mode")
    if settings.get("profile_change_pending"):
        state = "ontbreekt"
        action = "De profielwijziging is nog niet bevestigd. Controleer het profiel en sla het opnieuw op in de wizard."
    elif shadow:
        state = "ontbreekt" if armed else "optioneel"
        action = ("Deze opstelling is ingesteld op meekijken. Zet de fysieke hoofdschakelaar uit."
                  if armed else "Deze opstelling is ingesteld op meekijken en plannen.")
    elif settings.get("phase_channels_missing"):
        state = "ontbreekt"
        action = "Kies de originele kanalen voor vermogen, spanning en stroom van dezelfde HomeWizard P1 en accufase."
    elif confirmed_profile is None:
        state = "ontbreekt"
        action = ("Open de installatiehulp en bevestig het installatieprofiel voor je accu en aansluiting. "
                  "Sla het op voor zowel de bediening als de planner.")
    elif alive(mode) and mode.state == "Automatisch" and plan_ok and plan.attributes.get("installation_profile") != profile:
        state = "wachten"
        action = "Wacht op een nieuw kwartierplan met het opgeslagen installatieprofiel. Controleer bij aanhoudende afwijking de wizard."
    else:
        state, action = "ok", "De bediening en de planner gebruiken hetzelfde bevestigde installatieprofiel."
    profile_check = check("installation_profile", "Installatieprofiel", state, action)
    checks.append(profile_check)

    entries = [entry for entry in hass.config_entries.async_entries("alphaess_modbus_vitapower")
               if getattr(entry, "source", None) != "ignore"]
    driver_ok = any(e.state.value == "loaded" for e in entries)
    checks.append(check("driver", "AlphaESS VitaPower (Modbus)", "ok" if driver_ok else "ontbreekt",
                        "De lokale Modbus-integratie is geladen." if driver_ok else
                        ("Controleer de bestaande VitaPower-koppeling bij Apparaten & diensten."
                         if entries else "Open de installatiehulp en kies de beveiligde Modbus-driver als je de accubediening wilt overdragen."),
                        f"{INTEGRATIONS}/integration/alphaess_modbus_vitapower" if entries else DRIVER))
    writer_id = hardware.get("writer_number")
    writer = get(writer_id) if isinstance(writer_id, str) and writer_id else None
    driver = writer.attributes.get("driver") if writer is not None else None
    nl = isinstance(driver, str) and driver.startswith("VitaPower NL ")
    state, action = _meter_problem(hass, ["grid", "voltage", "current"], now, since=start,
                                   age_override=5 if nl else 10, require_report=nl)
    if state == "ok":
        power, voltage, current = (get(METER_FIELDS[field][0]) for field in ("grid", "voltage", "current"))
        stamps = [timestamp(s.attributes.get("source_reported_ts")) for s in (power, voltage, current)]
        w, v, a = map(float, (power.state, voltage.state, current.state))
        if max(stamps) - min(stamps) > 0.6:
            state, action = "wachten", "De drie P1-berichten liggen meer dan 0,6 seconde uiteen. Kies metingen uit hetzelfde telegram."
        elif not 207 <= v <= 253:
            state, action = "wachten", "De P1-spanning valt buiten 207–253 V. Controleer de spanning en de geselecteerde accufase."
        elif a < 0 or (nl and a > 100):
            state, action = "wachten", "De gemeten fasestroom valt buiten het bereik van de P1-controle."
        elif abs(w) > (a + 1) * v:
            state = "wachten"
            action = ("Het P1-vermogen past niet bij stroom en spanning. Ook één API-respons kan kanalen uit "
                      "verschillende meetmomenten bevatten. Kies vermogen, stroom en spanning van dezelfde accufase; "
                      "bij één fase bij voorkeur de drie L1-kanalen. Controleer bij eigen REST-sensoren ook de JSON-velden. "
                      "De sturing wacht op consistente metingen; de beveiligingsgrenzen blijven gelden.")
    meter_url = SETTINGS
    if state == "ontbreekt":
        mapped = _map(settings.get("meters"))
        p1_ids = [_map(mapped.get(key)).get("entity") for key in ("grid", "current", "voltage")]
        if not any(isinstance(eid, str) and get(eid) is not None for eid in p1_ids):
            action += " Gebruik je bestaande P1-lezer of open de keuzelijst voor jouw type meter."
            meter_url = "/local/vitapower-hulp/index.html#onderdelen" if packages else METER_HELP
    checks.append(check("p1", "P1 op de accufase", state, action, meter_url))
    state, action = _meter_problem(hass, ["battery", "confirmed", "soc"], now, since=start)
    checks.append(check("battery", "Accuvermogen en terugmelding", state, action))
    advice = get("sensor.vp_control_advice")
    advice_ok = alive(advice) and number(advice.state) is not None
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
    if armed and released and alive(mode) and mode.state == "Automatisch" and plan_ok:
        started = timestamp(plan.attributes.get("solve_started_at"))
        eligible = started >= max(s.last_changed.timestamp() for s in (release, enabled, mode))
    else:
        eligible = True
    if not released:
        action = "Controleer of de accu bereikbaar is. De regeling wacht op een fysieke nulopdracht en vrijgave uit deze Core-sessie."
    elif not eligible:
        action = "De opstartcontrole is geslaagd. Wacht op een nieuw plan na het inschakelen of terugkeren naar Automatisch."
    else:
        action = "De driver heeft in deze Core-sessie een neutrale stand bevestigd."
    checks.append(check("release", "Vrijgave na de herstart", "ok" if released and eligible else ("wachten" if armed else "optioneel"), action))
    counters = daily_energy or dict.fromkeys(DAILY_ENERGY)
    available = all(eid and alive(get(eid)) and number(get(eid).state) is not None
                    and get(eid).attributes.get("unit_of_measurement") == "kWh" for eid in counters.values())
    checks.append(check("daily_energy", "Dagtellers van de accu", "ok" if available else "optioneel",
                        "De gekoppelde accu rapporteert geladen AC-energie (inclusief zonneoverschot) en ontladen energie in kWh." if available else
                        "Voor de optionele dagkaart: koppel het schrijfbare setpoint en controleer bij hetzelfde apparaat de twee ingeschakelde dagtellers (kWh).", DRIVER))
    paused = get("input_boolean.vp_control_paused")
    recovering = armed and alive(paused) and paused.state == "on"
    if recovering:
        retry = get("input_datetime.vp_control_recovery_after")
        deadline = number(retry.attributes.get("timestamp")) if alive(retry) else None
        remaining = max(0, int(deadline - now + 0.999)) if deadline is not None else None
        wait = f" De wachttijd duurt nog minimaal {remaining} seconden." if remaining else ""
        checks.append(check("control_recovery", "Automatisch herstel van sturing", "wachten",
                            "Je hoofdschakelaar staat aan; de uitvoering is tijdelijk gepauzeerd. "
                            "De regeling hervat na bevestigde fysieke vrijgave en twintig seconden geldige "
                            "metingen en regelvoorwaarden." + wait, STATES))
    checks.append(check("switch", "Fysieke bediening", "ok" if armed else "optioneel",
                        "De hoofdschakelaar staat aan. Controleer de fysieke terugmelding op het dashboard." if armed else
                        "De hoofdschakelaar staat uit. Bekijk eerst het plan en volg de ingebruiknameproef."))
    if shadow and not armed:
        checks = [*planning, profile_check]
    pending = [c for c in checks if c["status"] in ("ontbreekt", "wachten")]
    # Concrete missing dependencies are more helpful than a "waiting for plan" symptom.
    pending.sort(key=lambda item: item["status"] != "ontbreekt")
    planning_missing = any(c["status"] != "ok" for c in planning)
    if recovering and not planning_missing and all(c["status"] != "ontbreekt" for c in pending):
        status, summary = "wachten", "De sturing is tijdelijk gepauzeerd en controleert het automatische herstel."
    elif (armed and not planning_missing and released and not eligible
          and len(pending) == 1 and pending[0]["id"] == "release"
          and 0 <= now - mode.last_changed.timestamp() <= 30):
        # A still valid plan can predate the switch back to automatic.
        # Keep the eligibility check pending until the new plan arrives.
        status, summary = "wachten", "De planner rekent opnieuw na de overgang naar Automatisch."
    elif planning_missing or (armed and pending):
        status, summary = "ontbreekt", "De installatie vraagt nog aandacht."
    elif not armed or pending:
        status, summary = "proefbedrijf", "Het kwartierplan is gereed voor gebruik in proefbedrijf."
    else:
        status, summary = "gereed", "De planner en de lokale regeling leveren actuele gegevens."
    return {"status": status, "summary": summary, "next_step": pending[0]["action"] if pending else
            ("Je kunt de kwartierplanning op het dashboard volgen." if shadow else
             "Controleer het bevestigde en gemeten accuvermogen op je dashboard." if armed else
             "Controleer de aansluiting en voer de eerste fysieke proef uit wanneer je daarvoor klaar bent."),
            "next_title": pending[0]["label"] if pending else None, "next_url": pending[0]["url"] if pending else None,
            "checks": checks, "daily_energy": counters, "confirmed_profile": confirmed_profile}
