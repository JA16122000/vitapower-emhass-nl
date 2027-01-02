"""Online automatic zero. Keep the real driver's release fallback in every failure."""
from unittest import IsolatedAsyncioTestCase
import test_slow_zero as slow
from test_public_transport import Refused


class Reconfirm(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        x = self.fx = slow.SlowZero()
        x.addCleanup = self.addCleanup
        await x.asyncSetUp()
        x.c.device.inverter.work_mode = 1
        x.c.device.inverter.ac_power = -16
        await x.run_zero(pre=.12,writing=.13,ack=.12)
        self.assertIsNotNone(x.c._last_online_zero)
        x.reads, x.writes = len(x.u.reads), len(x.u.writes)
        x.cmd, x.seen = x.b.last_ack_command, x.b.last_seen

    async def test_0354_online_previous_lease(self):
        x=self.fx
        await x.run_zero(pre=.870,writing=.950,ack=1.170)
        self.assertEqual(len(x.u.writes),x.writes)
        self.assertEqual(len(x.u.reads),x.reads+1)
        self.assertIs(x.b.last_seen,x.seen)
        self.assertIs(x.c.device.dispatch_command,x.cmd)
        self.assertLessEqual(x.c._expires,x.seen[0]+x.cmd.duration)
        self.assertEqual(x.c.recent_dispatch_events[-1]["work_mode"],1)
        self.assertFalse(x.c.recent_dispatch_events[-1]["write_attempted"])
        self.assertIsNone(x.c._last_online_zero)
        x.reads=len(x.u.reads)
        await x.run_zero(age=.1,pre=.870,writing=.1,ack=.1)
        self.assertEqual(len(x.u.writes),x.writes+1)

    async def test_too_little_time_never_skips_or_assumes(self):
        x=self.fx
        with self.assertRaises(Refused):
            await x.run_zero(age=9,pre=.870,writing=.950,ack=1.170)
        self.assertEqual([w[0] for _,w in x.u.writes[x.writes:]],[1,0])

    async def test_live_dc_disqualifies(self):
        x=self.fx
        await x.run_zero(pre=.870,writing=.1,ack=.1,change=lambda:setattr(x.c.device.battery,'dc_power',90))
        self.assertEqual(len(x.u.writes),x.writes+1)

    async def test_changed_plan_disqualifies(self):
        x=self.fx
        x.case.row.update(power_w=1600,band='low')
        await x.run_zero(pre=.870,writing=.1,ack=.1)
        self.assertEqual(len(x.u.writes),x.writes+1)

    async def test_real_ac_interval_124510(self):
        # AC age at the locked decision = 2.8542 - .2996 - .131.
        # The intercepted zero has 21 - 5.9102 s left. No new timestamp.
        x=self.fx
        def at_decision():
            x.c.readings.data.captured_s['inverter']=x.case.clock.return_value-2.4236
        await x.run_zero(age=5.8831,pre=.0160,writing=.2996,ack=.1310,change=at_decision)
        self.assertEqual(len(x.u.writes),x.writes)
        self.assertEqual(len(x.u.reads),x.reads+1)
        self.assertIs(x.b.last_seen,x.seen)
        self.assertLessEqual(x.c._expires, x.seen[0]+x.cmd.duration)
        self.assertIsNone(x.c._last_online_zero)
        x.reads=len(x.u.reads)
        await x.run_zero(age=.2,pre=.016,writing=.2996,ack=.1310,change=at_decision)
        self.assertEqual(len(x.u.writes),x.writes+1)

    async def test_regular_ac_renewal_on_time(self):
        x=self.fx
        def caught_up():
            x.c.readings.data.captured_s['inverter']=x.case.clock.return_value-.75
        await x.run_zero(age=5.8831,pre=.0160,writing=.2996,ack=.1310,change=caught_up)
        self.assertEqual(len(x.u.writes),x.writes+1)
        self.assertIsNot(x.b.last_seen,x.seen)
