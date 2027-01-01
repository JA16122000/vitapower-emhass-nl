"""Bounded AC timing evidence from the embedded reader. No additional I/O."""
from datetime import datetime
from importlib import import_module
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from modbus_connection import ModbusError

import test_embedded_driver as driver


class GapTests(IsolatedAsyncioTestCase):
    def setUp(self):
        f = driver.EmbeddedDriver()
        f.addCleanup = self.addCleanup
        f.setUp()
        self.unit = f.unit
        self.reader = import_module(driver.MODULE + ".passive")
        self.diag = import_module(driver.MODULE + ".diagnostics")
        self.bus = self.reader.ReadOnlyBus(self.unit)

    async def sample(self, start, end, *, address=0x0400):
        with patch.object(self.reader, "monotonic", side_effect=(start, end, end)):
            await self.bus.read_holding_registers(address, 16)

    async def summary(self):
        co = NS(device=NS(modbus_unit=self.bus), data=None, last_update_success=True,
                _period=.9, ac_gaps_over_3s=1, ac_last_gap_at=None, ac_max_interval_ms=4000,
                ac_interleaved_polls=0)
        rt = NS(readings=co, settings=co, controller=None)
        entry = NS(data={}, runtime_data={"driver": rt})
        return await self.diag.async_get_config_entry_diagnostics(None, entry)

    async def test_a_busy_bus_and_a_slow_ac_read_are_distinguishable(self):
        await self.sample(1, 1.2)
        await self.sample(1.3, 3.8, address=0x0100)
        await self.sample(5, 5.2)
        await self.sample(6, 9.2)
        d = await self.summary()
        self.assertEqual(d["modbus_calls"]["total"], 4)
        self.assertEqual(d["ac_poll"]["source_time"], "unknown")
        gaps = d["ac_poll"]["recent_gaps"]
        self.assertEqual(len(gaps), 2)
        for row, before, read in zip(gaps, (3800, 800), (200, 3200)):
            self.assertEqual(set(row), {"received_at", "interval_ms", "before_read_ms", "read_ms"})
            self.assertIsNotNone(datetime.fromisoformat(row["received_at"]).tzinfo)
            self.assertEqual((row["interval_ms"], row["before_read_ms"], row["read_ms"]),
                             (4000, before, read))
        self.assertEqual(len(self.unit.reads), 4)
        self.assertFalse(self.unit.writes)

    async def test_invalid_ac_does_not_supply_a_timestamp(self):
        await self.sample(0, 1)
        await self.sample(3, 4)
        self.assertFalse(self.bus.ac_gaps)
        with patch.object(self.unit, "read_holding_registers", return_value=[]), \
                self.assertRaises(ModbusError):
            await self.sample(5, 7)
        self.assertFalse(self.bus.ac_gaps)
        await self.sample(8, 8.01)
        self.assertEqual(self.bus.ac_gaps[-1][1:], (4010, 4000, 10))
        self.assertEqual(self.bus.failures, 1)

    async def test_recent_history_stays_bounded_and_is_a_copy(self):
        for i in range(68):
            await self.sample(i * 4, i * 4 + .2)
        d = await self.summary()
        self.assertEqual(len(d["ac_poll"]["recent_gaps"]), 64)
        d["ac_poll"]["recent_gaps"].clear()
        self.assertEqual(len(self.bus.ac_gaps), 64)
        self.assertEqual(self.bus.sequence, 68)
        self.assertEqual(len(self.unit.reads), 68)
