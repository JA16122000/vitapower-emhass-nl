"""Decision snapshots and fixed-expiry plan handover, using the real macros."""

import json
import unittest
from datetime import datetime, timezone

import test_control


class ContinuityDiagnosticsTest(unittest.TestCase):
    def setUp(self):
        f = self.fixture = test_control.CommissioningTest()
        f.setUp()
        self.env = test_control.control_environment(
            states=f.states, state_attr=f.states.attr,
            integration_entities=lambda domain: f.status_entities if domain == "vitapower_setup" else [],
            device_id=lambda entity: None,
            config_entry_id=lambda entity: "setup_entry" if entity == f.status_id else None,
            config_entry_attr=lambda entry, key: f.entry_info[key] if entry == "setup_entry" else None,
        )
        module = self.env.get_template("vitapower_control.jinja").module
        self.status = test_control.as_function(module.control_status)

    def snapshot(self):
        f = self.fixture
        return self.status(f.hw, f.now_s)

    def automatic_plan(self, power=0):
        f = self.fixture
        f.states["input_select.vp_mode"].state = "Automatisch"
        f.add("input_select.vp_strategy", "Vooruit plannen")
        f.add("input_select.vp_price_source", "Test")
        f.add("sensor.vp_prices", 96, source="Test")
        stamp = datetime.fromtimestamp(f.now_s-1, timezone.utc)
        f.states["sensor.vp_prices"].last_updated = stamp
        q = f.now_s//900*900
        f.add("sensor.vp_plan", "ready", valid=True, installation_profile="fixed_8",
              session_id=f.states("input_text.vp_plan_session"), price_source="Test",
              prices_updated_at=stamp.isoformat(), solve_started_at=stamp.isoformat(),
              generated_at=stamp.isoformat(), valid_until=datetime.fromtimestamp(q+900,timezone.utc).isoformat(),
              plan_revision="revision-a", candidate_status="accepted", candidate_reason="",
              slots=[dict(start=q,end=q+900,band="middle",power_w=power,lookahead=True,
                          solver_min_soc_pct=20,reserve_credit_wh=800,soc_start_pct=50)])

    def test_goal_event_uses_complete_p1_and_does_not_bypass_bad_telemetry(self):
        from pathlib import Path
        f = self.fixture
        self.automatic_plan(0)
        f.states["input_select.vp_mode"].last_changed = datetime.fromtimestamp(f.now_s-.4, timezone.utc)
        f.add("input_boolean.vp_remote_owned", "on")
        f.states[f.hw["writer_select"]].state = "on"
        f.states[f.hw["remote_active"]].state = "on"
        f.states[f.hw["writer_number"]].attributes.update(driver="VitaPower NL test")
        for key in (f.hw["writer_number"], "sensor.vp_confirmed_setpoint"):
            f.states[key].last_changed = datetime.fromtimestamp(f.now_s-20, timezone.utc)
        f.add("sensor.vp_bediening", "Gestopt", minimum_pct=15, recovery_w=0, active=False,
              return_to_auto_ts=f.now_s-.5, last_result=dict(kind="charge", finished_ts=f.now_s-.2))
        f.states["sensor.vp_bediening"].last_reported = datetime.fromtimestamp(f.now_s-.1, timezone.utc)
        yaml = (Path(__file__).resolve().parents[1]/"packages"/"vitapower_meters.yaml").read_text(encoding="utf8")
        order = [line.split("default_entity_id: ")[1] for line in yaml.splitlines() if "default_entity_id: " in line]
        p1 = ["sensor.vp_grid_power","sensor.vp_voltage","sensor.vp_grid_current"]
        self.assertEqual(order[:3],p1)
        self.assertIn("sensor.vp_confirmed_setpoint",order[:-1])
        self.assertEqual(order[-1],"sensor.vp_soc")
        for key in p1:
            f.states[key].attributes["source_reported_ts"] = f.now_s-1.04
        for key in order:
            if key in p1:
                f.states[key].attributes["source_reported_ts"] = f.now_s-.05
                if key != p1[-1]:
                    self.assertIsNone(self.snapshot()["proposed_w"])
                    self.assertIn("0,6 s",self.snapshot()["p1_status"])
                    self.assertEqual(self.snapshot()["reason"],"meetgegevens_of_veiligheidscontrole")
            if key == "sensor.vp_soc":
                self.assertEqual(self.snapshot()["p1_status"],"ok")
                self.assertEqual(self.snapshot()["proposed_w"],0)
                self.assertEqual(self.snapshot()["reason"],"nul_na_opdracht")
        f.states[p1[-1]].attributes["source_reported_ts"] -= 1
        self.assertIsNone(self.snapshot()["proposed_w"])

    def test_normal_return_to_auto_is_distinct_from_a_missing_plan(self):
        f = self.fixture
        self.automatic_plan(1720)
        f.states["input_select.vp_mode"].last_changed = datetime.fromtimestamp(f.now_s-.4, timezone.utc)
        f.add("input_boolean.vp_remote_owned", "on")
        f.states[f.hw["writer_select"]].state = "on"
        f.states[f.hw["remote_active"]].state = "on"
        f.states[f.hw["writer_number"]].attributes.update(driver="VitaPower NL test")
        for key in (f.hw["writer_number"], "sensor.vp_confirmed_setpoint"):
            f.states[key].last_changed = datetime.fromtimestamp(f.now_s-20, timezone.utc)
        f.add("sensor.vp_bediening", "Gestopt", minimum_pct=15, recovery_w=0, active=False,
              return_to_auto_ts=f.now_s-.5, last_result=dict(kind="charge", finished_ts=f.now_s-.2))
        sensor = f.states["sensor.vp_bediening"]
        sensor.last_reported = datetime.fromtimestamp(f.now_s-.1, timezone.utc)
        status = self.snapshot()
        self.assertEqual(status["reason"], "nul_na_opdracht")
        self.assertEqual(status["proposed_w"], 0)
        test_control.PackageTest.setUpClass()
        source = test_control.PackageTest.package["template"][0]["actions"][1]["variables"]["advice"]
        advice = self.env.from_string(source)
        self.assertEqual(float(advice.render(hw=f.hw, sample_ts=f.now_s)), 0)
        f.states["input_boolean.vp_control_enabled"].state = "off"
        self.assertGreater(float(advice.render(hw=f.hw, sample_ts=f.now_s)), 0)
        f.states["input_boolean.vp_control_enabled"].state = "on"
        sensor.attributes["return_to_auto_ts"] = None
        self.assertEqual(self.snapshot()["reason"], "geen_geldig_plan")
        self.assertIsNone(self.snapshot()["proposed_w"])

    def test_snapshot_separates_proposal_command_ack_and_measurement(self):
        f = self.fixture
        f.add("input_boolean.vp_remote_owned", "on")
        f.states[f.hw["writer_select"]].state = "on"
        f.states[f.hw["remote_active"]].state = "on"
        f.states[f.hw["writer_number"]].state = "1000"
        f.states["sensor.vp_confirmed_setpoint"].state = "800"
        f.states["sensor.vp_battery_power"].state = "-600"
        result = self.snapshot()
        self.assertEqual(result["activity"], "Laden")
        self.assertEqual(result["proposed_w"], 1000)
        self.assertEqual(result["requested_w"], 1000)
        self.assertEqual(result["readback_w"], 800)
        self.assertIsNone(result["confirmed_w"])
        self.assertEqual(result["dispatch_status"], "Onbevestigd")
        self.assertEqual(result["measured_ac_w"], -600)
        self.assertEqual(result["planned_intent"], "onbekend")

    def test_user_off_pause_and_missing_measurements_are_distinct(self):
        f = self.fixture
        f.states["input_boolean.vp_control_enabled"].state = "off"
        self.assertEqual(self.snapshot()["reason"], "uitgeschakeld")
        f.states["input_boolean.vp_control_enabled"].state = "on"
        f.states["input_boolean.vp_control_paused"].state = "on"
        self.assertEqual(self.snapshot()["reason"], "wachten_op_herstel")
        f.states["input_boolean.vp_control_paused"].state = "off"
        f.states["sensor.vp_grid_power"].state = "unavailable"
        result = self.snapshot()
        self.assertEqual(result["activity"], "Wachten")
        self.assertEqual(result["reason"], "meetgegevens_of_veiligheidscontrole")
        self.assertEqual(result["p1_status"], "W ontbreekt")
        self.assertIsNone(result["proposed_w"])

    def test_zero_during_p1_release_is_not_a_confirmation(self):
        f = self.fixture
        active = f.states[f.hw["remote_active"]]
        native = f.states[f.hw["writer_select"]]
        ack = f.states["sensor.vp_confirmed_setpoint"]
        f.states["sensor.vp_battery_power"].state = "-3201"
        result = self.snapshot()
        self.assertEqual(result["dispatch_status"], "Vrijgegeven")
        self.assertEqual(result["readback_w"], 0)
        self.assertIsNone(result["confirmed_w"])
        self.assertEqual(result["measured_ac_w"], -3201)
        native.state = "on"
        self.assertEqual(self.snapshot()["dispatch_status"], "Onbevestigd")
        active.state = "on"
        self.assertEqual(self.snapshot()["dispatch_status"], "Onbevestigd")
        f.add("input_boolean.vp_remote_owned", "on")
        result = self.snapshot()
        self.assertEqual(result["dispatch_status"], "Bevestigd · 0 W")
        self.assertEqual(result["confirmed_w"], 0)
        self.assertEqual(result["measured_ac_w"], -3201)
        ack.attributes["source_reported_ts"] = f.now_s - 2
        self.assertIsNone(self.snapshot()["confirmed_w"])  # predates re-claim
        ack.attributes["source_reported_ts"] = f.now_s
        ack.last_reported = datetime.fromtimestamp(f.now_s-17, timezone.utc)
        self.assertIsNone(self.snapshot()["confirmed_w"])
        active.state = "unavailable"
        self.assertEqual(self.snapshot()["dispatch_status"], "Onbekend")

    def test_legitimate_candidate_idle_is_visible_and_does_not_hold_discharge(self):
        f = self.fixture
        self.automatic_plan(0)
        f.states[f.hw["writer_select"]].state = "on"
        f.states[f.hw["remote_active"]].state = "on"
        f.states[f.hw["writer_number"]].state = "-500"
        f.states["sensor.vp_confirmed_setpoint"].state = "-500"
        f.states["sensor.vp_battery_power"].state = "500"
        result = self.snapshot()
        self.assertEqual(result["planned_intent"], "rust")
        self.assertEqual(result["proposed_w"], 0)
        self.assertEqual(result["requested_w"], -500)
        self.assertEqual(result["reason"], "plan_rust")
        self.assertEqual(result["solver_min_soc_pct"], 20)
        self.assertEqual(result["reserve_credit_wh"], 800)
        self.assertLess(len(json.dumps(result)), 3000)

    def test_candidate_rejection_does_not_erase_active_diagnostics(self):
        self.automatic_plan(0)
        attrs = self.fixture.states["sensor.vp_plan"].attributes
        attrs.update(candidate_status="rejected", candidate_reason="TimeoutError",
                     activation_reason="active_retained")
        result = self.snapshot()
        self.assertEqual(result["plan_revision"], "revision-a")
        self.assertEqual(result["candidate_status"], "rejected")
        self.assertEqual(result["activation_reason"], "active_retained")
        self.assertEqual(result["candidate_reason"], "TimeoutError")
        self.assertEqual(result["planned_intent"], "rust")
        self.assertEqual(result["proposed_w"], 0)

    def test_soc_limit_and_invalid_plan_are_not_called_an_unexplained_pause(self):
        f = self.fixture
        self.automatic_plan(-500)
        f.states["sensor.vp_soc"].state = "10"
        self.assertEqual(self.snapshot()["reason"], "ondergrens_soc")
        f.states["sensor.vp_plan"].state = "invalid"
        self.assertEqual(self.snapshot()["reason"], "geen_geldig_plan")

    def test_price_binding_is_explained_without_granting_a_new_lease(self):
        f = self.fixture
        self.automatic_plan(-500)
        prices = f.states["sensor.vp_prices"]
        self.assertEqual(self.snapshot()["plan_check"], "geldig")
        # A render with the same state and attributes does not advance
        # last_updated. A changed publication must still invalidate the plan.
        prices.last_reported = datetime.fromtimestamp(f.now_s, timezone.utc)
        self.assertEqual(self.snapshot()["plan_check"], "geldig")
        prices.last_updated = prices.last_reported
        self.assertEqual(self.snapshot()["plan_check"], "prijsversie")
        self.assertEqual(self.snapshot()["reason"], "geen_geldig_plan")
        self.assertIsNone(self.snapshot()["proposed_w"])
        prices.attributes["source"] = "Anders"
        self.assertEqual(self.snapshot()["plan_check"], "prijsbron")
        prices.state = "0"
        self.assertEqual(self.snapshot()["plan_check"], "prijzen_ontbreken")
        f.states["sensor.vp_plan"].attributes["session_id"] = "old"
        self.assertEqual(self.snapshot()["plan_check"], "plansessie")

    def test_midnight_bridge_diagnostics_agree_with_the_physical_row(self):
        f = test_control.SampleTest()
        f.setUp()
        edge = f.prepare_handover()
        f.plan["slots"][0]["power_w"] = -380
        def verify(t, detail, power=None):
            value = f.row(t, physical=True)
            self.assertEqual(f.row(t, physical=True, explain=True), dict(row=value, detail=detail))
            self.assertEqual(value["power_w"] if value else None, power)
        verify(edge + .154, "overdracht", -380)
        verify(edge + .379, "overdracht", -380)
        verify(edge + .917, "overdracht", -380)
        verify(edge + 60, "geldigheidsduur")
        last = f.plan["slots"].pop()
        verify(edge + .379, "volgend_kwartier")
        f.plan["slots"].append(last)
        f.frame["sensor.vp_prices"].last_updated = datetime.fromtimestamp(edge + .154, timezone.utc)
        verify(edge + .379, "prijsversie")

    def test_bridge_has_fixed_age_and_does_not_carry_export_permission(self):
        f = test_control.SampleTest()
        f.setUp()
        edge = f.prepare_handover()
        # Move the input context before the original quarter so its first
        # instant is genuinely valid; neither a failure nor a reread renews it.
        dt = lambda t: datetime.fromtimestamp(t,timezone.utc)
        for entity in ("input_select.vp_price_source", "input_text.vp_release_session",
                       "input_boolean.vp_control_enabled", "input_select.vp_mode", "sensor.vp_prices"):
            f.frame[entity].last_changed = dt(edge-1000)
            f.frame[entity].last_updated = dt(edge-1000)
        f.plan["prices_updated_at"] = dt(edge-1000).isoformat()
        f.plan["solve_started_at"] = dt(edge-900).isoformat()
        self.assertIsNotNone(f.row(edge,physical=True))
        self.assertIsNotNone(f.row(edge+59.999,physical=True))
        self.assertIsNone(f.row(edge+60,physical=True))
        f.plan["solve_started_at"] = dt(edge-900.001).isoformat()
        self.assertIsNone(f.row(edge,physical=True))
        module = test_control.control_template(states=f.frame,state_attr=f.frame.attr)
        watts = test_control.as_function(module.sale_watts)
        # An expired tariff row must never extend net sale into the grace period.
        f.frame["input_select.vp_netverkoop"] = type(f.frame["input_select.vp_mode"])(
            state="Automatisch na koken",attributes={},last_changed=dt(edge-1000))
        row = dict(end=edge,power_w=-500,lookahead=True,
                   sale=dict(floor_pct=20,house_reserve_pct=10,ac_wh_per_pct=72,automatic=True))
        self.assertEqual(watts(row,80,10,edge),0)


if __name__ == "__main__":
    unittest.main()
