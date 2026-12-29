"""Reproduce the two publication clocks of a confirmed house discharge."""
import unittest

import test_control
import test_feedback_continuity


class FasterHouseResponse(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_feedback_continuity.RunningPowerTest.setUpClass()
        cls.fx = test_feedback_continuity.RunningPowerTest()
        m = test_control.control_template(states=cls.fx.s, state_attr=cls.fx.s.attr)
        cls.peak = staticmethod(test_control.as_function(m.peak_tracking))

    def setUp(self):
        f = self.fx
        f.configure("Automatisch", -800, "economic_charge")
        self.s = f.s
        f.f.add("sensor.vp_peak_tracking", 0, "W")
        self.track = self.s["sensor.vp_peak_tracking"]
        self.track.last_changed = self.track.last_reported = f.dt(-1)
        self.ac = self.s["sensor.vp_battery_power"]

    def step(self, sent, receipt=None, *, grid=1560, ac=800, meter=None, ack=-800,
             ack_at=None, event="battery_power"):
        f = self.fx
        receipt = sent if receipt is None else receipt
        meter = sent if meter is None else meter
        peak_report = self.track.last_reported
        f.frame(sent, grid, ac, ack, observe=False, battery_power=receipt,
                grid_power=meter, voltage=meter, grid_current=meter,
                confirmed_setpoint=sent if ack_at is None else ack_at)
        self.track.last_reported = peak_report
        now = f.start+sent
        key = "sensor.vp_"+event
        trigger = dict(entity_id=key, to_state=self.s[key])
        proof = f.observe(f.hw, now, f.tracker, event=trigger)
        f.tracker.attributes["proof"] = proof
        f.tracker.last_reported = f.dt(sent)
        power = self.peak(f.hw, now, self.track)
        if self.track.state != str(power):
            self.track.state = str(power)
            self.track.last_changed = f.dt(sent)
        self.track.last_reported = f.dt(sent)
        return f.f.current(f.hw, now, physical=True)

    def establish(self, grid=1560, **first):
        self.assertEqual(self.step(.8, 0, grid=grid, **first), -800)
        self.assertEqual(self.step(1.7, 1, grid=grid), -800)
        self.assertEqual(self.step(2.6, 2, grid=grid), -800)

    def button_policy(self):
        f = self.fx
        policy = self.s["input_select.vp_netverkoop"]
        policy.state, policy.last_changed = "Alleen met knop", f.dt(-60)
        f.f.add("input_button.vp_netexport_kwartier", "unknown", editable=False,
                icon="mdi:transmission-tower-export")
        button = self.s["input_button.vp_netexport_kwartier"]
        button.last_changed = f.dt(-60)
        row = self.s["sensor.vp_plan"].attributes["slots"][0]
        row.update(reserve_credit_wh=0, peak_reserve_soc_pct=20)
        return button, row

    def test_idle_button_without_sale_rights_only(self):
        for case in ("never", "previous_quarter", "pressed", "missing", "unknown_source",
                     "restored", "sale", "credit", "active_sale", "no_floor"):
            with self.subTest(case=case):
                self.setUp()
                button, row = self.button_policy()
                self.establish()
                if case == "pressed":
                    button.state = self.fx.dt(-5).isoformat()
                if case == "previous_quarter":
                    button.state = self.fx.dt(-910).isoformat()
                if case == "missing":
                    del self.s["input_button.vp_netexport_kwartier"]
                if case == "unknown_source":
                    button.attributes["editable"] = True
                if case == "restored":
                    button.attributes["restored"] = True
                if case == "sale":
                    row["sale"] = {}
                if case == "credit":
                    row["reserve_credit_wh"] = 1
                if case == "active_sale":
                    self.fx.op["kind"] = "sell"
                if case == "no_floor":
                    del row["peak_reserve_soc_pct"]
                self.assertEqual(self.step(3.3, 3.2), -2360 if case in ("never", "previous_quarter") else -800)

    def test_oven_like_split_step_requires_the_fresh_ac_poll(self):
        # Relative synthetic clocks. Hold while output is pending or while the
        # mirror still carries an older AC value, even with ample P1 import.
        self.button_policy()
        self.s["input_number.vp_discharge_limit_w"].state = "2800"
        self.fx.request.last_changed = self.fx.dt(-4.2)
        self.fx.ack.last_changed = self.fx.dt(-3.2)
        for t, receipt, grid, ac, p1, ack in [
                (-1.23, -1.69, 2040, 520, -1.33, -2.0),
                (-.23, -.78, 2030, 550, -.33, -.28),
                (.67, .11, 1890, 763, .66, -.28),
                (1.77, 1, 1800, 763, 1.68, .78),
                (2.77, 1.91, 1770, 791, 2.67, .78),
                (3.77, 2.81, 1760, 799, 3.66, .78)]:
            self.assertEqual(self.step(t, receipt, grid=grid, ac=ac, meter=p1, ack_at=ack), -800)
        self.assertEqual(self.step(3.87, 3.86, grid=1760, ac=799, meter=3.66, ack_at=.78), -2550)

    def test_exact_ac_and_p1_boundary_without_an_intermediate_command(self):
        self.establish()
        self.assertEqual(self.step(3.21, 3.19), -800)
        self.assertEqual(self.step(3.3, 3.2), -2360)
        self.setUp()
        self.establish()
        self.assertEqual(self.step(3.21, 3.2, meter=3.19), -800)
        self.assertEqual(self.step(3.3, 3.2, meter=3.2), -2360)
        self.assertEqual(self.step(4.1, 4), -2360)

    def test_falling_load_and_cleared_import(self):
        self.establish(grid=-500)
        self.assertEqual(self.step(3.3, 3.2, grid=-500), -300)
        self.setUp()
        self.establish()
        self.assertEqual(self.step(3.3, 3.2, grid=0), -800)
        self.assertEqual(self.step(3.4, 3.3), -800)

    def test_repeated_or_mismatched_clocks_never_advance_the_correction(self):
        for change in (dict(ack=-810), dict(ac=754), dict(meter=2.2), dict(ack_at=.8)):
            with self.subTest(change=change):
                self.setUp()
                self.establish()
                self.assertEqual(self.step(3.3, 3.21, **change), -800)
        self.setUp()
        self.establish(event="grid_current")
        self.assertEqual(self.step(3.3, 3.2), -800)
        self.assertEqual(self.step(4.1, 4), -2360)

    def test_new_context_and_interlocks_preempt_the_earlier_match(self):
        for key, expected in (("input_boolean.vp_remote_owned", -800),
                              ("input_number.vp_discharge_limit_w", None),
                              ("input_text.vp_release_session", None),
                              ("input_select.vp_netverkoop", -800)):
            with self.subTest(key=key):
                self.setUp()
                self.establish()
                self.s[key].last_changed = self.fx.dt(2)
                self.assertEqual(self.step(3.3, 3.2), expected)
        self.setUp()
        self.establish()
        self.s["input_number.vp_discharge_limit_w"].state = "400"
        self.assertEqual(self.step(3.3, 3.2), -400)

    def test_stale_restored_or_late_proof_falls_back_to_publication(self):
        self.establish()
        self.fx.tracker.attributes["restored"] = True
        self.assertEqual(self.step(3.3, 3.2), -800)
        self.setUp()
        self.assertEqual(self.step(1.2, 0), -800)
        self.assertEqual(self.step(2.1, 1.8), -800)
        self.assertEqual(self.step(3.3, 3.2), -800)
        self.assertEqual(self.step(4.5, 4.5), -2360)


if __name__ == "__main__":
    unittest.main()
