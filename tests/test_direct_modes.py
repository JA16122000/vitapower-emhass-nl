"""Replay a live automatic setpoint through normal manual mode selection."""

import unittest

import test_bediening
import test_control
from test_p1_recovery import dt


class DirectModes(unittest.IsolatedAsyncioTestCase):
    def automatic(self, watts):
        f = self.f = test_control.CommissioningTest()
        f.setUp()
        row, op = f.prepare_ev()
        op.update(ev_enabled=False, ev_limit_w=None)
        row.update(power_w=watts, band="low" if watts > 0 else "high")
        f.add("input_boolean.vp_remote_owned", "on")
        f.add("input_boolean.vp_calibration_hold", "off")
        f.add("sensor.vp_p1_status", "ok")
        f.states[f.hw["writer_number"]].state = str(watts)
        f.states["sensor.vp_confirmed_setpoint"].state = str(watts)
        f.states["sensor.vp_battery_power"].state = str(-watts)
        grid = watts + 460 if watts > 0 else 0
        f.states["sensor.vp_grid_power"].state = str(grid)
        f.states["sensor.vp_grid_current"].state = str(grid / 230)
        self.plan = f.states.attr("sensor.vp_plan", "solve_started_at")
        self.assertEqual(self.current(), watts)
        self.assertTrue(f.permitted(f.hw, f.now_s, "Automatisch", self.plan, watts, f.now_s))

    def current(self):
        return self.f.current(self.f.hw, self.f.now_s, physical=True)

    def select(self, mode):
        selector = self.f.states["input_select.vp_mode"]
        selector.state, selector.last_changed = mode, dt(self.f.now_s)
        self.mode = mode
        self.intent = self.f.manual_intent(mode)

    def permitted(self, watts):
        f = self.f
        return f.permitted(f.hw, f.now_s, self.mode, self.plan, watts, f.now_s,
                           intent=self.intent)

    async def start_charge(self, watts, source="mixed"):
        self.automatic(800)
        f = self.f
        panel = test_bediening.PanelTest()
        panel.setUp()
        panel.t = f.now_s
        panel.v.update(soc=50, high=95, grid=1260, ac=-800, ta=f.now_s-1, tg=f.now_s-1,
                       rows=test_bediening.rows(q=f.now_s // 900 * 900))

        def publish(status, attrs):
            sensor = f.states["sensor.vp_bediening"]
            sensor.state, sensor.attributes = status, attrs
            sensor.last_reported = dt(f.now_s)

        panel.report.side_effect = publish
        await panel.call(kind="charge", source=source, minutes=10, target_pct=83, power_w=watts)
        self.assertEqual(panel.mode, "Laden")
        # A writer evaluating between the two publications cannot apply
        # the new job while the selector still says Automatic.
        self.assertEqual(self.current(), 0)
        self.select(panel.mode)
        self.assertFalse(f.permitted(f.hw, f.now_s, "Automatisch", self.plan, 800, f.now_s))

    async def test_manual_increase_uses_the_confirmed_charge_without_a_zero(self):
        await self.start_charge(1320)
        self.assertEqual(self.current(), 1320)
        self.assertTrue(self.permitted(1320))
        self.f.states["sensor.vp_confirmed_setpoint"].state = "0"
        self.assertEqual(self.current(), 800)
        self.assertFalse(self.permitted(1320))
        self.f.states["sensor.vp_confirmed_setpoint"].state = "800"
        self.f.states["sensor.vp_bediening"].attributes["id"] = "replacement"
        self.assertFalse(self.permitted(1320))

    async def test_smaller_manual_charge_applies_immediately_until_target_or_deadline(self):
        await self.start_charge(460, "grid")
        self.assertEqual(self.current(), 460)
        self.assertTrue(self.permitted(460))
        self.f.states["sensor.vp_soc"].state = "84"
        self.assertEqual(self.current(), 0)
        self.assertFalse(self.permitted(460))
        self.f.states["sensor.vp_soc"].state = "50"
        self.f.states["sensor.vp_bediening"].attributes["until_ts"] = self.f.now_s + 5
        self.assertEqual(self.current(), 0)
        self.assertFalse(self.permitted(460))

    async def test_solar_only_cannot_inherit_grid_charging(self):
        await self.start_charge(1320, "solar")
        self.assertEqual(self.current(), 0)
        self.assertFalse(self.permitted(800))

    def test_selecting_charge_without_a_job_cannot_extend_the_plan(self):
        self.automatic(800)
        self.select("Laden")
        self.assertEqual(self.current(), 0)
        self.assertFalse(self.permitted(800))

    def test_house_discharge_continues_with_live_limits_and_reserve(self):
        self.automatic(-650)
        self.select("Ontladen")
        self.assertEqual(self.current(), -650)
        self.assertTrue(self.permitted(-650))
        self.f.states["input_number.vp_discharge_limit_w"].state = "500"
        self.assertEqual(self.current(), -500)
        self.assertFalse(self.permitted(-650))
        self.assertTrue(self.permitted(-500))
        self.f.states["sensor.vp_soc"].state = "15"
        self.assertEqual(self.current(), 0)
        self.assertFalse(self.permitted(-500))

    def test_house_discharge_cannot_continue_through_a_meter_gap(self):
        self.automatic(-650)
        self.select("Ontladen")
        self.f.states["sensor.vp_grid_power"].attributes["source_reported_ts"] -= 10
        self.assertIsNone(self.current())
        self.assertFalse(self.permitted(-650))
