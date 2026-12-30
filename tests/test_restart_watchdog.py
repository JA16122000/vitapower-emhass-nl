"""Accelerated boot must never be the default or override another veto."""
from datetime import datetime, timezone
import importlib.util
from pathlib import Path
import unittest

import test_control

SPEC = importlib.util.spec_from_file_location(
    "boot_watch", Path(__file__).resolve().parents[1] / "custom_components/vitapower_setup/startup.py")
boot = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(boot)


class WatchTests(unittest.TestCase):
    def observe(self, window, tick, *lags):
        stamps = tuple(900 + tick - lag for lag in (lags or (0,)*6))
        return window.observe(900 + tick, tick, stamps)

    def test_requires_full_evidence_on_every_clock(self):
        w = boot._Window()
        for i in range(10):
            # Two slower channels every 4.5-5 seconds.
            delay = i % 5
            self.assertFalse(self.observe(w,i,0,0,0,0,delay,delay))
        self.assertTrue(self.observe(w,10))
        self.assertEqual(w.count,3)

    def test_cannot_count_repeated_source_timestamps(self):
        w = boot._Window()
        for i in range(7):
            self.assertFalse(self.observe(w,i,0,0,0,0,i,i))
        self.assertEqual(w.count,1)
        with self.assertRaises(ValueError):
            self.observe(w,7,0,0,0,0,7.1,7.1)

    def test_no_early_qualification_even_with_many_reports(self):
        w = boot._Window()
        for i in range(90):
            self.assertFalse(self.observe(w,i/10))
        self.assertTrue(self.observe(w,9))

    def test_incomplete_stale_future_or_out_of_sync_is_ineligible(self):
        for lags in [(0,)*5, (0,)*5+(float("nan"),), (0,)*3+(3.1,0,0),
                     (0,.61,0,0,0,0), (0,0,0,0,0,-1), (3.1,3.1,3.1,0,0,0)]:
            with self.subTest(lags=lags), self.assertRaises(ValueError):
                self.observe(boot._Window(),0,*lags)

    def test_loss_of_continuity_clock_or_quarter(self):
        for last in ((903,3),(904,1),(901,2),(899,.5)):
            w = boot._Window()
            w.observe(900,0,(899,)*6)
            with self.assertRaises(ValueError):
                w.observe(*last, (last[0],)*6)
        w = boot._Window()
        self.observe(w,1)
        with self.assertRaises(ValueError):
            self.observe(w,2,0,0,0,0,1.1,0)
        w = boot._Window()
        w.observe(899,0,(899,)*6)
        with self.assertRaises(ValueError):
            w.observe(900,1,(900,)*6)

    def scenario(self):
        f = test_control.CommissioningTest()
        f.setUp()
        f.prepare_recovery()
        f.states["binary_sensor.vp_control_recovery_ready"].last_changed = (
            datetime.fromtimestamp(f.now_s-10, timezone.utc))
        return f

    def test_default_is_still_twenty_seconds(self):
        f = self.scenario()
        for value in (False, None, "true", 1, 0):
            self.assertFalse(f.recovery_allowed(f.hw,f.now_s,clean_start=value))
        self.assertFalse(f.recovery_allowed(f.hw,f.now_s))
        self.assertTrue(f.recovery_allowed(f.hw,f.now_s,clean_start=True))
        f.states["binary_sensor.vp_control_recovery_ready"].last_changed = (
            datetime.fromtimestamp(f.now_s-8.99, timezone.utc))
        self.assertFalse(f.recovery_allowed(f.hw,f.now_s,clean_start=True))

    def test_fast_path_rechecks_live_vetoes_and_deadline(self):
        f = self.scenario()
        for eid,value in [("input_boolean.vp_control_enabled","off"),
                          ("input_boolean.vp_control_paused","off"),
                          ("input_boolean.vp_remote_owned","on"),
                          ("automation.vp_regulate","off"),
                          ("input_text.vp_release_session","other"),
                          ("sensor.vp_grid_power","unavailable"),
                          ("sensor.vp_voltage","190"),
                          ("sensor.vp_soc","unavailable"),
                          ("sensor.vp_confirmed_setpoint","100"),
                          (f.hw["writer_number"],"-500"),
                          (f.hw["remote_active"],"on"),
                          (f.hw["battery_warning"],"on")]:
            with self.subTest(eid=eid):
                old = f.states[eid].state
                f.states[eid].state = value
                self.assertFalse(f.recovery_allowed(f.hw, f.now_s, clean_start=True))
                f.states[eid].state = old
        f.states["input_datetime.vp_control_recovery_after"].attributes["timestamp"] = f.now_s+1
        self.assertFalse(f.recovery_allowed(f.hw,f.now_s,clean_start=True))
