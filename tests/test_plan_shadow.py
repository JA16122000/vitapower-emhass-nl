"""Cross-check the observer against the real cache, publisher and dry-run retries."""
import copy
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "planner"))
import emhass_plan as planner
import plan_shadow as shadow
import test_queue_shadow
import test_resume_shadow


class PlanShadowTests(unittest.TestCase):
    q = 1800000000

    def setUp(self):
        f = test_queue_shadow.ShadowQueueTests()
        f.setUp()
        self.inputs = f.inputs
        self.old, self.context, self.live = test_resume_shadow.ResumeReplay().sample()
        self.edge = self.q+300

    def trace(self, at, manual=False, accepted=True):
        context = self.old["context"] if manual else self.context
        example = copy.deepcopy(self.old["plan"])
        if not manual:
            example.update(solve_started_at=planner.iso(at), generated_at=planner.iso(at+.2))
            test_resume_shadow.seal(example)
        reason = "automatisch" if at == self.edge else "periodiek"
        request = dict(requested_at=planner.iso(at-.1), triggered_at=planner.iso(at-.5), reason=reason)
        probe = dict(request=request, transition=None if manual else dict(
            changed=self.edge, sampled_at=self.edge+2, live=self.live))
        return dict(started_at=at, attempts=1, busy=0, context=context, inputs=self.inputs,
                    candidate=example if accepted else None, probe=probe)

    def saved(self):
        state, view = shadow.observe({}, self.trace(self.q+90, True), self.q+93)
        self.assertTrue(view["manual_plan_stored"])
        self.assertNotIn("context", view)
        return state

    def test_background_comparison_receives_only_eligible_first_return(self):
        stored, event = self.saved(), self.trace(self.edge)
        saved = copy.deepcopy((stored, event))
        state, view = shadow.observe(stored, event, self.edge+4)
        self.assertEqual((stored,event),saved)
        self.assertNotIn("record",state)
        self.assertEqual(view["queue"]["action"],"background")
        self.assertEqual(view["queue"]["queued_ms"],400)
        result = view["last_return"]
        self.assertTrue(result["eligible"])
        self.assertTrue(result["same_direction"])
        self.assertTrue(result["same_watts"])
        self.assertEqual(result["lead_ms"],2000)
        self.assertEqual(result["time_to_plan_ms"],4000)
        for delay in (4.5, 6, 150):
            state, view = shadow.observe(state,self.trace(self.edge+delay),self.edge+delay+.3)
            self.assertEqual(view["totals"]["returns"],1)
            self.assertEqual(view["totals"]["background"],1)
        self.assertEqual(view["totals"]["would_coalesce"],1)
        # Manual plan + return + 3 more solves. The duplicate was still executed.
        self.assertEqual(view["totals"]["emhass_requests"],5)
        for secret in ("Example","bindings","slots","config_revision","fingerprint","previous_mode"):
            self.assertNotIn(secret,json.dumps(view))

    def test_late_transition_cannot_turn_periodic_solve_into_a_slow_return(self):
        first = self.trace(self.edge)
        first["probe"].pop("transition")
        state, view = shadow.observe({}, first, self.edge+.3)
        self.assertIsNone(view["last_return"])
        _, later = shadow.observe(state, self.trace(self.edge+300), self.edge+301)
        self.assertIsNone(later["last_return"])
        self.assertEqual(later["totals"]["runs"], 2)

    def test_solver_beating_meters_is_incomplete_even_when_power_changes(self):
        trace = copy.deepcopy(self.trace(self.edge))
        trace["probe"]["transition"]["live"].update(healthy=False, waiting_for_meters=True)
        trace["candidate"]["slots"][0]["power_w"] = 0
        _, view = shadow.observe(self.saved(), trace, self.edge+3)
        result = view["last_return"]
        self.assertEqual(result["observed_w"], [self.old["plan"]["slots"][0]["power_w"], 0])
        self.assertEqual(result["reason"], "waiting_for_meters")
        self.assertFalse(result["eligible"])
        self.assertIsNone(result["lead_ms"])
        self.assertEqual(view["totals"]["incomplete"], 1)
        self.assertEqual(view["totals"]["blocked"], 0)

    def test_explicit_mismatch_is_never_reported_as_equal(self):
        trace = self.trace(self.edge)
        trace["candidate"]["slots"][0]["power_w"] = 200
        _, view = shadow.observe(self.saved(), trace, self.edge+3)
        self.assertFalse(view["last_return"]["same_direction"])
        self.assertEqual(view["totals"]["different_direction"],1)

    def test_missing_evidence_and_limits_cannot_authorize_reuse(self):
        for wrong in (dict(healthy=False), dict(ev_hold=True), dict(warning=True),
                      dict(previous_changed=1), dict(soc_pct=44), dict(grid_w=2300),
                      dict(job_active=True), dict(charge_limit_w=-1), dict(sale_active=True)):
            trace = copy.deepcopy(self.trace(self.edge))
            trace["probe"]["transition"]["live"].update(wrong)
            _, view = shadow.observe(self.saved(),trace,self.edge+4)
            self.assertFalse(view["last_return"]["eligible"],wrong)
            self.assertEqual(view["totals"]["blocked"],1)
            self.assertEqual(sum(view["blocks"].values()),1)
            self.assertEqual(view["totals"]["background"],0)
        trace = self.trace(self.edge)
        trace["probe"] = {}
        _, view = shadow.observe(self.saved(),trace,self.edge+.2)
        self.assertEqual(view["last_return"]["reason"],"no_transition_sample")
        self.assertEqual(view["queue"]["action"],"unknown")

    def test_429_wait_is_distinct_from_avoided_solve(self):
        fail = self.trace(self.edge,accepted=False)
        fail.update(busy=3,attempts=3)
        state, observed = shadow.observe(self.saved(),fail,self.edge+4)
        self.assertIsNone(observed["last_return"]["time_to_plan_ms"])
        self.assertEqual(observed["totals"]["http_429"],3)
        self.assertEqual(observed["totals"]["would_coalesce"],0)
        retried = self.trace(self.edge+12)
        retried.update(busy=1, attempts=2)
        _, view = shadow.observe(state,retried,self.edge+14)
        self.assertEqual(view["last_return"]["time_to_plan_ms"],14000)
        self.assertTrue(view["last_return"]["delayed"])
        self.assertEqual(view["totals"]["returns"],1)
        self.assertEqual(view["totals"]["http_429"],4)
        self.assertEqual(view["totals"]["recovered_429"],1)

    def test_restarts_and_reordered_measurements_never_reuse_a_record(self):
        trace = copy.deepcopy(self.trace(self.edge))
        trace["context"]["session_id"] = planner.iso(self.q+270)
        state, view = shadow.observe(self.saved(), trace, self.edge+3)
        self.assertFalse(view["last_return"]["eligible"])
        self.assertEqual(view["last_return"]["reason"],"no_manual_plan")
        self.assertNotIn("record",state)
        trace = self.trace(self.edge)
        _, view = shadow.observe(self.saved(),trace,self.edge+1)
        self.assertFalse(view["last_return"]["eligible"])

    def test_separate_single_row_storage_and_passive_replay(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/"config.json"
            p.write_text('{"ha_token":"do-not-copy"}')
            shadow.report(p,self.trace(self.q+90,True),self.q+93)
            for delay in (0,4,7):
                view = shadow.report(p,self.trace(self.edge+delay),self.edge+delay+3)
            self.assertEqual(view["totals"]["runs"],4)
            self.assertFalse((p.parent/"plan_actief.sqlite3").exists())
            shadow_db = p.parent/"plan_schaduw.sqlite3"
            self.assertNotIn(b"do-not-copy",shadow_db.read_bytes())
            db=sqlite3.connect(shadow_db)
            try:
                self.assertEqual(db.execute("SELECT count(*) FROM shadow").fetchone()[0],1)
            finally:
                db.close()

    def test_broken_shadow_never_replaces_real_plan_or_suppresses_retry(self):
        fixture = _planner_fixture()
        old = fixture.candidate(self.q+112)
        context = fixture.context()
        for failure in ("busy_store","bad_output","missing","valid"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as d:
                path = Path(d)/"config.json"
                if failure == "busy_store":
                    path.with_name("plan_schaduw.sqlite3").write_bytes(b"broken")
                original = shadow.report
                def report(*args):
                    if failure == "bad_output":
                        return {"bad":float("nan")}
                    if failure == "missing":
                        raise ImportError("optional observer missing")
                    return original(*args)
                with patch.object(shadow,"report",side_effect=report),fixture.clock(self.q+120), \
                     patch.object(planner,"plan_context",return_value=context), \
                     patch.object(planner,"sleep"),patch.object(planner,"run",
                         side_effect=[planner.DryRunBusy(None),copy.deepcopy(old)]) as mocked:
                    actual = planner.published_plan(path)
                self.assertEqual(mocked.call_count,2)
                self.assertEqual(actual["activation_reason"],"candidate_accepted_after_429")
                self.assertEqual(actual["slots"],old["slots"])
                telemetry=actual["plan_shadow"]
                if failure == "valid":
                    self.assertEqual(telemetry["totals"]["http_429"],1)
                else:
                    self.assertEqual(telemetry["status"],"observation_unavailable")
                held,_ = planner.activate_plan(path.with_name("plan_actief.sqlite3"),None,context,self.q+125)
                self.assertNotIn("plan_shadow",held)
                self.assertEqual(held["plan_revision"],actual["plan_revision"])


def _planner_fixture():
    import test_planner
    return test_planner.ActivePlanTests()
