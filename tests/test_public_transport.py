"""Isolated NL bootstrap and dispatch tests, with a memory-only unit and HA boundaries."""
import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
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
        self.ac_gaps_over_3s = self.ac_interleaved_polls = 0
        self.ac_last_gap_at = self.ac_max_interval_ms = None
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

    async def test_return_to_auto_only_neutralises_the_exact_owned_dispatch(self):
        from test_public_limits import limits, when, NOW
        for change in ("unchanged", "expired", "foreign"):
            self.unit = Unit()
            with self.subTest(change=change), isolated(self.unit) as driver:
                ctrl = await self.arm(driver)
                await ctrl.async_set_setpoint(1720)
                await ctrl.async_set_mode("on")
                self.hass.states["sensor.vp_bediening"] = NS(
                    state="Gestopt", last_reported=when(NOW-1),
                    attributes=dict(active=False, return_to_auto_ts=NOW-2,
                                    last_result=dict(kind="charge", finished_ts=NOW-1)))

                def permit_zero(controller, power):
                    self.assertEqual(power, 0)
                    limits._returning_zero(controller, when(NOW-100), NOW-1.5, NOW)

                def before_read():
                    self.unit.before_read = None
                    if change == "expired":
                        self.unit.words[0] = 0
                    if change == "foreign":
                        self.unit.words[2] += 1

                self.unit.before_read = before_read
                check = Mock(side_effect=permit_zero)
                with (patch.object(sys.modules[PACKAGE + ".limits"], "permit", check),
                      patch.object(sys.modules[PACKAGE + ".managed"], "permit", check)):
                    if change == "unchanged":
                        await ctrl.async_set_setpoint(0)
                        self.assertEqual(check.call_count, 2)
                        self.assertEqual(len(self.unit.writes), 2)
                        self.assertEqual(self.unit.writes[-1][1][:3], [1, 0, 32000])
                        self.assertEqual(ctrl.device.modbus_unit.fresh_ack("dispatch_power"), 0)
                    else:
                        with self.assertRaises(Refused):
                            await ctrl.async_set_setpoint(0)
                        self.assertEqual(len(self.unit.writes), 1)
                    self.assertIsNone(ctrl._holding_owned)

    async def test_manual_charging_survives_a_new_plan_during_the_bus_wait(self):
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            self.hass.states["input_select.vp_mode"] = NS(state="Laden")
            self.hass.states["sensor.vp_bediening"] = NS(attributes=dict(
                active=True, id="one", until_ts=1013, kind="charge", source="mixed", power_w=1720))

            def replan():
                self.hass.states["sensor.vp_plan"] = NS(
                    attributes=dict(plan_revision="new", slots=[dict(power_w=-800)]))

            self.unit.before_read = replan
            with patch.object(sys.modules[PACKAGE + ".control"], "time", return_value=1000):
                await ctrl.async_set_setpoint(1720)
                await ctrl.async_set_mode("on")
            self.assertEqual(len(self.unit.writes), 1)
            self.assertEqual(ctrl.device.modbus_unit.fresh_ack("dispatch_power"), -1720)

    async def test_timed_operation_ends_before_its_deadline_and_rechecks_under_lock(self):
        for change in ("progress_kwh", "id", "until_ts", "target_pct", "recovery_w", "override"):
            self.unit = Unit()
            with self.subTest(change=change), isolated(self.unit) as driver:
                ctrl = await self.arm(driver)
                op = dict(active=True, id="one", until_ts=1013, kind="charge",
                          override=False, target_pct=15.2, recovery_w=0, progress_kwh=0)
                self.hass.states["sensor.vp_bediening"] = NS(attributes=op)
                control = sys.modules[PACKAGE + ".control"]
                clock = Mock(return_value=1000.0)
                def change_on_bus():
                    clock.return_value = 1001.0
                    op[change] = 20
                self.unit.before_read = change_on_bus
                with patch.object(control, "monotonic", clock), patch.object(control, "time", clock):
                    await ctrl.async_set_setpoint(800)
                    if change == "progress_kwh":
                        await ctrl.async_set_mode("on")
                        self.assertEqual(len(self.unit.writes), 1)
                        self.assertEqual(self.unit.words[8], 9)
                    else:
                        with self.assertRaises(Refused):
                            await ctrl.async_set_mode("on")
                        self.assertEqual(self.unit.writes, [])

    async def test_target_is_written_in_hardware_steps_and_cannot_change_mid_write(self):
        for target in (15.2, 15.6):
            self.unit = Unit()
            with self.subTest(target=target), isolated(self.unit) as driver:
                ctrl = await self.arm(driver)
                limits = sys.modules[PACKAGE + ".limits"]
                managed = sys.modules[PACKAGE + ".managed"]
                with patch.object(limits, "permit", return_value=15.2), patch.object(managed, "permit", return_value=target):
                    await ctrl.async_set_setpoint(-730)
                    if target == 15.2:
                        await ctrl.async_set_mode("on")
                        self.assertEqual(self.unit.words[6], 38)
                    else:
                        with self.assertRaises(Refused):
                            await ctrl.async_set_mode("on")
                        self.assertEqual(self.unit.writes, [])

    async def test_slow_pre_read_can_only_shorten_the_original_grant(self):
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            bus = ctrl.device.modbus_unit
            control = sys.modules[PACKAGE + ".control"]
            clock = Mock(return_value=1000.01)
            self.unit.before_read = lambda: setattr(clock, "return_value", 1002.41)
            with patch.object(control, "monotonic", clock), patch.object(control, "time", clock):
                await ctrl.async_set_setpoint(-730)
                original = ctrl._issued_wall, ctrl._expires
                await ctrl.async_set_mode("on")
                self.assertEqual((ctrl._issued_wall, ctrl._expires), original)
                self.assertEqual(ctrl._duration(), 19)
            self.assertEqual(len(self.unit.writes), 1)
            self.assertEqual(self.unit.words, [1, 0, 32730, 0, 32000, 2, 25, 0, 19])
            self.assertEqual(bus.owned, tuple(self.unit.words))
            self.assertEqual(bus.shortened_dispatches, 1)
            self.assertEqual(ctrl.device.dispatch_command.duration, 19)
            self.assertEqual(bus.fresh_ack("dispatch_duration"), 19)
            self.assertEqual(ctrl.dispatch_failures, 0)

    async def test_near_expiry_is_not_rescued_by_shortening(self):
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            # A delayed mode action leaves 4 s initially, then 2 s after reading.
            await ctrl.async_set_setpoint(650)
            ctrl._expires -= 17.5
            self.unit.before_read = lambda: setattr(ctrl, "_expires", ctrl._expires - 2)
            with self.assertRaises(Refused):
                await ctrl.async_set_mode("on")
            self.assertEqual(ctrl.last_failure_substage, "remaining_time")
            self.assertEqual(ctrl.last_failure_kind, "request expired")
            self.assertEqual((ctrl.mode, ctrl.setpoint), ("auto", 0))
            self.assertFalse(self.unit.writes)

    async def test_timeout_identifies_blocked_step_and_retains_shared_deadline(self):
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            control = sys.modules[PACKAGE + ".control"]
            self.assertEqual(control.WRITE_TIMEOUT, 3)
            await ctrl.async_set_setpoint(-300)
            async def blocked(*args):
                await asyncio.Event().wait()
            self.unit.read_holding_registers = blocked
            with patch.object(control, "WRITE_TIMEOUT", 0.03), self.assertRaises(Refused):
                await ctrl.async_set_mode("on")
            self.assertEqual(ctrl.last_failure_kind, "TimeoutError")
            self.assertEqual(ctrl.last_failure_substage, "pre_read")
            self.assertFalse(self.unit.writes)

    async def test_second_permit_plan_stop_after_active_and_expired_grants(self):
        for active in (True, False):
            self.unit = Unit()
            with self.subTest(active=active), isolated(self.unit) as driver:
                ctrl = await self.arm(driver)
                bus = ctrl.device.modbus_unit
                await ctrl.async_set_setpoint(-900)
                await ctrl.async_set_mode("on")
                if not active:
                    self.unit.words[0] = 0
                def changed(controller, power):
                    if power:
                        self.assertEqual(bus.owned is not None, active)
                        self.assertEqual(bus.last_ack_power, -900 if active else None)
                        raise CeasePower("plan")
                with patch.object(sys.modules[PACKAGE + ".managed"], "permit", changed):
                    if active:
                        await ctrl.async_set_setpoint(-1100)
                    else:
                        with self.assertRaises(Refused):
                            await ctrl.async_set_setpoint(-1100)
                self.assertEqual(len(self.unit.writes), 2 if active else 1)
                self.assertEqual(ctrl.zero_transitions["plan"], int(active))
                event = ctrl.recent_dispatch_events[-1]
                self.assertEqual(event["substage"], "second_permit")
                self.assertEqual(event["kind"], "plan")
                self.assertEqual(event["requested_w"], -1100)
                if active:
                    self.assertEqual(event["event"], "zero_confirmed")
                    self.assertEqual(self.unit.words[:3], [1, 0, 32000])
                    self.assertEqual((ctrl.mode, ctrl.setpoint), ("on", 0))
                else:
                    self.assertEqual(event["event"], "failure")
                    self.assertEqual((ctrl.mode, ctrl.setpoint), ("auto", 0))

    async def test_history_is_bounded_sanitized_and_passive_to_fetch(self):
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            await ctrl.async_set_setpoint(1200)
            await ctrl.async_set_mode("on")
            limits = sys.modules[PACKAGE + ".limits"]
            with patch.object(limits, "permit", side_effect=Refused("VitaPower: sensor.private_id")):
                for i in range(35):
                    with self.assertRaises(Refused):
                        await ctrl.async_set_setpoint(1000 + i)
                        await ctrl.async_set_mode("on")
                    if i == 0:
                        self.assertEqual(ctrl.recent_dispatch_events[-1]["release"], "confirmed")
            coordinator = Coordinator(self.hass, self.entry, "test", ctrl.device, None, None)
            coordinator.last_update_success = False
            coordinator._period = 0.9
            coordinator.data = None
            self.entry.runtime_data = NS(controller=ctrl, readings=coordinator, settings=coordinator)
            calls = len(self.unit.reads), len(self.unit.writes)
            diag = importlib.import_module(PACKAGE + ".diagnostics")
            result = await diag.async_get_config_entry_diagnostics(self.hass, self.entry)
            self.assertEqual((len(self.unit.reads), len(self.unit.writes)), calls)
            self.assertEqual(result["dispatch_failures"], 35)
            self.assertEqual(result["last_failure_substage"], "first_permit")
            history = result["recent_dispatch_events"]
            self.assertEqual(len(history), 32)
            self.assertEqual(history[-1]["requested_w"], 1034)
            self.assertIsNotNone(datetime.fromisoformat(history[-1]["at"]).tzinfo)
            for private in ("sensor.private_id", self.hass.profile, self.entry.data["host"]):
                self.assertNotIn(private, json.dumps(result))
            history[-1]["kind"] = "changed"
            self.assertNotEqual(ctrl.recent_dispatch_events[-1]["kind"], "changed")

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
            self.assertEqual(ctrl.last_failure_substage, "match_ack")
            self.assertEqual(ctrl.recent_dispatch_events[-1]["release"], "pending")

    async def test_replacement_during_read_never_receives_power(self):
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            await ctrl.async_set_setpoint(70)
            self.unit.before_read = lambda: setattr(self.hass, "profile", "fixed_16@L2-25")
            with self.assertRaises(Refused):
                await ctrl.async_set_mode("on")
            self.assertFalse(self.unit.writes)
            self.assertEqual(ctrl.setpoint, 0)
            self.assertEqual(ctrl.last_failure_substage, "second_permit")
            self.assertEqual(ctrl.recent_dispatch_events[-1]["release"], "not_required")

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


