"""Exercise the real YAML path from a new observation to the final writer."""
import ast
import unittest
from datetime import datetime, timezone

import test_b2_peak_transition as transition
import test_feedback_continuity as continuity
import test_p1_recovery


class TransitionGate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        transition.PeakTransition.setUpClass()
        cls.c = transition.PeakTransition()
        cls.case = cls.c.case
        reg = next(x for x in test_p1_recovery.package("control")["automation"]
                   if x["id"] == "vp_bundle_regulate")
        cls.edge = cls.case.edge.environment.from_string(next(x["value_template"]
            for x in reg["triggers"] if x.get("id") == "peak_transition"))

    @staticmethod
    def ok(template, values):
        return template.render(**values).strip().lower() == "true"

    def setup_request(self, rise=True):
        c = self.c
        c.start(rise)
        f = c.f
        if rise:
            c.first()
            self.assertFalse(self.ok(self.edge, {}))
            target = c.second()
            t = 23.4
        else:
            c.frame(26.13, -940, 1550, 26.05, 26.08, 25.9)
            self.assertFalse(self.ok(self.edge, {}))
            target = c.frame(27.55, -1010, 1574, 27.4, 27.35, 27.25)
            t = 27.55
        self.assertEqual(target, -1850 if rise else -400)
        self.assertTrue(self.ok(self.edge, {}))
        trigger = dict(id="peak_transition", to_state=f.tracker)
        self.assertTrue(self.ok(self.case.allow, dict(trigger=trigger, now=lambda: f.dt(t+.02))))
        args = ast.literal_eval(self.case.args.render(trigger=trigger).strip())
        self.assertEqual(set(args), {"peak_transition_at"})
        self.assertAlmostEqual(args["peak_transition_at"], f.start+t)
        return dict(mode="Automatisch", enabled=True, owned=True, physical="on", native="on",
                    desired=target, hw=f.hw, now_s=f.start+t+.025, plan_id=c.plan["solve_started_at"],
                    intent=[], now=lambda: f.dt(t+.075), **args)

    def test_only_the_live_step_may_be_written(self):
        for rise in [True, False]:
            v = self.setup_request(rise)
            self.assertTrue(self.ok(self.case.gate, v))
            self.assertTrue(self.ok(self.case.before_write, v))
            self.assertFalse(self.ok(self.case.before_select, v))
            for invalid in [dict(desired=0), dict(desired=300), dict(desired=None),
                            dict(desired=-580 if rise else -1580), dict(mode="NOM"),
                            dict(owned=False), dict(enabled=False), dict(native="auto"),
                            dict(physical="off"), dict(peak_end_at=0), dict(peak_transition_at=0)]:
                self.assertFalse(self.ok(self.case.gate, v | invalid), invalid)

    def test_waiting_cannot_claim_a_new_observation(self):
        for reason in ["stamp", "old", "raw", "pause", "fault", "new_plan", "off", "request"]:
            with self.subTest(reason=reason):
                v = self.setup_request()
                f = self.c.f
                self.assertTrue(self.ok(self.case.gate, v))
                if reason == "stamp":
                    f.tracker.last_updated = f.dt(23.44)
                elif reason == "old":
                    # P1 is 0.81 s old, before the general 1.5 s expiry.
                    v["now"] = lambda: f.dt(23.91)
                elif reason == "raw":
                    raw = f.s["sensor.raw_grid_power"]
                    raw.state, raw.last_reported = "740", f.dt(23.44)
                elif reason == "pause":
                    f.s["input_boolean.vp_control_paused"].state = "on"
                elif reason == "fault":
                    f.s[f.hw["battery_fault"]].state = "on"
                elif reason == "new_plan":
                    self.c.replan(23.42)
                elif reason == "off":
                    f.s["binary_sensor.vp_huispiek"].state = "off"
                elif reason == "request":
                    f.request.state = "-1850"
                self.assertFalse(self.ok(self.case.before_write, v))


class ChargeSlot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        continuity.PeakFeedbackContinuityTest.setUpClass()
        cls.c = continuity.PeakFeedbackContinuityTest()

    def frame(self, extra=170, plan=3200, age=25):
        f = self.c.fixture()
        s, now = f.states, f.now_s
        row = s["sensor.vp_plan"].attributes["slots"][0]
        row.update(power_w=plan, forecast_net_w=373)
        for k in [f.hw["writer_number"], "sensor.vp_confirmed_setpoint"]:
            s[k].state = str(-extra)
            s[k].last_changed = datetime.fromtimestamp(now-age, timezone.utc)
        s["sensor.vp_battery_power"].state = str(extra)
        s["sensor.vp_grid_power"].state = "373"
        s["sensor.vp_grid_current"].state = str(373/230)
        return f

    def test_small_residual_does_not_hold_an_entire_charge_slot(self):
        for extra in [110, 170, 490]:
            f = self.frame(extra)
            self.assertFalse(self.c.observe(f))
            # The fixture's 1 kW setting still caps the 3.2 kW plan.
            self.assertEqual(f.current(f.hw, f.now_s, physical=True), 1000)
            idle = self.frame(extra, plan=0)
            self.assertTrue(self.c.observe(idle))
            self.assertEqual(idle.current(idle.hw, idle.now_s, physical=True), -extra)

    def test_charge_plan_resumes_with_matched_ac_and_local_limits(self):
        f = self.frame()
        f.states["input_number.vp_charge_limit_w"].state = "3200"
        f.states["input_number.vp_branch_limit_a"].state = "16"
        f.states[f.hw["charge_limit"]].state = "4160"
        f.states[f.hw["charge_ac_limit"]].state = "3680"
        # The writer itself may have a stricter range than the branch.
        self.assertEqual(f.current(f.hw, f.now_s, physical=True), 3000)
        f.states[f.hw["writer_number"]].attributes.update(min=-3680, max=3680)
        self.assertEqual(f.current(f.hw, f.now_s, physical=True), 3200)

    def test_actual_peak_can_continue_but_cannot_start_in_charge_slot(self):
        for extra in [500, 950]:
            f = self.frame(extra)
            self.assertTrue(self.c.observe(f))
            self.assertEqual(f.current(f.hw, f.now_s, physical=True), -extra)
            f.states["binary_sensor.vp_huispiek"].state = "off"
            self.assertFalse(self.c.observe(f))

    def test_a_pending_request_does_not_reverse_early(self):
        f = self.frame(age=1)
        self.assertEqual(f.current(f.hw, f.now_s, physical=True), -170)
        f.states["sensor.vp_battery_power"].attributes["source_reported_ts"] = f.now_s-30
        self.assertIsNone(f.current(f.hw, f.now_s, physical=True))
