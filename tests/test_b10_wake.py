"""Automatic wake with intervening zero requests, simulated FC03 and FC16."""
import unittest

import test_idle_transition as idle
from test_public_transport import Refused


class AutomaticWakeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.fx = idle.IdleTransitionTests()
        self.fx.addCleanup = self.addCleanup
        self.fx.setUp()

    async def release(self):
        f, unit, bus, wall, clock = await self.fx.idle()
        f.device.inverter.work_mode = f.device.inverter.ac_power = 0
        f.plan.attributes["slots"][0].update(power_w=-500, band="high")
        self.fx.fixture._fresh_house_sample(f, wall, clock)
        await f.ctrl.async_set_setpoint(-360)
        self.assertEqual((f.ctrl.mode, bus.released, bus.owned, len(unit.writes)), ("auto", 1, None, 3))
        self.assertTrue(f.ctrl._wake.released)
        self.assertEqual(unit.words[0], 0)
        self.base = (wall.return_value, clock.return_value)
        self.data = f, unit, bus, wall, clock
        return f, unit, bus

    def sample(self, elapsed, mode, ac):
        f, _, bus, wall, clock = self.data
        wall.return_value, clock.return_value = self.base[0]+elapsed, self.base[1]+elapsed
        self.fx.fixture._fresh_house_sample(f, wall, clock)
        f.device.inverter.work_mode = mode
        f.device.inverter.ac_power = ac
        bus.dispatch_trace.observe_ac(clock.return_value, ac)

    async def request(self, power=0):
        ctrl = self.data[0].ctrl
        await ctrl.async_set_setpoint(power)
        if ctrl.mode == "auto" and ctrl.setpoint == power:
            await ctrl.async_set_mode("on")

    async def test_two_evening_transitions(self):
        # Relative to STOP. Representative samples from the two sequences,
        # not a simulation of inverter firmware or of the intervening load.
        for checking, peak, demand in ((40, 398, -220), (53, 434, -160)):
            with self.subTest(checking=checking):
                f, unit, bus = await self.release()
                wake = f.ctrl._wake
                for elapsed, mode, ac in ((.4, 0, 0), (1, 0, 0), (3, 5, 0), (6, 7, 0), (9.5, 7, checking)):
                    self.sample(elapsed, mode, ac)
                    reads = len(unit.reads)
                    await self.request()
                    self.assertEqual(unit.reads[reads:], [(0x0880, 9)])
                    self.assertIs(f.ctrl._wake, wake)
                    self.assertEqual((f.ctrl.mode, f.ctrl._expires, wake.since), ("auto", 0, self.base[1]))
                    self.assertIsNone(f.device.dispatch_command)
                    self.assertIsNone(bus.owned)
                    self.assertIsNone(bus.pending)
                    self.assertIsNone(bus.last_ack_command)
                    self.assertEqual((len(unit.writes), bus.released), (3, 1))
                    event = f.ctrl.recent_dispatch_events[-1]
                    self.assertEqual((event["kind"], event["write_attempted"], event["measured_ac_w"]),
                                     ("waiting", False, ac))
                self.sample(11.1, 1, checking)
                await self.request()
                self.assertIsNone(f.ctrl._wake)
                self.assertEqual((bus.last_ack_power, len(unit.writes)), (0, 4))
                self.assertIs(f.device.dispatch_command, bus.last_ack_command)
                self.sample(13.5, 1, peak)
                await f.ctrl._watchdog(None)
                self.sample(17.4, 1, 8)
                await self.request(demand)
                self.assertEqual((bus.last_ack_power, len(unit.writes)), (demand, 5))
                self.assertEqual((f.ctrl.dispatch_failures, bus.rejected, bus.released), (0, 0, 1))
                self.assertEqual(bus.owned, tuple(unit.words))
                self.sample(18, 1, 600)
                trace = bus.dispatch_trace.diagnostics()
                window, = trace["wake_windows"]
                self.assertEqual((window["released_peak"]["ac_w"], window["zero_peak"]["ac_w"],
                                  window["power_w"]), (checking, peak, demand))
                self.assertLess(window["released_at"], window["released_peak"]["at"])
                self.assertLess(window["released_peak"]["at"], window["zero_ack_at"])
                self.assertLess(window["zero_ack_at"], window["zero_peak"]["at"])
                self.assertLess(window["zero_peak"]["at"], window["power_ack_at"])
                self.assertNotIn("observer_errors", trace["counters"])

    async def test_change_online_while_reading_requires_a_new_request(self):
        f, unit, bus = await self.release()
        self.sample(5, 7, 53)
        unit.before_read = lambda: setattr(f.device.inverter, "work_mode", 1)
        await self.request()
        self.assertEqual((bus.owned, len(unit.writes), f.ctrl.mode), (None, 3, "auto"))
        self.sample(6, 1, 20)
        await self.request(-180)
        self.assertEqual((bus.last_ack_power, len(unit.writes)), (-180, 4))
        self.assertIsNone(f.ctrl._wake)
        self.assertIsNone(bus.dispatch_trace.diagnostics()["wake_windows"][-1]["zero_ack_at"])

    async def test_return_to_checking_during_zero_pre_read_never_claims_control(self):
        f, unit, bus = await self.release()
        self.sample(5, 1, 53)
        wake = f.ctrl._wake
        reads = len(unit.reads)
        unit.before_read = lambda: setattr(f.device.inverter, "work_mode", 7)
        await self.request()
        unit.before_read = None
        self.assertEqual(unit.reads[reads:], [(0x0880, 9)])
        self.assertEqual(bus.dispatch_trace.recent[-1]["outcome"], "wake_observe")
        self.assertEqual((bus.owned, len(unit.writes), bus.rejected), (None, 3, 0))
        self.assertIs(f.ctrl._wake, wake)
        await self.request(-350)
        self.assertEqual((bus.owned, len(unit.writes), bus.released), (None, 3, 1))
        self.assertIs(f.ctrl._wake, wake)
        self.sample(7, 1, 35)
        await self.request(-120)
        self.assertEqual((bus.last_ack_power, len(unit.writes)), (-120, 4))
        self.assertIsNone(f.ctrl._wake)

    async def test_foreign_zero_never_adopted_even_after_online(self):
        f, unit, bus = await self.release()
        self.sample(6, 7, 53)
        await self.request()
        unit.words = list(unit.writes[1][1][:9])
        self.assertEqual(unit.words[:3], [1, 0, 32000])
        self.sample(7, 1, 0)
        with self.assertRaises(Refused):
            await self.request()
        self.assertIsNone(f.ctrl._wake)
        self.assertEqual((bus.owned, bus.pending, len(unit.writes), unit.words[0]), (None, None, 3, 1))
        self.assertIsNone(f.device.dispatch_command)

    async def test_deadline_discards_queued_request_then_fresh_online_ownership(self):
        f, unit, bus = await self.release()
        self.sample(19.9, 7, 53)
        await self.request()
        await f.ctrl.async_set_setpoint(-300)
        self.sample(20, 7, 53)
        await f.ctrl._watchdog(None)
        self.assertIsNone(f.ctrl._wake)
        self.assertEqual((f.ctrl.setpoint, bus.owned, len(unit.writes)), (0, None, 3))
        with self.assertRaises(Refused):
            await self.request()
        self.sample(21, 7, 45)
        await self.request()
        self.assertIsNone(bus.owned)
        self.sample(22, 1, 45)
        await self.request()
        self.assertEqual((bus.last_ack_power, len(unit.writes)), (0, 4))
        self.assertIsNone(bus.dispatch_trace.diagnostics()["wake_windows"][-1]["zero_ack_at"])
        self.sample(23, 7, 45)
        await self.request(-160)
        self.assertEqual((bus.released, bus.owned, len(unit.writes)), (2, None, 5))
        self.assertEqual(f.ctrl._wake.since, self.base[1]+23)

    async def test_recheck_after_read_cannot_adopt_control_or_extend_wake(self):
        for reason in ("foreign", "timeout", "stale", "p1", "fault", "plan", "disabled", "expired", "ac"):
            with self.subTest(reason=reason):
                f, unit, bus = await self.release()
                self.sample(5, 7, 53)

                def change():
                    unit.before_read = None
                    if reason == "foreign":
                        unit.words = [1, 0, 32123, 0, 0, 2, 50, 0, 20]
                    elif reason == "timeout":
                        raise TimeoutError
                    elif reason == "stale":
                        f.readings.available.discard("dispatch")
                    elif reason == "p1":
                        f.states["sensor.vp_voltage"].attributes["source_reported_ts"] -= 5
                    elif reason == "fault":
                        f.device.battery.warning = 1
                    elif reason == "plan":
                        f.plan.attributes["slots"][0].update(power_w=-300)
                    elif reason == "disabled":
                        f.states["input_boolean.vp_control_enabled"].state = "off"
                    elif reason == "expired":
                        self.sample(20, 7, 53)
                    elif reason == "ac":
                        f.device.inverter.ac_power = 4501

                unit.before_read = change
                with self.assertRaises(Refused):
                    await self.request()
                self.assertIsNone(unit.before_read)
                self.assertEqual((bus.released, bus.owned, bus.pending, len(unit.writes)), (1, None, None, 3))
                self.assertIsNone(f.device.dispatch_command)
                self.assertIsNone(f.ctrl._wake)
                if reason == "foreign":
                    self.assertEqual(unit.words[:3], [1, 0, 32123])

    async def test_owned_idle_still_requires_at_most_45_w(self):
        for ac in (-46, 46, 53):
            with self.subTest(ac=ac):
                f, unit, bus, _, _ = await self.fx.idle()
                f.device.inverter.work_mode, f.device.inverter.ac_power = 7, ac
                with self.assertRaises(Refused):
                    await f.ctrl.async_set_setpoint(0)
                self.assertEqual((bus.accepted, bus.released, unit.words[0]), (2, 1, 0))
                self.assertIsNone(f.ctrl._wake)
                self.assertEqual(bus.dispatch_trace.diagnostics()["wake_windows"], [])
