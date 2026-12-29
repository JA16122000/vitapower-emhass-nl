"""Validate public driver permissions without a Modbus connection or a Home Assistant."""
from datetime import datetime, timezone
from importlib import import_module
from pathlib import Path
import runpy
import sys
from types import ModuleType, SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
DRIVER = ROOT / "driver_nl" / "alphaess_modbus_vitapower"
WIZARD = ROOT / "custom_components" / "vitapower_setup"
NOW = 1800000300


def module(name, **fields):
    instance = ModuleType(name)
    vars(instance).update(fields)
    return instance


class Denied(Exception):
    pass


def load_limits():
    registry = module("homeassistant.helpers.entity_registry", async_get=lambda h: h.registry)
    devices = module("homeassistant.helpers.device_registry", async_get=lambda h: h.devices)
    imports = [
        module("homeassistant"),
        module("homeassistant.helpers", entity_registry=registry, device_registry=devices),
        module("homeassistant.exceptions", HomeAssistantError=Denied),
        module("nl_limits_driver", __path__=[str(DRIVER)]),
        module("nl_limits_driver.entity", source_available=lambda r, k: k in r.available),
        registry, devices,
    ]
    if sys.platform == "win32":
        # Only import the profile constants. No file locks are exercised here.
        imports.append(module("fcntl"))
    with patch.dict(sys.modules, {m.__name__: m for m in imports}):
        return (import_module("nl_limits_driver.limits"),
                runpy.run_path(str(WIZARD / "setup_files.py"))["INSTALLATION_PROFILES"])


limits, profiles = load_limits()
constants = runpy.run_path(str(WIZARD / "const.py"))


def when(t):
    return datetime.fromtimestamp(t, timezone.utc)


def iso(t):
    return when(t).isoformat()


class Fixture:
    def __init__(self, name="fixed_16@L3-25", mode="Laden"):
        self.states, self.rows = {}, {}
        session = iso(NOW - 300)
        kwh = profiles[name][0] // 1000
        self.hw = {"installation_profile": name, "remote_option": "on", "release_option": "auto"}
        self.model = {"installation_profile": name, "capacity_wh": kwh * 1000,
                      "charge_w": 3680, "discharge_w": 3680}
        self.meters = {}
        self.config = dict(confirmed_profile=name, read_profile_revision=3, hardware=self.hw,
                           planner={"model": self.model}, meters=self.meters)
        def entry(eid):
            return NS(entry_id=eid, state=NS(value="loaded"), disabled_by=None, source="user")
        self.wizard, self.driver = entry("setup"), entry("battery")
        self.wizard.data = dict(profile_revision=3, installation_mode="guided")
        self.wizard.runtime_data = self.config
        self.driver.unique_id = "test-unit"
        self.driver.runtime_data = NS(settings=NS(
            available={"settings"}, data=NS(captured_s={"settings": 850}, failed=set())))
        self.entries = {limits.SETUP: [self.wizard], limits.DOMAIN: [self.driver]}
        self.p1 = NS(model_id="HWE-P1", config_entries={"meter"})
        self.hass = NS(states=self.states, config_entries=NS(async_entries=self.entries.get),
                       registry=NS(async_get=self.rows.get, async_get_entity_id=self.find),
                       devices=NS(async_get=lambda eid: self.p1 if eid == "p1" else None))
        self.rows["sensor.renamed_status"] = NS(platform=limits.SETUP, disabled_by=None, device_id=None,
                                                config_entry_id="setup", unique_id="setup_installation_status")
        phase_sources = {}
        self.status = self.add("sensor.renamed_status", "gereed", confirmed_profile=name,
                               checks=[dict(id="installation_profile", status="ok")], phase_sources=phase_sources)
        for key, (domain, suffix) in constants["HARDWARE"].items():
            self.hw[key] = self.channel(domain, suffix)
        for key, suffix in constants["METER_DRIVER_KEYS"].items():
            self.meters[key] = {"entity": self.channel("sensor", suffix), "polarity": -1 if key == "confirmed" else 1}
        phase = name.partition("@")[2].partition("-")[0].lower()
        for key, eid, channel, unit, reading in [
                ("grid", "sensor.vp_grid_power", "power", "W", 230),
                ("voltage", "sensor.vp_voltage", "voltage", "V", 230),
                ("current", "sensor.vp_grid_current", "current", "A", 1)]:
            src = f"sensor.renamed_meter_{key}"
            self.meters[key] = {"entity": src, "polarity": 1}
            self.add(eid, reading, unit_of_measurement=unit, source_entity=src,
                     source_reported_ts=NOW - 1, source_polarity=1)
            if phase in ("l1", "l2", "l3"):
                phase_sources[key] = src
                self.rows[src] = NS(platform="homewizard", config_entry_id="meter", device_id="p1",
                                    disabled_by=None, unique_id=f"meter_active_{channel}_{phase}_{unit.lower()}")
        for eid, value in [
            ("input_boolean.vp_calibration_hold", "off"),
            ("input_boolean.vp_control_enabled", "on"), ("input_boolean.vp_control_paused", "off"),
            ("input_boolean.vp_remote_owned", "on"), ("automation.vp_control_watchdog", "on"),
            ("automation.vp_regulate", "on"), ("input_text.vp_plan_session", session),
            ("input_text.vp_release_session", session), ("input_select.vp_mode", mode),
            ("input_number.vp_charge_limit_w", 3680), ("input_number.vp_discharge_limit_w", 3680),
            ("input_number.vp_main_limit_a", 25), ("input_number.vp_branch_limit_a", 16),
            ("input_select.vp_strategy", "Vooruit plannen"), ("input_select.vp_price_source", "test"),
            ("input_select.vp_netverkoop", "Alleen met knop"),
            ("input_button.vp_netexport_kwartier", iso(NOW - 2))]:
            self.add(eid, value)
        self.add("sensor.vp_prices", 96, source="test")
        end = NOW // 900 * 900 + 900
        self.plan = self.add("sensor.vp_plan", "ready", installation_profile=name, valid=True,
                             session_id=session, solve_started_at=iso(NOW-80), generated_at=iso(NOW-79),
                             valid_until=iso(end), prices_updated_at=iso(NOW-90), price_source="test",
                             slots=[dict(start=iso(end-900), end=iso(end), power_w=78, lookahead=True, band="low")])
        self.battery = NS(module_count=kwh//4, capacity=kwh, fault=0, warning=0, soc=50,
                          max_charge_power=3680, max_discharge_power=3680)
        self.device = NS(battery=self.battery, modbus_unit=NS(failures=0), identity=NS(serial_number="test-unit"),
                         serial_number="test-unit", inverter=NS(work_mode=1, fault=0, grid_voltage=230, ac_power=0),
                         system=NS(fault=0), settings=NS(discharge_cutoff_soc=10, charge_cutoff_soc=100))
        self.readings = NS(available={"battery", "inverter", "system", "dispatch"}, data=NS(failed=set()),
                           _link_errors=0, firmware=NS(verified=True, wrong_device=False),
                           ac_limits=limits.LocalLimits(self.hass))
        self.ctrl = NS(entry=self.driver, hass=self.hass, device=self.device, readings=self.readings,
                       _duration=lambda: 21, _started=True, _stopping=False, _release_pending=False,
                       _request_context=lambda: (mode, session, session, ("strategy", limits.profile_context(self.hass))))
        self.ctrl._grant_context = self.ctrl._request_context()

    def find(self, domain, platform, uid):
        return next((k for k, row in self.rows.items()
                     if row.platform == platform and row.unique_id == uid and k.startswith(domain+".")), None)

    def add(self, eid, value, **attrs):
        self.states[eid] = NS(state=str(value), attributes=attrs, last_reported=when(NOW-1),
                              last_changed=when(NOW-100), last_updated=when(NOW-90))
        return self.states[eid]

    def channel(self, domain, key):
        eid = f"{domain}.renamed_{key}"
        self.rows[eid] = NS(platform=limits.DOMAIN, config_entry_id="battery", device_id="tower",
                            disabled_by=None, unique_id=f"test-unit_{key}")
        return eid

    def ev_priority(self, panel_limit=None, live_limit=None):
        self.wizard.data["ev_priority"] = dict(enabled=True, session="binary_sensor.session",
                                               power="sensor.ev_l3", max_a=16, margin_a=3)
        guard = Mock(return_value=live_limit)
        self.config.update(vp_bediening=True, ev_guard=guard)
        op = self.add("sensor.vp_bediening", "Automatisch", active=False, minimum_pct=15,
                      recovery_w=0, ev_enabled=True, ev_limit_w=panel_limit)
        return guard, op.attributes

    def nom_sample(self, grid, ac=0):
        self.states["sensor.vp_grid_power"].state = str(grid)
        self.states["sensor.vp_grid_current"].state = str(abs(grid) / 230)
        self.device.inverter.ac_power = ac
        self.readings.data.captured_s = {"inverter": 998.8}


