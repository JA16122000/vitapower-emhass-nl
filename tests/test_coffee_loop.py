"""Synthetic closed loop for the two coffee pulses, separate from recorder replay."""

import math
import unittest
from datetime import datetime, timezone

import test_control
from test_control import as_function, control_template


# Each tuple is (P1 lag in tenths, P1 phase, AC poll period, AC phase,
# inverter dead time, maximum slew in W/s). Neither meter follows the request.
CLOCKS = tuple(
    (lag, phase, poll, ac_phase, delay, slew)
    for lag in (0, 16, 27, 32)
    for phase, poll, ac_phase, delay, slew in (
        (0, 9, 5, 10, 500), (3, 10, 8, 14, 400), (8, 9, 1, 8, 550)
    )
)


def load(t):
    if t < 10:
        return 520
    if t < 33:
        return 520 + 1450
    if t < 38:
        # A modest trim just before heating stops is enough to restart the
        # old 15 s timer and postpone the *next* pulse several commands later.
        return 520 + 1380
    if t < 53:
        return 520 + 550
    if t < 76:
        return 550
    if t < 85:
        return 550 + 1450
    return 600


def simulate(module, clocks, *, tracking=True, interlocks=False, shutdown=False, house_follow=False):
    """Model AC tracking and delayed P1 from the plant, never recorded future AC.

    The model isolates the peak + setpoint macros. The actor evaluates each
    second and the peak flag every two. Model time constants are assumptions,
    not measured firmware parameters or predictions of energy savings.
    """
    lag, phase, poll, ac_phase, delay, slew = clocks
    peak = as_function(module.peak_watts)
    setpoint = as_function(module.setpoint)
    slot = dict(power_w=0, lookahead=True, forecast_net_w=359)
    cmd = ack = ac = grid = actual = 0
    active = False
    ac_at = meter_at = 0
    sent = accepted = -30
    since = None
    requests, circuit, rows = [0], [load(0)], []
    decay = 1 - math.exp(-0.1 / 0.8)
    for tick in range(1, 1451):
        t = tick / 10
        target = requests[max(0, tick - delay)]
        actual += max(-slew / 10, min(slew / 10, (target - actual) * decay))
        house = 0 if shutdown and t >= 85 else load(t)
        circuit.append(house - actual)
        if tick % poll == ac_phase:
            ac, ac_at = round(actual), t
            if ack != cmd:
                ack, accepted = cmd, t
            if abs(ac - cmd) >= 45 or not cmd:
                since = None
            elif since is None:
                since = t
        if tick % 10 == phase:
            grid, meter_at = round(circuit[max(0, tick - lag)]), t
        if tick % 10 == 0:
            feedback = dict(previous=-cmd, accepted=-ack, remote=True,
                            command_at=sent, accepted_at=accepted,
                            meter_at=meter_at, ac_at=ac_at, ack_at=ac_at, now_s=t,
                            tracking_since=since if tracking else None)
            watts = peak(slot, dict(value=grid, at=meter_at),
                         dict(value=ac, at=ac_at), active, feedback=feedback)
            if tick % 20 == 0:
                active = watts > 0
            cap = 250 if interlocks and 20 <= t < 25 else 3680
            soc = 10 if interlocks and 25 <= t < 28 else 80
            amps = 30 if interlocks and 28 <= t < 32 else abs(grid) / 230
            desired = -setpoint(
                "economic_house" if house_follow else ("peak" if watts > 0 else "standby"),
                -500 if house_follow else 0, grid, ac, 230, amps,
                3200, cap, 3200, 16, 25, soc, 10, 100,
                feedback=feedback, inverter_volts=230, peak_w=watts,
            )
            rows.append(dict(t=t, demand=house, physical=house - actual,
                             p1=grid, previous=cmd, request=desired, ack=ack))
            if cmd != desired:
                cmd, sent, since = desired, t, None
        requests.append(cmd)
    return rows


