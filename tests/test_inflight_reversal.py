"""A pending increase and a sudden load drop can overlap.

Compare two synthetic targets only until the ordinary controller would next
intervene. Both paths see the same delayed drop and request the same reduction.
There is no equipment connection, feedback replay or inferred saving here.
"""
import itertools
import unittest

from run_inflight_shadow import shadow_advice
from test_inflight_shadow import example


def scenario(target, drop_s, response_s, detection_s, slew):
    """Illustrative 50 ms model. Power in W, energy returned in Wh."""
    dt = .05
    actual, initial, pending, high = 370, 300, 600, 1650
    imported = exported = peak_export = 0
    for tick in range(240):
        t = tick * dt
        load = high if drop_s is None or t < drop_s else initial
        wanted = pending if t < response_s else target
        if drop_s is not None and t >= drop_s + detection_s + response_s:
            wanted = initial
        actual += max(-slew*dt, min(slew*dt, wanted - actual))
        grid = load - actual
        imported += dt * max(0, grid) / 3600
        exported += dt * max(0, -grid) / 3600
        peak_export = max(peak_export, -grid)
    return imported, exported, peak_export


class InflightReversal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.propose = staticmethod(shadow_advice())

    def test_sustained_versus_unseen_drop(self):
        frame = example()
        early = -self.propose(**frame)["candidate_w"]
        normal = -frame["normal_w"]
        self.assertGreater(early, normal)
        risks = 0
        for delay, detection, slew in itertools.product((1, 2.5, 4), (.5, 1.5, 3.2), (200, 500, 900)):
            args = (delay, detection, slew)
            held, advanced = [scenario(w, None, *args) for w in (normal, early)]
            self.assertLess(advanced[0], held[0])
            self.assertEqual(advanced[1], 0)
            for when in (0, .25, 1, 3, 7):
                held, advanced = [scenario(w, when, *args) for w in (normal, early)]
                if advanced[1] > held[1] + .00001:
                    risks += 1
                self.assertLessEqual(advanced[2] - held[2], early - normal)
        # A pair of valid readings cannot rule out a load turning off later.
        # This is why a non-null result must remain a shadow recommendation.
        self.assertGreater(risks, 0)

    def test_drop_visible_before_decision_vetoes_the_increase(self):
        for grid in (-500, 0, 100, 550):
            frame = example()
            frame["grid_w"] = grid
            self.assertIsNone(self.propose(**frame))
