"""Offline regression. Real driver code, no sockets, synthetic clock and inverter."""
import asyncio
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
import test_b1_idle_wake as idle
from test_public_transport import Refused


class SlowZero(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        case = self.case = idle.IdleWakeTests()
        case.addCleanup = self.addCleanup
        case.setUp()
        await case.asleep()
        self.c, self.b, self.u = case.ctrl, case.bus, case.unit
        self.c.device.battery.dc_power = 0
        self.seen = self.b.last_seen
        self.cmd = self.b.last_ack_command
        self.reads, self.writes = len(self.u.reads), len(self.u.writes)

    def advance(self, s):
        self.case.clock.return_value += s
        self.case.wall.return_value += s

    async def run_zero(self, *, age=4.7311, pre=1.8986, ack=1.0008, change=None, writing=.1341):
        # Simulated readback delay is an injected lower bound, not a claim that
        # a response was received. The original transaction had no valid ACK.
        self.case.sample(age)
        saved_read, saved_write = self.u.read_holding_registers, self.u.write_registers
        async def read(addr, count):
            if self.b.submit_step == "pre_read" and len(self.u.reads) == self.reads:
                self.advance(pre)
                if change:
                    change()
            elif self.b.submit_step == "readback":
                self.advance(ack)
            return await saved_read(addr, count)

        async def write(addr, words):
            if words[0]:
                self.advance(writing)
            await saved_write(addr, words)

        loop = asyncio.get_running_loop()
        origin, tick = loop.time(), self.case.clock()
        with (patch.object(self.u, 'read_holding_registers', read),
              patch.object(self.u, 'write_registers', write),
              patch.object(loop, "time", lambda: origin + (self.case.clock() - tick)),
              patch.object(loop, "slow_callback_duration", 10)):
            async with self.b._io:
                task = asyncio.create_task(self.c.async_set_setpoint(0))
                await asyncio.sleep(0)
                self.advance(.0111)
            await task

    def check_deferred(self):
        self.assertEqual(len(self.u.reads) - self.reads, 1)
        self.assertEqual(len(self.u.writes), self.writes)
        self.assertEqual((self.b.accepted, self.b.released, self.b.rejected), (2, 0, 0))
        self.assertEqual(self.b.owned, tuple(self.u.words))
        self.assertIsNone(self.b.pending)
        self.assertIs(self.b.last_seen, self.seen)
        self.assertIs(self.b.last_ack_command, self.cmd)
        self.assertIs(self.c.device.dispatch_command, self.cmd)
        self.assertLessEqual(self.c._expires, self.seen[0] + self.cmd.duration)
        self.assertEqual(self.b.dispatch_trace.recent[-1]["outcome"], "deferred_zero")
        self.assertFalse(self.b.dispatch_trace.recent[-1]["write_attempted"])
        self.assertEqual(self.b.dispatch_trace.counters["deferred_zero"], 1)
        self.assertEqual(self.b.dispatch_trace.recent[-1]["since_ack_ms"], 6640.8)
        self.assertEqual(self.c.dispatch_failures, 0)

    async def test_slow_pre_read_preserves_the_original_hold_then_fresh_renewal(self):
        await self.run_zero()
        self.check_deferred()
        self.case.sample(1)
        await self.c.async_set_setpoint(0)
        self.assertEqual((len(self.u.writes) - self.writes, self.b.released), (1, 0))
        self.assertEqual((self.b.last_ack_power, self.b.last_ack_command.duration), (0, 21))
        self.assertIsNot(self.b.last_seen, self.seen)
        self.assertIsNone(self.c._write_timer)

    async def test_without_new_ha_command_watchdog_only_releases(self):
        await self.run_zero()
        self.check_deferred()
        self.case.sample(11)
        await self.c._watchdog(None)
        self.assertEqual([w[0] for _, w in self.u.writes[self.writes:]], [0])
        self.assertEqual((self.b.released, self.b.owned), (1, None))

    async def test_normal_latency_still_writes_and_verifies(self):
        await self.run_zero(pre=.08, ack=.12)
        self.assertEqual((self.b.accepted, self.b.released), (3, 0))
        self.assertEqual(len(self.u.reads) - self.reads, 2)
        self.assertEqual(self.b.dispatch_trace.recent[-1]['outcome'], 'accepted')

    async def test_real_missing_ack_after_write_still_releases(self):
        with self.assertRaises(Refused):
            await self.run_zero(pre=.08, ack=3.1)
        self.assertEqual([w[0] for _, w in self.u.writes[self.writes:]], [1, 0])
        self.assertEqual(self.c.last_failure_substage, 'readback')

    async def test_device_alarm_at_second_check_still_stops(self):
        with self.assertRaises(Refused):
            await self.run_zero(change=lambda: setattr(self.c.device.inverter, 'fault', 1))
        self.assertEqual([w[0] for _, w in self.u.writes[self.writes:]], [0])

    async def test_foreign_command_untouched(self):
        with self.assertRaises(Refused):
            await self.run_zero(change=lambda: self.u.words.__setitem__(2, 32100))
        self.assertEqual(len(self.u.writes), self.writes)
        self.assertEqual(self.u.words[2], 32100)

    async def test_low_remaining_time_is_not_deferred(self):
        await self.run_zero(age=10, ack=.13)
        self.assertEqual(self.b.accepted, 3)

    async def test_high_dc_is_not_deferred(self):
        self.c.device.battery.dc_power = 100
        await self.run_zero(ack=.1)
        self.assertEqual(self.b.accepted, 3)

    async def test_grid_draw_while_online_is_not_sleep(self):
        self.c.device.inverter.work_mode = 1
        self.c.device.inverter.ac_power = -16
        await self.run_zero(ack=.13)
        self.assertEqual(self.b.accepted, 3)

    async def test_active_plan_is_not_deferred(self):
        self.case.row.update(power_w=1600, band="low")
        await self.run_zero(ack=.13)
        self.assertEqual(self.b.accepted, 3)

    async def test_second_delayed_tick_cannot_defer_the_same_short_hold_again(self):
        await self.run_zero()
        self.check_deferred()
        self.reads = len(self.u.reads)
        await self.run_zero(age=1, ack=.13)
        self.assertEqual((self.b.accepted, self.b.released), (3, 0))
        self.assertEqual(self.b.dispatch_trace.counters['deferred_zero'], 1)
        self.assertEqual(self.b.dispatch_trace.recent[-1]["since_ack_ms"], 9550.5)

    async def test_just_entered_sleep_is_not_deferred(self):
        self.c.device.inverter.work_mode = 7
        await self.run_zero(ack=.12, change=lambda: setattr(self.c.device.inverter, 'work_mode', 0))
        self.assertEqual(self.b.accepted, 3)

    async def test_changed_target_is_not_deferred(self):
        self.c.device.battery.soc -= .8
        await self.run_zero(ack=.13)
        self.assertEqual(self.b.accepted, 3)

    async def test_unchanged_hold_is_released_on_shutdown(self):
        await self.run_zero()
        self.check_deferred()
        await self.c.async_shutdown()
        self.assertEqual([w[0] for _, w in self.u.writes[self.writes:]], [0])

    async def test_slow_pre_read_itself_times_out(self):
        with self.assertRaises(Refused):
            await self.run_zero(pre=3.1)
        self.assertEqual([w[0] for _, w in self.u.writes[self.writes:]], [0])

    async def test_p1_failure_still_stops(self):
        def stale():
            self.case.f.states["sensor.vp_grid_power"].attributes["source_reported_ts"] -= 10
        with self.assertRaises(Refused):
            await self.run_zero(change=stale)
        self.assertEqual([w[0] for _, w in self.u.writes[self.writes:]], [0])

    async def test_online_late_ack_at_0354_cannot_be_assumed(self):
        self.c.device.inverter.work_mode = 1
        self.c.device.inverter.ac_power = -16
        with self.assertRaises(Refused):
            await self.run_zero(pre=.870, writing=.950, ack=1.170)
        self.assertEqual([w[0] for _, w in self.u.writes[self.writes:]], [1, 0])
        self.assertEqual(self.c.last_failure_substage, "readback")
