"""The embedded AC observer measures receipts only. Replay inputs are not predictions."""
from datetime import datetime
import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase

import test_embedded_driver as embedded


class ACTiming(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        fixture = embedded.EmbeddedDriver()
        fixture.addCleanup = self.addCleanup
        fixture.setUp()
        self.f, self.unit, self.bus, self.wall, self.clock = await fixture._owned_house(
            "Automatisch", grid=-411)
        self.refresh = fixture._fresh_house_sample
        self.trace = self.bus.dispatch_trace
        self.command = self.f.ctrl.async_set_setpoint
        self.receive(0, 650)

    def advance(self, dt):
        self.clock.return_value += dt
        self.wall.return_value += dt

    def receive(self, dt, watts, age=0):
        self.advance(dt)
        self.f.device.inverter.ac_power = watts
        self.bus._received[0x040c] = (2, self.clock.return_value-age, None)
        self.bus.report(SimpleNamespace(updated={"inverter"}, failed={}), 1, None)

    def rows(self):
        return self.trace.diagnostics()["power_changes"]

    async def test_same_power_receipts_count_while_duplicates_and_old_reports_do_not(self):
        reads, writes = len(self.unit.reads), len(self.unit.writes)
        await self.command(0)
        self.receive(.2, 651, age=.3)  # before the ACK
        self.receive(.5, 650)
        self.receive(0, 650)
        self.receive(.1, 120, age=.2)  # older than the previous receipt
        self.receive(.8, 650)
        self.receive(1.2, 521)
        self.receive(.9, 302)
        self.receive(.9, 17)
        row = self.rows()[-1]
        self.assertEqual(row["ac_timing"], dict(
            receipts=5, max_interval_ms=1200, before_reaction=dict(ac_w=650, after_ack_ms=1600),
            reaction_to_target_ms=1800, unfinished_change=None))
        self.assertEqual([row[k]["after_ack_ms"] for k in ("first_ac", "reaction", "target")],
                         [700, 2800, 4600])
        self.assertEqual((len(self.unit.reads), len(self.unit.writes)), (reads+2, writes+1))

    async def test_second_cut_before_the_first_receipt_is_an_overlap(self):
        # Short interval between acknowledgements followed by an apparently
        # immediate AC fall. Keep both ACKs, and never infer which caused it.
        await self.command(-270)
        self.advance(.743)
        await self.command(-160)
        self.receive(.1265, 568)
        self.receive(1.63, 420)
        self.receive(1.795, 320)
        self.receive(.9, 270)
        self.receive(.8993, 192)
        first, second = self.rows()[-2:]
        self.assertEqual(first["result"], "superseded")
        self.assertEqual(first["ac_timing"]["receipts"], 0)
        self.assertIsNone(first["ac_timing"]["reaction_to_target_ms"])
        self.assertEqual(second["reaction"]["after_ack_ms"], 126.5)
        timing = second["ac_timing"]
        self.assertEqual(timing["unfinished_change"], dict(
            requested_w=-270, ack_at=first["ack_at"], ack_to_ack_ms=743, reaction_seen=False))
        self.assertIsNone(timing["before_reaction"])
        self.assertEqual(timing["reaction_to_target_ms"], 5224.3)
        self.assertEqual(second["result"], "target_seen")
        timing["unfinished_change"]["requested_w"] = 0
        self.assertEqual(self.rows()[-1]["ac_timing"]["unfinished_change"]["requested_w"], -270)

    async def test_renewal_preserves_intervals_and_no_inferred_motion_on_gap(self):
        await self.command(0)
        self.receive(.8, 650)
        await self.command(0)
        self.receive(.9, 490)
        self.receive(3.01, 12)
        row = self.rows()[-1]
        self.assertEqual(row["result"], "measurement_gap")
        self.assertEqual(row["reaction"]["after_ack_ms"], 1700)
        self.assertEqual(row["ac_timing"]["receipts"], 2)
        self.assertEqual(row["ac_timing"]["max_interval_ms"], 900)
        self.assertIsNone(row["ac_timing"]["reaction_to_target_ms"])
        self.assertIsNone(row["target"])
        self.f.nom_sample(600, ac=12)
        self.refresh(self.f, self.wall, self.clock)
        await self.command(-650)
        self.assertIsNone(self.rows()[-1]["ac_timing"]["unfinished_change"])

    async def test_repeated_cuts_are_bounded_and_follow_monotonic_receipt_time(self):
        for _ in range(14):
            for request in (-270, -160):
                self.advance(.026)
                await self.command(request)
        self.wall.return_value -= 600
        self.receive(.6, 181)
        rows = self.rows()
        self.assertEqual(len(rows), 24)
        self.assertLess(len(json.dumps(rows, allow_nan=False)), 32000)
        last = rows[-1]
        self.assertEqual(last["ac_timing"]["reaction_to_target_ms"], 0)
        self.assertIsNone(last["ac_timing"]["max_interval_ms"])
        self.assertEqual(last["ac_timing"]["unfinished_change"]["ack_to_ack_ms"], 26)
        elapsed = datetime.fromisoformat(last["target"]["at"])-datetime.fromisoformat(last["ack_at"])
        self.assertAlmostEqual(elapsed.total_seconds(), .6, delta=.0011)

    async def test_preexisting_match_has_no_reaction_or_adjustment_duration(self):
        self.receive(.1, 12)
        await self.command(0)
        self.receive(.7, 14)
        row = self.rows()[-1]
        self.assertEqual(row["result"], "in_band_before_ack")
        self.assertIsNone(row["reaction"])
        self.assertIsNone(row["ac_timing"]["reaction_to_target_ms"])
        self.assertIsNone(row["ac_timing"]["before_reaction"])
