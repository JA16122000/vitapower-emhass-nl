"""Exercise real dispatch packets and pacing with an in-memory register store."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
import sys
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from modbus_connection.mock import MockModbusConnection, MockModbusUnit
from test_driver_control import ctrl  # HA service stubs; the controller itself is real.

VENDOR = Path(__file__).resolve().parents[1] / "driver/alphaess_modbus_vitapower/vendor"
with patch.object(sys, "path", [str(VENDOR), *sys.path]):
    from alphaess_modbus_vitapower import DispatchCommand, VitaPower


@dataclass
class Request:
    operation: str
    address: int
    count: int
    started: float
    finished: float = 0.0


class PacedUnit(MockModbusUnit):
    """Mock storage with the same per-request pacer used by the TCP backend."""

    def __init__(self, connection):
        super().__init__(connection, 85)
        self.requests = []
        self.request_started = asyncio.Event()

    @asynccontextmanager
    async def request(self, operation, address, count):
        # MockModbusUnit records the spacing but its raw IO does not acquire the pacer.
        async with self._conn._pacer.paced(self._unit_id):
            event = Request(operation, address, count, monotonic())
            self.requests.append(event)
            self.request_started.set()
            await asyncio.sleep(0.020)  # Synthetic device response time.
            try:
                yield
            finally:
                event.finished = monotonic()

    async def read_holding_registers(self, address, count):
        async with self.request("read", address, count):
            return await super().read_holding_registers(address, count)

    async def write_registers(self, address, values):
        async with self.request("write", address, len(values)):
            await super().write_registers(address, values)


class TimingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.unit = PacedUnit(MockModbusConnection())
        self.unit.holding[0x0743] = 0x5650  # "VP" in the synthetic identity block.

    def assert_protocol_gaps(self):
        self.assertEqual(self.unit.message_spacing, 0.120)
        requests = self.unit.requests
        self.assertGreaterEqual(len(requests), 2)
        for first, second in zip(requests, requests[1:]):
            self.assertGreater(second.started - first.finished, 0.100)

    async def test_identity_probe_paces_the_first_pair_of_reads(self):
        device = await VitaPower.async_detect(self.unit)
        self.assertEqual(device.serial_number, "VP")
        self.assert_protocol_gaps()

    async def test_release_during_readings_and_settings_polls(self):
        device = VitaPower(self.unit, serial_number="VP")
        controller = ctrl.VitaPowerController(Mock(), Mock(), SimpleNamespace(device=device))
        controller.async_start()
        await controller.async_apply()

        writes = []
        self.unit.on_write(writes.append)
        # Use a fixed wall-clock instant away from a quarter boundary.
        with patch.object(ctrl, "DispatchCommand", DispatchCommand), patch.object(
            ctrl, "time", return_value=90007
        ):
            await controller.async_set_setpoint(0)
            await controller.async_set_mode("on")
        self.assertEqual(writes[0].address, 0x0880)
        self.assertEqual(writes[0].values[:3], [1, 0, 32000])

        await device.async_ensure_setup()
        self.unit.request_started.clear()
        async with asyncio.TaskGroup() as tasks:
            readings = tasks.create_task(device.async_update_readings())
            settings = tasks.create_task(device.async_update_settings())
            async with asyncio.timeout(3):
                await self.unit.request_started.wait()
            requested_at = monotonic()
            await controller.async_set_mode("auto")
            confirmed_at = monotonic()
            self.assertFalse(readings.done() and settings.done())

        self.assertTrue(readings.result().complete and settings.result().complete)
        self.assertEqual(len(writes), 2)
        self.assertEqual((writes[1].address, writes[1].function_code, writes[1].values[0]),
                         (0x0880, 0x10, 0))
        self.assertEqual(self.unit.holding[0x0880], 0)
        during_release = [req for req in self.unit.requests
                          if requested_at <= req.started <= confirmed_at]
        exit_write = next(req for req in during_release if req.operation == "write")
        self.assertTrue(any(req.operation == "read" and req.address == 0x0880
                            and req.count == 1 and req.started > exit_write.finished
                            for req in during_release))
        self.assertLess(confirmed_at - requested_at, 2 * ctrl.WRITE_TIMEOUT)
        self.assert_protocol_gaps()
