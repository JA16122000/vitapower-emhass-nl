"""Run the real controller templates and NL driver guards against the same jobs."""
import unittest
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
