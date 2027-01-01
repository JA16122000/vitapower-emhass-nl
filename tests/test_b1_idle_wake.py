"""January 1 idle transitions. Real driver, simulated registers and clocks."""
import unittest

import test_wake_driver as wake
from test_public_limits import when
from test_public_transport import Refused


class IdleWakeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.fx = wake.WakeDriverTests()
        self.fx.addCleanup = self.addCleanup
        self.fx.setUp()

    async def asleep(self, plan=0, forecast=307):
        f, self.unit, self.bus, self.wall, self.clock = await self.fx.sleeping_peak()
        self.f = f
        self.ctrl = f.ctrl
        self.row = f.plan.attributes["slots"][0]
        self.row.update(power_w=plan, forecast_net_w=forecast, band="low" if plan else "middle")
        self.panel = f.states["sensor.renamed"].attributes
        self.panel.update(minimum_pct=15, recovery_w=0)
        self.sample(0)

    def sample(self, elapsed=1, grid=413, ac=0):
        self.clock.return_value += elapsed
        self.wall.return_value += elapsed
        self.f.nom_sample(grid, ac)
        self.fx.fixtures.fixture._fresh_house_sample(self.f, self.wall, self.clock)
        self.f.status.last_reported = when(self.wall.return_value)

    def assert_hold(self, writes=2):
        self.assertEqual((self.ctrl.dispatch_failures, self.bus.released, self.bus.rejected), (0, 0, 0))
        self.assertEqual((self.ctrl.mode, self.ctrl.setpoint, self.bus.last_ack_power), ("on", 0, 0))
        self.assertEqual(len(self.unit.writes), writes)
        self.assertEqual(self.bus.owned, tuple(self.unit.words))
        self.assertIs(self.f.device.dispatch_command, self.bus.last_ack_command)
        self.assertIsNone(self.bus.pending)
        self.assertIsNone(self.ctrl._wake)

    async def test_two_fading_peaks_before_pre_read(self):
        # 05:59 and 10:18. A falling but still positive surplus justified
        # a lower request from HA, no longer a wake from a sleeping zero.
        for forecast, grid, request, residual, reduced in (
                (307, 1278, -970, 413, -100), (377, 1400, -1020, 650, -270)):
            with self.subTest(forecast=forecast):
                await self.asleep(forecast=forecast)
                before = self.bus.last_seen
                self.sample(0, grid)
                await self.ctrl.async_set_setpoint(request)
                self.assertEqual(self.ctrl.recent_dispatch_events[-1]["kind"], "observe_peak")
                self.sample(1, residual)
                reads = len(self.unit.reads)
                await self.ctrl.async_set_setpoint(reduced)
                self.assertEqual(self.unit.reads[reads:], [(0x0880, 9)])
                self.assertEqual(self.ctrl.recent_dispatch_events[-1]["kind"], "peak_ended")
                self.assertIs(self.bus.last_seen, before)
                self.assertIsNone(self.ctrl._idle_peak)
                self.assert_hold()
                # The next peak starts from scratch, still needs 2.5 s of evidence.
                for tick in range(4):
                    self.sample(1, grid)
                    await self.ctrl.async_set_setpoint(request)
                    if tick < 3:
                        self.assert_hold()
                self.assertEqual((self.bus.released, self.unit.words[0]), (1, 0))

    async def test_new_rise_inside_pre_read_does_not_restore_old_peak(self):
        await self.asleep()
        for _ in range(3):
            self.sample(1, 1278)
            await self.ctrl.async_set_setpoint(-970)
        self.sample()
        self.unit.before_read = lambda: self.sample(0, 1278)
        await self.ctrl.async_set_setpoint(-100)
        self.assert_hold()
        self.assertEqual(self.ctrl.recent_dispatch_events[-1]["kind"], "observe_peak")

    async def test_tracking_above_end_threshold_cannot_expire_the_owned_zero(self):
        await self.asleep()
        self.sample(0, 1278)
        await self.ctrl.async_set_setpoint(-970)
        for tick in range(1, 31):
            self.sample()
            await self.ctrl.async_set_setpoint(-100)
            await self.ctrl._watchdog(None)
            self.assert_hold(2 + tick // 5)
            self.assertIsNone(self.ctrl._idle_peak)
        self.assertTrue(all(words[:3] == [1, 0, 32000] for _, words in self.unit.writes[2:]))

    async def test_residual_gone_during_pre_read_cannot_extend_the_hold(self):
        await self.asleep()
        self.sample(6)
        before = self.bus.last_seen
        self.unit.before_read = lambda: self.sample(0, 307)
        await self.ctrl.async_set_setpoint(-100)
        self.assert_hold()
        self.assertIs(self.bus.last_seen, before)
        self.assertEqual(self.ctrl.recent_dispatch_events[-1]["kind"], "peak_ended")

    async def test_alternating_small_charge_and_zero_then_silence(self):
        await self.asleep(plan=19)
        self.f.battery.soc = 14.8
        for request in (10, 0, 10, 0, 10):
            self.sample()
            await self.ctrl.async_set_setpoint(request)
        self.assert_hold(4)
        self.assertTrue(all(words[:3] == [1, 0, 32000] for _, words in self.unit.writes[2:]))
        # A watchdog can release but never renew the last zero.
        self.sample(21)
        await self.ctrl._watchdog(None)
        self.assertEqual((self.bus.released, self.unit.words[0]), (1, 0))

    async def test_small_plan_reaffirms_only_zero_across_full_lease(self):
        # 04:44. In the reserve margin, no active reserve recovery.
        await self.asleep(plan=1)
        self.f.battery.soc = 14.8
        await self.ctrl.async_set_setpoint(0)
        self.row["power_w"] = 19
        for tick in range(1, 31):
            self.sample()
            before = self.bus.last_seen
            await self.ctrl.async_set_setpoint(10)
            await self.ctrl._watchdog(None)
            self.assert_hold(3 + tick // 5)
            event = self.ctrl.recent_dispatch_events[-1]
            if tick % 5:
                self.assertIs(self.bus.last_seen, before)
                self.assertEqual(event["kind"], "small_charge")
            else:
                self.assertEqual((event["kind"], event["deferred_w"]), ("renewed", 10))
        self.assertTrue(all(words[:3] == [1, 0, 32000] for _, words in self.unit.writes[2:]))
        self.row["power_w"] = 3200
        self.sample()
        await self.ctrl.async_set_setpoint(3200)
        self.assertEqual((self.bus.released, self.unit.words[0]), (1, 0))
        self.f.device.inverter.work_mode = 1
        self.sample()
        await self.ctrl.async_set_setpoint(3200)
        await self.ctrl.async_set_mode("on")
        self.assertEqual(self.bus.last_ack_power, 3200)

    async def test_online_during_read_waits_for_new_charge_request(self):
        await self.asleep(plan=19)
        self.sample(6)
        self.unit.before_read = lambda: setattr(self.f.device.inverter, "work_mode", 1)
        await self.ctrl.async_set_setpoint(10)
        self.assert_hold()
        self.unit.before_read = None
        self.sample()
        await self.ctrl.async_set_setpoint(10)
        self.assertEqual(self.bus.last_ack_power, 10)

    async def test_small_charge_does_not_mask_manual_recovery_or_larger_plan(self):
        for case in ("manual", "recovery", "guard", "threshold", "limited"):
            with self.subTest(case=case):
                await self.asleep(plan=19)
                request = 10
                if case == "manual":
                    self.fx.start(self.f, self.wall)
                elif case == "recovery":
                    self.f.battery.soc = 13.6
                    self.panel["recovery_w"] = 800
                elif case == "guard":
                    self.f.battery.soc = 10
                elif case == "threshold":
                    self.row["power_w"] = request = 50
                else:
                    self.row["power_w"] = 3200
                await self.ctrl.async_set_setpoint(request)
                self.assertEqual((self.bus.released, self.unit.words[0]), (1, 0))

    async def test_invalid_requests_and_lost_ownership_still_fail_closed(self):
        for request in (-100, 10):
            for cause in ("over", "alarm", "foreign", "stale", "p1", "ac", "timeout",
                          "disabled", "expired", "bms", "plan", "missing"):
                with self.subTest(request=request, cause=cause):
                    await self.asleep(plan=0 if request < 0 else 19)
                    self.sample(6)
                    if cause == "over":
                        if request < 0:
                            self.sample(0, 400)
                        else:
                            self.f.battery.max_charge_power = 0
                    else:
                        def interrupt():
                            self.unit.before_read = None
                            if cause == "alarm":
                                self.f.device.system.fault = 1
                            elif cause == "foreign":
                                self.unit.words[2] = 32123
                            elif cause == "stale":
                                self.f.readings.available.discard("dispatch")
                            elif cause == "p1":
                                self.f.states["sensor.vp_voltage"].attributes["source_reported_ts"] -= 4
                            elif cause == "ac":
                                self.f.device.inverter.ac_power = 46
                            elif cause == "timeout":
                                raise TimeoutError
                            elif cause == "disabled":
                                self.f.states["input_boolean.vp_control_enabled"].state = "off"
                            elif cause == "expired":
                                self.sample(16)
                            elif cause == "bms":
                                self.f.battery.max_charge_power = self.f.battery.max_discharge_power = 0
                            elif cause == "plan":
                                self.row["power_w"] = -200
                            elif cause == "missing":
                                self.unit.words[0] = 0
                        self.unit.before_read = interrupt
                    with self.assertRaises(Refused):
                        await self.ctrl.async_set_setpoint(request)
                    self.assertEqual(self.ctrl.dispatch_failures, 1)
                    self.assertIsNone(self.bus.owned)
                    self.assertIsNone(self.ctrl._wake)
                    self.assertEqual([w[0] for _, w in self.unit.writes[2:]],
                                     [] if cause in ("foreign", "missing") else [0])
