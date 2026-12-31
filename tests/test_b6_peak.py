"""Replay two automatic zero-plan peaks. Times are relative to one local minute.

Clock values come from Recorder, not a firmware clock. The test uses synthetic
permissions and limits. The replay stops at the first changed request.
"""
import ast
import unittest

from test_control import control_environment
import test_feedback_continuity
import test_p1_recovery

# observer publication, grid, AC, W / V / A / AC / ACK source report stamps
B = [
    (44.425092, 1143, 592, 43.479791, 43.481137, 43.502781, 43.877814, 43.565393),
    (45.427952, 1059, 592, 44.526356, 44.526912, 44.527384, 43.877814, 43.565393),
    (45.437547, 1059, 592, 44.526356, 44.526912, 44.527384, 44.727970, 43.565393),
    (45.495378, 887, 592, 45.480966, 45.482230, 45.482355, 44.727970, 43.565393),
    (46.425380, 887, 592, 45.480966, 45.482230, 45.548064, 44.727970, 43.565393),
    (46.430746, 887, 600, 45.480966, 45.482230, 45.548064, 45.632799, 43.565393),
    (46.476866, -411, 600, 46.465667, 46.466635, 46.466735, 45.632799, 43.565393),
    (47.425368, -411, 600, 46.465667, 46.466635, 46.532122, 45.632799, 43.565393),
    (47.430705, -411, 600, 46.465667, 46.466635, 46.532122, 46.561216, 43.565393),
    (47.436810, -411, 600, 46.465667, 46.466635, 46.532122, 46.561216, 46.946714),
    (48.431869, -409, 600, 47.455277, 47.455479, 47.456071, 46.561216, 46.946714),
    (48.442276, -409, 600, 47.455277, 47.455479, 47.456071, 47.458480, 46.946714),
    (49.432128, -409, 600, 48.474486, 48.474647, 48.474777, 47.458480, 46.946714),
    (49.437831, -409, 600, 48.474486, 48.474647, 48.474777, 49.263645, 46.946714),
    (49.443593, -409, 600, 48.474486, 48.474647, 48.474777, 49.263645, 48.491430),
]
TICKS = [46.487841, 47.168679, 48.169346, 49.169171, 50.168888]


class PeakEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_feedback_continuity.RunningPowerTest.setUpClass()
        cls.fx = test_feedback_continuity.RunningPowerTest()
        f = cls.fx
        env = control_environment(
            states=f.s, state_attr=f.s.attr, is_state=lambda entity, value: f.s(entity) == value,
            integration_entities=lambda domain: f.f.status_entities if domain == 'vitapower_setup' else [],
            device_id=lambda eid: None,
            config_entry_id=lambda eid: 'setup_entry' if eid == f.f.status_id else None,
            config_entry_attr=lambda entry, key: f.f.entry_info[key] if entry == 'setup_entry' else None,
        )
        reg = next(x for x in test_p1_recovery.package('control')['automation']
                   if x['id'] == 'vp_bundle_regulate')
        cls.edge = env.from_string(next(x['value_template'] for x in reg['triggers']
                                        if x.get('id') == 'peak_end'))
        cls.allow = env.from_string(reg['conditions'][-1]['value_template'])
        cls.args = env.from_string(reg['actions'][0]['data'])
        sequence = test_p1_recovery.package('control')['script']['vp_apply_control']['sequence']
        cls.gate, cls.before_write = [
            env.from_string(x['value_template']) for x in sequence
            if 'peak_end_current' in x.get('value_template', '')
        ]
        cls.before_select = env.from_string(next(x['value_template'] for x in sequence
            if 'peak_end_at is not defined and' in x.get('value_template', '')))

    def setUp(self):
        f = self.fx
        f.configure('Automatisch', -600, 'economic_charge')
        f.op.update(minimum_pct=15, peak_allowed=True, peak_floor_pct=20, peak_resume_pct=21)
        self.row = f.s['sensor.vp_plan'].attributes['slots'][0]
        self.row.update(power_w=0, forecast_net_w=307, reserve_credit_wh=1242.87, peak_min_soc_pct=15)
        f.request.last_changed = f.dt(37.606647)
        f.ack.last_changed = f.dt(38.421347)
        f.s['input_select.vp_netverkoop'].state = 'Alleen met knop'
        f.f.add('input_button.vp_netexport_kwartier', 'unknown')
        f.f.add('binary_sensor.vp_huispiek', 'on')
        f.f.add('sensor.vp_p1_status', 'ok')
        f.f.add('sensor.vp_peak_tracking', 600, 'W')
        self.tr = f.s['sensor.vp_peak_tracking']
        self.tr.last_changed = f.dt(44.424918)
        self.last = None
        self.prev = False
        self.edges = []

    def feed(self, r, force_event=None, report=True):
        f = self.fx
        t, g, w, p, v, a, b, c = r
        for s in f.s.values():
            if s is not f.tracker:
                s.last_reported = f.dt(t)
        for name, value, clock in [
            ('grid_power', g, p), ('voltage', 238, v), ('grid_current', abs(g)/238, a),
            ('battery_power', w, b), ('confirmed_setpoint', float(f.ack.state), c), ('soc', 60.4, t),
        ]:
            s = f.s['sensor.vp_'+name]
            s.state = str(value)
            s.attributes['source_reported_ts'] = f.start + clock
            if name in ('grid_power', 'battery_power', 'confirmed_setpoint'):
                src = 'sensor.raw_' + name
                polarity = -1 if name == 'confirmed_setpoint' else 1
                s.attributes.update(source_entity=src, source_polarity=polarity)
                f.f.add(src, polarity * value, 'W')
                f.s[src].last_reported = f.dt(clock)
        event = force_event or ('battery_power' if not self.last or b != self.last[-2] else
                                'confirmed_setpoint' if c != self.last[-1] else 'grid_current')
        self.last = r
        eid = 'sensor.vp_'+event
        if report:
            proof = f.observe(f.hw, f.start+t, f.tracker, event=dict(entity_id=eid, to_state=f.s[eid]))
            f.tracker.attributes['proof'] = proof
            f.tracker.last_reported = f.tracker.last_updated = f.dt(t)
        edge = self.edge.render().strip() == 'True'
        if edge and not self.prev:
            allowed = self.allow.render(trigger=dict(id='peak_end'), now=lambda: f.dt(t))
            if allowed.strip() == 'True':
                self.edges.append(t)
        self.prev = edge

    def desired(self, t):
        f = self.fx
        return f.f.current(f.hw, f.start+t, physical=True)

    def replay(self):
        i = 0
        for tick in TICKS:
            while i < len(B) and B[i][0] < tick:
                self.feed(B[i])
                i += 1
                if self.edges:
                    # The regular 600 W renewal was still executing until
                    # 48.494822. This scheduling instant is an estimate.
                    t = max(48.495, self.edges[0]+.001)
                    return t, self.desired(t)
            desired = self.desired(tick)
            if desired != -600:
                return tick, desired
        raise AssertionError('No correction')

    def test_replay(self):
        self.assertEqual(self.replay(), (48.495, 0))
        self.assertEqual(self.edges, [48.442276])
        self.assertAlmostEqual(self.fx.tracker.attributes['proof']['peak_end']['first'],
                               self.fx.start + 43.877814, places=6)

    def test_no_second_action_when_confirmation_is_delayed(self):
        # A pending zero leaves the old ACK visible. Neither repeated
        # measurements nor a renewal of the previous ACK may issue it again.
        for row in B[:12]:
            self.feed(row)
        f = self.fx
        f.request.state, f.request.last_changed = '0', f.dt(48.50)
        for row in B[12:]:
            self.feed(row)
            self.assertIsNone(f.tracker.attributes['proof'])
        self.assertEqual(self.edges, [48.442276])

    def test_returning_load_vetoes_the_queued_zero(self):
        for row in B[:12]:
            self.feed(row)
        self.assertEqual(self.desired(48.495), 0)
        f = self.fx
        self.assertTrue(f.f.permitted(f.hw, f.start+48.495, 'Automatisch',
            f.s.attr('sensor.vp_plan', 'solve_started_at'), 0, f.start+48.535))
        self.feed((48.55, 261, 600, 48.51, 48.51, 48.51, 48.52, 48.49))
        self.assertEqual(self.desired(48.56), -600)
        self.assertFalse(f.f.permitted(f.hw, f.start+48.495, 'Automatisch',
            f.s.attr('sensor.vp_plan', 'solve_started_at'), 0, f.start+48.57))

    def test_no_new_clock_by_reading_one_event_twice(self):
        for row in B[:11]:
            self.feed(row)
        self.feed(B[10])
        self.assertFalse(self.edges)
        self.assertEqual(self.desired(48.49), -600)

    def test_separate_arrivals_do_not_erase_a_complete_export(self):
        # A partial next frame is neither a new qualifying pair nor evidence
        # against the old one. A changed net demand does invalidate it.
        for p1_first, returned in [(True, False), (False, False), (True, True)]:
            with self.subTest(p1_first=p1_first, returned=returned):
                self.setUp()
                for row in B[:10]:
                    self.feed(row)
                pair = self.fx.tracker.attributes["proof"]["peak_end"]["pair"]
                p, b = (47.82, 46.561216) if p1_first else (46.54, 47.82)
                self.feed((47.85, 550 if returned else -410, 600, p, p, p, b, 46.946714))
                end = self.fx.tracker.attributes["proof"]["peak_end"]
                self.assertEqual(end["pair"], None if returned else pair)
                self.assertFalse(end["ready"])
                self.assertFalse(self.edges)
                self.feed((47.93, -409, 600, 47.88, 47.88, 47.88, 47.89, 46.946714))
                self.assertEqual(self.edges, [] if returned else [47.93])

    def test_complete_pair_both_sides_of_the_boundary(self):
        edge = B[0][-2] + 3.2
        for p, b in [(edge-.001, edge+.001), (edge+.001, edge-.001), (edge+.001, edge+.001)]:
            self.setUp()
            # Make the first export early enough to isolate the 3.2 s
            # plateau guard from the separate 0.8 s two-sample test.
            for i, row in enumerate(B[:10]):
                if i >= 6:
                    row = (*row[:3], 46.2, 46.2, 46.2, *row[-2:])
                self.feed(row)
            self.feed((48.45, -409, 600, p, p, p, b, 46.946714))
            self.assertEqual(self.desired(48.495), 0 if min(p, b) >= edge else -600)

    def test_do_not_reuse_invalid_evidence(self):
        for fault in (
            'restart', 'new_request', 'older_ac', 'wrong_ack', 'ack_only', 'PV', 'demand', 'single',
            'out_of_band', 'gap', 'no_followup_ack', 'lost_owner', 'alarm', 'sale', 'other_slot',
            'changed_plan', 'pause',
        ):
            with self.subTest(fault=fault):
                self.setUp()
                f = self.fx
                for i, row in enumerate(B[:12]):
                    if i == 6 and fault == 'restart':
                        f.tracker.attributes['restored'] = True
                    if i == 10 and fault == 'new_request':
                        f.request.last_changed = f.dt(47.9)
                    if i == 10 and fault == 'wrong_ack':
                        f.ack.last_changed = f.dt(47.9)
                    if i == 11 and fault == 'older_ac':
                        row = row[:-2]+(46.45, row[-1])
                    if i == 11 and fault == 'PV':
                        row = (row[0], -800, *row[2:])
                    if i == 11 and fault == 'demand':
                        row = (row[0], -150, *row[2:])
                    if fault == 'single' and 6 <= i <= 9:
                        row = (row[0], 250, *row[2:])
                    if i == 8 and fault == 'out_of_band':
                        row = (*row[:2], 480, *row[3:])
                    if i == 10 and fault == 'gap':
                        f.tracker.last_reported = f.dt(44)
                    if fault == 'no_followup_ack':
                        row = (*row[:-1], 43.565393)
                    if fault == 'lost_owner':
                        f.s['input_boolean.vp_remote_owned'].state = 'off'
                    if fault == 'alarm':
                        f.s[f.hw['battery_fault']].state = 'on'
                    if fault == 'sale':
                        self.row['sale'] = {}
                    if fault == 'other_slot':
                        self.row['power_w'] = 1000
                    if i == 10 and fault == 'changed_plan':
                        self.row['forecast_net_w'] = 305
                    if fault == 'pause':
                        f.s['input_boolean.vp_control_paused'].state = 'on'
                    self.feed(row, force_event='confirmed_setpoint' if i == 0 and fault == 'ack_only' else None)
                self.assertFalse(self.edges)
                if fault not in ('alarm', 'pause', 'lost_owner', 'sale', 'other_slot', 'wrong_ack', 'new_request'):
                    self.assertEqual(self.desired(48.495), -600)

    def test_order_of_notifications_may_vary(self):
        for initial in ('confirmed_setpoint', 'grid_current'):
            self.setUp()
            self.feed(B[0], force_event=initial)
            self.assertIsNone(self.fx.tracker.attributes['proof'].get('peak_end'))
            self.feed((B[0][0]+.001, *B[0][1:]), force_event='battery_power')
            for row in B[1:12]:
                self.feed(row)
            self.assertEqual(self.edges, [48.442276])
            self.assertEqual(self.desired(48.495), 0)

    def test_queue_guard_only_ever_allows_the_live_zero(self):
        f = self.fx
        for row in B[:12]:
            self.feed(row)
        args = ast.literal_eval(self.args.render(trigger=dict(id='peak_end', to_state=f.tracker)).strip())
        self.assertAlmostEqual(args['peak_end_at'], f.start+48.442276)
        valid = dict(mode='Automatisch', enabled=True, owned=True, physical='on', native='on',
                     desired=0, hw=f.hw, now_s=f.start+48.495, **args)

        def allowed(**kw):
            return self.gate.render(**(valid | kw)).strip().lower() == 'true'

        self.assertTrue(allowed())
        self.assertEqual(self.gate.render().strip(), 'true')
        for change in [dict(desired=None), dict(desired=-600), dict(desired=200), dict(owned=False),
                       dict(enabled=False), dict(native='auto'), dict(physical='off'), dict(mode='Laden'),
                       dict(peak_end_at=0), dict(peak_end_at=f.start+48.3), dict(now_s=f.start+51)]:
            self.assertFalse(allowed(**change))
        # The renewal in flight at the measured edge republishes the
        # same 600 W command before the waiting script gets its turn.
        f.s['sensor.raw_confirmed_setpoint'].last_reported = f.dt(48.491430)
        f.s['sensor.raw_grid_power'].last_reported = f.dt(48.474486)
        self.assertTrue(allowed())
        f.request.last_changed = f.dt(48.48)
        self.assertFalse(allowed())
        f.request.last_changed = f.dt(37.606647)
        f.request.state = '0'
        self.assertFalse(allowed())
        f.request.state = '-600'
        self.feed((48.55, 261, 600, 48.51, 48.51, 48.51, 48.52, 48.49))
        self.assertFalse(allowed(now_s=f.start+48.6))

    def test_recheck_after_queue_and_before_writer(self):
        for issue in ('timeout', 'new_ack', 'withdrawn', 'raw_load', 'raw_ac', 'raw_ack',
                      'command', 'p1_lost', 'p1_changed', 'plan', 'button', 'permission', 'older_frame'):
            with self.subTest(issue=issue):
                self.setUp()
                for row in B[:12]:
                    self.feed(row)
                f = self.fx
                launch = dict(mode='Automatisch', enabled=True, owned=True, physical='on', native='on',
                              desired=0, hw=f.hw, now_s=f.start+48.495, peak_end_at=f.start+48.442276,
                              plan_id=f.s.attr('sensor.vp_plan', 'solve_started_at'), intent=[],
                              now=lambda: f.dt(48.535))

                def decision(template):
                    return template.render(**launch).strip().lower() == 'true'

                self.assertTrue(decision(self.gate))
                self.assertTrue(decision(self.before_write))
                self.assertFalse(decision(self.before_select))
                if issue == 'timeout':
                    f.request.state = '0'
                    f.s[f.hw['writer_select']].state = 'auto'
                elif issue == 'new_ack':
                    f.ack.last_changed = f.dt(48.47)
                elif issue == 'withdrawn':
                    f.s['binary_sensor.vp_huispiek'].state = 'off'
                elif issue.startswith('raw_'):
                    channel = dict(raw_load='grid_power', raw_ac='battery_power',
                                   raw_ack='confirmed_setpoint')[issue]
                    raw = f.s['sensor.raw_' + channel]
                    raw.state, raw.last_reported = '99', f.dt(48.47)
                elif issue == 'command':
                    f.op.update(active=True, kind='charge', started_ts=f.start+48.45)
                elif issue == 'p1_lost':
                    f.s['sensor.vp_p1_status'].state = 'unavailable'
                elif issue == 'p1_changed':
                    f.s['sensor.vp_grid_power'].attributes['source_reported_ts'] = f.start+48.48
                elif issue == 'plan':
                    self.row['power_w'] = 1000
                elif issue == 'permission':
                    f.op['peak_allowed'] = False
                elif issue == 'button':
                    del f.s['input_button.vp_netexport_kwartier']
                elif issue == 'older_frame':
                    f.tracker.last_updated = f.dt(48.48)
                self.assertFalse(decision(self.gate))
                self.assertFalse(decision(self.before_write))

    def test_first_load_was_a_partial_reduction(self):
        # The first drop arrived while the previous 1310 W lease was being
        # renewed. The script was busy from 0.222585 to 1.696169. Replay
        # both assessments with the original clocks, not an overlapping write.
        f = self.fx
        f.request.state = f.ack.state = f.tracker.state = '-1310'
        f.request.last_changed, f.ack.last_changed = f.dt(-4.529062), f.dt(-4.523120)
        f.s['input_button.vp_netexport_kwartier'].last_changed = f.dt(-30)
        self.tr.state, self.tr.last_changed = '1310', f.dt(-3.709615)
        for row in [
            (-3.704741, 294, 1330, -4.441225, -4.440751, -4.440318, -4.394149, -3.981902),
            (-2.703731, 287, 1314, -3.524156, -3.523379, -3.522674, -2.730301, -3.981902),
            (-1.698254, 304, 1314, -2.536410, -2.536260, -2.535838, -1.775666, -3.981902),
            (-0.692841, 309, 1312, -1.534234, -1.533550, -1.533032, -0.869278, -3.981902),
            (0.038370, 308, 1311, -0.481782, -0.481582, -0.480047, 0.022265, -3.981902),
        ]:
            self.feed(row)
        self.assertEqual(self.desired(0.222941), -1310)
        self.feed((0.476044, -535, 1311, 0.460311, 0.461705, 0.461851, 0.022265, -3.981902))
        self.assertEqual(self.desired(0.477), -460)
        self.feed((1.349589, -535, 1311, 0.460311, 0.461705, 0.490067, 0.022265, -3.981902))
        self.assertEqual(self.desired(1.698819), -460)
        self.assertFalse(self.edges)
        # The updated request must break the old plateau, even before ACK.
        f.request.state, f.request.last_changed = '-460', f.dt(2.232842)
        self.feed((2.379794, -620, 1311, 1.468935, 1.469140, 1.470586, 0.022265, -3.981902))
        self.assertIsNone(f.tracker.attributes['proof'])
        self.assertFalse(self.edges)


if __name__ == '__main__':
    unittest.main()
