"""Virtual FC03 tests for the NL optional observer. No network or HA needed."""

import asyncio
from datetime import datetime, timezone
from importlib import import_module
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from test_public_limits import Denied, Fixture, NOW, limits


def _driver(*, release=False):
    name = "_nl_register_tests"
    package = ModuleType(name)
    package.__path__ = [str(Path(__file__).resolve().parents[1] /
                            "driver_nl/alphaess_modbus_vitapower")]
    vendor = name + ".vendor.alphaess_modbus_vitapower"
    source = ModuleType(vendor)
    source.__path__ = [str(Path(package.__path__[0]) / "vendor/alphaess_modbus_vitapower")]
    source.VitaPower = source.Identity = source.UpdateReport = object
    with patch.dict(sys.modules, {
            name: package,
            "homeassistant.exceptions": NS(HomeAssistantError=Denied),
            "homeassistant.util": NS(dt=NS(now=lambda: None)),
            "homeassistant.config_entries": NS(ConfigEntry=object),
            "homeassistant.core": NS(HomeAssistant=object, HassJob=object, callback=lambda f: f),
            "homeassistant.helpers.event": NS(async_track_time_interval=Mock()),
            "homeassistant.helpers": NS(device_registry=NS()),
            "homeassistant.helpers.update_coordinator": NS(
                DataUpdateCoordinator=list, UpdateFailed=RuntimeError),
            "modbus_connection": NS(ModbusError=ValueError),
            "modbus_connection.model": NS(boolean=Mock(), gauge=Mock(), integer=Mock(),
                                          int32=Mock(), uint32=Mock()),
            vendor: source,
            vendor + ".model": NS(VitaPowerComponent=object, READABLE_RANGES=(
                (0x0100, 0x012D), (0x0400, 0x0440), (0x0880, 0x0888))),
            name + ".limits": limits,
    }):
        dispatch = import_module(vendor + ".dispatch")
        source.DispatchCommand = dispatch.DispatchCommand
        if release:
            return import_module(name + ".control"), import_module(name + ".managed"), dispatch
        return tuple(import_module(name + "." + part) for part in
                     ("extra_registers", "managed", "passive", "coordinator"))


def _text(s, n):
    data = s.ljust(2 * n, b"\x00")
    return [int.from_bytes(data[i:i + 2], "big") for i in range(0, 2*n, 2)]