class PollPacing(unittest.IsolatedAsyncioTestCase):
    """Run the actual coordinator, vendor polling and read-only bus on a virtual clock."""

    async def simulate(self, slow_s, *, busy=False, ac_count=3, bms=102, fail=None):
        class Base:
            @classmethod
            def __class_getitem__(cls, item):
                return cls

            def __init__(self, hass, logger, *, config_entry, **kwargs):
                self.hass = hass
                self.name = kwargs["name"]
                self.config_entry = config_entry

        unit = Unit()
        with isolated(unit) as driver:
            sys.modules["homeassistant.config_entries"] = NS(ConfigEntry=object)
            sys.modules["homeassistant.helpers"].device_registry = NS()
            sys.modules["homeassistant.helpers.update_coordinator"] = NS(
                DataUpdateCoordinator=Base, UpdateFailed=Refused)
            sys.modules[PACKAGE + ".limits"].LocalLimits = Mock()
            del sys.modules[PACKAGE + ".coordinator"]
            module = importlib.import_module(PACKAGE + ".coordinator")
            now = 100.0
            async def sleep(delay):
                nonlocal now
                now += delay
            async def read(address, count):
                unit.reads.append(address)
                await sleep(0.15 if address == 0x0400 else slow_s)
                if address == fail:
                    raise ModbusError("synthetic failure")
                return [bms if index == 0x0115 else 0 for index in range(address, address+count)]

            unit.read_holding_registers = read
            bus = driver.ReadOnlyBus(unit)
            bus.controller = NS(busy=busy)
            device = driver.VitaPower(bus, serial_number="TEST")
            device.identity = NS(serial_number="TEST", firmware_inverter="test")
            hass = NS(is_stopping=False)
            cls = module.VitaPowerDataUpdateCoordinator
            with patch.object(cls, "_registered_device", return_value=None):
                co = cls(hass, NS(pref_disable_polling=False), "test", device,
                         device.async_update_readings, timedelta(seconds=.9), readings=True)
            co.firmware = NS(verified=True, version=NS(bms_raw=102), checked_at=now,
                             wrong_device=False, lost=Mock())
            co._observe_firmware = AsyncMock()
            co._clock_task = object()
            co.last_update_success = True
            groups = frozenset(("inverter", "battery", "dispatch", "system"))
            co.data = module.ReadingReport(groups, {}, dict.fromkeys(groups, now), {}, None)
            snapshots = []
            async def refresh():
                hass.is_stopping = True  # terminate the synthetic loop on any exception
                co.data = await co._async_update_data()
                snapshots.append(co.data)
                hass.is_stopping = len(bus.ac_receipts) >= ac_count or bool(co.data.failed)
                if len(snapshots) > 8:
                    hass.is_stopping = True
                    raise AssertionError("unexpected catch-up")
            co.async_refresh = refresh
            with patch.object(module._LOGGER, "exception", side_effect=AssertionError), \
                    patch.object(module, "asyncio", NS(sleep=sleep)), \
                    patch.object(module, "monotonic", lambda: now), \
                    patch.object(sys.modules[PACKAGE + ".passive"], "monotonic", lambda: now):
                await co._run_clock()
            self.assertFalse(unit.writes)
            return co, unit.reads, snapshots

    async def test_slow_groups_share_one_due_ac_tick_without_extra_reads(self):
        old, old_reads, _ = await self.simulate(1.0, busy=True)
        new, reads, snapshots = await self.simulate(1.0)
        self.assertCountEqual(old_reads, reads)
        self.assertEqual(reads, [0x0400, 0x0100, 0x0400, 0x0880, 0x08D4, 0x0400])
        self.assertEqual(old.ac_max_interval_ms, 3270)
        self.assertEqual(new.ac_max_interval_ms, 2270)
        self.assertEqual((old.ac_gaps_over_3s, new.ac_gaps_over_3s), (1, 0))
        self.assertIsNotNone(datetime.fromisoformat(old.ac_last_gap_at).tzinfo)
        self.assertEqual((old.ac_interleaved_polls, new.ac_interleaved_polls), (0, 1))
        self.assertEqual(len(snapshots), 2)
        self.assertAlmostEqual(snapshots[0].captured_s["battery"], 102.05)
        self.assertAlmostEqual(snapshots[0].captured_s["inverter"], 102.20)
        for group in ("dispatch", "system", "battery"):
            self.assertEqual(snapshots[0].captured_s[group], snapshots[1].captured_s[group])

    async def test_fast_or_slightly_delayed_bus_has_no_duplicate_tick(self):
        for delay in (.15, .40):
            with self.subTest(delay=delay):
                co, reads, _ = await self.simulate(delay, ac_count=5)
                self.assertEqual(len(reads), 8)
                self.assertEqual(reads.count(0x0400), 5)
                self.assertEqual(co.ac_interleaved_polls, int(delay == .40))
                receipts = list(co.device.modbus_unit.ac_receipts)
                self.assertTrue(all(b-a >= .899 for a,b in zip(receipts, receipts[1:])))

    async def test_changed_bms_or_failed_read_does_not_get_interleaved(self):
        changed, _, _ = await self.simulate(1, bms=103, ac_count=1)
        failed, _, snapshots = await self.simulate(1, fail=0x0100, ac_count=1)
        self.assertEqual(changed.ac_interleaved_polls, 0)
        self.assertEqual(failed.ac_interleaved_polls, 0)
        self.assertIn("battery", snapshots[0].failed)
        failed.firmware.lost.assert_called_once()


class Compatibility(unittest.TestCase):
    def test_domain_version_and_existing_translations(self):
        old = ROOT / "driver" / DRIVER.name
        read = lambda p: json.loads(p.read_bytes())
        current = read(DRIVER / "manifest.json")
        self.assertEqual(current["domain"], read(old / "manifest.json")["domain"])
        self.assertEqual(current["version"], "0.6.10")
        self.assertEqual((DRIVER / "LICENTIE-UPSTREAM.txt").read_bytes(),
                         (old / "LICENTIE-UPSTREAM.txt").read_bytes())
        for locale in ("en", "nl"):
            path = Path("translations") / f"{locale}.json"
            previous, now = read(old / path)["entity"], read(DRIVER / path)["entity"]
            for platform, entities in previous.items():
                self.assertTrue(set(entities).issubset(now[platform]))
            self.assertNotIn("cycle_efficiency", now["sensor"])
            self.assertIn("stable_efficiency", now["sensor"])
