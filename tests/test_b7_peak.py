"""Closed-loop checks for the optional first reduction of zero-plan peak support.

All clocks and values are synthetic. Run the package's observer, full physical
decision and permit check, without communicating with a device.
"""
import unittest

import test_b6_peak


class PeakReduction(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_b6_peak.PeakEnd.setUpClass()
        cls.case = test_b6_peak.PeakEnd()

    def setUp(self):
        c = self.case
        c.setUp()
        f = self.f = c.fx
        f.watts = -1400
        f.tracker.state = f.request.state = f.ack.state = '-1400'
        f.request.last_changed, f.ack.last_changed = f.dt(19.7), f.dt(19.9)
        c.tr.state, c.tr.last_changed = '1400', f.dt(26.1)
        c.row.update(forecast_net_w=270)
        for direction in ('charge', 'discharge'):
            f.s[f.hw[direction + '_limit']].state = '4113'
            f.s[f.hw[direction + '_ac_limit']].state = '3680'

    def frame(self, t, grid, ac, p1, battery, ack):
        self.case.feed((t, grid, ac, p1, p1, p1, battery, ack))
        return self.case.desired(t + .01)

    def first(self):
        self.assertEqual(self.frame(26.11, -1160, 1381, 26.05, 26, 25.9), -1400)

    def second(self):
        return self.frame(27.15, -1190, 1395, 27.05, 27, 26.9)

    def reduction(self):
        self.first()
        value = self.second()
        # A positive residual must remain. Even attributing the whole export
        # to the battery leaves 1400 - 1190 W before the 10 W rounding.
        self.assertLessEqual(value, -210)
        self.assertGreater(value, -500)
        self.assertEqual(value % 10, 0)
        return value

    def test_act_before_plateau_only_towards_smaller_discharge(self):
        value = self.reduction()
        self.assertEqual(self.case.desired(27.17), value)
        # With the old request still visible, a re-read of this frame must
        # neither subtract the export again nor manufacture a plateau.
        self.assertEqual(self.second(), value)

    def test_non_binding_bms_change_does_not_break_reduction(self):
        reference = self.reduction()
        self.setUp()
        self.first()
        for key in ('charge_limit', 'discharge_limit'):
            rating = self.f.s[self.f.hw[key]]
            rating.state, rating.last_changed = '4097', self.f.dt(26.8)
        self.assertEqual(self.second(), reference)

    def test_neither_ack_nor_one_busy_source_proves_two_measurements(self):
        for p1, ac, ack in [(26.05, 26, 26.9), (26.05, 27, 26.9),
                            (27.05, 26, 26.9), (26.35, 26.3, 26.25)]:
            with self.subTest(p1=p1, ac=ac):
                self.setUp()
                self.first()
                self.assertEqual(self.frame(max(ac, p1, ack)+.1, -1160, 1381, p1, ac, ack), -1400)
                self.assertFalse(self.case.edges)

    def test_one_spike_or_small_export_is_insufficient(self):
        for first, second in [(-1160, 220), (155, -1190), (-4, -3),
                              (-1160, -5), (-1160, -1550)]:
            with self.subTest(first=first, second=second):
                self.setUp()
                self.frame(26.11, first, 1381, 26.05, 26, 25.9)
                self.assertEqual(self.frame(27.15, second, 1395, 27.05, 27, 26.9), -1400)
                self.assertFalse(self.case.edges)

    def test_no_shortcut_after_changed_context(self):
        for fault in ('plan', 'manual', 'sale', 'alarm', 'pause', 'restored', 'owner', 'peak_disabled'):
            with self.subTest(fault=fault):
                self.setUp()
                self.first()
                f = self.f
                if fault == 'plan':
                    self.case.row['power_w'] = 1000
                elif fault == 'manual':
                    f.s['input_select.vp_mode'].state = 'Ontladen'
                elif fault == 'sale':
                    self.case.row['sale'] = {}
                elif fault == 'alarm':
                    f.s[f.hw['battery_fault']].state = 'on'
                elif fault == 'pause':
                    f.s['input_boolean.vp_control_paused'].state = 'on'
                elif fault == 'restored':
                    f.tracker.attributes['restored'] = True
                elif fault == 'owner':
                    f.s['input_boolean.vp_remote_owned'].state = 'off'
                elif fault == 'peak_disabled':
                    f.op['peak_allowed'] = False
                self.second()
                self.assertFalse(self.case.edges)

    def test_real_ceiling_always_wins(self):
        for key in ('discharge_limit', 'discharge_ac_limit'):
            with self.subTest(key=key):
                self.setUp()
                self.first()
                cap = self.f.s[self.f.hw[key]]
                cap.state, cap.last_changed = '120', self.f.dt(26.8)
                value = self.second()
                self.assertFalse(self.case.edges)
                self.assertTrue(value is None or -120 <= value <= 0)

    def test_returning_load_vetoes_an_already_calculated_reduction(self):
        value = self.reduction()
        f = self.f
        args = (f.hw, f.start+27.16, 'Automatisch', f.s.attr('sensor.vp_plan', 'solve_started_at'), value)
        self.assertTrue(f.f.permitted(*args, f.start+27.17))
        self.frame(27.41, 530, 1401, 27.35, 27.3, 27.2)
        self.assertFalse(f.f.permitted(*args, f.start+27.43))

    def test_do_not_double_subtract_old_export_after_the_step(self):
        value = self.reduction()
        f = self.f
        f.request.state, f.request.last_changed = str(value), f.dt(27.2)
        self.assertEqual(self.frame(27.45, -1190, 1399, 27.38, 27.34, 27.32), value)
        self.assertIsNone(f.tracker.attributes['proof'])
        f.ack.state, f.ack.last_changed = str(value), f.dt(27.5)
        f.tracker.state = str(value)
        # P1 still reflects the original high output, even while AC falls.
        for t, measured in [(28, 1390), (29, 825)]:
            self.assertEqual(self.frame(t+.1, -1190, measured, t+.02, t, t+.05), value)
        self.case.tr.state, self.case.tr.last_changed = str(-value), f.dt(30.05)
        for t in (30, 31):
            self.assertEqual(self.frame(t+.1, -1190, -value, t+.02, t, t+.05), value)
        # Require the existing 3.2 s with a fresh P1/AC pair. A modest
        # residual import below the forecast is now sufficient to stop.
        self.assertEqual(self.frame(32.1, 15, -value, 32.02, 32, 32.05), value)
        self.assertEqual(self.frame(33.1, 15, -value, 33.02, 33, 33.05), value)
        self.assertEqual(self.frame(34.1, 15, -value, 34.02, 34, 34.05), 0)

    def test_retained_pre_cut_ac_never_spends_the_export_twice(self):
        for ack in (-1400, -290):
            for ac_at in (26.95, 27.2, 27.3, 27.41):
                with self.subTest(ack=ack, ac=ac_at):
                    self.setUp()
                    value = self.reduction()
                    self.assertEqual(value, -290)
                    f = self.f
                    f.request.state, f.request.last_changed = str(value), f.dt(27.2)
                    f.ack.state = str(ack)
                    if ack == value:
                        f.ack.last_changed = f.dt(27.23)
                    self.assertEqual(self.frame(27.48, -1190, 1395, 27.4, ac_at, 27.43), value)

    def test_new_raw_grid_can_only_veto_not_create_a_cut(self):
        for grid, ok in [(-1195, True), (-1186, True), (-1196, False), (0, False)]:
            with self.subTest(grid=grid):
                self.setUp()
                value = self.reduction()
                raw = self.f.s['sensor.raw_grid_power']
                raw.state = str(grid)
                self.assertEqual(self.case.desired(27.17), -1400)
                raw.last_reported = self.f.dt(27.16)
                self.assertEqual(self.case.desired(27.18), value if ok else -1400)
        self.setUp()
        self.first()
        raw = self.f.s['sensor.raw_grid_power']
        raw.state, raw.last_reported = '-1164', self.f.dt(26.12)
        self.assertEqual(self.case.desired(26.13), -1400)

    def test_noise_cannot_cross_a_physical_threshold_or_the_rounding_bound(self):
        self.frame(26.11, -1165, 1381, 26.05, 26, 25.9)
        self.assertEqual(self.frame(27.15, -1165, 1395, 27.05, 27, 26.9), -280)
        raw = self.f.s['sensor.raw_grid_power']
        raw.state, raw.last_reported = '-1164', self.f.dt(27.16)
        self.assertEqual(self.case.desired(27.18), -1400)
        self.setUp()
        self.frame(26.11, -1075, 1381, 26.05, 26, 25.9)
        self.assertEqual(self.frame(27.15, -1075, 1395, 27.05, 27, 26.9), -370)
        raw = self.f.s['sensor.raw_grid_power']
        raw.state, raw.last_reported = '-1074', self.f.dt(27.16)
        self.assertEqual(self.case.desired(27.18), -1400)

    def test_drift_preserves_only_nonbinding_caps_and_stable_stop(self):
        for key, limit, expected in [('charge_limit', 4097, -290), ('discharge_limit', 4097, -290),
                                     ('discharge_limit', 2800, -1400), ('discharge_ac_limit', 3320, -1400)]:
            with self.subTest(limit=limit, key=key):
                self.setUp()
                self.first()
                cap = self.f.s[self.f.hw[key]]
                cap.state, cap.last_changed = str(limit), self.f.dt(26.8)
                self.assertEqual(self.second(), expected)
                if expected == -290:
                    self.frame(28.15, -1190, 1395, 28.05, 28, 27.9)
                    self.assertEqual(self.frame(29.5, -1190, 1395, 29.4, 29.3, 29.2), 0)
                    self.assertEqual(self.case.edges, [29.5])

    def test_smaller_peak_and_repeated_export_cannot_chain_steps(self):
        c, f = self.case, self.f
        c.row['forecast_net_w'] = 345
        f.tracker.state = f.request.state = f.ack.state = '-830'
        c.tr.state = '830'
        self.assertEqual(self.frame(26.11, -554, 832, 26.05, 26, 25.9), -830)
        self.assertEqual(self.frame(27.15, -550, 829, 27.05, 27, 26.9), -330)
        f.tracker.state = f.request.state = f.ack.state = '-330'
        f.request.last_changed, f.ack.last_changed = f.dt(27.2), f.dt(27.6)
        c.tr.state, c.tr.last_changed = '330', f.dt(31.1)
        for t in [31, 32, 33]:
            self.assertEqual(self.frame(t+.15, -230, 330, t+.05, t, t+.1), -330)
        self.assertEqual(self.frame(34.5, -230, 330, 34.4, 34.3, 34.2), 0)


if __name__ == '__main__':
    unittest.main()
