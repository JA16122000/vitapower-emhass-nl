"""Offline bus-level regressions. Use the embedded driver and simulated FC03/FC16."""
import unittest

from modbus_connection import ModbusError

import test_embedded_driver as embedded
from test_public_transport import Refused


class IdleTransitionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fixture = self.fixture = embedded.EmbeddedDriver()
        fixture.addCleanup = self.addCleanup
        fixture.setUp()

    async def idle(self, mode="Automatisch"):
        f, unit, bus, wall, clock = await self.fixture._owned_house("Automatisch", age=0)
        f.nom_sample(490, ac=-15)
        f.states["input_select.vp_mode"].state = mode
        f.states["sensor.renamed"].state = mode
        f.plan.attributes["slots"][0].update(power_w=0, band="middle")
        await f.ctrl.async_set_setpoint(0)
        self.assertEqual((bus.last_ack_power, len(unit.writes), bus.accepted), (0, 2, 2))
        self.assertEqual(unit.words[0:3], [1, 0, 32000])
        return f, unit, bus, wall, clock

    async def test_checking_dc_checking_no_stop_no_renewal(self):
        for mode in ("Automatisch", "Stand-by"):
            with self.subTest(mode=mode):
                f, unit, bus, wall, clock = await self.idle(mode)
                ack, seen = bus.last_ack_command, bus.last_seen
                for state in (7, 5, 5, 7):
                    wall.return_value += 4
                    clock.return_value += 4
                    self.fixture._fresh_house_sample(f, wall, clock)
                    f.device.inverter.work_mode = state
                    await f.ctrl.async_set_setpoint(0)
                    await f.ctrl._watchdog(None)
                    self.assertIs(bus.last_seen, seen)
                    self.assertIs(f.device.dispatch_command, ack)
                    self.assertEqual(bus.owned, tuple(unit.words))
                    self.assertEqual((len(unit.writes), bus.dispatch_writes, bus.accepted,
                                      bus.released, f.ctrl.dispatch_failures), (2, 2, 2, 0, 0))
                    row = f.ctrl.recent_dispatch_events[-1]
                    self.assertEqual((row["event"], row["kind"], row["work_mode"]),
                                     ("idle_zero", "waiting", state))
                    self.assertFalse(row["write_attempted"])
                f.device.inverter.work_mode = 1
                await f.ctrl._watchdog(None)
                self.assertEqual(len(unit.writes), 2)
                await f.ctrl.async_set_setpoint(0)
                self.assertEqual((len(unit.writes), bus.accepted), (3, 3))

    async def test_transition_during_pre_read(self):
        f, unit, bus, _, _ = await self.idle()
        def change():
            unit.before_read = None
            f.device.inverter.work_mode = 7
        unit.before_read = change
        await f.ctrl.async_set_setpoint(0)
        self.assertEqual(len(unit.writes), 2)
        self.assertEqual(f.ctrl.recent_dispatch_events[-1]["substage"], "second_permit")
        self.assertFalse(bus.dispatch_trace.recent[-1]["write_attempted"])
        self.assertEqual(bus.dispatch_trace.recent[-1]["outcome"], "idle_transition")

    async def test_return_online_during_idle_read_requires_fresh_request(self):
        f, unit, bus, _, _ = await self.idle()
        f.device.inverter.work_mode = 5
        unit.before_read = lambda: setattr(f.device.inverter, "work_mode", 1)
        await f.ctrl.async_set_setpoint(0)
        self.assertEqual((len(unit.writes), bus.accepted), (2, 2))
        await f.ctrl.async_set_setpoint(0)
        self.assertEqual((len(unit.writes), bus.accepted), (3, 3))

    async def test_passive_expiry_clears_ownership_then_fresh_online_transfer(self):
        f, unit, bus, wall, clock = await self.idle()
        f.device.inverter.work_mode = 5
        await f.ctrl.async_set_setpoint(0)
        unit.words = [0] * 9
        await f.ctrl.async_set_setpoint(0)
        self.assertIsNone(bus.owned)
        self.assertIsNone(bus.last_ack_command)
        self.assertIsNone(f.device.dispatch_command)
        self.assertEqual(f.ctrl.recent_dispatch_events[-1]["kind"], "inactive")
        self.assertEqual(bus.fresh_ack("dispatch_active"), False)
        self.assertEqual(f.ctrl.mode, "auto")
        # A select issued by the same HA script after its number action
        # must neither re-arm the grant nor turn expiry into a failure.
        await f.ctrl.async_set_mode("on")
        self.assertEqual(f.ctrl.mode, "auto")
        self.assertEqual(f.ctrl.dispatch_failures, 0)
        for _ in range(3):
            await f.ctrl.async_set_setpoint(0)
            await f.ctrl.async_set_mode("on")
            self.assertEqual(f.ctrl.mode, "auto")
            self.assertIsNone(bus.last_ack_command)
            self.assertEqual(f.ctrl.dispatch_failures, 0)
        await f.ctrl._watchdog(None)
        self.assertEqual(len(unit.writes), 2)
        f.device.inverter.work_mode = 1
        f.plan.attributes["slots"][0].update(power_w=-650, band="high")
        f.nom_sample(650, ac=0)
        self.fixture._fresh_house_sample(f, wall, clock)
        await f.ctrl.async_set_setpoint(-650)
        await f.ctrl.async_set_mode("on")
        self.assertEqual((len(unit.writes), bus.last_ack_power), (3, -650))

    async def test_passive_followup_is_single_use_and_never_grants_power(self):
        for case in ("twice", "stale", "revoked", "fresh"):
            with self.subTest(case=case):
                f, unit, bus, wall, clock = await self.idle()
                f.device.inverter.work_mode = 5
                unit.words = [0] * 9
                await f.ctrl.async_set_setpoint(0)
                self.assertEqual(f.ctrl.mode, "auto")
                if case == "twice":
                    await f.ctrl.async_set_mode("on")
                elif case == "stale":
                    clock.return_value += 5
                    wall.return_value += 5
                elif case == "revoked":
                    await f.ctrl.async_set_mode("auto")
                else:
                    f.device.inverter.work_mode = 1
                    await f.ctrl.async_set_setpoint(0)
                    await f.ctrl.async_set_mode("on")
                    self.assertEqual((len(unit.writes), bus.last_ack_power), (3, 0))
                    continue
                with self.assertRaises(Refused):
                    await f.ctrl.async_set_mode("on")
                self.assertEqual((len(unit.writes), bus.owned), (2, None))

    async def test_watchdog_retains_original_expiry(self):
        for inactive in (True, False):
            with self.subTest(inactive=inactive):
                f, unit, bus, wall, clock = await self.idle()
                f.device.inverter.work_mode = 5
                for age in (16, 6):
                    wall.return_value += age
                    clock.return_value += age
                    self.fixture._fresh_house_sample(f, wall, clock)
                    if age == 16:
                        await f.ctrl.async_set_setpoint(0)
                    elif inactive:
                        unit.words = [0] * 9
                    await f.ctrl._watchdog(None)
                self.assertEqual(len(unit.writes), 2 if inactive else 3)
                self.assertIsNone(bus.owned)
                self.assertEqual(unit.words[0], 0)

    async def test_actual_transfer_must_stop(self):
        f, unit, bus, _, _ = await self.fixture._owned_house("Automatisch", age=0)
        f.device.inverter.work_mode = 7
        f.device.inverter.ac_power = 0
        reads = len(unit.reads)
        with self.assertRaises(Refused):
            await f.ctrl.async_set_setpoint(0)
        self.assertEqual((len(unit.writes), unit.words[0], bus.released), (2, 0, 1))
        self.assertEqual([count for _, count in unit.reads[reads:]], [9, 9, 1])

    async def test_request_for_nonzero_never_passes_while_checking(self):
        for watts in (-650, 650):
            with self.subTest(watts=watts):
                f, unit, bus, _, _ = await self.idle()
                f.device.inverter.work_mode = 7
                with self.assertRaises(Refused):
                    await f.ctrl.async_set_setpoint(watts)
                self.assertEqual((len(unit.writes), unit.words[0], bus.released), (3, 0, 1))

    async def test_unknown_mode_alarms_bad_data_and_pending_still_release(self):
        for case in ("unknown", "warning", "battery", "inverter", "system", "capacity",
                     "p1", "stale", "ac", "pending", "ack", "disabled", "hold", "voltage"):
            with self.subTest(case=case):
                f, unit, bus, _, _ = await self.idle()
                inv = f.device.inverter
                inv.work_mode = 5
                if case == "unknown":
                    inv.work_mode = 99
                elif case == "warning":
                    f.battery.warning = 2
                elif case in ("battery", "inverter", "system"):
                    getattr(f.device, case).fault = 1
                elif case == "capacity":
                    f.battery.capacity = 4
                elif case == "p1":
                    f.states["sensor.vp_grid_power"].state = "unavailable"
                elif case == "stale":
                    f.readings.available.discard("dispatch")
                elif case == "ac":
                    inv.ac_power = 495
                elif case == "pending":
                    bus.pending = bus.owned
                elif case == "ack":
                    bus.last_ack_power = None
                elif case == "disabled":
                    f.states["input_boolean.vp_control_enabled"].state = "off"
                elif case == "hold":
                    f.states["input_boolean.vp_calibration_hold"].state = "on"
                elif case == "voltage":
                    inv.grid_voltage = 0
                with self.assertRaises(Refused):
                    await f.ctrl.async_set_setpoint(0)
                self.assertEqual((len(unit.writes), unit.words[0], bus.released), (3, 0, 1))

    async def test_changed_register_never_overwritten(self):
        f, unit, bus, _, _ = await self.idle()
        f.device.inverter.work_mode = 5
        unit.words[8] += 1
        with self.assertRaises(Refused):
            await f.ctrl.async_set_setpoint(0)
        self.assertEqual((len(unit.writes), bus.released), (2, 0))
        self.assertIsNone(bus.owned)

    async def test_alarm_or_error_during_observation(self):
        for case in ("alarm", "timeout", "modbus", "online_load"):
            with self.subTest(case=case):
                f, unit, bus, _, _ = await self.idle()
                f.device.inverter.work_mode = 7
                def interrupt():
                    unit.before_read = None
                    if case == "alarm":
                        f.device.inverter.fault = 1
                    elif case == "online_load":
                        f.device.inverter.work_mode = 1
                        f.device.inverter.ac_power = 495
                    elif case == "timeout":
                        raise TimeoutError
                    else:
                        raise ModbusError("read")
                unit.before_read = interrupt
                with self.assertRaises(Refused):
                    await f.ctrl.async_set_setpoint(0)
                self.assertEqual((len(unit.writes), unit.words[0], bus.released), (3, 0, 1))

    async def test_maintenance_and_shutdown_still_release(self):
        for shutdown in (True, False):
            with self.subTest(shutdown=shutdown):
                f, unit, bus, _, _ = await self.idle()
                f.device.inverter.work_mode = 7
                await f.ctrl.async_set_setpoint(0)
                if shutdown:
                    await f.ctrl.async_shutdown()
                else:
                    await f.ctrl.async_set_mode("auto")
                self.assertEqual((len(unit.writes), unit.words[0], bus.released), (3, 0, 1))

    async def test_b1_b2_field_sequences_and_passive_expiry(self):
        # Replay the work modes at request times. The part after the observed
        # STOP is a simulation of natural expiry, not a measured outcome.
        for mode, sequence in (
            ("Automatisch", ((2, 7), (5, 5), (12, 7))),
            ("Stand-by", ((5, 7), (15, 0), (20, 0))),
        ):
            with self.subTest(mode=mode):
                f, unit, bus, wall, clock = await self.idle(mode)
                start, tick = wall.return_value, clock.return_value
                ack, seen = bus.last_ack_command, bus.last_seen
                self.assertEqual(ack.duration, 21)
                f.device.inverter.ac_power = 0
                for elapsed, work_mode in sequence:
                    wall.return_value, clock.return_value = start + elapsed, tick + elapsed
                    self.fixture._fresh_house_sample(f, wall, clock)
                    f.device.inverter.work_mode = work_mode
                    before = len(unit.reads)
                    await f.ctrl.async_set_setpoint(0)
                    await f.ctrl._watchdog(None)
                    self.assertEqual(unit.reads[before:], [(0x0880, 9)])
                    self.assertIs(bus.last_seen, seen)
                    self.assertIs(bus.last_ack_command, ack)
                    self.assertEqual(bus.owned, tuple(unit.words))
                    row = f.ctrl.recent_dispatch_events[-1]
                    self.assertEqual((row["event"], row["kind"], row["work_mode"]),
                                     ("idle_zero", "waiting", work_mode))
                    self.assertFalse(row["write_attempted"])
                    self.assertEqual((len(unit.writes), bus.released, bus.accepted), (2, 0, 2))

                # The unit, not the controller, clears its active bit.
                unit.words[0] = 0
                wall.return_value, clock.return_value = start + 22, tick + 22
                self.fixture._fresh_house_sample(f, wall, clock)
                await f.ctrl.async_set_setpoint(0)
                self.assertEqual(f.ctrl.recent_dispatch_events[-1]["kind"], "inactive")
                await f.ctrl.async_set_mode("on")
                await f.ctrl._watchdog(None)
                self.assertIsNone(bus.owned)
                self.assertIsNone(f.device.dispatch_command)
                self.assertEqual((f.ctrl.mode, f.ctrl.dispatch_failures), ("auto", 0))
                f.device.inverter.work_mode = 1
                await f.ctrl._watchdog(None)
                self.assertEqual((len(unit.writes), bus.dispatch_writes, bus.released), (2, 2, 0))

                watts = -650 if mode == "Automatisch" else 0
                if watts:
                    f.plan.attributes["slots"][0].update(power_w=watts, band="high")
                    f.nom_sample(650, ac=0)
                    self.fixture._fresh_house_sample(f, wall, clock)
                await f.ctrl.async_set_setpoint(watts)
                self.assertEqual(len(unit.writes), 2)
                await f.ctrl.async_set_mode("on")
                self.assertEqual((len(unit.writes), bus.last_ack_power), (3, watts))

    async def test_waiting_watchdog_does_not_extend_original_zero(self):
        for active in (False, True):
            with self.subTest(active=active):
                f, unit, bus, wall, clock = await self.idle("Stand-by")
                f.device.inverter.work_mode = 0
                for step in (5, 10, 5):
                    wall.return_value += step
                    clock.return_value += step
                    self.fixture._fresh_house_sample(f, wall, clock)
                    await f.ctrl.async_set_setpoint(0)
                    await f.ctrl._watchdog(None)
                    self.assertEqual((len(unit.writes), bus.released), (2, 0))
                unit.words[0] = int(active)
                wall.return_value += 2
                clock.return_value += 2
                self.fixture._fresh_house_sample(f, wall, clock)
                await f.ctrl._watchdog(None)
                self.assertIsNone(bus.owned)
                self.assertEqual((len(unit.writes), unit.words[0]), (2 + int(active), 0))

    async def test_waiting_ac_boundary_and_second_permit(self):
        for ac in (-45, 0, 45):
            with self.subTest(ac=ac):
                f, unit, bus, _, _ = await self.idle("Stand-by")
                inv = f.device.inverter
                inv.ac_power = ac
                def to_waiting():
                    unit.before_read = None
                    inv.work_mode = 0
                unit.before_read = to_waiting
                await f.ctrl.async_set_setpoint(0)
                event = f.ctrl.recent_dispatch_events[-1]
                self.assertEqual((event["event"], event["substage"], event["work_mode"]),
                                 ("idle_zero", "second_permit", 0))
                self.assertEqual((len(unit.writes), bus.released), (2, 0))

    async def test_waiting_keeps_safety_and_ownership_checks(self):
        for case in ("boolean", "float", "low", "high", "alarm", "stale", "p1",
                     "pending", "charge", "discharge", "foreign", "hold"):
            with self.subTest(case=case):
                f, unit, bus, _, _ = await self.idle()
                inv = f.device.inverter
                inv.work_mode, inv.ac_power = 0, 0
                if case == "boolean":
                    inv.work_mode = False
                elif case == "float":
                    inv.work_mode = 0.0
                elif case in ("low", "high"):
                    inv.ac_power = -46 if case == "low" else 46
                elif case == "alarm":
                    unit.before_read = lambda: setattr(inv, "fault", 1)
                elif case == "stale":
                    f.readings.available.discard("dispatch")
                elif case == "p1":
                    f.states["sensor.vp_grid_power"].state = "unavailable"
                elif case == "pending":
                    bus.pending = bus.owned
                elif case == "foreign":
                    unit.words[8] += 1
                elif case == "hold":
                    f.states["input_boolean.vp_calibration_hold"].state = "on"
                watts = {"charge": 650, "discharge": -650}.get(case, 0)
                with self.assertRaises(Refused):
                    await f.ctrl.async_set_setpoint(watts)
                if case == "foreign":
                    self.assertEqual((len(unit.writes), unit.words[0], bus.released), (2, 1, 0))
                else:
                    self.assertEqual((len(unit.writes), unit.words[0], bus.released), (3, 0, 1))
                self.assertIsNone(bus.owned)
