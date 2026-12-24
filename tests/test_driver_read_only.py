"""Exercise driver-only monitoring with the real Modbus reader and a memory unit."""
from contextlib import asynccontextmanager
from importlib import import_module
import json
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock

from test_public_transport import DRIVER, PACKAGE, Refused, Unit, isolated


class MemoryUnit(Unit):
    """An external dispatch is active. Loading the monitor must leave it alone."""

    connected = True

    async def read_holding_registers(self, address, count):
        self.reads.append((address, count))
        words = {0x0743: 0x5650, 0x0744: 0x3432, 0x0880: 1, 0x0882: 32000, 0x0102: 500}
        return [words.get(i, 0) for i in range(address, address + count)]


def load_flow(unit, hass):
    """Provide config flow boundaries, leaving probe, serial check and schema selection real."""
    class Flow:
        def __init_subclass__(cls, **kwargs):
            pass

        def __init__(self):
            self.hass = hass
            self.async_set_unique_id = AsyncMock()
            self._abort_if_unique_id_configured = Mock()
            self._abort_if_unique_id_mismatch = Mock()
            self.async_update_reload_and_abort = Mock()

        async_abort = async_create_entry = async_show_form = staticmethod(dict)
        add_suggested_values_to_schema = staticmethod(lambda schema, _data: schema)

    @asynccontextmanager
    async def temporary(*args):
        yield unit

    sys.modules["homeassistant.components.modbus"].async_get_temporary_unit = temporary
    sys.modules["homeassistant.config_entries"] = NS(ConfigFlow=Flow, ConfigFlowResult=dict)
    sys.modules["homeassistant.helpers.selector"] = NS(
        TextSelector=Mock(), BooleanSelector=Mock(), NumberSelectorMode=NS(BOX="box"),
        NumberSelector=Mock(), NumberSelectorConfig=Mock(),
    )
    sys.modules["probatio"] = NS(Schema=dict, Required=lambda name, **kw: name,
                                 All=Mock(), Coerce=Mock())
    return import_module(PACKAGE + ".config_flow").VitaPowerConfigFlow()


