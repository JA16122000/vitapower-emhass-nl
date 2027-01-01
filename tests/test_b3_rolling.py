"""A late feedback update must use two recent, independent pairs."""
import unittest

import test_b2_peak_transition as transition


class RollingPairs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        transition.PeakTransition.setUpClass()
        cls.case = transition.PeakTransition()

    def setUp(self):
        self.case.start()

    def proof(self):
        return (self.case.f.tracker.attributes['proof'] or {}).get('transition')

    def test_delayed_ack_for_rise_uses_recent_pairs(self):
        c = self.case
        for t, grid in [(22, 1950), (23, 2120), (24, 2170)]:
            self.assertEqual(c.frame(t+.3, grid, 240, t+.1, t+.2, 21.9), -580)
        self.assertEqual(c.frame(25.3, 2160, 440, 25.1, 25.2, 24.8), -1830)
        self.assertTrue(c.permit(25.34, -1830))
        self.assertFalse(c.permit(25.34, -1870))
        self.assertEqual(c.case.desired(25.4), -1830)

    def test_delayed_ack_for_cut_can_precede_an_identical_renewal(self):
        c = self.case
        c.start(False)
        for t, grid in [(26, -900), (27, -985), (28, -970)]:
            self.assertEqual(c.frame(t+.15, grid, 1570, t, t+.1, 25.9), -1580)
        # First P1, then AC, finally the fresh confirmation.
        for t, ac in [(29.03, 28.1), (29.12, 29.1)]:
            self.assertEqual(c.frame(t, -991, 1570, 29, ac, 25.9), -1580)
        self.assertEqual(c.frame(29.15, -991, 1570, 29, 29.1, 28.8), -370)
        self.assertTrue(c.permit(29.18, -370))
        self.assertFalse(c.permit(29.18, 0))
        raw = c.f.s['sensor.raw_battery_power']
        raw.state, raw.last_reported = '1574', c.f.dt(29.204)
        self.assertFalse(c.permit(29.21, -370))

    def test_intermediate_lower_bound_is_retained_on_rollover(self):
        c = self.case
        for t, grid in [(22, 1950), (23, 2120), (24, 2170)]:
            self.assertEqual(c.frame(t+.3, grid, 240, t+.1, t+.2, 21.9), -580)
        # This telegram has no matching fresh AC receipt. It can tighten,
        # but cannot advance, either side of the evidence.
        self.assertEqual(c.frame(25.25, 1990, 240, 25.22, 24.2, 21.9), -580)
        self.assertEqual(c.frame(25.5, 2140, 445, 25.4, 25.35, 24.8), -1700)
        self.assertFalse(c.permit(25.52, -1830))

    def test_fresh_windows_cannot_bridge_missing_or_reversed_clocks(self):
        c = self.case
        for meter, ac in [(26.7, 26.8), (24.0, 25.1), (25.1, 24.0)]:
            with self.subTest(meter=meter, ac=ac):
                c.start()
                for t in [22, 23, 24]:
                    c.frame(t+.3, 2120, 240, t+.1, t+.2, 21.9)
                t = max(meter, ac) + .1
                self.assertEqual(c.frame(t, 2120, 440, meter, ac, t-.1), -580)
                self.assertFalse(c.permit(t+.02, -1830))

    def test_duplicate_publications_and_writer_checks_cannot_accumulate_pairs(self):
        c = self.case
        for n in range(9):
            t = 22 + n * .82
            for dt in (.20, .24, .28):
                self.assertEqual(c.frame(t+dt, 2120, 240, t, t+.1, 21.9), -580)
                self.assertLessEqual(len(self.proof()['pairs']), 4)
                self.assertFalse(c.permit(t+dt, -1830))
