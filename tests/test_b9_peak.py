"""Peak support during a *falling* request, with the normal physical writer.

Clocks are relative to one minute. A positive AC value means discharge.
Permissions and the response after a changed decision are synthetic.
"""
import unittest

import test_b8_limits


class FallingPeak(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_b8_limits.PeakLimits.setUpClass()
        cls.lab = test_b8_limits.PeakLimits()
        cls.case = cls.lab.case

    def start(self):
        self.lab.start(watts=2230, forecast=357)
        f = self.f = self.lab.f
        f.request.last_changed = f.tracker.last_changed = f.dt(29.63)
        f.ack.last_changed = f.dt(29.635)
        self.case.tr.last_changed = f.dt(33.35)
        self.feed(46.98, 357, 46.66, 2232, 46.962, 46.828)
        self.feed(47.70, -471, 47.67, 2232, 46.962, 46.828)

    def feed(self, t, grid, p1, ac_w, ac, ack, event=None):
        self.case.feed((t, grid, ac_w, p1, p1, p1, ac, ack), force_event=event)

    def cut(self, watts, sent, confirmed, seen, grid, p1, ac_w, ac, ack):
        f = self.f
        f.watts = -watts
        f.request.state = f.ack.state = str(-watts)
        f.request.last_changed, f.ack.last_changed = f.dt(sent), f.dt(confirmed)
        # During the template evaluation 'this' still describes the old request.
        self.feed(seen, grid, p1, ac_w, ac, ack, 'confirmed_setpoint')
        f.tracker.state, f.tracker.last_changed = str(-watts), f.dt(seen)

    def first_cut(self):
        self.cut(1400, 48.043, 48.049, 48.107, -471, 47.67, 2232, 46.962, 48.045)
        self.feed(50.097, -471, 47.67, 2229, 48.454321, 48.045)
        self.case.tr.state, self.case.tr.last_changed = '0', self.f.dt(50.098)

    def first_pair(self, grid=-1708):
        self.feed(50.544, grid, 50.539, 2229, 48.454321, 48.045)
        # A current notification can precede the normalised AC event by
        # milliseconds. The old AC reading cannot establish a pair.
        self.case.feed((51.097641, grid, 2229, 50.539, 50.539, 50.579922,
                        48.454321, 48.045), force_event='grid_current')
        for t, ack in [(51.104, 48.045), (51.112, 51.041)]:
            self.case.feed((t, grid, 2231, 50.539, 50.539, 50.579922, 50.6, ack))

    def second_pair(self, grid=-1669, p1=51.641, ac_w=1971, ac=51.346, ack=51.041):
        self.feed(52.119, grid, p1, ac_w, ac, ack)
        return self.case.desired(52.158)

    def permitted(self, watts=-250):
        f = self.f
        return f.f.permitted(f.hw, f.start + 52.158, 'Automatisch',
                             f.s.attr('sensor.vp_plan', 'solve_started_at'), watts, f.start + 52.19)

    def test_settled_request_still_tracks_a_real_partial_drop_immediately(self):
        self.start()
        self.assertEqual(self.case.desired(47.71), -1400)
        self.assertFalse(self.case.edges)

    def test_the_old_band_and_forecast_give_one_absolute_peak_request(self):
        self.start()
        self.first_cut()
        self.first_pair()
        self.assertEqual(self.case.desired(51.15), -1400)
        # 2230 + 45 - min(1708, 1669) - 357 = 249 W, rounded upward.
        # Using the new 1400 W command would count the first cut twice.
        self.assertEqual(self.second_pair(), -250)
        self.assertTrue(self.permitted())
        self.assertFalse(self.case.edges)
        self.assertEqual(self.case.desired(52.20), -250)

    def test_the_smaller_export_can_also_be_the_first_one(self):
        self.start()
        self.first_cut()
        self.first_pair(-1530)
        self.assertEqual(self.second_pair(), -390)
        self.assertTrue(self.permitted(-390))

    def test_late_second_drop_is_observed_from_its_own_two_pairs(self):
        self.start()
        self.first_cut()
        # Here all sensors keep reporting on time, but the remaining
        # appliance load does not disappear until five seconds later.
        self.feed(50.75, -471, 50.539, 2231, 50.60, 50.62)
        self.feed(51.25, -471, 50.539, 2231, 50.60, 51.041)
        self.assertEqual(self.second_pair(grid=-471, ac_w=2210), -1400)
        self.feed(53.20, -1708, 53.10, 2200, 53.05, 53)
        self.assertEqual(self.case.desired(53.21), -1400)
        self.feed(54.20, -1669, 54.10, 1971, 54.05, 54)
        self.assertEqual(self.case.desired(54.21), -250)

    def test_previous_cut_must_match_the_first_actual_house_demand(self):
        self.start()
        # At a 365 W forecast the prior plateau justifies 1390 W, not 1400 W.
        self.case.row['forecast_net_w'] = 365
        self.assertEqual(self.case.desired(47.71), -1390)
        self.first_cut()
        self.first_pair()
        self.assertEqual(self.second_pair(), -1400)

    def test_no_new_target_at_the_500_w_boundary(self):
        for grid, expected in [(-1427, -1400), (-1428, -490)]:
            with self.subTest(grid=grid):
                self.start()
                self.first_cut()
                self.first_pair()
                self.assertEqual(self.second_pair(grid=grid), expected)

    def test_no_unproven_previous_plateau(self):
        for fault in ('recent', 'restored', 'different', 'no_plateau'):
            with self.subTest(fault=fault):
                self.start()
                if fault == 'recent':
                    self.f.tracker.last_changed = self.f.dt(46)
                elif fault == 'restored':
                    self.f.tracker.attributes['restored'] = True
                elif fault == 'different':
                    self.case.tr.state = '2210'
                else:
                    self.case.tr.last_changed = self.f.dt(46)
                self.first_cut()
                self.first_pair()
                self.assertEqual(self.second_pair(), -1400)
                self.assertFalse(self.permitted())

    def test_two_independent_pairs_are_required_during_the_fall(self):
        for issue, overrides in [
            ('same_p1', dict(grid=-1708, p1=50.539)),
            ('same_ac', dict(ac_w=2231, ac=50.6)),
            ('older_ack', dict(ack=50.9)),
            ('older_ac', dict(ac_w=2231, ac=50.53)),
            ('older_p1', dict(p1=50.50)),
            ('small_change', dict(grid=-1374)),
            ('rebound', dict(grid=310)),
            ('single_spike', dict(grid=-471)),
            ('surplus', dict(grid=-2300)),
            ('above_old_band', dict(ac_w=2276)),
            ('already_settled', dict(ac_w=1420)),
        ]:
            with self.subTest(issue=issue):
                self.start()
                self.first_cut()
                self.first_pair()
                self.assertEqual(self.second_pair(**overrides), -1400)
                self.assertFalse(self.case.edges)

    def test_out_of_order_frame_cannot_backdate_an_independent_pair(self):
        self.start()
        self.first_cut()
        self.first_pair()
        # Delayed delivery of an older telegram must not replace the first
        # receipt at 50.539 by 50.10 to artificially lengthen the interval.
        self.feed(51.20, -1708, 50.10, 2231, 50.60, 51.041)
        self.feed(52.00, -1669, 51.24, 1971, 51.89, 51.35)
        self.assertEqual(self.case.desired(52.02), -1400)

    def test_queued_grid_event_does_not_bridge_missing_or_invalid_ac(self):
        for fault in ('missing', 'unavailable', 'other_unit', 'older', 'restored'):
            with self.subTest(fault=fault):
                self.start()
                self.first_cut()
                self.feed(50.544, -1708, 50.539, 2229, 48.454321, 48.045)
                f = self.f
                ac = f.s['sensor.vp_battery_power']
                if fault == 'missing':
                    del f.s['sensor.vp_battery_power']
                elif fault == 'unavailable':
                    ac.state = 'unavailable'
                elif fault == 'other_unit':
                    ac.attributes['unit_of_measurement'] = 'kW'
                elif fault == 'older':
                    ac.attributes['source_reported_ts'] = f.start + 47.8
                else:
                    ac.attributes['restored'] = True
                eid = 'sensor.vp_grid_current'
                event = dict(entity_id=eid, to_state=f.s[eid])
                self.assertIsNone(f.observe(f.hw, f.start + 51.097641, f.tracker, event=event))

    def test_mixed_telegram_or_a_returning_load_breaks_the_pair(self):
        for kind in ('stale_voltage', 'stale_power', 'load', 'ack_changed'):
            with self.subTest(kind=kind):
                self.start()
                self.first_cut()
                self.first_pair()
                if kind == 'load':
                    self.feed(51.55, 300, 51.41, 2225, 51.44, 51.10)
                elif kind == 'ack_changed':
                    self.f.ack.state = '-1300'
                    self.feed(51.55, -1708, 51.41, 2225, 51.44, 51.10)
                    self.f.ack.state = '-1400'
                else:
                    p = 50.539 if kind == 'stale_power' else 51.41
                    v = 50.539 if kind == 'stale_voltage' else 51.41
                    self.case.feed((51.55, -1708, 2225, p, v, 51.41, 51.44, 51.10))
                self.assertEqual(self.second_pair(ac=51.90, ack=51.65), -1400)

    def test_limits_and_installation_are_checked_again_before_writing(self):
        for fault in ('other_profile', 'unconfirmed', 'discharge', 'charge', 'helper', 'external'):
            with self.subTest(fault=fault):
                self.start()
                self.first_cut()
                self.first_pair()
                self.assertEqual(self.second_pair(), -250)
                f = self.f
                if fault == 'other_profile':
                    f.hw['installation_profile'] = 'fixed_4'
                elif fault == 'unconfirmed':
                    f.s[f.f.status_id].attributes['confirmed_profile'] = None
                elif fault == 'helper':
                    s = f.s['input_number.vp_discharge_limit_w']
                    s.state, s.last_changed = '2000', f.dt(52.17)
                elif fault == 'external':
                    self.lab.external('discharge', 2400).last_reported = f.dt(52.17)
                else:
                    self.lab.change(fault + '_limit', 3000, when=52.17)
                self.assertFalse(self.permitted())

    def test_only_automatic_zero_plan_peak_support_is_eligible(self):
        for fault in ('sale', 'NOM', 'Ontladen', 'Verkopen', 'Laden', 'planned', 'house', 'price',
                      'inactive', 'pause', 'owner', 'alarm', 'stale'):
            with self.subTest(fault=fault):
                self.start()
                self.first_cut()
                self.first_pair()
                f = self.f
                if fault == 'sale':
                    self.case.row['sale'] = {}
                elif fault in ('NOM', 'Ontladen', 'Verkopen', 'Laden'):
                    f.s['input_select.vp_mode'].state = fault
                elif fault == 'planned':
                    self.case.row['power_w'] = 1000
                elif fault == 'house':
                    self.case.row['power_w'] = -800
                elif fault == 'price':
                    f.s['input_select.vp_strategy'].state = 'Prijsbanden'
                elif fault == 'inactive':
                    f.s['binary_sensor.vp_huispiek'].state = 'off'
                elif fault == 'pause':
                    f.s['input_boolean.vp_control_paused'].state = 'on'
                elif fault == 'owner':
                    f.s['input_boolean.vp_remote_owned'].state = 'off'
                elif fault == 'alarm':
                    f.s[f.hw['battery_fault']].state = 'on'
                else:
                    f.tracker.last_reported = f.dt(48)
                self.assertNotEqual(self.second_pair(), -250)
                self.assertFalse(self.permitted())

    def test_a_newer_raw_reading_or_limit_can_cancel_the_pending_step(self):
        for channel, value in [('grid_power', 60), ('battery_power', 1420),
                               ('confirmed_setpoint', 0), ('discharge_limit', 120)]:
            with self.subTest(channel=channel):
                self.start()
                self.first_cut()
                self.first_pair()
                self.assertEqual(self.second_pair(), -250)
                self.assertTrue(self.permitted())
                if channel == 'discharge_limit':
                    self.lab.change(channel, value, when=52.17)
                else:
                    raw = self.f.s['sensor.raw_' + channel]
                    raw.state, raw.last_reported = str(value), self.f.dt(52.17)
                self.assertFalse(self.permitted())

    def test_lagged_p1_cannot_spend_the_falling_output_twice(self):
        self.start()
        self.first_cut()
        self.first_pair()
        self.assertEqual(self.second_pair(), -250)
        self.cut(250, 52.46, 52.47, 52.55, -1669, 51.641, 1971, 51.346, 52.465)
        # Demand returns to 780 W immediately after the second request.
        # P1 lags the physical response by 3 s. Even two new P1 receipts
        # at 57 and 58 still see the old ramp, showing -553 and -535 W.
        output = {53: 1510, 54: 1333, 55: 1315, 56: 900, 57: 500, 58: 250, 59: 250, 60: 250, 61: 250}
        for t, ac in output.items():
            grid = {53: -1669, 54: -1481, 55: -1180}[t] if t < 56 else 780 - output[t - 3]
            if t == 58:
                self.case.tr.state, self.case.tr.last_changed = '250', self.f.dt(58.05)
            self.feed(t + .15, grid, t + .05, ac, t, t - .1)
            self.assertEqual(self.case.desired(t + .18), -250, t)
        self.feed(62.15, 530, 62.05, 250, 62, 61.9)
        self.assertEqual(self.case.desired(62.18), -420)

    def test_final_stop_requires_a_stable_command_and_both_new_clocks(self):
        self.start()
        self.first_cut()
        self.first_pair()
        self.assertEqual(self.second_pair(), -250)
        self.cut(250, 52.46, 52.47, 52.55, -1669, 51.641, 1971, 51.346, 52.465)
        for t, grid, ac in [(53, -1669, 1525), (54, -1300, 1120), (55, -1080, 630),
                            (56, -553, 250), (57, -535, 250), (58, -120, 250), (59, -5, 250)]:
            if t == 56:
                self.case.tr.state, self.case.tr.last_changed = '250', self.f.dt(56.05)
            self.feed(t + .15, grid, t + .05, ac, t, t - .1)
            self.assertEqual(self.case.desired(t + .18), -250, t)
        self.feed(59.5, -5, 59.4, 250, 59, 59.3)
        self.assertEqual(self.case.desired(59.51), -250)
        self.feed(60.15, -5, 60.05, 250, 60, 59.9)
        self.assertEqual(self.case.desired(60.18), 0)


if __name__ == '__main__':
    unittest.main()
