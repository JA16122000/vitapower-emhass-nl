"""Independent tests for the AC evidence used by automatic peak support."""
from datetime import datetime, timezone
import unittest

import test_control
from test_control import as_function, control_template


class PeakEvidenceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.peak = staticmethod(as_function(control_template().peak_watts))

    def response(self, grid=1300, ac=200, planned=0, **options):
        fb = dict(previous=-200, accepted=-200, remote=True, now_s=100, command_at=91,
                  accepted_at=92, ack_at=98, ac_at=99, meter_at=99, tracking_since=95)
        fb.update(options)
        row = dict(lookahead=True, power_w=planned, forecast_net_w=300)
        return self.peak(row, dict(value=grid, at=fb["meter_at"]),
                         dict(value=ac, at=fb["ac_at"]), True, feedback=fb)

    def test_large_steps_require_independent_fresh_feedback(self):
        self.assertEqual(self.response(), 1200)
        self.assertEqual(self.response(grid=-550, ac=1100, previous=-1100, accepted=-1100), 250)
        self.assertEqual(self.response(grid=-150), 0)
        self.assertEqual(self.response(grid=399), 200)
        self.assertEqual(self.response(remote=False), 0)
        self.assertEqual(self.response(ac=2500, previous=-2550, accepted=-2550), 2550)
        for changes in [
            dict(accepted=-100), dict(tracking_since=None), dict(tracking_since=96),
            dict(tracking_since=101), dict(accepted_at=96), dict(command_at=96),
            dict(ack_at=90), dict(ack_at=101), dict(meter_at=97), dict(ac_at=97),
            dict(ac=130), dict(ac=270), dict(planned=1000), dict(meter_at=101),
        ]:
            with self.subTest(changes=changes):
                self.assertEqual(self.response(**changes), 200)
        # A meter still showing the OLD export during a reduction cannot
        # reduce twice. Neither a partial plateau nor a fresh ACK is enough.
        self.assertEqual(self.response(grid=-550, tracking_since=97), 200)
        self.assertEqual(self.response(grid=-550, ac=420), 200)

    def test_observer_rejects_old_samples_gaps_restart_and_wrong_ack(self):
        f = test_control.CommissioningTest()
        f.setUp()
        st, now = f.states, f.now_s
        dt = lambda age: datetime.fromtimestamp(now-age, timezone.utc)
        f.add("sensor.vp_peak_tracking", 600, "W")
        proof = st["sensor.vp_peak_tracking"]
        proof.last_changed = dt(5)
        req = st[f.hw["writer_number"]]
        req.state, req.last_changed = "-600", dt(10)
        remote = st[f.hw["remote_active"]]
        remote.state, remote.last_changed = "on", dt(90)
        ac = st["sensor.vp_battery_power"]
        ac.state = "600"
        feedback = st["sensor.vp_confirmed_setpoint"]
        feedback.state, feedback.last_changed = "-600", dt(9)
        m = control_template(states=st, state_attr=st.attr)
        observe = as_function(m.peak_tracking)
        context = as_function(m.feedback_context)
        def anchor():
            return context(f.hw, dict(at=now-1, grid=100), dict(at=now-1, value=600), now)["tracking_since"]
        self.assertEqual(observe(f.hw, now, proof), 600)
        self.assertEqual(anchor(), now-5)
        self.assertEqual(observe(f.hw, now, None), 0)
        for state, field, value in [
            (proof, "last_reported", dt(3)), (proof, "attributes", dict(restored=True)),
            (ac, "state", "500"), (ac, "last_reported", dt(4)),
            (req, "state", "600"), (req, "state", "unavailable"),
            (feedback, "state", "-350"), (feedback, "last_reported", dt(9)),
            (remote, "state", "off"),
        ]:
            with self.subTest(field=field, value=value):
                old = getattr(state, field)
                setattr(state, field, value)
                self.assertEqual(observe(f.hw, now, proof), 0)
                setattr(state, field, old)
        for state, age in [(ac, 3), (feedback, 9), (ac, -1)]:
            state.attributes["source_reported_ts"] = now-age
            self.assertEqual(observe(f.hw, now, proof), 0)
            state.attributes["source_reported_ts"] = now-1
        for state, field, value in [
            (proof, "last_reported", dt(3)), (proof, "state", "610"),
            (req, "last_changed", dt(2)), (remote, "last_changed", dt(2)),
            (proof, "attributes", dict(restored=True)),
        ]:
            old = getattr(state, field)
            setattr(state, field, value)
            self.assertIsNone(anchor())
            setattr(state, field, old)
