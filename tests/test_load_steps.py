"""Replay two independent household steps. Neither appliance had a submeter."""

import copy
import unittest
from types import SimpleNamespace

import test_control
import test_idle_import
import test_p1_recovery


class LoadSteps(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Reuse the commissioned automatic installation, including the real
        # session, plan and release gates. Only source measurements are replayed.
        base = test_idle_import.IdleImportTest
        base.setUpClass()
        cls.f = base.fixture
        cls.s, cls.hw, cls.dt = base.states, base.hw, staticmethod(base.dt)
        cls.initial = copy.deepcopy(base.initial)
        cls.env = test_control.control_environment(states=cls.s, state_attr=cls.s.attr,
                                                   now=lambda: cls.dt(0))
        mod = cls.env.get_template("vitapower_control.jinja").module
        cls.observe = staticmethod(test_control.as_function(mod.charge_window))
        control = test_p1_recovery.package("control")
        cls.regulate = next(a for a in control["automation"] if a["id"] == "vp_bundle_regulate")
        cls.condition = cls.env.from_string(cls.regulate["conditions"][-1]["value_template"])
        triggers = test_p1_recovery.package("meters")["template"][0]["triggers"]
        cls.wake = {name: cls.env.from_string(next(t["value_template"] for t in triggers
                    if name in t.get("value_template", ""))) for name in ("p1_source_loss", "p1_load_step")}

    def setUp(self):
        self.s.clear()
        self.s.update(copy.deepcopy(self.initial))
        self.f.add("sensor.vp_regelstatus", "Laden", planned_w=3167)
        self.f.add("sensor.vp_p1_status", "ok")
        self.f.add("sensor.vp_bediening", "Automatisch", active=False, minimum_pct=15,
                   recovery_w=0, peak_allowed=True, peak_floor_pct=20, peak_resume_pct=21)
        self.req = self.s[self.hw["writer_number"]]
        self.req.attributes.update(driver="VitaPower NL 0.6.12", step=10, max=3680, min=-3680)
        self.ack = self.s["sensor.vp_confirmed_setpoint"]
        self.row = self.s["sensor.vp_plan"].attributes["slots"][0]
        self.row.update(power_w=3167, forecast_net_w=316, band="low")
        for name in ("charge_limit", "charge_ac_limit", "discharge_limit", "discharge_ac_limit"):
            self.s[self.hw[name]].state = "3680"
        self.s["input_number.vp_branch_limit_a"].state = "16"
        self.s["input_number.vp_charge_limit_w"].state = "3200"
        self.s["input_number.vp_discharge_limit_w"].state = "3680"
        self.s["sensor.vp_soc"].state = "47.2"
        self.status = self.s["sensor.vp_p1_status"]

    def step(self, t, w=4627, v=236, a=19.606, ac=-20, *, ac_at=None, meter_at=None, ack_at=None):
        now = self.f.now_s + t
        for state in self.s.values():
            state.last_reported = self.dt(t)
        for key, value in (("grid_power", w), ("voltage", v), ("grid_current", a),
                           ("battery_power", ac), ("confirmed_setpoint", self.ack.state),
                           ("soc", self.s("sensor.vp_soc"))):
            offset = dict(battery_power=ac_at, confirmed_setpoint=ack_at, soc=t).get(key, meter_at)
            item = self.s["sensor.vp_" + key]
            item.state = str(value)
            item.attributes["source_reported_ts"] = self.f.now_s + (t if offset is None else offset)
        self.status.attributes["charge_window"] = self.observe(self.hw, now, self.status)
        return self.f.current(self.hw, now, physical=True)

    def test_rest_plus_2154_w_preserves_peak_support_and_reserve(self):
        self.row.update(power_w=0, forecast_net_w=968, band="middle")
        self.s["sensor.vp_regelstatus"].attributes["planned_w"] = 0
        self.s["sensor.vp_soc"].state = "36.8"
        self.req.last_changed = self.ack.last_changed = self.dt(-25)
        self.assertEqual(self.step(0, 287, 239.1, 1.2, -15), 0)
        # The first smaller report triggered the 820 W dispatch, before
        # the three-point observation saw the full rise.
        self.assertEqual(self.step(9, 1810, 237.5, 7.63, -17), -820)
        self.req.state = self.ack.state = "-820"
        self.req.last_changed = self.ack.last_changed = self.dt(9.5)
        self.f.add("binary_sensor.vp_huispiek", "on")
        self.assertEqual((2443-17)-(287-15), 2154)
        self.assertEqual(self.step(10, 2443, 237.5, 10.286, -17), -820)
        self.assertEqual(self.step(20, 1630, 238.1, 6.846, 819, ac_at=16.5), -1480)
        self.s["sensor.vp_soc"].state = "20"
        self.s["sensor.vp_bediening"].attributes["peak_allowed"] = False
        self.assertEqual(self.step(21, 1630, 238.1, 6.846, 819), 0)

    def test_charge_plus_1961_w_reduces_before_second_permit(self):
        self.req.state = self.ack.state = "3160"
        self.req.last_changed = self.ack.last_changed = self.dt(-25)
        self.assertEqual(self.step(0, 5628, 235.3, 23.918, -3161), 3160)
        first = self.step(8, 7559, 233.8, 32.331, -3158)
        self.assertEqual((7587-3159)-(5628-3161), 1961)
        next_w = self.step(10, 7587, 233.8, 32.451, -3159)
        self.assertTrue(900 <= next_w <= first < 1190, (first, next_w))
        self.assertEqual(next_w % 10, 0)
        # Do not sustain any charge if AC has already changed and P1
        # still shows too much import. Never assume a zero was accepted.
        self.assertEqual(self.step(11, 7604, 233.8, 32.53, -500), 0)
        self.assertIsNone(self.step(12, "unknown", "unknown", "unknown", -20))

    def test_fast_path_requires_steady_independent_post_release_samples(self):
        for t in range(4):
            self.assertEqual(self.step(t), 0)
        self.assertEqual(self.step(4), 880)
        self.assertEqual(self.step(5, 5100, 236, 21.62), 0)
        self.assertEqual(self.step(6), 0)
        self.assertEqual(self.step(7, ac=-46), 0)
        self.assertIsNone(self.status.attributes["charge_window"])
        for t in (8, 9, 10, 11, 12):
            self.assertEqual(self.step(t, ac_at=8, meter_at=8), 0)
        self.assertIsNone(self.status.attributes["charge_window"])

    def test_repeated_reports_and_transitions_never_count_as_stability(self):
        for t in (0, 1, 2, 3):
            self.assertEqual(self.step(t), 0)
            self.assertEqual(self.step(t+.1, ac_at=t, meter_at=t), 0)
            self.assertEqual(self.status.attributes["charge_window"]["count"], t+1)
        self.s[self.hw["remote_active"]].last_changed = self.dt(3.9)
        self.assertEqual(self.step(4), 0)
        self.assertEqual(self.status.attributes["charge_window"]["count"], 1)
        self.status.attributes["restored"] = True
        self.assertEqual(self.step(5), 0)
        self.assertEqual(self.status.attributes["charge_window"]["count"], 1)
        self.status.attributes.pop("restored")
        self.assertEqual(self.step(6, ack_at=3), 0)
        self.assertIsNone(self.status.attributes["charge_window"])
        self.assertIsNone(self.step(7, meter_at=1))

    def test_pressure_and_source_loss_wake_only_the_existing_guarded_script(self):
        self.req.state = self.ack.state = "3160"
        self.step(-1, 5628, 235.3, 23.918, -3161)
        raw = []
        for key, val, unit in (("grid_power", 7587, "W"), ("voltage", 233.8, "V"),
                               ("grid_current", 32.451, "A")):
            src = "sensor.test_" + key
            self.f.add(src, val, unit)
            self.s["sensor.vp_" + key].attributes.update(source_entity=src, source_polarity=1)
            raw.append(self.s[src])
            self.assertEqual(self.wake["p1_load_step"].render().strip(), "False")
            raw[-1].last_reported = self.dt(0)
        self.assertEqual(self.wake["p1_load_step"].render().strip(), "True")
        event = dict(id="load_step", from_state=SimpleNamespace(state="23.918"),
                     to_state=SimpleNamespace(state="32.451"))
        self.assertEqual(self.condition.render(trigger=event).strip(), "True")
        self.assertEqual(self.regulate["actions"], [dict(action="script.vp_apply_control")])
        self.ack.state = "0"
        self.assertEqual(self.wake["p1_load_step"].render().strip(), "False")
        self.assertEqual(self.condition.render(trigger=event).strip(), "False")
        for r in raw:
            self.assertEqual(self.wake["p1_source_loss"].render().strip(), "False")
            r.state = "unknown"
        self.assertEqual(self.wake["p1_source_loss"].render().strip(), "True")
        self.assertIn({"trigger": "state", "entity_id": "sensor.vp_p1_status",
                       "from": "ok", "id": "p1_lost"}, self.regulate["triggers"])


if __name__ == "__main__":
    unittest.main()
