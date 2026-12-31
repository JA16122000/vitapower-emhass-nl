"""Exercise the real embedded transport at both sides of a mode change."""
import json
import unittest

import test_idle_transition as idle
from test_public_limits import when
from test_public_transport import Refused


class WakeDriverTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fixture = self.fixtures = idle.IdleTransitionTests()
        fixture.addCleanup = self.addCleanup
        fixture.setUp()

    async def hold(self):
        f, unit, bus, wall, clock = await self.fixtures.idle("Stand-by")
        f.device.inverter.work_mode = 0
        f.device.inverter.ac_power = 0
        self.fixtures.fixture._fresh_house_sample(f, wall, clock)
        return f, unit, bus, wall, clock

    def start(self, f, wall, source="mixed"):
        now = wall.return_value
        mode = f.states["input_select.vp_mode"]
        mode.state, mode.last_changed = "Laden", when(now)
        panel = f.states["sensor.renamed"]
        panel.state = "Laden"
        panel.attributes.update(active=True, id="private-test-job", started_ts=now,
                                until_ts=now + 600, kind="charge", source=source,
                                power_w=1200, target_pct=85, override=False)

    async def test_inflight_zero_then_manual_charge_without_planned_charge(self):
        f, unit, bus, wall, clock = await self.hold()
        c = f.ctrl
        before = bus.last_seen

        def edge():
            unit.before_read = None
            self.start(f, wall)
        unit.before_read = edge
        await c.async_set_setpoint(0)
        self.assertIs(bus.last_seen, before)
        self.assertEqual(len(unit.writes), 2)
        self.assertEqual((c.mode, c.dispatch_failures, c.charging_wake_id), ("on", 0, None))

        seen = []
        def progress():
            seen.append((c.charging_wake_pending_id, c.charging_wake_id))
        unit.before_read = progress
        await c.async_set_setpoint(1200)
        self.assertIn(("private-test-job", None), seen)
        self.assertEqual(c.charging_wake_id, "private-test-job")
        self.assertIsNone(c.charging_wake_pending_id)
        self.assertEqual((c.mode, unit.words[0], c.setpoint), ("auto", 0, 0))
        since = c.charging_wake_since

        for mode in (0, 5, 7, 1):
            wall.return_value += 2
            clock.return_value += 2
            self.fixtures.fixture._fresh_house_sample(f, wall, clock)
            f.device.inverter.work_mode = mode
            await c.async_set_setpoint(1100)
            self.assertEqual(len(unit.writes), 3)
            await c.async_set_mode("on")
            self.assertEqual(c.charging_wake_since, since)
            if mode != 1:
                self.assertEqual((len(unit.writes), c.mode), (3, "auto"))
        self.assertEqual([words[:3] for _, words in unit.writes[2:]], [[0, 0, 32000], [1, 0, 30900]])
        self.assertEqual((bus.last_ack_power, c.dispatch_failures, c.charging_wake_id), (1100, 0, None))
        self.assertEqual(c.charging_wake_ack_id, "private-test-job")
        self.assertEqual(c.charging_wake_ack_since, clock.return_value)
        self.assertNotIn("private-test-job", json.dumps(bus.dispatch_trace.diagnostics()))

    async def test_zero_only_solar_holds_do_not_request_a_wake(self):
        f, unit, bus, wall, clock = await self.hold()
        self.start(f, wall, "solar")
        await self.fixtures.renew(f, unit, bus, 0)
        self.assertIsNone(f.ctrl.charging_wake_id)
        self.assertEqual(bus.released, 0)

    async def test_automatic_demand_can_only_resume_with_new_online_request(self):
        for direction in (1, -1):
            f, unit, bus, wall, clock = await self.hold()
            f.states["input_select.vp_mode"].state = "Automatisch"
            row = f.plan.attributes["slots"][0]
            row.update(power_w=direction * 500, band="low" if direction > 0 else "high")
            await f.ctrl.async_set_setpoint(direction * 450)
            self.assertEqual((bus.owned, bus.released, f.ctrl.dispatch_failures), (None, 1, 0))
            self.assertIsNone(f.ctrl.charging_wake_id)
            f.device.inverter.work_mode = 1
            await f.ctrl._watchdog(None)
            self.assertEqual(len(unit.writes), 3)
            await f.ctrl.async_set_setpoint(direction * 400)
            await f.ctrl.async_set_mode("on")
            self.assertEqual((bus.last_ack_power, len(unit.writes)), (direction * 400, 4))
            self.assertIsNone(f.ctrl._wake)

    async def test_alarm_or_changed_inputs_during_wake_do_not_rearm(self):
        for case in ("alarm", "stale", "limit", "timeout", "job", "disabled"):
            with self.subTest(case=case):
                f, unit, bus, wall, clock = await self.hold()
                self.start(f, wall)
                await f.ctrl.async_set_setpoint(1200)
                f.device.inverter.work_mode = 1
                if case == "alarm":
                    f.device.system.fault = 1
                elif case == "stale":
                    f.readings.available.discard("dispatch")
                elif case == "limit":
                    f.battery.max_charge_power = 100
                elif case == "timeout":
                    wall.return_value += 20
                    clock.return_value += 20
                    self.fixtures.fixture._fresh_house_sample(f, wall, clock)
                elif case == "job":
                    f.states["sensor.renamed"].attributes["id"] = "other"
                elif case == "disabled":
                    f.states["input_boolean.vp_control_enabled"].state = "off"
                with self.assertRaises(Refused):
                    await f.ctrl.async_set_setpoint(1200)
                    await f.ctrl.async_set_mode("on")
                self.assertIsNone(f.ctrl.charging_wake_id)
                self.assertEqual(f.ctrl.charging_wake_failed_id, "private-test-job")
                self.assertEqual((bus.owned, len(unit.writes)), (None, 3))
                if case != "job":
                    with self.assertRaises(Refused):
                        await f.ctrl.async_set_setpoint(1200)

    async def test_untrusted_zero_cannot_start_wake(self):
        for case in ("expired", "pending", "foreign", "gone", "alarm", "p1", "older", "bad_mode"):
            with self.subTest(case=case):
                f, unit, bus, wall, clock = await self.hold()
                self.start(f, wall)
                if case == "expired":
                    bus.last_seen = (clock.return_value - 21, bus.last_seen[1])
                elif case == "pending":
                    bus.pending = bus.owned
                elif case == "foreign":
                    unit.words[8] -= 1
                elif case == "gone":
                    unit.words[0] = 0
                elif case == "alarm":
                    unit.before_read = lambda: setattr(f.device.system, "fault", 1)
                elif case == "p1":
                    f.states["sensor.vp_voltage"].attributes["source_reported_ts"] -= 1
                elif case == "older":
                    f.states["sensor.renamed"].attributes["started_ts"] -= 16
                elif case == "bad_mode":
                    f.device.inverter.work_mode = True
                with self.assertRaises(Refused):
                    await f.ctrl.async_set_setpoint(1200)
                self.assertIsNone(f.ctrl.charging_wake_id)
                self.assertIsNone(f.ctrl.charging_wake_pending_id)
                self.assertIsNone(f.ctrl.charging_wake_ack_id)
                self.assertEqual([v[0] for _, v in unit.writes[2:]],
                                 [] if case in ("gone", "foreign") else [0])

    async def test_second_permit_alarm_survives_hundreds_of_idle_renewals(self):
        f, unit, bus, wall, clock = await self.hold()
        def alarm():
            unit.before_read = None
            f.device.inverter.fault = 4
        unit.before_read = alarm
        with self.assertRaises(Refused):
            await f.ctrl.async_set_setpoint(0)
        self.assertEqual(f.ctrl.last_failure_kind, "hardware alarm")
        f.device.inverter.fault = 0
        f.device.inverter.work_mode = 1
        await f.ctrl.async_set_setpoint(0)
        await f.ctrl.async_set_mode("on")
        f.device.inverter.work_mode = 0
        for index in range(120):
            clock.return_value += 5
            wall.return_value += 5
            self.fixtures.fixture._fresh_house_sample(f, wall, clock)
            f.status.last_reported = when(wall.return_value)
            if index % 20 == 0:
                f.config["driver"].settings.data.captured_s["settings"] = clock.return_value
            await f.ctrl.async_set_setpoint(0)
        calls = (len(unit.reads), len(unit.writes))
        trace = bus.dispatch_trace.diagnostics()
        self.assertTrue(all(r["outcome"] == "accepted" for r in trace["recent"]))
        self.assertEqual(len(trace["incident_windows"]), 1)
        win = trace["incident_windows"][0]
        self.assertEqual(win["event"]["substage"], "second_permit")
        self.assertEqual(win["event"]["kind"], "hardware alarm")
        self.assertEqual(win["event"]["release"], "confirmed")
        checks = [r for r in win["before"] if r["event"] == "check"]
        self.assertEqual([r["inverter_fault"] for r in checks[-2:]], [0, 4])
        self.assertEqual((checks[-1]["work_mode"], checks[-1]["grid_power"]), (0, 490))
        self.assertEqual(checks[-1]["voltage_age_ms"], 400)
        self.assertEqual([r["outcome"] for r in win["before"] if r["event"] == "transport"][-2:],
                         ["accepted", "failed"])
        self.assertEqual((win["after"][0]["outcome"], win["after"][0]["post_active"]),
                         ("released", False))
        self.assertTrue(win["after"][0]["write_attempted"])
        self.assertGreater(win["omitted"], 0)
        for private in ("test-unit", "fixed_8", "sensor.", "renamed"):
            self.assertNotIn(private, json.dumps(trace, allow_nan=False))
        win["event"]["kind"] = "mutated"
        self.assertEqual(bus.dispatch_trace.diagnostics()["incident_windows"][0]["event"]["kind"],
                         "hardware alarm")
        self.assertEqual(calls, (len(unit.reads), len(unit.writes)))

    async def test_first_permit_detects_inconsistent_p1_without_renewing(self):
        f, unit, bus, wall, clock = await self.hold()
        f.states["sensor.vp_grid_current"].attributes["source_reported_ts"] -= 1
        with self.assertRaises(Refused):
            await f.ctrl.async_set_setpoint(0)
        win = bus.dispatch_trace.diagnostics()["incident_windows"][-1]
        self.assertEqual(win["event"]["kind"], "inconsistent P1 sample")
        self.assertEqual(win["event"]["substage"], "first_permit")
        self.assertEqual(win["before"][-1]["grid_current_age_ms"], 1400)
        self.assertEqual(win["before"][-1]["grid_power_age_ms"], 400)
        self.assertEqual([w[0] for _, w in unit.writes[2:]], [0])

    async def test_late_release_readback_alarm_revokes_the_same_job(self):
        f, unit, bus, wall, clock = await self.hold()
        self.start(f, wall)
        def alarm():
            if bus.submit_step == "release_readback":
                f.battery.warning = 8
        unit.before_read = alarm
        with self.assertRaises(Refused):
            await f.ctrl.async_set_setpoint(1200)
        self.assertEqual(f.ctrl.last_failure_kind, "hardware alarm")
        self.assertEqual(f.ctrl.charging_wake_failed_id, "private-test-job")
        self.assertEqual([w[0] for _, w in unit.writes[2:]], [0])
        f.battery.warning = 0
        f.device.inverter.work_mode = 1
        with self.assertRaises(Refused):
            await f.ctrl.async_set_setpoint(1200)

    async def test_cancel_or_shutdown_while_waiting_never_resumes(self):
        for action in ("stop", "shutdown", "watchdog"):
            f, unit, bus, wall, clock = await self.hold()
            self.start(f, wall)
            await f.ctrl.async_set_setpoint(1200)
            if action == "stop":
                await f.ctrl.async_set_mode("auto")
            elif action == "shutdown":
                await f.ctrl.async_shutdown()
            else:
                clock.return_value += 20
                await f.ctrl._watchdog(None)
            self.assertIsNone(f.ctrl.charging_wake_id)
            f.device.inverter.work_mode = 1
            with self.assertRaises(Refused):
                await f.ctrl.async_set_setpoint(1200)
            self.assertEqual((len(unit.writes), bus.owned), (3, None))

    async def test_online_before_planned_release_preserves_zero_and_asks_again(self):
        f, unit, bus, wall, clock = await self.hold()
        self.start(f, wall)
        previous = bus.last_seen
        unit.before_read = lambda: setattr(f.device.inverter, "work_mode", 1)
        await f.ctrl.async_set_setpoint(1200)
        self.assertIs(bus.last_seen, previous)
        self.assertEqual((len(unit.writes), f.ctrl.setpoint, f.ctrl.dispatch_failures), (2, 0, 0))
        self.assertIsNone(f.ctrl.charging_wake_pending_id)
        await f.ctrl.async_set_setpoint(1100)
        self.assertEqual([w[:3] for _, w in unit.writes[2:]], [[1, 0, 30900]])

    async def test_late_solar_needs_continuous_acknowledged_hold_for_this_job(self):
        for changed in (False, True):
            f, unit, bus, wall, clock = await self.hold()
            self.start(f, wall, "solar")
            for _ in range(6):
                wall.return_value += 9
                clock.return_value += 9
                f.status.last_reported = when(wall.return_value)
                self.fixtures.fixture._fresh_house_sample(f, wall, clock)
                await self.fixtures.renew(f, unit, bus, 0)
            f.nom_sample(-1000)
            self.fixtures.fixture._fresh_house_sample(f, wall, clock)
            if changed:
                f.states["sensor.renamed"].attributes["id"] = "replaced"
                with self.assertRaises(Refused):
                    await f.ctrl.async_set_setpoint(800)
                self.assertIsNone(f.ctrl.charging_wake_id)
            else:
                await f.ctrl.async_set_setpoint(800)
                self.assertEqual(f.ctrl.charging_wake_id, "private-test-job")
            self.assertEqual((bus.released, len(unit.writes)), (1, 9))

    async def test_timeout_between_the_number_and_select_never_arms_power(self):
        f, unit, bus, wall, clock = await self.hold()
        self.start(f, wall)
        await f.ctrl.async_set_setpoint(1200)
        f.device.inverter.work_mode = 1
        wall.return_value += 19
        clock.return_value += 19
        self.fixtures.fixture._fresh_house_sample(f, wall, clock)
        await f.ctrl.async_set_setpoint(1200)
        wall.return_value += 1
        clock.return_value += 1
        await f.ctrl._watchdog(None)
        with self.assertRaises(Refused):
            await f.ctrl.async_set_mode("on")
        self.assertEqual(len(unit.writes), 3)
        self.assertIsNone(bus.owned)

    async def test_late_solar_start_after_online_hold_and_sleep(self):
        for gap in (False, True):
            f, unit, bus, wall, clock = await self.hold()
            self.start(f, wall, "solar")
            for step in range(6):
                delay = 23 if gap and step == 2 else 9
                wall.return_value += delay
                clock.return_value += delay
                f.status.last_reported = when(wall.return_value)
                self.fixtures.fixture._fresh_house_sample(f, wall, clock)
                f.device.inverter.work_mode = 1 if step < 4 else 0
                await f.ctrl.async_set_setpoint(0)
            f.nom_sample(-1000)
            self.fixtures.fixture._fresh_house_sample(f, wall, clock)
            if gap:
                with self.assertRaises(Refused):
                    await f.ctrl.async_set_setpoint(800)
                self.assertIsNone(f.ctrl.charging_wake_id)
            else:
                await f.ctrl.async_set_setpoint(800)
                self.assertEqual(f.ctrl.charging_wake_id, "private-test-job")

    async def sleeping_peak(self):
        f, unit, bus, wall, clock = await self.hold()
        f.states["input_select.vp_mode"].state = "Automatisch"
        panel = f.states["sensor.renamed"]
        panel.state = "Automatisch"
        panel.attributes.update(peak_allowed=True, peak_floor_pct=20, peak_resume_pct=21)
        f.plan.attributes["slots"][0].update(forecast_net_w=359)
        f.nom_sample(1104)
        self.fixtures.fixture._fresh_house_sample(f, wall, clock)
        return f, unit, bus, wall, clock

    async def test_sleeping_peak_only_releases_for_distinct_sustained_samples(self):
        for sustained in (False, True):
            f, unit, bus, wall, clock = await self.sleeping_peak()
            before = bus.last_seen
            for tick in range(3):
                if tick:
                    wall.return_value += 1
                    clock.return_value += 1
                    self.fixtures.fixture._fresh_house_sample(f, wall, clock)
                await f.ctrl.async_set_setpoint(-740)
                self.assertEqual((f.ctrl.setpoint, f.ctrl.mode, bus.released), (0, "on", 0))
                self.assertIs(bus.last_seen, before)
                self.assertEqual(len(unit.writes), 2)
            wall.return_value += 1
            clock.return_value += 1
            await f.ctrl.async_set_setpoint(-740)  # no new readings
            self.assertEqual((len(unit.writes), bus.released), (2, 0))
            if not sustained:
                f.nom_sample(359)
            self.fixtures.fixture._fresh_house_sample(f, wall, clock)
            await f.ctrl.async_set_setpoint(-740 if sustained else 0)
            self.assertEqual((len(unit.writes), bus.released, f.ctrl.dispatch_failures),
                             (3, int(sustained), 0))
            self.assertEqual(unit.words[0], int(not sustained))
            if sustained:
                f.device.inverter.work_mode = 1
                await f.ctrl._watchdog(None)
                self.assertEqual(len(unit.writes), 3)
                await f.ctrl.async_set_setpoint(-600)
                await f.ctrl.async_set_mode("on")
                self.assertEqual((bus.last_ack_power, len(unit.writes)), (-600, 4))

    async def test_sleeping_peak_cannot_extend_zero_or_override_safety(self):
        for case in ("alarm", "foreign", "over", "timeout", "bms", "skew"):
            with self.subTest(case=case):
                f, unit, bus, wall, clock = await self.sleeping_peak()
                await f.ctrl.async_set_setpoint(-740)
                if case == "timeout":
                    clock.return_value += 22
                    wall.return_value += 22
                    await f.ctrl._watchdog(None)
                else:
                    if case == "alarm":
                        unit.before_read = lambda: setattr(f.device.inverter, "fault", 1)
                    if case == "foreign":
                        unit.words[8] += 1
                    if case == "over":
                        f.nom_sample(485)
                        self.fixtures.fixture._fresh_house_sample(f, wall, clock)
                    if case == "bms":
                        f.battery.max_discharge_power = 600
                    if case == "skew":
                        f.states["sensor.vp_voltage"].attributes["source_reported_ts"] -= 1
                    with self.assertRaises(Refused):
                        await f.ctrl.async_set_setpoint(-740)
                self.assertEqual(len(unit.writes), 2 if case == "foreign" else 3)
                self.assertIsNone(bus.owned)

    async def test_peak_disappears_during_locked_validation(self):
        f, unit, bus, wall, clock = await self.sleeping_peak()
        before = bus.last_seen
        def drop():
            f.nom_sample(359)
            self.fixtures.fixture._fresh_house_sample(f, wall, clock)
        unit.before_read = drop
        await f.ctrl.async_set_setpoint(-740)
        self.assertEqual(f.ctrl.recent_dispatch_events[-1]["kind"], "peak_ended")
        self.assertEqual((f.ctrl.setpoint, bus.released, len(unit.writes)), (0, 0, 2))
        self.assertIs(bus.last_seen, before)
