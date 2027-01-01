"""Compare poll schedules on the embedded register model, without a connection."""
import asyncio
from importlib import import_module, util
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from modbus_connection import ModbusError
import test_embedded_driver as embedded

spec = util.spec_from_file_location(
    "dc_poll_budget", Path(__file__).resolve().parents[1] / "tools" / "dc_poll_budget.py"
)
budget = util.module_from_spec(spec)
spec.loader.exec_module(budget)


class BatteryPollTests(IsolatedAsyncioTestCase):
    def setUp(self):
        lab = embedded.EmbeddedDriver()
        # The nested case has no asyncio runner. Close its module patches
        # on the active case, before the next test starts.
        lab.addCleanup = self.addCleanup
        lab.setUp()
        self.unit = lab.unit
        self.reader = import_module(embedded.MODULE + ".passive")
        self.diag = import_module(embedded.MODULE + ".diagnostics")
        self.bus = self.reader.ReadOnlyBus(self.unit)
        self.now = 100.0
        for module in (self.reader, self.diag):
            self.enterContext(patch.object(module, "monotonic", lambda: self.now))

    async def summary(self):
        co = NS(device=NS(modbus_unit=self.bus), data=None, last_update_success=True,
                _period=.9, ac_gaps_over_3s=0, ac_last_gap_at=None, ac_max_interval_ms=None,
                ac_interleaved_polls=0)
        rt = NS(readings=co, settings=co, controller=None)
        entry = NS(data={}, runtime_data={"driver": rt})
        return await self.diag.async_get_config_entry_diagnostics(None, entry)

    async def test_partial_dc_never_retimes_soc_or_limits(self):
        def report():
            return self.bus.report(NS(updated={"battery"}, failed={}), 0, None)

        await self.bus.read_holding_registers(0x0100, 46)
        self.assertEqual(report().captured_s, {"battery": 100})
        for addr, n in [(0x0100, 39), (0x0127, 7), (0x0102, 1)]:
            self.now += .1
            await self.bus.read_holding_registers(addr, n)
            self.assertNotIn("battery", report().captured_s)
            self.assertIsNone(report().battery_received_at)
        with patch.object(self.unit, "read_holding_registers", return_value=[0]*39), \
                self.assertRaises(ModbusError):
            await self.bus.read_holding_registers(0x0100, 46)
        self.assertEqual(len(self.bus.dc_receipts), 1)
        self.assertNotIn("battery", report().captured_s)
        await self.bus.read_holding_registers(0x0100, 46)
        self.assertEqual(report().captured_s, {"battery": self.now})
        self.assertEqual(report().sampled_s, {})

    async def test_receipt_age_and_ac_offset_are_independent_and_bounded(self):
        self.assertIsNone((await self.summary())["dc_poll"]["receipt_age_ms"])
        await self.bus.read_holding_registers(0x0100, 46)
        self.now += 4.37
        await self.bus.read_holding_registers(0x0400, 65)
        self.now += .13
        await self.bus.read_holding_registers(0x0100, 46)
        self.now += .77
        await self.bus.read_holding_registers(0x0400, 65)
        d = await self.summary()
        self.assertEqual(d["dc_poll"], dict(receipt_age_ms=770, intervals_ms=[4500],
            since_previous_ac_ms=[None, 130], source_time="unknown"))
        self.assertEqual(d["modbus_calls"]["total"], 4)
        for _ in range(65):
            self.now += 4.5
            await self.bus.read_holding_registers(0x0100, 46)
        self.assertEqual(len((await self.summary())["dc_poll"]["intervals_ms"]), 60)
        self.assertEqual(len(self.unit.reads), 69)
        self.assertFalse(self.unit.writes)

    async def test_nominal_vs_midcycle_on_the_real_protocol_model(self):
        protocol = import_module(embedded.MODULE + ".vendor.protocol")
        period = import_module(embedded.MODULE + ".const").SCAN_INTERVAL
        self.assertEqual(period, .9)
        for midcycle in (False, True):
            bus = self.reader.ReadOnlyBus(self.unit)
            dev = protocol.VitaPower(bus, serial_number="VP42")
            dev.identity = NS(serial_number="VP42", firmware_inverter="test")
            self.unit.reads.clear()
            for i in range(100):
                self.now = 100 + i * period
                groups = ("inverter",)
                if i % 5 == 0:
                    groups += ("battery", "dispatch", "system")
                elif midcycle and i % 5 == 2:
                    groups += ("battery",)
                await dev.async_poll(groups)
            expected = budget.compare()["nl_plus_midcycle_battery" if midcycle else "nl"]
            self.assertEqual(len(self.unit.reads), expected["reads"])
            self.assertEqual(sum(n for _, n in self.unit.reads), expected["words"])
            dc = [x for x, _ in bus.dc_receipts]
            self.assertEqual(round(max(b-a for a, b in zip(dc, dc[1:]))*1000),
                             expected["max_full_battery_gap_ms"])
            self.assertFalse(self.unit.writes)

    async def test_a_midcycle_read_can_block_a_new_release_after_the_idle_check(self):
        # Checking "not busy" beforehand cannot exclude a command arriving
        # while the optional FC03 is on the wire. Exercise the actual lock.
        managed = import_module(embedded.MODULE + ".managed")
        started, finish = asyncio.Event(), asyncio.Event()
        original = self.unit.read_holding_registers

        async def delayed(address, count):
            if address == 0x0100:
                started.set()
                await finish.wait()
            return await original(address, count)

        self.unit.read_holding_registers = delayed
        bus = managed.ManagedBus(self.unit)
        bus.controller = NS(_wake=None, busy=False)
        async with asyncio.timeout(2), asyncio.TaskGroup() as group:
            group.create_task(bus.read_holding_registers(0x0100, 46))
            await started.wait()
            release = group.create_task(bus.submit(None))
            await asyncio.sleep(0)
            self.assertEqual(bus.submit_step, "bus_wait")
            self.assertEqual(bus.dispatch_reads, 0)
            self.assertFalse(release.done())
            finish.set()
        self.assertEqual(self.unit.reads, [(0x0100, 46), (0x0880, 9)])
        self.assertFalse(self.unit.writes)

    def test_the_extra_live_pair_is_not_a_complete_battery_poll(self):
        profiles = budget.compare()
        self.assertEqual(profiles["onsmam_070"]["reads"], 180)
        self.assertEqual(profiles["nl_plus_live"]["reads"], 250)
        self.assertEqual(profiles["nl_plus_live"]["max_full_battery_gap_ms"], 4500)
        self.assertEqual(profiles["nl_plus_midcycle_battery"]["mean_wait_for_full_battery_ms"], 1170)
        sample = dict(start_register=0x0100, words=46, elapsed_ms=120, ok=True)
        result = budget.measured({"data": {"recent_reads": [
            sample, sample | {"ok": False}, sample | {"words": 39}]}})
        self.assertEqual((result["full_battery_ok"], result["full_battery_failed"]), (1, 1))
        with self.assertRaises(ValueError):
            budget.measured({"recent_reads": [sample | {"elapsed_ms": float("nan")}]})
