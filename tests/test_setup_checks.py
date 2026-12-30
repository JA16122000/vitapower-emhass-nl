"""Diagnose a synthetic HA state machine without starting HA or issuing live service calls."""
import importlib.util
import json
import sys
import unittest
from datetime import datetime, time, timedelta
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
NL = ZoneInfo("Europe/Amsterdam")
spec = importlib.util.spec_from_file_location("vp_diagnostics", ROOT / "custom_components/vitapower_setup/diagnose.py")
checks = importlib.util.module_from_spec(spec)
dt = SimpleNamespace(get_default_time_zone=lambda: NL)
with patch.dict(sys.modules, {"homeassistant.util": SimpleNamespace(dt=dt)}):
    spec.loader.exec_module(checks)


def state(value, **attrs):
    # Values without an explicit change timestamp predate the simulated quarter.
    old = datetime(2026, 1, 1, tzinfo=NL)
    return SimpleNamespace(state=str(value), attributes=attrs, last_changed=old, last_updated=old, last_reported=old)


class EntryState(Enum):
    LOADED = "loaded"
    SETUP_RETRY = "setup_retry"
    NOT_LOADED = "not_loaded"


class Diagnostics(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 30, 12, 5, tzinfo=NL).timestamp()
        self.entries = {}
        self.hass = SimpleNamespace(states={}, config=SimpleNamespace(),
                                    config_entries=SimpleNamespace(
                                        async_entries=lambda domain: [e for e in self.entries.values() if e.domain == domain],
                                        async_get_entry=self.entries.get))
        self.settings = {"hardware": {}, "planner": {}, "has_ha_token": False, "has_emhass_token": False}

    def report(self):
        return checks.check_installation(self.hass, config=self.settings, now=self.now,
                                         supported_profiles=("fixed_8", "plug_4"))

    def item(self, name):
        return next(c for c in self.report()["checks"] if c["id"] == name)

    def prices(self, day):
        first = int(datetime.combine(day, time.min, NL).timestamp())
        end = int(datetime.combine(day + timedelta(days=1), time.min, NL).timestamp())
        rows = [{"start": t, "end": t + 900, "price": -0.03} for t in range(first, end, 900)]
        self.hass.states["sensor.vp_prices"] = state(len(rows), status="ok", source="Zonneplan", slots=rows)
        return rows

    def prepare(self):
        states = self.hass.states
        states["input_select.vp_mode"] = state("Automatisch")
        states["input_select.vp_price_source"] = state("Zonneplan")
        states["input_boolean.vp_control_enabled"] = state("off")
        day = datetime.fromtimestamp(self.now, NL).date()
        self.prices(day)
        first = int(self.now // 900) * 900
        session = datetime.fromtimestamp(first - 3, NL).isoformat()
        states["input_text.vp_plan_session"] = state(session)
        states["input_text.vp_release_session"] = state(session)
        states["input_text.vp_release_session"].last_changed = datetime.fromtimestamp(first - 1, NL)
        self.settings["hardware"]["installation_profile"] = "fixed_8"
        self.settings["planner"]["model"] = {"installation_profile": "fixed_8"}
        self.settings["confirmed_profile"] = "fixed_8"
        states["sensor.vp_plan"] = state("ready", valid=True, price_source="Zonneplan", installation_profile="fixed_8",
                                         prices_updated_at=states["sensor.vp_prices"].last_updated.isoformat(),
                                         session_id=session, solve_started_at=self.now - 3,
                                         generated_at=self.now - 2, valid_until=first + 900,
                                         slots=[{"start": first, "end": first + 900, "band": "middle", "power_w": 0}])
        for _, (eid, _, unit, _) in checks.METER_FIELDS.items():
            states[eid] = state(16, unit_of_measurement=unit, source_reported_ts=self.now)
        states["sensor.vp_voltage"] = state(228, unit_of_measurement="V", source_reported_ts=self.now)
        self.entries["drv"] = SimpleNamespace(domain="vitapower_setup", data={"driver": {"read_only": False}}, state=EntryState.LOADED)
        states["sensor.vp_control_advice"] = state(0, unit_of_measurement="W")
        for key in checks.LIMITS:
            states[key] = state(10)
        for key in checks.HARDWARE_LABELS:
            eid = "sensor.test_" + key
            self.settings["hardware"][key] = eid
            states[eid] = state("off" if "fault" in key or "warning" in key else "10")
        states[self.settings["hardware"]["writer_number"]].attributes["opstartbeveiliging"] = 1
        v = state(228, unit_of_measurement="V")
        v.last_reported = datetime.fromtimestamp(self.now, NL)
        states[self.settings["hardware"]["inverter_voltage"]] = v
        self.settings.update(has_ha_token=True, has_emhass_token=True)

    def test_blank_instance_lists_actions(self):
        report = self.report()
        self.assertEqual(report["status"], "ontbreekt")
        self.assertIn("pakketmap", report["next_step"])
        self.assertIn("Plaats zelf", report["next_step"])
        self.assertIn("Home-Assistant-installatie.zip", report["next_step"])
        self.assertNotIn("De wizard plaatst", report["next_step"])
        self.assertEqual(self.item("driver")["url"], checks.DRIVER)
        self.assertIn("tokens", self.item("emhass")["action"])
        self.assertTrue(all(c["action"] and c["url"] for c in report["checks"]))
        self.assertEqual(self.hass.states, {})

    def test_readonly_trial_and_enabled_ready(self):
        self.prepare()
        self.assertEqual(self.report()["status"], "proefbedrijf")
        self.assertEqual(self.item("switch")["status"], "optioneel")
        self.hass.states["input_boolean.vp_control_enabled"] = state("on")
        self.assertEqual(self.report()["status"], "gereed")
        self.hass.states["input_number.vp_charge_limit_w"] = state("0")
        self.assertEqual(self.report()["status"], "ontbreekt")
        self.assertIn("laadvermogen", self.item("limits")["action"])

    def test_data_old_driver_present_not_claimed_ready(self):
        self.prepare()
        self.hass.states["sensor.vp_grid_power"].attributes["source_reported_ts"] = self.now - 20
        self.assertEqual(self.item("p1")["status"], "wachten")
        self.hass.states["sensor.vp_grid_power"].attributes["restored"] = True
        self.assertEqual(self.item("p1")["status"], "ontbreekt")
        self.assertEqual(self.item("driver")["status"], "ok")
        self.hass.states[self.settings["hardware"]["battery_fault"]] = state("on")
        self.assertIn("alarm", self.item("hardware")["action"])
        self.entries["drv"].state = EntryState.SETUP_RETRY
        self.assertEqual(self.item("driver")["status"], "ontbreekt")

    def test_nl_p1_diagnosis_tracks_both_five_second_deadlines(self):
        self.prepare()
        states = self.hass.states
        writer = states[self.settings["hardware"]["writer_number"]]
        p1 = [states[checks.METER_FIELDS[key][0]] for key in ("grid", "voltage", "current")]
        for sensor in p1:
            sensor.attributes["source_reported_ts"] = self.now - 10
        self.assertEqual(self.item("p1")["status"], "ok")
        for sensor in p1:
            sensor.attributes["source_reported_ts"] -= 0.01
        self.assertEqual(self.item("p1")["status"], "wachten")
        writer.attributes["driver"] = "VitaPower NL 0.6.6"
        for sensor in p1:
            sensor.attributes["source_reported_ts"] = self.now - 5
            sensor.last_reported = datetime.fromtimestamp(self.now - 5, NL)
        self.assertEqual(self.item("p1")["status"], "ok")
        p1[1].last_reported = datetime.fromtimestamp(self.now - 5.01, NL)
        issue = self.item("p1")
        self.assertEqual(issue["status"], "wachten")
        self.assertIn("Home Assistant", issue["action"])
        self.assertIn("fasespanning", issue["action"])
        self.assertIn("5 seconden", issue["action"])
        p1[1].last_reported = p1[0].last_reported
        p1[2].attributes["source_reported_ts"] -= 0.01
        issue = self.item("p1")
        self.assertEqual(issue["status"], "wachten")
        self.assertIn("brontijd", issue["action"])
        self.assertIn("fasestroom", issue["action"])

    def test_communication_pause_is_visible_without_revoking_profile_or_manual_off(self):
        self.prepare()
        self.hass.states["input_boolean.vp_control_enabled"] = state("on")
        self.hass.states["input_boolean.vp_control_paused"] = state("on")
        self.hass.states["input_datetime.vp_control_recovery_after"] = state("later",timestamp=self.now+120)
        self.assertEqual(self.report()["status"],"wachten")
        self.assertEqual(self.report()["confirmed_profile"],"fixed_8")
        self.assertIn("120 seconden",self.item("control_recovery")["action"])
        self.hass.states["input_boolean.vp_control_enabled"].state = "off"
        self.assertEqual(self.report()["status"],"proefbedrijf")
        self.assertFalse(any(c["id"] == "control_recovery" for c in self.report()["checks"]))

    def test_plan_expiry_auth_and_secret_redaction(self):
        self.prepare()
        p = self.hass.states["sensor.vp_plan"]
        p.attributes["valid_until"] = self.now - 1
        self.assertEqual(self.item("emhass")["status"], "wachten")
        self.assertEqual(self.item("plan")["status"], "wachten")
        p.state = "invalid"
        p.attributes["reason"] = "EMHASS: HTTP 401 bij https://token.example/dont-leak-me"
        self.settings["planner"]["ha_token"] = "dont-leak-me"
        self.assertEqual(self.item("emhass")["status"], "ontbreekt")
        self.assertIn("EMHASS-API-token", self.report()["next_step"])
        self.assertNotIn("dont-leak-me", json.dumps(self.report()))

    def test_price_change_full_days_and_missing_slot(self):
        self.prepare()
        self.hass.states["input_select.vp_price_source"] = state("Tibber (EUR)")
        self.assertEqual(self.item("prices")["url"], checks.TIBBER)
        self.assertEqual(self.item("plan")["status"], "wachten")
        self.hass.states["input_select.vp_price_source"] = state("Zonneplan")
        for m, d, expected in ((3, 29, 92), (10, 25, 100)):
            local = datetime(2026, m, d, 13, tzinfo=NL)
            self.now = local.timestamp()
            rows = self.prices(local.date())
            self.assertEqual(len(rows), expected)
            self.assertEqual(self.item("prices")["status"], "ok")
            rows.pop()
            self.assertEqual(self.item("prices")["status"], "ontbreekt")

    def test_price_revision_replaced_before_solve_is_rejected(self):
        self.prepare()
        prices = self.hass.states["sensor.vp_prices"]
        prices.last_updated += timedelta(seconds=1)
        self.assertEqual(self.item("plan")["status"], "wachten")

    def test_confirmation_and_live_plan_are_required_for_physical_readiness(self):
        self.prepare()
        self.assertEqual(self.report()["confirmed_profile"], "fixed_8")
        self.hass.states["input_boolean.vp_control_enabled"] = state("on")
        for invalid in (None, "", "other", [], "plug_4", "monitor_only"):
            with self.subTest(profile=invalid):
                self.settings["hardware"]["installation_profile"] = invalid
                self.assertIsNone(self.report()["confirmed_profile"])
                self.assertEqual(self.item("installation_profile")["status"], "ontbreekt")
                self.assertEqual(self.report()["next_url"], checks.SETTINGS)
                self.assertEqual(self.report()["status"], "ontbreekt")
        self.settings["hardware"]["installation_profile"] = "fixed_8"
        self.hass.states["sensor.vp_plan"].attributes["installation_profile"] = "plug_4"
        self.assertEqual(self.item("installation_profile")["status"], "wachten")
        self.assertEqual(self.report()["confirmed_profile"], "fixed_8")
        self.assertEqual(self.report()["status"], "ontbreekt")
        self.hass.states["sensor.vp_plan"].attributes["installation_profile"] = "fixed_8"
        self.assertEqual(self.report()["status"], "gereed")
        self.settings["profile_change_pending"] = True
        self.assertIsNone(self.report()["confirmed_profile"])
        self.assertEqual(self.report()["status"], "ontbreekt")

    def test_explicit_shadow_profile_preserves_planning_without_physical_requirements(self):
        self.prepare()
        self.settings["hardware"] = {"installation_profile": "monitor_only"}
        self.settings["planner"]["model"]["installation_profile"] = "monitor_only"
        self.hass.states["sensor.vp_plan"].attributes["installation_profile"] = "monitor_only"
        self.entries.clear()
        report = self.report()
        self.assertEqual(report["status"], "proefbedrijf")
        self.assertNotIn("driver", [item["id"] for item in report["checks"]])
        self.assertIsNone(report["next_url"])
        self.hass.states["input_boolean.vp_control_enabled"] = state("on")
        self.assertEqual(self.report()["status"], "ontbreekt")
        self.assertIn("Zet de fysieke hoofdschakelaar uit", self.report()["next_step"])

    def test_p1_help_uses_the_installed_guide_or_public_fallback(self):
        self.assertEqual(self.item("p1")["url"], checks.METER_HELP)
        self.prepare()
        del self.hass.states["sensor.vp_grid_current"]
        self.assertEqual(self.item("p1")["url"], "/vitapower_setup/static/vitapower-hulp/index.html#onderdelen")

    def test_specific_missing_files_and_synchronization(self):
        self.prepare()
        self.settings["missing_files"] = ["vitapower/meters.yaml", "secret-file", "vitapower/tibber.yaml"]
        item = self.item("missing_files")
        self.assertIn("vitapower/meters.yaml", item["action"])
        self.assertNotIn("secret-file", item["action"])
        self.assertNotIn("tibber", item["action"])
        self.hass.states["sensor.vp_grid_current"].attributes["source_reported_ts"] = self.now - 2
        self.assertIn("telegram", self.item("p1")["action"])
        self.hass.states["input_number.vp_main_limit_a"] = state(0.4)
        self.assertIn("hoofdaansluiting", self.item("limits")["action"])

    def test_same_response_total_lag_has_phase_source_guidance_without_relaxing_bounds(self):
        self.prepare()
        states = self.hass.states
        for name, value in (("grid_power",1179), ("voltage",230), ("grid_current",3.109)):
            states["sensor.vp_" + name].state = str(value)
        self.assertEqual(self.item("p1")["status"], "wachten")
        self.assertIn("L1-kanalen", self.item("p1")["action"])
        self.assertIn("JSON-velden", self.item("p1")["action"])
        states["sensor.vp_grid_power"].state = "715"
        self.assertEqual(self.item("p1")["status"], "ok")
        states["sensor.vp_voltage"].state = "206"
        self.assertEqual(self.item("p1")["status"], "wachten")
        self.assertIn("207–253 V", self.item("p1")["action"])

    def test_existing_yaml_install_without_wizard_fields(self):
        self.prepare()
        self.settings = None
        self.assertEqual(self.report()["status"], "proefbedrijf")
        self.assertEqual(self.item("emhass")["status"], "ok")

    def test_old_and_restored_writer_cannot_pass_startup_protection(self):
        self.prepare()
        self.hass.states["input_boolean.vp_control_enabled"] = state("on")
        writer = self.hass.states[self.settings["hardware"]["writer_number"]]
        for value in (None, "1", True, 2):
            writer.attributes["opstartbeveiliging"] = value
            self.assertEqual(self.item("driver_guard")["status"], "ontbreekt")
            self.assertEqual(self.report()["status"], "ontbreekt")
        writer.attributes.update(opstartbeveiliging=1, restored=True)
        self.assertEqual(self.item("driver_guard")["status"], "ontbreekt")

    def test_return_to_auto_is_waiting_only_for_a_recent_mode_switch(self):
        self.prepare()
        states = self.hass.states
        states["input_boolean.vp_control_enabled"] = state("on")
        mode = states["input_select.vp_mode"]
        mode.last_changed = datetime.fromtimestamp(self.now - 1, NL)
        report = self.report()
        self.assertEqual(report["status"], "wachten")
        self.assertEqual(self.item("release")["status"], "wachten")
        self.assertNotIn("accu is vrijgegeven", report["next_step"])
        self.assertIn("Automatisch", report["summary"])
        states["input_text.vp_release_session"].state = "pending"
        self.assertEqual(self.report()["status"], "ontbreekt")
        states["input_text.vp_release_session"].state = states["input_text.vp_plan_session"].state
        states["sensor.vp_plan"].attributes["solve_started_at"] = self.now - 45
        mode.last_changed = datetime.fromtimestamp(self.now - 31, NL)
        self.assertEqual(self.report()["status"], "ontbreekt")
        states["sensor.vp_plan"].attributes["solve_started_at"] = self.now - 3
        self.assertEqual(self.report()["status"], "gereed")

    def test_voltage_p1_and_plan_release_are_independent_requirements(self):
        self.prepare()
        v = self.hass.states[self.settings["hardware"]["inverter_voltage"]]
        v.last_reported = datetime.fromtimestamp(self.now - 17, NL)
        self.assertEqual(self.item("inverter_voltage")["status"], "wachten")
        self.assertEqual(self.item("p1")["status"], "ok")
        del self.settings["hardware"]["inverter_voltage"]
        self.assertEqual(self.item("inverter_voltage")["status"], "ontbreekt")
        self.hass.states["input_boolean.vp_control_enabled"] = state("on")
        release = self.hass.states["input_text.vp_release_session"]
        release.last_changed = datetime.fromtimestamp(self.now - 1, NL)
        self.assertEqual(self.item("release")["status"], "wachten")
        release.state = "pending"
        self.assertEqual(self.item("release")["status"], "wachten")
        self.hass.states["input_text.vp_plan_session"] = state("stopped")
        self.assertEqual(self.item("plan")["status"], "wachten")

    def test_old_price_revision_and_previous_quarter_solve_are_rejected(self):
        self.prepare()
        self.hass.states["sensor.vp_prices"].last_updated = datetime.fromtimestamp(self.now, NL)
        self.assertEqual(self.item("plan")["status"], "wachten")
        self.prepare()
        plan = self.hass.states["sensor.vp_plan"]
        plan.attributes["solve_started_at"] = int(self.now // 900) * 900 - 1
        self.assertEqual(self.item("plan")["status"], "wachten")

    def test_recent_prepared_plan_is_ready_for_one_minute_only(self):
        self.prepare()
        edge = (int(self.now//900)+1)*900
        self.hass.states["sensor.vp_plan"].attributes.update(
            solve_started_at=edge-30,generated_at=edge-29,valid_until=edge,
            slots=[{"start":edge,"end":edge+900,"band":"middle","power_w":0}])
        self.now = edge+1
        # Isolate the plan gate; other live telemetry must remain fresh separately.
        args = [self.hass.states[x] for x in ("sensor.vp_plan","input_text.vp_plan_session",
                                             "input_select.vp_price_source","sensor.vp_prices")]
        self.assertTrue(checks._current_plan(*args,self.now))
        self.assertFalse(checks._current_plan(*args,edge+60))
        self.hass.states["sensor.vp_plan"].attributes["solve_started_at"] = edge-91
        self.assertFalse(checks._current_plan(*args,self.now))
    def test_native_counters_follow_renames_and_stay_on_the_selected_device(self):
        driver = "vitapower_setup"
        writer_id = "number.renamed"
        writer = SimpleNamespace(platform=driver, unique_id="tower_power_setpoint",
                                 disabled_by=None, device_id="A", config_entry_id="entry")
        ids = {"tower_energy_charged_from_grid_today": "sensor.renamed_ac",
               "tower_energy_discharged_today": "sensor.renamed_out"}
        entities = {writer_id: writer, **{eid: SimpleNamespace(device_id="A", config_entry_id="entry", disabled_by=None)
                                          for eid in ids.values()}}
        registry = SimpleNamespace(async_get=entities.get,
                                   async_get_entity_id=lambda domain, platform, uid: ids.get(uid))
        self.settings["hardware"]["writer_number"] = writer_id
        def read():
            return checks.daily_energy_entities(registry, self.settings)
        self.assertEqual(read(), {"charged_ac": "sensor.renamed_ac", "discharged": "sensor.renamed_out"})
        entities["sensor.renamed_ac"].disabled_by = "user"
        entities["sensor.renamed_out"].device_id = "B"
        self.assertEqual(read(), {"charged_ac": None, "discharged": None})
        self.prepare()
        self.hass.states["input_boolean.vp_control_enabled"] = state("on")
        self.assertEqual(self.item("daily_energy")["status"], "optioneel")
        self.assertEqual(self.report()["status"], "gereed")
