import ast,json
from pathlib import Path
import test_b3_transition_gate as g
G=g.TransitionGate
G.setUpClass()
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
c.tr.last_changed=f.dt(39.569869)
rows=json.loads(Path(__file__).with_name("track.json").read_text())
for row in rows:
    t=row[0]
    c.feed(row[:8])
    p=f.tracker.attributes.get("proof") or {}
    change=(p.get("transition") or {}).get("step")
    now=43.38581 if 43.35<t<43.39 else t+.012
    d=c.desired(now)
    tr=dict(id="peak_transition",to_state=f.tracker)
    v=dict(mode="Automatisch",enabled=True,owned=True,physical="on",native="on",
        desired=d,hw=f.hw,now_s=f.start+now,plan_id=G.c.plan["solve_started_at"],
        intent=[],now=lambda:f.dt(now+.006),peak_transition_at=f.start+t)
    print(round(t,3),'live',row[-1],'sim',change,'desired',d,'edge',G.ok(G.edge,{}),'gate',G.ok(c.gate,v),'writer',G.ok(c.before_write,v),'normal',G.c.permit(now,d) if d is not None else None)
    if change is not None:
        print('at-step',-change,G.ok(c.before_write,dict(v,desired=-change)),'permit',G.c.permit(now,-change))
