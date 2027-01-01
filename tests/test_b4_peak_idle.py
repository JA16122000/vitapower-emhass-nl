"""Peak pickup after a confirmed zero, with independent source clocks."""
import unittest

import test_idle_import
import test_p1_recovery


class IdlePeakTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_idle_import.IdleImportTest.setUpClass()
        cls.case = test_idle_import.IdleImportTest()
        definition = next(
            sensor for block in test_p1_recovery.package("control")["template"]
            for sensor in block.get("binary_sensor", [])
            if sensor.get("unique_id") == "vp_bundle_huispiek"
        )
        cls.peak = cls.case.observer.environment.from_string(definition["state"])
        cls.case.observer.environment.globals["is_state"] = lambda key, state: cls.case.states(key) == state

    def setUp(self):
        c = self.case
        c.setUp()
        self.s = s = c.states
        self.row = s.attr("sensor.vp_plan", "slots")[0]
        self.row.update(power_w=0, forecast_net_w=577, peak_min_soc_pct=15, band="middle")
        c.fixture.add("sensor.vp_bediening", "Test", active=False, minimum_pct=15,
                      peak_allowed=True, peak_floor_pct=20, peak_resume_pct=21, recovery_w=0)
        c.fixture.add("binary_sensor.vp_huispiek", "off")
        c.fixture.add("sensor.vp_p1_status", "ok")
        c.fixture.add("input_select.vp_netverkoop", "Alleen met knop")
        c.fixture.add("input_button.vp_netexport_kwartier", "unknown")
        s["input_number.vp_discharge_limit_w"].state = "3000"
        s["input_number.vp_branch_limit_a"].state = "16"
        for eid in (c.grid, c.ac, c.ack):
            s[eid].attributes.update(source_entity=eid.replace(".vp_", ".raw_"),
                                     source_polarity=-1 if eid == c.ack else 1)

    def frame(self, t, grid=1978, ac=-16, ack=0, **clocks):
        c = self.case
        self.s["sensor.vp_grid_current"].state = str(abs(grid) / 230)
        for eid, value in ((c.grid, grid), (c.ac, ac), (c.ack, -ack)):
            c.fixture.add(self.s.attr(eid, "source_entity"), value, "W")
        return c.frame(t, grid=grid, ac=ac, ack=ack, **clocks)

    def allowed(self, t, watts=-1380):
        c = self.case
        return c.fixture.permitted(c.hw, c.origin+t, "Automatisch", c.plan_id, watts, c.origin+t+.05)

    def peak_on(self, t):
        c = self.case
        return self.peak.render(hw=c.hw, this=self.s["binary_sensor.vp_huispiek"],
                                sample_ts=c.origin+t).strip() == "True"

    def establish(self):
        for t in (0, 1, 2, 3):
            self.assertEqual(self.frame(t), 0)
        self.assertFalse(self.peak_on(3))

    def test_recorded_zero_and_second_load_up_to_first_changed_decision(self):
        # Relative Recorder publications and W/AC/ACK source times. The power
        # rows are snapshots, permissions and electrical limits are synthetic.
        # Replay the idle observer separately from the regular writer ticks.
        c = self.case
        self.s[c.hw["writer_number"]].last_changed = c.dt(-.163866)
        self.s[c.ack].last_changed = c.dt(-.052727)
        for t, grid, ac, p, b, a in (
            (3.951972, 1418, 67, 3.448926, 3.704323, 1.665475),
            (4.466006, 1740, 67, 4.462261, 3.704323, 1.665475),
            (5.424667, 1894, 67, 5.419983, 3.704323, 5.302368),
            (6.022336, 1894, 32, 5.419983, 5.710154, 5.302368),
            (7.040899, 1942, 0, 6.432773, 6.829187, 6.683585),
            (8.039449, 1957, 0, 7.457665, 7.787559, 6.683585),
            (9.042903, 1962, -13, 8.423810, 8.801103, 6.683585),
        ):
            self.assertEqual(self.frame(t, grid, ac, grid_at=p, ac_at=b, ack_at=a), 0)
        self.assertEqual(self.s[c.observer_id].last_changed, c.dt(6.022336))
        self.assertEqual(c.desired(9.491164), 0)
        self.frame(9.928366, 1978, -16, grid_at=9.412946, ac_at=9.922366, ack_at=6.683585)
        tick = 9.968217
        self.assertTrue(self.peak_on(tick))
        self.assertEqual(c.desired(tick), -1380)
        self.assertTrue(self.allowed(tick))
        self.s["binary_sensor.vp_huispiek"].state = "on"
        self.assertEqual(c.desired(tick), -1380)

    def test_independent_clocks_ack_and_command_bound_the_guard(self):
        self.establish()
        self.assertEqual(self.frame(3.2, grid_at=3.19, ack_at=3), 0)
        self.setUp()
        self.establish()
        self.assertEqual(self.frame(3.3, ac_at=3.19, ack_at=3), 0)
        self.assertEqual(self.frame(3.4, ac_at=3.2, ack_at=3), -1380)
        for key in (self.case.ack, self.case.hw["writer_number"], self.case.hw["remote_active"],
                    "input_boolean.vp_remote_owned", self.case.hw["writer_select"]):
            with self.subTest(key=key):
                state = self.s[key]
                prior, state.last_changed = state.last_changed, self.case.dt(3.3)
                self.assertFalse(self.allowed(3.4))
                state.last_changed = prior

    def test_interruption_resets_observation_even_when_peak_sensor_is_still_on(self):
        for change in (dict(grid=99), dict(grid=-500), dict(ac=46), dict(ac=-46),
                       dict(ack=1), dict(ack=-1), dict(ac_at=3.2), dict(grid_at=3.2)):
            with self.subTest(change=change):
                self.setUp()
                self.s["binary_sensor.vp_huispiek"].state = "on"
                self.establish()
                self.assertIn(self.frame(3.1, **change), (0, None))
                self.assertEqual(self.s(self.case.observer_id), "off")
                for t in (4, 5, 6, 7, 7.19):
                    self.assertEqual(self.frame(t), 0)
                self.assertEqual(self.frame(7.2), -1380)

    def test_residual_ac_or_continuation_threshold_cannot_start_a_peak(self):
        for active in ("off", "on"):
            self.setUp()
            self.establish()
            self.s["binary_sensor.vp_huispiek"].state = active
            for grid, ac in ((1076, 45), (1077, -1), (701, 0), (577, 40), (120, 0)):
                with self.subTest(active=active, grid=grid, ac=ac):
                    self.assertEqual(self.frame(4, grid, ac), 0)
                    self.assertFalse(self.peak_on(4))
            self.assertEqual(self.frame(5, 1077, 0), -500)
            self.assertEqual(self.frame(6, 1077, 45), -500)

    def test_missing_raw_or_newer_reversal_blocks_only_the_shortcut(self):
        c = self.case
        self.establish()
        self.assertEqual(self.frame(4), -1380)
        for eid, value in ((c.grid, 577), (c.ac, 145), (c.ack, 100)):
            raw = self.s[self.s.attr(eid, "source_entity")]
            saved = raw.state
            for bad in (value, "unavailable"):
                with self.subTest(eid=eid, bad=bad):
                    raw.state, raw.last_reported = str(bad), c.dt(4.01)
                    self.assertFalse(self.allowed(4))
                    self.assertFalse(self.peak_on(4.05))
            raw.state = saved
        self.assertTrue(self.allowed(4))
        del self.s[c.observer_id]
        self.assertEqual(self.frame(13.99, observe=False), 0)
        self.assertEqual(self.frame(14, observe=False), -1380)

    def test_delayed_publication_must_reach_the_observer_first(self):
        c = self.case
        self.establish()
        self.assertEqual(self.frame(3.75), -1380)
        self.assertEqual(self.frame(4, grid_at=3.74, ac_at=3.75, ack_at=3.75, observe=False), 0)
        self.assertFalse(self.allowed(4))
        # A backwards P1 clock breaks the run when its event is processed.
        self.assertEqual(self.frame(4.1, grid_at=3.73, trigger_id=c.grid), 0)
        self.assertEqual(self.s(c.observer_id), "off")

    def test_only_a_fresh_automatic_zero_plan_with_all_permissions(self):
        c = self.case
        self.establish()
        self.assertEqual(self.frame(4), -1380)
        for key, value in (("input_select.vp_netverkoop", "Automatisch na koken"),
                           ("input_button.vp_netexport_kwartier", c.dt(2).isoformat()),
                           ("sensor.vp_p1_status", "onbekend"), ("sensor.vp_soc", "20"),
                           (c.hw["battery_fault"], "on"), ("input_boolean.vp_control_paused", "on"),
                           (c.hw["writer_select"], "auto"), (c.hw["remote_active"], "off"),
                           ("input_select.vp_mode", "Laden"), ("sensor.vp_plan", "unavailable")):
            with self.subTest(key=key):
                state = self.s[key]
                original, state.state = state.state, value
                self.assertFalse(self.allowed(4))
                state.state = original
        self.row["sale"] = {}
        self.assertEqual(c.desired(4), 0)
        del self.row["sale"]
        self.row["power_w"] = 500
        self.assertFalse(self.allowed(4))
        self.row["power_w"] = 0
        self.s[c.hw["discharge_ac_limit"]].state = "355"
        self.assertEqual(c.desired(4), -350)
        self.assertFalse(self.allowed(4))
        self.assertTrue(self.allowed(4, -350))
        self.s["sensor.vp_bediening"].attributes["peak_allowed"] = False
        self.assertEqual(c.desired(4), 0)
