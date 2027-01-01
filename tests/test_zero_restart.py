"""Driver-level sleeping zero transfer, including boot and a real short renewal."""
from importlib import import_module
from types import SimpleNamespace as NS
from unittest.mock import patch, AsyncMock
import unittest

import test_b1_idle_wake as idle
import test_embedded_driver as embedded
import test_public_limits as fixtures
import test_control as templates
from test_public_transport import Refused


class ZeroRestart(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.object(fixtures, "NOW", 1800000180))
        case = self.case = idle.IdleWakeTests()
        case.addCleanup = self.addCleanup
        case.setUp()
        await case.asleep()
        self.c, self.f, self.unit, self.bus = case.ctrl, case.f, case.unit, case.bus
        self.z = z = import_module(embedded.MODULE + ".zero_restart")
        self.enterContext(patch.object(z, "time", case.wall))
        self.enterContext(patch.object(z, "monotonic", case.clock))
        self.data = None

        async def save(data):
            self.data = data

        self.store = NS(async_save=save, async_load=AsyncMock(side_effect=lambda: self.data),
                        async_remove=AsyncMock(side_effect=lambda: setattr(self, "data", None)))
        self.enterContext(patch.object(z, "_store", return_value=self.store))
        self.c.hass.is_running, self.c.hass.is_stopping = True, False
        self.f.add("sensor.vp_control_advice", 0)
        self.f.add("sensor.vp_p1_status", "ok")
        self.c.device.battery.dc_power = 0
        self.c.entry.data["driver"].update(host="test.invalid", port=502, unit_id=85)
        self.c.entry.runtime_data.update(restart_panel=NS(closed=False, job=None))
        self.before = len(self.unit.writes)

    async def outgoing(self):
        await self.z.prepare(self.c)
        self.assertEqual(self.unit.words[:3], [1, 0, 32000])
        self.assertEqual(self.unit.words[7:], [0, 600])
        self.assertEqual(len(self.unit.writes), self.before + 1)
        await self.c.async_set_setpoint(0)
        self.c.hass.is_stopping = True
        await self.c._shutdown()
        await self.c.async_set_mode("auto")
        await self.c.async_shutdown()
        self.assertEqual(len(self.unit.writes), self.before + 1)
        self.assertEqual(self.bus.released, 0)

    async def receipt(self, gap=165):
        self.case.sample(gap)
        self.c.hass.is_stopping = False
        self.c.entry.runtime_data["driver"].settings.data.captured_s["settings"] = self.case.clock()
        words = self.unit.words
        self.c.device.dispatch = NS(active=True, power=words[2]-32000, mode=words[5],
                                    soc_target=round(words[6] * .4, 1), duration=words[8])
        return await self.z.consume(self.c.hass, self.c.entry, self.bus, self.c.device)

    async def incoming(self, gap):
        await self.outgoing()
        hold = await self.receipt(gap)
        self.assertIsNotNone(hold)
        self.assertIsNone(self.data)
        self.assertIsNone(await self.receipt(0))
        ctrl = type(self.c)(self.c.hass, self.c.entry, self.c.readings)
        self.bus.controller = self.c.entry.runtime_data["driver"].controller = self.f.ctrl = ctrl
        self.bus._forget_inactive()
        ctrl.device.dispatch_command = None
        self.z.accept(ctrl, hold, await self.bus._readback())
        ctrl.async_start()
        await ctrl.async_apply()
        await ctrl._watchdog(None)
        self.assertEqual((self.bus.released, len(self.unit.writes)), (0, self.before + 1))
        self.assertTrue(ctrl.zero_handoff.matches(ctrl, ctrl.device.dispatch_command))
        self.assertEqual(self.case.clock() - self.bus.last_seen[0], gap)
        return ctrl

    async def test_return_without_stop(self):
        ctrl = await self.incoming(165)
        await ctrl.async_set_setpoint(0)
        self.assertEqual((len(self.unit.writes), self.bus.released), (self.before + 2, 0))
        self.assertEqual(self.unit.words[:3], [1, 0, 32000])
        self.assertTrue(1 <= self.unit.words[8] <= 21)
        self.assertIsNone(ctrl.zero_handoff)
        self.assertEqual(ctrl.entry.runtime_data["zero_restart_status"]["stage"], "resumed")

    async def test_slow_boot(self):
        ctrl = await self.incoming(280)
        await ctrl.async_set_setpoint(0)
        self.assertLessEqual(self.unit.words[8], 21)
        self.assertEqual(self.bus.released, 0)

    async def test_expired(self):
        await self.outgoing()
        self.assertIsNone(await self.receipt(600))
        self.assertEqual(len(self.unit.writes), self.before + 1)

    async def test_changed_during_boot(self):
        await self.outgoing()
        hold = await self.receipt()
        self.unit.words[2] += 1
        with self.assertRaises(Refused):
            self.z.accept(self.c, hold, await self.bus._readback())
        self.assertEqual(len(self.unit.writes), self.before + 1)

    async def test_other_zero(self):
        await self.outgoing()
        self.unit.words[6] += 1
        self.assertIsNone(await self.receipt())
        self.assertEqual(len(self.unit.writes), self.before + 1)

    async def test_new_identity(self):
        await self.outgoing()
        self.c.entry.data["profile_revision"] += 1
        self.assertIsNone(await self.receipt())

    async def test_no_proof(self):
        self.assertIsNone(await self.receipt())
        self.assertEqual(len(self.unit.writes), self.before)

    async def test_bad_preconditions(self):
        for obj, name, value in (
            (self.c.device.battery, "dc_power", 1), (self.c.device.inverter, "ac_power", -1),
            (self.c.device.inverter, "work_mode", 1), (self.c.device.battery, "fault", 1),
            (self.c, "setpoint", 3200), (self.c, "setpoint", -3200),
            (self.bus, "last_ack_power", 100), (self.c, "_release_pending", True),
            (self.c.entry.runtime_data["restart_panel"], "job", {"active": True}),
            (self.f.states["sensor.vp_p1_status"], "state", "unavailable"),
            (self.f.states["input_select.vp_mode"], "state", "Laden")):
            with self.subTest(field=name), patch.object(obj, name, value), self.assertRaises(Refused):
                await self.z.prepare(self.c)
        self.assertEqual(len(self.unit.writes), self.before)

    async def test_changed_pre_read(self):
        self.unit.before_read = lambda: setattr(self.c.device.inverter, "ac_power", 90)
        with self.assertRaises(Refused):
            await self.z.prepare(self.c)
        self.assertEqual(len(self.unit.writes), self.before)

    async def test_cancelled_reboot_shortens_zero_and_removes_receipt(self):
        await self.z.prepare(self.c)
        self.case.sample(31)
        await self.c.async_set_setpoint(0)
        self.assertIsNone(self.data)
        self.assertEqual(self.unit.words[2], 32000)
        self.assertLessEqual(self.unit.words[8], 21)
        self.assertEqual(self.bus.released, 0)

    async def test_operator_stop_still_works(self):
        await self.z.prepare(self.c)
        await self.c.async_set_mode("auto")
        self.assertIsNone(self.data)
        self.assertEqual(self.unit.words[0], 0)
        self.assertEqual(self.bus.released, 1)

    async def test_storage_error_never_arms(self):
        self.store.async_save = AsyncMock(side_effect=OSError("test"))
        with self.assertRaises(OSError):
            await self.z.prepare(self.c)
        self.assertFalse(self.c.zero_handoff.preparing())
        self.assertIsNone(self.data)
        await self.c.async_set_setpoint(0)
        self.assertEqual(self.bus.released, 0)
        self.assertLessEqual(self.unit.words[8], 21)

    async def test_crossing_deadline_declined(self):
        for _ in range(26):
            self.case.sample(5)
            await self.c.async_set_setpoint(0)
        with self.assertRaises(Refused):
            await self.z.prepare(self.c)
        self.assertLessEqual(self.unit.words[8], 21)
        self.assertIsNone(self.data)

    async def test_changed_plan(self):
        self.case.row.update(power_w=3200)
        with self.assertRaises(Refused):
            await self.z.prepare(self.c)
        self.assertEqual(len(self.unit.writes), self.before)


