"""Isolated NL bootstrap and dispatch tests, with a memory-only unit and HA boundaries."""
import asyncio
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import importlib
import importlib.util
import json
from pathlib import Path
import sys
from time import monotonic
from types import ModuleType, SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

from modbus_connection import ModbusError
from test_public_limits import Denied as Refused, Fixture, NOW, limits as real_limits, when

ROOT = Path(__file__).resolve().parents[1]
DRIVER = ROOT / "driver_nl" / "alphaess_modbus_vitapower"
PACKAGE = "_public_vitapower_nl"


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
             ChargeHandover=real_limits.ChargeHandover,
             SaleHandover=real_limits.SaleHandover,
             NomLimit=real_limits.NomLimit,
             observe_nom_match=real_limits.observe_nom_match,
             ChargeRestriction=real_limits.ChargeRestriction,
             profile_context=lambda hass: hass.profile)
        spec = importlib.util.spec_from_file_location(PACKAGE, DRIVER / "__init__.py")
        driver = importlib.util.module_from_spec(spec)
        sys.modules[PACKAGE] = driver
        spec.loader.exec_module(driver)
        yield driver


def dispatch_sensor(bus):
    """Load the actual HA-facing power sensor and its availability checks in isolation."""
    @dataclass(frozen=True, kw_only=True)
    class Description:
        key: str
        translation_key: str | None = None
        name: str | None = None
        native_unit_of_measurement: object = None
        device_class: object = None
        state_class: object = None
        entity_category: object = None
        suggested_display_precision: int | None = None

    class Base:
        available = True

        @classmethod
        def __class_getitem__(cls, item):
            return cls

        def __init__(self, coordinator):
            self.coordinator = coordinator

    sys.modules["homeassistant.components.sensor"] = NS(
        SensorDeviceClass=Mock(), SensorEntity=type("Sensor", (), {}),
        SensorEntityDescription=Description, SensorStateClass=Mock())
    sys.modules["homeassistant.helpers.entity"] = NS(EntityDescription=object)
    sys.modules["homeassistant.helpers.update_coordinator"] = NS(CoordinatorEntity=Base)
    sys.modules["homeassistant.helpers.entity_platform"] = NS(AddConfigEntryEntitiesCallback=object)
    sys.modules["homeassistant.helpers.event"].async_track_time_change = Mock()
    sys.modules["homeassistant.helpers.restore_state"] = NS(
        ExtraStoredData=object, RestoreEntity=type("Restore", (), {}))
    sys.modules["homeassistant.helpers.typing"] = NS(StateType=object)
    for key in ("PERCENTAGE", "EntityCategory", "UnitOfElectricCurrent", "UnitOfElectricPotential",
                "UnitOfEnergy", "UnitOfFrequency", "UnitOfPower", "UnitOfTemperature", "UnitOfTime"):
        setattr(sys.modules["homeassistant.const"], key, Mock())
    sensor = importlib.import_module(PACKAGE + ".sensor")
    block = NS(active=True, mode=2, power=-800, soc_target=20)
    device = NS(serial_number="TEST", dispatch=block, modbus_unit=bus)
    data = NS(failed={}, captured_s={"dispatch": monotonic() - 1}, updated={"dispatch"})
    coordinator = NS(device=device, device_info={}, last_update_success=True, data=data)
    desc = next(d for d in sensor.SENSOR_DESCRIPTIONS if d.key == "dispatch_power")
    return sensor.VitaPowerSensor(NS(coordinator_for=lambda group: coordinator), desc)


