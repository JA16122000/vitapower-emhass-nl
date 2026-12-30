"""Synthetic, fully offline tests of cached dispatch trace interpretation."""
from __future__ import annotations

from contextlib import redirect_stdout
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch


spec = spec_from_file_location(
    "dispatch_latency", Path(__file__).resolve().parents[1] / "tools" / "dispatch_latency.py"
)
latency = module_from_spec(spec)
spec.loader.exec_module(latency)


def event(**kwargs):
    return {
        "at": "2026-01-01T10:00:00.000+01:00", "outcome": "accepted",
        "bus_wait_ms": 10, "elapsed_ms": 300, "pre_read_ms": 35.2,
        "checks_ms": 4.5, "write_ms": 130, "readback_ms": 130.3,
        "requested_w": -400, "previous_w": -400, "same_power_target": True,
        "pre_active": True, "pre_w": -400, "write_attempted": True,
        "target_pct": 10, "requested_target_pct": 10, **kwargs,
    }


class LatencyTest(unittest.TestCase):
    def test_veto_and_zero_are_separate_from_bus_wait(self):
        stop = event(outcome="plan_stop", write_attempted=False, write_ms=None, readback_ms=None)
        zero = event(at="2026-01-01T09:00:00.500Z", requested_w=0, post_w=0,
                     post_active=True, previous_duration_s=21)
        again = zero | dict(at="2026-01-01T09:00:05.500Z", pre_w=0, previous_w=0)
        resume = again | dict(at="2026-01-01T09:00:15.514Z", requested_w=-300, post_w=-300)
        report = latency.analyze([resume, stop, again, zero])
        span, = report["plan_pause_ack_spans"]
        self.assertEqual(span["ack_span_ms"], 15014)
        self.assertEqual(span["zero_repeats"], 1)
        self.assertEqual(report["accepted_ms"]["wait_plus_elapsed_ms"]["max"], 310)
        self.assertEqual(report["slow"], [])
        for change in (dict(outcome="released"), dict(post_active=False), dict(post_w=12),
                       dict(previous_w=10), dict(write_attempted=False), dict(previous_duration_s=4)):
            self.assertFalse(latency.analyze([stop, zero, again | change, resume])["plan_pause_ack_spans"])
        for change in (dict(post_w=50, requested_w=50), dict(pre_w=None), dict(previous_duration_s=None)):
            self.assertFalse(latency.analyze([stop, zero, resume | change])["plan_pause_ack_spans"])
        for extra in (None, zero | dict(post_w=13)):
            self.assertFalse(latency.analyze([stop, zero, extra, resume])["plan_pause_ack_spans"])

    def test_driver_splits_lock_pre_read_checks_write_and_readback(self):
        slow = event(bus_wait_ms=180, elapsed_ms=1794.6, write_ms=1624.6)
        report = latency.analyze([slow])
        self.assertEqual(report["accepted_ms"]["elapsed_ms"]["median"], 1794.6)
        self.assertEqual(report["accepted_ms"]["wait_plus_elapsed_ms"]["max"], 1974.6)
        self.assertEqual(report["slow"][0]["phases_over_threshold"], ["write_ms"])
        self.assertEqual(report["slow"][0]["unallocated_ms"], 0)
        waiting = latency.analyze([event(bus_wait_ms=1020)])["slow"][0]
        self.assertEqual(waiting["phases_over_threshold"], ["bus_wait_ms"])
        self.assertEqual(waiting["wait_plus_elapsed_ms"], 1320)

    def test_missing_phases_stay_unknown_in_observation_rows(self):
        row = dict(ack_time="2026-01-01T09:00:01Z", ack_w=-600, result="accepted",
                   total_ms=1253.3, wait_ms=0, read_ms=143, write_ms=138.3)
        report = latency.analyze([row, {"attributes": dict(row, ac_w=300)}])
        self.assertEqual(report["accepted_ms"]["pre_read_ms"]["n"], 0)
        self.assertEqual(report["records"], 1)
        self.assertEqual(report["duplicates"], 1)
        self.assertEqual(report["slow"][0]["unallocated_ms"], 972)
        self.assertEqual(report["slow"][0]["phases_over_threshold"], [])
        self.assertEqual(report["priority_review"], [])

    def test_failed_phase_is_not_a_completed_dispatch(self):
        failed = event(outcome="failed", elapsed_ms=3000, pre_read_ms=3000,
                       write_attempted=False, checks_ms=None, write_ms=None, readback_ms=None)
        idle = event(at="2026-01-01T09:00:02Z", outcome="already_inactive",
                     elapsed_ms=120, pre_read_ms=120, checks_ms=0, write_ms=None,
                     readback_ms=None, write_attempted=False)
        payload = {"data": {"dispatch_trace": {
            "recent": [idle, failed], "anomalies": [failed], "counters": {"observed": 123}
        }}}
        report = latency.analyze(payload)
        self.assertEqual(report["records"], 2)
        self.assertEqual(report["duplicates"], 1)
        self.assertEqual(report["outcomes"], {"failed": 1, "already_inactive": 1})
        self.assertEqual(report["accepted_ms"]["elapsed_ms"]["n"], 0)
        self.assertIsNone(report["slow"][0]["write_ms"])
        self.assertEqual(report["slow"][0]["phases_over_threshold"], ["pre_read_ms"])

    def test_shared_deadline_headroom_is_not_a_new_timeout(self):
        # 30 Dec replay: about 988 ms wait, 1913 ms pre-read, 1 ms checks.
        row = event(outcome="failed", bus_wait_ms=988, elapsed_ms=2012,
                    pre_read_ms=1913, checks_ms=1, write_ms=98,
                    readback_ms=None)
        result = latency.analyze([row])["slow"][0]
        self.assertEqual(result["pre_write_budget_ms"], 98)
        self.assertEqual(result["outcome"], "failed")
        missing = latency.analyze([row | {"checks_ms": None}])["slow"][0]
        self.assertIsNone(missing["pre_write_budget_ms"])

    def test_change_shortly_after_renewal_is_for_inspection_only(self):
        new = event(at="2026-01-01T09:00:00.530Z", previous_w=-400, requested_w=0,
                    same_power_target=False, bus_wait_ms=140)
        report = latency.analyze([new, event(), event(at="2026-01-01T09:00:00Z")])
        self.assertEqual(report["accepted_kinds"], {"renewal": 1, "change": 1})
        self.assertEqual(report["priority_review"][0]["approx_gap_to_next_submit_ms"], 90)
        self.assertEqual(report["priority_review"][0]["requested_w"], 0)
        self.assertIsNone(report["priority_review"][0]["register_covers_scenario"])
        self.assertNotIn("savings_ms", report["priority_review"][0])
        for overrides in ({"pre_active": False}, {"pre_w": 123}, {"outcome": "failed"},
                          {"same_power_target": False}, {"requested_target_pct": 11}):
            with self.subTest(**overrides):
                self.assertEqual(latency.analyze([event(**overrides), new])["priority_review"], [])
        for overrides in ({"at": "2026-01-01T09:00:02Z"}, {"previous_w": -800},
                          {"bus_wait_ms": None}, {"outcome": "failed"}, {"bus_wait_ms": 300}):
            with self.subTest(**overrides):
                self.assertEqual(latency.analyze([event(), new | overrides])["priority_review"], [])

    def test_register_headroom_before_a_follow_up_uses_old_duration(self):
        first = event(at="2026-01-01T08:59:54.735Z", post_w=-400, post_target_pct=10,
                      post_active=True, post_duration_s=21)
        repeat = event(since_ack_ms=5000.2, pre_target_pct=10, previous_duration_s=21,
                       pre_duration_s=21, post_duration_s=21)
        change = event(at="2026-01-01T09:00:00.530Z", requested_w=-100, same_power_target=False)

        def scenario(before=first, renewal=repeat):
            return latency.analyze([before, renewal, change])["priority_review"][0]

        pair = scenario()
        self.assertEqual(pair["old_register_margin_ms"], 15698)
        self.assertIs(pair["register_covers_scenario"], True)
        # A long duration newly granted by repeat must never mask imminent expiry.
        pair = scenario(first | {"post_duration_s": 14},
                        repeat | {"previous_duration_s": 14, "pre_duration_s": 14})
        self.assertEqual(pair["old_register_margin_ms"], 8698)
        self.assertIs(pair["register_covers_scenario"], False)
        for overrides in ({"post_active": False}, {"post_w": None}, {"post_target_pct": 12},
                          {"post_duration_s": 13}, {"at": "2026-01-01T08:59:50Z"}):
            with self.subTest(**overrides):
                self.assertIsNone(scenario(first | overrides)["register_covers_scenario"])
        for overrides in ({"since_ack_ms": -2}, {"since_ack_ms": None}, {"pre_read_ms": None},
                          {"pre_duration_s": 22}, {"previous_duration_s": 0}):
            with self.subTest(**overrides):
                self.assertIsNone(scenario(first, repeat | overrides)["register_covers_scenario"])

    def test_bad_rows_do_not_supply_counterfeit_zeros_or_raw_text(self):
        report = latency.analyze([
            event(), event(elapsed_ms=303), None, {}, event(at="2026-01-01"),
            event(elapsed_ms=5), event(checks_ms=False), event(write_ms=float("nan")),
            event(readback_ms=-1), event(at="2026-01-01T09:01:00Z", outcome="private-text",
                                        host="private-text", bus_wait_ms=None),
        ], 100)
        self.assertEqual(report["conflicting_timestamps"], 1)
        self.assertEqual(report["invalid"], 7)
        self.assertEqual(report["records"], 1)
        self.assertIsNone(report["slow"][0]["wait_plus_elapsed_ms"])
        self.assertNotIn("private-text", json.dumps(report))
        with self.assertRaises(ValueError):
            latency.analyze({"diagnostics": []})
        for limit in (True, 0, float("inf")):
            with self.assertRaises(ValueError):
                latency.analyze([], limit)

    def test_only_reassess_a_proven_reduction_before_service_with_time_on_every_clock(self):
        pair = {"previous_w": -400, "requested_w": -100, "old_register_margin_ms": 15698}
        snap = dict(mode="Automatisch", before_service=True, same_session_and_intent=True,
                    healthy_and_owned=True, release_or_stop_pending=False,
                    fresh_change_already_queued=True, confirmed_w=-400, fresh_advice_w=-100,
                    driver_budget_ms=15000, remaining_plan_and_operation_ms=45000)
        reassess = "reassess_queued_reduction"
        self.assertEqual(latency.simulate_queue(pair, snap), reassess)
        self.assertEqual(latency.simulate_queue(pair, snap | {"mode": "NOM"}), reassess)
        for key in snap:
            with self.subTest(missing=key):
                self.assertNotEqual(latency.simulate_queue(pair, snap | {key: None}), reassess)
        for key in ("driver_budget_ms", "remaining_plan_and_operation_ms"):
            self.assertNotEqual(latency.simulate_queue(pair, snap | {key: 9000}), reassess)
        self.assertNotEqual(latency.simulate_queue(pair | {"old_register_margin_ms": 8698}, snap), reassess)
        for change in ({"mode": "Verkopen"}, {"before_service": False},
                       {"release_or_stop_pending": True}, {"fresh_change_already_queued": False}):
            self.assertNotEqual(latency.simulate_queue(pair, snap | change), reassess)
        for watts in (0, 100, -400, -900):
            self.assertNotEqual(latency.simulate_queue(
                pair | {"requested_w": watts}, snap | {"fresh_advice_w": watts}), reassess)

    def test_cli_json_only_nearest_rank_p95_and_median(self):
        rows = [event(at=f"2026-01-01T09:00:{i:02}Z", bus_wait_ms=i) for i in range(20)]
        out = StringIO()
        with patch("sys.stdin", StringIO(json.dumps(rows))), redirect_stdout(out):
            latency.main(["-", "--threshold-ms", "319"])
        report = json.loads(out.getvalue())
        self.assertEqual(report["accepted_ms"]["bus_wait_ms"],
                         {"n": 20, "median": 9.5, "p95": 18, "max": 19})
        self.assertEqual(len(report["slow"]), 1)


if __name__ == "__main__":
    unittest.main()
