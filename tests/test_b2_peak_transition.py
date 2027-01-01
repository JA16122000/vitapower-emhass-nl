"""Zero-plan support in the normal observer, actor and last writer gate.

The numbers describe synthetic appliances, not a physical response model.
"""
import unittest

import test_b8_limits


class PeakTransition(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_b8_limits.PeakLimits.setUpClass()
        cls.lab = test_b8_limits.PeakLimits()
        cls.case = cls.lab.case

    def start(self, rise=True):
        self.lab.start(watts=580 if rise else 1580, forecast=290)
        self.f = f = self.lab.f
        self.plan = f.s['sensor.vp_plan'].attributes
        self.case.tr.state = '0' if rise else '1580'
        self.case.tr.last_changed = f.dt(19 if rise else 26.08)

    def frame(self, t, grid, watts, meter, ac, ack):
        self.case.feed((t, grid, watts, meter, meter, meter, ac, ack))
        return self.case.desired(t + .01)

    def permit(self, t, target):
        return self.f.f.permitted(self.f.hw, self.f.start + t, 'Automatisch',
                                  self.plan['solve_started_at'], target, self.f.start + t + .02)

    def replan(self, t):
        self.plan.update(solve_started_at=self.f.dt(t).isoformat(),
                         generated_at=self.f.dt(t + .25).isoformat())

    def first(self):
        self.assertEqual(self.frame(22.3, 2170, 240, 22.1, 22.2, 21.9), -580)

    def second(self):
        return self.frame(23.4, 2140, 445, 23.1, 23.3, 23.05)

    def test_absolute_import_bound_even_before_first_request_is_delivered(self):
        for replan in (False, True):
            with self.subTest(replan=replan):
                self.start()
                if replan:
                    self.replan(20.5)
                self.first()
                self.assertEqual(self.second(), -1850)
                self.assertTrue(self.permit(23.42, -1850))
                # Neither command nor delayed AC samples may inflate this bound.
                self.assertFalse(self.permit(23.42, -2430))
                self.assertFalse(self.permit(23.42, -2290))
                self.assertFalse(self.case.edges)
                self.assertEqual(self.case.desired(23.7), -1850)

    def test_replan_barrier_requires_a_new_pair_and_ack(self):
        self.start()
        self.first()
        self.replan(22.35)
        self.assertEqual(self.second(), -580)
        self.assertFalse(self.permit(23.42, -1850))
        self.assertEqual(self.frame(24.4, 2150, 450, 24.1, 24.3, 24.0), -1850)

    def test_queued_request_sees_latest_raw_load(self):
        self.start()
        self.first()
        self.assertEqual(self.second(), -1850)
        raw = self.f.s['sensor.raw_grid_power']
        raw.state, raw.last_reported = '100', self.f.dt(23.42)
        self.assertFalse(self.permit(23.43, -1850))
        self.assertEqual(self.case.desired(23.47), -580)

    def test_partial_fall_with_separate_sensor_publications(self):
        self.start(False)
        self.assertEqual(self.frame(26.13, -940, 1550, 26.05, 26.08, 25.9), -1580)
        # A partial frame between two real pairs is not a decision.
        self.assertEqual(self.frame(27.48, -1010, 1550, 27.4, 26.08, 27.25), -1580)
        self.assertFalse(self.permit(27.5, -400))
        self.lab.drift()
        # 1580 + 45 - min(940, 1010) - 290, rounded up to the next 10 W.
        self.assertEqual(self.frame(27.55, -1010, 1574, 27.4, 27.35, 27.25), -400)
        self.assertTrue(self.permit(27.58, -400))
        self.assertFalse(self.permit(27.58, 0))
        self.assertFalse(self.case.edges)
        self.assertEqual(self.frame(27.82, 120, 1574, 27.7, 27.35, 27.25), -1580)

    def test_a_new_request_cannot_spend_the_same_export_twice(self):
        self.start(False)
        self.frame(26.13, -940, 1550, 26.05, 26.08, 25.9)
        self.assertEqual(self.frame(27.2, -1010, 1574, 27.05, 27.1, 26.8), -400)
        self.f.request.state = self.f.ack.state = '-400'
        self.f.request.last_changed, self.f.ack.last_changed = self.f.dt(27.3), self.f.dt(27.55)
        for t, ac in [(28, 1570), (29, 1010), (30, 410), (31, 395)]:
            self.assertEqual(self.frame(t+.1, -1010, ac, t, t+.05, t-.1), -400)
            self.f.tracker.state = '-400'

    def test_no_second_pair_from_one_clock_or_an_old_confirmation(self):
        for meter, ac, ack in [(22.1, 23, 23.1), (23, 22.2, 23.1), (23, 23.1, 21.9),
                               (22.7, 22.8, 22.6), (22, 23, 23.1), (23.1, 22.05, 23.1),
                               (25.1, 25.2, 25)]:
            with self.subTest(meter=meter, ac=ac, ack=ack):
                self.start()
                self.first()
                t = max(meter, ac, ack) + .1
                self.assertEqual(self.frame(t, 2140, 440, meter, ac, ack), -580)
                self.assertFalse(self.permit(t+.01, -1850))

    def test_demand_must_persist_and_cannot_be_a_charge_or_overshoot(self):
        for grid, watts in [(600, 440), (-40, 450), (1369, 420), (2140, -800), (2140, 700)]:
            with self.subTest(grid=grid, ac=watts):
                self.start()
                self.first()
                self.frame(23.4, grid, watts, 23.1, 23.3, 23.05)
                self.assertFalse(self.permit(23.42, -1850))

    def test_writer_rechecks_all_guards(self):
        for reason in ('cap', 'rated', 'fault', 'pause', 'sale', 'policy', 'plan', 'forecast',
                       'peak', 'expired', 'disabled', 'ownership', 'restored', 'manual'):
            with self.subTest(reason=reason):
                self.start()
                self.first()
                self.assertEqual(self.second(), -1850)
                f = self.f
                if reason == 'cap':
                    f.s['input_number.vp_discharge_limit_w'].state = '1000'
                elif reason == 'rated':
                    self.lab.change('discharge_limit', 4097, 23.41)
                elif reason == 'fault':
                    f.s[f.hw['battery_fault']].state = 'on'
                elif reason == 'pause':
                    f.s['input_boolean.vp_control_paused'].state = 'on'
                elif reason == 'sale':
                    self.case.row['sale'] = {}
                elif reason == 'policy':
                    f.s['input_select.vp_netverkoop'].state = 'Aan'
                elif reason == 'plan':
                    self.case.row['power_w'] = 1000
                elif reason == 'forecast':
                    self.case.row['forecast_net_w'] = 291
                elif reason == 'peak':
                    f.s['binary_sensor.vp_huispiek'].state = 'off'
                elif reason == 'expired':
                    self.plan['valid_until'] = f.dt(23.41).isoformat()
                elif reason == 'disabled':
                    f.op['peak_allowed'] = False
                elif reason == 'ownership':
                    f.s['input_boolean.vp_remote_owned'].state = 'off'
                elif reason == 'restored':
                    f.tracker.attributes['restored'] = True
                elif reason == 'manual':
                    f.s['input_select.vp_mode'].state = 'Ontladen'
                self.assertFalse(self.permit(23.43, -1850))
