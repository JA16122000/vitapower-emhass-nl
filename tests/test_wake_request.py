"""Manual charge through the embedded writer's idle transition, without I/O."""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import test_bediening as fixture
import test_control as control


class WakeRequest(unittest.IsolatedAsyncioTestCase):
    change = fixture.PanelTest.change
    call = fixture.PanelTest.call

    def setUp(self):
        fixture.PanelTest.setUp(self)
        self.p = fixture.PanelTest.boot_panel(self)
        self.hass.is_running = True
        self.clock = 2000.
        self.b.monotonic = lambda: self.clock
        self.states.update({"automation.vp_regulate": "on", "automation.vp_control_watchdog": "on",
                            "input_boolean.vp_calibration_hold": "off"})
        self.readings.update(soc=22, grid_power=300, battery_power=0)
        self.ctrl = NS(entry=self.p.entry)
        self.p.entry.runtime_data.update(driver=NS(controller=self.ctrl), restart_panel=self.p)
        self.request = dict(kind="charge", power_w=3200, minutes=15, source="mixed", target_pct=100)

    async def start(self, **changes):
        self.states["remote_active"] = "on"
        await self.call(**{**self.request, **changes})
        self.key = self.p.job["id"]
        self.states["remote_active"] = "off"
        self.ctrl.charging_wake_id = self.key
        self.ctrl.charging_wake_since = self.clock

    async def tick(self, seconds=1):
        self.t += seconds
        self.clock += seconds
        await self.p.tick(None)
        return self.report.call_args.args[1]

    async def test_manual_request_survives_verified_release_even_with_zero_plan(self):
        # Replay the ordering at a quarter boundary. The automatic row can
        # conceal an aborted job. Feed the real heartbeat into the HA template
        # at the first online control opportunity, including a zero-plan case.
        t = control.CommissioningTest()
        t.setUp()
        row, _ = t.prepare_ev(owned=False)
        self.t = t.now_s - 10
        await self.start()
        deadline = self.p.job["until_ts"]
        self.ctrl.charging_wake_pending_id = self.key
        self.ctrl.charging_wake_id = None
        first = await self.tick(.8)
        self.assertTrue(first["active"], first.get("last_result"))
        self.assertEqual(first["wake_phase"], "releasing")
        self.ctrl.charging_wake_id = self.key
        self.ctrl.charging_wake_pending_id = None
        for delay in (1, 2, 2, 2, 2.2):
            attrs = await self.tick(delay)
            self.assertEqual(attrs["wake_phase"], "waiting")
            self.assertEqual(attrs["status_text"], "Wachten op omvormer")
            self.assertEqual((attrs["id"], attrs["until_ts"], attrs["progress_kwh"]),
                             (self.key, deadline, 0))
            self.assertFalse(self.p.snapshot(self.t)["healthy"])
        self.assertEqual(self.mode, "Laden")
        self.assertEqual(self.hass.services.async_call.await_count, 1)  # initial mode only
        t.add("sensor.vp_bediening", attrs["status_text"], **attrs)
        t.add("input_boolean.vp_remote_owned", "on")
        t.add("sensor.vp_p1_status", "ok")
        t.states["input_select.vp_mode"].state = self.mode
        t.states[t.hw["writer_number"]].attributes.update(min=-3680, max=3680)
        for key, value in (("charge_limit", 4050), ("charge_ac_limit", 3200), ("soc_max", 100)):
            t.states[t.hw[key]].state = str(value)
        for planned in (0, 3200, -1600):
            row["power_w"] = planned
            self.assertEqual(t.current(t.hw, t.now_s, physical=True), 3200)
            self.assertTrue(t.permitted(t.hw, t.now_s, self.mode, None, 3200, t.now_s,
                                        intent=t.manual_intent(self.mode)))
        t.states["sensor.vp_grid_power"].state = "unavailable"
        self.assertIsNone(t.current(t.hw, t.now_s, physical=True))

        self.ctrl.charging_wake_id = None
        self.ctrl.charging_wake_ack_id = self.key
        self.ctrl.charging_wake_ack_since = self.clock
        self.readings.update(confirmed_setpoint=3200)
        self.assertEqual((await self.tick())["wake_phase"], "confirming")
        self.states["remote_active"] = "on"
        attrs = await self.tick()
        self.assertNotIn("wake_phase", attrs)
        self.assertEqual(attrs["progress_kwh"], 0)  # command ACK alone
        self.readings.update(battery_power=-3193, grid_power=3490)
        attrs = await self.tick()
        self.assertEqual((attrs["id"], attrs["until_ts"], attrs["actual_w"]), (self.key, deadline, 3193))
        self.assertGreater(attrs["progress_kwh"], 0)

    async def test_ack_grace_cannot_cover_another_interruption(self):
        await self.start()
        await self.tick()
        self.ctrl.charging_wake_id = None
        self.ctrl.charging_wake_ack_id = self.key
        self.ctrl.charging_wake_ack_since = self.clock
        self.states["remote_active"] = "on"
        self.assertTrue((await self.tick(.25))["active"])
        self.states["remote_active"] = "off"
        self.assertFalse((await self.tick(.25))["active"])
        self.assertEqual(self.p.final["reason"], "Externe sturing niet actief")

    async def test_historical_loss_not_reported_as_live_failure_after_recovery(self):
        await self.start()
        self.ctrl.charging_wake_id = None
        failed = await self.tick()
        self.assertFalse(failed["active"])
        self.assertEqual(failed["status_text"], "Externe sturing niet actief")
        stopped = self.p.final.copy()
        self.states["remote_active"] = "on"
        recovered = await self.tick()
        self.assertEqual(recovered["status_text"], "Vorige opdracht gestopt · externe sturing hersteld")
        self.assertFalse(recovered["active"])
        self.assertEqual(recovered["last_result"], stopped)
        self.states["remote_active"] = "off"
        self.assertEqual((await self.tick())["status_text"], "Externe sturing niet actief")

    async def test_later_loss_is_not_misreported_as_a_wake_failure(self):
        await self.start()
        await self.tick()
        self.ctrl.charging_wake_id = None
        self.ctrl.charging_wake_ack_id = self.key
        self.ctrl.charging_wake_ack_since = self.clock
        self.states["remote_active"] = "on"
        self.assertTrue((await self.tick())["active"])
        self.ctrl.charging_wake_ack_id = None
        self.ctrl.charging_wake_failed_id = self.key
        self.states["remote_active"] = "off"
        self.assertFalse((await self.tick())["active"])
        self.assertEqual(self.p.final["reason"], "Externe sturing niet actief")

    async def test_no_unverified_or_expired_grace(self):
        for bad in (dict(charging_wake_id=None), dict(charging_wake_id="different"),
                    dict(charging_wake_since=None), dict(charging_wake_since=True),
                    dict(charging_wake_since=self.clock+100), dict(charging_wake_since=self.clock-20),
                    dict(charging_wake_since=float("nan")), dict(entry=NS())):
            with self.subTest(bad=bad):
                await self.start()
                with patch.dict(vars(self.ctrl), bad):
                    self.assertFalse((await self.tick())["active"])
                self.assertIsNone(self.p.job)
                self.assertEqual(self.mode, "Automatisch")
        await self.start()
        self.ctrl.charging_wake_id = None
        self.ctrl.charging_wake_ack_id = self.key
        self.ctrl.charging_wake_ack_since = self.clock
        self.assertFalse((await self.tick(3))["active"])

    async def test_failed_or_removed_proof_stops_even_if_remote_report_stays_on(self):
        for failure in (False, True):
            await self.start()
            await self.tick()
            self.states["remote_active"] = "on"
            if failure:
                self.ctrl.charging_wake_failed_id = self.key
            else:
                self.ctrl.charging_wake_id = None
            self.assertFalse((await self.tick())["active"])
            self.assertIn("ontwak", self.p.final["reason"].lower())
            self.assertFalse((await self.tick())["active"])

    async def test_all_other_guards_still_stop_when_remote_is_inactive(self):
        for key, state in (("status", "niet gereed"), ("input_boolean.vp_remote_owned", "off"),
                           ("input_boolean.vp_control_enabled", "off"), ("input_boolean.vp_control_paused", "on"),
                           ("input_boolean.vp_calibration_hold", "on"), ("battery_warning", "on"),
                           ("inverter_fault", "unknown"), ("battery_fault", "on"), ("system_fault", "on"),
                           ("automation.vp_control_watchdog", "off"), ("automation.vp_regulate", "off"),
                           ("sensor.vp_p1_status", "unknown"), ("remote_active", "unavailable")):
            with self.subTest(key=key):
                await self.start()
                with patch.dict(self.states, {key: state}):
                    self.assertFalse((await self.tick())["active"])
        for key, value in (("soc", 100), ("battery_power", None), ("grid_power", None), ("soc", None)):
            with self.subTest(key=key):
                await self.start()
                with patch.dict(self.readings, {key: value}):
                    self.assertFalse((await self.tick())["active"])
        await self.start()
        self.p.ev = NS()
        self.p.ev_status = lambda *_: (0, "charging")
        self.assertFalse((await self.tick())["active"])
        self.assertIn("laadpaal", self.p.final["reason"])

    async def test_cancel_edit_mode_deadline_and_timeout_are_final(self):
        await self.start()
        await self.tick()
        with self.assertRaises(RuntimeError):
            await self.call(**self.request, command_id=self.key)
        await self.call("stop", command_id=self.key)
        self.assertIsNone(self.p.job)
        self.assertFalse((await self.tick())["active"])
        await self.start()
        self.mode = "Stand-by"
        self.assertFalse((await self.tick())["active"])
        self.assertEqual(self.mode, "Stand-by")
        await self.start()
        self.p.job["until_ts"] = self.t + .5
        self.assertFalse((await self.tick())["active"])
        self.assertEqual(self.p.final["reason"], "Eindtijd bereikt")
        await self.start()
        for _ in range(19):
            self.assertTrue((await self.tick())["active"])
        self.assertFalse((await self.tick())["active"])
        self.assertIn("verstreken", self.p.final["reason"])
        self.assertEqual(self.p.final["progress_kwh"], 0)
        self.states["remote_active"] = "on"
        self.assertFalse((await self.tick())["active"])

    async def _embedded_charge(self):
        # Drive the real panel and embedded writer against in-memory registers.
        from test_idle_transition import IdleTransitionTests
        from test_public_limits import when

        sim = IdleTransitionTests()
        sim.addCleanup = self.addCleanup
        sim.setUp()
        f, unit, bus, wall, clock = await sim.idle("Stand-by")
        self.t, self.clock = wall.return_value, clock.return_value
        self.p.entry = f.wizard
        f.config["restart_panel"] = self.p
        f.battery.soc = self.readings["soc"]
        f.device.inverter.work_mode = 0
        self.mode = "Stand-by"
        panel = f.states["sensor.renamed"]

        def report(status, attrs):
            panel.state = status
            panel.attributes = dict(attrs, vitapower_panel=True)
            panel.last_reported = when(self.t)

        self.p._report = report
        await self.call(**self.request)
        key = self.p.job["id"]
        selector = f.states["input_select.vp_mode"]
        selector.state, selector.last_changed = self.mode, when(self.t)
        self.assertEqual(f.plan.attributes["slots"][0]["power_w"], 0)
        return sim, f, unit, bus, wall, clock, panel, key

    async def test_online_during_pre_read_does_not_latch_a_release_that_never_happened(self):
        sim, f, unit, bus, wall, clock, panel, key = await self._embedded_charge()
        read = unit.read_holding_registers
        deadline = self.p.job["until_ts"]
        previous = bus.last_seen

        async def during_pre_read(address, count):
            self.assertEqual((address, count), (0x0880, 9))
            self.assertEqual(f.ctrl.charging_wake_pending_id, key)
            self.assertTrue(self.p.snapshot(self.t)["healthy"])
            await self.p.tick(None)
            f.device.inverter.work_mode = 1
            return await read(address, count)

        with patch.object(unit, "read_holding_registers", during_pre_read):
            await f.ctrl.async_set_setpoint(3200)
        self.assertIsNone(f.ctrl.charging_wake_pending_id)
        self.assertIs(bus.last_seen, previous)
        self.assertEqual((bus.released, bus.last_ack_power, len(unit.writes)), (0, 0, 2))
        wall.return_value += 1
        clock.return_value += 1
        self.t, self.clock = wall.return_value, clock.return_value
        sim.fixture._fresh_house_sample(f, wall, clock)
        await self.p.tick(None)
        self.assertTrue(panel.attributes["active"], panel.attributes.get("last_result"))
        self.assertNotIn("wake_phase", panel.attributes)
        self.assertEqual((self.mode, panel.attributes["id"], panel.attributes["until_ts"]),
                         ("Laden", key, deadline))
        self.assertEqual(len(unit.writes), 2)
        await f.ctrl.async_set_setpoint(3000)
        self.assertEqual((bus.released, bus.last_ack_power, len(unit.writes)), (0, 3000, 3))

    async def test_active_job_and_embedded_bus_through_waiting_dc_checking_online(self):
        # Status/energy changes must not revoke the request, and no timer
        # may issue the not-yet-online command on its own.
        sim, f, unit, bus, wall, clock, panel, key = await self._embedded_charge()
        read = unit.read_holding_registers

        async def during_release(address, count):
            if address == 0x0880 and count == 1:
                # HA can publish the inactive bit before the controller's
                # final read finishes. A real panel tick must be safe here.
                self.assertFalse(unit.words[0])
                self.states["remote_active"] = "off"
                await self.p.tick(None)
            return await read(address, count)

        with patch.object(unit, "read_holding_registers", during_release):
            await f.ctrl.async_set_setpoint(3200)
        self.assertEqual(panel.attributes["wake_phase"], "releasing")
        self.assertEqual((bus.released, f.ctrl.charging_wake_id), (1, key))
        self.assertFalse(unit.words[0])
        for level in (0, 0, 5, 5, 7, 7, 7, 7, 7, 1):
            wall.return_value += 1
            clock.return_value += 1
            self.t, self.clock = wall.return_value, clock.return_value
            f.device.inverter.work_mode = level
            f.nom_sample(300, ac=0)
            sim.fixture._fresh_house_sample(f, wall, clock)
            self.states["remote_active"] = "off"
            await self.p.tick(None)
            self.assertEqual((self.mode, panel.attributes["id"]), ("Laden", key))
            self.assertEqual(len(unit.writes), 3)
            await f.ctrl.async_set_setpoint(3200)
            await f.ctrl.async_set_mode("on")
        self.assertEqual((bus.last_ack_power, bus.released, len(unit.writes)), (3200, 1, 4))
        self.assertEqual((f.ctrl.charging_wake_ack_id, f.ctrl.dispatch_failures), (key, 0))
        self.states["remote_active"] = "on"
        self.readings.update(confirmed_setpoint=3200)
        await self.p.tick(None)
        self.assertNotIn("wake_phase", panel.attributes)
        self.assertEqual(panel.attributes["progress_kwh"], 0)
        self.readings.update(battery_power=-3198, grid_power=3498)
        self.t += 2
        await self.p.tick(None)
        self.assertEqual(panel.attributes["actual_w"], 3198)
        self.assertGreater(panel.attributes["progress_kwh"], 0)
