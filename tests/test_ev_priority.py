"""EV permissions at the panel heartbeat and the independent bus check."""
import importlib.util
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ev_guard_fixture", ROOT/"custom_components/vitapower_setup/ev_priority.py")
ev = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ev)


class PriorityTest(unittest.TestCase):
    def setUp(self):
        self.states = {}
        self.cfg = dict(enabled=True, session="binary_sensor.session", power="sensor.car_l3",
                        max_a=16, margin_a=3)
        self.guard = ev.Priority(self.states, self.cfg, 100)
        self.live = dict(grid_w=3680, ac_w=0, volts=230, amps=16, main_a=22.5, fuse_a=25)
        self.report()

    def report(self, t=100, flag="on", power=3680, unit="W"):
        self.live.update(now=t, p1_at=t)
        for name, state, attrs in (("session", flag, {}), ("power", power, {"unit_of_measurement": unit})):
            self.states[self.cfg[name]] = SimpleNamespace(state=str(state), attributes=attrs,
                                                         last_reported=datetime.fromtimestamp(t, UTC))

    def observe(self):
        return self.guard.observe(**self.live)[0]

    def test_keeps_full_reservation_and_never_double_counts_l3(self):
        for t in range(100, 104):
            self.report(t, power=3.68, unit="kW")
            self.assertEqual(self.observe(), 1380 if t == 103 else 0)
        self.report(104, power=2300)
        self.live.update(grid_w=2300, amps=10)
        self.assertEqual(self.guard.guard(**self.live), 1380)
        self.assertEqual(self.observe(), 1380)
        # Car paused, still reserves all 16 A. EV measurement includes no house/solar.
        self.report(105, power=0)
        self.live.update(grid_w=0, amps=0)
        self.assertEqual(self.observe(), 1380)
        self.live.update(grid_w=1380, amps=6)
        self.assertEqual(self.observe(), 0)
        self.live.update(grid_w=-2990, amps=13)
        for t in range(106,109):
            self.report(t, power=0)
            self.assertEqual(self.observe(), 0)
        self.report(109, power=0)
        self.assertEqual(self.observe(), 3680)

    def test_p1_sees_a_pause_before_the_car_does(self):
        for t in range(100,104):
            self.report(t)
            self.observe()
        self.assertEqual(self.guard.guard(**self.live), 1380)
        for t in (104,105):
            self.live.update(grid_w=0, amps=0, now=t, p1_at=t)
            self.assertEqual(self.guard.guard(**self.live), 1380)
            self.assertEqual(self.observe(), 1380)
        self.report(106,power=0)
        self.assertEqual(self.observe(), 1380)
        self.live.update(grid_w=1600,amps=7)
        self.assertEqual(self.guard.guard(**self.live), 0)

    def test_stale_signal_startup_contradiction_and_end_delay(self):
        for t in range(100, 131):
            self.report(t, "off", 0)
            self.assertEqual(self.observe(), None if t == 130 else 0)
        self.report(131, "off", 50)
        self.assertEqual(self.guard.guard(**self.live), 0)
        self.report(132, "off", 0)
        self.assertEqual(self.observe(), 0)
        # A pause in observation cannot count as proof of an ended session.
        self.report(165, "off", 0)
        self.assertEqual(self.observe(), 0)
        self.live["now"] = 230
        self.assertEqual(self.guard.guard(**self.live), 0)
        self.report(231, "on", 0)
        self.assertEqual(self.observe(), 0)

    def test_bus_can_revoke_without_waiting_for_next_tick(self):
        for t in range(100, 131):
            self.report(t, "off", 0)
            self.observe()
        self.assertIsNone(self.guard.guard(**self.live))
        self.report(131)
        self.assertEqual(self.guard.guard(**self.live), 0)
        self.report(132, "off", 0)
        self.assertEqual(self.guard.guard(**self.live), 0)

    def test_no_permits_for_bad_inputs(self):
        self.live.update(grid_w=-3500, amps=16)
        for kw in (dict(flag="unknown"),dict(flag="unavailable"),dict(flag="off",power=3400),
                   dict(power="unknown"),dict(power="nan"),dict(power="inf"),dict(power=-1),
                   dict(power=11,unit="kW"),dict(power=5,unit="A"),dict(t=99)):
            with self.subTest(kw=kw):
                self.report(**kw)
                self.assertEqual(self.observe(), 0)
        for name in ("power","session"):
            self.report()
            self.states[self.cfg[name]].attributes["restored"] = True
            self.assertEqual(self.observe(), 0)
            del self.states[self.cfg[name]]
            self.assertEqual(self.observe(), 0)
        self.report(100)
        for dt, p1 in ((6,105),(1,97),(-1,99),(1,101.01)):
            self.live.update(now=100+dt, p1_at=p1)
            self.assertEqual(self.observe(), 0)

    def test_reactive_power_existing_limits_and_invalid_config(self):
        def cap(**change):
            args = dict(self.live, max_a=16, margin_a=3, credit_w=3680)
            del args["now"], args["p1_at"]
            args.update(change)
            return ev.phase_cap(**args)
        self.assertLess(cap(amps=20), 1380)
        self.assertEqual(cap(main_a=18.5), 460)
        self.assertEqual(cap(margin_a=5), 920)
        self.assertEqual(cap(fuse_a=16), 0)
        self.assertEqual(cap(ac_w=-900, grid_w=4580, amps=4580/230), 1380)
        self.assertEqual(cap(ac_w=500), 880)
        for change in (dict(amps=-1),dict(amps=1),dict(volts=None),dict(main_a=True),
                       dict(volts=254),dict(fuse_a=0),dict(max_a=0),dict(credit_w=3681),
                       dict(credit_w=-1),dict(margin_a=-1),dict(grid_w=float("nan"))):
            self.assertEqual(cap(**change), 0)
        for c in (None,{},dict(enabled=True),dict(self.cfg, max_a=True),dict(self.cfg,margin_a=8.5)):
            self.assertEqual(ev.Priority(self.states,c,100).observe(**dict(self.live,now=100,p1_at=100))[0],0)

    def test_monotonic_limits(self):
        for voltage in (207, 219, 230, 240, 253):
            for amps in (0, 1, 6, 10, 16):
                for other in range(-4000, 6001, 50):
                    grid = amps*voltage+other
                    cap = ev.phase_cap(grid,0,voltage,abs(grid)/voltage,25,25,16,3,amps*voltage)
                    self.assertLessEqual(cap, max(0, 6*voltage-other))
                    self.assertTrue(0 <= cap <= 3680 and cap % 10 == 0)
