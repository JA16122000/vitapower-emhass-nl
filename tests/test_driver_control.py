"""Exercise the actual patched controller with an in-memory battery and deterministic clocks."""
import asyncio
from dataclasses import dataclass
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace as NS
import unittest
from unittest.mock import patch


def module(name, **attrs):
    m = ModuleType(name)
    m.__dict__.update(attrs)
    sys.modules[name] = m
    return m


class HAError(Exception):
    pass


class ModbusError(Exception):
    pass


@dataclass(kw_only=True)
class Dispatch:
    power: int
    target_soc: float
    duration: int


class FakeHassJob:
    def __init__(self, target, name=None):
        self.target = target


class FakeHass:
    """Run HA's awaited shutdown jobs before its concurrent stop listeners."""

    def __init__(self):
        self.shutdown_jobs = []
        self.stop_listeners = []
        self.bus = NS(async_listen_once=self.async_listen_once)

    def async_listen_once(self, event, listener):
        assert event == "homeassistant_stop"
        self.stop_listeners.append(listener)
        return lambda: self.stop_listeners.remove(listener)

    def async_add_shutdown_job(self, job):
        self.shutdown_jobs.append(job)
        return lambda: self.shutdown_jobs.remove(job)

    async def async_stop(self):
        await asyncio.gather(*(job.target() for job in self.shutdown_jobs))
        await asyncio.gather(*(listener(None) for listener in self.stop_listeners))


with patch.dict(sys.modules):
    for name in ["homeassistant", "homeassistant.helpers", "driver", "driver.vendor"]:
        module(name)
    module("modbus_connection", ModbusError=ModbusError)
    module("homeassistant.exceptions", HomeAssistantError=HAError)
    module("homeassistant.core", HomeAssistant=object, HassJob=FakeHassJob, callback=lambda x: x)
    module("homeassistant.helpers.event", async_track_time_interval=lambda *args: None)
    module("driver.const", DEFAULT_CHARGE_CUTOFF=100, DEFAULT_DISCHARGE_CUTOFF=10, MODE_AUTO="auto", MODE_OFF="off")
    module("driver.coordinator", VitaPowerConfigEntry=object, VitaPowerDataUpdateCoordinator=object)
    module("driver.vendor.alphaess_modbus_vitapower", DispatchCommand=Dispatch, VitaPower=object)
    module("driver.vendor.alphaess_modbus_vitapower.dispatch", DISPATCH_ADDRESS=0x880)
    spec=importlib.util.spec_from_file_location("driver.control",Path(__file__).resolve().parents[1] / "driver" / "alphaess_modbus_vitapower" / "control.py")
    ctrl=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ctrl)


