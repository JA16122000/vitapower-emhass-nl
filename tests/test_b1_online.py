"""Replays of online transitions. No simulated AC sample is a physical prediction."""
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

import test_wake_driver as wake


class OnlineEvaluation(IsolatedAsyncioTestCase):
    async def prepare(self, demand=3200):
        self.fx = wake.WakeDriverTests()
        self.fx.addCleanup = self.addCleanup
        self.fx.setUp()
        f, unit, bus, wall, clock = await self.fx.sleeping_peak()
        self.f, self.unit, self.bus = f, unit, bus
        self.wall, self.clock = wall, clock
        self.ctrl = f.ctrl
        f.hass.is_stopping = False
        self.call = AsyncMock()
        f.hass.services = NS(async_call=self.call)
        f.readings.last_update_success = True
        f.add("sensor.vp_p1_status", "ok")
        f.add("script.vp_apply_control", "off")
        self.row = f.plan.attributes["slots"][0]
        self.row.update(power_w=demand, band="low" if demand > 0 else "high")
        f.nom_sample(358, 0)
        self.fx.fixtures.fixture._fresh_house_sample(f, wall, clock)
        await self.ctrl.async_set_setpoint(demand)
        self.assertEqual((bus.released, bus.owned, self.ctrl.mode), (1, None, "auto"))
        self.assertTrue(self.ctrl._wake.released)
        self.t = clock.return_value, wall.return_value

    def sample(self, t, mode, ac):
        self.clock.return_value, self.wall.return_value = self.t[0]+t, self.t[1]+t
        self.f.nom_sample(360, ac)
        self.f.device.inverter.work_mode = mode
        self.fx.fixtures.fixture._fresh_house_sample(self.f, self.wall, self.clock)
        self.f.readings.data.captured_s["inverter"] = self.clock.return_value
        self.bus.dispatch_trace.observe_ac(self.clock.return_value, ac, online=mode == 1)

    def once(self):
        self.call.assert_awaited_once_with("automation", "trigger",
            {"entity_id": "automation.vp_regulate", "skip_condition": False}, blocking=False)
        self.assertEqual((len(self.unit.writes), self.bus.released, self.bus.owned), (3, 1, None))
        self.assertEqual((self.ctrl.mode, self.ctrl.setpoint), ("auto", 0))

    async def test_planned_charge_replays_0845_and_separates_discharge_after_ack(self):
        await self.prepare()
        for t, mode in ((3.66, 5), (6.76, 7)):
            self.sample(t, mode, 0)
            await self.ctrl.async_online_observed()
            self.call.assert_not_called()
        self.sample(13.624, 1, 35)
        await self.ctrl.async_online_observed()
        await self.ctrl.async_online_observed()
        self.once()
        # Supply a new HA grant at the recorded offset, NOT the edge signal.
        self.clock.return_value, self.wall.return_value = self.t[0]+14.438, self.t[1]+14.438
        await self.ctrl.async_set_setpoint(3200)
        await self.ctrl.async_set_mode("on")
        self.assertEqual(self.bus.last_ack_power, 3200)
        for dt, ac in ((.225, 316), (1.121, 317), (2.042, -30), (2.9, 640)):
            self.sample(14.438+dt, 1, ac)
            await self.ctrl.async_online_observed()
        self.assertEqual(self.call.await_count, 1)
        trace = self.bus.dispatch_trace.diagnostics()
        window, = trace["wake_windows"]
        self.assertEqual(window["released_peak"]["ac_w"], 35)
        self.assertLess(window["online_at"], window["power_ack_at"])
        peak = window["charge_discharge_peak"]
        self.assertEqual((peak["ac_w"], peak["after_ack_ms"]), (317, 1121))
        self.assertLess(peak["at"], window["first_nonpositive_at"])
        self.assertEqual(trace["counters"]["wake_online_requests"], 1)
        self.assertEqual(len(self.unit.writes), 4)

    async def test_two_b9_evening_wakes_never_replay_old_demand(self):
        for demand, before, peak in ((-220, 40, 398), (-160, 53, 434)):
            with self.subTest(demand=demand):
                await self.prepare(demand)
                self.sample(9.5, 7, before)
                await self.ctrl.async_online_observed()
                self.call.assert_not_called()
                self.sample(11.1, 1, before)
                await self.ctrl.async_online_observed()
                self.once()
                await self.ctrl.async_set_setpoint(0)
                await self.ctrl.async_set_mode("on")
                self.sample(13.5, 1, peak)
                self.assertEqual(self.bus.last_ack_power, 0)
                self.assertEqual(self.bus.dispatch_trace.diagnostics()["wake_windows"][-1]
                                 ["zero_peak"]["ac_w"], peak)
                self.sample(17.4, 1, 8)
                await self.ctrl.async_set_setpoint(demand)
                self.assertEqual((len(self.unit.writes), self.bus.last_ack_power), (5, demand))

    async def test_no_signal_on_revocation_staleness_busy_or_other_dispatch(self):
        for obstacle in ("expired", "plan", "paused", "running", "queue", "stopping", "mode",
                         "ownership", "old", "unknown", "p1", "restored", "pending",
                         "missing", "failed", "firmware", "disabled"):
            with self.subTest(obstacle=obstacle):
                await self.prepare()
                self.sample(20 if obstacle == "expired" else 12, 1, 35)
                states = self.f.states
                if obstacle == "plan":
                    self.row["power_w"] = 0
                elif obstacle == "paused":
                    states["input_boolean.vp_control_paused"].state = "on"
                elif obstacle == "running":
                    states["script.vp_apply_control"].state = "on"
                elif obstacle == "queue":
                    states["automation.vp_regulate"].attributes["current"] = 1
                elif obstacle == "stopping":
                    self.f.hass.is_stopping = True
                elif obstacle == "mode":
                    states["input_select.vp_mode"].state = "Stand-by"
                elif obstacle == "ownership":
                    states["input_boolean.vp_remote_owned"].state = "off"
                elif obstacle == "old":
                    self.f.readings.data.captured_s["inverter"] -= 3
                elif obstacle == "unknown":
                    self.f.readings.data.captured_s.clear()
                elif obstacle == "p1":
                    states["sensor.vp_p1_status"].state = "unknown"
                elif obstacle == "restored":
                    states["sensor.vp_p1_status"].attributes["restored"] = True
                elif obstacle == "pending":
                    self.bus.pending = tuple(self.unit.words)
                elif obstacle == "missing":
                    del states["script.vp_apply_control"]
                elif obstacle == "failed":
                    self.f.readings.last_update_success = False
                elif obstacle == "firmware":
                    self.f.readings.firmware.checking = True
                elif obstacle == "disabled":
                    states["automation.vp_regulate"].state = "off"
                await self.ctrl.async_online_observed()
                self.sample(14, 1, 0)
                await self.ctrl.async_online_observed()
                self.call.assert_not_called()
                self.assertEqual(len(self.unit.writes), 3)

    async def test_receipt_gap_never_creates_a_discharge_peak(self):
        await self.prepare()
        self.sample(11, 1, 0)
        await self.ctrl.async_set_setpoint(3200)
        await self.ctrl.async_set_mode("on")
        self.sample(14.2, 1, 500)
        self.assertIsNone(self.bus.dispatch_trace.diagnostics()["wake_windows"][-1]["charge_discharge_peak"])