class NomLimits(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(limits, "time", return_value=NOW))
        self.enterContext(patch.object(limits, "monotonic", return_value=1000))

    def ready(self, grid=800, ac=0, previous=0, name="fixed_8@single-25"):
        f = Fixture(name, "NOM")
        f.nom_sample(grid, ac)
        f.ctrl.mode = "on"
        f.config.update(vp_bediening=True)
        f.add("sensor.vp_bediening", "NOM", active=False, minimum_pct=15, recovery_w=800)
        command = NS(power=-previous, duration=21)
        f.device.dispatch_command = command
        f.device.modbus_unit = NS(failures=0, owned=(1,), pending=None, last_ack_power=previous,
                                  last_ack_command=command, last_seen=(998, {}),
                                  nom_mode_since=f.states["input_select.vp_mode"].last_changed,
                                  power_since=998, nom_match_at=None, nom_last_ac=None)
        return f

    def test_live_balance_not_prices_forecast_sale_or_reserve_top_up(self):
        for grid, ac, previous, requested, approved, end in (
                (838, 0, 0, -900, -830, 15.2), (-838, 0, 0, 900, 810, 100),
                (-60, 489, -500, -600, -420, 15.2), (60, -489, 500, 600, 400, 100),
                (10, 0, -100, -20, -10, 15.2), (-35, 0, 100, 20, 10, 100)):
            with self.subTest(grid=grid, ac=ac):
                f = self.ready(grid, ac, previous)
                del f.states["sensor.vp_plan"]
                del f.states["sensor.vp_prices"]
                f.add("input_select.vp_netverkoop", "Automatisch na koken")
                self.assertEqual(limits.permit(f.ctrl, requested), limits.NomLimit(approved, end))
                self.assertEqual(limits.permit(f.ctrl, approved), end)
        f = self.ready()
        f.battery.soc = 12
        with self.assertRaises(limits.CeasePower):
            limits.permit(f.ctrl, 800)
        f.nom_sample(-1000)
        self.assertEqual(limits.permit(f.ctrl, 800), 100)

    def test_direction_start_margin_and_physical_zero(self):
        for grid, ac, previous, request in (
                (600, 0, 0, 200), (-600, 0, 0, -200),
                (-74, 0, 0, 50), (49, 0, 0, -50),
                (9, 0, -100, -10), (-34, 0, 100, 10),
                (-600, 46, 0, 100), (600, -46, 0, -100),
                (600, 0, 100, -100), (-600, 0, -100, 100),
                (-600, 46, 100, 100), (600, -46, -100, -100)):
            with self.subTest(grid=grid, ac=ac, previous=previous, request=request):
                f = self.ready(grid, ac, previous)
                with self.assertRaisesRegex(limits.CeasePower, "nom"):
                    limits.permit(f.ctrl, request)
                self.assertIsNone(limits.permit(f.ctrl, 0))
        self.assertEqual(limits.permit(self.ready(95, -45).ctrl, -50), 15.2)
        self.assertEqual(limits.permit(self.ready(-120, 45).ctrl, 50), 100)

    def test_increasing_needs_settled_ac_and_real_extra_grid_room(self):
        for sign in (-1, 1):
            grid = -sign * 200 - (25 if sign > 0 else 0)
            start = self.ready(grid, -sign * 45)
            self.assertEqual(limits.permit(start.ctrl, sign*240).watts, sign*200)
            f = self.ready(grid, -sign * 530, sign * 500)
            self.assertEqual(limits.permit(f.ctrl, sign*740).watts, sign*500)
            f.device.modbus_unit.power_since = 995
            self.assertEqual(limits.permit(f.ctrl, sign*740).watts, sign*700)
            f.nom_sample(grid, -sign*550)
            self.assertEqual(limits.permit(f.ctrl, sign*740).watts, sign*500)

    def test_nom_setpoints_respect_all_installation_profiles(self):
        for name, (_, ceiling) in profiles.items():
            for sign in (-1, 1):
                with self.subTest(profile=name, sign=sign):
                    f = self.ready(-sign*3500, name=name)
                    approved = limits.permit(f.ctrl, sign*3680)
                    self.assertEqual(approved.watts, sign*min(ceiling, 3470 if sign > 0 else 3500))
                    self.assertTrue(approved.narrows(sign*3680))
                    self.assertFalse(approved.narrows(-sign*3680))

    def test_nom_return_requires_exact_mode_edge_recent_owned_zero_and_current_plan(self):
        def returning(age=2):
            f = self.ready()
            f.add("input_select.vp_mode", "Automatisch").last_changed = when(NOW-age)
            f.states["sensor.vp_bediening"].attributes.update(
                return_to_auto_ts=NOW-age, nom_return_from_ts=NOW-100,
                last_result=dict(kind="charge", finished_ts=NOW))
            return f
        f = returning(4.999)
        self.assertIsNone(limits.permit(f.ctrl, 0))
        self.assertEqual(f.ctrl._holding_owned, f.device.modbus_unit.owned)
        for power in (-100, 100):
            with self.assertRaisesRegex(Denied, "plan superseded"):
                limits.permit(f.ctrl, power)
        for change in (dict(nom_return_from_ts=None), dict(nom_return_from_ts=True),
                       dict(nom_return_from_ts=NOW-99), dict(return_to_auto_ts=NOW-2.1),
                       dict(return_to_auto_ts=NOW-1.99), dict(active=0), dict(active=True),
                       dict(restored=True)):
            f = returning()
            f.states["sensor.vp_bediening"].attributes.update(change)
            with self.subTest(change=change), self.assertRaises(Denied):
                limits.permit(f.ctrl, 0)
        for invalid in (NOW-301, NOW-2):
            f = returning()
            f.states["sensor.vp_bediening"].attributes["nom_return_from_ts"] = invalid
            f.device.modbus_unit.nom_mode_since = when(invalid)
            with self.assertRaises(Denied):
                limits.permit(f.ctrl, 0)
        with self.assertRaises(Denied):
            limits.permit(returning(5).ctrl, 0)
        for change in (lambda f: setattr(f.device.modbus_unit, "nom_mode_since", None),
                       lambda f: setattr(f.device.modbus_unit, "pending", (1,)),
                       lambda f: setattr(f.device.modbus_unit, "owned", None),
                       lambda f: setattr(f.device, "dispatch_command", None),
                       lambda f: f.plan.attributes.update(valid=False),
                       lambda f: setattr(f.battery, "fault", 1),
                       lambda f: f.add("input_boolean.vp_calibration_hold", "on"),
                       lambda f: f.states["sensor.vp_grid_power"].attributes.update(source_reported_ts=NOW-6)):
            f = returning()
            change(f)
            with self.assertRaises(Denied):
                limits.permit(f.ctrl, 0)

    def test_stale_skewed_and_pre_zero_samples_are_never_permission(self):
        for p1, ac, zero in ((2.501, 1, 3), (1, 2.501, 3), (2.5, 0.49, 3),
                             (0.49, 2.5, 3), (1, 1, 1), (1.1, 0.9, 1), (0.9, 1.1, 1),
                             (1, -0.01, 3), (-0.01, 1, 3), (1, 1, None)):
            for sign in (-1, 1):
                f = self.ready(-sign * 800)
                f.device.modbus_unit.power_since = None if zero is None else 1000-zero
                f.readings.data.captured_s["inverter"] = 1000-ac
                for eid, *_ in limits.P1.values():
                    f.states[eid].attributes["source_reported_ts"] = NOW-p1
                with self.subTest(p1=p1, ac=ac, zero=zero, sign=sign), self.assertRaises(Denied):
                    limits.permit(f.ctrl, sign * 500)

    def test_no_authority_without_own_current_zero_or_matching_intent(self):
        for change in (lambda f: setattr(f.device.modbus_unit, "owned", None),
                       lambda f: setattr(f.device.modbus_unit, "pending", (1,)),
                       lambda f: setattr(f.device.modbus_unit, "last_ack_power", None),
                       lambda f: setattr(f.device.modbus_unit, "last_ack_command", None),
                       lambda f: setattr(f.device.modbus_unit, "last_seen", (979, {})),
                       lambda f: setattr(f.device.modbus_unit, "nom_mode_since", when(NOW-120)),
                       lambda f: setattr(f.device, "dispatch_command", None),
                       lambda f: setattr(f.ctrl, "_grant_context", None),
                       lambda f: setattr(f.ctrl, "mode", "auto"),
                       lambda f: f.add("input_select.vp_mode", "nom"),
                       lambda f: f.add("input_boolean.vp_calibration_hold", "on"),
                       lambda f: f.add("input_boolean.vp_control_paused", "on"),
                       lambda f: f.states["sensor.vp_bediening"].attributes.update(restored=True),
                       lambda f: setattr(f.states["sensor.vp_bediening"], "last_reported", when(NOW-6)),
                       lambda f: (f.config.pop("vp_bediening"), f.states.pop("sensor.vp_bediening"))):
            f = self.ready()
            change(f)
            with self.assertRaises(Denied):
                limits.permit(f.ctrl, -500)
        for kind, source in (("charge", "solar"), ("sell", "surplus")):
            f = self.ready()
            f.states["sensor.vp_bediening"].attributes.update(
                active=True, kind=kind, source=source, started_ts=NOW-10, until_ts=NOW+60,
                power_w=500, override=False, id="job", target_pct=40)
            with self.assertRaisesRegex(Denied, "invalid operation"):
                limits.permit(f.ctrl, -500)

    def test_soc_ev_and_power_restrictions_both_ways(self):
        for sign, direction, target in ((1, "charge", 100), (-1, "discharge", 15.2)):
            for panel, live in ((1000, None), (None, 1000), (None, 0)):
                f = self.ready(-sign * 1400)
                f.ev_priority(panel, live)
                with self.assertRaisesRegex(limits.CeasePower, "ev"):
                    limits.permit(f.ctrl, sign * 600)
            f = self.ready(-sign * 1400)
            f.ev_priority()
            f.device.settings.charge_cutoff_soc = 93.1
            f.device.settings.discharge_cutoff_soc = 16.3
            end = 92.8 if sign > 0 else 16.4
            self.assertEqual(limits.permit(f.ctrl, sign * 600), end)
            f.battery.soc = end
            with self.assertRaises(limits.CeasePower):
                limits.permit(f.ctrl, sign * 600)
            for cap, watts in (
                    (lambda f: setattr(f.battery, f"max_{direction}_power", 627), 620),
                    (lambda f: f.add(f"input_number.vp_app_{direction}_limit_w", 283), 280),
                    (lambda f: f.add(f"input_number.vp_{direction}_limit_w", 459), 450),
                    (lambda f: f.add("input_number.vp_branch_limit_a", 3), 690),
                    (lambda f: None, 800)):
                f = self.ready(-sign * 1400, name="plug_8@single-25")
                cap(f)
                self.assertEqual(limits.permit(f.ctrl, sign * 1200), limits.NomLimit(sign * watts, target))