class FakeDevice:
    def __init__(self):
        self.hardware_on = True
        self.refuse_to_release = False
        self.write_error = False
        self.closed = False
        self.dispatch_command = None
        self.commands = []
        self.modbus_unit = self
        self.battery = NS(soc=70)
        self.settings = NS(charge_cutoff_soc=95, discharge_cutoff_soc=10)

    async def async_stop_dispatch(self):
        if self.closed:
            raise ModbusError("ClientClosedError")
        self.commands.append("stop")
        self.dispatch_command = None
        if not self.refuse_to_release:
            self.hardware_on = False

    async def read_holding_registers(self, address, count):
        if self.closed:
            raise ModbusError("ClientClosedError")
        assert (address, count) == (0x880, 1)
        return [int(self.hardware_on)]

    async def async_dispatch(self, cmd):
        self.commands.append(cmd)
        self.hardware_on = True
        if self.write_error:
            raise ModbusError("lost response")
        self.dispatch_command = cmd

    async def async_close(self, event):
        self.closed = True
        self.commands.append("close")


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.dev=FakeDevice()
        self.wall,self.mono=900*100+7,100.0
        ctrl.time=lambda: self.wall
        ctrl.monotonic=lambda: self.mono
        self.hass=FakeHass()
        self.unload_callbacks=[]
        self.c=ctrl.VitaPowerController(self.hass,
            NS(async_on_unload=self.unload_callbacks.append),NS(device=self.dev))

    async def boot(self):
        self.c.mode,self.c.setpoint="on",3200
        self.c.async_start()
        await self.c.async_apply()

    async def charge(self,p=3200):
        await self.c.async_set_setpoint(p)
        await self.c.async_set_mode("on")

    async def test_cold_clears_device_and_both_restored_values(self):
        await self.boot()
        self.assertEqual(self.dev.commands,["stop"])
        self.assertEqual((self.c.mode,self.c.setpoint),("auto",0))
        self.assertFalse(self.dev.hardware_on)

    async def test_failed_boot_readback_blocks_commands_until_confirmed(self):
        self.dev.refuse_to_release=True
        with self.assertRaises(HAError): await self.boot()
        with self.assertRaises(HAError): await self.charge()
        self.dev.refuse_to_release=False
        await self.c._watchdog(None)
        await self.charge()
        self.assertEqual(self.dev.commands[-1],Dispatch(power=-3200,target_soc=95,duration=22))

    async def test_full_charge_request_respects_short_duration_and_cutoff(self):
        await self.boot()
        await self.charge(3680)
        expected = Dispatch(power=-3680, target_soc=95, duration=22)
        self.assertEqual(self.dev.commands[-1], expected)
        self.assertEqual(self.c.boot_guard_version, 1)

    async def test_even_fresh_mode_on_requires_a_number_action(self):
        await self.boot()
        await self.c.async_set_mode("on")
        self.assertEqual(self.dev.commands,["stop"])
        self.assertEqual(self.c.mode,"auto")

    async def test_only_explicit_reaffirmation_extends_a_request(self):
        await self.boot()
        await self.charge()
        self.wall+=10; self.mono+=10
        await self.c._watchdog(None)
        self.assertEqual(len(self.dev.commands),2)
        await self.c.async_set_setpoint(3200)
        self.assertEqual(self.dev.commands[-1].duration,22)
        self.assertEqual(len(self.dev.commands),3)
        self.wall+=24; self.mono+=24
        await self.c._watchdog(None)
        self.assertFalse(self.dev.hardware_on)
        await self.c.async_set_mode("on")
        self.assertFalse(self.dev.hardware_on)

    async def test_power_grant_can_cross_boundary_but_not_outlive_lease(self):
        await self.boot()
        self.wall=900*101-8.2
        await self.charge()
        self.assertEqual(self.dev.commands[-1].duration,22)
        self.wall+=9; self.mono+=9
        await self.c.async_set_mode("on")
        self.assertTrue(self.dev.hardware_on)
        self.wall+=17; self.mono+=17
        await self.c._watchdog(None)
        self.assertFalse(self.dev.hardware_on)
        await self.charge(-1200)
        self.assertEqual(self.dev.commands[-1].power,1200)

    async def test_recent_queued_grant_crosses_boundary_and_clock_jump_revokes(self):
        await self.boot()
        self.wall=900*101-4.1
        await self.c._lock.acquire()
        task=asyncio.create_task(self.c.async_set_setpoint(1700))
        await asyncio.sleep(0)
        self.wall+=6;self.mono+=6
        self.c._lock.release()
        await task
        await self.c.async_set_mode("on")
        self.assertTrue(self.dev.hardware_on)
        await self.charge()
        self.wall-=901
        await self.c._watchdog(None)
        self.assertFalse(self.dev.hardware_on)

    async def test_handover_preserves_charge_discharge_and_rest(self):
        for watts in (-1000,0,3200):
            await self.boot()
            self.wall=900*101-3.3
            await self.charge(watts)
            self.assertTrue(self.dev.hardware_on)
            self.assertEqual(self.dev.commands[-1].power,-watts)
            count=len(self.dev.commands)
            self.wall+=5; self.mono+=5
            await self.c._watchdog(None)
            self.assertTrue(self.dev.hardware_on)
            self.assertEqual(len(self.dev.commands),count)
            await self.c.async_set_setpoint(watts)
            self.assertEqual(self.dev.commands[-1].power,-watts)
            self.assertEqual(self.dev.commands[-1].duration,22)

    async def test_expiry_clock_independent_of_wall(self):
        await self.boot()
        await self.charge()
        self.mono+=27
        await self.c.async_set_mode("on")
        self.assertFalse(self.dev.hardware_on)

    async def test_neutral_handover_crosses_boundary_without_stop_or_implicit_renewal(self):
        await self.boot()
        self.wall = 900*101-8
        await self.charge(0)
        self.assertEqual(self.dev.commands[-1], Dispatch(power=0,target_soc=70,duration=22))
        count = len(self.dev.commands)
        self.wall += 10; self.mono += 10
        await self.c._watchdog(None)
        self.assertTrue(self.dev.hardware_on)
        self.assertEqual(len(self.dev.commands),count)
        # A fresh next-quarter action can take over without returning to auto.
        await self.c.async_set_setpoint(-400)
        self.assertEqual(self.dev.commands[-1].power,400)
        self.assertEqual(self.dev.commands.count("stop"),1)  # boot only

    async def test_neutral_hold_expires_and_clock_jumps_revoke_it(self):
        for wall_jump, mono_jump in ((26,26),(0,26),(901,1),(-1,1)):
            with self.subTest(wall=wall_jump,mono=mono_jump):
                await self.boot()
                self.wall = 900*101-8
                await self.charge(0)
                self.wall += wall_jump; self.mono += mono_jump
                await self.c._watchdog(None)
                self.assertFalse(self.dev.hardware_on)

    async def test_expired_queued_request_cannot_obtain_new_lease(self):
        await self.boot()
        await self.c._lock.acquire()
        task=asyncio.create_task(self.c.async_set_setpoint(1700))
        await asyncio.sleep(0)
        self.wall+=26;self.mono+=26
        self.c._lock.release()
        await task
        await self.c.async_set_mode("on")
        self.assertFalse(self.dev.hardware_on)

    async def test_uncertain_command_ack_blocks_all_writes_until_release(self):
        await self.boot()
        self.dev.write_error=True
        with self.assertRaises(HAError):
            await self.charge()
        with self.assertRaises(HAError):
            await self.c.async_set_setpoint(100)
        self.assertTrue(self.dev.hardware_on)
        await self.c._watchdog(None)
        self.assertFalse(self.dev.hardware_on)
        self.dev.write_error=False
        await self.charge(-300)
        self.assertEqual(self.dev.commands[-1].target_soc,10)

    async def test_shutdown_revokes_already_queued_permission(self):
        await self.boot()
        await self.charge()
        await self.c._lock.acquire()
        queued=asyncio.create_task(self.c.async_set_setpoint(2000))
        await asyncio.sleep(0)
        shutdown=asyncio.create_task(self.c.async_shutdown())
        await asyncio.sleep(0)
        self.c._lock.release()
        with self.assertRaises(HAError):
            await queued
        await shutdown
        with self.assertRaises(HAError):
            await self.charge()
        self.assertFalse(self.dev.hardware_on)
        self.assertNotIn(2000,[abs(c.power) for c in self.dev.commands if c!="stop"])

    async def test_shutdown_releases_before_modbus_closes_its_connection(self):
        # Core registers Modbus's stop listener while acquiring the unit,
        # before the VitaPower controller starts. Their STOP listeners race.
        self.hass.bus.async_listen_once("homeassistant_stop", self.dev.async_close)
        await self.boot()
        await self.charge()
        await self.hass.async_stop()
        self.assertEqual(self.dev.commands[-2:], ["stop", "close"])
        self.assertFalse(self.dev.hardware_on)
        self.assertFalse(self.c._release_pending)
        with self.assertRaises(HAError):
            await self.charge()

    async def test_unload_after_confirmed_shutdown_does_not_reopen_closed_connection(self):
        self.hass.bus.async_listen_once("homeassistant_stop", self.dev.async_close)
        await self.boot()
        await self.charge()
        await self.hass.async_stop()
        before=list(self.dev.commands)
        await self.c.async_shutdown()
        self.assertEqual(self.dev.commands, before)

    async def test_auto_queued_behind_shutdown_reuses_the_confirmed_release(self):
        await self.boot()
        await self.charge()
        await self.c._lock.acquire()
        shutdown=asyncio.create_task(self.c.async_shutdown())
        await asyncio.sleep(0)
        auto=asyncio.create_task(self.c.async_set_mode("auto"))
        await asyncio.sleep(0)
        before=self.dev.commands.count("stop")
        self.c._lock.release()
        await asyncio.gather(shutdown,auto)
        self.assertEqual(self.dev.commands.count("stop"), before+1)
        self.assertFalse(self.c._release_pending)

    async def test_failed_shutdown_release_is_reported_and_stays_unconfirmed(self):
        await self.boot()
        await self.charge()
        self.dev.refuse_to_release=True
        with self.assertLogs(ctrl.__name__, level="WARNING") as captured:
            await self.hass.async_stop()
        self.assertTrue(any("release" in line for line in captured.output))
        self.assertTrue(self.c._release_pending)
        with self.assertRaises(HAError):
            await self.charge()
        # A failed attempt may still be retried before the transport closes.
        self.dev.refuse_to_release=False
        await self.c.async_shutdown()
        self.assertFalse(self.c._release_pending)

    async def test_shutdown_job_is_removed_when_config_entry_unloads(self):
        await self.boot()
        self.assertEqual(len(self.hass.shutdown_jobs), 1)
        for remove in self.unload_callbacks:
            if remove is not None:
                remove()
        self.assertEqual(self.hass.shutdown_jobs, [])

    async def test_auto_cancels_queued_power_change(self):
        await self.boot()
        await self.charge()
        await self.c._lock.acquire()
        queued=asyncio.create_task(self.c.async_set_setpoint(-500))
        await asyncio.sleep(0)
        stop=asyncio.create_task(self.c.async_set_mode("auto"))
        await asyncio.sleep(0)
        self.c._lock.release()
        with self.assertRaises(HAError):
            await queued
        await stop
        self.assertEqual((self.c.mode,self.c.setpoint),("auto",0))
        self.assertFalse(self.dev.hardware_on)

    async def test_zero_uses_present_soc_and_ttl(self):
        await self.boot()
        await self.charge(0)
        self.assertEqual(self.dev.commands[-1],Dispatch(power=0,target_soc=70,duration=22))

if __name__=="__main__":
    unittest.main()
