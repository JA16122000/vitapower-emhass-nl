"""Exercise the real tracker and actor. All times are relative seconds.

The kettle profile uses rounded observed source clocks. The coffee profile
has only Recorder changes, so the unreported ACK and P1 clocks are modelled.
Stop at the first changed command: the old AC history is no longer causal.
"""

import itertools
import unittest

import test_faster_response
import test_feedback_continuity


class HouseSteps(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_feedback_continuity.RunningPowerTest.setUpClass()
        cls.fx = test_feedback_continuity.RunningPowerTest()

    def rating(self, watts, at):
        f = self.fx
        for name in ("charge_limit", "discharge_limit"):
            state = f.s[f.hw[name]]
            state.state, state.last_changed = str(watts), f.dt(at)

    def kettle(self, before=4003, after=4019):
        f = self.fx
        f.configure("Ontladen", -420)
        f.request.last_changed = f.dt(-7.006)
        f.ack.last_changed = f.dt(-6.798)
        self.rating(before, -7.77)
        # Relative to the first matching AC observation. The previous
        # output exceeded the new, lower command until that observation.
        for t, grid, ac, p1, battery, ack in [
                (-2.34, 992, 1281, -3.006, -3.631, -3.215),
                (-1.997, 1164, 1281, -2.015, -2.739, -2.038),
                (-1.34, 1164, 751, -2.015, -1.862, -2.038),
                (-.967, 1542, 751, -.978, -1.862, -2.038),
                (-.34, 1542, 473, -.978, -.942, -2.038),
                (0, 1833, 424, -.009, -.035, -2.038),
                (1.2, 1913, 424, 1.055, .868, -2.038),
                (2.207, 1930, 421, 2.006, 1.779, 1.283),
                (3.206, 1929, 421, 2.991, 3.117, 2.982),
                (4.196, 1929, 421, 3.98, 3.117, 2.982)]:
            if t == 2.207:
                self.rating(after, 1.279)
            self.assertEqual(f.frame(t, grid, ac, grid_power=p1, grid_current=p1,
                                     voltage=p1, battery_power=battery,
                                     confirmed_setpoint=ack), -420)

    def test_kettle_first_complete_pair_and_two_independent_clocks(self):
        self.kettle()
        f = self.fx
        self.assertEqual(f.frame(4.201, 1929, 421, grid_power=3.98, grid_current=3.98,
                                 voltage=3.98, battery_power=3.597, confirmed_setpoint=2.982), -2250)
        # Rechecking permission cannot create another observation.
        self.assertEqual(f.f.current(f.hw, f.start+4.21, physical=True), -2250)
        f.s[f.hw["discharge_ac_limit"]].state = "270"
        self.assertEqual(f.f.current(f.hw, f.start+4.21, physical=True), -270)

    def test_other_kettle_step_after_long_hold_needs_no_window(self):
        f = self.fx
        f.configure("Ontladen", -370)
        f.request.last_changed, f.ack.last_changed = f.dt(-213), f.dt(-212)
        self.assertEqual(f.frame(0, 1670, 369), -2030)

    def test_rating_change_is_not_permission(self):
        for before, after in [(4003, 3987), (3700, 3800), (3680, 3690), (4003, 4003)]:
            with self.subTest(before=before, after=after):
                self.kettle(before, after)
                self.assertEqual(self.fx.frame(4.21, 1929, 421), -420)
        self.kettle()
        self.rating(4010, 4.199)
        self.assertEqual(self.fx.frame(4.21, 1929, 421), -420)
        self.rating(4020, 4.3)
        self.assertEqual(self.fx.frame(4.4, 1929, 421), -420)
        self.rating(270, 4.5)
        self.assertEqual(self.fx.frame(4.6, 1929, 421), -270)

    def test_import_must_persist_and_resist_a_falling_load(self):
        for grid in (1810, 499, 0):
            with self.subTest(grid=grid):
                self.kettle()
                self.assertEqual(self.fx.frame(4.21, grid, 421), -420)

    def test_coffee_first_step_after_balance_still_tracks_immediately(self):
        f = self.fx
        f.configure("Automatisch", -240, "economic_charge")
        f.request.last_changed, f.ack.last_changed = f.dt(-30), f.dt(-29)
        self.assertEqual(f.frame(0, 710, 240), -950)

    def test_coffee_second_step_while_finishing_a_trim(self):
        f = self.fx
        f.configure("Automatisch", -350, "economic_charge")
        for t, grid, ac in [(0, -49, 401), (1, -47, 401), (1.16, 972, 398),
                             (2.2, 1414, 363), (3.19, 1418, 350)]:
            self.assertEqual(f.frame(t, grid, ac), -350)
        # The smallest observed import limits this first, conservative step.
        self.assertEqual(f.frame(3.3, 1418, 350), -1320)

    def coffee_drop(self):
        f = self.fx
        f.configure("Automatisch", -1740, "economic_charge")
        # Independent window replayed from the actual second ACK, *not*
        # simulated as a consequence of the modified rise above.
        for t, grid, ac in [(0, 1393, 348), (1, 1392, 348), (1.99, 1385, 713),
                            (2.156, -159, 713), (3.18, -577, 1326)]:
            self.assertEqual(f.frame(t, grid, ac), -1740)

    def test_coffee_export_while_output_is_still_rising(self):
        self.coffee_drop()
        f = self.fx
        self.assertEqual(f.frame(4.147, -1022, 1671), -710)
        # A late P1 packet from before this reduction must not be subtracted twice.
        f.watts = -710
        f.request.state, f.request.last_changed = "-710", f.dt(4.2)
        for t, ac in [(4.5, 1726), (5.4, 1690), (6.5, 1200), (7.6, 710)]:
            self.assertEqual(f.frame(t, -1022, ac), -710)

    def test_no_reversal_without_independent_recent_evidence(self):
        f = self.fx
        for fault in ("restored", "change", "no_ack", "same_p1", "no_ac", "rebound",
                      "opposite", "unknown_rating", "pause", "alarm", "no_remote", "low_soc"):
            with self.subTest(fault=fault):
                self.coffee_drop()
                args = {}
                expected = -1740
                if fault == "restored":
                    f.tracker.attributes["restored"] = True
                if fault == "change":
                    f.s["input_select.vp_netverkoop"].last_changed = f.dt(4)
                if fault == "no_ack":
                    args["ack"] = -340
                if fault == "same_p1":
                    args.update(grid_power=3.18, grid_current=3.18, voltage=3.18)
                if fault == "no_ac":
                    args["battery_power"] = 3.18
                if fault == "unknown_rating":
                    f.s[f.hw["discharge_limit"]].state = "unknown"
                    expected = None
                if fault == "pause":
                    f.s["input_boolean.vp_control_paused"].state = "on"
                if fault == "alarm":
                    f.s[f.hw["battery_fault"]].state = "on"
                    expected = None
                if fault == "no_remote":
                    f.s[f.hw["remote_active"]].state = "off"
                    expected = 0
                if fault == "low_soc":
                    f.op["minimum_pct"] = 60
                    expected = 0
                grid = {"rebound": -350, "opposite": 1500}.get(fault, -1022)
                self.assertEqual(f.frame(4.147, grid, 1671, **args), expected)

    def test_unfinished_rise_cannot_increase_or_become_a_plateau(self):
        f = self.fx
        f.configure("Ontladen", -950)
        for t, ac in enumerate((240, 284, 775, 800, 899, 950, 950, 950)):
            self.assertEqual(f.frame(t, 760, ac), -950)
        self.assertEqual(f.frame(8.2, 760, 950), -1710)


class PulseLoop(unittest.TestCase):
    """Simulate both clocks and the plant *after* changing a decision.

    Time is in deciseconds. Model assumptions: 500 W/s slew, 0.2 s ACK,
    1 s measurement period. These are stress tests, not firmware timings.
    """

    @classmethod
    def setUpClass(cls):
        test_faster_response.FasterHouseResponse.setUpClass()

    def pulse(self, lag, delay, end):
        actor = test_faster_response.FasterHouseResponse()
        actor.setUp()
        f = actor.fx
        dropping = end == 30
        power, actual = (1740, 350) if dropping else (350, 400)
        f.request.state = f.ack.state = f.tracker.state = str(-power)
        f.request.last_changed, f.ack.last_changed = f.dt(-.5), f.dt(-.2)
        f.watts = power
        commands, circuit = [power], [power-actual]
        imported = exported = 0
        first = None
        # Include the final delayed response, even with the slowest P1
        # phase, 2.4 s actuator dead time and full 1360 W ramp.
        for tick in range(1, 451):
            load = 350 if not dropping and tick < 13 else (1740 if tick < end else 380)
            if tick >= delay:
                actual += max(-50, min(50, commands[tick-delay]-actual))
            grid = load-actual
            circuit.append(grid)
            imported += max(0, grid)/36000
            exported += max(0, -grid)/36000
            if tick % 10 == 0:
                t = tick/10
                p1 = circuit[max(0, tick-lag)]
                target = -actor.step(t, grid=p1, ac=actual, ack=-power)
                self.assertTrue(0 < target <= 1740)
                if power != target:
                    first = first or t
                    power, f.watts = target, -target
                    f.request.state = f.ack.state = f.tracker.state = str(-target)
                    f.request.last_changed, f.ack.last_changed = f.dt(t), f.dt(t+.2)
            commands.append(power)
        self.assertEqual(power, 380)
        self.assertEqual(actual, 380)
        return first, imported, exported

    def test_delayed_meter_and_actuator_do_not_amplify_the_pulse(self):
        # Reference sums from running pulse() against b4, rounded up.
        # No claim about the monetary benefit or worst physical export.
        for dropping, ends, old_first, old_import, old_export in [
                (True, (30,), 68, 7.90, 24.53),
                (False, (101, 170, 320), 156, 75.98, 55.86)]:
            rows = []
            for lag, delay, end in itertools.product((0, 12, 27, 32), (12, 24), ends):
                with self.subTest(lag=lag, delay=delay, end=end):
                    rows.append(self.pulse(lag, delay, end))
            first, imported, exported = zip(*rows)
            self.assertLess(sum(first), old_first)
            self.assertLess(sum(imported), old_import)
            self.assertLess(sum(exported), old_export)
            if dropping:
                self.assertLess(sum(exported), .9*old_export)
            else:
                self.assertLess(sum(imported), .95*old_import)


if __name__ == "__main__":
    unittest.main()
