import json,unittest
from pathlib import Path
import test_b3_transition_gate as gates
ROWS=json.loads(Path(__file__).with_name('track.json').read_text())
class Proof(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        gates.TransitionGate.setUpClass()
    def build(self, *, anchor=39.569869,ack_recent=True, omit=False):
        G=gates.TransitionGate
        lab=G.c.lab
        lab.start(watts=1470,forecast=334)
        c=G.case
        f=lab.f
        G.c.f=f
        G.c.plan=f.s['sensor.vp_plan'].attributes
        f.request.last_changed=f.dt(34.594322)
        f.ack.last_changed=f.dt(34.599438)
        f.tracker.last_changed=f.dt(34.631)
        c.tr.state='1470'
        c.tr.last_changed=f.dt(anchor)
        for i,row in enumerate(ROWS[:8]):
            if omit and 0<i<7: continue
            r=list(row[:8])
            if not ack_recent:r[-1]=39.429621
            c.feed(r)
        t=ROWS[7][0]
        now=43.38581
        d=c.desired(now)
        p=f.tracker.attributes.get('proof') or {}
        step=(p.get('transition') or {}).get('step')
        v=dict(mode='Automatisch',enabled=True,owned=True,physical='on',native='on',
            desired=d,hw=f.hw,now_s=f.start+now,plan_id=G.c.plan['solve_started_at'],
            intent=[],now=lambda:f.dt(now+.006),peak_transition_at=f.start+t)
        self.G,self.f,self.c,self.v=G,f,c,v
        return step,d
    def passes(self,**kw):
        v=dict(self.v,**kw)
        return all(self.G.ok(t,v) for t in [self.c.gate,self.c.before_write])
    def test_stable_exact_watts(self):
        self.assertEqual(self.build(),(270,-270))
        self.assertTrue(self.passes())
        for w in [None,0,-1470,-330,-260,-280,270]:
            self.assertFalse(self.passes(desired=w),w)
    def test_tracking_short(self):
        self.assertEqual(self.build(anchor=40.11),(330,-330))
    def test_no_fresh_ack(self):
        s,d=self.build(ack_recent=False)
        self.assertIsNone(s)
        self.assertFalse(self.passes())
    def test_one_pair_only(self):
        s,d=self.build(omit=True)
        self.assertIsNone(s)
        self.assertFalse(self.passes())
    def test_second_writer_gate(self):
        self.build()
        for kw in [dict(physical='off'),dict(native='off'),dict(enabled=False),dict(owned=False),dict(mode='Laden'),dict(peak_transition_at=0),dict(peak_end_at=0)]:
            self.assertFalse(self.passes(**kw),kw)
    def test_rebound(self):
        self.build()
        raw=self.f.s['sensor.raw_grid_power']
        raw.state,raw.last_reported='540',self.f.dt(43.387)
        self.assertFalse(self.passes())
    def test_waited_in_queue(self):
        self.build()
        self.assertFalse(self.passes(now=lambda:self.f.dt(44.36)))
    def test_wrong_plan(self):
        self.build()
        self.G.c.replan(43.38)
        self.assertFalse(self.passes())
    def test_changed_proof(self):
        self.build()
        self.c.feed(ROWS[8][:8])
        self.assertFalse(self.passes(now=lambda:self.f.dt(43.54)))
if __name__=='__main__':unittest.main(verbosity=2)
