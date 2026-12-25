"""Synthetic closed loop for the two coffee pulses, separate from recorder replay."""

import math
import unittest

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
