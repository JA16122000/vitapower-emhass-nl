"""Isolated NL bootstrap and dispatch tests, with a memory-only unit and HA boundaries."""
import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
import importlib
import importlib.util
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

from modbus_connection import ModbusError

ROOT = Path(__file__).resolve().parents[1]
DRIVER = ROOT / "driver_nl" / "alphaess_modbus_vitapower"
PACKAGE = "_public_vitapower_nl"


class Refused(Exception):
    pass


class Retry(Refused):
    pass


class CeasePower(Refused):
    pass


def require(condition, reason):
    if not condition:
        raise Refused(reason)


class Unit:
    """Return an exact echo unless a test injects another master's command or a fault."""

    def __init__(self):
        self.words = [0] * 9
        self.writes = []
        self.reads = []
        self.before_read = None

    def require_connect_delay(self, seconds):
        self.delay = seconds

    def set_message_spacing(self, seconds):
        self.spacing = seconds

    async def read_holding_registers(self, address, count):
        self.reads.append((address, count))
        if self.before_read:
            self.before_read()
        return list(self.words[:count])

    async def write_registers(self, address, words):
        self.writes.append((address, list(words)))
        self.words = list(words[:9])


class Coordinator:
    def __init__(self, hass, entry, name, device, poll, interval, *, readings=False):
        self.device = device
        self.poll = poll
        self.polling = False
        self.firmware = NS(checking=False)
        self.groups = {"battery", "inverter", "system", "dispatch"} if readings else {"settings"}

    async def async_config_entry_first_refresh(self):
        await self.poll()
        self.last_update_success = True
        self.data = NS(updated=self.groups, failed={}, captured_s=dict.fromkeys(self.groups, 1))

    def start_polling(self):
        self.polling = True

    async def stop_polling(self):
        self.polling = False


@contextmanager
def isolated(unit):
    """Use the real package initializer, controller, bus, packet encoder and vendor device."""
    def stub(name, **fields):
        m = ModuleType(name)
        m.__dict__.update(fields)
        sys.modules[name] = m
        return m

    with patch.dict(sys.modules):
        stub("homeassistant")
        stub("homeassistant.components")
        platform = NS(SENSOR="sensor", BINARY_SENSOR="binary_sensor", NUMBER="number", SELECT="select")
        stub("homeassistant.const", CONF_HOST="host", CONF_PORT="port", Platform=platform)
        stub("homeassistant.components.modbus", async_get_unit=Mock(return_value=unit))
        stub("homeassistant.exceptions", HomeAssistantError=Refused, ConfigEntryNotReady=Retry)
        stub("homeassistant.core", HomeAssistant=object, callback=lambda f: f, HassJob=lambda f: f)
        stub("homeassistant.helpers")
        stub("homeassistant.helpers.event", async_track_time_interval=Mock())
        dt = stub("homeassistant.util.dt", now=lambda: datetime.now(timezone.utc),
                  parse_datetime=datetime.fromisoformat)
        stub("homeassistant.util", dt=dt)
        stub(PACKAGE + ".coordinator", VitaPowerDataUpdateCoordinator=Coordinator,
             VitaPowerConfigEntry=object, VitaPowerRuntimeData=lambda r, s, c: NS(readings=r, settings=s, controller=c))

        # Full electrical checks are tested separately in test_public_limits.py.
        def permit(ctrl, power):
            if power:
                require(ctrl._grant_context == ctrl._request_context(), "power request superseded")

        stub(PACKAGE + ".limits", permit=permit, require=require, CeasePower=CeasePower,
             profile_context=lambda hass: hass.profile)
        spec = importlib.util.spec_from_file_location(PACKAGE, DRIVER / "__init__.py")
        driver = importlib.util.module_from_spec(spec)
        sys.modules[PACKAGE] = driver
        spec.loader.exec_module(driver)
        yield driver


