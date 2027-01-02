"""Separate coffee-loop model with raw-source and idle observers.
No future AC or future P1 is supplied to the rule. Physical values are model outputs.
"""
import unittest
import math
from test_coffee_loop import CLOCKS, load
from test_control import as_function, control_template


def dual_pulse(module, clocks, *, sources=True, idle_evidence=True, tracking=True, interlocks=False, shutdown=False, house_follow=False):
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
    idle_since = None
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
            quiet = (cmd == ack == 0 and abs(ac) <= 45 and grid >= 100 and
                     min(ac_at, meter_at) >= max(sent, accepted) and abs(meter_at-ac_at) <= 2)
            if not quiet or not idle_evidence:
                idle_since = None
            elif idle_since is None:
                idle_since = t
            feedback = dict(current_tail=bool(sources and since is not None and ac_at > since),
                            idle_since=idle_since,
                            idle_forecast=slot["forecast_net_w"] if idle_since is not None and grid>=500 else None,
                            previous=-cmd, accepted=-ack, remote=True,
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
            rows.append(dict(peak=active,t=t, demand=house, physical=house - actual,
                             p1=grid, previous=cmd, request=desired, ack=ack))
            if cmd != desired:
                cmd, sent, since = desired, t, None
        requests.append(cmd)
    return rows

class TwoPulses(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = control_template()
    def test_all_meter_phases(self):
        for clocks in CLOCKS:
            with self.subTest(clocks=clocks):
                rows = dual_pulse(self.rules,clocks)
                first = next(r for r in rows if r['t'] >= 76 and r['p1'] > 1300)
                self.assertTrue(all(not r['peak'] and r['request'] == 0 for r in rows if 72 <= r['t'] <= 75))
                self.assertGreater(first['request'],1000)
                self.assertTrue(all(not r['peak'] and r['request'] == 0 for r in rows[-20:]))
                self.assertTrue(all(0 <= r['request'] <= 3680 for r in rows))
                for r in rows:
                    if r['request'] > r['previous']:
                        self.assertEqual(r['ack'],r['previous'])
                        self.assertLessEqual(r['request'] - r['previous'],r['p1'] - 359)
    def test_without_idle_proof_no_shortcut(self):
        rows=dual_pulse(self.rules,CLOCKS[1],idle_evidence=False)
        first=next(r for r in rows if r['t'] >= 76 and r['p1']>1300)
        self.assertEqual(first['request'],0)
        self.assertGreater(rows[int(first['t'])]['request'],1000)
    def test_no_relaxation_of_fault_or_fuse(self):
        for clocks in CLOCKS:
            with self.subTest(clocks=clocks):
                rows=dual_pulse(self.rules,clocks,interlocks=True)
                self.assertTrue(all(r['request'] <= 250 for r in rows if 20<=r['t']<25))
                self.assertTrue(all(r['request']==0 for r in rows if 25<=r['t']<32))
