"""Synthetic receipts only. No device IO."""

from pathlib import Path
from runpy import run_path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

source = Path(__file__).resolve().parents[1] / "custom_components/vitapower_setup/driver/practice.py"
Practice = run_path(str(source))["Practice"]


class Observations(unittest.TestCase):
    def setUp(self):
        self.p = Practice()
        self.dev = NS(
            battery=NS(soc=60, max_charge_power=2400, status=2, relay_status=3),
            inverter=NS(ac_power=-200, work_mode=1, fault=2), system=NS(fault=0),
            dispatch=NS(active=True, mode=2, power=-200, soc_target=90),
            modbus_unit=NS(last_ack_power=200, owned=(1,), pending=None,
                           last_ack_command=NS(runs_on=lambda d: d.soc_target == 90)),
            serial_number="SENSITIVE",
        )
        self.extra = NS(value=lambda k: self.raw if k == "soc_calibration" else None,
                        age=lambda k: 1)
        self.raw = 0

    def feed(self, t, ac=-12, age=0, verified=True, failed=False, old=None):
        self.dev.inverter.ac_power = ac
        report = NS(captured_s=dict(battery=t-age, inverter=t if old is None else old,
                                    dispatch=t, system=t), failed=failed)
        with patch.dict(self.p.observe.__globals__, monotonic=lambda: t):
            self.p.observe(self.dev, report, self.extra, verified=verified)

    def test_stop_in_both_directions_and_prior_reading(self):
        for sign in (1, -1):
            self.p = Practice()
            self.dev.modbus_unit.last_ack_power = 200 * sign
            self.dev.dispatch.power = -200 * sign
            self.feed(0, -185 * sign)
            for t in range(1, 7):
                self.feed(t)
            self.assertFalse(self.p.events)
            for t in range(7, 27):
                self.feed(t)
            self.assertEqual(len(self.p.events), 1)
            row = self.p.summary()["events"][0]
            self.assertEqual(row["event"], "stopped")
            self.assertEqual(row["before"]["ac_w"], -185 * sign)
            self.assertEqual(row["quiet_s"], 6)
            self.assertEqual(row["battery"]["relay_status"], 3)
            self.assertEqual(row["inverter"]["fault"], 2)
            self.assertNotIn("SENSITIVE", str(row))
            row.clear()
            self.assertTrue(self.p.events[0])

    def test_incomplete_interrupted_or_withdrawn(self):
        for bad in ("stale", "foreign", "unverified", "failed", "pending", "withdrawn", "gap", "duplicate"):
            with self.subTest(bad):
                self.p = Practice()
                self.feed(0, -191)
                for t in range(1, 7):
                    self.feed(t)
                with patch.object(self.dev.dispatch, "active", bad != "withdrawn"), \
                     patch.object(self.dev.modbus_unit, "pending", (1,) if bad == "pending" else None), \
                     patch.object(self.dev.dispatch, "power", -201 if bad == "foreign" else -200):
                    self.feed(11 if bad == "gap" else 7, verified=bad != "unverified",
                              failed=bad == "failed", age=9 if bad == "stale" else 0,
                              old=6 if bad == "duplicate" else None)
                self.assertEqual(self.p.errors, 0)
                self.assertFalse(self.p.events)

    def test_same_watts_different_target_never_counts_as_ours(self):
        self.feed(0, -175)
        self.dev.dispatch.soc_target = 92
        for t in range(1, 25):
            self.feed(t)
        self.assertFalse(self.p.events)

    def test_confirmed_but_no_initial_power(self):
        for t in range(20):
            self.feed(t)
        self.assertFalse(self.p.events)
        self.feed(20)
        self.assertEqual(self.p.events[0]["event"], "no_output")

    def test_100_is_distinct_from_bms_and_ha_zero(self):
        self.feed(1, -180)
        self.dev.battery.soc = 100.0
        self.feed(2, -179)
        first = self.p.summary()["full"]
        self.assertEqual(set(first), {"first_100", "still_charging"})
        self.dev.battery.max_charge_power = 0
        self.feed(3, age=1)
        self.assertEqual(self.p.full, first)
        self.feed(4)
        self.assertIn("bms_limit_zero", self.p.full)
        self.assertNotIn("ha_zero", self.p.full)
        self.dev.dispatch.power = self.dev.modbus_unit.last_ack_power = 0
        self.feed(5)
        self.assertEqual(self.p.full["ha_zero"]["confirmed_w"], 0)
        self.assertEqual(self.p.full["first_100"]["battery"]["max_charge_power"], 2400)
        self.dev.battery.soc = 99.6
        self.feed(6)
        self.assertIn("still_charging", self.p.full)
        self.dev.battery.soc = 100
        self.feed(7)
        self.assertNotIn("still_charging", self.p.full)

    def test_shadow_never_writes_and_events_bounded(self):
        for t in range(1, 101):
            self.raw = t % 2
            self.feed(t, -170)
        self.assertEqual(len(self.p.events), 16)
        self.assertEqual(self.p.events[-1]["calibration_raw"], 0)
        self.assertEqual(self.p.events[0]["event"], "calibration_signal")
        self.assertEqual(self.dev.dispatch.power, -200)
        self.assertEqual(self.p.errors, 0)

    def test_observed_rest_is_not_sleep_or_wake_proof(self):
        self.dev.dispatch.active = False
        for t in range(1801):
            self.feed(t, -15)
        row = self.p.summary()["standby_evidence"]["active"]
        self.assertEqual(row["duration_s"], 1800)
        self.assertTrue(row["rest_candidate"])
        self.assertFalse(row["sleep_confirmed"])
        self.assertFalse(row["wake_confirmed"])
        self.assertEqual(row["dispatch"], "dispatch_inactive")
        self.feed(1805)
        evidence = self.p.summary()["standby_evidence"]
        self.assertEqual(evidence["last_candidate"]["duration_s"], 1800)
        self.assertEqual(evidence["active"]["duration_s"], 0)

    def test_owned_zero_and_gap_or_nonzero_command(self):
        self.dev.dispatch.power = self.dev.modbus_unit.last_ack_power = 0
        self.dev.modbus_unit.accepted = 10
        self.feed(1)
        self.dev.modbus_unit.accepted = 11
        self.feed(2)
        self.dev.modbus_unit.accepted = 14
        self.feed(3)
        row = self.p.summary()["standby_evidence"]["active"]
        self.assertEqual(row["dispatch"], "owned_zero")
        self.assertEqual(row["observed_zero_ack_steps"], 1)
        self.dev.dispatch.power = -200
        self.feed(4)
        self.assertIsNone(self.p.summary()["standby_evidence"]["active"])
        self.dev.dispatch.active = False
        self.feed(5, -12)
        self.feed(6, -80)
        self.assertIsNone(self.p.summary()["standby_evidence"]["active"])

    def test_capacity_tail_no_gap_backfill_and_no_claim(self):
        self.feed(1, -1800)
        self.dev.battery.soc = 100
        self.feed(2, -1800)
        self.feed(3, -1800)
        self.feed(4, -1800)
        row = self.p.summary()["capacity_tail"]["active"]
        self.assertTrue(row["observed_transition_to_100"])
        self.assertEqual(row["ac_input_wh"], 1)
        self.assertEqual(row["covered_s"], 2)
        self.assertFalse(row["usable_extra_capacity_proven"])
        self.feed(5, 1800)
        self.feed(6, 1800)
        self.assertEqual(self.p.summary()["capacity_tail"]["active"]["ac_output_wh"], 0.5)
        self.feed(10, -1800)
        rows = self.p.summary()["capacity_tail"]
        self.assertEqual(rows["last"]["ac_input_wh"], 1)
        self.assertFalse(rows["active"]["observed_transition_to_100"])
        self.assertEqual(rows["active"]["ac_input_wh"], 0)
        self.dev.battery.soc = 99
        self.feed(11)
        self.assertIsNone(self.p.summary()["capacity_tail"]["active"])

    def test_bad_observation_is_isolated(self):
        self.p.observe(None, None, None, verified=True)
        self.assertEqual(self.p.errors, 1)
        self.assertFalse(self.p.events)
