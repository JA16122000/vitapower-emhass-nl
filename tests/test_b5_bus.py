"""Measure existing lock users on a memory unit with an independent monotonic clock."""
import asyncio
from importlib import import_module
import json
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from modbus_connection import ModbusError
import test_embedded_driver as embedded


class BusTiming(IsolatedAsyncioTestCase):
    def setUp(self):
        self.lab = embedded.EmbeddedDriver()
        self.lab.addCleanup = self.addCleanup
        self.lab.setUp()
        self.passive = import_module(embedded.MODULE + ".passive")
        self.managed = import_module(embedded.MODULE + ".managed")
        self.diag = import_module(embedded.MODULE + ".diagnostics")
        self.now = 100.0
        self.unit = self.lab.unit
        self.bus = self.passive.ReadOnlyBus(self.unit)
        for mod in (self.passive, self.managed, self.diag):
            self.enterContext(patch.object(mod, "monotonic", lambda: self.now))
        self.enterContext(patch.object(self.passive, "_bus_clock", lambda: self.now))

    async def report(self):
        co = NS(device=NS(modbus_unit=self.bus), data=None, last_update_success=False,
                _period=.9, ac_gaps_over_3s=0, ac_last_gap_at=None, ac_max_interval_ms=None,
                ac_interleaved_polls=0)
        entry = NS(data={}, runtime_data={"driver": NS(readings=co, settings=co, controller=None)})
        return await self.diag.async_get_config_entry_diagnostics(None, entry)

    async def test_poll_wait_and_read_are_disjoint_from_prior_work(self):
        read = self.unit.read_holding_registers
        finish = asyncio.Event()
        await self.bus.read_holding_registers(0x0400, 16)

        async def delayed(address, count):
            if address == 0x0100:
                await finish.wait()
            else:
                self.now += .1
            return await read(address, count)

        self.unit.read_holding_registers = delayed
        self.now += .5
        async with asyncio.TaskGroup() as group:
            group.create_task(self.bus.read_holding_registers(0x0100, 46))
            await asyncio.sleep(0)
            self.now += .5
            group.create_task(self.bus.read_holding_registers(0x0400, 16))
            await asyncio.sleep(0)
            self.now += 2.2
            finish.set()
        d = await self.report()
        self.assertEqual(d["modbus_calls"]["total"], 3)
        row = d["bus_timing"]["ac_gaps"][0]
        self.assertEqual((row["interval_ms"], row["before_request_ms"], row["bus_wait_ms"],
                          row["held_ms"], row["phases_ms"]), (3300, 1000, 2200, 100, {"read": 100}))
        self.assertEqual(row["before_request"]["holders"][0]["overlap_ms"], 500)
        self.assertEqual(row["before_request"]["unattributed_ms"], 500)
        self.assertEqual(row["wait"]["holders"], [dict(action="poll", start_register=0x0100,
                         overlap_ms=2200, phases_ms={"read": 2200})])
        self.assertEqual(d["bus_timing"]["slow_count"], 2)
        row["wait"]["holders"].clear()
        self.assertTrue((await self.report())["bus_timing"]["ac_gaps"][0]["wait"]["holders"])
        self.assertEqual(len(self.unit.reads), 3)
        self.assertFalse(self.unit.writes)

    async def test_ac_gap_clips_queued_wait_and_post_receipt_work(self):
        read = self.unit.read_holding_registers
        wall_now = self.passive.dt_util.now
        finish = asyncio.Event()

        async def delayed(address, count):
            if self.bus.ac_receipts:
                self.now += 3.1
            else:
                await finish.wait()
            return await read(address, count)

        def after_receipt():
            self.now += .7 if self.bus.ac_receipts else .2
            return wall_now()

        self.unit.read_holding_registers = delayed
        with patch.object(self.passive.dt_util, "now", after_receipt):
            async with asyncio.TaskGroup() as group:
                group.create_task(self.bus.read_holding_registers(0x0400, 16))
                await asyncio.sleep(0)
                group.create_task(self.bus.read_holding_registers(0x0400, 16))
                await asyncio.sleep(0)
                self.now += 1
                finish.set()

        timing = self.bus.bus_timing.summary()
        gap, slow = timing["ac_gaps"][0], timing["slow"][-1]
        self.assertEqual((gap["interval_ms"], gap["before_request_ms"], gap["bus_wait_ms"],
                          gap["held_ms"], gap["phases_ms"]), (3300, 0, 200, 3100, {"read": 3100}))
        self.assertEqual(gap["wait"]["holders"], [dict(action="poll", start_register=0x0400,
                         overlap_ms=200, phases_ms={"local": 200})])
        self.assertEqual((slow["bus_wait_ms"], slow["held_ms"], slow["phases_ms"]),
                         (1200, 3800, {"read": 3100, "local": 700}))
        self.assertEqual(slow["wait"]["holders"][0]["overlap_ms"], 1200)

    async def test_dispatch_overlap_is_clipped_to_actual_wait(self):
        f, unit, bus, wall, clock = await self.lab._owned_house("Automatisch", grid=-411)
        self.now = clock()
        read, write = unit.read_holding_registers, unit.write_registers
        finish = asyncio.Event()

        def advance(dt):
            clock.return_value += dt
            wall.return_value += dt
            self.now += dt

        async def delayed_read(address, count):
            if address == 0x0400:
                advance(.75)
                unit.reads.append((address, count))
                return [0] * count
            advance(.15)
            return await read(address, count)

        async def delayed_write(address, words):
            await finish.wait()
            return await write(address, words)

        unit.read_holding_registers, unit.write_registers = delayed_read, delayed_write
        counts = len(unit.reads), len(unit.writes)
        bus.ac_receipts.append(self.now - 1.5)
        async with asyncio.TaskGroup() as group:
            group.create_task(f.ctrl.async_set_setpoint(0))
            await asyncio.sleep(0)
            self.assertEqual(bus.submit_step, "write")
            advance(.2)
            group.create_task(bus.read_holding_registers(0x0400, 16))
            await asyncio.sleep(0)
            advance(.45)
            finish.set()
        d = bus.bus_timing.summary()
        self.assertEqual(d["slow"][0]["phases_ms"], {"pre_read": 150, "write": 650, "readback": 150})
        row = d["ac_gaps"][0]
        self.assertEqual(row["wait"]["holders"], [dict(action="dispatch", start_register=0x0880,
                         overlap_ms=600, phases_ms={"write": 450, "readback": 150})])
        self.assertEqual(row["before_request"]["holders"][0]["phases_ms"],
                         {"pre_read": 150, "write": 200})
        self.assertEqual((row["interval_ms"], row["bus_wait_ms"], row["held_ms"]), (3200, 600, 750))
        self.assertEqual((len(unit.reads), len(unit.writes)), (counts[0]+3, counts[1]+1))
        self.assertEqual(bus.last_ack_power, 0)
        self.assertNotIn("test-unit", json.dumps(d, allow_nan=False))

    async def test_cancelled_release_waiter_never_owned_or_wrote(self):
        bus = self.managed.ManagedBus(self.unit)
        bus.controller = NS(_wake=None)
        read = self.unit.read_holding_registers
        finish = asyncio.Event()

        async def delayed(address, count):
            if address == 0x0100:
                await finish.wait()
            return await read(address, count)

        self.unit.read_holding_registers = delayed
        async with asyncio.TaskGroup() as group:
            group.create_task(bus.read_holding_registers(0x0100, 46))
            await asyncio.sleep(0)
            task = group.create_task(bus.submit(None))
            await asyncio.sleep(0)
            self.now += 3
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(bus._io.locked())
            finish.set()
        row = bus.bus_timing.summary()["slow"][0]
        self.assertEqual((row["action"], row["result"], row["held_ms"], row["bus_wait_ms"]),
                         ("release", "cancelled", None, 3000))
        self.assertEqual(row["wait"]["holders"][0]["phases_ms"], {"read": 3000})
        self.assertFalse(bus._io.locked())
        self.assertFalse(self.unit.writes)
        self.assertEqual(self.unit.reads, [(0x0100, 46)])

    async def test_failure_history_bounded_without_values_or_exception_text(self):
        async def fail(*args):
            self.now += .5
            raise ModbusError("secret name")
        self.unit.read_holding_registers = fail
        for _ in range(45):
            with self.assertRaisesRegex(ModbusError, "secret name"):
                await self.bus.read_holding_registers(0x0400, 16)
        d = (await self.report())["bus_timing"]
        self.assertEqual((len(d["slow"]), d["slow_count"], d["gap_count"]), (24, 45, 0))
        self.assertEqual(d["slow"][-1]["result"], "interrupted")
        self.assertNotIn("secret", json.dumps(d, allow_nan=False))
        self.assertEqual(self.bus.failures, 45)
        self.assertFalse(self.bus.ac_receipts)

    async def test_observer_failure_never_changes_io_result_or_lock(self):
        with patch.object(self.bus.bus_timing, "_record", side_effect=ValueError("private")):
            self.assertEqual(await self.bus.read_holding_registers(0x0400, 16), [0] * 16)
            with patch.object(self.unit, "read_holding_registers", return_value=[]), \
                    self.assertRaises(ModbusError):
                await self.bus.read_holding_registers(0x0400, 16)
        self.assertEqual(self.bus.bus_timing.summary()["observer_errors"], 2)
        self.assertFalse(self.bus._io.locked())
        self.assertEqual((self.bus.sequence, self.bus.failures), (2, 1))

    async def test_timing_clock_failure_cannot_mask_cancel_or_block_stop(self):
        _, unit, bus, _, _ = await self.lab._owned_house("Automatisch")
        writes = len(unit.writes)
        with patch.object(self.passive, "_bus_clock", side_effect=OSError("clock")):
            with patch.object(unit, "read_holding_registers", side_effect=asyncio.CancelledError), \
                    self.assertRaises(asyncio.CancelledError):
                await bus.submit(None)
            self.assertFalse(bus._io.locked())
            self.assertEqual(len(unit.writes), writes)
            await bus.submit(None)
        self.assertEqual((len(unit.writes), unit.words[0], bus.released), (writes + 1, 0, 1))
        self.assertIsNone(bus.owned)
        self.assertFalse(bus._io.locked())
        self.assertEqual(bus.bus_timing.summary()["observer_errors"], 2)
