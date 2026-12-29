"""Offline checks for the actual embedded NL transport, guard, and limit checks."""
from contextlib import asynccontextmanager
from importlib import import_module, util
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from modbus_connection import ModbusError

import test_public_limits as old_limits
from test_public_transport import PACKAGE, Refused, Retry, Unit, isolated

DRIVER = Path(__file__).resolve().parents[1] / "custom_components/vitapower_setup/driver"
MODULE = "_embedded_nl_test"


class MemoryUnit(Unit):
    """Recorded identity VP42; dispatch can change at either startup check."""
    connected = True

    def __init__(self):
        super().__init__()
        self.active = [0, 0]

    async def read_holding_registers(self, address, count):
        self.reads.append((address, count))
        words = {0x0743: 0x5650, 0x0744: 0x3432, 0x0102: 500}
        if address <= 0x0880 < address + count:
            words[0x0880] = self.active.pop(0) if self.active else 0
        if self.before_read:
            self.before_read()
        return [words.get(i, 0) for i in range(address, address + count)]


class EmbeddedDriver(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.unit = MemoryUnit()
        self.enterContext(isolated(self.unit))
        self.ha_modbus = sys.modules["homeassistant.components.modbus"]
        self.temp_links = 0

        @asynccontextmanager
        async def temporary(*args):
            self.temp_links += 1
            yield self.unit

        self.ha_modbus.async_get_temporary_unit = temporary
        sys.modules[MODULE+".coordinator"] = sys.modules[PACKAGE+".coordinator"]
        sys.modules[MODULE+".entity"] = NS(source_available=lambda r, k: k in r.available)
        helpers = sys.modules["homeassistant.helpers"]
        helpers.entity_registry = NS(async_get=lambda h: h.registry)
        helpers.device_registry = NS(async_get=lambda h: h.devices)
        spec = util.spec_from_file_location(MODULE, DRIVER/"__init__.py")
        self.d = util.module_from_spec(spec)
        sys.modules[MODULE] = self.d
        spec.loader.exec_module(self.d)
        self.legacy = []
        self.current = []
        self.hass = NS(data={}, config_entries=NS(async_entries=lambda domain: (
            self.legacy if domain=="alphaess_modbus_vitapower" else self.current
        )), async_add_shutdown_job=Mock(), states={})
        self.endpoint = dict(host="battery.invalid", port=502, unit_id=85, read_only=True)
        self.entry = NS(title="VitaPower", unique_id="setup", entry_id="setup", source="user",
                        runtime_data={}, data=dict(driver=dict(self.endpoint, serial="VP42"),
                                                  installation_mode="monitor"), async_on_unload=Mock())
        self.current.append(self.entry)
        self.disabled = NS(source="user", disabled_by="user", state=NS(value="not_loaded"))

    def guided(self):
        self.entry.data["installation_mode"] = "guided"
        self.entry.data["driver"]["read_only"] = False

    async def test_same_config_entry_read_only_probe_and_no_implicit_permission(self):
        self.unit.active = [1]
        self.legacy.append(self.disabled)
        endpoint = await self.d.async_probe(self.hass, **self.endpoint, entry=self.entry)
        self.assertEqual(endpoint, self.entry.data["driver"])
        await self.d.async_prepare(self.hass, self.entry)
        self.assertEqual(self.d.extra_platforms(self.entry), ["binary_sensor"])
        await self.d.async_start(self.entry)
        runtime = self.entry.runtime_data["driver"]
        self.assertIsNone(runtime.controller)
        self.assertTrue(runtime.readings.polling)
        self.assertFalse(hasattr(runtime.readings.device.modbus_unit, "submit"))
        new = await self.d.async_probe(self.hass, "battery.invalid", read_only=False, entry=self.entry)
        self.assertFalse(new["read_only"])
        self.assertEqual(self.temp_links, 1)
        self.assertTrue(self.entry.data["driver"]["read_only"])
        with self.assertRaisesRegex(Refused, "driver_conflict"):
            await self.d.async_probe(self.hass, "other.invalid", entry=self.entry)
        with self.assertRaisesRegex(Refused, "driver_conflict"):
            await self.d.async_prepare(self.hass, self.entry)
        await self.d.async_stop(self.entry)
        self.d.close(self.entry)
        self.assertFalse(runtime.readings.polling)
        self.assertEqual(self.entry.runtime_data, {})
        self.assertEqual(self.hass.data, {})
        self.assertEqual(self.unit.writes, [])

    async def test_parent_without_driver_gets_no_control_platforms(self):
        self.entry.data.pop("driver")
        await self.d.async_prepare(self.hass, self.entry)
        await self.d.async_start(self.entry)
        self.assertEqual(self.d.extra_platforms(self.entry), [])
        await self.d.async_setup_sensors(self.hass, self.entry, self.fail)
        await self.d.async_stop(self.entry)
        self.d.close(self.entry)
        self.ha_modbus.async_get_unit.assert_not_called()

    async def test_legacy_or_parallel_probe_rejected_without_network(self):
        self.legacy.append(self.disabled)
        for disabled, state in (("user","loaded"), ("user","unload_in_progress"),
                                (None,"setup_retry"), (None,"not_loaded")):
            self.disabled.disabled_by, self.disabled.state.value = disabled, state
            for fn in (self.d.async_probe(self.hass, "battery.invalid", entry=self.entry),
                       self.d.async_prepare(self.hass, self.entry)):
                with self.assertRaisesRegex(Refused,"driver_conflict"):
                    await fn
        self.legacy.clear()
        guard = import_module(MODULE+".guard")
        pending = guard.Link.acquire(self.hass, self.entry, temporary=True)
        with self.assertRaisesRegex(Refused, "driver_conflict"):
            await self.d.async_prepare(self.hass, self.entry)
        pending.release()
        self.ha_modbus.async_get_unit.assert_not_called()
        self.assertEqual(self.temp_links, 0)
        self.assertEqual(self.unit.reads, [])

    async def test_unverified_identity_and_endpoint_fail_closed(self):
        self.entry.data["driver"]["read_only"] = False
        with self.assertRaises(Refused):
            await self.d.async_prepare(self.hass, self.entry)
        self.guided()
        for bad in [dict(host="bad/path"), dict(port=True), dict(unit_id=0), dict(read_only=0)]:
            with self.assertRaisesRegex(Refused, "invalid_endpoint"):
                await self.d.async_probe(self.hass, **{**self.endpoint, **bad}, entry=self.entry)
        self.entry.data["driver"]["serial"] = "OTHER"
        with self.assertRaisesRegex(Refused, "identity_mismatch"):
            await self.d.async_probe(self.hass, "battery.invalid", entry=self.entry)
        with self.assertRaisesRegex(Refused, "identity_mismatch"):
            await self.d.async_prepare(self.hass, self.entry)
        self.assertEqual(self.hass.data, {})
        self.assertEqual(self.unit.writes, [])

    async def test_neutral_required_twice_and_no_control_at_startup(self):
        self.guided()
        for values in ([1], [0, 1]):
            self.unit.active = values
            with self.assertRaises(Retry):
                await self.d.async_prepare(self.hass,self.entry)
            self.assertEqual(self.hass.data, {})
        self.unit.active = [0, 0]
        await self.d.async_prepare(self.hass, self.entry)
        self.assertEqual(self.d.extra_platforms(self.entry), ["binary_sensor","number","select"])
        await self.d.async_start(self.entry)
        ctrl = self.entry.runtime_data["driver"].controller
        self.assertIs(ctrl.entry, self.entry)
        self.assertEqual((ctrl.mode,ctrl.setpoint), ("auto",0))
        self.assertEqual(self.unit.active, [])
        await self.d.async_stop(self.entry)
        self.d.close(self.entry)
        self.assertFalse(self.unit.writes)

    async def test_late_conflict_fences_new_reads_and_writes(self):
        self.guided()
        await self.d.async_prepare(self.hass, self.entry)
        bus = self.entry.runtime_data["driver"].readings.device.modbus_unit
        self.disabled.disabled_by = None
        self.unit.before_read = lambda:self.legacy.append(self.disabled)
        with self.assertRaises(ModbusError):
            await bus.read_holding_registers(0x0880,9)
        self.legacy.clear()
        count = len(self.unit.reads)
        with self.assertRaises(ModbusError):
            await bus._writer.write_registers(0x0880,[0]*9)
        with self.assertRaises(ModbusError):
            await bus.read_holding_registers(0x0880,9)
        self.assertEqual(len(self.unit.reads),count)
        self.assertFalse(self.unit.writes)
        self.d.close(self.entry)

    def _limits(self):
        limits = import_module(MODULE+".limits")
        self.enterContext(patch.object(limits, "time", return_value=old_limits.NOW))
        self.enterContext(patch.object(limits, "monotonic", return_value=1000))
        self.enterContext(patch.object(old_limits.limits, "time", return_value=old_limits.NOW))
        return limits

    def _nom(self, limits, grid, name="fixed_8@single-25"):
        f = old_limits.NomLimits().ready(grid, name=name)
        f.ctrl.entry = f.wizard
        f.wizard.unique_id = "wizard"
        f.wizard.data["driver"] = dict(serial="test-unit", read_only=False)
        f.config["driver"] = NS(readings=f.readings, settings=f.driver.runtime_data.settings,
                                controller=f.ctrl)
        for row in f.rows.values():
            if row.config_entry_id == "battery":
                row.config_entry_id, row.platform = "setup", "vitapower_setup"
        f.readings.ac_limits = limits.LocalLimits(f.hass)
        f.states["sensor.renamed"] = f.states.pop("sensor.vp_bediening")
        f.states["sensor.renamed"].attributes["vitapower_panel"] = True
        row = f.rows["sensor.renamed"] = NS(unique_id="setup_bediening", config_entry_id="setup",
                                            platform="vitapower_setup", disabled_by=None)
        return f, row

    def test_nom_all_profiles_and_both_directions_use_embedded_device(self):
        limits = self._limits()
        self.assertEqual(len(old_limits.profiles), 264)
        for name, (_, ceiling) in old_limits.profiles.items():
            for sign in (-1, 1):
                with self.subTest(profile=name, sign=sign):
                    f, _ = self._nom(limits, -sign*3500, name)
                    order = limits.permit(f.ctrl, sign*3680)
                    self.assertEqual(order.watts, sign*min(ceiling, 3470 if sign > 0 else 3500))
                    self.assertTrue(order.narrows(sign*3680))
                    self.assertFalse(order.narrows(-sign*3680))

    def test_real_limits_use_embedded_device_and_registered_renamed_panel(self):
        limits = self._limits()
        f, row = self._nom(limits, 838)
        self.assertEqual(limits.permit(f.ctrl,-830),15.2)
        row.disabled_by = "user"
        with self.assertRaises(Refused):
            limits.permit(f.ctrl,-830)
        row.disabled_by = None
        f.rows[f.hw["writer_number"]].platform = "alphaess_modbus_vitapower"
        with self.assertRaises(Refused):
            limits.permit(f.ctrl,-830)
