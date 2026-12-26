"""Synthetic independent inverter and meter observations for a confirmed zero."""
import copy
import unittest
from datetime import datetime, timezone

import yaml

import test_control


class IdleImportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        class Loader(yaml.SafeLoader):
            pass

        Loader.add_constructor("!include", lambda loader, node: None)
        path = test_control.RELEASE / "packages" / "vitapower_control.yaml"
        package = yaml.load(path.read_text(encoding="utf-8"), Loader=Loader)
        cls.block = next(block for block in package["template"]
                         if any(s.get("unique_id") == "vp_bundle_idle_import"
                                for s in block.get("binary_sensor", [])))
        f = cls.fixture = test_control.CommissioningTest()
        f.setUp()
        cls.states, cls.hw, cls.origin = f.states, f.hw, f.now_s
        cls.observer_id = "binary_sensor.vp_idle_import"
        cls.ack = "sensor.vp_confirmed_setpoint"
        cls.ac = "sensor.vp_battery_power"
        cls.grid = "sensor.vp_grid_power"
        cls.p1 = (cls.grid, "sensor.vp_voltage", "sensor.vp_grid_current")
        cls.plan_id = cls.dt(-20).isoformat()
        quarter = cls.origin // 900 * 900
        f.add("input_select.vp_strategy", "Vooruit plannen")
        f.add("input_boolean.vp_remote_owned", "on")
        f.add("input_select.vp_price_source", "Test")
        f.add("sensor.vp_prices", 96, source="Test")
        f.add("sensor.vp_peak_tracking", 0, "W")
        f.add(cls.observer_id, "off")
        cls.states["sensor.vp_prices"].last_updated = cls.dt(-25)
        f.add("sensor.vp_plan", "ready", valid=True, installation_profile="fixed_8",
              session_id=cls.states("input_text.vp_plan_session"), price_source="Test",
              prices_updated_at=cls.dt(-25).isoformat(), solve_started_at=cls.plan_id,
              generated_at=cls.dt(-19).isoformat(), valid_until=cls.dt(quarter+900-cls.origin).isoformat(),
              slots=[dict(start=quarter, end=quarter+900, band="high", power_w=-500,
                          lookahead=True, forecast_net_w=200)])
        cls.states["input_select.vp_mode"].state = "Automatisch"
        cls.states[cls.hw["writer_select"]].state = "on"
        cls.states[cls.hw["remote_active"]].state = "on"
        for state in cls.states.values():
            state.last_changed = cls.dt(-30)
        cls.states[cls.hw["writer_number"]].last_changed = cls.dt(-1)
        cls.states[cls.ack].last_changed = cls.dt(-0.5)
        cls.initial = copy.deepcopy(cls.states)
        env = test_control.control_environment(states=cls.states, state_attr=cls.states.attr)
        cls.observer = env.from_string(cls.block["binary_sensor"][0]["state"])

    @classmethod
    def dt(cls, offset):
        return datetime.fromtimestamp(cls.origin + offset, timezone.utc)

    def setUp(self):
        self.states.clear()
        self.states.update(copy.deepcopy(self.initial))

    def frame(self, t, *, grid=800, ac=-14, ack=0, ac_at=None, grid_at=None, ack_at=None,
              observe=True, trigger_id=None):
        trigger_id = trigger_id or self.ac
        before = copy.deepcopy(self.states[trigger_id])
        for key, state in self.states.items():
            if key != self.observer_id:
                state.last_reported = self.dt(t)
        for key, value in ((self.grid, grid), (self.ac, ac), (self.ack, ack)):
            state = self.states[key]
            if state.state != str(value):
                state.last_changed = self.dt(t)
            state.state = str(value)
        for items, at in ((self.p1, grid_at), ((self.ac,), ac_at), ((self.ack,), ack_at)):
            for key in items:
                self.states[key].attributes["source_reported_ts"] = self.origin + (t if at is None else at)
        if observe:
            prior = self.states[self.observer_id]
            event = dict(entity_id=trigger_id, from_state=before, to_state=self.states[trigger_id])
            value = self.observer.render(hw=self.hw, this=prior, trigger=event,
                                         now=lambda: self.dt(t)).strip().lower()
            self.assertIn(value, ("true", "false"))
            new = "on" if value == "true" else "off"
            if new != prior.state:
                prior.state, prior.last_changed = new, self.dt(t)
            prior.last_reported = self.dt(t)
        return self.desired(t)

    def desired(self, t):
        return self.fixture.current(self.hw, self.origin+t, physical=True)

    def establish(self):
        for t in (0, 1, 2, 3):
            self.assertEqual(self.frame(t), 0)

    def test_import_needs_later_independent_samples_and_exact_ack(self):
        observed = self.block["triggers"][0]["entity_id"]
        for entity in (self.ac, self.grid, self.ack):
            self.assertIn(entity, observed)
        self.establish()
        self.assertEqual(self.frame(3.2, ac_at=3.19), 0)
        self.assertEqual(self.frame(3.3, grid_at=3.19), 0)
        self.assertEqual(self.frame(3.4, grid_at=3.2, ack_at=0), -780)
        self.assertEqual(self.frame(4, grid=100, ac=8), -100)
        self.assertEqual(self.frame(5, ack=1), 0)
        self.assertEqual(self.states(self.observer_id), "off")

    def test_interruption_restarts_the_entire_observation(self):
        for change in [dict(grid=-50), dict(grid=99), dict(ac=46), dict(ac=-46),
                       dict(ack=-1), dict(ack=100), dict(ac_at=3.2), dict(grid_at=3.2)]:
            with self.subTest(change=change):
                self.setUp()
                self.establish()
                self.assertIn(self.frame(3.1, **change), (None, 0))
                self.assertEqual(self.states(self.observer_id), "off")
                for t in (4, 5, 6, 7, 7.19):
                    self.assertEqual(self.frame(t), 0)
                self.assertEqual(self.frame(7.2), -780)
        self.setUp()
        self.establish()
        self.assertEqual(self.frame(6), 0)
        self.assertEqual(self.states(self.observer_id), "off")

    def test_a_live_meter_does_not_hide_a_gap_in_the_other_clock(self):
        for stalled, live, field in ((self.ac, self.grid, "ac_at"), (self.grid, self.ac, "grid_at")):
            with self.subTest(stalled=stalled):
                self.setUp()
                for t in (0, 1, 2):
                    self.assertEqual(self.frame(t, trigger_id=live, **{field: 0}), 0)
                self.assertEqual(self.states(self.observer_id), "on")
                self.assertEqual(self.frame(3, trigger_id=stalled), 0)
                self.assertEqual(self.states(self.observer_id), "off")
                self.assertEqual(self.frame(4), 0)

    def test_stale_incomplete_or_restored_proof_never_shortens_the_wait(self):
        for change in [dict(ac_at=1.4), dict(grid_at=1.4), dict(ac_at=1.9),
                       dict(ack_at=-5), dict(observe=False)]:
            with self.subTest(change=change):
                self.setUp()
                self.establish()
                self.assertEqual(self.frame(4, **change), 0)
        self.setUp()
        self.establish()
        self.assertEqual(self.frame(4), -780)
        for key in (self.observer_id, self.ac, self.grid, self.ack, self.hw["writer_number"]):
            with self.subTest(restored=key):
                self.states[key].attributes["restored"] = True
                self.assertIn(self.desired(4), (None, 0))
                del self.states[key].attributes["restored"]
        del self.states[self.observer_id]
        self.assertEqual(self.frame(5, observe=False), 0)
        self.assertEqual(self.frame(13.99, observe=False), 0)
        self.assertEqual(self.frame(14, observe=False), -780)

    def test_live_guards_and_fault_recovery_preempt_idle(self):
        self.establish()
        self.assertEqual(self.frame(4), -780)
        now = self.origin+4
        allowed = lambda: self.fixture.permitted(self.hw, now, "Automatisch", self.plan_id, -780, now)
        self.assertTrue(allowed())
        for key, value in [("input_boolean.vp_control_enabled", "off"),
                           ("input_boolean.vp_control_paused", "on"),
                           ("input_boolean.vp_remote_owned", "off"),
                           (self.hw["writer_select"], "auto"), (self.hw["remote_active"], "off"),
                           (self.hw["battery_fault"], "on"), (self.hw["system_fault"], "unavailable"),
                           ("input_text.vp_release_session", "pending"), ("sensor.vp_soc", "10"),
                           (self.hw["discharge_limit"], "0"), ("sensor.vp_grid_current", "32"),
                           ("sensor.vp_plan", "unavailable"), ("input_select.vp_mode", "Ontladen"),
                           ("input_select.vp_strategy", "Prijsbanden")]:
            with self.subTest(key=key):
                state = self.states[key]
                original, state.state = state.state, value
                self.assertFalse(allowed())
                state.state = original
        self.states[self.hw["discharge_ac_limit"]].state = "355"
        self.assertEqual(self.desired(4), -350)
        # An intervening fault has already cleared, even if the observer missed it.
        self.states[self.hw["inverter_fault"]].last_changed = self.dt(3)
        self.assertEqual(self.desired(4), 0)
        self.assertEqual(self.frame(5), 0)
        self.assertEqual(self.states(self.observer_id), "off")

    def test_idle_does_not_accelerate_peak_manual_sale_or_charging(self):
        self.establish()
        self.assertEqual(self.frame(4), -780)
        row = self.states.attr("sensor.vp_plan", "slots")[0]
        row["power_w"] = 0
        self.assertEqual(self.desired(4), 0)
        row["power_w"] = 600
        self.assertEqual(self.desired(4), 0)
        row["power_w"] = -500
        self.states["input_select.vp_mode"].state = "Ontladen"
        self.assertEqual(self.desired(4), 0)
        actor = test_control.as_function(test_control.control_template().setpoint)
        feedback = dict(previous=0, accepted=0, remote=True, now_s=10, command_at=1,
                        accepted_at=2, ack_at=6, idle_since=3, ac_at=9, meter_at=9)
        self.assertEqual(actor("sale", -500, 800, 0, 230, 4, 3000, 3000, 3000, 16, 25,
                               50, 10, 95, feedback=feedback, export_w=500), 0)