class TemplateCheck(unittest.TestCase):
    def test_ownership_does_not_fake_a_neutral_dispatch(self):
        f = templates.CommissioningTest()
        f.setUp()
        f.prepare_recovery()
        for name, value in (("input_select.vp_mode", "Automatisch"),
                            ("input_boolean.vp_remote_owned", "on"),
                            ("input_boolean.vp_calibration_hold", "off"),
                            (f.hw["remote_active"], "on"), (f.hw["writer_select"], "on")):
            f.add(name, value)
        check = templates.as_function(templates.control_template(
            states=f.states, state_attr=f.states.attr).zero_handoff)
        writer = f.states[f.hw["writer_number"]]
        self.assertFalse(check(f.hw, f.now_s, verified=True))
        writer.attributes.update(zero_restart_until=f.now_s+350, zero_restart_phase="observed")
        self.assertTrue(check(f.hw, f.now_s, verified=True))
        self.assertFalse(f.neutral(f.hw, f.now_s))
        self.assertFalse(check(f.hw, f.now_s+350))
        writer.attributes["restored"] = True
        self.assertFalse(check(f.hw, f.now_s, verified=True))

    def test_return_is_paused_until_fresh_plan_and_recovery(self):
        f = templates.CommissioningTest()
        f.setUp()
        f.prepare_recovery()
        f.add("input_boolean.vp_calibration_hold", "off")
        row = f.prepare_l3_plan(power=0)
        row.update(band="middle", forecast_net_w=800)
        for name in ("input_boolean.vp_remote_owned", f.hw["remote_active"], f.hw["writer_select"]):
            f.states[name].state = "on"
        writer = f.states[f.hw["writer_number"]]
        writer.attributes.update(zero_restart_until=f.now_s+350, zero_restart_phase="observed")
        self.assertTrue(f.recovery_healthy(f.hw, f.now_s))
        self.assertFalse(f.neutral(f.hw, f.now_s))
        self.assertFalse(f.permitted(f.hw,f.now_s,"Automatisch",None,0,f.now_s))
        f.states["sensor.vp_plan"].attributes["valid"] = False
        self.assertFalse(f.recovery_healthy(f.hw, f.now_s))