class Monitoring(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.unit = MemoryUnit()
        self.driver = self.enterContext(isolated(self.unit))
        self.entries = NS(async_forward_entry_setups=AsyncMock(),
                          async_unload_platforms=AsyncMock(return_value=True),
                          async_entries=Mock(return_value=[]))
        self.hass = NS(config_entries=self.entries, async_add_shutdown_job=Mock())
        self.data = dict(host="battery.invalid", port=502, unit_id=85, read_only=True)
        self.entry = NS(title="VitaPower", unique_id="VP42", data=self.data)

    async def test_import_setup_reload_diagnostics_and_unload_are_passive(self):
        flow = load_flow(self.unit, self.hass)
        result = await flow.async_step_import(dict(host="battery.invalid", read_only=True))
        self.assertEqual(result["data"], self.data)
        flow.async_set_unique_id.assert_awaited_once_with("VP42")
        flow._abort_if_unique_id_configured.assert_called_once_with()
        self.driver.ManagedBus = Mock(side_effect=AssertionError("writer instantiated"))
        self.driver.VitaPowerController = Mock(side_effect=AssertionError("controller started"))
        diag = import_module(PACKAGE + ".diagnostics")
        for _ in range(2):
            self.assertTrue(await self.driver.async_setup_entry(self.hass, self.entry))
            self.entries.async_forward_entry_setups.assert_awaited_with(
                self.entry, ["sensor", "binary_sensor"])
            runtime = self.entry.runtime_data
            self.assertIsNone(runtime.controller)
            self.assertTrue(runtime.readings.polling)
            device = runtime.readings.device
            bus = device.modbus_unit
            self.assertIs(type(bus), self.driver.ReadOnlyBus)
            self.assertFalse(hasattr(bus, "submit"))
            self.assertFalse(hasattr(bus, "write_registers"))
            self.assertIsNone(bus.fresh_ack("dispatch_power"))
            self.assertIs(device.dispatch.active, True)
            self.assertEqual(device.battery.soc, 50)
            for coordinator in (runtime.readings, runtime.settings):
                coordinator.data.sampled_s = {}
                coordinator._period = 0.9
            report = await diag.async_get_config_entry_diagnostics(self.hass, self.entry)
            self.assertTrue(report["read_only"])
            self.assertFalse(report["control"])
            self.assertEqual(report["modbus_calls"]["dispatch_writes"], 0)
            self.assertTrue(await self.driver.async_unload_entry(self.hass, self.entry))
            self.entries.async_unload_platforms.assert_awaited_with(
                self.entry, ["sensor", "binary_sensor"])
            self.assertFalse(runtime.readings.polling)
            self.assertTrue(bus._closed)
        self.hass.async_add_shutdown_job.assert_not_called()
        self.assertEqual(self.unit.writes, [])

    async def test_failed_platform_setup_cleans_up_only_sensors(self):
        self.entries.async_forward_entry_setups.side_effect = Refused()
        with self.assertRaises(Refused):
            await self.driver.async_setup_entry(self.hass, self.entry)
        self.entries.async_unload_platforms.assert_awaited_once_with(
            self.entry, ["sensor", "binary_sensor"])
        self.assertIsNone(self.entry.runtime_data)
        self.assertEqual(self.unit.writes, [])

    async def test_invalid_mode_endpoint_and_duplicate_stop_before_connect(self):
        flow = load_flow(self.unit, self.hass)
        for invalid in ({}, None, {"read_only": False}, {"read_only": 1}, {"read_only": "true"},
                        {"unit_id": 0}, {"port": True}, {"host": "invalid host"}, {"extra": 1}):
            data = {**self.data, **invalid} if invalid else invalid
            self.assertEqual(await flow.async_step_import(data), {"reason": "invalid_import"})
        self.entries.async_entries.return_value = [self.entry]
        self.assertEqual(await flow.async_step_import(self.data), {"reason": "already_configured"})
        self.entry.data["read_only"] = "false"
        with self.assertRaises(Refused):
            await self.driver.async_setup_entry(self.hass, self.entry)
        self.assertFalse(self.unit.reads)
        self.assertFalse(self.unit.writes)

    async def test_import_errors_abort_without_interactive_flow(self):
        flow = load_flow(self.unit, self.hass)
        for error, reason in [(TimeoutError(), "cannot_connect"), (Refused(), "cannot_connect")]:
            self.unit.read_holding_registers = AsyncMock(side_effect=error)
            self.assertEqual(await flow.async_step_import(self.data), {"reason": reason})
        self.unit.read_holding_registers = AsyncMock(side_effect=lambda _a, n: [0] * n)
        self.assertEqual(await flow.async_step_import(self.data), {"reason": "not_a_vitapower"})
        flow.async_set_unique_id.assert_not_awaited()
        self.assertFalse(self.unit.writes)

    async def test_manual_and_reconfigure_preserve_monitor_access(self):
        flow = load_flow(self.unit, self.hass)
        self.assertIn("read_only", (await flow.async_step_user())["data_schema"])
        self.assertEqual((await flow.async_step_user(self.data))["data"], self.data)
        self.entries.async_entries.side_effect = lambda key: (
            [NS(data={"read_only": True})] if key == "vitapower_setup" else [])
        form = await flow.async_step_user()
        self.assertEqual(form["step_id"], "monitor")
        self.assertNotIn("read_only", form["data_schema"])
        forged = {**self.data, "read_only": False}
        self.assertEqual((await flow.async_step_monitor(forged))["data"], self.data)
        flow._abort_if_unique_id_configured.assert_called_with()
        flow._get_reconfigure_entry = lambda: self.entry
        await flow.async_step_reconfigure(forged)
        self.assertNotIn("read_only", flow.async_update_reload_and_abort.call_args.kwargs["data_updates"])
        self.assertTrue(self.entry.data["read_only"])
        self.assertFalse(self.unit.writes)

    def test_mode_and_errors_translated(self):
        for locale in ("nl", "en"):
            cfg = json.loads((DRIVER / "translations" / f"{locale}.json").read_bytes())["config"]
            self.assertIn("read_only", cfg["step"]["user"]["data"])
            self.assertIn("monitor", cfg["step"])
            self.assertTrue({"invalid_import", "already_configured", "cannot_connect",
                             "not_a_vitapower"}.issubset(cfg["abort"]))
