"""Offline checks for independent command and power clocks during a peak."""

import unittest

import test_b2_peak_transition


class RampReadback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_b2_peak_transition.PeakTransition.setUpClass()
        cls.fx = test_b2_peak_transition.PeakTransition()

    def begin(self, *, idle=-18, first=125, ack=21.2):
        f = self.fx
        f.start()
        # 580 W was already acknowledged at 19.9. Standby is evidence only.
        if idle is not None:
            self.assertEqual(f.frame(20.6, 2080, idle, 20.3, 20.45, 20.1), -580)
        self.assertEqual(f.frame(21.4, 1980, first, 21.1, 21.3, ack), -580)
        self.assertFalse(f.permit(21.42, -1550))

    def finish(self, *, power=435, meter=22.1, ac=22.25, ack=21.2, grid=1845):
        return self.fx.frame(22.4, grid, power, meter, ac, ack)

    def test_readback_between_first_telegram_and_first_physical_response(self):
        self.begin()
        # Neither the pending watts nor any AC measurement is added to grid.
        self.assertEqual(self.finish(), -1550)
        self.assertTrue(self.fx.permit(22.42, -1550))
        self.assertFalse(self.fx.permit(22.42, -2130))
        self.assertFalse(self.fx.case.edges)

    def test_delayed_publication_of_an_earlier_readback(self):
        self.begin(ack=20.1)
        self.assertEqual(self.finish(), -1550)
        self.assertTrue(self.fx.permit(22.42, -1550))

    def test_no_idle_or_no_real_ramp(self):
        for idle, first, second in ((None, 125, 435), (-46, 125, 435),
                                    (-18, 0, 435), (-18, -15, 435), (-18, 40, 435),
                                    (-18, 125, 125), (-18, 125, 115),
                                    (-18, 125, 0), (-18, 125, -18), (-18, 125, 626)):
            with self.subTest(idle=idle, first=first, second=second):
                self.begin(idle=idle, first=first)
                self.assertEqual(self.finish(power=second), -580)
                self.assertFalse(self.fx.permit(22.42, -1550))

    def test_old_readback_or_missing_independent_sample(self):
        for ack in (20.1, 21.05, 21.1, 21.3):
            with self.subTest(ack=ack):
                self.begin(ack=ack)
                self.assertEqual(self.finish(ack=ack), -580)
        for change in ({'meter': 21.1}, {'meter': 21.7}, {'ac': 21.3},
                       {'ac': 21.15}, {'ack': 21.15}, {'grid': 1369}):
            with self.subTest(change=change):
                self.begin()
                self.assertEqual(self.finish(**change), -580)
                self.assertFalse(self.fx.permit(22.42, -1550))

    def test_no_reversal_then_reuse(self):
        for intermediate in (100, 0, -16):
            with self.subTest(watts=intermediate):
                self.begin()
                self.assertEqual(self.fx.frame(21.85, 1890, intermediate, 21.7, 21.8, 21.2), -580)
                self.assertEqual(self.finish(), -580)

    def test_replan_or_stale_idle_cannot_qualify(self):
        self.begin()
        self.fx.replan(21.5)
        self.assertEqual(self.finish(), -580)
        self.begin()
        self.assertEqual(self.fx.frame(23.2, 1845, 435, 23, 23.1, 21.2), -580)

    def test_new_raw_values_or_lost_authority_veto_before_write(self):
        for source, value in (('sensor.raw_grid_power', 100), ('sensor.raw_battery_power', -1),
                              ('sensor.raw_confirmed_setpoint', 0),
                              ('input_boolean.vp_remote_owned', 'off'),
                              ('input_boolean.vp_control_paused', 'on')):
            with self.subTest(source=source):
                self.begin()
                self.assertEqual(self.finish(), -1550)
                st = self.fx.f.s[source]
                st.state, st.last_reported = str(value), self.fx.f.dt(22.43)
                self.assertFalse(self.fx.permit(22.45, -1550))
