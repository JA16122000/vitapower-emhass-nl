import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from optional_read_window import defer_optional, replay


class OptionalReadWindow(unittest.TestCase):
    def test_only_recent_coherent_past_gaps(self):
        hits = [2, 12, 22, 32]
        self.assertTrue(defer_optional(41, hits, 10))
        self.assertFalse(defer_optional(41, hits[:3] + [42], 10))
        self.assertFalse(defer_optional(41, hits[:3] + [37], 10))
        self.assertFalse(defer_optional(36, hits, 10))
        self.assertFalse(defer_optional(241, hits, 10))

    def test_never_select_on_outcome_or_use_future_gaps(self):
        rows = [[t, None, False] for t in range(42) if t not in (1, 11, 21, 31)]
        for r in rows:
            if r[0] in (20, 40, 41):
                r[1] = r[0] + .1
        self.assertEqual(replay(rows, 10)["deferred"], 1)
        rows[-1][-1] = True
        self.assertEqual(replay(rows, 10, start=40.5),
                         dict(attempts=1, deferred=1, timeouts=1, timeout_overlap=1))
        self.assertEqual(replay(rows + [[51, 51.1, True]], 10, start=50)["deferred"], 0)
        with self.assertRaises(ValueError):
            replay(rows + [[39, 39.1, False]], 10)