class Registers(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.reg, self.managed, self.passive, self.coordinator = _driver()
        self.now = 100.0
        for mod in self.reg, self.managed, self.passive, self.coordinator:
            self.enterContext(patch.object(mod, "monotonic", lambda: self.now))
        self.enterContext(patch.object(self.managed, "asyncio", NS(sleep=self.pause)))
        self.enterContext(patch.object(self.coordinator, "asyncio", NS(sleep=self.pause)))
        self.state = NS(state="on", attributes={})
        self.blocks = {0x012F: [0], 0x044B: [0x8001, 2, 0xFFFF, 0xFFFF],
                       0x0445: [0xFFFE, 0xFFFF, 0xFEDC], 0x0654: _text(b"v1.2.3", 5),
                       0x074F: _text(b"CFU123A1", 4)}
        self.calls = []
        unit = NS(read_holding_registers=self.read)
        self.bus = self.managed.ManagedBus(unit)
        self.extra = self.bus.extra_registers
        dev = NS(modbus_unit=self.bus, battery=NS(module_count=2))
        hass = NS(states={self.reg.ENABLE_ENTITY: self.state}, is_stopping=False)
        self.co = NS(hass=hass, ac_only=True, device=dev, _period=0.9, data=NS(captured_s={}),
                     firmware=NS(verified=True, revision=0, checking=False))
        self.ctrl = self.bus.controller = NS(hass=hass, readings=self.co, busy=False, _started=True,
                                            device=dev, _stopping=False, _release_pending=False,
                                            _expires=0.0)

    async def pause(self, duration):
        self.now += duration

    async def read(self, address, count):
        self.assertTrue(self.bus._io.locked())
        self.calls.append((address, count))
        result = self.blocks.get(address, _text(b"PRIVATE1234", count))
        if isinstance(result, Exception):
            raise result
        return result

    async def tick(self, *, healthy=True, slack=0.80, stamp=True):
        self.bus.ac_receipts.append(self.now)
        self.co.data.captured_s = {"inverter": self.now} if stamp else {}
        await self.extra.after_poll(self.co, healthy, self.now + slack)

    async def test_disabled_restored_and_passive_do_not_read(self):
        self.assertFalse(hasattr(self.passive.ReadOnlyBus(None), "extra_registers"))
        self.assertFalse(self.extra.enabled)
        for state in [None, NS(state="on", attributes={"restored": True}),
                      NS(state="off", attributes={}), NS(state="unavailable", attributes={})]:
            self.co.hass.states[self.reg.ENABLE_ENTITY] = state
            await self.tick()
            self.assertFalse(self.extra.enabled)
        self.assertEqual(self.calls, [])

    async def test_piggyback_requires_current_receipt_and_reuses_normal_block(self):
        self.extra.configure(True)
        battery = self.blocks[0x0100] = [0] * 46
        battery[0x16:0x18] = [123, 0xFFFF]
        ac = self.blocks[0x0400] = [0] * 65
        ac[0x0E], ac[0x11], ac[0x1B] = 2356, 0xFFFB, 1234
        ac[0x36:0x3E] = [0x8000, 0, 0, 0xFF01, 1, 2, 0xF000, 4]
        for stamp in (None, self.now + 1, self.now - 11, float("nan")):
            self.extra.observe(0x0400, ac, stamp)
            self.assertIsNone(self.extra.value("backup_voltage"))
        self.assertEqual(await self.bus.read_holding_registers(0x0100, 46), battery)
        self.assertEqual(await self.bus.read_holding_registers(0x0400, 65), ac)
        self.assertEqual(self.calls, [(0x0100, 46), (0x0400, 65)])
        self.assertEqual(self.bus.sequence, 2)
        self.assertEqual(self.extra.reads, 0)
        self.assertEqual(self.extra.value("lmu_version"), 123)
        self.assertIsNone(self.extra.value("iso_version"))
        self.assertEqual(self.extra.value("backup_voltage"), 235.6)
        self.assertEqual(self.extra.value("backup_current"), -0.5)
        self.assertEqual(self.extra.value("backup_power"), 1234)
        self.assertEqual(self.extra.value("inverter_warning_1"), 0x80000000)
        self.assertEqual(self.extra.value("inverter_warning_2"), 0xFF01)
        self.assertEqual(self.extra.value("inverter_fault_2"), 0xF0000004)
        self.now += 10
        self.assertIsNone(self.extra.value("backup_power"))

    async def test_exact_allowlist_and_no_extra_receipts(self):
        self.co.device.battery.module_count = 12
        for _ in range(65):
            await self.tick()
            self.now += 4
        self.assertEqual(set(self.calls), {
            (0x012F, 1), (0x044B, 4), (0x0445, 3), (0x0654, 5), (0x064A, 10), (0x0753, 6),
            (0x074F, 4),
            *((0x02E0 + 16 * i, 16) for i in range(12))})
        self.assertEqual(self.calls.count((0x0390, 16)), 1)
        self.assertEqual(self.extra.value("soc_calibration"), 0)
        self.assertEqual(self.extra.value("inverter_extended_fault_1"), 0x80010002)
        self.assertEqual(self.extra.value("inverter_extended_fault_2"), 0xFFFFFFFF)
        self.assertEqual(self.extra.value("reactive_power"), -2)
        self.assertEqual(self.extra.value("apparent_power"), -292)
        self.assertEqual(self.extra.value("arm_firmware"), "v1.2.3")
        self.assertEqual(self.extra.value("ems_suffix"), "CFU123A1")
        for key in "inverter_serial", "wifi_serial", "module_1_serial", "module_12_serial":
            self.assertEqual(self.extra.value(key), "****1234")
        self.assertNotIn("PRIVATE", repr(vars(self.extra)))
        self.assertNotIn("serial", repr(self.extra.summary()))
        self.assertNotIn("1234", repr(self.extra.summary()))
        self.assertEqual((self.bus.sequence, self.bus.dispatch_reads, self.bus.dispatch_writes),
                         (0, 0, 0))
        self.assertFalse(self.bus._received)
        self.assertFalse(self.bus.timings)
        self.assertEqual(len(self.bus.ac_receipts), 65)
        self.extra.candidate(2)
        self.assertIsNone(self.extra.value("module_12_serial"))
        self.assertEqual(self.extra.value("module_2_serial"), "****1234")
        self.bus.close()
        self.assertIsNone(self.extra.value("module_2_serial"))

    async def test_module_count_boundaries_and_validation(self):
        for count in (None, True, 1.0, -1, 0, 1, 2, 13, 65535):
            self.extra.configure(False)
            self.calls.clear()
            self.co.device.battery.module_count = count
            for _ in range(28):
                self.now += 5
                await self.tick()
            self.assertEqual([addr for addr, _ in self.calls if 0x02E0 <= addr < 0x03A0],
                             [0x02E0 + 16 * i for i in range(count)] if type(count) is int
                             and 1 <= count <= 12 else [])
        for text in (b"SECRET12", b"1\x002.4", b"0.0", b"\xff\x02"):
            self.assertIsNone(self.reg._identity(_text(text, 5), serial=False))
        for text in (b"", b"ABCD", b"AA\nB1234", b"AA\x00B1234", b"\xffAA1234"):
            self.assertIsNone(self.reg._identity(_text(text, 6), serial=True))

    async def test_no_queue_and_live_control_priority(self):
        await self.tick(healthy=False)
        await self.tick(slack=0.39)
        await self.tick(stamp=False)
        async with self.bus._io:
            await self.tick()
        for obj, key, value in (
                (self.co, "ac_only", False), (self.co.firmware, "verified", False),
                (self.co.firmware, "checking", True), (self.ctrl, "_stopping", True),
                (self.ctrl, "_release_pending", True), (self.ctrl, "busy", True),
                (self.ctrl, "_started", False), (self.ctrl.hass, "is_stopping", True),
                (self.bus, "pending", object()), (self.ctrl, "_expires", self.now + 0.1)):
            with patch.object(obj, key, value):
                await self.tick()
        self.assertFalse(self.calls)
        self.assertEqual(self.extra.errors, 0)
        async def preempt(_):
            self.assertFalse(self.bus._io.locked())
            self.bus.dispatch_reads += 1
        with patch.object(self.managed.asyncio, "sleep", preempt):
            await self.tick()
        self.assertFalse(self.calls)
        await self.tick()
        await self.tick()
        self.assertEqual(self.calls, [(0x012F, 1)])
        self.assertEqual(self.extra.value("soc_calibration"), 0)
        self.now += 45
        self.assertIsNone(self.extra.value("soc_calibration"))
        self.assertFalse(self.extra.summary()["fields"]["soc_calibration"]["available"])

    async def test_optional_and_failed_reads_preserve_clock_cadence(self):
        co = self.co
        co.extra_registers = self.extra
        co.config_entry = NS(pref_disable_polling=False)
        co.last_update_success = True
        co.data.failed = {}
        starts = []
        self.blocks[0x012F] = TimeoutError("private message")
        self.blocks[0x0400] = [0] * 65

        async def refresh():
            starts.append(self.now)
            co._ac_started = self.now
            co.ac_only = len(starts) % 5 != 0
            self.now += 0.12
            await self.bus.read_holding_registers(0x0400, 65)
            co.data.captured_s = {"inverter": self.bus.ac_receipts[-1]}
            co.hass.is_stopping = len(starts) >= 25

        async def read(address, count):
            if address != 0x0400:
                self.now += 0.29
            return await self.read(address, count)

        co.async_refresh = refresh
        with patch.object(self.bus._writer, "read_holding_registers", read):
            await self.coordinator.VitaPowerDataUpdateCoordinator._run_clock(co)
        self.assertEqual(len(starts), 25)
        for a, b in zip(starts, starts[1:]):
            self.assertAlmostEqual(b - a, 0.9)
        self.assertEqual(self.bus.sequence, 25)
        self.assertEqual(len(self.bus.ac_receipts), 25)
        self.assertLessEqual(self.extra.reads, 6)
        self.assertGreater(self.extra.reads, 1)
        self.assertEqual(self.extra.errors, 1)
        self.assertEqual(self.extra.last_error, "timeout")
        self.assertFalse(self.bus.failures)

    async def test_failure_isolated_cooldown_and_no_error_text(self):
        for reply, code in (([0xFFFF], "unknown_value"), ([True], "invalid_response"),
                            ([0, 1], "invalid_response"), ([-1], "invalid_response"),
                            ([65536], "invalid_response"), ([], "invalid_response"),
                            (TimeoutError("PRIVATE"), "timeout"), (ValueError("PRIVATE"), "transport")):
            self.extra.configure(False)
            self.now += 5
            self.blocks[0x012F] = reply
            await self.tick()
            self.assertIsNone(self.extra.value("soc_calibration"))
            self.assertEqual(self.extra.summary()["last_error"], code)
            self.assertNotIn("PRIVATE", repr(self.extra.summary()))
            self.assertFalse(self.bus.failures)
            self.assertFalse(self.bus._io.locked())
            self.now += 100
            await self.tick()
            self.assertEqual(self.calls[-1], (0x044B, 4))
            self.assertEqual(self.extra.value("inverter_extended_fault_1"), 0x80010002)

    async def test_read_errors_are_distinct_from_unusable_content_and_internal_errors(self):
        def summary():
            return self.extra.summary()

        for address, reply, kind, detail, delay in (
            (0x074F, [0] * 4, "unknown_value", "blank", 21600),
            (0x0753, _text(b"BAD!PRIVATE", 6), "unknown_value", "unexpected_format", 21600),
            (0x012F, [0xFFFF], "unknown_value", "sentinel", 300),
            (0x012F, TimeoutError("PRIVATE"), "timeout", None, 300),
            (0x074F, ValueError("PRIVATE"), "transport", None, 21600),
            (0x0753, [0], "invalid_response", None, 21600),
        ):
            self.now += 21601
            self.blocks[address] = reply
            async with self.bus._io:
                await self.extra._read_one(self.bus._writer, address)
            evt = summary()["events"][-1]
            self.assertEqual(evt["register"], f"0x{address:04X}")
            self.assertEqual(evt["kind"], kind)
            self.assertEqual(evt.get("detail"), detail)
            self.assertEqual(evt["backoff_s"], delay)
            self.assertEqual(self.extra._due[address], self.now + delay)
            self.assertEqual(datetime.fromisoformat(evt["at"]).tzinfo, timezone.utc)
        self.assertEqual(summary()["blocks"]["0x074F"]["transport"], 1)
        self.assertEqual(summary()["blocks"]["0x0753"]["invalid_response"], 1)
        self.assertEqual(summary()["blocks"]["0x012F"]["timeout"], 1)
        self.assertEqual(summary()["internal_errors"], 0)
        self.blocks[0x012F] = [0]
        self.now += 21601
        with patch.object(self.reg, "_decode", side_effect=ValueError("PRIVATE")):
            await self.tick()
        stats = summary()
        self.assertEqual(stats["last_error"], "decode")
        self.assertEqual((stats["reads"], stats["errors"]), (7, 7))
        self.assertEqual((stats["read_errors"], stats["unusable_values"], stats["internal_errors"]),
                         (3, 3, 1))
        self.assertNotIn("PRIVATE", repr(stats))
        self.assertNotIn("serial", repr(stats))
        self.assertFalse(self.bus.failures)
        self.assertFalse(self.bus.timings)

    async def test_error_recovery_is_per_block_and_uses_elapsed_time(self):
        async def slow(address, count):
            self.now += 0.25
            return await self.read(address, count)

        self.blocks[0x012F] = TimeoutError("PRIVATE")
        with patch.object(self.bus._writer, "read_holding_registers", slow):
            await self.tick()
        self.now += 5
        await self.tick()  # unrelated successful read
        self.assertEqual(len(self.extra.summary()["events"]), 1)
        self.now += 295
        self.blocks[0x012F] = [0]
        await self.tick()
        stats = self.extra.summary()
        error, recovery = stats["events"]
        self.assertEqual(error["elapsed_ms"], 250)
        self.assertEqual(recovery["register"], "0x012F")
        self.assertEqual(recovery["kind"], "recovered")
        self.assertEqual(recovery["previous_kind"], "timeout")
        self.assertEqual(recovery["recovered_after_s"], 300.24)
        row = stats["blocks"]["0x012F"]
        self.assertEqual((row["reads"], row["ok"], row["timeout"], row["recovered"]), (2, 1, 1, 1))
        self.assertEqual(stats["last_error"], "timeout")
        self.assertEqual(stats["errors"], 1)
        self.assertEqual(self.extra.value("soc_calibration"), 0)

    async def test_diagnostic_history_bounded_detached_and_no_recovery_across_reset(self):
        self.blocks[0x012F] = TimeoutError("PRIVATE")
        for _ in range(18):
            await self.tick()
            self.now += 301
        self.extra.configure(False)
        self.blocks[0x012F] = [0]
        await self.tick()
        stats = self.extra.summary()
        self.assertEqual(len(stats["events"]), 16)
        self.assertEqual(stats["events_dropped"], 2)
        self.assertEqual(stats["blocks"]["0x012F"]["recovered"], 0)
        self.assertEqual(stats["errors"], 18)
        stats["events"][0]["kind"] = "changed"
        stats["blocks"]["0x012F"]["reads"] = 0
        self.assertEqual(self.extra.summary()["events"][0]["kind"], "timeout")
        self.assertEqual(self.extra.summary()["blocks"]["0x012F"]["reads"], 19)

    async def test_timeout_releases_bus_and_cancellation_propagates(self):
        started = asyncio.Event()
        async def hanging(*_):
            started.set()
            await asyncio.Event().wait()
        with patch.object(self.bus._writer, "read_holding_registers", hanging):
            with patch.object(self.reg, "TIMEOUT_S", 0.02):
                await asyncio.wait_for(self.tick(), timeout=0.5)
            self.assertEqual(self.extra.last_error, "timeout")
            self.assertFalse(self.bus._io.locked())
            self.now += 5
            started.clear()
            task = asyncio.create_task(self.tick())
            await asyncio.wait_for(started.wait(), timeout=0.5)
            self.assertTrue(self.bus._io.locked())
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertFalse(self.bus._io.locked())
        self.assertFalse(self.bus.failures)
        self.blocks[0x0400] = [0] * 65
        await self.bus.read_holding_registers(0x0400, 65)
        self.assertEqual(self.bus.sequence, 1)

    async def test_opt_out_or_firmware_change_discards_cache(self):
        await self.tick()
        self.assertEqual(self.extra.value("soc_calibration"), 0)
        self.co.firmware.revision += 1
        await self.tick()
        self.assertIsNone(self.extra.value("soc_calibration"))
        self.now += 5
        await self.tick()
        self.assertEqual(self.extra.value("soc_calibration"), 0)
        self.state.state = "off"
        await self.tick()
        self.assertFalse(self.extra.enabled)
        self.assertIsNone(self.extra.age("soc_calibration"))


class CalibrationHold(unittest.IsolatedAsyncioTestCase):
    async def test_release_only_exact_owned_dispatch_during_hold(self):
        control, managed, dispatch = _driver(release=True)
        self.enterContext(patch.object(limits, "time", return_value=NOW))
        self.enterContext(patch.object(limits, "monotonic", return_value=1000))
        for mode, power in (("Laden", -100), ("Stand-by", 0), ("Ontladen", 100)):
            for case in ("owned", "expired", "unowned", 2, 4, 6, 8):
                with self.subTest(mode=mode, case=case):
                    f = Fixture(mode=mode)
                    limits.permit(f.ctrl, -power)
                    f.add("input_boolean.vp_calibration_hold", "on")
                    with self.assertRaises(Denied):
                        limits.permit(f.ctrl, -power)
                    f.readings.device = f.device
                    f.readings.firmware.checking = False
                    cmd = dispatch.DispatchCommand(power=power, duration=19, target_soc=48)
                    expected = cmd.registers()[:9]
                    physical, writes = list(expected), []

                    async def read(address, n):
                        self.assertEqual(address, 0x0880)
                        return physical[:n]

                    async def write(address, words):
                        self.assertEqual(address, 0x0880)
                        writes.append(tuple(words))
                        physical[:] = words[:9]

                    unit = NS(read_holding_registers=read, write_registers=write)
                    bus = f.device.modbus_unit = managed.ManagedBus(unit)

                    async def stop():
                        await bus.submit(None)
                        f.device.dispatch_command = None

                    f.device.async_stop_dispatch = stop
                    f.device.dispatch_command = cmd
                    ctrl = bus.controller = control.VitaPowerController(f.hass, f.driver, f.readings)
                    ctrl._started, ctrl._release_pending, ctrl.mode = True, False, "on"
                    ctrl.setpoint = -power
                    bus.last_ack_command, bus.last_ack_power, bus.owned = cmd, -power, expected
                    bus.extra_registers.configure(True, 0)
                    if case == "expired":
                        physical[:] = dispatch.STOP_REGISTERS[:9]
                    if case == "unowned":
                        bus.owned = f.device.dispatch_command = None
                    if isinstance(case, int):
                        # A single differing register makes this someone else's grant.
                        physical[case] += 1
                        with self.assertRaises(Denied):
                            await ctrl.async_set_mode("auto")
                        self.assertTrue(ctrl._release_pending)
                        self.assertIsNone(bus.owned)
                        with self.assertLogs(control._LOGGER, "WARNING"):
                            await ctrl._watchdog(None)
                        self.assertTrue(ctrl._release_pending)
                        physical[:] = dispatch.STOP_REGISTERS[:9]
                        await ctrl._watchdog(None)
                    else:
                        await ctrl.async_set_mode("auto")
                    self.assertEqual(writes, [dispatch.STOP_REGISTERS] if case == "owned" else [])
                    self.assertFalse(ctrl._release_pending)


if __name__ == "__main__":
    unittest.main()
