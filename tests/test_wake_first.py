"""Real coordinator path with a controlled in-memory AC transport."""
from importlib import import_module
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
import sys
import test_embedded_driver as fixture
import test_b10_optional as optional


class First(IsolatedAsyncioTestCase):
    def setUp(self):
        lab = fixture.EmbeddedDriver()
        lab.addCleanup=self.addCleanup
        lab.setUp()
        class Base:
            def __class_getitem__(cls, key):
                return cls
        sys.modules["homeassistant.config_entries"]=NS(ConfigEntry=object)
        sys.modules["homeassistant.helpers.update_coordinator"]=NS(DataUpdateCoordinator=Base,UpdateFailed=RuntimeError)
        del sys.modules[fixture.MODULE+".coordinator"]
        m=import_module(fixture.MODULE+".coordinator")
        self.times=100.0
        self.enterContext(patch.object(m,"monotonic",lambda:self.times))
        co=self.co=object.__new__(m.VitaPowerDataUpdateCoordinator)
        self.wake=NS(since=88.,deadline=108.,released=True,online_seen=False,ack=None)
        self.ctrl=NS(busy=False,_wake=self.wake,_stopping=False,_release_pending=False)
        self.reads=[]
        self.bus=NS(controller=self.ctrl,owned=None,pending=None,_closed=False,failures=0,
                    sequence=2,report=lambda *args:NS(captured_s={"inverter":self.times}))
        self.stamps=dict.fromkeys(("battery","dispatch","system","inverter"),95.75)
        co.data=m.ReadingReport(frozenset(self.stamps),{},self.stamps,{},None)
        async def poll(group, previous=None):
            self.reads.append(group[0])
            self.times+=.12
            return NS(failed={})
        co.device=NS(async_poll=poll,inverter=NS(work_mode=1),dispatch_command=None)
        co.firmware=NS(verified=True,checking=False,wrong_device=False)
        co._link_errors=0
        co._clock_task=object()
        co._period=.9
        co.last_update_success=True
        co._next_full=100.
        co._publish_ac=lambda stamp:None

    async def test_first_online_keeps_all_slow_receipts_and_no_extra_ac(self):
        _,first=await self.co._paced_read(self.bus,1)
        self.assertEqual(self.reads,['inverter'])
        self.assertEqual(first.captured_s['inverter'],100.12)
        for key in ("battery","system","dispatch"):
            self.assertEqual(first.captured_s[key],95.75)
        self.assertEqual(self.co._next_full,100.)
        self.co.data=first
        self.wake.online_seen=True
        self.times=100.9
        _,second=await self.co._paced_read(self.bus,1)
        self.assertIsNone(second)
        self.assertEqual(self.reads,['inverter','inverter','battery','dispatch','system'])

    async def test_no_early_path_on_old_or_pre_release_data(self):
        self.stamps['battery']=95.
        _,partial=await self.co._paced_read(self.bus,1)
        self.assertIsNone(partial)
        self.assertEqual(self.reads,['inverter','battery','dispatch','system'])
        self.stamps['battery']=95.75
        self.wake.since=96.
        self.assertFalse(self.co._online_first(self.bus,self.co.data,self.times))

    def test_never_prioritize_on_uncertain_return(self):
        for obj,key,val in ((self.ctrl,'busy',True),(self.wake,'ack',99),(self.wake,'released',False),
                (self.wake,'online_seen',True),(self.bus,'pending',(1,)),(self.co.device.inverter,'work_mode',7),
                (self.co.firmware,'checking',True),(self.bus,'owned',(1,)),(self.wake,'deadline',100.)):
            with self.subTest(key=key),patch.object(obj,key,val):
                self.assertFalse(self.co._online_first(self.bus,self.co.data,100.))


class OptionalDuringWake(IsolatedAsyncioTestCase):
    async def test_diagnostic_slot_yields_to_controller(self):
        x=optional.OptionalPolling()
        x.addCleanup=self.addCleanup
        x.enterContext=self.enterContext
        x.setUp()
        x.ctrl._wake=object()
        await x.tick(101)
        self.assertFalse(x.calls)
        x.ctrl._wake=None
        await x.tick(102)
        self.assertEqual(len(x.calls),1)
