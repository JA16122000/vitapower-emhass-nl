"""Recorded-value arithmetic and evidence gates; no HA or real meter."""
from dataclasses import replace
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from cycle_evidence import EnergyWindow, compare


class IndependentMeterEvidence(unittest.TestCase):
    def setUp(self):
        # Illustrative rounded community totals, synthetic common window only.
        self.ac = EnergyWindow("independent AC meter", "ac", 0, 25200, 7.83, 6.3, True)
        self.dc = EnergyWindow("internal DC", "dc", 0, 25200, 7.3, 7.2, True)

    def test_interval_ratio_not_validated_cycle(self):
        result = compare(self.ac)
        self.assertAlmostEqual(result["ac_interval_ratio_pct"], 80.45977, places=4)
        self.assertIsNone(result["cycle_ac_ac_pct"])
        self.assertTrue(result["approximate"])
        self.assertIsNone(result["ac_out_over_dc_out_pct"])

    def test_explicit_matched_complete_cycle(self):
        self.assertIsNone(compare(self.ac, endpoints_matched=True)["cycle_ac_ac_pct"])
        self.assertIsNone(compare(self.ac, complete_cycle=True)["cycle_ac_ac_pct"])
        self.assertAlmostEqual(compare(self.ac, endpoints_matched=True,
                                       complete_cycle=True)["cycle_ac_ac_pct"], 80.45977, places=4)

    def test_distinct_rounded_dc_ratios(self):
        result = compare(self.ac, self.dc)
        self.assertTrue(result["same_window"])
        self.assertAlmostEqual(result["dc_in_over_ac_in_pct"], 93.23116, places=4)
        self.assertAlmostEqual(result["ac_out_over_dc_out_pct"], 87.5)
        self.assertNotEqual(result["ac_out_over_dc_out_pct"], 87.9)
        self.assertNotIn("standby_corrected_pct", result)

    def test_no_mismatched_windows_or_sides(self):
        for other in (replace(self.dc, end_s=25201), replace(self.dc, side="ac"),
                      replace(self.dc, continuous=False), replace(self.dc, source="")):
            with self.subTest(other=other):
                result = compare(self.ac, other)
                self.assertIsNone(result["ac_out_over_dc_out_pct"])
                self.assertFalse(result["same_window"])
                self.assertIsNotNone(result["ac_interval_ratio_pct"])

    def test_reject_reset_invalid_energy_and_invalid_interval(self):
        for bad in (replace(self.ac, continuous=False), replace(self.ac, incoming_kwh=-1),
                    replace(self.ac, incoming_kwh=float("nan")), replace(self.ac, end_s=0),
                    replace(self.ac, source=""), replace(self.ac, side="dc"),
                    replace(self.ac, incoming_kwh=True)):
            with self.subTest(bad=bad):
                self.assertIsNone(compare(bad, self.dc, endpoints_matched=True,
                                          complete_cycle=True)["cycle_ac_ac_pct"])

    def test_zero_and_apparent_gain_are_not_valid_cycles(self):
        for window in (replace(self.ac, incoming_kwh=0), replace(self.ac, outgoing_kwh=0),
                       replace(self.ac, outgoing_kwh=8)):
            self.assertIsNone(compare(window, endpoints_matched=True,
                                      complete_cycle=True)["cycle_ac_ac_pct"])
        self.assertIsNone(compare(replace(self.ac, incoming_kwh=0))["ac_interval_ratio_pct"])
