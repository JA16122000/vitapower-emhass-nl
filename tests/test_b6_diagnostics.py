"""Observe the actual embedded transport with in-memory FC03/FC16 and independent clocks."""
import asyncio
from datetime import datetime
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_embedded_driver as embedded
from test_public_transport import Refused


class ChangeTraceTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        fixture = embedded.EmbeddedDriver()
        fixture.addCleanup = self.addCleanup
        fixture.setUp()
        self.f, self.unit, self.bus, self.wall, self.clock = await fixture._owned_house(
            "Automatisch", grid=-411)
        self.trace = self.bus.dispatch_trace
        self.ctrl = self.f.ctrl
        self.ac(650)

    def advance(self, seconds):
        self.clock.return_value += seconds
        self.wall.return_value += seconds

    def ac(self, watts, *, age=0, failed=False):
        self.f.device.inverter.ac_power = watts
        self.bus._received[0x040c] = (2, self.clock.return_value-age, None)
        report = SimpleNamespace(updated={"inverter"}, failed={"inverter": True} if failed else {})
        self.bus.report(report, 1, None)

    def changes(self):
        return self.trace.diagnostics()["power_changes"]

    async def test_check_reports_firmware_evidence_without_reading_the_device(self):
        counts = len(self.unit.reads), len(self.unit.writes)
        for value in (True, False, None):
            with patch.object(self.ctrl.readings, "firmware", SimpleNamespace(verified=value)):
                row = self.trace.check(self.ctrl, "first_permit", 0)
                self.assertIs(row["firmware_verified"], value)
        self.assertEqual((len(self.unit.reads), len(self.unit.writes)), counts)

    async def test_zero_controller_and_bus_wait_are_not_the_ack_or_ac(self):
        self.assertEqual(self.changes()[-1]["request_source"], "select")
        read, write = self.unit.read_holding_registers, self.unit.write_registers
        delay = iter([.021, .034])

        async def slow_read(*args):
            self.advance(next(delay))
            return await read(*args)

        async def slow_write(*args):
            self.advance(.090)
            await write(*args)

        self.unit.read_holding_registers = slow_read
        self.unit.write_registers = slow_write
        counts = len(self.unit.reads), len(self.unit.writes)
        async with self.bus._io:
            async with self.ctrl._lock:
                task = asyncio.create_task(self.ctrl.async_set_setpoint(0))
                await asyncio.sleep(0)
                self.advance(.120)
            await asyncio.sleep(0)
            self.advance(.060)
        await task
        row = self.changes()[-1]
        self.assertEqual((row["previous_w"], row["requested_w"]), (-650, 0))
        self.assertEqual(row["request_source"], "number")
        self.assertIsNone(self.ctrl._trace_request)
        self.assertEqual([row[k] for k in ("controller_wait_ms", "before_bus_ms", "bus_wait_ms",
                         "pre_read_ms", "checks_ms", "write_ms", "readback_ms",
                         "request_to_ack_ms")], [120, 0, 60, 21, 0, 90, 34, 325])
        delta = datetime.fromisoformat(row["ack_at"]) - datetime.fromisoformat(row["request_at"])
        self.assertAlmostEqual(delta.total_seconds(), .325, delta=.0011)
        self.assertEqual((row["grid_power"], row["grid_power_age_ms"]), (-411, 601))
        self.assertEqual((row["before_ac_w"], row["before_ac_age_ms"]), (650, 325))
        self.ac(0, age=.1)  # delayed, pre-ACK and never a reaction
        self.assertIsNone(self.changes()[-1]["first_ac"])
        for dt, watts in [(1.382, 651), (1.734, 381), (1.033, 57), (.906, 26)]:
            self.advance(dt)
            self.ac(watts)
        row = self.changes()[-1]
        self.assertEqual(row["result"], "target_seen")
        for key, watts, elapsed in [("first_ac", 651, 1382), ("reaction", 381, 3116),
                                    ("target", 26, 5055)]:
            self.assertEqual((row[key]["ac_w"], row[key]["after_ack_ms"]), (watts, elapsed))
        self.assertEqual((len(self.unit.reads), len(self.unit.writes)), (counts[0]+2, counts[1]+1))
        row["first_ac"]["ac_w"] = "changed"
        self.assertEqual(self.changes()[-1]["first_ac"]["ac_w"], 651)
        self.assertNotIn("test-unit", json.dumps(self.changes(), allow_nan=False))

    async def test_pre_ack_target_and_repeated_same_value_receipts(self):
        self.advance(.2)
        self.ac(15)
        await self.ctrl.async_set_setpoint(0)
        self.ac(15)
        self.assertIsNone(self.changes()[-1]["first_ac"])
        self.advance(.2)
        self.ac(15)
        row = self.changes()[-1]
        self.assertEqual(row["result"], "in_band_before_ack")
        self.assertIsNone(row["reaction"])
        self.assertEqual(row["target"]["after_ack_ms"], 200)

    async def test_renewals_cannot_overwrite_or_restart_a_change(self):
        await self.ctrl.async_set_setpoint(0)
        self.advance(.25)
        self.ac(500)
        for _ in range(30):
            await self.ctrl.async_set_setpoint(0)
        self.advance(.25)
        self.ac(10)
        changes = self.changes()
        self.assertEqual(len(changes), 2)
        self.assertEqual(changes[-1]["target"]["after_ack_ms"], 500)
        self.assertEqual(changes[-1]["reaction"]["after_ack_ms"], 250)
        self.assertEqual(len(self.trace.recent), 16)
        for _ in range(13):
            await self.ctrl.async_set_setpoint(-650)
            await self.ctrl.async_set_setpoint(0)
        self.assertEqual(len(self.changes()), 24)
        self.assertEqual(self.changes()[-2]["result"], "superseded")

    async def test_failed_or_gapped_receipts_never_imply_a_response(self):
        await self.ctrl.async_set_setpoint(0)
        self.advance(.8)
        self.ac(0, failed=True)
        self.ac(0)
        self.assertEqual(self.changes()[-1]["result"], "invalid_ac")
        self.assertEqual(self.changes()[-1]["invalid_ac_reason"], "read_failed")
        self.assertIsNone(self.changes()[-1]["target"])
        await self.ctrl.async_set_setpoint(-650)
        self.advance(3.2)
        self.ac(650)
        self.assertEqual(self.changes()[-1]["result"], "measurement_gap")
        self.assertIsNone(self.changes()[-1]["reaction"])

    async def test_invalid_ac_only_records_a_reason_for_an_open_change(self):
        now = self.clock.return_value
        cases = [(None, None, "missing_stamp"), (0, 0, "invalid_stamp"),
                 (float("nan"), 0, "invalid_stamp"), (now+.1, 0, "future_stamp"),
                 (now-2.501, 0, "receipt_too_old"), (now, float("inf"), "invalid_watts"),
                 (now, -4501, "invalid_watts"), (now, "private", "invalid_watts")]
        for i, (stamp, watts, reason) in enumerate(cases):
            with self.subTest(reason=reason, case=i):
                await self.ctrl.async_set_setpoint(-650 if i % 2 else 0)
                before = self.changes()[-1]
                self.assertEqual(before["result"], "observing")
                self.trace.observe_ac(stamp, watts)
                self.trace.observe_ac(None, None, failed=True)  # Cannot rewrite a closed change.
                self.assertEqual(self.changes()[-1], dict(before, result="invalid_ac",
                                                          invalid_ac_reason=reason))
        json.dumps(self.changes(), allow_nan=False)

    async def test_ac_age_and_watts_limits_remain_inclusive(self):
        await self.ctrl.async_set_setpoint(0)
        self.advance(2.6)
        self.trace.observe_ac(self.clock.return_value-2.5, 4500)
        self.trace.observe_ac(self.clock.return_value, -4500)
        row = self.changes()[-1]
        self.assertEqual(row["ac_timing"]["receipts"], 2)
        self.assertNotIn("invalid_ac_reason", row)

    async def test_release_ends_watch_without_an_additional_zero(self):
        await self.ctrl.async_set_setpoint(0)
        await self.ctrl.async_set_mode("auto")
        self.assertEqual(self.changes()[-1]["result"], "released")
        self.advance(.5)
        self.ac(0)
        self.assertIsNone(self.changes()[-1]["target"])
        self.assertEqual(len(self.changes()), 2)

    async def test_both_ac_signs_and_an_opposite_change(self):
        self.advance(.1)
        self.ac(-600)
        await self.ctrl.async_set_setpoint(0)
        self.advance(.7)
        self.ac(-690)
        self.assertIsNone(self.changes()[-1]["reaction"])
        self.advance(.8)
        self.ac(-555)
        self.advance(.9)
        self.ac(-45)
        row = self.changes()[-1]
        self.assertEqual(row["reaction"]["after_ack_ms"], 1500)
        self.assertEqual(row["target"]["after_ack_ms"], 2400)

    async def test_unknown_baseline_is_not_reconstructed_from_a_later_sample(self):
        self.advance(.2)
        # Corrupt only the observer's baseline. The real permit still needs
        # valid AC data and rejects a NaN in the controller itself.
        self.trace.observe_ac(self.clock.return_value, float("nan"))
        await self.ctrl.async_set_setpoint(0)
        self.advance(.9)
        self.ac(90)
        self.advance(.9)
        self.ac(20)
        row = self.changes()[-1]
        self.assertIsNone(row["before_ac_age_ms"])
        self.assertIsNone(row["before_ac_w"])
        self.assertIsNone(row["reaction"])
        self.assertEqual(row["first_ac"]["ac_w"], 90)
        self.assertEqual(row["target"]["ac_w"], 20)
        json.dumps(row, allow_nan=False)

    async def test_rejected_write_is_not_a_confirmed_change(self):
        def corrupt():
            if len(self.unit.writes) == 2:
                self.unit.words[2] += 1
                self.unit.before_read = None
        self.unit.before_read = corrupt
        with self.assertRaises(Refused):
            await self.ctrl.async_set_setpoint(0)
        self.assertEqual(len(self.changes()), 1)
        self.assertIsNone(self.ctrl._trace_request)

    async def test_observer_failure_does_not_affect_authorization(self):
        with patch.object(self.trace, "_power_change", side_effect=ValueError("never export")):
            await self.ctrl.async_set_setpoint(0)
        self.assertEqual(self.bus.last_ack_power, 0)
        self.assertEqual(self.trace.counters["observer_errors"], 1)
        self.assertNotIn("never export", json.dumps(self.trace.diagnostics()))
