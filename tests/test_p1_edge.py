"""Raw availability is a veto, never a substitute measurement."""
import unittest
from types import SimpleNamespace
import test_control
import test_p1_recovery as replay
import test_slow_zero as slow
from test_public_transport import Refused


class Edge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        C=replay.P1RecoveryTest
        C.setUpClass()
        cls.case=C()
        env=test_control.control_environment(states=C.f.states,state_attr=C.f.states.attr)
        cls.loss=env.from_string(next(t["value_template"] for t in replay.package("meters")["template"][0]["triggers"]
                                      if "p1_source_loss" in t.get("value_template","")))
    def test_six_timeouts_then_valid_units(self):
        x=self.case
        x.setUp()
        self.assertEqual(x.status(),"ok")
        for i in range(6):
            raw=x.raw[i%3]
            old=raw.state
            raw.state="unavailable"
            self.assertEqual(self.loss.render().strip(),'True')
            raw.state=old
            self.assertEqual(self.loss.render().strip(),'False')
        for r in x.raw:
            r.last_reported=replay.dt(x.f.now_s-.02)
        for n in x.normal:
            n.state='unknown'
        self.assertNotEqual(x.status(),'ok')
        self.assertTrue(x.retry())
        x.raw[1].state='0'
        self.assertFalse(x.retry())
        x.raw[1].state='236'
        x.raw[1].attributes['unit_of_measurement']='mV'
        self.assertFalse(x.retry())
        x.raw[1].attributes['unit_of_measurement']='V'
        self.assertTrue(x.retry())
        self.assertIsNone(x.normalized(x.f.hw,x.f.now_s))


class DuringRead(unittest.IsolatedAsyncioTestCase):
    async def test_lost_raw_channel_between_permits(self):
        x=slow.SlowZero()
        x.addCleanup=self.addCleanup
        await x.asyncSetUp()
        source=x.case.f.states['sensor.vp_voltage'].attributes['source_entity']
        def lost():
            x.case.f.states[source]=SimpleNamespace(state='unavailable',attributes={})
        with self.assertRaises(Refused):
            await x.run_zero(change=lost)
        self.assertEqual([w[0] for _,w in x.u.writes[x.writes:]],[0])

class Reporting(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        p=replay.package("planner")["template"][0]
        gate,final=p["actions"]
        assert "snapshot" in final["variables"]
        c=replay.P1RecoveryTest
        c.setUpClass()
        cls.case=c()
        f=c.f
        env=test_control.control_environment(states=f.states,state_attr=f.states.attr,
               is_state=lambda k,s:f.states[k].state==s,now=lambda: replay.dt(f.now_s))
        cls.pending=env.from_string(gate["if"][0]["value_template"])
        cls.branch=gate["then"][0]
        cls.complete=env.from_string(cls.branch["wait_template"])
        cls.trigger=dict(platform="state",entity_id="binary_sensor.vp_idle_import")

    def test_recorded_arrivals_do_not_mix_p1_generations(self):
        x=self.case
        windows=[["frame-1",[0.792386,1.511648,1.51124],[0.792386,0.79203,0.791247],4],
                 ["frame-2",[1.060964,2.077145,2.076671],[1.060964,1.060751,1.060105],4],
                 ["frame-3",[0.046636,1.072407,1.071874],[0.046636,0.04642,0.045836],3],
                 ["frame-4",[2.045992,3.045061,3.04493],[2.045992,2.04584,2.045729],2],
                 ["frame-5",[0.046035,3.04984,3.049729],[0.046035,0.045806,0.045108],5],
                 ["frame-6",[0.113231,1.091949,1.09067],[0.113231,0.113104,0.113],2],
                 ["frame-7",[0.295646,1.248571,1.248109],[0.295646,0.295459,0.294867],4],
                 ["frame-8",[0.306545,1.326042,1.325915],[0.306545,0.306351,0.305854],3],
                 ["frame-9",[0.035141,3.357139,3.356654],[0.035141,0.035024,0.034929],2],
                 ["frame-10",[0.329558,3.301627,3.301142],[0.329558,0.329351,0.328844],2],
                 ["frame-11",[0.153841,1.154887,1.154784],[0.153841,0.15368,0.153236],3],
                 ["frame-12",[0.267916,3.399274,3.398792],[0.267916,0.267425,0.26703],3]]
        self.assertEqual(len(windows),12)
        self.assertEqual(self.branch["timeout"],{"milliseconds":80})
        self.assertIs(self.branch["continue_on_timeout"],True)
        for label,old,new,ms in windows:
            with self.subTest(window=label):
                x.setUp()
                for n,t in zip(x.normal,old):
                    n.attributes["source_reported_ts"]=x.f.now_s-t
                self.assertIsNone(x.normalized(x.f.hw,x.f.now_s))
                self.assertEqual(self.pending.render(trigger=self.trigger).strip(),"True")
                for n,t in zip(x.normal,new):
                    self.assertEqual(self.complete.render().strip(),"False")
                    n.attributes["source_reported_ts"]=x.f.now_s-t
                self.assertLess(ms,80)
                self.assertEqual(self.complete.render().strip(),"True")
                self.assertEqual(x.status(),"ok")
                self.assertEqual(self.pending.render(trigger=self.trigger).strip(),"False")

    def test_diagnostic_wait_is_bounded_and_fail_closed(self):
        x=self.case
        x.setUp()
        v=x.normal[1]
        v.attributes["source_reported_ts"]-=2
        self.assertEqual(self.pending.render(trigger=dict(platform='event',id='plan_request')).strip(),'False')
        self.assertEqual(self.complete.render().strip(),'False')
        self.assertIsNone(x.normalized(x.f.hw,x.f.now_s+.081))
        self.assertIn('0,6',x.status())
        self.assertEqual(self.complete.render().strip(),'True')
        self.assertEqual(self.pending.render(trigger=self.trigger).strip(),'False')
        v.state="unknown"
        self.assertIn("V ontbreekt",x.status())
        self.assertIsNone(x.normalized(x.f.hw,x.f.now_s))
