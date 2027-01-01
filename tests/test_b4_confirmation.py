"""Single-write dispatch timing on the real embedded driver and an isolated unit."""
import asyncio
from importlib import import_module
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from modbus_connection import ModbusError
import test_embedded_driver as embedded
from test_public_transport import Refused


class Confirmation(IsolatedAsyncioTestCase):
    def setUp(self):
        self.fx = embedded.EmbeddedDriver()
        self.fx.addCleanup = self.addCleanup
        self.fx.setUp()
        self.control = import_module(embedded.MODULE + ".control")
        self.managed = import_module(embedded.MODULE + ".managed")

    async def start(self):
        f, unit, bus, wall, clock = await self.fx._owned_house("Automatisch", grid=1270)
        self.f, self.c, self.unit, self.bus, self.wall, self.clock = f, f.ctrl, unit, bus, wall, clock
        f.states["sensor.renamed"].attributes["minimum_pct"] = 20
        await self.c.async_set_setpoint(-1270)
        f.nom_sample(670, ac=1270)
        self.fx._fresh_house_sample(f, wall, clock)
        self.assertEqual(unit.words, [1, 0, 33270, 0, 32000, 2, 50, 0, 21])
        self.read, self.write = unit.read_holding_registers, unit.write_registers
        self.start_at = clock.return_value
        self.reads = len(unit.reads)
        self.writes = len(unit.writes)

    def advance(self, seconds):
        self.wall.return_value += seconds
        self.clock.return_value += seconds

    async def replay(self, *, ack=.9477, pre=.6697, write=1.4446, change=None, watts=-1400):
        # b3 timing, in seconds. Simulate both clocks and the loop's absolute
        # deadline. The FC03 and FC16 are actual memory-unit calls. No extra
        # AC or battery sample can arrive while the bus lock is held.
        async def delayed_read(address, count):
            if self.bus.submit_step == "pre_read" and len(self.unit.reads) == self.reads:
                self.advance(pre)
            if self.bus.submit_step == "readback":
                self.advance(ack)
                if change:
                    change()
            return await self.read(address, count)

        async def delayed_write(address, words):
            if words[0]:
                self.advance(write)
            await self.write(address, words)

        original = self.managed.permit
        def checked(ctrl, power, **kwargs):
            if self.bus.submit_step == "second_permit":
                self.advance(.0013)
            return original(ctrl, power, **kwargs)

        self.unit.read_holding_registers = delayed_read
        self.unit.write_registers = delayed_write
        # Keep an already active poll ahead of this writer. Once admitted,
        # nobody else can claim the bus until the one verification completes.
        loop = asyncio.get_running_loop()
        base = loop.time()
        with (patch.object(loop, "time", lambda: base + (self.clock() - self.start_at)),
              patch.object(loop, "slow_callback_duration", 10),
              patch.object(self.managed, "permit", checked)):
            async with self.bus._io:
                task = asyncio.create_task(self.c.async_set_setpoint(watts))
                await asyncio.sleep(0)
                self.assertEqual(self.bus.submit_step, "bus_wait")
                self.advance(.3257)
            await task

    def assert_released(self, *, initial="confirmed"):
        self.assertEqual([words[0] for _, words in self.unit.writes[self.writes:]], [1, 0])
        self.assertEqual((self.bus.owned, self.bus.pending, self.bus.last_ack_command), (None,) * 3)
        self.assertEqual((self.bus.accepted, self.bus.released, self.c.dispatch_failures), (2, 1, 1))
        self.assertEqual(self.unit.words[0], 0)
        self.assertFalse(self.c._release_pending)
        self.assertIsNone(self.c._write_timer)
        self.assertEqual(self.c.recent_dispatch_events[-1]["release"], initial)

    async def test_b3_phases_keep_one_write_one_confirmation_and_original_lease(self):
        await self.start()
        await self.replay()
        self.assertEqual(self.unit.words, [1, 0, 33400, 0, 32000, 2, 50, 0, 21])
        self.assertEqual(self.unit.reads[self.reads:], [(0x0880, 9)] * 2)
        self.assertEqual(len(self.unit.writes), self.writes + 1)
        self.assertEqual(self.bus.owned, tuple(self.unit.words))
        self.assertIsNone(self.bus.pending)
        self.assertIsNone(self.c._write_timer)
        self.assertEqual(self.c._expires, self.start_at + 25)
        self.assertIs(self.f.device.dispatch_command, self.bus.last_ack_command)
        self.assertEqual((self.bus.accepted, self.bus.released, self.c.dispatch_failures), (3, 0, 0))
        trace = self.bus.dispatch_trace.diagnostics()
        row = trace["recent"][-1]
        self.assertEqual([row[k] for k in ("bus_wait_ms", "pre_read_ms", "checks_ms",
                                           "write_ms", "readback_ms", "late_ack_ms")],
                         [325.7, 669.7, 1.3, 1444.6, 947.7, 389.0])
        self.assertEqual(trace["counters"]["late_ack_accepted"], 1)
        self.advance(22)
        await self.c._watchdog(None)
        self.assertEqual((self.bus.released, self.bus.owned), (1, None))

    async def test_fast_ack_keeps_original_deadline_and_no_third_permit(self):
        await self.start()
        await self.replay(ack=.12)
        self.assertNotIn("late_ack_ms", self.bus.dispatch_trace.recent[-1])
        self.assertEqual((self.bus.last_ack_power, self.bus.released), (-1400, 0))

    async def test_matched_late_zero_remains_zero(self):
        await self.start()
        await self.replay(watts=0)
        self.assertEqual((self.bus.last_ack_power, self.bus.released), (0, 0))
        self.assertEqual(self.unit.words[0:3], [1, 0, 32000])

    async def test_late_reply_does_not_override_live_safety_or_authority(self):
        for case in ("fault", "disabled", "invalid_ac", "stale_p1", "voltage", "headroom",
                     "alarm", "identity", "limit", "soc", "session", "mode", "revoked",
                     "expired", "new_target", "plan", "offline", "new_request"):
            with self.subTest(case=case):
                await self.start()
                f = self.f

                def change():
                    match case:
                        case "fault": f.device.inverter.fault = 1
                        case "disabled": f.states["input_boolean.vp_control_enabled"].state = "off"
                        case "invalid_ac": f.readings.available.discard("inverter")
                        case "stale_p1": f.states["sensor.vp_grid_power"].attributes["source_reported_ts"] -= 5
                        case "voltage": f.states["sensor.vp_voltage"].state = "160"
                        case "headroom": f.states["sensor.vp_grid_current"].state = "28"
                        case "alarm": f.device.battery.warning = 1
                        case "identity": f.device.identity.serial_number = "other"
                        case "limit": f.battery.max_discharge_power = 1300
                        case "soc": f.battery.soc = 20
                        case "session": f.states["input_text.vp_release_session"].state = "unknown"
                        case "mode": f.states["input_select.vp_mode"].state = "Stand-by"
                        case "revoked": self.c._clear()
                        case "expired": self.c._operation_end = self.wall.return_value
                        case "new_target": f.device.settings.discharge_cutoff_soc = 21
                        case "plan": f.plan.attributes["slots"][0]["power_w"] = -100
                        case "offline": f.device.inverter.work_mode = 0
                        case "new_request": self.c.setpoint = -300

                with self.assertRaises(Refused):
                    await self.replay(change=change)
                self.assert_released()
                self.assertEqual(self.bus.dispatch_trace.counters["late_ack_failed"], 1)

    async def test_shortened_four_second_grant_does_not_get_extra_ack_time(self):
        await self.start()
        # A real waiting grant may have much less than 25 s remaining.
        def shorten():
            self.unit.before_read = None
            self.c._expires = self.start_at + 8
        self.unit.before_read = shorten
        with self.assertRaises(Refused):
            await self.replay()
        self.assertEqual(self.unit.writes[self.writes][1][8], 4)
        self.assert_released()

    async def test_neither_pre_read_nor_write_nor_readback_can_run_unbounded(self):
        for stage, delay in (("pre", 3), ("write", 2.1), ("ack", 1.01)):
            with self.subTest(stage=stage):
                await self.start()
                with self.assertRaises(Refused):
                    await self.replay(**{stage: delay})
                if stage == "pre":
                    self.assertEqual([w[0] for _, w in self.unit.writes[self.writes:]], [0])
                    self.assertEqual((self.bus.released, self.bus.owned), (1, None))
                else:
                    self.assert_released()

    async def test_unusable_readback_fails_even_if_release_read_matches(self):
        for case in ("short", "mismatch", "timeout", "link", "invalid"):
            with self.subTest(case=case):
                await self.start()
                normal = self.read

                async def fault(address, count):
                    words = await normal(address, count)
                    if self.bus.submit_step == "readback":
                        if case == "timeout":
                            raise TimeoutError
                        if case == "link":
                            raise ModbusError("offline")
                        if case == "short":
                            return words[:-1]
                        words[6] = True if case == "invalid" else 49
                    return words
                self.read = fault
                with self.assertRaises(Refused):
                    await self.replay()
                self.assert_released()

    async def test_foreign_command_is_neither_adopted_nor_stopped(self):
        await self.start()
        with self.assertRaises(Refused):
            await self.replay(change=lambda: self.unit.words.__setitem__(8, 16))
        self.assertEqual(len(self.unit.writes), self.writes + 1)
        self.assertEqual((self.bus.owned, self.bus.pending, self.bus.released), (None, None, 0))
        self.assertTrue(self.c._release_pending)
        self.assertEqual(self.unit.words[8], 16)

    async def test_failed_stop_blocks_further_commands_until_confirmed(self):
        await self.start()
        normal = self.write

        async def fault(address, words):
            if not words[0]:
                raise ModbusError("offline")
            await normal(address, words)

        self.write = fault
        with self.assertRaises(Refused):
            await self.replay(change=lambda: setattr(self.f.device.system, "fault", 1))
        self.assertTrue(self.c._release_pending)
        self.assertIsNotNone(self.bus.pending)
        with self.assertRaises(Refused):
            await self.c.async_set_setpoint(-1400)
        self.assertEqual(len(self.unit.writes), self.writes + 1)
        self.unit.write_registers = normal
        await self.c._watchdog(None)
        self.assert_released(initial="pending")

    async def test_real_timer_cancels_a_stalled_confirmation_and_releases(self):
        await self.start()
        cancelled = asyncio.Event()

        async def stalled(address, count):
            if self.bus.submit_step == "readback":
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
            return await self.read(address, count)

        self.unit.read_holding_registers = stalled
        with (patch.object(self.control, "WRITE_TIMEOUT", .10),
              patch.object(self.control, "ACK_WINDOW", .20), self.assertRaises(Refused)):
            await self.c.async_set_setpoint(-1400)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(self.c.last_failure_substage, "readback")
        self.assert_released()

    async def test_real_timer_and_single_bus_prevent_interleaving_during_ack(self):
        await self.start()
        verifying = asyncio.Event()
        proceed = asyncio.Event()

        async def delayed(address, count):
            if self.bus.submit_step == "readback" and address == 0x0880:
                verifying.set()
                await proceed.wait()
            return await self.read(address, count)

        self.unit.read_holding_registers = delayed
        with (patch.object(self.control, "WRITE_TIMEOUT", .12),
              patch.object(self.control, "ACK_WINDOW", 1)):
            async with asyncio.timeout(2), asyncio.TaskGroup() as group:
                request = group.create_task(self.c.async_set_setpoint(-1400))
                await verifying.wait()
                poll = group.create_task(self.bus.read_holding_registers(0x0400, 1))
                await asyncio.sleep(.16)
                self.assertFalse(request.done() or poll.done())
                self.assertEqual(self.bus.last_ack_power, -1270)
                self.assertEqual(self.unit.reads[self.reads:], [(0x0880, 9)])
                proceed.set()
        self.assertEqual(self.unit.reads[self.reads:], [(0x0880, 9), (0x0880, 9), (0x0400, 1)])
        self.assertEqual((self.bus.last_ack_power, self.bus.released), (-1400, 0))
        self.assertEqual(self.bus.dispatch_trace.counters["late_ack_accepted"], 1)

    async def test_cancellation_never_promotes_a_pending_command(self):
        await self.start()
        verifying = asyncio.Event()

        async def delayed(address, count):
            if self.bus.submit_step == "readback":
                verifying.set()
                await asyncio.Event().wait()
            return await self.read(address, count)

        self.unit.read_holding_registers = delayed
        async with asyncio.timeout(2):
            request = asyncio.create_task(self.c.async_set_setpoint(-1400))
            await verifying.wait()
            request.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await request
        self.assertTrue(self.c._release_pending)
        self.assertEqual(self.bus.last_ack_power, -1270)
        self.assertIsNotNone(self.bus.pending)
        self.assertIsNone(self.c._write_timer)
        await self.c._watchdog(None)
        self.assert_released(initial="pending")

    async def test_explicit_release_during_write_uses_one_verified_stop(self):
        await self.start()
        writing, proceed = asyncio.Event(), asyncio.Event()

        async def delayed(address, words):
            await self.write(address, words)
            if words[0]:
                writing.set()
                await proceed.wait()

        self.unit.write_registers = delayed
        async with asyncio.timeout(2):
            request = asyncio.create_task(self.c.async_set_setpoint(-1400))
            await writing.wait()
            release = asyncio.create_task(self.c.async_set_mode("auto"))
            await asyncio.sleep(0)
            self.assertTrue(self.c._release_pending)
            proceed.set()
            with self.assertRaises(Refused):
                await request
            await release
        self.assert_released()
        self.assertEqual(self.unit.reads[self.reads:], [(0x0880, 9)] * 3 + [(0x0880, 1)])