class TestLimits(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(limits, "time", return_value=NOW))
        self.enterContext(patch.object(limits, "monotonic", return_value=1000))

    def deny(self, f, watts=100):
        with self.assertRaises(Denied):
            limits.permit(f.ctrl, watts)

    def test_manual_calibration_interlock(self):
        for mode, watts in (("Laden", 100), ("Ontladen", -100), ("Stand-by", 0)):
            f = Fixture(mode=mode)
            key = "input_boolean.vp_calibration_hold"
            limits.permit(f.ctrl, watts)
            for value in ("on", "unknown", "unavailable", ""):
                f.add(key, value)
                self.deny(f, watts)
            f.add(key, "off", restored=True)
            self.deny(f, watts)
            del f.states[key]
            self.deny(f, watts)

    def test_every_wizard_profile_and_both_directions(self):
        self.assertEqual(len(profiles), 264)
        for name, (_, ceiling) in profiles.items():
            with self.subTest(profile=name):
                for mode, sign in (("Laden", 1), ("Ontladen", -1)):
                    f = Fixture(name, mode)
                    f.states["input_number.vp_main_limit_a"].state = "63"
                    f.states["sensor.vp_grid_power"].state = "0"
                    f.states["sensor.vp_grid_current"].state = "0"
                    fuse = int(name.split("-")[-1]) if "@" in name else 25
                    high = min(int((fuse - 0.5)*230), ceiling, 3680)
                    limits.permit(f.ctrl, sign * high)
                    self.deny(f, sign * (high + 1))

    def test_unknown_and_monitor_never_authorize(self):
        for name in ("fixed_5", "fixed_16@L3-26", "fixed_8@L4-25", "fixed_8@total-25",
                     "plug_4@single-25 ", "monitor_only", "", None, True):
            with self.subTest(profile=name), self.assertRaises(Denied):
                limits.parse_profile(name)

    def test_profile_provenance_and_pending_updates(self):
        for attr, value in (("confirmed_profile", None), ("restored", True),
                            ("checks", []), ("checks", [dict(id="installation_profile", status="wachten")])):
            f = Fixture()
            f.status.attributes[attr] = value
            self.deny(f)
        for key in ("profile_change_pending", "release_update_pending", "pending_helpers"):
            f = Fixture()
            f.wizard.data[key] = True
            self.assertIsNone(limits.profile_context(f.hass))
            self.deny(f)
        f = Fixture()
        f.wizard.data["profile_revision"] += 1
        self.deny(f)
        f.config["read_profile_revision"] += 1
        self.deny(f)  # new revision between permission and write
        f = Fixture()
        f.model["capacity_wh"] = 8000
        self.deny(f)
        f = Fixture()
        f.status.last_reported = when(NOW-36)
        self.deny(f)
        f = Fixture()
        f.wizard.state.value = "not_loaded"
        self.deny(f)
        f = Fixture()
        f.wizard.data["installation_mode"] = "monitor"
        self.deny(f)
        for domain in (limits.DOMAIN, limits.SETUP):
            f = Fixture()
            f.entries[domain].append(f.entries[domain][0])
            self.deny(f)

    def test_lower_limits_and_real_phase_headroom(self):
        for eid, value, high in [("input_number.vp_branch_limit_a", "6", 1380),
                                 ("input_number.vp_charge_limit_w", "999", 999),
                                 ("input_number.vp_main_limit_a", "6.5", 1150)]:
            f = Fixture()
            f.states[eid].state = value
            limits.permit(f.ctrl, high)
            self.deny(f, high + 1)
        f = Fixture()
        f.hw["charge_ac_limit"] = "sensor.extra"
        self.deny(f)
        f.add("sensor.extra", 400, unit_of_measurement="W")
        limits.permit(f.ctrl, 400)
        self.deny(f, 401)
        f.battery.max_charge_power = 390
        self.deny(f, 391)
        f = Fixture(mode="Ontladen")
        f.battery.max_discharge_power = 300
        limits.permit(f.ctrl, -300)
        self.deny(f, -301)
        f = Fixture()
        f.states["input_number.vp_main_limit_a"].state = "22.5"
        f.states["sensor.vp_grid_power"].state = "4600"
        f.states["sensor.vp_grid_current"].state = "20"
        limits.permit(f.ctrl, 460)
        self.deny(f, 461)
        f.states["sensor.vp_grid_current"].state = "21"
        self.deny(f, 460)  # same watts, less headroom due to reactive power

    def test_hardware_and_wiring_must_still_match(self):
        for obj, attr, val in [
            ("battery", "module_count", 2), ("battery", "capacity", 8), ("battery", "warning", 1),
            ("battery", "soc", float("nan")), ("driver", "unique_id", "other"), ("p1", "model_id", "other")]:
            f = Fixture()
            setattr(getattr(f, obj), attr, val)
            self.deny(f)
        for key, val in (("source_entity", "sensor.different"), ("source_polarity", -1),
                         ("source_reported_ts", NOW-2), ("source_reported_ts", NOW+1),
                         ("unit_of_measurement", "kW"), ("restored", True)):
            f = Fixture()
            f.states["sensor.vp_grid_power"].attributes[key] = val
            self.deny(f)
        for attr, val in (("unique_id", "meter_active_power_l1_w"), ("device_id", "second"),
                          ("disabled_by", "user"), ("config_entry_id", "second")):
            f = Fixture()
            setattr(f.rows["sensor.renamed_meter_grid"], attr, val)
            self.deny(f)
        f = Fixture()
        f.rows[f.hw["writer_number"]].device_id = "second"
        self.deny(f)
        f = Fixture()
        f.meters["confirmed"]["polarity"] = 1
        self.deny(f)
        f = Fixture()
        f.readings.firmware.wrong_device = True
        self.deny(f)
        f = Fixture()
        f.readings.available.remove("battery")
        self.deny(f)
        f = Fixture()
        f.device.modbus_unit.failures = 1
        self.deny(f)

    def test_regulator_and_plan_required(self):
        for eid in ("automation.vp_regulate", "input_boolean.vp_remote_owned",
                    "automation.vp_control_watchdog", "input_boolean.vp_control_enabled"):
            f = Fixture()
            f.states[eid].state = "off"
            self.deny(f)
        f = Fixture(mode="Stand-by")
        limits.permit(f.ctrl, 0)
        self.deny(f)
        self.deny(f, -100)
        f = Fixture(mode="Automatisch")
        limits.permit(f.ctrl, 70)
        for key, value in (("installation_profile", "fixed_8"), ("price_source", "other"),
                           ("session_id", "old"), ("valid", False), ("slots", []),
                           ("valid_until", iso(NOW-100)), ("solve_started_at", "invalid")):
            f = Fixture(mode="Automatisch")
            f.plan.attributes[key] = value
            self.deny(f, 70)
        f = Fixture(mode="Verkopen")
        f.plan.attributes["installation_profile"] = "fixed_8"
        self.deny(f, -100)
        f = Fixture(mode="Verkopen")
        f.states["input_select.vp_netverkoop"].state = "Uit"
        self.deny(f, -100)

    def test_charge_stops_at_soc_ceiling(self):
        f = Fixture()
        f.battery.soc = 100
        with self.assertRaises(limits.CeasePower):
            limits.permit(f.ctrl, 10)
        limits.permit(f.ctrl, 0)
        f = Fixture(mode="Ontladen")
        f.battery.soc = 10
        with self.assertRaises(limits.CeasePower):
            limits.permit(f.ctrl, -10)
        limits.permit(f.ctrl, 0)

    def test_ev_off_and_pre_feature_installations_keep_existing_permissions(self):
        f = Fixture(mode="Ontladen")
        f.config["ev_guard"] = Mock(side_effect=AssertionError("unused"))
        limits.permit(f.ctrl, -230)
        f.wizard.data["ev_priority"] = {"enabled": False}
        limits.permit(f.ctrl, -230)
        f.config["ev_guard"].assert_not_called()
        # No heartbeat must never pass as a pre-feature install when enabled.
        f.wizard.data["ev_priority"]["enabled"] = True
        self.deny(f, -230)
        self.assertIsNone(limits.permit(f.ctrl, 0))

    def test_ev_each_check_uses_live_phase_data_and_strictest_charge_limit(self):
        f = Fixture(mode="Automatisch")
        f.plan.attributes["slots"][0]["power_w"] = 2200
        f.device.inverter.ac_power = -300
        f.states["sensor.vp_grid_power"].attributes["source_reported_ts"] = str(NOW-1.1)
        f.states["input_number.vp_main_limit_a"].state = "22.5"
        guard, op = f.ev_priority(1380, 1470)
        limits.permit(f.ctrl, 1380)
        guard.assert_called_once_with(now=NOW, grid_w=230, ac_w=-300, volts=230, amps=1,
                                      main_a=22.5, fuse_a=25, p1_at=NOW-1.1)
        self.deny(f, 1390)
        guard.return_value = 590
        self.deny(f, 600)
        limits.permit(f.ctrl, 590)
        guard.return_value = None
        self.deny(f, 1390)
        op["ev_limit_w"] = None
        guard.return_value = 0
        self.deny(f, 10)
        self.deny(f, -10)
        guard.return_value = None
        limits.permit(f.ctrl, 2200)
        # A permissive EV limit never overrides the BMS, wiring, or P1.
        guard.return_value = 3680
        f.battery.max_charge_power = 500
        self.deny(f, 510)
        limits.permit(f.ctrl, 500)
        f.states["sensor.vp_voltage"].attributes["source_reported_ts"] = NOW-6
        self.deny(f, 500)

    def test_ev_limits_do_not_grant_power_without_a_current_positive_charge_plan(self):
        f = Fixture(mode="Automatisch")
        guard, op = f.ev_priority(None, 3680)
        row = f.plan.attributes["slots"][0]
        limits.permit(f.ctrl, 70)
        self.deny(f, 80)  # Never bypass the 78 W plan with a wider live cap.
        row["power_w"] = 0
        op.update(peak_allowed=True, peak_floor_pct=20, peak_resume_pct=21)
        self.deny(f, -10)
        self.deny(f, 10)
        op.update(recovery_w=300)
        f.battery.soc = 11
        self.deny(f, 200)
        f.battery.soc = 50
        op.update(recovery_w=0)
        row.update(power_w=-500)
        self.deny(f, -100)
        self.deny(f, 10)
        f.states["input_select.vp_strategy"].state = "Prijsbanden"
        row.update(power_w=900, lookahead=False, band="middle")
        self.deny(f, 300)
        row.update(band="low")
        limits.permit(f.ctrl, 300)
        guard.return_value = None
        row.update(power_w=-500, band="high")
        limits.permit(f.ctrl, -100)
        for mode, watts in (("Laden", 300), ("Verkopen", -300), ("Ontladen", -300)):
            with self.subTest(mode=mode):
                f = Fixture(mode=mode)
                _, op = f.ev_priority(3680, None)
                if mode == "Laden":
                    op.update(active=True, id="job", kind="charge", source="mixed", power_w=800,
                              target_pct=90, override=True, started_ts=NOW-5, until_ts=NOW+80)
                with self.assertRaisesRegex(limits.CeasePower, "^ev$"):
                    limits.permit(f.ctrl, watts)
                self.assertIsNone(limits.permit(f.ctrl, 0))

    def test_ev_cannot_charge_during_quarter_handover_from_a_previous_charge_row(self):
        f = Fixture(mode="Automatisch")
        guard, _ = f.ev_priority(None, None)
        edge = NOW // 900 * 900
        now = edge + 2
        # Exercise the EV condition independently of the planner's transition check.
        row = dict(lookahead=True, band="low", power_w=800, end=iso(edge))
        with patch.object(limits, "time", return_value=now):
            guard.return_value = 800
            with self.assertRaisesRegex(limits.CeasePower, "^ev$"):
                limits._ev_permission(f.wizard, f.states["sensor.vp_bediening"].attributes,
                                      row, "Automatisch", 800, grid_w=0, ac_w=0, volts=230,
                                      amps=0, main_a=25, fuse_a=25, p1_at=now)

    def test_ev_invalid_or_missing_guard_or_heartbeat_never_allows_nonzero(self):
        for case in ("absent", "broken", "missing_panel", "missing_limit", "bad_marker",
                     "bad_config", "stale_panel", "restored", "missing_session"):
            with self.subTest(case=case):
                f = Fixture(mode="Automatisch")
                guard, op = f.ev_priority(None, None)
                if case == "absent": del f.config["ev_guard"]
                if case == "broken": guard.side_effect = LookupError("private details")
                if case == "missing_panel": del f.states["sensor.vp_bediening"]
                if case == "missing_limit": del op["ev_limit_w"]
                if case == "bad_marker": op["ev_enabled"] = 1
                if case == "bad_config": f.wizard.data["ev_priority"]["enabled"] = 1
                if case == "stale_panel": f.states["sensor.vp_bediening"].last_reported = when(NOW-6)
                if case == "restored": op["restored"] = True
                if case == "missing_session": del f.wizard.data["ev_priority"]
                self.deny(f, 70)
                self.deny(f, -70)
                self.assertIsNone(limits.permit(f.ctrl, 0))
        for value in (True, False, -1, 3681, "100", 100.0, float("nan")):
            for panel, live in ((value, None), (None, value)):
                with self.subTest(panel=panel, live=live):
                    f = Fixture(mode="Automatisch")
                    f.ev_priority(panel, live)
                    self.deny(f, 70)
                    self.deny(f, -70)

    def test_power_limit_belongs_to_the_user_not_the_driver(self):
        self.assertEqual(limits.MAX_CHARGE_W, 3680)
        for size in (8, 12, 16):
            for suffix in ("", "@single-35", "@L1-25", "@L2-32", "@L3-25"):
                with self.subTest(kwh=size, connection=suffix):
                    f = Fixture(f"fixed_{size}{suffix}")
                    limits.permit(f.ctrl, 3680)
                    self.deny(f, 3681)
                    f.states["input_number.vp_charge_limit_w"].state = "3200"
                    limits.permit(f.ctrl, 3200)
                    self.deny(f, 3201)
                    self.deny(f, 3680)
                    f.battery.max_charge_power = 2900
                    limits.permit(f.ctrl, 2900)
                    self.deny(f, 2901)

    def test_native_and_rendered_meter_attributes(self):
        f = Fixture()
        for state, _, _, _ in limits.P1.values():
            attrs = f.states[state].attributes
            attrs.update(source_reported_ts=str(NOW - 1.1), source_polarity="1")
        limits.permit(f.ctrl, 70)
        for raw in ("not a number", "nan", None, "inf", True, str(NOW - 6)):
            f.states["sensor.vp_grid_power"].attributes["source_reported_ts"] = raw
            self.deny(f)
        f = Fixture("plug_4")
        f.meters["grid"]["polarity"] = -1
        self.deny(f)
        f.states["sensor.vp_grid_power"].attributes["source_polarity"] = "-1"
        limits.permit(f.ctrl, 70)
        f = Fixture()
        f.meters["grid"]["polarity"] = -1
        f.states["sensor.vp_grid_power"].attributes["source_polarity"] = "-1"
        self.deny(f)
        for key in ("confirmed", "soc", "battery", "grid"):
            f = Fixture()
            del f.meters[key]["polarity"]
            self.deny(f)


