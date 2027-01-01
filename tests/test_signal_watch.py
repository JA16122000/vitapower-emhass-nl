"""Check actual embedded diagnostics without starting HA, sockets or a writer."""
import asyncio
import importlib.util
import sys
from types import SimpleNamespace as NS
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1] / "custom_components/vitapower_setup"


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


reserve = load("reserve")
extra = load("driver/extra_registers")


class Inputs(unittest.TestCase):
    def setUp(self):
        self.w = reserve.SignalWatch()

    def feed(self, ts, grid=0, ac=-14, p1="ok", **kw):
        v = dict(grid=grid, ac=ac, tg=ts, ta=ts)
        v.update(kw)
        self.w.observe(ts, v, p1)

    def test_wait_for_baseline_and_distinguish_zero(self):
        self.feed(1, None, None)
        self.feed(2, 0, 0)
        self.feed(3, -300, -13)
        self.assertTrue(self.w.ready)
        self.assertIsNone(self.w.active)
        self.assertFalse(self.w.events)

    def test_p1_only_despite_normal_ac(self):
        self.feed(30)
        for t in range(31, 36):
            self.feed(t, None, -14)
        self.feed(36)
        event = self.w.summary()["events"][0]
        self.assertEqual(event["elapsed_s"], 5)
        self.assertIsNone(event["ac_since"])
        self.assertTrue(event["grid_missing"])
        self.assertFalse(event["overlap"])

    def test_bad_p1_coherence_with_fresh_grid(self):
        self.feed(30)
        self.feed(31, p1="invalid")
        self.feed(32)
        self.assertFalse(self.w.events[-1]["grid_missing"])
        self.assertEqual(self.w.events[-1]["p1_since"], 31)

    def test_simultaneous_loss_and_staggered_recovery(self):
        self.feed(30)
        self.feed(31, grid=None)
        self.feed(32, grid=None, ta=26.99)
        self.feed(33, ac=None)
        self.feed(34)
        e = self.w.events[-1]
        self.assertEqual((e["p1_since"], e["ac_since"], e["end_ts"]), (31, 32, 34))
        self.assertTrue(e["overlap"])
        self.assertEqual(e["end_reason"], "both_valid")

    def test_adjacent_gaps_do_not_prove_overlap(self):
        self.feed(1)
        self.feed(2, tg=2.1)
        self.feed(3, ac=float("nan"))
        self.feed(4)
        self.assertFalse(self.w.events[-1]["overlap"])

    def test_observer_pause_or_clock_jump_never_counts_as_outage(self):
        self.feed(90)
        self.feed(91, ac=None)
        self.feed(200, ac=None)
        self.feed(201)
        self.feed(200, ac=None)
        self.assertEqual(len(self.w.events), 1)
        self.assertEqual(self.w.events[0]["elapsed_s"], 0)
        self.assertEqual(self.w.events[0]["end_reason"], "observer_gap")
        self.assertEqual(self.w.breaks, 2)

    def test_bounded_copy_and_ac_only(self):
        self.feed(1)
        for i in range(30):
            self.feed(2 + 2*i, ac=None)
            self.feed(3 + 2*i)
        s = self.w.summary()
        self.assertEqual((len(s["events"]), s["events_dropped"]), (24, 6))
        s["events"][-1]["p1_since"] = 9
        self.assertIsNone(self.w.events[-1]["p1_since"])


class PassiveLog(unittest.IsolatedAsyncioTestCase):
    async def test_optional_timeout_keeps_length_without_response_or_identifier(self):
        class Unit:
            calls = 0

            async def read_holding_registers(self, address, count):
                self.calls += 1
                await asyncio.sleep(1)

        unit = Unit()
        cache = extra.ExtraRegisters()
        with patch.object(extra, "TIMEOUT_S", 0.001):
            for address in (0x012F, 0x0445, 0x044B):
                await cache._read_one(unit, address)
        s = cache.summary()
        self.assertEqual(unit.calls, 3)
        self.assertEqual([x["words"] for x in s["timeouts"]], [1, 3, 4])
        self.assertEqual(set(s["timeouts"][0]), {"at", "register", "words", "elapsed_ms"})
        self.assertEqual(s["timeouts_dropped"], 0)
        self.assertTrue(all(x["backoff_s"] == 300 for x in s["events"]))
        self.assertIsNone(cache.value("soc_calibration"))

    async def test_history_is_limited_and_not_overwritten_by_recovery(self):
        cache = extra.ExtraRegisters()
        for i in range(67):
            cache._error("timeout", 0x012F)
            cache._event(0x012F, "recovered", None, None)
        s = cache.summary()
        self.assertEqual((len(s["timeouts"]), s["timeouts_dropped"]), (64, 3))
        s["timeouts"][0].clear()
        self.assertEqual(cache.summary()["timeouts"][0]["words"], 1)

    async def test_timeout_backoff_survives_failed_primary_poll_without_stale_values(self):
        cache = extra.ExtraRegisters()
        cache.configure(True, 7)
        unit = NS(read_holding_registers=AsyncMock(side_effect=[TimeoutError(), [0]]))
        co = NS(hass=NS(states=NS(get=lambda key: NS(state="on", attributes={}))),
                firmware=NS(verified=True, checking=False, revision=7), ac_only=False)
        with patch.object(extra, "monotonic", return_value=100) as clock:
            await cache._read_one(unit, 0x012F)
            cache._data["backup_power"] = (100, 25)
            clock.return_value = 101
            await cache.after_poll(co, False, 102)
            self.assertFalse(cache.enabled)
            await cache.after_poll(co, True, 102)
            self.assertTrue(cache.enabled)
            self.assertIsNone(cache.value("backup_power"))
            clock.return_value = 399.9
            self.assertEqual(cache.candidate(1), 0x044B)
            clock.return_value = 400
            self.assertEqual(cache.candidate(1), 0x012F)
            await cache._read_one(unit, 0x012F)
            self.assertIsNotNone(cache.value("soc_calibration"))
            self.assertEqual(unit.read_holding_registers.await_count, 2)

    async def test_modbus_total_includes_each_optional_call_once(self):
        name = "test_diag_fixture"
        spec = importlib.util.spec_from_file_location(name + ".diagnostics", ROOT / "driver/diagnostics.py")
        diag = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {
            name + ".const": NS(CONF_READ_ONLY="read_only", DRIVER_VERSION="test"),
            name + ".coordinator": NS(VitaPowerConfigEntry=object),
        }):
            spec.loader.exec_module(diag)
        bus = NS(sequence=12, failures=0, ac_receipts=[], dc_receipts=[], timings=[])
        readings = NS(device=NS(modbus_unit=bus), data=None, last_update_success=False,
                      _period=1, ac_gaps_over_3s=0, ac_last_gap_at=None,
                      ac_max_interval_ms=0, ac_interleaved_polls=0)
        runtime = NS(readings=readings, settings=readings, controller=None)
        entry = NS(data={}, runtime_data=dict(driver=runtime))
        for count in (0, 3):
            if count:
                readings.extra_registers = extra.ExtraRegisters()
                readings.extra_registers.reads = count
            report = await diag.async_get_config_entry_diagnostics(None, entry)
            self.assertEqual(report["modbus_calls"], dict(
                poll_reads=12, optional_reads=count, dispatch_reads=0,
                dispatch_writes=0, total=12 + count))
