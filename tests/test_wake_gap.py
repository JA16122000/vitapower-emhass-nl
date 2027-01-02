"""House-only wake, pre-read and ownership checks on synthetic clocks."""
from unittest import IsolatedAsyncioTestCase
import test_b1_idle_wake as base
from test_public_transport import Refused


class Gap(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        x=self.fx=base.IdleWakeTests()
        x.addCleanup=self.addCleanup
        x.setUp()
        await x.asleep(forecast=324)
        x.f.device.battery.dc_power=0
        x.sample(0,1996)
        self.seen=x.bus.last_seen
        self.old=x.ctrl.device.dispatch_command

    def age(self, ac=3.0, p1=2.7):
        x=self.fx
        x.f.readings.data.captured_s["inverter"]=x.clock.return_value-ac
        for k in ("grid_power","voltage","grid_current"):
            x.f.states["sensor.vp_"+k].attributes['source_reported_ts']=x.wall.return_value-p1

    async def test_gap_at_0937_before_peak(self):
        x=self.fx
        x.sample(3,1996)
        self.age()
        await x.ctrl.async_set_setpoint(-1660)
        self.check_hold()
        x.sample(1,397)
        await x.ctrl.async_set_setpoint(0)
        self.assertEqual(x.bus.last_ack_power,0)
        self.assertEqual(x.bus.released,0)

    def check_hold(self):
        x=self.fx
        self.assertIs(x.bus.last_seen,self.seen)
        self.assertIs(x.ctrl.device.dispatch_command,self.old)
        self.assertEqual(len(x.unit.writes),2)
        self.assertEqual(x.ctrl.setpoint,0)
        self.assertEqual(x.ctrl.mode,"on")
        self.assertIsNone(x.ctrl._idle_peak)
        self.assertEqual(x.bus.released,0)

    async def test_pair_crosses_limit_in_locked_read(self):
        x=self.fx
        for _ in range(3):
            x.sample(1,1996)
            await x.ctrl.async_set_setpoint(-1660)
        x.sample(1,1996)
        x.unit.before_read=self.age
        await x.ctrl.async_set_setpoint(-1660)
        self.check_hold()

    async def test_real_staleness_releases(self):
        self.age(5.01,3)
        await self.refuse()

    async def test_out_of_band_dc_releases(self):
        self.age()
        self.fx.f.device.battery.dc_power=46
        await self.refuse()

    async def test_alarm_releases(self):
        self.age()
        self.fx.unit.before_read=lambda:setattr(self.fx.f.device.inverter,"fault",1)
        await self.refuse()

    async def test_short_reserve_releases(self):
        self.fx.sample(8,1996)
        self.age()
        await self.refuse()

    async def refuse(self):
        x=self.fx
        with self.assertRaises(Refused):
            await x.ctrl.async_set_setpoint(-1660)
        self.assertIsNone(x.bus.owned)
        self.assertFalse(any(w[0] for _,w in x.unit.writes[2:]))