class HouseHandover(unittest.TestCase):
    """Only a forecast change during a verified household transfer may continue."""

    def setUp(self):
        self.enterContext(patch.object(limits, "time", return_value=NOW))
        self.enterContext(patch.object(limits, "monotonic", return_value=1000))

    def running(self, old=-780, new=-590, previous=320, ac=320, grid=0):
        f = Fixture(name="fixed_8", mode="Automatisch")
        f.states["input_select.vp_netverkoop"].state = "Uit"
        f.states["sensor.vp_grid_power"].state = str(grid)
        f.plan.attributes["slots"][0].update(power_w=new, solver_min_soc_pct=10, peak_min_soc_pct=10)
        f.readings.data.captured_s = {"inverter": 999}
        f.device.inverter.ac_power = ac
        f.device.dispatch_command = object()
        bus = f.device.modbus_unit
        bus.owned, bus.pending, bus.last_ack_power = (1,), None, -previous
        f.ctrl.mode, f.ctrl._issued_wall = "on", NOW - 1
        prefix = f.ctrl._request_context() + (f.plan.attributes["session_id"], "fixed_8", "test", True)
        f.ctrl._grant_context = prefix + (old, None, None, 10, 10)

        def context():
            row = f.plan.attributes["slots"][0]
            return prefix + (row["power_w"], None, None, row["solver_min_soc_pct"], row["peak_min_soc_pct"])
        f.ctrl._request_context = context
        return f

    def test_forecast_changes_under_same_control_without_extending_grant(self):
        for old, new, previous, ac, grid, request in (
                (-410, -398, 360, 362, 22, -380),
                (-780, -590, 320, 320, 0, -320),
                (-450, -395, 520, 523, 34, -550)):
            f = self.running(old, new, previous, ac, grid)
            original = f.ctrl._grant_context
            limits.permit(f.ctrl, request)
            self.assertIs(f.ctrl._grant_context, original)
            self.assertEqual(f.ctrl._issued_wall, NOW - 1)
            # Changed demand while waiting for the I/O lock.
            f.states["sensor.vp_grid_power"].state = "-1"
            with self.assertRaisesRegex(limits.CeasePower, "plan"):
                limits.permit(f.ctrl, request)

    def test_charge_stop_reversal_and_sales_do_not_inherit_grant(self):
        for old, new, power in [(-450, 0, -320), (-450, 60, -320), (510, 610, 300),
                                (0, -320, -320), (500, -450, -320), (-780, -590, 240)]:
            with self.assertRaisesRegex(limits.CeasePower, "plan"):
                limits.permit(self.running(old, new).ctrl, power)
        for policy in ("Alleen met knop", "Automatisch na koken", "unavailable"):
            f = self.running()
            f.states["input_select.vp_netverkoop"].state = policy
            with self.assertRaisesRegex(limits.CeasePower, "plan"):
                limits.permit(f.ctrl, -320)
        f = self.running()
        f.states["input_select.vp_netverkoop"].last_changed = when(NOW)
        with self.assertRaisesRegex(limits.CeasePower, "plan"):
            limits.permit(f.ctrl, -320)

    def test_refresh_needs_owned_live_authority_and_fresh_demand(self):
        for case in ("idle", "pending", "no_ack", "reverse", "no_command", "auto", "old_ac",
                     "old_p1", "export", "fall", "unsettled", "higher_floor", "lost_floor",
                     "changed_min", "low_soc"):
            with self.subTest(case=case):
                f = self.running()
                bus = f.device.modbus_unit
                row = f.plan.attributes["slots"][0]
                if case == "idle": bus.owned = None
                if case == "pending": bus.pending = (1,)
                if case == "no_ack": bus.last_ack_power = None
                if case == "reverse": bus.last_ack_power = 320
                if case == "no_command": f.device.dispatch_command = None
                if case == "auto": f.ctrl.mode = "auto"
                if case == "old_ac": f.readings.data.captured_s["inverter"] = 997
                if case == "old_p1":
                    for eid, *_ in limits.P1.values():
                        f.states[eid].attributes["source_reported_ts"] = NOW - 2.6
                if case == "export": f.states["sensor.vp_grid_power"].state = "-20"
                if case == "fall": f.device.inverter.ac_power = 315
                if case == "unsettled": f.device.inverter.ac_power = 375
                if case == "higher_floor": row["peak_min_soc_pct"] = 70
                if case == "lost_floor": row["peak_min_soc_pct"] = None
                if case == "changed_min": row["solver_min_soc_pct"] = 22
                if case == "low_soc": f.battery.soc = 10
                with self.assertRaises(limits.CeasePower):
                    limits.permit(f.ctrl, -320)

    def test_profile_plan_fuse_alarm_and_bms_are_still_enforced(self):
        for case in ("invalid", "profile", "ownership", "alarm", "BMS", "local", "expiry", "P1"):
            with self.subTest(case=case):
                f = self.running()
                if case == "invalid": f.plan.attributes["valid"] = False
                if case == "profile": f.wizard.data["profile_revision"] = 99
                if case == "ownership": f.states["input_boolean.vp_remote_owned"].state = "off"
                if case == "alarm": f.battery.warning = 1
                if case == "BMS": f.battery.max_discharge_power = 250
                if case == "local": f.states["input_number.vp_discharge_limit_w"].state = "250"
                if case == "expiry": f.ctrl._duration = lambda: 0
                if case == "P1": f.states["sensor.vp_grid_power"].state = "unavailable"
                with self.assertRaises(Denied):
                    limits.permit(f.ctrl, -320)


class ChargeHandoverTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(limits, "time", return_value=NOW))
        self.enterContext(patch.object(limits, "monotonic", return_value=1000))

    def ongoing(self, new=2079):
        f = HouseHandover().running(2708, new, -2700, -2700, 2902)
        f.device.dispatch_command = NS(target_soc=100, power=-2700)
        f.states["sensor.vp_grid_current"].state = "12.375"
        f.states["sensor.vp_voltage"].state = "234.5"
        f.add("sensor.vp_bediening", "Automatisch", active=False, minimum_pct=15, recovery_w=0)
        return f

    def test_only_narrows_with_no_change_of_grant_or_target(self):
        for plan, requested, limit in [(3200, 2700, 2700), (2003, 1880, 1880),
                                       (2079, 2700, 2070), (10, 2700, 10)]:
            f = self.ongoing(plan)
            original = f.ctrl._grant_context
            self.assertEqual(limits.permit(f.ctrl, requested), limits.ChargeHandover(limit, 100))
            self.assertIs(f.ctrl._grant_context, original)
            self.assertEqual(f.ctrl._issued_wall, NOW - 1)

    def test_cannot_start_reverse_extend_or_use_stale_measurements(self):
        for plan in (0, 9, -100, 3681, True, float("nan")):
            with self.subTest(plan=plan), self.assertRaises(Denied):
                limits.permit(self.ongoing(plan).ctrl, 2700)
        for case in ("idle", "pending", "no_ack", "last_zero", "reverse", "ramp", "stale",
                     "old_p1", "target", "full", "sale", "floor", "recovery", "expiry",
                     "alarm", "mode", "no_command", "more", "bms", "local", "branch", "grid",
                     "profile", "disabled", "ev", "invalid", "bad_p1", "ev_guard", "app", "change"):
            with self.subTest(case=case):
                f = self.ongoing()
                bus = f.device.modbus_unit
                if case == "idle": bus.owned = None
                if case == "pending": bus.pending = (1,)
                if case == "no_ack": bus.last_ack_power = None
                if case == "last_zero": bus.last_ack_power = 0
                if case == "reverse": bus.last_ack_power = -2700
                if case == "ramp": f.device.inverter.ac_power = -2550
                if case == "stale": f.readings.data.captured_s["inverter"] = 997
                if case == "old_p1":
                    for eid, *_ in limits.P1.values():
                        f.states[eid].attributes["source_reported_ts"] = NOW - 2.6
                if case == "target": f.device.settings.charge_cutoff_soc = 95
                if case == "full": f.battery.soc = 100
                if case == "sale": f.states["input_select.vp_netverkoop"].state = "Automatisch na koken"
                if case == "floor": f.plan.attributes["slots"][0]["peak_min_soc_pct"] = 20
                if case == "recovery": f.states["sensor.vp_bediening"].attributes["recovery_w"] = 800
                if case == "expiry": f.ctrl._duration = lambda: 0
                if case == "alarm": f.battery.fault = 1
                if case == "mode": f.ctrl.mode = "off"
                if case == "no_command": f.device.dispatch_command = None
                if case == "bms": f.battery.max_charge_power = 2069
                if case == "local": f.states["input_number.vp_charge_limit_w"].state = "2060"
                if case == "branch": f.states["input_number.vp_branch_limit_a"].state = "8"
                if case == "grid": f.states["input_number.vp_main_limit_a"].state = "10"
                if case == "profile": f.wizard.data["profile_revision"] = 999
                if case == "disabled": f.states["input_boolean.vp_control_enabled"].state = "off"
                if case == "ev": f.ev_priority(0, None)
                if case == "ev_guard": f.ev_priority(None, 2000)
                if case == "app": f.add("input_number.vp_app_charge_limit_w", 2000)
                if case == "change": f.add("input_number.vp_app_charge_limit_w", 3000).last_changed = when(NOW)
                if case == "invalid": f.plan.attributes["valid"] = False
                if case == "bad_p1": f.states["sensor.vp_grid_power"].state = "unavailable"
                with self.assertRaises(Denied):
                    limits.permit(f.ctrl, 2710 if case == "more" else 2700)
