"""First fresh demand after a verified sleeping Core transfer. Simulated bus only."""
import unittest
import test_zero_restart as zero
from test_public_transport import Refused


class RestartDemand(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = zero.ZeroRestart.asyncSetUp
    outgoing = zero.ZeroRestart.outgoing
    receipt = zero.ZeroRestart.receipt
    incoming = zero.ZeroRestart.incoming

    async def after_boot(self, plan=-65, request=-450, gap=154.35, grid=450):
        ctrl = await self.incoming(112)
        self.case.row.update(power_w=plan, band="middle" if plan < 0 else "low",
                             forecast_net_w=340)
        self.f.add("sensor.vp_control_advice", request)
        self.case.sample(gap - 112, grid)
        return ctrl

    async def test_first_demand_after_sleep_1103(self):
        ctrl = await self.after_boot()
        await ctrl.async_set_setpoint(-450)
        self.assertEqual((ctrl.dispatch_failures, self.bus.rejected, self.bus.released), (0, 0, 1))
        self.assertTrue(ctrl._wake.released)
        self.assertEqual(ctrl.entry.runtime_data["zero_restart_status"]["stage"], "wake_released")
        self.assertIsNone(ctrl.zero_handoff)
        self.assertEqual([w[0] for _, w in self.unit.writes[self.before:]], [1, 0])
        # Only the current plan may make a new request once online.
        self.assertIsNone(self.bus.last_ack_command)
        self.assertIsNone(self.bus.pending)
        for elapsed, mode in [(1, 0), (4, 5), (4, 7)]:
            self.case.sample(elapsed, 450)
            self.f.device.inverter.work_mode = mode
            await ctrl.async_set_setpoint(0)
            self.assertEqual(len(self.unit.writes), self.before + 2)
        self.case.sample(3, 455)
        self.f.device.inverter.work_mode = 1
        await ctrl._watchdog(None)
        self.assertEqual(len(self.unit.writes), self.before + 2)
        await ctrl.async_set_setpoint(0)
        await ctrl.async_set_mode("on")
        self.assertEqual(self.bus.last_ack_power, 0)
        self.assertLessEqual(self.bus.last_ack_command.duration, 21)
        self.case.sample(1, 455)
        self.f.add("sensor.vp_control_advice", -360)
        await ctrl.async_set_setpoint(-360)
        self.assertEqual(self.bus.last_ack_power, -360)
        self.assertTrue(1 <= self.bus.last_ack_command.duration <= 21)
        self.assertEqual(self.bus.released, 1)
        self.assertEqual([w[2] for _, w in self.unit.writes[self.before:]], [32000, 32000, 32000, 32360])

    async def test_charging_plan_after_restart(self):
        ctrl = await self.after_boot(1200, 1200)
        await ctrl.async_set_setpoint(1200)
        self.assertEqual((ctrl.dispatch_failures, self.bus.rejected, self.bus.released), (0, 0, 1))
        self.assertTrue(ctrl._wake.released)
        self.assertEqual(ctrl.entry.runtime_data["zero_restart_status"]["stage"], "wake_released")
        self.assertIsNone(ctrl.zero_handoff)
        self.assertEqual([w[0] for _, w in self.unit.writes[self.before:]], [1, 0])
        self.assertIsNone(self.bus.last_ack_power)

    async def test_first_stays_idle_without_stop(self):
        ctrl = await self.after_boot(0, 0)
        await ctrl.async_set_setpoint(0)
        self.assertEqual((self.bus.released, ctrl.dispatch_failures), (0, 0))
        self.assertEqual([w[0] for _, w in self.unit.writes[self.before:]], [1, 1])
        self.assertEqual(self.bus.last_ack_power, 0)
        self.assertTrue(1 <= self.bus.last_ack_command.duration <= 21)
        self.assertIsNone(ctrl.zero_handoff)
        self.assertEqual(ctrl.entry.runtime_data["zero_restart_status"]["stage"], "resumed")

    async def test_first_online_during_reread_defer_no_stop(self):
        ctrl = await self.after_boot()
        hold, seen = ctrl.zero_handoff, self.bus.last_seen
        def online():
            self.unit.before_read = None
            self.f.device.inverter.work_mode = 1
        self.unit.before_read = online
        await ctrl.async_set_setpoint(-450)
        self.assertEqual((self.bus.released, ctrl.dispatch_failures), (0, 0))
        self.assertIs(ctrl.zero_handoff, hold)
        self.assertIs(self.bus.last_seen, seen)
        self.assertEqual(ctrl.setpoint, 0)
        self.assertEqual(len(self.unit.writes), self.before + 1)
        self.case.sample(1, 455)
        await ctrl.async_set_setpoint(0)
        self.assertIsNone(ctrl.zero_handoff)
        self.assertTrue(1 <= self.bus.last_ack_command.duration <= 21)
        self.assertEqual(self.bus.released, 0)

    async def test_peak_fades_before_second_permit(self):
        ctrl = await self.after_boot(0, -850, grid=1190)
        hold, seen = ctrl.zero_handoff, self.bus.last_seen
        def fade():
            self.unit.before_read = None
            self.case.sample(0, 340)
        self.unit.before_read = fade
        await ctrl.async_set_setpoint(-850)
        self.assertIs(ctrl.zero_handoff, hold)
        self.assertIs(self.bus.last_seen, seen)
        self.assertEqual((self.bus.released, ctrl.dispatch_failures), (0, 0))
        self.assertEqual(len(self.unit.writes), self.before + 1)
        self.assertIsNone(ctrl._wake)
        self.assertEqual(ctrl.setpoint, 0)

    async def test_unrelated_command_is_not_stopped(self):
        ctrl = await self.after_boot()
        def other():
            self.unit.before_read = None
            self.unit.words[2] += 10
        self.unit.before_read = other
        with self.assertRaises(Refused):
            await ctrl.async_set_setpoint(-450)
        self.assertIsNone(ctrl.zero_handoff)
        self.assertEqual(len(self.unit.writes), self.before + 1)
        self.assertEqual(self.unit.words[2], 32010)
        self.assertIsNone(self.bus.owned)

    async def test_loss_of_safety_between_checks(self):
        ctrl = await self.after_boot()
        def alarm():
            self.unit.before_read = None
            self.f.device.inverter.fault = 1
        self.unit.before_read = alarm
        with self.assertRaises(Refused):
            await ctrl.async_set_setpoint(-450)
        self.assertEqual(ctrl.last_failure_kind, "hardware alarm")
        self.assertIsNone(ctrl.zero_handoff)
        self.assertEqual([w[0] for _, w in self.unit.writes[self.before:]], [1, 0])
        self.assertIsNone(self.bus.last_ack_command)

    async def test_time_expires_during_second_check(self):
        ctrl = await self.after_boot(gap=154)
        def expire():
            self.unit.before_read = None
            self.case.sample(446, 455)
        self.unit.before_read = expire
        with self.assertRaises(Refused):
            await ctrl.async_set_setpoint(-450)
        self.assertIsNone(ctrl.zero_handoff)
        self.assertEqual([w[0] for _, w in self.unit.writes[self.before:]], [1, 0])
        self.assertIsNone(self.bus.last_ack_command)

    async def test_explicit_release_when_paused(self):
        ctrl = await self.after_boot()
        await ctrl.async_set_mode("auto")
        self.assertEqual([w[0] for _, w in self.unit.writes[self.before:]], [1, 0])
        self.assertIsNone(ctrl.zero_handoff)
        self.assertIsNone(self.bus.last_ack_command)
        self.assertEqual((self.bus.released, ctrl.dispatch_failures), (1, 0))

    async def test_shutdown_without_new_preparation_releases(self):
        ctrl = await self.after_boot()
        self.c.hass.is_stopping = True
        await ctrl._shutdown()
        await ctrl.async_shutdown()
        self.assertEqual([w[0] for _, w in self.unit.writes[self.before:]], [1, 0])
        self.assertEqual(self.bus.released, 1)
        self.assertIsNone(ctrl.zero_handoff)

    async def test_cancelled_reread_cannot_leave_live_restart_proof(self):
        from asyncio import CancelledError
        ctrl = await self.after_boot()
        def cancel():
            self.unit.before_read = None
            raise CancelledError
        self.unit.before_read = cancel
        with self.assertRaises(CancelledError):
            await ctrl.async_set_setpoint(-450)
        self.assertIsNone(ctrl.zero_handoff)
        self.assertTrue(ctrl._release_pending)
        self.assertEqual(len(self.unit.writes), self.before + 1)
        await ctrl._watchdog(None)
        self.assertEqual([w[0] for _, w in self.unit.writes[self.before:]], [1, 0])
        self.assertFalse(ctrl._release_pending)
        self.assertNotEqual(ctrl.entry.runtime_data["zero_restart_status"]["stage"], "wake_released")

    async def test_deferred_peak_does_not_restart_600_second_timer(self):
        ctrl = await self.after_boot(0, -850, grid=1190)
        seen, hold = self.bus.last_seen, ctrl.zero_handoff
        await ctrl.async_set_setpoint(-850)
        self.assertEqual(ctrl.recent_dispatch_events[-1]["kind"], "observe_peak")
        self.assertIs(ctrl.zero_handoff, hold)
        self.assertIs(self.bus.last_seen, seen)
        self.assertEqual(self.bus.released, 0)
        self.case.sample(446, 340)
        await ctrl._watchdog(None)
        self.assertIsNone(ctrl.zero_handoff)
        self.assertEqual([w[0] for _, w in self.unit.writes[self.before:]], [1, 0])
        self.assertEqual(self.bus.released, 1)

    async def test_no_plan_is_not_permission_to_wake(self):
        ctrl = await self.after_boot()
        self.f.plan.attributes["valid"] = False
        with self.assertRaises(Refused):
            await ctrl.async_set_setpoint(-450)
        self.assertIsNone(ctrl.zero_handoff)
        self.assertIsNone(self.bus.last_ack_command)
        self.assertEqual([w[0] for _, w in self.unit.writes[self.before:]], [1, 0])
        self.assertNotEqual(ctrl.entry.runtime_data["zero_restart_status"]["stage"], "wake_released")


class SleepingReference(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = zero.ZeroRestart.asyncSetUp
    outgoing = zero.ZeroRestart.outgoing
    receipt = zero.ZeroRestart.receipt
    incoming = zero.ZeroRestart.incoming

    async def test_resume_then_regular_proof(self):
        self.f.plan.attributes["plan_revision"] = "ab"*8
        ctrl = await self.incoming(112)
        ref = self.z.sleeping_reference(ctrl)
        self.assertEqual((ref["origin"], ref["revision"]), ("restart", "ab"*8))
        self.assertNotIn("power_w", ref)
        self.f.plan.attributes["plan_revision"] = "cd"*8
        await ctrl.async_set_setpoint(0)
        ref = self.z.sleeping_reference(ctrl)
        self.assertEqual((ref["origin"], ref["revision"]), ("regular", "cd"*8))
        self.assertEqual(self.bus.released, 0)
        ctrl.device.battery.dc_power = 1
        self.assertIsNone(self.z.sleeping_reference(ctrl))

    async def test_legacy_receipt_never_supplies_context(self):
        ctrl = await self.incoming(112)
        self.assertIsNone(self.z.sleeping_reference(ctrl))
        self.assertTrue(ctrl.zero_handoff.valid())

    async def test_nonzero_plan_never_becomes_a_rest_reference(self):
        self.f.plan.attributes["plan_revision"] = "ab"*8
        self.case.row["power_w"] = -10
        self.assertIsNone(self.z.sleeping_reference(self.c))
