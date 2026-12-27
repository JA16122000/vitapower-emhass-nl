"""Run the real controller templates and NL driver guards against the same jobs."""
import unittest
import sys
from types import SimpleNamespace
from unittest.mock import patch

import test_control as template
from test_public_limits import Denied, Fixture, NOW, limits, when


def job(now, **values):
    return dict(dict(active=True, id="one", minimum_pct=15, recovery_w=0,
                     started_ts=now-1, until_ts=now+120, power_w=800,
                     kind="charge", source="mixed", override=False, target_pct=15.2), **values)


class TemplateOperation(unittest.TestCase):
    def setUp(self):
        self.mock = template.CommissioningTest()
        self.mock.setUp()
        self.t = self.mock.now_s
        self.s = self.mock.states
        self.hw = self.mock.hw
        add = self.mock.add
        add("sensor.vp_bediening", "Laden", **job(self.t))
        self.op = self.s["sensor.vp_bediening"].attributes
        self.s["sensor.vp_soc"].state = "10"
        self.s[self.hw["writer_number"]].attributes.update(driver="VitaPower NL test")
        add("input_select.vp_strategy", "Vooruit plannen")
        add("input_select.vp_price_source", "Test")
        add("input_select.vp_netverkoop", "Alleen met knop")
        add("input_text.vp_kookstatus", "")
        add("sensor.vp_prices", 96, source="Test")
        self.s["sensor.vp_prices"].last_updated = when(self.t-1)
        stamp = when(self.t-1).isoformat()
        quarter = self.t//900*900
        self.row = dict(start=quarter, end=quarter+900, band="middle", power_w=0, lookahead=True)
        add("sensor.vp_plan", "ready", valid=True, installation_profile="fixed_8",
            session_id=self.s("input_text.vp_plan_session"), price_source="Test",
            prices_updated_at=stamp, solve_started_at=stamp, generated_at=stamp,
            valid_until=when(quarter+900).isoformat(), slots=[self.row])

    def current(self, **values):
        self.op.update(values)
        return self.mock.current(self.hw, self.t, physical=True)

    def settled(self):
        self.s[self.hw["remote_active"]].state = "on"
        self.s[self.hw["writer_select"]].state = "on"
        for key in (self.hw["writer_number"], "sensor.vp_confirmed_setpoint"):
            self.s[key].last_changed = when(self.t-20)

    def returning(self):
        self.settled()
        self.mock.add("input_boolean.vp_remote_owned", "on")
        self.s["input_select.vp_mode"].state = "Automatisch"
        self.s["input_select.vp_mode"].last_changed = when(self.t-.4)
        self.s["sensor.vp_bediening"].last_reported = when(self.t-.1)
        self.op.update(return_to_auto_ts=self.t-.5, until_ts=0)
        self.row["power_w"] = 900

    def test_return_to_auto_stays_at_active_zero_until_new_plan(self):
        self.returning()
        for direction in ("charge", "sell"):
            self.op.update(kind=direction, source="mixed" if direction == "charge" else "fixed")
            self.assertEqual(self.current(active=True), 0)  # mode changed, finish() still busy
            self.assertEqual(self.current(active=False, recovery_w=800,
                                          last_result=dict(kind=direction, finished_ts=self.t-.2)), 0)
        for request in (-800, 0, 800):
            plan_id = self.s["sensor.vp_plan"].attributes["solve_started_at"]
            self.assertEqual(self.mock.permitted(self.hw, self.t, "Automatisch", plan_id,
                                                 request, self.t), request == 0)
        self.assertIsNone(self.current(return_to_auto_ts=self.t-5))
        plan = self.s["sensor.vp_plan"].attributes
        plan.update(solve_started_at=when(self.t-.1).isoformat(), generated_at=when(self.t).isoformat())
        self.assertEqual(self.current(return_to_auto_ts=self.t-.5), 900)

    def test_neutral_handover_needs_valid_plan_hardware_and_real_end(self):
        self.returning()
        for change in (dict(return_to_auto_ts=None), dict(return_to_auto_ts=self.t-.3),
                       dict(return_to_auto_ts=self.t+1), dict(return_to_auto_ts=True),
                       dict(until_ts=self.t+60), dict(active=False),
                       dict(active=False, last_result=dict(kind="charge", finished_ts=self.t-.6))):
            with self.subTest(change=change), patch.dict(self.op, change):
                self.assertIsNone(self.current())
        for key, value in (("input_boolean.vp_remote_owned","off"), (self.hw["writer_select"],"auto"),
                           (self.hw["remote_active"],"off"), ("sensor.vp_grid_current","unknown"),
                           ("input_boolean.vp_control_paused","on"), (self.hw["battery_fault"],"on"),
                           ("sensor.vp_plan","invalid"), ("input_select.vp_strategy","Prijsbanden")):
            with self.subTest(key=key), patch.object(self.s[key], "state", value):
                self.assertIsNone(self.current())
        with patch.object(self.s["input_number.vp_main_limit_a"], "last_changed", when(self.t-.25)):
            self.assertIsNone(self.current())
        with patch.dict(self.s["sensor.vp_bediening"].attributes, restored=True):
            self.assertIsNone(self.current())

    def test_manual_charge_never_follows_a_different_automatic_row(self):
        self.settled()
        for power in (-1800, 0, 3000):
            self.row.update(power_w=power)
            self.assertEqual(self.current(), 800)
        self.s["sensor.vp_plan"].state = "unavailable"
        self.assertEqual(self.current(), 800)
        self.s["sensor.vp_grid_power"].state = "unavailable"
        self.assertIsNone(self.current())

    def test_separate_charge_ceiling_never_changes_the_controller_stop(self):
        self.settled()
        self.s["sensor.vp_soc"].state = "79.6"
        self.assertEqual(self.current(stop_pct=80, target_pct=80.4),800)
        with patch.object(self.s[self.hw["soc_max"]],"state","80"):
            self.assertEqual(self.current(),0)
        for delta in (dict(stop_pct=79.6), dict(stop_pct=79.99), dict(stop_pct=True),
                      dict(override=True), dict(target_pct=80.8), dict(kind="sell",source="fixed")):
            with self.subTest(delta=delta), patch.dict(self.op, delta):
                self.assertIsNone(self.current())
        for pct in (80,80.4):
            self.s["sensor.vp_soc"].state = str(pct)
            for source in ("mixed", "grid", "solar"):
                self.assertEqual(self.current(source=source),0)
        self.s["sensor.vp_grid_power"].state = "unavailable"
        self.assertIsNone(self.current())

    def test_recovery_begins_from_neutral_and_stops_at_rounded_cutoff(self):
        self.s["input_select.vp_mode"].state = "Automatisch"
        self.assertTrue(self.mock.neutral(self.hw, self.t))
        self.assertEqual(self.current(active=False), 0)
        # On takeover the new job stays subject to the current and voltage limits.
        self.assertEqual(self.current(recovery_w=800), 800)
        self.s["sensor.vp_soc"].state = "14.8"
        self.assertEqual(self.current(), 800)
        self.s["sensor.vp_soc"].state = "15.2"
        self.assertEqual(self.current(), 0)
        self.assertEqual(self.current(recovery_w=0), 0)
        self.s["sensor.vp_soc"].state = "10.0"
        self.row["power_w"] = 970
        self.assertEqual(self.current(recovery_w=800), 970)
        self.s["sensor.vp_grid_current"].state = "unknown"
        self.assertIsNone(self.current())

    def peak_frame(self, soc=19.6):
        self.settled()
        self.s["input_select.vp_mode"].state = "Automatisch"
        self.s["sensor.vp_soc"].state = str(soc)
        self.s["sensor.vp_grid_power"].state = "2841"
        self.s["sensor.vp_grid_current"].state = str(2841/230)
        self.row.update(forecast_net_w=600, peak_min_soc_pct=15)
        self.op.update(active=False, peak_floor_pct=20, peak_resume_pct=21, peak_allowed=False)

    def test_peak_permission_applies_only_to_unplanned_load(self):
        self.peak_frame()
        self.assertEqual(self.current(), 0)
        self.assertEqual(self.current(peak_allowed=True), 0)  # Old permission, new lower SOC.
        self.s["sensor.vp_soc"].state = "20"
        self.assertEqual(self.current(), 0)
        self.s["sensor.vp_soc"].state = "20.4"
        self.assertEqual(self.current(peak_allowed=False), 0)
        self.assertEqual(self.current(peak_allowed=True), -1000)  # Falling from above 21.
        self.row["peak_min_soc_pct"] = 28
        self.assertEqual(self.current(), 0)
        self.row["power_w"] = -600
        self.s["sensor.vp_soc"].state = "16"
        self.assertEqual(self.current(peak_allowed=False), -1000)
        self.s["sensor.vp_soc"].state = "15.2"
        self.assertEqual(self.current(), 0)

    def test_peak_permission_required_for_an_ongoing_peak_in_a_charging_slot(self):
        self.peak_frame(32)
        self.row["power_w"] = 500
        self.mock.add("binary_sensor.vp_huispiek", "on")
        self.assertEqual(self.current(peak_allowed=True), -1000)
        self.assertEqual(self.current(peak_allowed=False), 500)
        self.row["power_w"] = 0
        self.assertEqual(self.current(peak_allowed=True, peak_floor_pct=32, peak_resume_pct=33), 0)
        self.s["sensor.vp_soc"].state = "33.2"
        self.assertEqual(self.current(), -1000)
        for change in (dict(peak_floor_pct=True), dict(peak_resume_pct=32),
                       dict(peak_floor_pct=19.5), dict(peak_allowed=1), dict(peak_allowed=None)):
            with self.subTest(change=change):
                self.op.update(peak_allowed=True, peak_floor_pct=32, peak_resume_pct=33)
                self.assertEqual(self.current(**change), 0)
        del self.s["sensor.vp_bediening"]
        self.assertEqual(self.current(), 0)

    def test_recovery_yields_to_live_grid_limits_even_during_a_house_peak(self):
        self.peak_frame(13.2)
        self.s["input_number.vp_branch_limit_a"].state = "16"
        for key in (self.hw["writer_number"], "sensor.vp_confirmed_setpoint"):
            self.s[key].state = "800"
        self.s["sensor.vp_battery_power"].state = "-800"
        for house, expected in ((600, 800), (2841, 800), (5200, 430), (5700, 0)):
            with self.subTest(house=house):
                self.s["sensor.vp_grid_power"].state = str(house+800)
                self.s["sensor.vp_grid_current"].state = str((house+800)/230)
                self.assertEqual(self.current(recovery_w=800), expected)

    def test_fresh_charge_never_falls_back_to_unlimited_power(self):
        self.assertEqual(self.current(), 800)
        self.assertEqual(self.current(power_w=250), 250)
        self.assertEqual(self.current(source="solar"), 0)
        self.s["sensor.vp_grid_power"].state = "-700"
        self.assertEqual(self.current(source="solar", power_w=800), 670)
        self.assertEqual(self.current(source="grid", power_w=250), 920)
        self.assertEqual(self.current(source="mixed"), 250)
        self.assertEqual(self.current(until_ts=self.t+4), 0)
        self.assertEqual(self.current(until_ts=0), 0)
        self.assertEqual(self.current(active=False), 0)
        self.assertIsNone(self.current(active="false"))
        self.s["sensor.vp_bediening"].last_reported = when(self.t-6)
        self.assertIsNone(self.current(active=True, until_ts=self.t+120))

    def test_selling_is_net_of_the_house_and_respects_policy_and_kitchen(self):
        self.settled()
        self.s["input_select.vp_mode"].state = "Verkopen"
        self.s["sensor.vp_soc"].state = "60"
        self.s["sensor.vp_grid_power"].state = "320"
        self.assertEqual(self.current(kind="sell", source="fixed", power_w=500), 0)
        self.assertEqual(self.current(override=True), -820)
        for delta in (5, 0, -1.9):
            self.assertEqual(self.current(until_ts=self.t+delta), 0)
        self.assertEqual(self.current(until_ts=self.t+120), -820)
        self.assertEqual(self.current(sale_hold=True), 0)
        self.assertEqual(self.current(sale_hold=False), -820)
        self.assertEqual(self.current(source="max", power_w=3680), -1000)
        self.assertEqual(self.current(source="solar", override=False), 0)
        self.assertEqual(self.current(source="surplus"), 0)
        self.row["sale"] = dict(floor_pct=26, house_reserve_pct=12, ac_wh_per_pct=74)
        self.assertEqual(self.current(power_w=500), -820)
        self.s["sensor.vp_soc"].state = "26.8"
        self.assertEqual(self.current(), 0)
        self.s["input_text.vp_kookstatus"].state = "unknown"
        self.assertEqual(self.current(source="fixed", override=True), 0)
        self.s["input_text.vp_kookstatus"].state = ""
        self.assertEqual(self.current(), -820)
        self.s["input_select.vp_netverkoop"].state = "Uit"
        self.assertEqual(self.current(), 0)

    def test_floor_prevents_all_discharge_even_with_a_new_plan(self):
        self.settled()
        self.s["sensor.vp_soc"].state = "15.2"
        self.s["input_select.vp_mode"].state = "Ontladen"
        self.assertEqual(self.current(active=False), 0)
        self.s["input_select.vp_mode"].state = "Automatisch"
        self.row["power_w"] = -2800
        self.assertEqual(self.current(), 0)
        self.s["sensor.vp_soc"].state = "15.6"
        self.assertEqual(self.current(), -800)
        self.s["input_select.vp_mode"].state = "Verkopen"
        self.s["sensor.vp_soc"].state = "15.2"
        self.assertEqual(self.current(kind="sell", source="max", active=True, override=True), 0)


