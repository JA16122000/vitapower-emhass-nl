"""Synthetic, independent AC and battery current receipt clocks."""
from contextlib import redirect_stdout
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch


spec = spec_from_file_location(
    "current_lead", Path(__file__).resolve().parents[1] / "tools" / "current_lead.py"
)
lead = module_from_spec(spec)
spec.loader.exec_module(lead)


def step(ac=9, current=9, skew=.13, sign=1):
    return [dict(ac_at=100+t, ac=(700 if t>=ac else 200)*sign,
                 i_at=100+t+skew, amps=(25 if t>=current else 7)*sign,
                 ack=(-700 if t>=6 else -200)*sign) for t in range(20)]


class LeadTest(unittest.TestCase):
    def test_strict_order_in_both_directions(self):
        for sign in (-1, 1):
            report = lead.analyze(step(ac=10, current=8, sign=sign))
            self.assertEqual(report["counts"]["current_first"], 1)
            self.assertEqual(report["events"][0]["current_s"], [1.13, 2.13])
            self.assertEqual(report["events"][0]["ac_s"], [3, 4])
            self.assertEqual(report["events"][0]["observed_delta_s"], 1.87)
            self.assertEqual(lead.analyze(step(ac=8, current=10, sign=sign))["counts"]["ac_first"], 1)

    def test_touching_or_overlapping_intervals_are_unknown(self):
        for skew in (.13, 0):
            report = lead.analyze(step(ac=9, current=8, skew=skew))
            self.assertEqual(report["counts"], dict(current_first=0, ac_first=0, overlap=1))
            self.assertEqual(len(report["hints_only"]), 1)
        self.assertEqual(lead.analyze(step(skew=-.13))["counts"]["overlap"], 1)

    def test_missing_current_never_filled_and_prevents_false_lead(self):
        rows = step(ac=8, current=10)
        rows[8].update(i_at=None, amps=None)
        rows[9].update(i_at=None, amps=None)
        result = lead.analyze(rows)
        self.assertEqual(result["amp_samples"], 18)
        self.assertEqual(result["events"][0]["current_s"], [1.13, 4.13])
        self.assertEqual(result["counts"]["overlap"], 1)
        for row in rows:
            row.update(i_at=None, amps=None)
        self.assertEqual(lead.analyze(rows)["excluded"], {"sparse_amps": 1})

    def test_single_row_and_no_ack_do_not_manufacture_step(self):
        self.assertEqual(lead.analyze([])["steps"], 0)
        rows = step()
        rows[6]["ack"] = None
        self.assertEqual(lead.analyze(rows)["steps"], 0)
        rows = step()
        rows[2]["ack"] = -210
        self.assertEqual(lead.analyze(rows)["steps"], 1)

    def test_short_pulse_gaps_and_unstable_endpoints_are_ineligible(self):
        rows = step()
        for row in rows[10:]:
            row["ack"] = -200
        self.assertEqual(lead.analyze(rows)["excluded"]["short_or_changing_target"], 1)
        self.assertFalse(lead.analyze(rows)["events"])
        self.assertEqual(lead.analyze(step()[:7]+step()[11:])["excluded"], {"ac_gap": 1})
        rows = step()
        rows[-1]["amps"] = 10
        self.assertEqual(lead.analyze(rows)["excluded"], {"unstable_amps": 1})
        rows = step()
        rows[8]["amps"] = 25
        rows[9]["amps"] = 7
        self.assertEqual(lead.analyze(rows)["excluded"], {"ambiguous_amps": 1})

    def test_unreliable_timestamps_and_nonphysical_values_rejected(self):
        for bad in (dict(ac_at=102), dict(i_at=102), dict(i_at=None),
                    dict(ac=True), dict(amps=float("nan")), dict(ack=1e6)):
            rows = step()
            rows[3].update(bad)
            with self.assertRaises(ValueError):
                lead.analyze(rows)

    def test_legacy_fields_via_stdin(self):
        rows = [dict(ac_at=r["ac_at"], ac_w=r["ac"], i_at=r["i_at"],
                     i_a=r["amps"], ack_w=r["ack"]) for r in step()]
        with patch("sys.argv", ["current_lead.py","-"]), patch("sys.stdin", StringIO(json.dumps(rows))):
            with redirect_stdout(StringIO()) as out:
                lead.main()
        self.assertEqual(json.loads(out.getvalue())["counts"]["overlap"], 1)

    def test_compact_ingest(self):
        rows = step(ac=10, current=8)
        rows[7].update(i_at=None, amps=None)
        compact = [[r["ac_at"], r["ac"], r["i_at"], r["amps"], r["ack"]] for r in rows]
        self.assertEqual(lead.analyze(compact), lead.analyze(rows))


if __name__ == "__main__":
    unittest.main()
