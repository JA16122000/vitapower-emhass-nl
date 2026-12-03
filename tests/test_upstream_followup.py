"""Toets vervolgstarts met een gesimuleerde GitHub-API en klok."""
from datetime import datetime, timezone
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import Mock


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("upstream_followup", ROOT / "tools/upstream_followup.py")
followup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(followup)


class FollowupTests(unittest.TestCase):
    def setUp(self):
        self.run = {
            "id": 10, "head_branch": "main", "path": followup.WORKFLOW,
            "event": "workflow_dispatch", "created_at": "2026-12-03T22:00:00Z",
            "status": "in_progress",
        }
        self.workflow = {"state": "active"}
        self.runs = [self.run]
        self.posts = []
        self.sleep = Mock()
        self.now = datetime(2026, 12, 3, 22, 1, tzinfo=timezone.utc)

    def api(self, method, endpoint, payload=None):
        if method == "POST":
            self.posts.append((endpoint, payload))
            return None
        return {
            "actions/runs/10": self.run,
            "actions/workflows/upstream.yml": self.workflow,
            "actions/workflows/upstream.yml/runs?branch=main&per_page=100": {"workflow_runs": self.runs},
        }[endpoint]

    def schedule(self):
        followup.schedule_next(followup.REPOSITORY, 10, self.api, self.sleep, self.now)

    def test_followup_waits_until_five_minutes_and_uses_current_main(self):
        self.schedule()
        self.sleep.assert_called_once_with(240)
        self.assertEqual(self.posts, [("actions/workflows/upstream.yml/dispatches", {"ref": "main"})])

    def test_long_check_can_continue_immediately_even_after_failure(self):
        self.run.update(status="completed", conclusion="failure")
        self.now = datetime(2026, 12, 3, 22, 7, tzinfo=timezone.utc)
        self.schedule()
        self.sleep.assert_called_once_with(0)
        self.assertEqual(len(self.posts), 1)

    def test_queued_or_running_main_check_takes_over(self):
        for status in ("queued", "pending", "waiting", "in_progress"):
            with self.subTest(status=status):
                self.runs = [self.run, dict(self.run, id=11, status=status)]
                self.schedule()
                self.assertEqual(self.posts, [])

    def test_completed_and_other_branch_runs_do_not_block_followup(self):
        self.runs += [dict(self.run, id=9, status="completed"), dict(self.run, id=11, head_branch="feature")]
        self.schedule()
        self.assertEqual(len(self.posts), 1)

    def test_disabling_workflow_stops_the_chain(self):
        self.workflow["state"] = "disabled_manually"
        self.schedule()
        self.assertEqual(self.posts, [])

    def test_other_repository_branch_workflow_or_event_cannot_start_chain(self):
        with self.assertRaises(ValueError):
            followup.schedule_next("someone/fork", 10, self.api, self.sleep, self.now)
        for key, value in (("head_branch", "feature"), ("path", "other.yml"), ("event", "pull_request")):
            with self.subTest(key=key):
                original = self.run[key]
                self.run[key] = value
                with self.assertRaises(ValueError):
                    self.schedule()
                self.run[key] = original
        self.sleep.assert_not_called()
        self.assertEqual(self.posts, [])


if __name__ == "__main__":
    unittest.main()
