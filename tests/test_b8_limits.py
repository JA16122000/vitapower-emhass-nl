"""Regressions for the AC limits consumed by the peak observer and physical writer.

Use the distributed hardware defaults, synthetic clocks and the real templates.
No connection to an inverter or running Home Assistant is needed.
"""
import runpy
import unittest

import yaml

import test_b6_peak
import test_control


class PeakLimits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = test_control.RELEASE
        cls.hardware = yaml.safe_load((root / 'vitapower/hardware.yaml').read_text(encoding='utf-8'))
        cls.profiles = runpy.run_path(str(root / 'custom_components/vitapower_setup/setup_files.py'))[
            'INSTALLATION_PROFILES']
        test_b6_peak.PeakEnd.setUpClass()
        cls.case = test_b6_peak.PeakEnd()

    def start(self, *, watts=1400, forecast=270, profile='fixed_8', charge=3680, discharge=3680):
        c = self.case
        f = self.f = c.fx
        f.hw = dict(f.f.hw, installation_profile=profile)
        c.setUp()
        f.s[f.f.status_id].attributes['confirmed_profile'] = profile
        f.s['sensor.vp_plan'].attributes['installation_profile'] = profile
        f.watts = -watts
        f.tracker.state = f.request.state = f.ack.state = str(-watts)
        f.request.attributes.update(min=-3680, max=3680)
        f.request.last_changed, f.ack.last_changed = f.dt(19.7), f.dt(19.9)
        c.tr.state, c.tr.last_changed = str(watts), f.dt(26.1)
        c.row.update(forecast_net_w=forecast)
        for direction, local, app in [('charge', charge, 3200), ('discharge', discharge, 3680)]:
            key = direction + '_ac_limit'
            # Remove the dummy external sensors supplied by the generic fixture.
            del f.s[f.hw[key]]
            f.hw[key] = self.hardware[key]
            f.s[f.hw[direction + '_limit']].state = '4113'
            f.s['input_number.vp_' + direction + '_limit_w'].state = str(local)
            setting = 'input_number.vp_app_' + direction + '_limit_w'
            f.f.add(setting, app, 'W')
            f.s[setting].last_changed = f.dt(-30)

    def external(self, direction, watts):
        f = self.f
        eid = 'sensor.independent_' + direction
        f.hw[direction + '_ac_limit'] = eid
        f.f.add(eid, watts, 'W')
        f.s[eid].last_changed = f.dt(-30)
        return f.s[eid]

    def frame(self, t, grid, ac):
        p = t + .05
        self.case.feed((t + .15, grid, ac, p, p, p, t, t - .1))
        return self.case.desired(t + .16)

    def change(self, key, watts, when=26.8):
        s = self.f.s[self.f.hw[key]]
        s.state, s.last_changed = str(watts), self.f.dt(when)

    def drift(self):
        for key in ('charge_limit', 'discharge_limit'):
            self.change(key, 4097)

    def permit(self):
        f = self.f
        return f.f.permitted(f.hw, f.start + 27.16, 'Automatisch',
                             f.s.attr('sensor.vp_plan', 'solve_started_at'), -280, f.start + 27.19)

    def test_profile_ceiling_matches_every_wizard_profile(self):
        ceiling = test_control.as_function(test_control.control_template().profile_ceiling)
        for name, (_, watts) in self.profiles.items():
            self.assertEqual(ceiling(name), watts, name)
        for name in ('monitor_only', 'fixed_5', '', None):
            self.assertIsNone(ceiling(name))

    def test_packaged_defaults_and_legacy_omissions_allow_nonbinding_drift(self):
        for omitted in (False, True):
            with self.subTest(omitted=omitted):
                self.start()
                for key in ('charge_ac_limit', 'discharge_ac_limit'):
                    self.assertIsNone(self.f.hw[key])
                    if omitted:
                        del self.f.hw[key]
                self.assertEqual(self.frame(26, -1167, 1381), -1400)
                self.drift()
                self.assertEqual(self.frame(27, -1190, 1395), -280)
                proof = self.f.tracker.attributes['proof']
                self.assertEqual(proof['peak_caps'], [3680, 3680])
                self.assertTrue(proof['trim_only'])
                self.assertTrue(self.permit())
                # With no new ACK for the reduction, keep the same absolute
                # request until the original 3.2 s has passed on both clocks.
                self.assertEqual(self.frame(28, -1190, 1402), -280)
                self.assertEqual(self.frame(29.1, -1197, 1402), -280)
                self.assertFalse(self.case.edges)
                self.assertEqual(self.frame(29.4, -1197, 1402), 0)

    def test_each_optional_sensor_only_constrains_its_own_direction(self):
        for direction, expected in [('charge', [2200, 3680]), ('discharge', [3680, 2200])]:
            with self.subTest(direction=direction):
                self.start(charge=3200)
                self.external(direction, 2200)
                self.change(direction + '_limit', 2700, when=-30)
                self.frame(26, -1167, 1381)
                self.change(direction + '_limit', 2600)
                self.assertEqual(self.frame(27, -1190, 1395), -280)
                self.assertEqual(self.f.tracker.attributes['proof']['peak_caps'], expected)
                self.assertTrue(self.permit())

    def test_external_limit_cannot_raise_the_installation_profile(self):
        self.start(profile='fixed_4')
        self.external('discharge', 3680)
        for key in ('charge_limit', 'discharge_limit'):
            self.change(key, 2200, when=-30)
        self.frame(26, -1167, 1381)
        self.change('discharge_limit', 2100)
        self.assertEqual(self.frame(27, -1190, 1395), -280)
        self.assertEqual(self.f.tracker.attributes['proof']['peak_caps'], [2000, 2000])
        self.assertTrue(self.permit())

    def test_both_sides_of_rating_change_must_clear_the_ceiling(self):
        for key in ('charge_limit', 'discharge_limit'):
            for before, after in [(3600, 4097), (4113, 3600), (3600, 3500)]:
                with self.subTest(key=key, before=before, after=after):
                    self.start()
                    self.change(key, before, when=-30)
                    self.frame(26, -1167, 1381)
                    self.change(key, after)
                    self.assertEqual(self.frame(27, -1190, 1395), -1400)
                    self.assertFalse(self.permit())

    def test_configured_limit_is_mandatory_until_the_last_permit_check(self):
        for direction in ('charge', 'discharge'):
            for fault in ('missing', 'unavailable', 'unit', 'restored', 'stale', 'future', 'negative', 'high'):
                with self.subTest(direction=direction, fault=fault):
                    self.start()
                    s = self.external(direction, 3150)
                    self.frame(26, -1167, 1381)
                    self.drift()
                    self.assertEqual(self.frame(27, -1190, 1395), -280)
                    self.assertTrue(self.permit())
                    if fault == 'missing':
                        del self.f.s[self.f.hw[direction + '_ac_limit']]
                    elif fault == 'unit':
                        s.attributes['unit_of_measurement'] = 'kW'
                    elif fault == 'restored':
                        s.attributes['restored'] = True
                    elif fault in ('stale', 'future'):
                        s.last_reported = self.f.dt(11 if fault == 'stale' else 28)
                    else:
                        s.state = {'negative': '-1', 'high': '50001'}.get(fault, fault)
                    self.assertFalse(self.permit())
                    self.assertIsNone(self.case.desired(27.2))

    def test_same_numeric_value_from_a_different_source_cannot_reuse_the_proof(self):
        self.start()
        self.frame(26, -1167, 1381)
        self.drift()
        self.assertEqual(self.frame(27, -1190, 1395), -280)
        self.assertTrue(self.permit())
        s = self.external('discharge', 3680)
        s.last_reported = self.f.dt(27.17)
        self.assertFalse(self.permit())
        self.assertEqual(self.case.desired(27.2), -1400)

    def test_zero_ceiling_is_not_an_omitted_sensor(self):
        self.start()
        self.external('discharge', 0)
        self.frame(26, -1167, 1381)
        self.drift()
        self.assertEqual(self.frame(27, -1190, 1395), 0)
        self.assertFalse(self.permit())
        self.assertFalse(self.case.edges)

    def test_lower_physical_limits_are_enforced_after_the_decision(self):
        for key in ('discharge_limit', 'discharge_ac_limit'):
            with self.subTest(key=key):
                self.start()
                if key == 'discharge_ac_limit':
                    self.external('discharge', 3150)
                self.frame(26, -1167, 1381)
                self.drift()
                self.assertEqual(self.frame(27, -1190, 1395), -280)
                self.change(key, 120, when=27.17)
                self.assertFalse(self.permit())
                value = self.case.desired(27.2)
                self.assertTrue(value is None or -120 <= value <= 0)

    def test_partial_drop_still_follows_remaining_demand(self):
        self.start(watts=1600, forecast=346)
        self.frame(26, 432, 1589)
        self.drift()
        self.assertEqual(self.frame(27, -191, 1599), -1600)
        self.assertEqual(self.frame(28, -1014, 1599), -1600)
        self.assertEqual(self.frame(29.5, -1017, 1598), -230)
        self.assertFalse(self.case.edges)


if __name__ == '__main__':
    unittest.main()
