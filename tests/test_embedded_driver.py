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

    def _fresh_house_sample(self, f, wall, clock):
        f.readings.data.captured_s["inverter"] = clock.return_value - .6
        for eid, *_ in import_module(MODULE + ".limits").P1.values():
            f.states[eid].last_reported = old_limits.when(wall.return_value - .4)
            f.states[eid].attributes["source_reported_ts"] = wall.return_value - .4
        f.states["sensor.renamed"].last_reported = old_limits.when(wall.return_value)

    async def _owned_house(self, origin, *, grid=0, age=6, policy="Uit"):
        """Create a real owned house dispatch without network I/O."""
        limits = self._limits()
        managed = import_module(MODULE + ".managed")
        control = import_module(MODULE + ".control")
        now = old_limits.NOW
        wall, clock = Mock(return_value=now), Mock(return_value=1000)
        for module in (limits, managed, control):
            self.enterContext(patch.object(module, "time", wall))
            self.enterContext(patch.object(module, "monotonic", clock))
        f, _ = self._nom(limits, 650)
        f.hass.async_add_shutdown_job = Mock()
        f.wizard.async_on_unload = Mock()
        unit = Unit()
        bus = managed.ManagedBus(unit)
        device = import_module(MODULE + ".vendor.protocol").VitaPower(bus, serial_number="test-unit")
        for key in ("identity", "battery", "inverter", "system", "settings"):
            setattr(device, key, getattr(f.device, key))
        f.device = f.readings.device = device
        f.readings.firmware.checking = False
        ctrl = control.VitaPowerController(f.hass, f.wizard, f.readings)
        f.ctrl = bus.controller = f.config["driver"].controller = ctrl
        f.states["input_select.vp_netverkoop"].state = policy
        f.states["input_button.vp_netexport_kwartier"].state = old_limits.iso(now - 1000)
        f.plan.attributes["slots"][0].update(power_w=-650, band="high", solver_min_soc_pct=15,
                                               peak_min_soc_pct=15, reserve_credit_wh=0, peak_reserve_soc_pct=15)
        mode = f.states["input_select.vp_mode"]
        mode.state = origin
        panel = f.states["sensor.renamed"]
        panel.state = origin
        panel.attributes.update(recovery_w=0, nom_supported=True, ev_enabled=False)
        ctrl.async_start()
        await ctrl.async_apply()
        await ctrl.async_set_setpoint(-650)
        await ctrl.async_set_mode("on")
        self.assertEqual((bus.last_ack_power, bus.accepted, len(unit.writes)), (-650, 1, 1))
        self.assertEqual(unit.words[2], 32650)
        expected = dict(mode=origin, since=mode.last_changed.timestamp(), watts=-650)
        self.assertEqual(bus.house_dispatch(), expected if policy in ("Uit", "Alleen met knop") else None)

        # Current measurements agree with the confirmed, still active discharge.
        wall.return_value += age
        clock.return_value += age
        f.nom_sample(grid, ac=650)
        self._fresh_house_sample(f, wall, clock)
        return f, unit, bus, wall, clock

    async def _house_to_nom(self, origin="Automatisch", **kwargs):
        f, unit, bus, wall, clock = await self._owned_house(origin, **kwargs)
        mode = f.states["input_select.vp_mode"]
        panel = f.states["sensor.renamed"]
        changed = wall.return_value - .2
        panel.state = "NOM"
        panel.attributes["house_transition"] = dict(from_mode=origin, from_ts=mode.last_changed.timestamp(),
                                                    to_mode="NOM", to_ts=changed)
        mode.state, mode.last_changed = "NOM", old_limits.when(changed)
        return f, unit, bus, wall, clock

    async def test_return_during_an_identical_discharge_refresh_keeps_only_the_old_grant(self):
        for case in ("same", "other_watts", "other_reserve", "missing_grant", "expired",
                     "other_origin", "other_mode", "other_selector", "missing_edge", "late"):
            with self.subTest(case=case):
                f, unit, bus, wall, clock = await self._owned_house("Ontladen", policy="Alleen met knop")
                prior = bus.house_dispatch()
                old_power_since = bus.power_since
                op = f.states["sensor.renamed"].attributes
                if case == "other_reserve":
                    op["minimum_pct"] = 20
                elif case == "missing_grant":
                    bus.house_grant = None
                elif case == "expired":
                    # The prior lease still covers the pre-read, but not the ACK.
                    bus.last_seen = (clock.return_value - bus.last_ack_command.duration + .5, bus.last_seen[1])

                def at_readback():
                    if bus.submit_step != "readback":
                        return
                    unit.before_read = None
                    self.assertEqual(len(unit.writes), 2)
                    changed = wall.return_value
                    selector = f.add("input_select.vp_mode", "Automatisch")
                    selector.last_changed = selector.last_updated = selector.last_reported = old_limits.when(changed)
                    panel = f.states["sensor.renamed"]
                    panel.state = "Automatisch"
                    panel.last_reported = selector.last_changed
                    if case != "missing_edge":
                        op["house_transition"] = dict(
                            from_mode="NOM" if case == "other_mode" else "Ontladen",
                            from_ts=prior["since"] - (1 if case == "other_origin" else 0),
                            to_mode="Automatisch", to_ts=changed - (1 if case == "other_selector" else 0))
                    delay = 1.5 if case == "late" else .68
                    wall.return_value += delay
                    clock.return_value += delay

                unit.before_read = at_readback
                watts = -610 if case == "other_watts" else -650
                await f.ctrl.async_set_setpoint(watts)
                self.assertIsNone(unit.before_read)
                self.assertEqual([32000 - w[2] for _, w in unit.writes], [-650, watts])
                self.assertEqual((bus.last_ack_power, bus.accepted, bus.released), (watts, 2, 0))
                if case == "same":
                    self.assertEqual(bus.power_since, old_power_since)
                    self.assertEqual(bus.house_dispatch(), prior)
                else:
                    self.assertIsNone(bus.house_dispatch())

    async def test_nom_takes_over_only_the_running_house_discharge(self):
        for origin in ("Automatisch", "Ontladen"):
            for grid, policy in ((0, "Uit"), (1300, "Alleen met knop")):
                with self.subTest(origin=origin, grid=grid, policy=policy):
                    f, unit, bus, _, _ = await self._house_to_nom(origin, grid=grid, policy=policy)
                    await f.ctrl.async_set_setpoint(-650 - grid)
                    self.assertEqual([32000 - w[2] for _, w in unit.writes], [-650, -650])
                    self.assertEqual((bus.last_ack_power, bus.accepted, bus.released), (-650, 2, 0))
                    self.assertEqual(bus.nom_mode_since, f.states["input_select.vp_mode"].last_changed)
                    self.assertEqual(bus.house_dispatch(), dict(mode="NOM", since=bus.nom_mode_since.timestamp(),
                                                                watts=-650))

    async def test_nom_house_transfer_applies_tighter_live_limit_under_lock(self):
        f, unit, bus, _, _ = await self._house_to_nom()

        def before_read():
            unit.before_read = None
            f.battery.max_discharge_power = 327

        unit.before_read = before_read
        await f.ctrl.async_set_setpoint(-650)
        self.assertEqual([32000 - w[2] for _, w in unit.writes], [-650, -320])
        self.assertEqual(bus.last_ack_power, -320)

    async def _assert_house_stopped(self, f, unit, bus, *, request=-650, foreign=False):
        try:
            await f.ctrl.async_set_setpoint(request)
        except Refused:
            pass  # Lost ownership or invalid data can require a full release.
        self.assertIsNone(bus.house_dispatch())
        self.assertFalse(any(w[0] and w[2] != 32000 for _, w in unit.writes[1:]))
        if foreign:
            self.assertEqual(len(unit.writes), 1)
        else:
            self.assertTrue(unit.words[0] == 0 or unit.words[2] == 32000)

    async def test_nom_house_transfer_rejects_bad_origin_or_feedback(self):
        for case in ("reverse", "missing", "origin", "mode", "to_ts", "to_mode", "ack", "ac", "skew", "young",
                     "export", "stale", "reserve", "recovery", "fault", "policy", "sale", "target"):
            with self.subTest(case=case):
                policy = "Automatisch na koken" if case == "sale" else "Uit"
                f, unit, bus, wall, clock = await self._house_to_nom(age=3 if case == "young" else 6,
                                                                     policy=policy)
                op = f.states["sensor.renamed"].attributes
                if case == "missing":
                    op.pop("house_transition")
                elif case == "origin":
                    op["house_transition"]["from_ts"] -= 1
                elif case == "mode":
                    op["house_transition"]["from_mode"] = "Ontladen"
                elif case == "to_ts":
                    op["house_transition"]["to_ts"] -= 1
                elif case == "to_mode":
                    op["house_transition"]["to_mode"] = "Laden"
                elif case == "ack":
                    bus.last_ack_command = None
                    self.assertIsNone(bus.house_dispatch())
                elif case == "policy":
                    f.states["input_select.vp_netverkoop"].last_changed = old_limits.when(wall.return_value - 1)
                elif case == "sale":
                    f.states["input_select.vp_netverkoop"].state = "Uit"
                elif case == "target":
                    op["minimum_pct"] = 20
                elif case == "ac":
                    f.device.inverter.ac_power = 604
                elif case == "skew":
                    f.readings.data.captured_s["inverter"] = clock.return_value - 2.45
                elif case == "export":
                    f.states["sensor.vp_grid_power"].state = "-150"
                elif case == "stale":
                    f.readings.data.captured_s["inverter"] = clock.return_value - 2.51
                elif case == "reserve":
                    f.battery.soc = 15
                elif case == "recovery":
                    op["recovery_w"] = 300
                elif case == "fault":
                    f.device.inverter.fault = 1
                await self._assert_house_stopped(f, unit, bus, request=500 if case == "reverse" else -650)

    async def test_nom_house_transfer_rechecks_the_live_bus_and_edge_under_lock(self):
        for case in ("foreign", "inactive", "changed", "expired", "below_minimum"):
            with self.subTest(case=case):
                f, unit, bus, wall, clock = await self._house_to_nom()

                def before_read():
                    unit.before_read = None
                    if case == "foreign":
                        unit.words[2] += 1
                    elif case == "inactive":
                        unit.words[0] = 0
                    elif case == "changed":
                        f.states["sensor.renamed"].attributes["house_transition"]["from_ts"] -= 1
                    elif case == "below_minimum":
                        f.battery.max_discharge_power = 49
                    elif case == "expired":
                        wall.return_value += 5
                        clock.return_value += 5
                        self._fresh_house_sample(f, wall, clock)

                unit.before_read = before_read
                await self._assert_house_stopped(f, unit, bus, foreign=case == "foreign")
                self.assertIsNone(unit.before_read)
