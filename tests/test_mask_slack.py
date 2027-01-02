"""Synthetic FC03 with a validated history. All times are simulated."""
import unittest
from types import SimpleNamespace as NS
import test_b10_optional as fixture


class Masks(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        x=self.x=fixture.OptionalPolling()
        x.addCleanup=self.addCleanup
        x.enterContext=self.enterContext
        x.setUp()
        x.extra.configure(True,0)
        x.extra._due.update({a:2000 for a in x.reg._BLOCKS if a != 0x044B})
        await x.tick(105)
        c,b=x.ctrl,x.bus
        c._quiet_online=lambda: True
        b.last_seen=(135.,{})
        b.last_ack_power=0
        b.last_ack_command=NS(duration=21)
        b.owned=(1,)
        c.mode,c.setpoint,c._wake,c._last_online_zero,c._expires="on",0,None,(b.last_seen,()),153
        self.delay=.35
        async def answer(address,count):
            x.calls.append((x.now,address,count,b._io.locked()))
            x.now+=self.delay
            return [0,0,0,1]
        b._writer.read_holding_registers=answer

    async def test_350_ms_with_quiet_time(self):
        x=self.x
        await x.tick(136)
        self.assertEqual(x.extra.value('inverter_extended_fault_1'),0)
        self.assertNotEqual(x.extra.value('inverter_extended_fault_2'),0)
        self.assertEqual(len(x.calls),2)

    async def test_no_extra_wait_during_dispatch(self):
        self.x.ctrl.setpoint=110
        await self.must_drop()

    async def test_no_extension_on_short_slot(self):
        await self.must_drop(.61)

    async def test_actual_timeout_discards_both(self):
        self.delay=.43
        await self.must_drop()

    async def must_drop(self,slack=.8):
        x=self.x
        await x.tick(136,slack=slack)
        for i in (1,2):
            self.assertIsNone(x.extra.value('inverter_extended_fault_'+str(i)))
        self.assertEqual(x.extra.last_error,'timeout')
        self.assertFalse(x.bus._io.locked())
        await x.tick(145)
        self.assertEqual(len(x.calls),2)