class NomTimingTest(unittest.TestCase):
    """Synthetic request times, not measurements of HA, Modbus or the inverter."""

    def setUp(self):
        f = self.fixture = test_control.CommissioningTest()
        f.setUp()
        f.prepare_nom()
        f.states["input_number.vp_discharge_limit_w"].state = "2800"
        self.p1 = [f.states["sensor.vp_" + key] for key in ("grid_power", "voltage", "grid_current")]
        for item in self.p1:
            f.add(item.attributes["source_entity"], 0, item.attributes["unit_of_measurement"])
        env = test_control.control_environment(states=f.states, state_attr=f.states.attr)
        self.wake = as_function(env.get_template("vp_meter.jinja").module.p1_change)

    def replay(self, phase, *, fast, split=False, second=None):
        # Deciseconds. A steady 240 W base, heater on at the first P1 report
        # and off ten seconds later. Only the sampling strategy changes.
        f = self.fixture
        s = f.states
        def dt(tick):
            return datetime.fromtimestamp(f.now_s + tick / 10, timezone.utc)

        writer = s[f.hw["writer_number"]]
        ack = s["sensor.vp_confirmed_setpoint"]
        status = s["sensor.vp_p1_status"]
        writer.state = ack.state = "-240"
        writer.last_changed = ack.last_changed = dt(-80)
        status.attributes["nom_tracking"] = None
        changes = [(-80, 240)]
        for item, value in zip(self.p1, (0, 230, 0)):
            item.state = str(value)
            item.attributes["source_reported_ts"] = f.now_s - 1
            raw = s[item.attributes["source_entity"]]
            raw.state, raw.last_reported = str(value), dt(-10)

        # Use actual delayed output in both meters, never future AC or
        # assumed output equal to an unconfirmed request. AC polls every
        # 900 ms. This deliberately simple plant has a fixed 2.3 s lag.
        def physical(tick):
            return next(w for at, w in reversed(changes) if at + 23 <= tick)

        second = phase + 10 if second is None else second
        frames = [phase, second, *range(phase + 20, phase + 101, 10)]
        for tick in range(111):
            now = f.now_s + tick / 10
            early = False
            if tick in frames:
                # At the initial 240 W output these yield 369 W then
                # 1512 W import, or just the full 1512 W in one report.
                load_w = 609 if split and tick == phase else 1752
                if tick >= phase + 100:
                    load_w = 240
                grid = load_w - physical(tick)
                for i, (item, value) in enumerate(zip(self.p1, (grid, 230, abs(grid) / 230))):
                    raw = s[item.attributes["source_entity"]]
                    raw.state, raw.last_reported = str(value), dt(tick)
                    if fast:
                        early = self.wake(now)
                        if i < 2:
                            self.assertFalse(early, "A partial P1 report must not wake the writer")
            if tick % 10 and not early:
                continue
            for item in self.p1:
                raw = s[item.attributes["source_entity"]]
                item.state = raw.state
                item.attributes["source_reported_ts"] = raw.last_reported.timestamp()
            sent, previous = changes[-1]
            # Synthetic readback after 100 ms, refreshed by the ordinary
            # dispatch poll every 4.5 s. The HA mirror changes on sampling.
            ac_tick = tick - tick % 9
            ac = s["sensor.vp_battery_power"]
            ac.state = str(physical(ac_tick))
            ac.attributes["source_reported_ts"] = f.now_s + ac_tick / 10
            if ack.state != writer.state:
                self.assertGreaterEqual(tick, sent + 1)
                ack.state, ack.last_changed = writer.state, dt(tick)
            ack.attributes["source_reported_ts"] = f.now_s + max(sent + 1, tick - tick % 45) / 10
            for item in (*self.p1, ac, ack, status, s["sensor.vp_bediening"]):
                item.last_reported = dt(tick)
            proof = f.nom_tracking(f.hw, now, status)
            status.attributes["nom_tracking"] = proof
            desired = f.current(f.hw, now, physical=True)
            self.assertIsNotNone(desired)
            if -desired == previous:
                continue
            self.assertTrue(f.permitted(f.hw, now, "NOM", None, desired, now, intent=f.manual_intent("NOM")))
            self.assertLessEqual(desired, 0)
            if -desired > previous:
                meter_at = min(item.attributes["source_reported_ts"] for item in self.p1)
                self.assertIsNotNone(proof)
                self.assertEqual(float(ack.state), -previous)
                self.assertLessEqual(abs(float(ac.state) - previous), 45)
                self.assertGreater(meter_at, proof["first"])
                self.assertGreaterEqual(min(meter_at, ac.attributes["source_reported_ts"]),
                                        max(writer.last_changed, ack.last_changed).timestamp() + 3.2)
            writer.state, writer.last_changed = str(desired), dt(tick)
            changes.append((tick, -desired))
        return changes[1:]

    def test_nom_short_trim_does_not_restart_the_settling_guard(self):
        setpoint = as_function(control_template().setpoint)
        for sign in (-1, 1):
            for extra, expected in ((10, 290), (20, 290), (40, 290), (49, 290), (50, 340),
                                    (1498, 1780), (-10, 280), (-290, 0), (-1000, 0)):
                fb = dict(previous=sign*290, accepted=sign*290, remote=True, meter_at=99,
                          ac_at=99.5, ack_at=99, matched_at=95, command_at=89, accepted_at=90,
                          nom_since=85, now_s=100)
                grid = -sign*extra - (25 if sign == 1 else 0)
                cmd = setpoint("nom", 0, grid, -sign*290, 230, abs(grid)/230,
                                  3200, 3680, 3200, 16, 25, 60, 10, 100,
                                  feedback=fb, inverter_volts=230)
                self.assertEqual(cmd, sign*expected, (sign, extra))

    def test_nom_persistent_small_residual_requires_both_clocks(self):
        f = self.fixture
        s, hw = f.states, f.hw
        for sign in (-1, 1):
            writer, ack = s[hw["writer_number"]], s["sensor.vp_confirmed_setpoint"]
            status = s["sensor.vp_p1_status"]
            dt = lambda t: datetime.fromtimestamp(f.now_s+t, timezone.utc)
            writer.state = ack.state = str(sign*290)
            writer.last_changed = ack.last_changed = dt(-8)
            status.attributes["nom_tracking"] = None
            def frame(t, extra=20, meter=None, ac=None):
                now = f.now_s+t
                for item in s.values():
                    item.last_reported = dt(t)
                grid = -sign*extra-(25 if sign == 1 else 0)
                for name, value in (("grid_power", grid), ("voltage", 230), ("grid_current", abs(grid)/230),
                                    ("battery_power", -sign*290), ("confirmed_setpoint", sign*290), ("soc", 55)):
                    item = s["sensor.vp_"+name]
                    item.state = str(value)
                    stamp = dict(battery_power=ac, confirmed_setpoint=t, soc=t).get(name, meter)
                    item.attributes["source_reported_ts"] = f.now_s + (t if stamp is None else stamp)
                status.attributes["nom_tracking"] = f.nom_tracking(hw, now, status)
                return f.current(hw, now, physical=True)
            self.assertEqual(frame(-1, 0), sign*290)
            self.assertEqual(frame(0), sign*290)
            self.assertEqual(frame(1, 1498), sign*1780)
            for t in range(2, 10):
                self.assertEqual(frame(t), sign*290)
            self.assertEqual(frame(10, meter=9), sign*290)
            self.assertEqual(frame(10), sign*310)
            self.assertEqual(frame(11, 0), sign*290)
            self.assertEqual(frame(12), sign*290)
            self.assertEqual(frame(15), sign*290)
            self.assertEqual(frame(16), sign*290)
            self.assertEqual(frame(17, -20), sign*270)

    def test_nom_heater_edges_wake_after_the_complete_frame(self):
        for phase in (1, 3, 6, 9):
            with self.subTest(phase=phase):
                self.assertEqual(self.replay(phase, fast=False), [(10, 1750), (110, 240)])
                self.assertEqual(self.replay(phase, fast=True), [(phase, 1750), (100 + phase, 240)])

    def test_nom_split_step_respects_the_previous_physical_response(self):
        for phase in (1, 2, 6, 9):
            with self.subTest(phase=phase):
                old = self.replay(phase, fast=False, split=True)
                new = self.replay(phase, fast=True, split=True)
                for changes in (old, new):
                    self.assertEqual([w for _, w in changes], [600, 1750, 240])
                    self.assertGreaterEqual(changes[1][0] - changes[0][0], 32)
                self.assertEqual((new[0][0], old[0][0]), (10, 10))
                self.assertLessEqual(new[1][0], old[1][0])

    def test_nom_small_initial_step_does_not_lock_out_a_bunched_full_frame(self):
        # Two complete reports inside one clock interval. Starting a new
        # settling interval at the first small rise would delay the full one.
        old = self.replay(2, fast=False, split=True, second=8)
        new = self.replay(2, fast=True, split=True, second=8)
        self.assertEqual(old[0], (10, 1750))
        self.assertEqual(new[0], (8, 1750))
        self.assertNotIn(600, [w for _, w in new])


class CoffeeLoopTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = control_template()

    def test_lagged_load_steps_do_not_amplify_or_leave_export(self):
        for clocks in CLOCKS:
            with self.subTest(clocks=clocks):
                rows = simulate(self.module, clocks)
                for row in rows:
                    cmd = row["request"]
                    self.assertIn(cmd, range(0, 3681, 10))
                    if cmd > row["previous"]:
                        self.assertEqual(row["ack"], row["previous"])
                        self.assertLessEqual(cmd - row["previous"], row["p1"] - 359)
                self.assertTrue(any(r["request"] >= 1400 for r in rows if 10 <= r["t"] <= 15))
                self.assertTrue(all(r["request"] < 400 for r in rows if 70 <= r["t"] < 76))
                self.assertTrue(all(r["physical"] >= 0 and r["request"] < 400
                                    for r in rows[-20:]))

    def test_live_caps_soc_and_reactive_current_preempt_pending_pulses(self):
        for clocks in CLOCKS:
            with self.subTest(clocks=clocks):
                rows = simulate(self.module, clocks, interlocks=True)
                self.assertGreater(rows[18]["request"], 1400)
                self.assertTrue(all(r["request"] <= 250 for r in rows if 20 <= r["t"] < 25))
                self.assertTrue(all(r["request"] == 0 for r in rows if 25 <= r["t"] < 32))

    def test_complete_load_loss_returns_to_idle(self):
        for clocks in CLOCKS:
            with self.subTest(clocks=clocks):
                rows = simulate(self.module, clocks, shutdown=True)
                self.assertTrue(all(r["request"] == 0 and abs(r["physical"]) < 1
                                    for r in rows[-15:]))

    def test_second_pulse_gets_faster_support_and_less_unwanted_export(self):
        for clocks in CLOCKS:
            with self.subTest(clocks=clocks):
                old = simulate(self.module, clocks, tracking=False)
                new = simulate(self.module, clocks)
                start = next(r for r in new if r["t"] >= 76 and r["p1"] > 1300)
                self.assertGreater(start["request"], 1000)
                first_low = next(r["t"] for r in new if r["t"] >= 85 and r["p1"] < 650)
                reduced = next(r["t"] for r in new if r["t"] >= first_low and r["request"] < 400)
                self.assertLessEqual(reduced-first_low, 4)
                def export(rows):
                    return sum(max(0, -r["physical"]) for r in rows)
                self.assertLess(export(new), export(old))


    def test_follow_house_when_already_discharging(self):
        for clocks in CLOCKS:
            with self.subTest(clocks=clocks):
                rows = simulate(self.module, clocks, house_follow=True)
                first = next(r for r in rows if r["t"] >= 76 and r["p1"] > 1000)
                self.assertGreater(first["request"], 1500)
                for row in rows:
                    self.assertIn(row["request"], range(0, 3681, 10))
                    if row["request"] > row["previous"]:
                        self.assertEqual(row["ack"], row["previous"])
                        self.assertLessEqual(row["request"]-row["previous"], row["p1"])
                self.assertTrue(all(abs(r["physical"]) < 45 for r in rows[-15:]))
                self.assertTrue(all(r["request"] > 0 for r in rows if r["t"] > 20))
                clipped = simulate(self.module, clocks, house_follow=True, interlocks=True)
                self.assertTrue(all(r["request"] <= 250 for r in clipped if 20 <= r["t"] < 25))
                self.assertTrue(all(r["request"] == 0 for r in clipped if 25 <= r["t"] < 32))
