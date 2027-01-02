"""Guided, resumable preparation of a single VitaPower installation."""
from __future__ import annotations

import math
import re
from ipaddress import IPv4Address, IPv4Network
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import probatio as vol
from homeassistant.config_entries import ConfigFlow, SOURCE_RECONFIGURE
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, selector as sel

from . import async_invalidate_profile
from .reserve import RANGES, settings, validated
from .const import DOMAIN, DRIVER, GUARDS, HARDWARE, LIMITS, METER_DRIVER_KEYS, METER_UNITS, TITLE
from .diagnose import check_installation, daily_energy_entities
from .phase_meter import phase_choices, phase_sources
from .emhass_app import APP_SLUG, async_emhass_status
from .marketplace_config import REPOSITORY, manual_yaml
from .setup_files import FUSE_RATINGS, INSTALLATION_PROFILES, ConfigConflict, preview_settings, read_settings


FORM_LINKS = {
    "user": {"guide_url": REPOSITORY+"#readme"},
    "install": {
        "files_url": REPOSITORY+"/releases/download/v2027.1.0b10/Home-Assistant-installatie.zip",
        "tools_url": "https://my.home-assistant.io/redirect/tools_yaml/",
        "card_url": "https://github.com/cataseven/Statistics-Graph-Chart-Card",
    },
    "forecasts": {
        "solcast_url": "https://my.home-assistant.io/redirect/marketplace_repository/?owner=BJReplay&repository=ha-solcast-solar&category=integration",
        "solcast_account_url": "https://toolkit.solcast.com.au/account"
    },
    "emhass_retry": {"emhass_url": "https://github.com/davidusb-geek/emhass-add-on"},
}


def choice(options):
    items = [{"value": k, "label": v} for k, v in options.items()] if isinstance(options, dict) else options
    return sel.SelectSelector({"options": items, "mode": "dropdown"})


def translated_choice(key, options):
    return sel.SelectSelector({"options": options, "translation_key": key, "mode": "dropdown"})


def entity(domain="sensor", driver=False):
    return sel.EntitySelector({"filter": {"domain": domain, **({"integration": DRIVER} if driver else {})}})


def opt(name, suggested=None):
    hints = {"suggested_value": suggested} if suggested is not None and suggested != "" else {}
    return vol.Optional(name, description=hints)


def num(lo, hi, step=1, unit=None):
    return sel.NumberSelector({"min": lo, "max": hi, "step": step, "mode": "box",
                               **({"unit_of_measurement": unit} if unit else {})})


def valid_url(value):
    try:
        parts = urlsplit(value)
        return bool(parts.scheme in ("http", "https") and parts.hostname and not parts.username and
                    not parts.password and not parts.query and not parts.fragment)
    except (TypeError, ValueError):
        return False


def matches_source(item, domain, key):
    return (item is not None and getattr(item,"platform",None) == DRIVER
            and getattr(item,"domain",None) == domain and not getattr(item,"disabled_by",True)
            and (getattr(item,"translation_key",None) == key
                 or (getattr(item,"unique_id",None) or "").endswith("_" + key)))


def state_value(hass, entity_id, unit=None):
    state = hass.states.get(entity_id) if entity_id else None
    if not state or state.state in ("unknown", "unavailable") or state.attributes.get("restored"):
        return None
    if unit and state.attributes.get("unit_of_measurement") not in unit:
        return None
    return state