class Transport(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.unit = Unit()
        self.hass = NS(profile="fixed_16@L3-25", states={}, async_add_shutdown_job=Mock(),
                       config_entries=NS(async_forward_entry_setups=AsyncMock(),
                                         async_unload_platforms=AsyncMock(return_value=True)))
        self.entry = NS(title="VitaPower", unique_id="TEST", async_on_unload=Mock(),
                        data={"host": "battery.invalid", "port": 502, "unit_id": 85})

    def setup_device(self, driver, *, serial="TEST", active=False):
        bus = driver.ManagedBus(self.unit)
        device = NS(identity=NS(serial_number=serial), identity_read_at=1, dispatch=NS(active=active),
                    async_read_identity=AsyncMock(), async_update_readings=AsyncMock(),
                    async_update_settings=AsyncMock(), modbus_unit=bus, dispatch_command=None)
        driver.VitaPower = Mock(return_value=device)
        driver.ManagedBus = Mock(return_value=bus)
        return device

    async def test_startup_requires_two_neutral_checks_before_exposing_platforms(self):
        for initial, final in ((True, 0), (False, 1), (False, 0)):
            with self.subTest(initial=initial, final=final), isolated(self.unit) as driver:
                self.unit.words[0] = final
                device = self.setup_device(driver, active=initial)
                self.entry.data["unit_id"] = 7
                if initial or final:
                    with self.assertRaises(Retry):
                        await driver.async_setup_entry(self.hass, self.entry)
                    self.hass.config_entries.async_forward_entry_setups.assert_not_awaited()
                    self.assertIsNone(self.entry.runtime_data)
                    self.assertTrue(device.modbus_unit._closed)
                else:
                    self.assertTrue(await driver.async_setup_entry(self.hass, self.entry))
                    self.assertEqual(driver.async_get_unit.call_args.args[-1], 7)
                    runtime = self.entry.runtime_data
                    self.assertTrue(runtime.readings.polling)
                    self.assertEqual((runtime.controller.mode, runtime.controller.setpoint), ("auto", 0))
                    self.assertTrue(await driver.async_unload_entry(self.hass, self.entry))
                    self.assertFalse(runtime.readings.polling)
                    self.assertIsNone(self.entry.runtime_data)
                self.assertEqual(self.unit.writes, [])

    async def test_forged_identity_and_invalid_endpoints_cannot_start(self):
        with isolated(self.unit) as driver:
            self.setup_device(driver, serial="OTHER")
            for unit_id in (0, 248, True, "85"):
                self.entry.data["unit_id"] = unit_id
                with self.assertRaises(Refused):
                    await driver.async_setup_entry(self.hass, self.entry)
            driver.async_get_unit.assert_not_called()
            self.entry.data["unit_id"] = 85
            with self.assertRaises(Refused):
                await driver.async_setup_entry(self.hass, self.entry)
            self.hass.config_entries.async_forward_entry_setups.assert_not_awaited()
            self.assertFalse(self.unit.writes)

    async def arm(self, driver):
        bus = driver.ManagedBus(self.unit)
        device = driver.VitaPower(bus, serial_number="TEST")
        self.assertEqual((self.unit.delay, self.unit.spacing), (1.0, 0.12))
        device.settings = NS(charge_cutoff_soc=95, discharge_cutoff_soc=10)
        device.battery = NS(soc=50)
        readings = NS(device=device, firmware=NS(checking=False))
        controller = driver.VitaPowerController(self.hass, self.entry, readings)
        bus.controller = controller
        controller.async_start()
        await controller.async_apply()
        self.assertFalse(self.unit.writes)
        return controller

    async def test_confirmed_command_and_idempotent_release(self):
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            await ctrl.async_set_setpoint(3680)
            self.assertFalse(self.unit.writes)
            await ctrl.async_set_mode("on")
            address, words = self.unit.writes[0]
            self.assertEqual((address, len(words), words[:3]), (0x0880, 10, [1, 0, 28320]))
            self.assertTrue(1 <= words[8] <= 21)
            self.assertEqual(ctrl.device.modbus_unit.fresh_ack("dispatch_power"), -3680)
            await ctrl.async_shutdown()
            await ctrl.async_shutdown()
            self.assertEqual(len(self.unit.writes), 2)
            self.assertEqual(self.unit.writes[-1][1][0], 0)
            self.assertEqual(self.unit.reads[-1], (0x0880, 1))

    async def test_unknown_owner_is_not_overwritten_or_stopped(self):
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            self.unit.words[0] = 1
            await ctrl.async_set_setpoint(70)
            with self.assertRaises(Refused):
                await ctrl.async_set_mode("on")
            await ctrl.async_shutdown()
            self.assertFalse(self.unit.writes)

    async def test_mismatched_ack_never_grants_or_cancels_a_foreign_command(self):
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            def replace_after_write():
                if self.unit.writes:
                    self.unit.words[2] = 31000
            self.unit.before_read = replace_after_write
            await ctrl.async_set_setpoint(70)
            with self.assertRaises(Refused):
                await ctrl.async_set_mode("on")
            self.assertEqual(len(self.unit.writes), 1)
            self.assertIsNone(ctrl.device.modbus_unit.owned)
            self.assertEqual(ctrl.device.modbus_unit.accepted, 0)
            self.assertEqual(ctrl.mode, "auto")

    async def test_replacement_during_read_never_receives_power(self):
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            await ctrl.async_set_setpoint(70)
            self.unit.before_read = lambda: setattr(self.hass, "profile", "fixed_16@L2-25")
            with self.assertRaises(Refused):
                await ctrl.async_set_mode("on")
            self.assertFalse(self.unit.writes)
            self.assertEqual(ctrl.setpoint, 0)

    async def test_loss_of_profile_releases_an_existing_grant(self):
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            await ctrl.async_set_setpoint(70)
            await ctrl.async_set_mode("on")
            self.hass.profile = None
            with self.assertRaises(Refused):
                await ctrl.async_set_setpoint(70)
            self.assertEqual([words[0] for _, words in self.unit.writes], [1, 0])
            self.assertIsNone(ctrl._grant_context)

    async def test_charge_ceiling_invalid_mode_and_expired_grants(self):
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            for power in (3681, -3681, True, 1.1):
                with self.assertRaises(Refused):
                    await ctrl.async_set_setpoint(power)
            with self.assertRaises(Refused):
                await ctrl.async_set_mode("unknown")
            await ctrl.async_set_setpoint(-3680)
            ctrl._expires -= 30
            with self.assertRaises(Refused):
                await ctrl.async_set_mode("on")
            self.assertFalse(self.unit.writes)

    async def test_incomplete_or_invalid_ack_does_not_grant_ownership(self):
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            for words in ([0] * 8, [0] * 8 + [65536], [True] + [0] * 8, [2] + [0] * 8):
                self.unit.words = words
                with self.assertRaises(ModbusError):
                    await ctrl.device.modbus_unit._readback()
                self.assertIsNone(ctrl.device.modbus_unit.owned)
            self.assertFalse(self.unit.writes)


class Compatibility(unittest.TestCase):
    def test_domain_version_and_existing_translations(self):
        old = ROOT / "driver" / DRIVER.name
        read = lambda p: json.loads(p.read_bytes())
        current = read(DRIVER / "manifest.json")
        self.assertEqual(current["domain"], read(old / "manifest.json")["domain"])
        self.assertEqual(current["version"], "0.6.2")
        self.assertEqual((DRIVER / "LICENTIE-UPSTREAM.txt").read_bytes(),
                         (old / "LICENTIE-UPSTREAM.txt").read_bytes())
        for locale in ("en", "nl"):
            path = Path("translations") / f"{locale}.json"
            previous, now = read(old / path)["entity"], read(DRIVER / path)["entity"]
            for platform, entities in previous.items():
                self.assertTrue(set(entities).issubset(now[platform]))
            self.assertNotIn("cycle_efficiency", now["sensor"])
            self.assertIn("stable_efficiency", now["sensor"])