class ChargeRefusalDetails(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(real_limits, "time", return_value=NOW))
        self.enterContext(patch.object(real_limits, "monotonic", return_value=1000))

    def restriction(self, fixture, watts, name, ceiling, reason="charge restricted"):
        with self.assertRaises(real_limits.ChargeRestriction) as caught:
            real_limits.permit(fixture.ctrl, watts)
        err = caught.exception
        self.assertEqual(str(err), "VitaPower: " + reason)
        self.assertEqual((err.limiter, err.limits_w[name]), (name, ceiling))
        self.assertTrue(all(type(w) is int and w >= 0 for w in err.limits_w.values()))
        return err.limits_w

    def test_ac_bms_branch_and_grid_at_and_above_boundary(self):
        f = Fixture()
        f.states["input_number.vp_charge_limit_w"].state = "1320"
        f.hw["charge_ac_limit"] = "sensor.private_limiter"
        extra = f.add("sensor.private_limiter", 1300.8, unit_of_measurement="W")
        f.battery.max_charge_power = 1300.4
        # Both limits floor to 1300 W. The BMS is actually tighter.
        caps = self.restriction(f, 1301, "bms", 1300)
        self.assertEqual(caps, dict(grid=5405, local_ac=1320, extra_ac=1300, bms=1300, branch=3680))
        self.assertEqual(real_limits.permit(f.ctrl, 1300), 100)
        f.battery.max_charge_power = 3600
        self.restriction(f, 1301, "extra_ac", 1300)
        extra.state = "3500"
        self.restriction(f, 1321, "local_ac", 1320)
        f.states["input_number.vp_branch_limit_a"].state = "5"
        self.restriction(f, 1151, "branch", 1150)
        self.assertEqual(real_limits.permit(f.ctrl, 1150), 100)
        f.states["sensor.vp_grid_power"].state = "5750"
        f.states["sensor.vp_grid_current"].state = "25"
        self.restriction(f, 10, "grid", 0)
        f.states["sensor.vp_grid_current"].state = "40"
        self.restriction(f, 10, "grid", 0, "no grid headroom")
        f.states["input_number.vp_charge_limit_w"].state = "0"
        self.restriction(f, 10, "local_ac", 0, "AC limits unavailable")

    def test_operation_solar_recovery_and_wrong_mode(self):
        f = Fixture()
        operation = f.add("sensor.vp_bediening", "Laden", active=True, id="private-job",
                          minimum_pct=15, recovery_w=0, started_ts=NOW-1, until_ts=NOW+120,
                          power_w=800, kind="charge", source="mixed", override=False, target_pct=80)
        self.restriction(f, 810, "operation", 800)
        self.restriction(f, -10, "direction", 0)
        operation.attributes["source"] = "solar"
        f.states["sensor.vp_grid_power"].state = "-230"
        self.restriction(f, 210, "solar", 205)
        operation.attributes["source"] = "grid"
        self.restriction(f, 1010, "operation_grid_plus_solar", 1005)
        self.assertEqual(real_limits.permit(f.ctrl, 1005), 80)
        f = Fixture(mode="Automatisch")
        f.plan.attributes["slots"][0]["power_w"] = 0
        f.add("sensor.vp_bediening", "Automatisch", active=False, minimum_pct=15, recovery_w=300)
        f.battery.soc = 11
        self.restriction(f, 310, "recovery", 300)
        self.restriction(Fixture(mode="Stand-by"), 50, "mode", 0)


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

    async def test_dispatch_state_and_target_follow_one_poll_or_reply(self):
        with isolated(self.unit) as driver:
            bus = driver.ManagedBus(self.unit)
            sensor = dispatch_sensor(bus)
            self.assertEqual(sensor.native_value, -800)
            self.assertEqual(sensor.extra_state_attributes, {"dispatch_target_pct": 20})
            bus.publish([1, 0, 31200, 0, 32000, 2, 38, 0, 19])
            # A reply at the same power arriving between property reads cannot
            # graft a new target onto a previous HA state.
            self.assertEqual(sensor.extra_state_attributes, {"dispatch_target_pct": None})
            self.assertEqual(sensor.native_value, -800)
            self.assertEqual(sensor.extra_state_attributes, {"dispatch_target_pct": 15.2})
            bus.publish([1, 0, 31500, 0, 32000, 2, 39, 0, 19])
            self.assertEqual(sensor.native_value, -500)
            self.assertEqual(sensor.extra_state_attributes, {"dispatch_target_pct": 15.6})
            stamp = bus.last_seen[0]
            with patch.object(sys.modules[PACKAGE + ".managed"], "monotonic", return_value=stamp+7):
                self.assertEqual(sensor.native_value, -800)
                self.assertEqual(sensor.extra_state_attributes, {"dispatch_target_pct": None})
            now = monotonic()
            bus._received[0x0880] = (1, now)
            sensor.coordinator.data.captured_s["dispatch"] = now
            self.assertEqual(sensor.native_value, -800)
            self.assertEqual(sensor.extra_state_attributes, {"dispatch_target_pct": 20})
            self.assertFalse(self.unit.reads or self.unit.writes)

    async def test_dispatch_reply_never_fills_missing_values_from_poll(self):
        with isolated(self.unit) as driver:
            bus = driver.ManagedBus(self.unit)
            sensor = dispatch_sensor(bus)
            for active, raw, target, expected_power in (
                    (0, 32000, 0, 0), (1, 0, 38, None), (1, 31200, 251, -800)):
                bus.publish([active, 0, raw, 0, 32000, 2, target, 0, 19])
                self.assertEqual(sensor.native_value, expected_power)
                self.assertEqual(sensor.extra_state_attributes, {"dispatch_target_pct": None})
            bus.publish([1, 0, 31200, 0, 32000, 2, 38, 0, 19])
            del bus.last_seen[1]["dispatch_soc_target"]
            self.assertEqual(sensor.native_value, -800)
            self.assertEqual(sensor.extra_state_attributes, {"dispatch_target_pct": None})
            self.assertFalse(self.unit.reads or self.unit.writes)

    async def test_passive_dispatch_target_requires_current_valid_active_block(self):
        with isolated(self.unit) as driver:
            sensor = dispatch_sensor(driver.ReadOnlyBus(self.unit))
            block = sensor.coordinator.device.dispatch
            for raw in range(251):
                block.soc_target = raw * .4
                self.assertEqual(sensor.native_value, -800)
                self.assertEqual(sensor.extra_state_attributes, {"dispatch_target_pct": round(raw * .4, 1)})
            for invalid in (None, "15.2", True, 15.3, 100.4, float("nan")):
                block.soc_target = invalid
                self.assertEqual(sensor.native_value, -800)
                self.assertEqual(sensor.extra_state_attributes, {"dispatch_target_pct": None})
            block.soc_target = 15.2
            for block.mode, block.active in ((0, True), (2, False), (2, None)):
                self.assertEqual(sensor.native_value, -800)
                self.assertEqual(sensor.extra_state_attributes, {"dispatch_target_pct": None})
            block.active = True
            sensor.coordinator.data.failed["dispatch"] = "timeout"
            self.assertIsNone(sensor.native_value)
            self.assertEqual(sensor.extra_state_attributes, {"dispatch_target_pct": None})
            sensor.coordinator.data.failed.clear()
            sensor.coordinator.data.captured_s["dispatch"] -= 11
            self.assertIsNone(sensor.native_value)
            self.assertEqual(sensor.extra_state_attributes, {"dispatch_target_pct": None})
            sensor.coordinator.data.captured_s["dispatch"] = monotonic()
            sensor.coordinator.device.modbus_unit.close()
            self.assertIsNone(sensor.native_value)
            self.assertEqual(sensor.extra_state_attributes, {"dispatch_target_pct": None})
            self.assertFalse(self.unit.reads or self.unit.writes)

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

    async def replay_charge(self, before, after, requested, expected, sample, *,
                            first=False, revoke=False, inactive=False):
        """Use both real permits and an echoing in-memory inverter. No external I/O."""
        self.unit = Unit()
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            bus = ctrl.device.modbus_unit
            f = Fixture("fixed_8@single-25", mode="Automatisch")
            ctrl.hass = f.hass
            grid, volts, amps, ac, soc = sample
            f.states["sensor.vp_grid_power"].state = str(grid)
            f.states["sensor.vp_voltage"].state = str(volts)
            f.states["sensor.vp_grid_current"].state = str(amps)
            f.states["input_select.vp_netverkoop"].state = "Uit"
            f.add("sensor.vp_bediening", "Automatisch", active=False, minimum_pct=15, recovery_w=0)
            f.readings.data.captured_s = {"inverter": 999}
            f.device.inverter.ac_power = ac
            f.battery.soc = soc
            f.device.modbus_unit = bus
            slot = f.plan.attributes["slots"][0]
            slot.update(power_w=before, peak_min_soc_pct=15, solver_min_soc_pct=15)
            checks = []

            def replan():
                slot.update(power_w=after)
                self.unit.before_read = ctrl._clear if revoke else None

            def check(controller, power):
                f.ctrl._request_context = controller._request_context
                f.ctrl._grant_context = controller._grant_context
                f.ctrl._charge_owned = controller._charge_owned
                f.ctrl._issued_wall = controller._issued_wall
                f.ctrl.mode = controller.mode
                f.ctrl._duration = controller._duration
                f.device.dispatch_command = controller.device.dispatch_command
                result = real_limits.permit(f.ctrl, power)
                checks.append((power, slot["power_w"]))
                return result

            stub = sys.modules[PACKAGE + ".limits"]
            with (patch.object(real_limits, "time", return_value=NOW),
                  patch.object(real_limits, "monotonic", return_value=1000),
                  patch.object(sys.modules[PACKAGE + ".control"], "time", return_value=NOW),
                  patch.object(stub, "profile_context", real_limits.profile_context),
                  patch.object(stub, "permit", check),
                  patch.object(sys.modules[PACKAGE + ".managed"], "permit", check)):
                await ctrl.async_set_setpoint(requested)
                await ctrl.async_set_mode("on")
                checks.clear()
                if first:
                    replan()
                    if inactive:
                        def end_during_read():
                            self.unit.words[0] = 0
                            slot.update(power_w=before)
                            self.unit.before_read = None
                        self.unit.before_read = end_during_read
                        with self.assertRaises(Refused):
                            await ctrl.async_set_mode("on")
                        self.assertEqual(len(self.unit.writes), 1)
                        self.assertIsNone(ctrl._charge_owned)
                        self.assertIsNone(bus.owned)
                        self.assertEqual(ctrl.setpoint, 0)
                        return
                    await ctrl.async_set_mode("on")
                else:
                    self.unit.before_read = replan
                    await ctrl.async_set_setpoint(requested)
                self.assertEqual(len(checks), 2)
                self.assertEqual(checks[-1][1], after)
                self.assertEqual([32000-w[2] for _, w in self.unit.writes], [requested, expected])
                self.assertEqual(bus.last_ack_power, expected)
                if revoke:
                    self.assertEqual((ctrl.setpoint, ctrl.mode, ctrl._grant_context), (0, "auto", None))
                    self.assertEqual(ctrl.recent_dispatch_events[-1]["confirmed_w"], expected)
                    self.unit.before_read = None
                    await ctrl.async_shutdown()
                    self.assertIsNone(bus.owned)
                    return
                self.assertEqual(ctrl.setpoint, expected)
                self.assertEqual(ctrl.device.dispatch_command.power, -expected)
                self.assertEqual(ctrl._grant_context[8], before)
                self.assertEqual(ctrl.recent_dispatch_events[-1]["confirmed_w"], expected)
                self.assertEqual(ctrl.recent_dispatch_events[-1]["requested_w"], requested)
                self.assertEqual(ctrl.recent_dispatch_events[-1]["substage"],
                                 "first_permit" if first else "second_permit")
                self.assertEqual(ctrl.zero_transitions["plan"], 0)
                self.assertEqual(bus.released, 0)
                self.assertIsNone(bus.pending)
                self.assertEqual(bus.owned, tuple(self.unit.words))
                # Only a subsequent fresh decision may raise the setpoint.
                await ctrl.async_set_setpoint(after // 10 * 10)
                self.assertEqual(bus.last_ack_power, after // 10 * 10)
                self.assertEqual(len(self.unit.writes), 3)
                self.assertEqual(bus.dispatch_reads, 6)

    async def test_0412_larger_charge_plan_holds_2850_until_fresh_request(self):
        for first in (False, True):
            await self.replay_charge(2856, 2921, 2850, 2850,
                                     (3091, 235.1, 13.148, -2848, 61.6), first=first)

    async def test_0540_lower_charge_plan_writes_2070_without_zero(self):
        for first in (False, True):
            await self.replay_charge(2708, 2079, 2700, 2070,
                                     (2902, 234.5, 12.375, -2700, 88.8), first=first)

    async def test_handover_ack_cannot_restore_revoked_setpoint(self):
        await self.replay_charge(2708, 2079, 2700, 2070,
                                 (2902, 234.5, 12.375, -2700, 88.8), revoke=True)

    async def test_restored_forecast_cannot_restart_an_expired_handover(self):
        await self.replay_charge(2708, 2079, 2700, 2070,
                                 (2902, 234.5, 12.375, -2700, 88.8), first=True, inactive=True)

    @contextmanager
    def nom_link(self, ctrl):
        """Exercise both real live permits, the controller, transport and codec."""
        f = Fixture("fixed_8@single-25", "NOM")
        ctrl.hass = f.hass
        f.device.modbus_unit = ctrl.device.modbus_unit
        f.add("sensor.vp_bediening", "NOM", active=False, minimum_pct=15, recovery_w=800)
        f.nom_sample(800)
        clock = Mock(return_value=998)

        def check(controller, power):
            for attr in ("_request_context", "_grant_context", "mode", "_duration", "_holding_owned"):
                setattr(f.ctrl, attr, getattr(controller, attr))
            f.device.dispatch_command = controller.device.dispatch_command
            target = real_limits.permit(f.ctrl, power)
            controller._holding_owned = f.ctrl._holding_owned
            controller._nom_return_at = f.ctrl._nom_return_at
            return target

        stub = sys.modules[PACKAGE + ".limits"]
        managed = sys.modules[PACKAGE + ".managed"]
        with (patch.object(real_limits, "time", return_value=NOW),
              patch.object(real_limits, "monotonic", clock),
              patch.object(managed, "monotonic", clock),
              patch.object(sys.modules[PACKAGE + ".control"], "time", return_value=NOW),
              patch.object(stub, "profile_context", real_limits.profile_context),
              patch.object(stub, "permit", check),
              patch.object(stub, "CeasePower", real_limits.CeasePower),
              patch.object(managed, "CeasePower", real_limits.CeasePower),
              patch.object(managed, "permit", check)):
            yield f, clock

    async def test_nom_writer_advertises_local_capability(self):
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            coordinator = dispatch_sensor(ctrl.device.modbus_unit).coordinator
            @dataclass(frozen=True, kw_only=True)
            class Description:
                key: str
                translation_key: str
                native_min_value: int
                native_max_value: int
                native_step: int
                native_unit_of_measurement: object
                device_class: object
                mode: object
            sys.modules["homeassistant.components.number"] = NS(
                NumberDeviceClass=Mock(), NumberEntityDescription=Description,
                NumberMode=Mock(), RestoreNumber=type("Number", (), {"extra_state_attributes": None}))
            number = importlib.import_module(PACKAGE + ".number")
            runtime = NS(controller=ctrl, coordinator_for=lambda group: coordinator)
            writer = number.VitaPowerSetpointNumber(runtime, number.SETPOINT_DESCRIPTION)
            self.assertIs(writer.extra_state_attributes["nom_supported"], True)
            self.assertEqual(writer.extra_state_attributes["driver"], f"VitaPower NL {number.DRIVER_VERSION}")
            self.assertEqual(self.unit.writes, [])

    async def test_nom_return_to_auto_keeps_owned_zero_only_for_original_five_seconds(self):
        for change in ("normal", "expired", "foreign", "new_return", "replaced_origin", "power"):
            self.unit = Unit()
            with self.subTest(change=change), isolated(self.unit) as driver:
                ctrl = await self.arm(driver)
                bus = ctrl.device.modbus_unit
                with self.nom_link(ctrl) as (f, clock):
                    await ctrl.async_set_setpoint(0)
                    await ctrl.async_set_mode("on")
                    clock.return_value = 1000
                    await ctrl.async_set_setpoint(-500)
                    origin = bus.nom_mode_since
                    mode = f.add("input_select.vp_mode", "Automatisch")
                    mode.last_changed = when(NOW-2)
                    panel = f.states["sensor.vp_bediening"].attributes
                    panel.update(return_to_auto_ts=NOW-2, nom_return_from_ts=origin.timestamp())
                    def before_read():
                        self.unit.before_read = None
                        if change == "expired":
                            self.unit.words[0] = 0
                        elif change == "foreign":
                            self.unit.words[2] += 1
                        elif change == "replaced_origin":
                            panel["nom_return_from_ts"] -= 0.1
                    self.unit.before_read = before_read
                    if change in ("normal", "new_return"):
                        await ctrl.async_set_setpoint(0)
                        self.assertEqual((bus.nom_mode_since, bus.nom_return_at), (origin, NOW-2))
                        self.assertIsNone(ctrl._holding_owned)
                        self.assertIsNone(ctrl._nom_return_at)
                        if change == "normal":
                            await ctrl.async_set_setpoint(0)
                            self.assertEqual([32000-w[2] for _,w in self.unit.writes], [0, -500, 0, 0])
                            self.assertTrue(all(w[0] == 1 for _,w in self.unit.writes))
                            self.assertEqual((bus.released, ctrl.dispatch_failures), (0, 0))
                            # At exactly five seconds even another zero loses
                            # its exception. Keep unrelated sensors fresh.
                            with patch.object(real_limits, "time", return_value=NOW+3):
                                with self.assertRaisesRegex(Refused, "no recent operation end"):
                                    real_limits.permit(f.ctrl, 0)
                            continue
                        mode.last_changed = when(NOW-1)
                        panel["return_to_auto_ts"] = NOW-1
                    with self.assertRaises(Refused):
                        await ctrl.async_set_setpoint(100 if change == "power" else 0)
                    self.assertFalse(any(w[0] and w[2] != 32000 for _,w in self.unit.writes[2:]))
                    if change in ("foreign", "expired"):
                        self.assertEqual(len(self.unit.writes), 2)

    async def test_nom_does_not_inherit_zero_from_previous_mode(self):
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            bus = ctrl.device.modbus_unit
            with self.nom_link(ctrl) as (f, clock):
                f.add("input_select.vp_mode", "Stand-by")
                await ctrl.async_set_setpoint(0)
                await ctrl.async_set_mode("on")
                clock.return_value = 1000
                f.add("input_select.vp_mode", "NOM")
                await ctrl.async_set_setpoint(-500)
                self.assertEqual((bus.last_ack_power, bus.power_since), (0, 1000))
                clock.return_value = 1002
                f.readings.data.captured_s["inverter"] = 1000.8
                await ctrl.async_set_setpoint(-500)
                self.assertEqual([32000-w[2] for _,w in self.unit.writes], [0, 0, -500])
                self.assertEqual((bus.released, ctrl.dispatch_failures), (0, 0))

    async def test_nom_requires_physical_idle_after_zero_before_each_reversal(self):
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            bus = ctrl.device.modbus_unit
            with self.nom_link(ctrl) as (f, clock):
                await ctrl.async_set_setpoint(0)
                await ctrl.async_set_mode("on")
                self.assertEqual(bus.power_since, 998)
                clock.return_value = 1000
                await ctrl.async_set_setpoint(-800)
                self.assertEqual(self.unit.words[6], 38)  # 15.2% reserve
                f.nom_sample(-1600, 800)
                await ctrl.async_set_setpoint(770)
                self.assertEqual(bus.power_since, 1000)
                f.nom_sample(-800)
                await ctrl.async_set_setpoint(770)  # both samples still pre-zero
                clock.return_value = 1002
                f.readings.data.captured_s["inverter"] = 1000.8
                f.device.inverter.ac_power = 46
                await ctrl.async_set_setpoint(770)
                self.assertEqual(bus.power_since, 1000)
                f.device.inverter.ac_power = 0
                await ctrl.async_set_setpoint(770)
                self.assertEqual(self.unit.words[6], 250)
                f.nom_sample(800)
                f.readings.data.captured_s["inverter"] = 1001
                await ctrl.async_set_setpoint(-800)
                clock.return_value = 1004
                f.readings.data.captured_s["inverter"] = 1002.8
                await ctrl.async_set_setpoint(-800)
                self.assertEqual([32000-w[2] for _,w in self.unit.writes],
                                 [0, -800, 0, 0, 0, 770, 0, -800])
                self.assertTrue(all(words[0] == 1 for _, words in self.unit.writes))
                self.assertEqual(ctrl.zero_transitions["nom"], 4)
                self.assertEqual((bus.released, ctrl.dispatch_failures), (0, 0))

    async def test_nom_stale_ramp_p1_cannot_start_either_direction_after_physical_stop(self):
        for sign in (1, -1):
            self.unit = Unit()
            with self.subTest(sign=sign), isolated(self.unit) as driver:
                ctrl = await self.arm(driver)
                bus = ctrl.device.modbus_unit
                with self.nom_link(ctrl) as (f, clock):
                    await ctrl.async_set_setpoint(0)
                    await ctrl.async_set_mode("on")
                    clock.return_value = 1000
                    f.nom_sample(sign * 1000)
                    await ctrl.async_set_setpoint(-sign * 800)
                    f.nom_sample(-sign * 1600, sign * 800)
                    await ctrl.async_set_setpoint(sign * 770)
                    self.assertEqual(bus.last_ack_power, 0)
                    ctrl.device.inverter = f.device.inverter
                    def ac_poll(stamp, watts):
                        f.device.inverter.ac_power = watts
                        bus._received[0x040C] = (1, stamp, None)
                        report = bus.report(NS(updated={"inverter"}, failed={}), 0, None)
                        f.readings.data.captured_s = report.captured_s
                    def meter(age, watts):
                        f.states["sensor.vp_grid_power"].state = str(watts)
                        f.states["sensor.vp_grid_current"].state = str(abs(watts)/230)
                        for eid, *_ in real_limits.P1.values():
                            f.states[eid].attributes["source_reported_ts"] = NOW-age
                    clock.return_value = 1004
                    # P1 at 1003.20 still includes the old 800 W. AC at
                    # 1003.52 has stopped. An apparent 1,570 W is spurious.
                    meter(0.8, -sign * 1600)
                    ac_poll(1003.52, 0)
                    f.readings.data.captured_s["inverter"] = 1002.52
                    await ctrl.async_set_setpoint(sign * 1570)
                    self.assertEqual((bus.last_ack_power, bus.nom_match_at), (0, 1003.52))
                    f.readings.data.captured_s["inverter"] = 1003.52
                    await ctrl.async_set_setpoint(sign * 1570)
                    self.assertEqual((bus.last_ack_power, bus.nom_match_at), (0, 1003.52))
                    ac_poll(1003.61, sign * 100)
                    self.assertIsNone(bus.nom_match_at)
                    ac_poll(1003.87, 0)
                    meter(0.25, -sign * 1600)
                    await ctrl.async_set_setpoint(sign * 1570)
                    self.assertEqual((bus.last_ack_power, bus.nom_match_at), (0, 1003.87))
                    ac_poll(1003.99, 0)
                    meter(0.05, -sign * 800)
                    await ctrl.async_set_setpoint(sign * 1570)
                    expected = 770 if sign > 0 else -800
                    self.assertEqual([32000-w[2] for _, w in self.unit.writes],
                                     [0, -sign*800, 0, 0, 0, 0, expected])
                    self.assertIsNone(bus.nom_match_at)
                    self.assertEqual((bus.released, ctrl.dispatch_failures), (0, 0))

    async def test_nom_increase_waits_for_all_p1_after_physical_power_match(self):
        for sign in (1, -1):
            self.unit = Unit()
            with self.subTest(sign=sign), isolated(self.unit) as driver:
                ctrl = await self.arm(driver)
                bus = ctrl.device.modbus_unit
                with self.nom_link(ctrl) as (f, clock):
                    await ctrl.async_set_setpoint(0)
                    await ctrl.async_set_mode("on")
                    clock.return_value = 1000
                    f.nom_sample(-sign * 800 - (25 if sign > 0 else 0))
                    await ctrl.async_set_setpoint(sign * 800)
                    ctrl.device.inverter = f.device.inverter
                    def ac_poll(stamp, watts):
                        f.device.inverter.ac_power = -sign * watts
                        bus._received[0x040C] = (1, stamp, None)
                        report = bus.report(NS(updated={"inverter"}, failed={}), 0, None)
                        f.readings.data.captured_s = report.captured_s
                    def p1(age):
                        for eid, *_ in real_limits.P1.values():
                            f.states[eid].attributes["source_reported_ts"] = NOW-age
                    # Even after 3.2 s the P1 reading can predate physical
                    # delivery. An old 800 W must never be counted twice.
                    clock.return_value = 1004
                    ac_poll(1003.6, 800)
                    p1(0.7)
                    await ctrl.async_set_setpoint(sign * 1600)
                    self.assertEqual((bus.last_ack_power, bus.nom_match_at), (sign*800, 1003.6))
                    p1(0.3)
                    f.states["sensor.vp_voltage"].attributes["source_reported_ts"] = NOW-0.5
                    await ctrl.async_set_setpoint(sign * 1600)
                    self.assertEqual(bus.last_ack_power, sign * 800)
                    p1(0.25)
                    def mismatch_during_pre_read():
                        self.unit.before_read = None
                        ac_poll(1003.8, 754)
                    self.unit.before_read = mismatch_during_pre_read
                    await ctrl.async_set_setpoint(sign * 1600)
                    self.assertIsNone(bus.nom_match_at)
                    self.assertEqual(bus.last_ack_power, sign * 800)
                    ac_poll(1003.9, 800)
                    await ctrl.async_set_setpoint(sign * 1600)
                    self.assertEqual(bus.last_ack_power, sign * 800)
                    p1(0.05)
                    await ctrl.async_set_setpoint(sign * 1600)
                    self.assertEqual([32000-w[2] for _, w in self.unit.writes],
                                     [0] + [sign*800]*5 + [sign*1600])
                    self.assertIsNone(bus.nom_match_at)
                    self.assertEqual((bus.released, ctrl.dispatch_failures), (0, 0))

    async def test_nom_trims_at_either_or_both_permits_without_restoring_power(self):
        for sign in (-1, 1):
            with self.subTest(sign=sign), isolated(self.unit) as driver:
                ctrl = await self.arm(driver)
                bus = ctrl.device.modbus_unit
                with self.nom_link(ctrl) as (f, clock):
                    await ctrl.async_set_setpoint(0)
                    await ctrl.async_set_mode("on")
                    clock.return_value = 1000
                    for first, second, expected in ((530, 990, 530), (990, 480, 480),
                                                    (350, 200, 200), (660, 0, 0)):
                        def sample(watts):
                            f.nom_sample(-sign * watts - (25 if sign > 0 else 0))
                        sample(first)
                        def change():
                            self.unit.before_read = None
                            f.plan.attributes["slots"][0]["power_w"] = 3200
                            sample(second)
                        self.unit.before_read = change
                        await ctrl.async_set_setpoint(800 * sign)
                        self.assertEqual((bus.last_ack_power, ctrl.setpoint), (sign*expected, sign*expected))
                        self.assertEqual(ctrl.device.dispatch_command.power, -sign*expected)
                        event = ctrl.recent_dispatch_events[-1]
                        self.assertEqual(event["kind"], "nom")
                        self.assertEqual(event["event"], "nom_limit" if expected else "zero_confirmed")
                        self.assertIsNone(ctrl._sale_ack)
                    self.assertEqual([32000-w[2] for _,w in self.unit.writes],
                                     [0, 530*sign, 480*sign, 200*sign, 0])
                    self.assertEqual((bus.released, ctrl.dispatch_failures), (0, 0))
            self.unit = Unit()

    async def test_nom_second_permit_invalidates_stale_or_changed_authority(self):
        for issue in ("p1", "mode", "job", "bms", "ev", "soc", "ownership"):
            self.unit = Unit()
            with self.subTest(issue=issue), isolated(self.unit) as driver:
                ctrl = await self.arm(driver)
                bus = ctrl.device.modbus_unit
                with self.nom_link(ctrl) as (f, clock):
                    guard, _ = f.ev_priority()
                    await ctrl.async_set_setpoint(0)
                    await ctrl.async_set_mode("on")
                    clock.return_value = 1000
                    await ctrl.async_set_setpoint(-500)
                    def change():
                        self.unit.before_read = None
                        if issue == "p1":
                            f.states["sensor.vp_grid_power"].attributes["source_reported_ts"] = NOW-6
                        elif issue == "mode":
                            f.add("input_select.vp_mode", "Ontladen")
                        elif issue == "job":
                            f.states["sensor.vp_bediening"].attributes.update(active=True)
                        elif issue == "bms":
                            f.battery.max_discharge_power = 0
                        elif issue == "ev":
                            guard.return_value = 1000
                        elif issue == "soc":
                            f.battery.soc = 15.2
                        else:
                            self.unit.words[0] = 0
                    self.unit.before_read = change
                    if issue in ("ev", "bms", "soc"):
                        await ctrl.async_set_setpoint(-500)
                        self.assertEqual(bus.last_ack_power, 0)
                        self.assertEqual(bus.released, 0)
                    else:
                        with self.assertRaises(Refused):
                            await ctrl.async_set_setpoint(-500)
                        self.assertIsNone(bus.owned)
                    self.assertFalse(any(w[0] and w[2] != 32000 for _,w in self.unit.writes[2:]))

    async def replay_manual(self, *, mode="Verkopen", source="surplus", first=False,
                            change=None, second=None, expected=-3680, new_target=75.2, override=False):
        """Run both NL guards and the real wire encoder against a simulated battery."""
        self.unit = Unit()
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            bus = ctrl.device.modbus_unit
            f = Fixture("fixed_8@single-25", mode=mode)
            ctrl.hass = f.hass
            f.device.modbus_unit = bus
            f.readings.data.captured_s = {"inverter": 999}
            f.battery.soc = 96.4
            f.device.inverter.ac_power = 3681
            for key, val in (("grid_power", -3032), ("grid_current", 12.65), ("voltage", 239.7)):
                f.states["sensor.vp_" + key].state = str(val)
            f.add("input_text.vp_kookstatus", "")
            timed = source != "legacy" and mode in ("Verkopen", "Laden")
            op = f.add("sensor.vp_bediening", mode, active=timed, minimum_pct=15, recovery_w=0).attributes
            if timed:
                op.update(id="job", source=source, started_ts=NOW-60, until_ts=NOW+120,
                          power_w=3680, override=override, kind="sell" if mode=="Verkopen" else "charge",
                          target_pct=75.2 if mode=="Verkopen" else 100)
            row = f.plan.attributes["slots"][0]
            row.update(power_w=-508, solver_min_soc_pct=15, peak_min_soc_pct=20,
                       sale=dict(floor_pct=75.2 if source=="legacy" else 54.9,
                                 house_reserve_pct=20, ac_wh_per_pct=74))
            watts = {"Verkopen": -3680, "Ontladen": -500, "Laden": 800, "Stand-by": 0}[mode]
            if mode == "Laden":
                f.device.inverter.ac_power = -850
                f.states["sensor.vp_grid_power"].state = "0"
                f.states["sensor.vp_grid_current"].state = "0"
            checks = []

            def replan():
                self.unit.before_read = None
                row.update(power_w=-1085, solver_min_soc_pct=18, peak_min_soc_pct=21)
                if change:
                    change(f, row, op)

            def check(controller, power):
                for attr in ("_request_context", "_grant_context", "_sale_owned", "_sale_ack",
                             "_issued_wall", "mode", "_duration"):
                    setattr(f.ctrl, attr, getattr(controller, attr))
                f.device.dispatch_command = controller.device.dispatch_command
                result = real_limits.permit(f.ctrl, power)
                checks.append((power, row["power_w"]))
                return result

            stub = sys.modules[PACKAGE + ".limits"]
            with (patch.object(real_limits, "time", return_value=NOW),
                  patch.object(real_limits, "monotonic", return_value=1000),
                  patch.object(sys.modules[PACKAGE + ".control"], "time", return_value=NOW),
                  patch.object(stub, "profile_context", real_limits.profile_context),
                  patch.object(stub, "permit", check),
                  patch.object(stub, "CeasePower", real_limits.CeasePower),
                  patch.object(sys.modules[PACKAGE + ".managed"], "CeasePower", real_limits.CeasePower),
                  patch.object(sys.modules[PACKAGE + ".managed"], "permit", check)):
                await ctrl.async_set_setpoint(watts)
                await ctrl.async_set_mode("on")
                self.assertEqual(bus.last_ack_power, watts)
                checks.clear()
                if first:
                    replan()
                    if second:
                        def on_read():
                            self.unit.before_read = None
                            second(f, row, op)
                        self.unit.before_read = on_read
                else:
                    self.unit.before_read = replan
                deadline = ctrl._operation_end
                if expected is None:
                    with self.assertRaises(Refused):
                        await ctrl.async_set_mode("on")
                    self.assertFalse(any(words[0] and words[2] != 32000 for _,words in self.unit.writes[1:]))
                    return
                await ctrl.async_set_mode("on")
                self.assertEqual(ctrl._operation_end, deadline)
                self.assertEqual(len(self.unit.writes), 2)
                self.assertEqual([32000-words[2] for _,words in self.unit.writes], [watts, expected])
                self.assertTrue(all(words[0]==1 for _,words in self.unit.writes))
                self.assertEqual(ctrl.setpoint, expected)
                self.assertEqual(bus.last_ack_power, expected)
                self.assertEqual(bus.released, 0)
                self.assertEqual(ctrl.dispatch_failures, 0)
                self.assertIsNone(ctrl._sale_owned)
                self.assertEqual(checks[-1][1], row["power_w"])
                if mode == "Verkopen" and expected:
                    self.assertEqual(len(checks), 2)
                    self.assertEqual(self.unit.writes[-1][1][6], round(new_target*2.5))
                    self.assertEqual(ctrl.recent_dispatch_events[-1]["event"], "sale_handover")
                    self.assertEqual(ctrl.recent_dispatch_events[-1]["substage"],
                                     "first_permit" if first else "second_permit")
                    self.assertEqual(ctrl.recent_dispatch_events[-1]["confirmed_w"], expected)
                if mode == "Verkopen" and expected == 0:
                    self.assertEqual(ctrl.zero_transitions["plan"], 1)

    async def test_1950_manual_sale_keeps_3680_through_replan(self):
        for first in (True, False):
            for source in ("surplus", "fixed", "max", "legacy"):
                with self.subTest(source=source, first=first):
                    await self.replay_manual(first=first, source=source)

    async def test_replan_uses_new_surplus_and_stricter_reserve_without_increasing_power(self):
        for first in (True, False):
            await self.replay_manual(first=first, expected=-2540, new_target=90,
                                     change=lambda f,r,o:r["sale"].update(floor_pct=90))
            await self.replay_manual(first=first, expected=0, change=lambda f,r,o:r.update(power_w=500))
            await self.replay_manual(first=first, expected=0, change=lambda f,r,o:r.pop("sale"))
            await self.replay_manual(first=first, expected=0, change=lambda f,r,o:r["sale"].update(floor_pct=99))
            for source in ("fixed", "max"):
                await self.replay_manual(first=first, source=source, override=True,
                                         change=lambda f,r,o:r.update(power_w=500))

    async def test_sale_replans_retain_first_restriction_and_cannot_restore_lost_ownership(self):
        def tighten(f, row, op):
            row.update(power_w=-508)  # reserve changes on its own
            row["sale"].update(floor_pct=90)

        def loosen(f, row, op):
            row["sale"].update(floor_pct=54.9)

        def expire(f, row, op):
            self.unit.words[0] = 0

        def foreign(f, row, op):
            self.unit.words[2] -= 10

        await self.replay_manual(first=True, change=tighten, second=loosen,
                                 expected=-2540, new_target=90)
        for change in (expire, foreign):
            await self.replay_manual(first=True, change=tighten, second=change, expected=None)
            self.assertEqual(len(self.unit.writes), 1)

    async def test_sales_reject_a_changed_grant_stale_meter_or_safety_limit(self):
        for change in (lambda f,r,o:o.update(id="new"), lambda f,r,o:o.update(until_ts=NOW+180),
                       lambda f,r,o:o.update(target_pct=62), lambda f,r,o:o.update(sale_hold=True),
                       lambda f,r,o:o.update(source="solar"), lambda f,r,o:o.update(override=True),
                       lambda f,r,o:f.plan.attributes.update(valid=False),
                       lambda f,r,o:f.add("input_select.vp_netverkoop", "Uit"),
                       lambda f,r,o:f.add("input_text.vp_kookstatus", "unknown"),
                       lambda f,r,o:setattr(f.battery, "max_discharge_power", 1000),
                       lambda f,r,o:setattr(f.battery, "warning", 1),
                       lambda f,r,o:f.add("input_boolean.vp_calibration_hold", "on"),
                       lambda f,r,o:f.states["sensor.vp_grid_power"].attributes.update(source_reported_ts=NOW-10)):
            with self.subTest(line=change.__code__.co_firstlineno):
                await self.replay_manual(change=change, expected=None)
        for change in (lambda f,r,o:f.add("input_button.vp_netexport_kwartier", "unknown"),
                       lambda f,r,o:f.add("input_text.vp_kookstatus", "  "),
                       lambda f,r,o:f.add("input_select.vp_netverkoop", "Uit")):
            await self.replay_manual(source="legacy", change=change, expected=None)

    async def test_other_manual_modes_ignore_forecast_only_changes_at_both_permits(self):
        for first in (True, False):
            for mode, source, watts in (("Laden","mixed",800), ("Laden","solar",800),
                                        ("Laden","grid",800), ("Stand-by",None,0), ("Ontladen",None,-500)):
                with self.subTest(mode=mode, source=source, first=first):
                    await self.replay_manual(mode=mode, source=source, first=first, expected=watts)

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
            row = ctrl.device.modbus_unit.dispatch_trace.anomalies[-1]
            self.assertEqual(row["pre_read_ms"], row["elapsed_ms"])
            self.assertIsNone(row["checks_ms"])
            self.assertIsNone(row["write_ms"])
            self.assertIsNone(row["readback_ms"])

    async def test_trace_splits_slow_pre_read_from_timed_out_ack_and_release(self):
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            bus = ctrl.device.modbus_unit
            managed = sys.modules[PACKAGE + ".managed"]
            clock = Mock(return_value=1000.0)
            write, permit = self.unit.write_registers, managed.permit

            def read_delay():
                if len(self.unit.reads) == 2:
                    clock.return_value += 0.251
                    raise TimeoutError("private transport detail")
                clock.return_value += 2.537 if len(self.unit.reads) == 1 else 0.120

            async def slow_write(*args):
                clock.return_value += 0.200
                await write(*args)

            def second_permit(*args):
                clock.return_value += 0.010
                return permit(*args)

            self.unit.before_read = read_delay
            self.unit.write_registers = slow_write
            await ctrl.async_set_setpoint(0)
            with patch.object(managed, "monotonic", clock), patch.object(managed, "permit", second_permit):
                with self.assertRaises(Refused):
                    await ctrl.async_set_mode("on")
            trace = bus.dispatch_trace.diagnostics()
            failed = trace["anomalies"][-1]
            self.assertEqual((failed["stage"], failed["elapsed_ms"]), ("readback", 2998))
            self.assertEqual((failed["pre_read_ms"], failed["checks_ms"], failed["write_ms"],
                              failed["readback_ms"]), (2537, 10, 200, 251))
            self.assertNotIn("private transport detail", json.dumps(trace))
            release = trace["recent"][-1]
            self.assertEqual((release["outcome"], release["pre_read_ms"], release["write_ms"],
                              release["readback_ms"]), ("released", 120, 200, 120))
            self.assertEqual([words[0] for _, words in self.unit.writes], [1, 0])
            self.assertEqual(len(self.unit.reads), 5)

    async def test_trace_separates_bus_wait_and_skipped_operations(self):
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            bus = ctrl.device.modbus_unit
            clock = Mock(return_value=1000.0)
            with patch.object(sys.modules[PACKAGE + ".managed"], "monotonic", clock):
                async with bus._io:
                    waiting = asyncio.create_task(bus.submit(None))
                    await asyncio.sleep(0)
                    self.assertEqual(bus.submit_step, "bus_wait")
                    clock.return_value += 0.125
                await waiting
            row = bus.dispatch_trace.recent[-1]
            self.assertEqual((row["outcome"], row["bus_wait_ms"], row["elapsed_ms"]),
                             ("already_inactive", 125, 0))
            self.assertIsNone(row["write_ms"])
            self.assertIsNone(row["readback_ms"])
            self.assertFalse(self.unit.writes)

    async def test_ev_change_under_bus_lock_can_only_neutralise_the_owned_command(self):
        # Same command and panel throughout. Only the EV telemetry changes
        # during the read of the actual physical dispatch registers.
        for initial, request, live_limit in ((-230, -230, 1380), (800, 800, 500), (0, 800, 0)):
            self.unit = Unit()
            with self.subTest(initial=initial, request=request), isolated(self.unit) as driver:
                ctrl = await self.arm(driver)
                bus = ctrl.device.modbus_unit
                f = Fixture(mode="Automatisch")
                f.plan.attributes["slots"][0]["power_w"] = request
                guard, _ = f.ev_priority()

                def check(controller, watts):
                    try:
                        return real_limits.permit(f.ctrl, watts)
                    except real_limits.CeasePower as end:
                        raise CeasePower(str(end)) from None

                def changed():
                    self.unit.before_read = None
                    self.assertTrue(bus._io.locked())
                    self.assertEqual(guard.call_count, 1)
                    guard.return_value = live_limit

                with (patch.object(real_limits, "time", return_value=NOW),
                      patch.object(real_limits, "monotonic", return_value=1000),
                      patch.object(sys.modules[PACKAGE + ".limits"], "permit", check),
                      patch.object(sys.modules[PACKAGE + ".managed"], "permit", check)):
                    f.ctrl._grant_context = f.ctrl._request_context()
                    await ctrl.async_set_setpoint(initial)
                    await ctrl.async_set_mode("on")
                    self.assertEqual(bus.last_ack_power, initial)
                    guard.reset_mock()
                    self.unit.before_read = changed
                    await ctrl.async_set_setpoint(request)
                    self.assertEqual(guard.call_count, 2)
                    self.assertEqual((ctrl.mode, ctrl.setpoint, bus.last_ack_power), ("on", 0, 0))
                    self.assertEqual([w[:3] for _, w in self.unit.writes],
                                     [[1, 0, 32000-initial], [1, 0, 32000]])
                    self.assertEqual(ctrl.zero_transitions["ev"], 1)
                    self.assertEqual(ctrl.dispatch_failures, 0)
                    event = ctrl.recent_dispatch_events[-1]
                    self.assertEqual((event["event"], event["kind"], event["substage"]),
                                     ("zero_confirmed", "ev", "second_permit"))
                    self.assertEqual(bus.dispatch_trace.recent[-2]["outcome"], "ev_stop")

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
            self.assertTrue(result["dispatch_trace"]["recent"])
            result["dispatch_trace"]["recent"][-1]["stage"] = "changed"
            self.assertNotEqual(ctrl.device.modbus_unit.dispatch_trace.recent[-1]["stage"], "changed")

    async def test_charge_refusal_at_each_permit_snapshots_only_the_rejecting_limits(self):
        # Recorded samples around the load step, not the driver's exact inputs
        # at refusal. Move AC by one watt to cross the first boundary.
        before = (5628, 235.3, 23.918, -3161)
        step = (7587, 233.8, 32.451, -3159)
        changed = (7587, 233.8, 32.451, -3158)
        later = (4627, 236, 19.606, -20)
        for phase, watts, sample, ceiling in (
                ("first_permit", 1300, changed, 1299),
                ("second_permit", 1190, later, 1174)):
            self.unit = Unit()
            with self.subTest(phase=phase), isolated(self.unit) as driver:
                ctrl = await self.arm(driver)
                f = Fixture("fixed_8@single-25", mode="Automatisch")
                f.plan.attributes["slots"][0]["power_w"] = 3200
                bus = ctrl.device.modbus_unit

                def update(values):
                    grid, volts, amps, inverter = values
                    f.states["sensor.vp_grid_power"].state = str(grid)
                    f.states["sensor.vp_voltage"].state = str(volts)
                    f.states["sensor.vp_grid_current"].state = str(amps)
                    f.device.inverter.ac_power = inverter
                    self.unit.before_read = None

                def check(_, power):
                    return real_limits.permit(f.ctrl, power)

                with (patch.object(real_limits, "time", return_value=NOW),
                      patch.object(real_limits, "monotonic", return_value=1000),
                      patch.object(sys.modules[PACKAGE + ".limits"], "permit", check),
                      patch.object(sys.modules[PACKAGE + ".managed"], "permit", check)):
                    f.ctrl._grant_context = f.ctrl._request_context()
                    update(before)
                    await ctrl.async_set_setpoint(3200)
                    await ctrl.async_set_mode("on")
                    update(step)
                    self.assertEqual(check(ctrl, 1300), 100)
                    if phase == "first_permit":
                        update(sample)
                    else:
                        self.unit.before_read = lambda: update(sample)
                    with self.assertRaisesRegex(Refused, "dispatch refused or unconfirmed"):
                        await ctrl.async_set_setpoint(watts)
                    self.assertEqual([words[0] for _, words in self.unit.writes], [1, 0])
                    self.assertIsNone(bus.owned)
                    self.assertEqual((ctrl.mode, ctrl.setpoint), ("auto", 0))
                    event = ctrl.recent_dispatch_events[-1]
                    self.assertEqual((event["substage"], event["requested_w"], event["release"]),
                                     (phase, watts, "confirmed"))
                    self.assertEqual((event["kind"], event["charge_limiter"], event["charge_limit_w"]),
                                     ("charge restricted", "grid", ceiling))
                    self.assertEqual(event["charge_limits_w"], dict(
                        grid=ceiling, local_ac=3680, extra_ac=3680, branch=3680, bms=3680))
                    # Only a separate, fresh request inside the limit can resume.
                    await ctrl.async_set_setpoint(1140)
                    await ctrl.async_set_mode("on")
                    self.assertEqual(bus.last_ack_power, 1140)
                    self.assertEqual(len(ctrl.recent_dispatch_events), 1)

                coordinator = Coordinator(self.hass, self.entry, "test", ctrl.device, None, None)
                coordinator.last_update_success = False
                coordinator._period = 0.9
                coordinator.data = None
                self.entry.runtime_data = NS(controller=ctrl, readings=coordinator, settings=coordinator)
                diag = importlib.import_module(PACKAGE + ".diagnostics")
                calls = len(self.unit.reads), len(self.unit.writes)
                result = await diag.async_get_config_entry_diagnostics(self.hass, self.entry)
                self.assertEqual((len(self.unit.reads), len(self.unit.writes)), calls)
                for private in ("sensor.", "test-unit", "fixed_8", self.entry.data["host"]):
                    self.assertNotIn(private, json.dumps(result))
                saved = result["recent_dispatch_events"][-1]
                self.assertEqual(saved, event)
                saved["charge_limits_w"]["grid"] = 0
                self.assertEqual(event["charge_limits_w"]["grid"], ceiling)

    async def test_trace_distinguishes_an_active_dip_from_an_inactive_pre_read(self):
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            bus = ctrl.device.modbus_unit
            managed = sys.modules[PACKAGE + ".managed"]
            ctrl.device.settings.charge_cutoff_soc = 15.6
            ctrl.device.battery = NS(soc=14.8, max_charge_power=4050)
            ctrl.device.inverter = NS(ac_power=-1600)
            clock = Mock(return_value=1000.0)
            ctrl.readings.data = NS(captured_s={"inverter": 999.7, "battery": 999})
            with patch.object(managed, "monotonic", clock):
                await ctrl.async_set_setpoint(1720)
                await ctrl.async_set_mode("on")
                ctrl.device.inverter.ac_power = -14
                ctrl.device.battery.soc = 15.2
                clock.return_value = 1005
                await ctrl.async_set_setpoint(1720)
                trace = bus.dispatch_trace
                self.assertEqual(trace.recent[-1]["renewal_shadow"], "active")
                self.assertIsNone(trace.last_charge_end)
                self.unit.words = [0, 0, 32000, 0, 32000, 0, 0, 0, 90]
                ctrl.readings.data.captured_s.update(inverter=1009.75, battery=1009.5)
                clock.return_value = 1010
                await ctrl.async_set_setpoint(1720)
            self.assertEqual(len(self.unit.writes), 3)
            self.assertEqual(len(self.unit.reads), 6)
            self.assertEqual([w[2] for _, w in self.unit.writes], [30280] * 3)
            self.assertTrue(all(0 < w[8] <= 21 for _, w in self.unit.writes))
            row = trace.recent[-1]
            self.assertEqual(len(trace.anomalies), 1)
            self.assertEqual(row, trace.anomalies[-1])
            self.assertFalse(row["pre_active"])
            self.assertTrue(row["post_active"])
            self.assertEqual((row["pre_w"], row["post_w"], row["previous_w"]), (0, 1720, 1720))
            self.assertEqual((row["pre_duration_s"], row["post_duration_s"]), (90, self.unit.words[8]))
            self.assertEqual((row["target_pct"], row["post_target_pct"]), (15.6, 15.6))
            self.assertEqual((row["soc_pct"], row["measured_ac_w"], row["bms_charge_w"]),
                             (15.2, -14, 4050))
            self.assertEqual((row["battery_age_ms"], row["ac_age_ms"], row["since_ack_ms"]),
                             (500, 250, 5000))
            self.assertEqual((row["outcome"], row["renewal_shadow"]), ("accepted", "check_target_stop"))
            self.assertEqual(trace.last_charge_end["renewal_shadow"], "check_target_stop")
            self.assertEqual(trace.counters["charge_inactive"], 1)
            self.assertEqual(trace.counters["same_power_target"], 2)
            self.assertIsNotNone(datetime.fromisoformat(row["pre_at"]).tzinfo)

    async def test_unchanged_renewal_never_writes_power_after_proven_soc_stop(self):
        # Exercise the real limit evaluator and real transport, including
        # a target reached during the pre-read and an already expired command.
        from test_public_limits import Fixture, NOW, limits
        for timing in ("first", "second", "inactive"):
            self.unit = Unit()
            with self.subTest(timing=timing), isolated(self.unit) as driver:
                ctrl = await self.arm(driver)
                bus = ctrl.device.modbus_unit
                f = Fixture(mode="Laden")
                f.config["vp_bediening"] = True
                f.add("sensor.vp_bediening", "Laden", active=True, id="one", minimum_pct=15,
                      recovery_w=0, started_ts=NOW-1, until_ts=NOW+120, power_w=1720,
                      kind="charge", source="mixed", override=False, target_pct=15.6)
                f.battery.soc = 15.2
                ctrl.device.battery = f.battery

                def check(_, power):
                    try:
                        return limits.permit(f.ctrl, power)
                    except limits.CeasePower as end:
                        raise CeasePower(str(end)) from None

                def reached():
                    self.unit.before_read = None
                    f.battery.soc = 15.6
                    if timing == "inactive":
                        self.unit.words[0] = 0

                with (patch.object(limits, "time", return_value=NOW),
                      patch.object(limits, "monotonic", return_value=1000),
                      patch.object(sys.modules[PACKAGE + ".limits"], "permit", check),
                      patch.object(sys.modules[PACKAGE + ".managed"], "permit", check)):
                    f.ctrl._grant_context = f.ctrl._request_context()
                    await ctrl.async_set_setpoint(1720)
                    await ctrl.async_set_mode("on")
                    if timing == "first":
                        reached()
                    else:
                        self.unit.before_read = reached
                    if timing == "inactive":
                        with self.assertRaises(Refused):
                            await ctrl.async_set_setpoint(1720)
                        self.assertIsNone(bus.owned)
                        self.assertIsNone(bus.last_ack_command)
                        self.assertEqual(bus.dispatch_trace.last_charge_end["renewal_shadow"],
                                         "do_not_renew_target")
                    else:
                        await ctrl.async_set_setpoint(1720)
                        self.assertEqual(bus.last_ack_power, 0)
                        self.assertEqual(ctrl.zero_transitions["soc"], 1)
                    self.assertEqual([w[2] for _, w in self.unit.writes],
                                     [30280] if timing == "inactive" else [30280, 32000])
                    self.assertEqual(f.wizard.runtime_data["vp_charge_completed_id"], "one")
                    # A second call can pass through AUTO before the next
                    # panel tick. Even a different wattage cannot reopen it.
                    f.battery.soc = 15.2
                    with self.assertRaises(Refused):
                        await ctrl.async_set_setpoint(800)
                        await ctrl.async_set_mode("on")
                    self.assertEqual([w[2] for _, w in self.unit.writes if w[0] and w[2] < 32000],
                                     [30280])
                    self.assertIsNone(limits.permit(f.ctrl, 0))
                    f.states["sensor.vp_bediening"].attributes["id"] = "two"
                    await ctrl.async_set_setpoint(800)
                    await ctrl.async_set_mode("on")
                    self.assertEqual(self.unit.words[:3], [1, 0, 31200])
                    self.assertEqual(bus.last_ack_power, 800)
                    self.assertNotIn("vp_charge_completed_id", f.wizard.data)
                    self.assertNotIn('"one"', json.dumps(bus.dispatch_trace.diagnostics()))

    async def test_expired_unknown_and_superseded_charges_are_not_inferred_as_goal_stops(self):
        for change, expected in (("expired","expiry_possible"), ("stale","insufficient_data"),
                                 ("different","different_request"), ("early","check_inactive")):
            self.unit = Unit()
            with self.subTest(change=change), isolated(self.unit) as driver:
                ctrl = await self.arm(driver)
                bus = ctrl.device.modbus_unit
                clock = Mock(return_value=1000)
                ctrl.device.settings.charge_cutoff_soc = 15.6
                ctrl.device.battery.soc = 15.2 if change != "early" else 14.8
                with patch.object(sys.modules[PACKAGE + ".managed"], "monotonic", clock):
                    await ctrl.async_set_setpoint(800)
                    await ctrl.async_set_mode("on")
                    self.unit.words[0] = 0
                    clock.return_value = 1022 if change == "expired" else 1006
                    ctrl.readings.data = NS(captured_s={"battery": 995 if change=="stale" else 1005})
                    await ctrl.async_set_setpoint(850 if change == "different" else 800)
                self.assertEqual(bus.dispatch_trace.last_charge_end["renewal_shadow"], expected)
                self.assertEqual(len(self.unit.writes), 2)
                self.assertEqual(len(self.unit.reads), 4)

    async def test_trace_bound_and_observer_error_do_not_affect_control(self):
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            await ctrl.async_set_setpoint(250)
            await ctrl.async_set_mode("on")
            bus = ctrl.device.modbus_unit
            trace = bus.dispatch_trace
            for n in range(20):
                self.unit.words[0] = 0
                await ctrl.async_set_setpoint(250)
            self.assertEqual((len(trace.recent), len(trace.anomalies)), (16, 16))
            self.assertEqual(trace.counters["charge_inactive"], 20)
            self.assertEqual((len(self.unit.reads), len(self.unit.writes)), (42, 21))
            with patch.object(trace, "capture", side_effect=RuntimeError("sensor.private_id")):
                await ctrl.async_set_setpoint(0)
                self.assertEqual(bus.last_ack_power, 0)
                await ctrl.async_shutdown()
            self.assertEqual(trace.counters["observer_errors"], 2)
            self.assertEqual([w[0] for _, w in self.unit.writes[-2:]], [1, 0])
            self.assertNotIn("sensor.private_id", json.dumps(trace.diagnostics()))
            self.assertIsNone(bus.owned)

    async def test_active_registers_during_charge_dip_survive_normal_trace_rotation(self):
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            ctrl.device.settings.charge_cutoff_soc = 15.6
            ctrl.device.battery.soc = 15.2
            ctrl.device.inverter = NS(ac_power=-1710)
            bus = ctrl.device.modbus_unit
            trace = bus.dispatch_trace
            dips = {}
            self.hass.states["sensor.vp_bediening"] = NS(attributes={"charge_dips": dips})
            dip = dict(started_ts=1002, target_pct=15.6, soc_pct=15.2, confirmed_w=1720,
                       id="job-private", arbitrary="private-field")
            clock = Mock(return_value=1000)
            with patch.object(sys.modules[PACKAGE + ".managed"], "time", clock):
                await ctrl.async_set_setpoint(1720)
                await ctrl.async_set_mode("on")
                ctrl.device.inverter.ac_power = -15
                dips["active"] = dip
                for t in (1005, 1010):
                    clock.return_value = t
                    await ctrl.async_set_setpoint(1720)
                self.assertEqual(trace.diagnostics()["charge_dip_windows"][0]["samples"][-1]["phase"],
                                 "open")
                # The panel end is received after a pre-read. Reclassify
                # the 1010 sample against the real 1009.7 end timestamp.
                dips.update(active=None, last=dict(dip, end_ts=1009.7, result="resumed"))
                ctrl.device.inverter.ac_power = -1690
                for t in range(1015, 1115, 5):
                    clock.return_value = t
                    await ctrl.async_set_setpoint(1720)
            self.assertEqual((len(self.unit.reads), len(self.unit.writes)), (46, 23))
            self.assertTrue(all(w[2] == 30280 and w[6] == 39 for _, w in self.unit.writes))
            self.assertTrue(all(r["measured_ac_w"] == -1690 for r in trace.recent))
            self.assertFalse(trace.anomalies)
            self.assertEqual(trace.counters["dip_windows"], 1)
            snapshot = trace.diagnostics()["charge_dip_windows"]
            self.assertEqual(len(snapshot), 1)
            self.assertEqual(snapshot[0]["result"], "resumed")
            rows = snapshot[0]["samples"]
            self.assertEqual([r["phase"] for r in rows], ["before", "during", "after"])
            self.assertTrue(rows[1]["pre_active"])
            self.assertTrue(rows[1]["post_active"])
            self.assertEqual((rows[1]["pre_w"], rows[1]["pre_target_pct"]), (1720, 15.6))
            self.assertNotIn("private", json.dumps(snapshot))
            rows[1]["pre_w"] = 0
            self.assertEqual(trace.diagnostics()["charge_dip_windows"][0]["samples"][1]["pre_w"], 1720)

    async def test_short_dips_between_reads_have_no_invented_register_sample(self):
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            dips = {}
            self.hass.states["sensor.vp_bediening"] = NS(attributes={"charge_dips": dips})
            trace = ctrl.device.modbus_unit.dispatch_trace
            clock = Mock(return_value=1000)
            with patch.object(sys.modules[PACKAGE + ".managed"], "time", clock):
                await ctrl.async_set_setpoint(800)
                await ctrl.async_set_mode("on")
                for t in range(1005, 1040, 5):
                    clock.return_value = t
                    dips["last"] = dict(started_ts=t-3, end_ts=t-1, confirmed_w=800,
                                        result="private-field", soc_pct="sensor.private")
                    await ctrl.async_set_setpoint(800)
            report = trace.diagnostics()
            self.assertEqual(report["counters"]["dip_windows"], 7)
            self.assertEqual(len(report["charge_dip_windows"]), 4)
            for window in report["charge_dip_windows"]:
                self.assertEqual(window["result"], "other")
                self.assertEqual([r["phase"] for r in window["samples"]], ["before", "after"])
            self.assertNotIn("private", json.dumps(report))
            self.assertEqual((len(self.unit.reads), len(self.unit.writes)), (16, 8))

    async def test_long_pause_preserves_edges_and_rejects_restored_or_stale_data(self):
        with isolated(self.unit) as driver:
            ctrl = await self.arm(driver)
            dip = dict(started_ts=1001, confirmed_w=800)
            dips = {"active": dip}
            panel = NS(attributes={"charge_dips": dips, "restored": True})
            self.hass.states["sensor.vp_bediening"] = panel
            trace = ctrl.device.modbus_unit.dispatch_trace
            clock = Mock(return_value=1000)
            with patch.object(sys.modules[PACKAGE + ".managed"], "time", clock):
                await ctrl.async_set_setpoint(800)
                await ctrl.async_set_mode("on")
                clock.return_value = 1005
                await ctrl.async_set_setpoint(800)
                panel.attributes["restored"] = False
                clock.return_value = 1020
                await ctrl.async_set_setpoint(800)
                self.assertFalse(trace.diagnostics()["charge_dip_windows"])
                dip["started_ts"] = 1021
                for t in range(1025, 1085, 5):
                    clock.return_value = t
                    await ctrl.async_set_setpoint(800)
                dips.update(last=dict(dip, end_ts=1083, result="resumed"), active=None)
                clock.return_value = 1085
                await ctrl.async_set_setpoint(800)
            window = trace.diagnostics()["charge_dip_windows"][0]
            self.assertEqual(window["omitted"], 8)
            self.assertEqual([r["phase"] for r in window["samples"]],
                             ["before", "during", "during", "during", "during", "after"])
            self.assertEqual(trace.counters["observer_errors"], 0)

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
            mismatch = ctrl.device.modbus_unit.dispatch_trace.anomalies[0]
            self.assertEqual((mismatch["stage"], mismatch["outcome"]), ("match_ack", "failed"))
            self.assertNotEqual(mismatch["requested_w"], mismatch["post_w"])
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
        self.assertEqual(current["version"], "0.6.22")
        self.assertEqual((DRIVER / "LICENTIE-UPSTREAM.txt").read_bytes(),
                         (old / "LICENTIE-UPSTREAM.txt").read_bytes())
        for locale in ("en", "nl"):
            path = Path("translations") / f"{locale}.json"
            previous, now = read(old / path)["entity"], read(DRIVER / path)["entity"]
            for platform, entities in previous.items():
                self.assertTrue(set(entities).issubset(now[platform]))
            self.assertNotIn("cycle_efficiency", now["sensor"])
            self.assertIn("stable_efficiency", now["sensor"])