class VitaPowerFlow(ConfigFlow, domain=DOMAIN):
    """Create an installation checklist or prepare settings without arming the controller."""
    VERSION = 1

    def __init__(self):
        self.before = {}
        self.edits = {}
        self.helpers = {}
        self.review = None
        self.load_error = False
        self.install_mode = None
        self.emhass_origin = None
        self.emhass_source_chosen = False
        self.emhass_status = None
        self.phase_conflict_meter = None
        self.shadow_capacity = None
        self.reserve_config = None
        self.ev_config = None
        self.planning_only = False
        self.export_mode = "keep"

    def _path(self):
        return Path(self.hass.config.path())

    def _editing(self):
        return self._get_reconfigure_entry() if self.source == SOURCE_RECONFIGURE else None

    def _busy(self):
        return any(self.hass.states.is_state(key, "on") for key in GUARDS)

    def _installation_busy(self):
        if self._busy():
            return True
        # Absence is normal on a first installation. An existing controller in an
        # indeterminate state must not be modified during a reload or recovery.
        return any(state.state != "off" or state.attributes.get("restored")
                   for key in GUARDS if (state := self.hass.states.get(key)) is not None)

    def _driver_busy(self):
        if self._installation_busy():
            return True
        # Never reconfigure while dispatch is active or unknown.
        for item in er.async_get(self.hass).entities.values():
            if matches_source(item, "binary_sensor", "dispatch_active"):
                state = self.hass.states.get(item.entity_id)
                if state is None or state.state != "off" or state.attributes.get("restored"):
                    return True
        return False

    def _form(self, step, fields, errors=None, **notes):
        return self.async_show_form(step_id=step, data_schema=vol.Schema(fields),
                                    errors=errors or {}, description_placeholders={**FORM_LINKS.get(step, {}), **notes})


    def _finish(self, entry_data=None):
        editing = self._editing()
        if editing:
            if entry_data is None:
                return self.async_abort(reason="status_saved")
            data = {**editing.data, **entry_data}
            if "driver" in entry_data:
                # Only an explicitly paired replacement can retire old transaction
                # markers. A settings-only edit must preserve an interrupted hold.
                for key in ("auto_update_enabled", "show_beta_releases", "auto_update_prereleases",
                            "release_update_pending", "release_update_resume", "release_update_applied",
                            "legacy_update_guard", "read_only_pending", "read_only_error"):
                    data.pop(key, None)
                data["pending_helpers"] = {}
            if "pending_helpers" in entry_data and "driver" not in entry_data:
                data["pending_helpers"] = {**editing.data.get("pending_helpers", {}), **entry_data["pending_helpers"]}
            return self.async_update_reload_and_abort(editing, data=data)
        data = entry_data or {}
        if data.get("read_only"):
            return self.async_create_entry(title=TITLE, data=data, description="read_only")
        return self.async_create_entry(title=TITLE, data=data)

    def _writable_driver(self):
        entry = self._editing()
        return bool(entry and (entry.data.get("driver") or {}).get("read_only") is False
                    and not entry.data.get("release_update_pending") and not entry.data.get("release_update_resume")
                    and not entry.data.get("read_only") and entry.data.get("installation_mode") == "guided")

    async def async_step_user(self, user_input=None):
        if not self._editing():
            await self.async_set_unique_id(DOMAIN)
            self._abort_if_unique_id_configured()
        editing = self._editing()
        if user_input is None:
            try:
                self.before = await self.hass.async_add_executor_job(
                    read_settings, self._path(), editing.data if editing else {})
            except (OSError, ValueError):
                self.load_error = True
        route = user_input and user_input["route"]
        configured = bool(self.before.get("suppliers")) and not self.load_error
        err = {}
        can_ev = (configured and editing and editing.data.get("installation_mode") == "guided"
                  and not editing.data.get("read_only") and not editing.data.get("profile_change_pending")
                  and self.before.get("confirmed_profile") in INSTALLATION_PROFILES)
        can_shadow = (configured and self.before.get("hardware", {}).get("installation_profile") == "monitor_only"
                      and not self.before.get("profile_change_pending")
                      and self.before.get("planner", {}).get("model", {}).get("installation_profile") in (None, "monitor_only"))
        if route == "status":
            return self._finish()
        if route and self._installation_busy():
            err = {"base": "busy"}
        elif route == "read_only" and not self._writable_driver():
            return await self.async_step_read_only()
        elif route == "driver" and configured:
            return await self.async_step_driver()
        elif route == "observations":
            return await self.async_step_observations()
        elif route == "ev_priority" and can_ev:
            return await self.async_step_ev_priority()
        elif route == "shadow" and can_shadow:
            self.planning_only = True
            self.edits["planning_only"] = True
            return await self.async_step_monitor_meters()
        elif route == "guided" and configured and self._writable_driver():
            self.install_mode = "guided"
            return await self.async_step_installation_profile()
        elif route in ("guided", "manage", "monitor"):
            self.install_mode = "monitor" if route == "monitor" else "guided"
            return await self.async_step_install()
        counters = daily_energy_entities(er.async_get(self.hass), self.before)
        checks = check_installation(self.hass, config=self.before, daily_energy=counters,
                                    installation_mode=editing.data.get("installation_mode") if editing else None,
                                    supported_profiles=INSTALLATION_PROFILES,
                                    reader=editing.data if editing and editing.data.get("read_only") else None)
        # Include actionable items; do not dump HA states or credentials into the form.
        issues = [item for item in checks["checks"] if item["status"] not in ("ok", "optioneel")]
        findings = "\n".join(f"- **{i['label']}** — {i['action']} [Open]({i['url']})" for i in issues) or checks["summary"]
        routes = ["guided", "monitor", "status", "observations"]
        if not self._writable_driver():
            routes.insert(0, "read_only")
        if can_shadow:
            routes.insert(1, "shadow")
        if can_ev:
            routes.insert(1, "ev_priority")
        if configured:
            routes.extend(["driver", "manage"])
        fields = {vol.Required("route", default=routes[0]): translated_choice(
            "existing_route" if configured else "new_route", routes)}
        return self._form("user", fields, err, checks=findings)

    async def async_step_reconfigure(self, user_input=None):
        return await self.async_step_user(user_input)

    async def async_step_read_only(self, user_input=None):
        return await self._pair(True, user_input)

    async def async_step_driver(self, user_input=None):
        return await self._pair(False, user_input)

    async def _pair(self, read_only, user_input):
        """One explicit probe. No package install, registry changes or remote command."""
        editing = self._editing()
        if self.load_error or self._driver_busy():
            return self.async_abort(reason="driver_busy")
        if read_only and self._writable_driver():
            return self.async_abort(reason="read_only_existing")
        if not read_only and not self.before.get("suppliers"):
            self.install_mode = "guided"
            return await self.async_step_install()
        driver = (editing.data.get("driver") or {}) if editing else {}
        host = driver.get("host", "")
        errors = {}
        if user_input is not None:
            try:
                address = IPv4Address(str(user_input.get("host", "")).strip())
                if not any(address in IPv4Network(net) for net in
                           ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
                    raise ValueError
                host = str(address)
            except ValueError:
                errors["host"] = "read_only_address"
            if user_input.get("confirm") is not True:
                errors["confirm"] = "read_only_confirm"
            if not errors:
                from .driver import async_probe, check_available

                try:
                    paired = await async_probe(self.hass, host, read_only=read_only, entry=editing)
                    check_available(self.hass, entry=editing)
                except HomeAssistantError as exc:
                    errors["base"] = str(exc) if str(exc) in {
                        "driver_conflict", "not_a_vitapower", "invalid_endpoint", "identity_mismatch"
                    } else "cannot_connect"
                else:
                    if self._driver_busy():
                        return self.async_abort(reason="driver_busy")
                    return self._finish({"driver": paired, "installation_mode": "monitor" if read_only else "guided",
                                         "read_only": read_only, "confirmed_profile": None,
                                         "pending_helpers": {}, "profile_change_pending": False})
        return self._form("read_only" if read_only else "driver", {
            vol.Required("host", description={"suggested_value": host} if host else {}): sel.TextSelector(),
            vol.Required("confirm", default=False): sel.BooleanSelector(),
        }, errors)

    async def async_step_install(self, user_input=None):
        """Offer manual merge examples. The wizard never edits the owner's configuration."""
        if self._installation_busy():
            return self.async_abort(reason="driver_busy")
        if user_input and user_input.get("confirm") is True:
            if self.install_mode == "monitor":
                return self._finish(None if self._editing() else {"installation_mode": "monitor"})
            try:
                self.before = await self.hass.async_add_executor_job(read_settings, self._path())
            except (OSError, ValueError):
                return self.async_abort(reason="cannot_read")
            if self.before.get("suppliers") and not self.before.get("missing_files"):
                if self._writable_driver():
                    return await self.async_step_installation_profile()
                return await self.async_step_driver()
            errors = {"base": "manual_files"}
        else:
            errors = {"base": "confirm"} if user_input else {}
        return self._form("install", {vol.Required("confirm", default=False): sel.BooleanSelector()},
                          errors, yaml=manual_yaml(self.install_mode))

    async def async_step_observations(self, user_input=None):
        """Explicit inputs for virtual readouts, separate from any physical controller."""
        editing = self._editing()
        previous = editing.data.get("observations", {}) if editing else {}
        values = previous if user_input is None else user_input
        sources = ("battery", "soc", "soh", "grid", "current", "voltage", "plan", "prices")
        fields = {opt(key, values.get(key)): entity() for key in sources}
        for key in ("reverse_battery", "reverse_grid", "reverse_plan"):
            fields[vol.Required(key, default=values.get(key, False))] = sel.BooleanSelector()
        for key, lo, hi, step, unit in (("limit_a", 0.1, 63, 0.1, "A"), ("charge_w", 0, 3680, 1, "W"),
                                        ("discharge_w", 0, 3680, 1, "W")):
            fields[opt(key, values.get(key))] = num(lo, hi, step, unit)
        for key, default, lo, hi, unit in (("max_age_s", 15, 1, 300, "s"), ("low_pct", 30, 0, 100, "%"),
                                          ("high_pct", 30, 0, 100, "%")):
            fields[vol.Required(key, default=values.get(key, default))] = num(lo, hi, 1, unit)
        errors = {}
        if user_input is not None:
            registry = er.async_get(self.hass)
            for key in sources:
                selected = values.get(key)
                row = registry.async_get(selected) if selected else None
                if (row is not None and row.platform == DOMAIN and
                        not any(matches_source(row, "sensor", k) for k in ("ac_power", "state_of_charge", "state_of_health"))):
                    errors[key] = "observation_loop"
            if values["low_pct"] + values["high_pct"] > 100:
                errors["high_pct"] = "observation_percentages"
            if not errors:
                return self._finish({"observations": dict(values)})
        return self._form("observations", fields, errors)

    def _stored_profile(self):
        hardware_profile = self.before.get("hardware", {}).get("installation_profile")
        planner_profile = self.before.get("planner", {}).get("model", {}).get("installation_profile")
        return hardware_profile if hardware_profile == planner_profile else None

    def _multiple_driver_towers(self):
        entries = {entry.entry_id for entry in self.hass.config_entries.async_entries(DRIVER)
                   if not entry.disabled_by and entry.source != "ignore"}
        if len(entries) != 1:
            return len(entries) > 1
        devices = {row.device_id for row in er.async_get(self.hass).entities.values()
                   if row.platform == DRIVER and row.config_entry_id in entries and row.device_id
                   and matches_source(row, "sensor", "state_of_charge")}
        return len(devices) > 1

    async def _driver_profile_confirmed(self):
        # Recheck on confirmation. Another setup flow may have selected monitoring.
        try:
            latest = await self.hass.async_add_executor_job(read_settings, self._path())
        except (OSError, ValueError):
            return False
        profile = latest.get("hardware", {}).get("installation_profile")
        entry = self._editing()
        return (self._writable_driver() and entry.data.get("confirmed_profile") == profile
                and profile in INSTALLATION_PROFILES and profile == self._stored_profile()
                and profile == latest.get("confirmed_profile") and not latest.get("profile_change_pending")
                and not (entry and entry.data.get("profile_change_pending"))
                and profile == latest.get("planner", {}).get("model", {}).get("installation_profile")
                and not self._phase_conflict(profile, latest.get("meters", {})))

    async def async_step_installation_profile(self, user_input=None):
        stored = self._stored_profile()
        connection, modules = "unknown", "unknown"
        if stored in INSTALLATION_PROFILES:
            connection, capacity = stored.split("@")[0].split("_")
            modules = str(int(capacity) // 4 - 1)
        # The number of phases and the electrical connection cannot be deduced from P1 totals.
        known = stored in INSTALLATION_PROFILES
        circuit = stored.split("@")[1] if known and "@" in stored else "single-25"
        phase, fuse = circuit.split("-")
        questions = (
            ("phases", ["unknown", "1", "2", "3"], ("1" if phase == "single" else "3") if known else "unknown"),
            ("inverters", ["unknown", "1", "multiple"], "1" if known else "unknown"),
            ("modules", ["unknown", "0", "1", "2", "3"], modules),
            ("connection", ["unknown", "plug", "fixed"], connection),
        )
        fields = {vol.Required(key, default=default): translated_choice(key, options)
                  for key, options, default in questions}
        fields[vol.Required("battery_phase", default=phase if phase.startswith("L") else "unknown")] = choice(
            ["unknown", "L1", "L2", "L3"])
        fields[vol.Required("fuse_rating", default=fuse if known else "unknown")] = choice(
            ["unknown", *(str(a) for a in FUSE_RATINGS)])
        fields[vol.Required("plug_checked", default=known and connection == "plug")] = sel.BooleanSelector()
        fields[vol.Required("plan_monitor", default=False)] = sel.BooleanSelector()
        if self._driver_busy():
            return self._form("installation_profile", fields, {"base": "busy"})
        if user_input is None:
            return self._form("installation_profile", fields)
        profile = "monitor_only"
        phase = user_input.get("battery_phase", "unknown") if user_input.get("phases") == "3" else "single"
        rating = user_input.get("fuse_rating", "25")
        single = user_input.get("phases") == "1"
        multi = user_input.get("phases") == "3" and phase in ("L1", "L2", "L3")
        if (not user_input.get("plan_monitor") and (single or multi) and rating in {str(a) for a in FUSE_RATINGS} and user_input.get("inverters") == "1" and not self._multiple_driver_towers()
                and user_input.get("modules") in ("0", "1", "2", "3")
                and (user_input.get("connection") == "fixed" or (
                    user_input.get("connection") == "plug" and user_input.get("plug_checked") is True))):
            capacity = 4 * (1 + int(user_input["modules"]))
            profile = f"{user_input['connection']}_{capacity}"
            if multi or rating != "25":
                profile += f"@{phase}-{rating}"
        self.edits["installation_profile"] = profile
        self.review = None
        if profile == "monitor_only":
            if user_input.get("plan_monitor"):
                modules = user_input.get("modules")
                self.shadow_capacity = 4000 * (1 + int(modules)) if modules in ("0", "1", "2", "3") else None
                return await self.async_step_monitor_meters()
            return await self.async_step_review()
        return await self.async_step_meters()

    def _driver_source(self, key, domain="sensor"):
        # Match the driver registry key, including when the user renamed the entity.
        entries = er.async_get(self.hass).entities.values()
        matches = [item.entity_id for item in entries
                   if matches_source(item, domain, key)
                   and self.hass.states.get(item.entity_id) is not None]
        return matches[0] if len(matches) == 1 else None

    def _phase_conflict(self, profile, meters):
        if "@L" in (profile or ""):
            return None if phase_sources(self.hass, profile, meters) else profile.split("@")[1]
        return self._extra_phase(meters)

    def _extra_phase(self, meters):
        """Look only at live secondary-phase voltage from a selected meter's own device."""
        registry = er.async_get(self.hass)
        selected = set()
        for key in ("grid", "current", "voltage"):
            eid = meters.get(key, {}).get("entity")
            item = registry.async_get(eid) if eid else None
            if item and item.platform in ("homewizard", "dsmr") and item.device_id and item.config_entry_id:
                selected.add((item.platform, item.config_entry_id, item.device_id))
        if not selected:
            return None
        voltage_keys = {"homewizard": ("_active_voltage_l2_v", "_active_voltage_l3_v"),
                        "dsmr": ("_instantaneous_voltage_l2", "_instantaneous_voltage_l3")}
        for item in registry.entities.values():
            if (item.platform not in voltage_keys or item.domain != "sensor" or item.disabled_by
                    or (item.platform, item.config_entry_id, item.device_id) not in selected
                    or not item.unique_id.endswith(voltage_keys[item.platform])):
                continue
            state = state_value(self.hass, item.entity_id, ("V",))
            if state is None:
                continue
            try:
                fresh = 0 <= (datetime.now(UTC) - state.last_reported).total_seconds() <= 120
                if fresh and 180 <= float(state.state) <= 280:
                    return item.entity_id
            except (AttributeError, TypeError, ValueError):
                continue
        return None

    async def async_step_phase_mismatch(self, user_input=None):
        if user_input and user_input["next"] in ("monitor", "plan"):
            self.edits = {"installation_profile": "monitor_only"}
            self.helpers = {}
            self.review = None
            self.ev_config = None
            if user_input["next"] == "plan":
                return await self.async_step_monitor_meters()
            return await self.async_step_review()
        if user_input and user_input["next"] == "meters":
            return await self.async_step_meters()
        fields = {vol.Required("next", default="monitor"): translated_choice("phase_mismatch", ["monitor", "plan", "meters"])}
        return self._form("phase_mismatch", fields, meter=self.phase_conflict_meter or "—")

    def _meter_suggestion(self, key):
        old = self.before.get("meters", {}).get(key, {}).get("entity")
        if old and not old.startswith("sensor.vp_") and state_value(self.hass, old, METER_UNITS[key]):
            return None if self._extra_phase({key: {"entity": old}}) else old
        if key == "solar":
            return None  # Only the owner can identify a total live PV meter across inverter layouts.
        if key in METER_DRIVER_KEYS:
            return self._driver_source(METER_DRIVER_KEYS[key])
        profile = self.edits.get("installation_profile", self._stored_profile())
        if key in ("grid", "current", "voltage") and profile in INSTALLATION_PROFILES and "@L" not in profile:
            # A one-phase total may lag its phase channels within one API response.
            # Suggest one complete native L1 set. Existing user selections above stay intact.
            sets = phase_choices(self.hass, "l1")
            if sets:
                existing = {k: eid for k in ("grid", "current", "voltage")
                            if (eid := self.before.get("meters", {}).get(k, {}).get("entity"))
                            and state_value(self.hass, eid, METER_UNITS[k])}
                sets = [sources for sources in sets
                        if all(sources[k] == eid for k, eid in existing.items())
                        and not self._extra_phase({k: {"entity": eid} for k, eid in sources.items()})]
                return sets[0][key] if len(sets) == 1 else None
        # Only suggest recognised signed meter channels, never an export/import-only sensor.
        suffixes = {"grid": ("active_power", "net_power", "netvermogen"),
                    "current": ("active_current_l1", "current_phase_l1", "stroom_fase_1"),
                    "voltage": ("active_voltage_l1", "voltage_phase_l1", "spanning_fase_1")}
        candidates = [e.entity_id for e in er.async_get(self.hass).entities.values()
                      if e.domain == "sensor" and not e.disabled_by and
                      (e.platform in ("dsmr", "homewizard", "dsmr_reader") or "p1" in e.entity_id)
                      and any(e.entity_id.endswith("_" + s) for s in suffixes[key])
                      and state_value(self.hass, e.entity_id, METER_UNITS[key])]
        if len(candidates) == 1 and not self._extra_phase({key: {"entity": candidates[0]}}):
            return candidates[0]
        return None

    def _same_tower(self, selected):
        owners = set()
        for eid in selected:
            item = er.async_get(self.hass).async_get(eid)
            if item and item.platform == DRIVER:
                owners.add(item.device_id or item.config_entry_id)
        return len(owners) <= 1

    async def async_step_meters(self, user_input=None):
        errors = {}
        monitoring = self.planning_only or self.edits.get("installation_profile") == "monitor_only"
        keys = ("grid", "battery", "soc", "solar") if monitoring else tuple(METER_UNITS)
        if user_input is not None:
            mappings = {}
            for key in keys:
                units = METER_UNITS[key]
                eid = user_input.get(key)
                if not eid:
                    continue
                if eid.startswith("sensor.vp_") or not state_value(self.hass, eid, units):
                    errors[key] = "meter_invalid"
                if key in ("battery", "confirmed") and user_input.get("battery") == user_input.get("confirmed"):
                    errors[key] = "different_measurements"
                mappings[key] = {"entity": eid, "polarity": -1 if user_input.get("reverse_" + key) else 1}
            if not self._same_tower([mappings[k]["entity"] for k in METER_DRIVER_KEYS if k in mappings]):
                errors["base"] = "one_tower"
            if not errors:
                if mappings:
                    self.edits["meters"] = mappings
                selected = {**self.before.get("meters", {}), **mappings}
                self.phase_conflict_meter = self._phase_conflict(self.edits.get("installation_profile"), selected)
                if self.phase_conflict_meter and not monitoring:
                    return await self.async_step_phase_mismatch()
                return await self.async_step_price()
        fields = {}
        for key in keys:
            # Shadow planning accepts the user's signed whole-house grid meter.
            # Never pair that total with one phase's voltage or current.
            profile = self.edits.get("installation_profile", "")
            if "@L" in profile and key in ("grid", "voltage", "current"):
                # Explicit selection by the owner, checked against HA's device registry on submit.
                suggested = None
            else:
                suggested = None if monitoring and key == "grid" else self._meter_suggestion(key)
            fields[opt(key, suggested)] = entity()
            if key in ("grid", "battery", "confirmed"):
                old = self.before.get("meters", {}).get(key, {})
                invert = old.get("polarity") == -1 if old.get("entity") == suggested and suggested else key == "confirmed"
                fields[vol.Required("reverse_" + key, default=invert)] = sel.BooleanSelector()
        return self._form("monitor_meters" if monitoring else "meters", fields, errors)

    async def async_step_monitor_meters(self, user_input=None):
        return await self.async_step_meters(user_input)

    async def async_step_price(self, user_input=None):
        suppliers = self.before["suppliers"]
        live = self.hass.states.get("input_select.vp_price_source")
        current = live.state if live and live.state in suppliers else suppliers[0]
        errors = {}
        if user_input is not None:
            provider, kind = user_input["supplier"], user_input["kind"]
            self.edits["supplier"] = provider
            self.helpers["input_select.vp_price_source"] = provider
            if kind == "native" and provider not in ("Zonneplan", "Tibber (EUR)"):
                errors["kind"] = "no_native"
            elif kind == "market":
                return await self.async_step_market()
            elif kind == "custom":
                return await self.async_step_price_profile()
            elif kind == "native":
                if provider == "Tibber (EUR)":
                    return await self.async_step_tibber()
                return await self.async_step_zonneplan()
            else:
                return await self.async_step_planner()
        return self._form("price", {vol.Required("supplier", default=current): choice(suppliers),
                          vol.Required("kind", default="keep"): choice({"keep": "Bestaande koppeling behouden / later",
                          "native": "Zonneplan One of Tibber gebruiken", "custom": "Eigen sensor met contractprijzen",
                          "market": "Nord Pool en mijn eigen tariefblad"})}, errors)

    async def async_step_zonneplan(self, user_input=None):
        profile = self.before.get("price_profiles", {}).get("Zonneplan", {})
        ids = [s.entity_id for s in self.hass.states.async_all("sensor") if isinstance(s.attributes.get("forecast"), list)
               and s.attributes["forecast"] and isinstance(s.attributes["forecast"][0], dict)
               and "price_tax_included" in s.attributes["forecast"][0] and "start_date" in s.attributes["forecast"][0]]
        prior = profile.get("entity")
        if user_input is not None:
            if user_input.get("source"):
                self.edits["price_profile"] = {"entity": user_input["source"], "attribute": "forecast",
                    "start": "start_date", "end": "end_date", "price": "price_tax_included.amount", "unit": "Zonneplan-intern",
                    "interval_minutes": 15, "extra": ""}
            return await self.async_step_planner()
        suggestion = prior if prior in ids else (ids[0] if len(ids) == 1 else None)
        return self._form("zonneplan", {opt("source", suggestion): entity()})

    async def async_step_tibber(self, user_input=None):
        old = self.before.get("tibber", {})
        if user_input is not None:
            if user_input.get("home_name") or user_input.get("price_sensor"):
                if not user_input.get("home_name", "").strip() or not user_input.get("price_sensor"):
                    return self._form("tibber", self._tibber_fields(user_input), {"base": "incomplete"})
                self.edits["tibber"] = {"home_name": user_input["home_name"].strip(), "price_sensor": user_input["price_sensor"]}
                self.edits["price_profile"] = {"entity": "sensor.vp_tibber_raw", "attribute": "prices",
                    "start": "start_time", "end": "", "price": "price", "unit": "EUR/kWh", "interval_minutes": 15, "extra": ""}
            return await self.async_step_planner()
        return self._form("tibber", self._tibber_fields(old))

    def _tibber_fields(self, values):
        price_sensor = values.get("price_sensor")
        suggested = price_sensor if state_value(self.hass, price_sensor, ("EUR/kWh", "€/kWh")) else None
        return {opt("home_name", values.get("home_name")): sel.TextSelector(),
                opt("price_sensor", suggested): entity()}

    async def async_step_price_profile(self, user_input=None):
        old = self.before.get("price_profiles", {}).get(self.edits["supplier"], {})
        errors = {}
        if user_input is not None and str(user_input.get("source", "")).startswith("sensor.vp_"):
            errors["source"] = "source_invalid"
        elif user_input is not None:
            if user_input.get("source"):
                self.edits["price_profile"] = {"entity": user_input["source"],
                    **{k: user_input.get(k, "") for k in ("attribute", "extra", "start", "end", "price", "unit")},
                    "interval_minutes": int(user_input["interval"])}
            return await self.async_step_planner()
        fields = {opt("source", old.get("entity") if state_value(self.hass, old.get("entity")) else None): entity()}
        for key, default in {"attribute": "prices", "start": "start", "price": "price"}.items():
            fields[vol.Required(key, default=old.get(key, default))] = sel.TextSelector()
        fields[opt("end", old.get("end", "end"))] = sel.TextSelector()
        fields[opt("extra", old.get("extra"))] = sel.TextSelector()
        prev_unit = old.get("unit", "EUR/kWh")
        units = ["EUR/kWh", "ct/kWh", "EUR/MWh"]
        fields[vol.Required("unit", default=prev_unit if prev_unit in units else units[0])] = choice(units)
        fields[vol.Required("interval", default=str(old.get("interval_minutes", 15)))] = choice(["15", "60"])
        return self._form("price_profile", fields, errors)

    async def async_step_market(self, user_input=None):
        old = self.before.get("market_contracts", {}).get(self.edits["supplier"], {})
        fields = {opt("market_config_entry", self.before.get("market_config_entry")): sel.ConfigEntrySelector({"integration": "nordpool"}),
                  vol.Required("resolution", default=str(old.get("resolution_minutes") or 15)): choice(["15", "60"])}
        for key in ("valid_from", "valid_through"):
            fields[opt(key, old.get(key))] = sel.DateSelector()
        for key in ("purchase_fee_ex_vat_eur_kwh", "energy_tax_ex_vat_eur_kwh", "vat_percent"):
            fields[opt(key, old.get(key))] = num(-10 if key != "vat_percent" else 0, 100, "any")
        fields[vol.Required("confirmed", default=False)] = sel.BooleanSelector()
        if user_input is not None:
            if user_input.get("confirmed"):
                required = ("market_config_entry", "valid_from", "valid_through", "purchase_fee_ex_vat_eur_kwh",
                          "energy_tax_ex_vat_eur_kwh", "vat_percent")
                errors = {k: "required_for_contract" for k in required if user_input.get(k) in (None, "")}
                if not errors and user_input["valid_from"] > user_input["valid_through"]:
                    errors["valid_through"] = "invalid_period"
                if errors:
                    return self._form("market", self.add_suggested_values_to_schema(vol.Schema(fields), user_input).schema, errors)
                self.edits["market_config_entry"] = user_input["market_config_entry"]
                self.edits["market_contract"] = {k: user_input[k] for k in required if k != "market_config_entry"}
                self.edits["market_contract"].update(confirmed=True, resolution_minutes=int(user_input["resolution"]))
                self.edits["price_profile"] = None
            return await self.async_step_planner()
        return self._form("market", fields)

    async def async_step_emhass_source(self, user_input=None):
        """Offer the official app or continue with the user's own EMHASS server."""
        if self.emhass_origin is None or "hassio" not in self.hass.config.components:
            return await self._continue_emhass_setup()
        if user_input and user_input.get("route") == "inspect":
            return await self._check_emhass_app()
        if user_input and user_input.get("route") == "existing":
            return await self._continue_emhass_setup()
        return self._form("emhass_source", {
            vol.Required("route", default="existing"): translated_choice("emhass_source", ["existing", "inspect"])})

    async def _continue_emhass_setup(self):
        self.emhass_origin = None
        self.emhass_source_chosen = True
        return await self.async_step_planner()

    async def _check_emhass_app(self):
        self.emhass_status = await async_emhass_status(self.hass)
        return await self.async_step_emhass_result()

    async def async_step_emhass_result(self, user_input=None):
        if user_input and user_input.get("route") == "continue":
            return await self._continue_emhass_setup()
        if user_input and user_input.get("route") == "retry" and self.emhass_origin is not None:
            return await self._check_emhass_app()
        if self.emhass_status in ("installed", "alternative"):
            # A different edition can have a different slug. Let its owner select it in Apps.
            url = f"/hassio/addon/{APP_SLUG}/info" if self.emhass_status == "installed" else "/hassio/dashboard"
            return self._form("emhass_result", {vol.Required("route", default="continue"):
                translated_choice("emhass_result", ["continue"])}, app=url)
        error = "emhass_unsupported" if self.emhass_status == "unsupported" else "emhass_unavailable"
        return self._form("emhass_retry", {vol.Required("route", default="continue"):
            translated_choice("emhass_result", ["continue", "retry"])}, {"base": error})

    async def async_step_emhass_retry(self, user_input=None):
        return await self.async_step_emhass_result(user_input)


    async def async_step_planner(self, user_input=None):
        if user_input is None and not self.emhass_source_chosen and "hassio" in self.hass.config.components:
            self.emhass_origin = "planner"
            return await self.async_step_emhass_source()
        old = self.before.get("planner", {})
        fields = {}
        for key in ("ha_url", "emhass_url"):
            fields[opt(key, old.get(key))] = sel.TextSelector({"type": "url"})
        profile = "monitor_only" if self.planning_only else self.edits.get("installation_profile")
        ceiling = INSTALLATION_PROFILES.get(profile, (None, 3680))[1]
        if profile == "monitor_only":
            fields[opt("capacity_wh", self.shadow_capacity or old.get("model", {}).get("capacity_wh"))] = num(1, 16000, 1, "Wh")
        for key, high in (("charge_w", ceiling), ("discharge_w", ceiling), ("grid_w", 1000000)):
            prior = old.get("model", {}).get(key)
            suggestion = min(prior, high) if isinstance(prior, (int, float)) and prior >= 1 else None
            fields[opt(key, suggestion)] = num(1, high, 1, "W")
        for key, low, high, unit in (("soc_min", 0, 99.99, "%"), ("soc_max", 0.01, 100, "%"),
                                     ("charge_efficiency", 0.01, 1, None), ("discharge_efficiency", 0.01, 1, None)):
            fields[opt(key, old.get("model", {}).get(key))] = num(low, high, "any", unit)
        if profile != "monitor_only":
            editing = self._editing()
            cfg = settings(editing.data.get("reserve", {}) if editing else {})
            for key, limits in RANGES.items():
                fields[opt("reserve_"+key, cfg[key])] = num(*limits)
            fields[vol.Optional("reserve_enabled", default=cfg["enabled"])] = sel.BooleanSelector()
        fields[vol.Required("export_mode", default="keep")] = translated_choice(
            "export_mode", ["keep", "fixed", "slots", "components"])
        fields[vol.Optional("additional_load_entities", default=old.get("additional_load_entities", []))] = (
            sel.EntitySelector({"filter": {"domain": "sensor"}, "multiple": True}))
        fields[vol.Required("load_mode", default="keep")] = choice({"keep": "Behouden / later",
            "history": "Gemeten huisverbruik uit historie", "slots": "Bestaande kwartierprognose",
            "hourly_profile": "Mijn dagprofiel (24 uurwaarden)"})
        fields[vol.Required("pv_mode", default="keep")] = choice({"keep": "Behouden / later",
            "solcast": "Solcast PV Forecast", "forecast_solar": "Forecast.Solar", "slots": "Bestaande kwartierprognose",
            "no_pv": "Geen PV meenemen"})
        authorized = bool(self.before.get("has_ha_token")), bool(self.before.get("has_emhass_token"))
        notes = {"tokens": "Home Assistant: " + ("ingevuld" if authorized[0] else "ontbreekt") +
               " · EMHASS: " + ("ingevuld" if authorized[1] else "ontbreekt")}
        if user_input is not None:
            errors = {}
            patch = {}
            for server in ("ha", "emhass"):
                url = server + "_url"
                if value:=user_input.get(url):
                    if not valid_url(value):
                        errors[url] = "invalid_url"
                    elif old.get(url) and value.rstrip("/") != old[url].rstrip("/") and self.before.get("has_" + server + "_token"):
                        errors[url] = "new_token_required"
                    patch[url] = value.rstrip("/")
            bounds = {key: user_input.get(key, old.get("model", {}).get(key)) for key in ("soc_min", "soc_max")}
            if (("soc_min" in user_input or "soc_max" in user_input)
                    and all(isinstance(value, (int, float)) for value in bounds.values())
                    and bounds["soc_min"] >= bounds["soc_max"]):
                errors["soc_max"] = "invalid_soc_bounds"
            if profile != "monitor_only" and any(k.startswith("reserve_") for k in user_input):
                try:
                    validated(user_input.get("reserve_peak_floor_pct", cfg["peak_floor_pct"]),
                              *RANGES["peak_floor_pct"])
                except ValueError:
                    errors["reserve_peak_floor_pct"] = "invalid_peak_floor"
                try:
                    self.reserve_config = settings({**cfg, **{k[8:]:v for k,v in user_input.items()
                                                           if k.startswith("reserve_")}})
                    if self.reserve_config["minimum_pct"] >= (bounds["soc_max"] or 100):
                        errors["reserve_minimum_pct"] = "invalid_soc_bounds"
                except ValueError:
                    if "reserve_peak_floor_pct" not in errors:
                        errors["reserve_minimum_pct"] = "invalid_soc_bounds"
            if errors:
                # Never echo a submitted password back to the frontend.
                safe = {key: value for key, value in user_input.items() if not key.endswith("_token")
                        and (not key.endswith("_url") or valid_url(value))}
                return self._form("planner", self.add_suggested_values_to_schema(vol.Schema(fields), safe).schema, errors, **notes)
            model = {k: int(user_input[k]) for k in ("charge_w", "discharge_w", "grid_w") if k in user_input}
            model.update({k: user_input[k] for k in ("soc_min", "soc_max", "charge_efficiency", "discharge_efficiency")
                          if k in user_input})
            if profile == "monitor_only" and (shadow_wh := user_input.get("capacity_wh", self.shadow_capacity)):
                model["capacity_wh"] = int(shadow_wh)
            if model:
                patch["model"] = model
            self.export_mode = user_input.get("export_mode", "keep")
            if "additional_load_entities" in user_input:
                patch["additional_load_entities"] = list(dict.fromkeys(user_input["additional_load_entities"]))
            self.edits["planner"] = patch
            self.load_mode = user_input.get("load_mode", "keep")
            self.pv_mode = user_input.get("pv_mode", "keep")
            if self.load_mode != "keep" or self.pv_mode in ("forecast_solar", "solcast", "slots"):
                return await self.async_step_forecasts()
            if self.pv_mode == "no_pv":
                patch["pv"] = {"mode": "no_pv"}
            return await self.async_step_export()
        return self._form("planner", fields, **notes)

    async def async_step_forecasts(self, user_input=None):
        old = self.before.get("planner", {})
        fields = {}
        if self.load_mode in ("history", "slots"):
            key = "history_entity" if self.load_mode == "history" else "entity"
            source = old.get("load", {}).get(key)
            fields[vol.Required("load_entity", description={"suggested_value": source} if source else {})] = entity()
        if self.load_mode == "history":
            method = old.get("load", {}).get("history_method", "day_type")
            fields[vol.Required("history_method", default=method)] = translated_choice(
                "history_method", ["day_type", "previous_three_days"])
        if self.load_mode == "hourly_profile":
            fields[vol.Required("hourly_w")] = sel.TextSelector({"multiline": True})
        if self.pv_mode == "forecast_solar":
            fields[vol.Required("solar_entry")] = sel.ConfigEntrySelector({"integration": "forecast_solar"})
        if self.pv_mode == "solcast":
            prior = old.get("pv", {}).get("entities", [])
            fields[vol.Required("solcast_entities", default=prior)] = sel.EntitySelector({
                "filter": {"domain": "sensor", "integration": "solcast_solar"}, "multiple": True})
        if self.pv_mode == "slots":
            fields[vol.Required("pv_entity")] = entity()
        errors = {}
        if user_input is not None:
            load = {}
            pv = {}
            if self.load_mode in ("history", "slots"):
                src = user_input["load_entity"]
                if src.startswith("sensor.vp_") or (self.load_mode == "history" and
                   not state_value(self.hass, src, ("W",))):
                    errors["load_entity"] = "load_invalid"
                load = {"mode": self.load_mode, key: src}
                if self.load_mode == "history":
                    load["cooking_hours"] = old.get("load", {}).get("cooking_hours", [17, 19])
                    load["history_method"] = user_input.get("history_method", method)
            elif self.load_mode == "hourly_profile":
                try:
                    vals = [float(v) for v in user_input["hourly_w"].replace(",", " ").replace(";", " ").split()]
                    if len(vals) != 24 or not all(math.isfinite(v) and v >= 0 for v in vals):
                        raise ValueError
                    load = {"mode": "hourly_profile", "hourly_w": vals}
                except ValueError:
                    errors["hourly_w"] = "hourly_invalid"
            if self.pv_mode == "slots":
                src = user_input["pv_entity"]
                if src.startswith("sensor.vp_"):
                    errors["pv_entity"] = "source_invalid"
                pv = {"mode": "slots", "entity": src}
            elif self.pv_mode == "solcast":
                sources = user_input.get("solcast_entities", [])
                details = [getattr(self.hass.states.get(e), "attributes", {}).get("detailedForecast") for e in sources]
                if not details or not all(isinstance(rows, list) and rows for rows in details):
                    errors["solcast_entities"] = "solcast_details"
                pv = {"mode": "solcast", "entities": list(dict.fromkeys(sources))}
            elif self.pv_mode == "forecast_solar":
                pv = {"mode": "forecast_solar", "config_entry": user_input["solar_entry"]}
            elif self.pv_mode == "no_pv":
                pv = {"mode": "no_pv"}
            if not errors:
                if load:
                    self.edits["planner"]["load"] = load
                if pv:
                    self.edits["planner"]["pv"] = pv
                return await self.async_step_export()
        return self._form("forecasts", fields, errors)

    async def async_step_export(self, user_input=None):
        if self.export_mode == "keep":
            return await self.async_step_power()
        old = self.before.get("planner", {}).get("export_price", {})
        fields = {}
        if self.export_mode == "fixed":
            fields[vol.Required("eur_kwh", default=old.get("eur_kwh", 0))] = num(-10, 10, "any", "€/kWh")
        else:
            hint = {"suggested_value": old["entity"]} if old.get("entity") else {}
            fields[vol.Required("entity", description=hint)] = entity()
        if self.export_mode == "components":
            for key, default in (("attribute", "slots"), ("start_field", "start"),
                                 ("end_field", "end"), ("price_field", "price")):
                fields[vol.Required(key, default=old.get(key, default))] = sel.TextSelector()
            fields[vol.Required("scale_to_eur_kwh", default=old.get("scale_to_eur_kwh", 1))] = num(
                0.000000001, 1000000, "any")
            fields[vol.Required("daylight_positive_fraction", default=old.get("daylight_positive_fraction", 0))] = num(
                0, 1, "any")
            years = old.get("add_eur_kwh_by_year", {})
            annual = "\n".join(f"{year}={value}" for year, value in years.items()) if isinstance(years, dict) else ""
            fields[opt("annual_additions", annual)] = sel.TextSelector({"multiline": True})
        if user_input is not None:
            rate = {"mode": self.export_mode, **user_input}
            if self.export_mode == "components":
                rates = {}
                try:
                    for line in rate.pop("annual_additions", "").splitlines():
                        if not line.strip():
                            continue
                        year, value = (part.strip() for part in line.split("="))
                        amount = float(value.replace(",", "."))
                        if len(year) != 4 or not year.isascii() or not year.isdigit() or year in rates or not math.isfinite(amount):
                            raise ValueError
                        rates[year] = amount
                except ValueError:
                    return self._form("export", self.add_suggested_values_to_schema(
                        vol.Schema(fields), user_input).schema, {"annual_additions": "invalid_annual_additions"})
                rate["add_eur_kwh_by_year"] = rates
            self.edits["planner"]["export_price"] = rate
            return await self.async_step_power()
        return self._form("export", fields)

    async def async_step_power(self, user_input=None):
        if self.planning_only or self.edits.get("installation_profile") == "monitor_only":
            return await self.async_step_review()
        old = self.before.get("hardware", {})
        ceiling = INSTALLATION_PROFILES.get(self.edits.get("installation_profile"), (None, 3680))[1]
        fields = {}
        for key, (domain, driver_key) in HARDWARE.items():
            eid = old.get(key)
            prior = er.async_get(self.hass).async_get(eid) if eid else None
            suggested = eid if matches_source(prior, domain, driver_key) else self._driver_source(driver_key, domain)
            fields[opt(key, suggested)] = entity(domain, driver=True)
        for key, (high, step, unit) in LIMITS.items():
            if unit == "W":
                high = min(high, ceiling)
            current = state_value(self.hass, "input_number.vp_" + key)
            val = float(current.state) if current and current.state.replace(".", "", 1).isdigit() else None
            fields[opt(key, min(val, high) if val and val > 0 else None)] = num(0, high, step, unit)
        ev = self._ev_settings()
        fields[vol.Required("ev_enabled", default=ev.get("enabled", False))] = sel.BooleanSelector()
        if user_input is not None:
            chosen = {k: v for k, v in user_input.items() if k in HARDWARE}
            errors = {}
            for key in ("charge_limit_w", "discharge_limit_w"):
                if key in user_input and not 0 <= user_input[key] <= ceiling:
                    errors[key] = "profile_limit"
            for key, eid in chosen.items():
                item = er.async_get(self.hass).async_get(eid)
                if not matches_source(item, *HARDWARE[key]) or not state_value(self.hass, eid):
                    errors[key] = "driver_source"
                elif key == "inverter_voltage" and not state_value(self.hass, eid, ("V",)):
                    errors[key] = "voltage_unit"
            if len(set(chosen.values())) != len(chosen):
                errors["base"] = "duplicate_mapping"
            meters = dict(self.before.get("meters", {}), **self.edits.get("meters", {}))
            hw = dict(old, **chosen)
            combined = [meters.get(k, {}).get("entity") for k in METER_DRIVER_KEYS] + [hw.get(k) for k in HARDWARE]
            if not self._same_tower([s for s in combined if s]):
                errors["base"] = "one_tower"
            if errors:
                return self._form("power", fields, errors)
            if chosen:
                self.edits["hardware"] = chosen
            self.helpers.update({"input_number.vp_" + k: v for k, v in user_input.items() if k in LIMITS})
            if user_input.get("ev_enabled", ev.get("enabled", False)):
                return await self.async_step_ev_priority()
            if ev:
                if self.edits.get("installation_profile") != self._stored_profile():
                    # Even a disabled mapping must not suggest the previous phase on a later opt-in.
                    self.ev_config = {"enabled": False}
                elif ev.get("enabled"):
                    self.ev_config = {**ev, "enabled": False}
            return await self.async_step_review()
        return self._form("power", fields)

    def _ev_settings(self):
        editing = self._editing()
        return editing.data.get("ev_priority", {}) if editing else {}

    def _ev_errors(self, config, profile):
        """Check the sources here and again at confirmation. Never infer the phase from a name."""
        errors = {}
        fuse = int(profile.partition("@")[2].split("-")[-1]) if "@" in profile else 25
        for key, low, high in (("max_a", 1, 63), ("margin_a", 0, min(20, fuse - 1))):
            v = config.get(key)
            if type(v) not in (int, float) or not low <= v <= high or v != int(v):
                errors[key] = "ev_" + key
        meters = {**self.before.get("meters", {}), **self.edits.get("meters", {})}
        hardware = {**self.before.get("hardware", {}), **self.edits.get("hardware", {})}
        excluded = {meter.get("entity") for meter in meters.values()} | {
            eid for eid in hardware.values() if isinstance(eid, str)}
        registry = er.async_get(self.hass)
        excluded_devices = {
            item.device_id for meter in ("grid", "battery")
            if (eid := meters.get(meter, {}).get("entity")) and (item := registry.async_get(eid))
            and getattr(item, "device_id", None)
        }
        now = datetime.now(UTC)
        idle = False
        for key, domain in (("session", "binary_sensor"), ("power", "sensor")):
            eid = config.get(key)
            if (not isinstance(eid, str) or not eid.startswith(domain + ".")
                    or eid.startswith(domain + ".vp_") or eid in excluded):
                errors[key] = "ev_" + key
                continue
            item = registry.async_get(eid)
            sample = state_value(self.hass, eid, ("W", "kW") if key == "power" else None)
            try:
                valid = (sample is not None and not (item and item.platform in (DRIVER, DOMAIN))
                         and getattr(item, "device_id", None) not in excluded_devices
                         and 0 <= (now - sample.last_reported).total_seconds() <= 60)
                if key == "session":
                    valid = valid and sample.state in ("on", "off")
                    idle = valid and sample.state == "off"
                elif valid:
                    watts = float(sample.state) * (1000 if sample.attributes["unit_of_measurement"] == "kW" else 1)
                    valid = 0 <= watts <= (config["max_a"] if "max_a" not in errors else 63) * 253
                    if valid and idle and watts > 10:
                        errors["session"] = "ev_mismatch"
            except (AttributeError, TypeError, ValueError, OverflowError):
                valid = False
            if not valid:
                errors[key] = "ev_" + key
        return errors

    async def async_step_ev_priority(self, user_input=None):
        """Change only this option on a confirmed installation, or continue the full wizard."""
        direct = "installation_profile" not in self.edits
        profile = self.edits.get("installation_profile", self._stored_profile())
        if profile not in INSTALLATION_PROFILES or self.planning_only:
            return self.async_abort(reason="ev_profile")
        phase, _, fuse = profile.partition("@")[2].partition("-")
        saved = self._ev_settings()
        fields = {}
        if direct:
            fields[vol.Required("enabled", default=saved.get("enabled", False))] = sel.BooleanSelector()
        fields[opt("session", saved.get("session"))] = entity("binary_sensor")
        # A previous charging meter may measure a different phase after reconfiguration.
        fields[opt("power", saved.get("power") if profile == self._stored_profile() else None)] = entity()
        fields[vol.Required("max_a", default=saved.get("max_a", 16))] = num(1, 63, unit="A")
        fields[vol.Required("margin_a", default=saved.get("margin_a", 3))] = num(0, 20, unit="A")
        fields[vol.Required("confirm", default=False)] = sel.BooleanSelector()
        errors = {}
        if user_input is not None:
            enabled = not direct or user_input.get("enabled", saved.get("enabled", False)) is True
            if enabled:
                errors = self._ev_errors(user_input, profile)
                if user_input.get("confirm") is not True:
                    errors["confirm"] = "ev_confirm"
            if not errors:
                config = ({"enabled": True, "session": user_input["session"], "power": user_input["power"],
                           "max_a": int(user_input["max_a"]), "margin_a": int(user_input["margin_a"])}
                          if enabled else {**saved, "enabled": False})
                if direct:
                    if not await self._driver_profile_confirmed():
                        return self.async_abort(reason="ev_profile")
                    if not self._driver_busy():
                        return self._finish({"ev_priority": config})
                    errors["base"] = "busy"
                else:
                    self.ev_config = config
                    return await self.async_step_review()
            fields = self.add_suggested_values_to_schema(vol.Schema(fields), user_input).schema
        return self._form("ev_priority", fields, errors, phase=phase if phase.startswith("L") else f"1 × {fuse or 25} A")

    async def async_step_review(self, user_input=None):
        errors = {}
        file_problem = ""
        if self.edits.get("installation_profile") in INSTALLATION_PROFILES:
            meters = {**self.before.get("meters", {}), **self.edits.get("meters", {})}
            self.phase_conflict_meter = self._phase_conflict(self.edits["installation_profile"], meters)
            if self.phase_conflict_meter:
                return await self.async_step_phase_mismatch()
        busy = self._driver_busy() if "installation_profile" in self.edits else self._installation_busy()
        if busy:
            errors["base"] = "busy"
        elif self.ev_config and self.ev_config["enabled"] and self._ev_errors(
                self.ev_config, self.edits["installation_profile"]):
            self.review = None
            return await self.async_step_ev_priority({**self.ev_config, "confirm": False})
        else:
            reviewed = self.review is not None
            try:
                self.review = await self.hass.async_add_executor_job(preview_settings, self._path(), self.edits)
            except ConfigConflict as err:
                self.review = None
                file_problem = str(err)
                errors["base"] = "conflict"
            except (OSError, ValueError):
                self.review = None
                errors["base"] = "cannot_save"
            if not errors and user_input:
                if not reviewed or user_input.get("save") is not True:
                    errors["base"] = "confirm"
                elif self.review["changed"]:
                    errors["base"] = "manual_changes"
                elif (self._driver_busy() if "installation_profile" in self.edits else self._installation_busy()):
                    errors["base"] = "busy"
                else:
                    profile = self.edits.get("installation_profile")
                    if profile in INSTALLATION_PROFILES and not self._writable_driver():
                        return self.async_abort(reason="profile_required")
                    data = {"pending_helpers": dict(self.helpers)}
                    if profile:
                        revision = async_invalidate_profile(self.hass, self._editing())
                        data.update(confirmed_profile=profile if profile in INSTALLATION_PROFILES else None,
                                    profile_revision=revision, profile_change_pending=False)
                    if self.reserve_config is not None and not self.planning_only:
                        data["reserve"] = self.reserve_config
                    if self.ev_config is not None and profile in INSTALLATION_PROFILES:
                        data["ev_priority"] = self.ev_config
                    if "supplier" in self.edits:
                        data["supplier"] = self.edits["supplier"]
                    return self._finish(data)
        files = file_problem or (self.review or {}).get("instructions") or "✓"
        profile = self.edits.get("installation_profile")
        choices = []
        if profile in INSTALLATION_PROFILES:
            capacity, ceiling = INSTALLATION_PROFILES[profile]
            if "@" in profile:
                choices.append(profile.split("@")[1] + " A")
            choices.append(f"{capacity // 1000} kWh · ≤ {ceiling} W")
        elif profile == "monitor_only":
            choices.append("Alleen meekijken / monitoring only · 0 W")
        if self.reserve_config:
            choices.append(f"Reserve {self.reserve_config['minimum_pct']}%, "
                           f"{self.reserve_config['recovery_limit_w']} W" if self.reserve_config["enabled"]
                           else f"Reserve {self.reserve_config['minimum_pct']}% (herstel uit)")
            floor = self.reserve_config["peak_floor_pct"]
            choices.append(f"Onverwachte huispieken tot {floor}%, hervatten vanaf {floor+1}%")
        if self.ev_config is not None:
            ev = self.ev_config
            choices.append(f"Laadpaalvoorrang {ev['session']}, {ev['power']}, {ev['max_a']} A, "
                           f"marge {ev['margin_a']} A" if ev["enabled"] else "Laadpaalvoorrang uit")
        if self.edits.get("supplier"):
            choices.append(self.edits["supplier"])
        for key, val in self.helpers.items():
            suffix = key.removeprefix("input_number.vp_")
            if suffix in LIMITS:
                choices.append(f"{suffix} = {val:g} {LIMITS[suffix][2]}")
        return self._form("review", {vol.Required("save", default=False): sel.BooleanSelector()}, errors,
                          files=files, selections=" · ".join(choices) or "—")
