"""Test only isolated templates, including the real planner trigger."""
from datetime import datetime, timezone
from types import SimpleNamespace as NS
import unittest
from jinja2 import Environment, StrictUndefined
import test_b8_limits as limits
import test_control
import test_p1_recovery
class Tail(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        limits.PeakLimits.setUpClass()
        cls.lab=limits.PeakLimits()
        cls.c=cls.lab.case
        cls.fn=staticmethod(test_control.as_function(test_control.control_template().peak_watts))
    def frame(self, *, forecast=334, excess=285, watts=270, ac=270, age=6, active=True, planned=0, ack=49.5, grid=50, measured=49.92, **change):
        f=dict(previous=-watts,accepted=-watts,current_tail=True,command_at=40,accepted_at=40.3,remote=True,ack_at=ack,tracking_since=50-age,now_s=50.1,meter_at=grid,ac_at=measured)
        f.update(change)
        return self.fn(dict(lookahead=True,power_w=planned,forecast_net_w=forecast),dict(value=forecast+excess-ac,at=grid),dict(value=ac,at=measured),active,feedback=f)
    def test_return_same_slot(self):
        for w in [130,190,270,290,320,410,490]:
            with self.subTest(w=w):
                self.assertEqual(self.frame(watts=w,ac=w,excess=w),0)
                self.assertEqual(self.frame(watts=w,ac=w,excess=w,active=False),0)
    def test_reopen_on_real_demand(self):
        self.assertEqual(self.frame(excess=280),0)
        self.assertEqual(self.frame(excess=280,active=False,ac=0),0)
        self.assertGreater(self.frame(excess=1230,active=False,ac=0,watts=0,tracking_since=None,command_at=1,accepted_at=1.5),0)
        self.assertGreater(self.frame(excess=500),0)
    def test_mixed_frames_do_not_end_early(self):
        for c in [dict(current_tail=False),dict(current_tail=None),dict(age=2),dict(age=3.2),dict(ack=43),dict(tracking_since=None),dict(ack_at=None),dict(measured=48.8),dict(grid=48.3),dict(accepted=-280),dict(ac=1490),dict(ac=0)]:
            with self.subTest(c=c):
                self.assertGreater(self.frame(**c),0)
    def test_shift_in_demand_is_not_a_settled_tail(self):
        self.assertEqual(self.frame(excess=423, watts=250, ac=250, forecast=357),423)
        self.assertEqual(self.frame(excess=299, watts=200, ac=200, forecast=300),200)
        self.assertGreater(self.frame(excess=316),0)
        self.assertEqual(self.frame(excess=315),0)
    def test_new_plan_not_ignored(self):
        self.assertGreater(self.frame(planned=-480),0)
        self.assertGreater(self.frame(excess=1210),0)
    def test_fixed_8_profile_replay(self):
        self.lab.start(watts=270,forecast=334)
        f=self.lab.f
        self.c.tr.state='270'
        self.c.tr.last_changed=f.dt(49.60)
        f.request.last_changed=f.dt(44.69)
        f.ack.last_changed=f.dt(44.695)
        f.tracker.last_changed=f.dt(44.73)
        for i in range(5):
            t=49.7+i
            self.c.feed((t,345,270,t-.10,t-.10,t-.10,t-.15,t-.40))
            d=self.c.desired(t+.02)
            if i<3: self.assertLess(d,0)
        self.assertEqual(d,0)
        self.assertTrue(f.f.permitted(f.hw,f.start+t+.02,'Automatisch',f.s['sensor.vp_plan'].attributes['solve_started_at'],0,f.start+t+.04))
class End(unittest.TestCase):
    def setUp(self):
        self.auto=next(x for x in test_p1_recovery.package('planner')['automation'] if x['id']=='vp_bundle_refresh_quarter_plan')
        self.cond=Environment(undefined=StrictUndefined).from_string(self.auto['conditions'][-1]['value_template'])
        self.v={'binary_sensor.vp_huispiek':'off','input_boolean.vp_control_enabled':'on','input_boolean.vp_control_paused':'off','input_boolean.vp_calibration_hold':'off','input_select.vp_mode':'Automatisch','input_select.vp_strategy':'Vooruit plannen','sensor.vp_p1_status':'ok'}
    def check(self,tm=98,am=98,solve=92,stamp=99,reason='einde_huispiek'):
        times={'sensor.vp_grid_power':tm,'sensor.vp_battery_power':am,'sensor.vp_plan':solve}
        return self.cond.render(trigger=NS(id=reason,to_state=NS(last_changed=99)),now=lambda:100,
           states={'binary_sensor.vp_huispiek':NS(last_changed=stamp)},state_attr=lambda key,att:times[key],
           is_state=lambda key,val:self.v[key]==val,as_timestamp=lambda val,default=0:val).strip()=='True'
    def test_no_wait_exactly_one_trigger(self):
        tr=[t for t in self.auto['triggers'] if t.get('id')=='einde_huispiek']
        self.assertEqual(tr,[{'trigger':'state','entity_id':'binary_sensor.vp_huispiek','from':'on','to':'off','id':'einde_huispiek'}])
        self.assertTrue(self.check())
        self.assertEqual(self.auto['mode'],'queued')
        self.assertEqual(self.auto['max'],2)
        self.assertEqual([a.get('action') for a in self.auto['actions'] if 'action' in a],['homeassistant.update_entity'])
        self.assertEqual(self.auto['actions'][-1]['target'],{'entity_id':'sensor.vp_plan'})
    def test_no_replay_or_stale_readings(self):
        for c in [dict(tm=None),dict(am=92),dict(tm=103),dict(solve=100),dict(stamp=98),dict(am=95,tm=99.8)]:
            with self.subTest(c=c):self.assertFalse(self.check(**c))
    def test_no_restart_pause_or_fault(self):
        for key,prev in list(self.v.items()):
            self.v[key]='unknown'
            with self.subTest(key=key):
                self.assertFalse(self.check())
                self.assertTrue(self.check(reason='periodiek'))
            self.v[key]=prev
if __name__=='__main__':unittest.main(verbosity=2)