class PhysicalOperation(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(limits, "time", return_value=NOW))
        self.enterContext(patch.object(limits, "monotonic", return_value=1000))

    def fixture(self, mode="Laden", **values):
        f = Fixture(mode=mode)
        f.config["vp_bediening"] = True
        f.op = f.add("sensor.vp_bediening", mode, **job(NOW, **values))
        f.add("input_text.vp_kookstatus", "")
        f.battery.soc = 10
        f.row = f.plan.attributes["slots"][0]
        f.row["power_w"] = 0
        return f

    def returning(self):
        f = self.fixture("Automatisch", active=False, return_to_auto_ts=NOW-2,
                         last_result=dict(kind="charge", finished_ts=NOW-1))
        f.states["input_select.vp_mode"].last_changed = when(NOW-1.5)
        f.ctrl.mode = "on"
        bus = f.device.modbus_unit
        bus.owned = (1, 0, 32000)
        bus.pending = None
        bus.last_ack_command = f.device.dispatch_command = object()
        f.row["power_w"] = 800
        return f

    def test_physical_return_may_only_neutralise_owned_dispatch(self):
        f = self.returning()
        for power in (800, -230):
            with self.assertRaises(Denied):
                limits.permit(f.ctrl, power)
        self.assertIsNone(limits.permit(f.ctrl, 0))
        self.assertIs(f.ctrl._holding_owned, f.device.modbus_unit.owned)
        f.op.attributes.update(active=True, started_ts=NOW-30, until_ts=0)
        self.assertIsNone(limits.permit(f.ctrl, 0))
        f.op.attributes["until_ts"] = NOW+10
        with self.assertRaises(Denied):
            limits.permit(f.ctrl, 0)

    def test_return_never_extends_the_previous_quarter(self):
        f = self.returning()
        attrs = f.plan.attributes
        edge = NOW // 900 * 900 + 900
        attrs["slots"].append(dict(f.row, start=when(edge).isoformat(),
                                    end=when(edge+900).isoformat()))
        profile = limits.parse_profile(f.hw["installation_profile"])
        f.states["input_select.vp_mode"].last_changed = when(edge-.5)
        f.op.attributes.update(return_to_auto_ts=edge-1,
                               last_result=dict(kind="charge", finished_ts=edge-.2))
        f.op.last_reported = when(edge-.1)
        with patch.object(limits, "time", return_value=edge-.05):
            self.assertIsNone(limits.validate_plan(f.hass, attrs["session_id"], "Automatisch",
                                                   profile, zero_ctrl=f.ctrl))
        with patch.object(limits, "time", return_value=edge), self.assertRaises(Denied):
            limits.validate_plan(f.hass, attrs["session_id"], "Automatisch", profile, zero_ctrl=f.ctrl)

    def test_physical_return_does_not_bypass_any_other_guard(self):
        f = self.returning()
        bus = f.device.modbus_unit
        for obj, prop, value in ((bus,"owned",None), (bus,"pending",(1,)), (f.ctrl,"mode","auto"),
                                 (f.device,"dispatch_command",object()), (f.battery,"fault",1),
                                 (f.op,"last_reported",when(NOW-3)),
                                 (f.states["input_boolean.vp_remote_owned"],"state","off"),
                                 (f.states["input_number.vp_charge_limit_w"],"last_changed",when(NOW-2))):
            with self.subTest(prop=prop), patch.object(obj,prop,value), self.assertRaises(Denied):
                limits.permit(f.ctrl, 0)
        for obj, change in ((f.op, dict(return_to_auto_ts=NOW-5)), (f.op, dict(return_to_auto_ts=NOW)),
                            (f.op, dict(restored=True)), (f.op, dict(last_result={})),
                            (f.states["sensor.vp_grid_power"], dict(source_reported_ts=NOW-6)),
                            (f.plan, dict(valid=False)), (f.plan, dict(slots=[]))):
            with self.subTest(change=change), patch.dict(obj.attributes, change), self.assertRaises(Denied):
                limits.permit(f.ctrl, 0)

    def test_real_driver_enforces_reserve_and_encodes_physical_target(self):
        f = self.fixture("Automatisch", active=False, recovery_w=800)
        self.assertEqual(limits.permit(f.ctrl, 800), 15.2)
        with self.assertRaises(Denied):
            limits.permit(f.ctrl, 810)
        f.row["power_w"] = 1500
        self.assertEqual(limits.permit(f.ctrl, 1500), 100)
        f.op.attributes["recovery_w"] = 0
        f.row["power_w"] = -1000
        f.battery.soc = 15.2
        with self.assertRaises(limits.CeasePower):
            limits.permit(f.ctrl, -10)
        f.battery.soc = 15.6
        self.assertEqual(limits.permit(f.ctrl, -230), 15.2)
        f.device.settings.discharge_cutoff_soc = 20
        with self.assertRaises(limits.CeasePower):
            limits.permit(f.ctrl, -10)
        f.battery.soc = 30
        self.assertEqual(limits.permit(f.ctrl, -230), 20)

    def test_peak_target_is_a_physical_floor_both_in_idle_and_continued_peak(self):
        f = self.fixture("Automatisch", active=False, peak_floor_pct=20, peak_resume_pct=21,
                         peak_allowed=True)
        for planned in (0, 500):
            f.row["power_w"] = planned
            f.row["peak_min_soc_pct"] = 15
            for soc, allowed, expected in [(19.6, True, None), (20, True, None), (20.4, False, None),
                                           (20.4, True, 20), (21.2, True, 20), (30, 1, None)]:
                with self.subTest(planned=planned, soc=soc, allowed=allowed):
                    f.battery.soc = soc
                    f.op.attributes["peak_allowed"] = allowed
                    if expected is None:
                        with self.assertRaises(limits.CeasePower):
                            limits.permit(f.ctrl, -230)
                    else:
                        self.assertEqual(limits.permit(f.ctrl, -230), expected)
            f.op.attributes["peak_allowed"] = True
            f.row["peak_min_soc_pct"] = 23
            self.assertEqual(limits.permit(f.ctrl, -230), 23.2)
        f.device.settings.discharge_cutoff_soc = 26
        self.assertEqual(limits.permit(f.ctrl, -230), 26)
        del f.op.attributes["peak_resume_pct"]
        with self.assertRaises(limits.CeasePower):
            limits.permit(f.ctrl, -230)
        limits.permit(f.ctrl, 0)

    def test_blocked_peak_does_not_raise_planned_or_price_band_cutoffs(self):
        f = self.fixture("Automatisch", active=False, peak_allowed=False)
        f.battery.soc = 16
        with self.assertRaises(limits.CeasePower):
            limits.permit(f.ctrl, -230)
        f.row["power_w"] = -500
        self.assertEqual(limits.permit(f.ctrl, -230), 15.2)
        f.states["input_select.vp_strategy"].state = "Prijsbanden"
        f.row.update(lookahead=False, band="high", power_w=0)
        self.assertEqual(limits.permit(f.ctrl, -230), 15.2)

    def test_an_idle_slot_is_only_a_sale_if_automatic_sale_is_really_authorized(self):
        f = self.fixture("Automatisch", active=False, peak_allowed=False)
        f.row["sale"] = dict(automatic=True, floor_pct=16, house_reserve_pct=1, ac_wh_per_pct=74)
        f.battery.soc = 19.6
        f.add("input_text.vp_kookstatus", "")
        f.add("input_button.vp_koken_klaar", when(NOW-150).isoformat())
        with self.assertRaises(limits.CeasePower):
            limits.permit(f.ctrl, -230)
        f.states["input_select.vp_netverkoop"].state = "Automatisch na koken"
        util = SimpleNamespace(dt=SimpleNamespace(as_local=lambda dt: dt))
        with patch.dict(sys.modules, {"homeassistant.util": util}):
            self.assertEqual(limits.permit(f.ctrl, -450), 15.2)
            f.states["input_text.vp_kookstatus"].state = "unknown"
            with self.assertRaises(limits.CeasePower):
                limits.permit(f.ctrl, -230)
            f.states["input_text.vp_kookstatus"].state = ""
            f.row["sale"]["floor_pct"] = 20
            with self.assertRaises(limits.CeasePower):
                limits.permit(f.ctrl, -230)

    def test_stop_heartbeat_and_invalid_session_cannot_authorize_power(self):
        for values in (dict(active=False), dict(active=1), dict(kind="sell"), dict(source=""),
                       dict(id=""), dict(override=1), dict(power_w=1), dict(until_ts=NOW),
                       dict(started_ts=NOW-310), dict(target_pct=0), dict(minimum_pct=9)):
            with self.subTest(values=values), self.assertRaises(Denied):
                limits.permit(self.fixture(**values).ctrl, 10)
        f = self.fixture()
        f.op.last_reported = when(NOW-6)
        with self.assertRaises(Denied):
            limits.permit(f.ctrl, 10)
        del f.states["sensor.vp_bediening"]
        with self.assertRaises(Denied):
            limits.permit(f.ctrl, 10)
        limits.permit(f.ctrl, 0)

    def test_charge_cap_and_measured_solar_are_checked_again(self):
        f = self.fixture()
        self.assertEqual(limits.permit(f.ctrl, 800), 15.2)
        with self.assertRaises(Denied):
            limits.permit(f.ctrl, 810)
        f.op.attributes["source"] = "solar"
        with self.assertRaises(Denied):
            limits.permit(f.ctrl, 10)
        f.states["sensor.vp_grid_power"].state = "-230"
        self.assertEqual(limits.permit(f.ctrl, 200), 15.2)
        with self.assertRaises(Denied):
            limits.permit(f.ctrl, 210)
        f.op.attributes["source"] = "grid"
        self.assertEqual(limits.permit(f.ctrl, 1000), 15.2)
        f.battery.soc = 15.2
        with self.assertRaises(limits.CeasePower):
            limits.permit(f.ctrl, 10)

    def test_explicit_lower_stop_never_raises_hardware_limit(self):
        f = self.fixture(target_pct=16, stop_pct=15.6, power_w=1720)
        f.battery.soc = 15.2
        self.assertEqual(limits.permit(f.ctrl, 800),16)
        for delta in (dict(stop_pct=15.2),dict(stop_pct=True),dict(stop_pct=15.5),
                      dict(stop_pct=16),dict(target_pct=100.4,stop_pct=100),
                      dict(power_w=3690),dict(until_ts=NOW+86400),dict(source="solar"),
                      dict(override=True), dict(stop_pct=15.599999999),dict(target_pct=16.000000001)):
            with self.subTest(delta=delta), patch.dict(f.op.attributes, delta), self.assertRaises(Denied):
                limits.permit(f.ctrl,800)
        f.battery.soc=15.6
        with self.assertRaises(limits.CeasePower):
            limits.permit(f.ctrl,800)
        self.assertEqual(f.wizard.runtime_data["vp_charge_completed_id"], "one")
        f.battery.soc=15.2
        with self.assertRaises(limits.CeasePower):
            limits.permit(f.ctrl,800)
        self.assertIsNone(limits.permit(f.ctrl,0))

    def test_lower_hardware_cutoff_permanently_revokes_the_manual_pair(self):
        f = self.fixture(target_pct=80.4,stop_pct=80)
        with patch.object(f.device.settings, "charge_cutoff_soc", 80.3):
            with self.assertRaises(limits.CeasePower):
                limits.permit(f.ctrl,800)
        self.assertNotIn("vp_charge_completed_id",f.config)
        with self.assertRaises(limits.CeasePower):
            limits.permit(f.ctrl,800)
        self.assertIsNone(limits.permit(f.ctrl,0))
        f.op.attributes["id"]="next"
        self.assertEqual(limits.permit(f.ctrl,800),80.4)

    def test_manual_pair_keeps_power_and_source_limits_and_never_restarts(self):
        for source,cap in (("grid",1000),("mixed",800),("solar",200)):
            f = self.fixture(source=source,target_pct=100,stop_pct=99.6,until_ts=NOW+86399)
            f.states["sensor.vp_grid_power"].state = "-230"
            self.assertEqual(limits.permit(f.ctrl, cap),100)
            with self.assertRaises(Denied):
                limits.permit(f.ctrl,cap+10)
            f.battery.soc=99.6
            f.states["sensor.vp_grid_power"].state = "230"
            with self.assertRaises(limits.CeasePower):
                limits.permit(f.ctrl,cap)
            self.assertEqual(f.config["vp_charge_completed_soc"],99.6)
            f.battery.soc=99.2
            f.states["sensor.vp_grid_power"].state = "-230"
            with self.assertRaises(limits.CeasePower):
                limits.permit(f.ctrl,cap)
            self.assertIsNone(limits.permit(f.ctrl,0))
        for mode,attrs in (("Automatisch",dict(active=False,recovery_w=800)),
                           ("Verkopen",dict(kind="sell",source="fixed",override=True))):
            f=self.fixture(mode,target_pct=80.4,stop_pct=80,**attrs)
            with self.assertRaises(Denied):
                limits.permit(f.ctrl,800 if mode=="Automatisch" else -800)

    def test_only_verified_manual_charge_target_latches_completion(self):
        f = self.fixture(target_pct=15.6)
        key = "vp_charge_completed_id"
        f.battery.soc = 15.2
        self.assertEqual(limits.permit(f.ctrl, 800), 15.6)
        with patch.object(f.device.settings, "charge_cutoff_soc", 15.2):
            with self.assertRaises(limits.CeasePower):
                limits.permit(f.ctrl, 800)
        self.assertNotIn(key, f.config)
        f.battery.soc = 15.6
        self.assertIsNone(limits.permit(f.ctrl, 0))
        for obj, prop, value in ((f.op, "last_reported", when(NOW-6)),
                                 (f.battery, "warning", 1), (f.readings, "available", set())):
            with self.subTest(prop=prop), patch.object(obj, prop, value), self.assertRaises(Denied):
                limits.permit(f.ctrl, 800)
        self.assertNotIn(key, f.config)
        with self.assertRaises(limits.CeasePower):
            limits.permit(f.ctrl, 800)
        self.assertEqual(f.config[key], "one")
        f.battery.soc = 14.8
        with self.assertRaises(limits.CeasePower):
            limits.permit(f.ctrl, 100)
        f.op.attributes["id"] = "replacement"
        self.assertEqual(limits.permit(f.ctrl, 800), 15.6)
        f = self.fixture("Automatisch", active=False, recovery_w=800)
        f.battery.soc = 15.2
        with self.assertRaises(limits.CeasePower):
            limits.permit(f.ctrl, 800)
        self.assertNotIn(key, f.config)

    def test_explicit_override_never_unlocks_solar_or_ignores_house_and_cutoff(self):
        f = self.fixture("Verkopen", kind="sell", source="fixed", power_w=500)
        f.battery.soc = 60
        with self.assertRaises(Denied):
            limits.permit(f.ctrl, -730)
        f.op.attributes["override"] = True
        self.assertEqual(limits.permit(f.ctrl, -730), 15.2)
        f.op.attributes["sale_hold"] = True
        with self.assertRaises(Denied):
            limits.permit(f.ctrl, -730)
        f.op.attributes["sale_hold"] = False
        with self.assertRaises(Denied):
            limits.permit(f.ctrl, -740)
        for source in ("solar", "surplus"):
            f.op.attributes["source"] = source
            with self.assertRaises(Denied):
                limits.permit(f.ctrl, -730)
        f.op.attributes.update(override=False, source="surplus")
        f.row["sale"] = dict(floor_pct=26, house_reserve_pct=12, ac_wh_per_pct=74)
        self.assertEqual(limits.permit(f.ctrl, -730), 27.2)
        f.states["input_text.vp_kookstatus"].state = "unknown"
        with self.assertRaises(Denied):
            limits.permit(f.ctrl, -730)
        f.states["input_text.vp_kookstatus"].state = ""
        f.op.attributes.update(override=True, source="fixed")
        f.states["input_select.vp_netverkoop"].state = "Uit"
        with self.assertRaises(Denied):
            limits.permit(f.ctrl, -730)


if __name__ == "__main__":
    unittest.main()
