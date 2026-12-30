"""Offline NOM timelines through the production templates. No device I/O."""

import copy
import unittest
from datetime import datetime, timezone
from typing import NamedTuple

import test_control


class Sample(NamedTuple):
    tick: int
    ac_tick: int
    grid: int
    ac: int
    ack: int
    cmd: int


class Replay:
    """Signed commands charge positive. AC discharges positive, P1 imports positive."""

    def __init__(self, f, watts):
        self.f = f
        # Preserve the StateMap to which the compiled templates are bound.
        f.states.clear()
        f.states.update(copy.deepcopy(f.original))
        self.row, self.op = f.prepare_nom()
        self.s = f.states
        self.plan = self.s["sensor.vp_plan"].attributes
        self.writer = self.s[f.hw["writer_number"]]
        self.ack = self.s["sensor.vp_confirmed_setpoint"]
        self.select = self.s["input_select.vp_mode"]
        self.status = self.s["sensor.vp_p1_status"]
        f.add("sensor.vp_peak_tracking", 0, "W")
        self.peak = self.s["sensor.vp_peak_tracking"]
        self.status.attributes["nom_tracking"] = None
        self.op.update(recovery_w=0, discharge_watch={"status": "ok"})
        self.row.update(power_w=-650, band="high")
        # Use the one-phase 8 kWh profile instead of the shared L3 fixture.
        self.plan["installation_profile"] = f.hw["installation_profile"] = "fixed_8"
        self.s[f.status_id].attributes.update(confirmed_profile="fixed_8")
        self.s["input_number.vp_discharge_limit_w"].state = "2800"
        for key, value in (("input_select.vp_netverkoop", "Alleen met knop"),
                           ("input_boolean.vp_calibration_hold", "off"),
                           ("binary_sensor.vp_dispatch_confirmed", "on"),
                           ("input_number.vp_app_discharge_limit_w", 3680),
                           ("input_number.vp_app_charge_limit_w", 3200)):
            f.add(key, value)
            self.s[key].last_changed = self.dt(-38)
        self.writer.state = self.ack.state = str(watts)
        self.writer.last_changed = self.dt(-8)
        self.ack.last_changed = self.dt(-7.65)
        self.ack.attributes.update(dispatch_target_pct=15.2)

    def dt(self, t):
        return datetime.fromtimestamp(self.f.now_s + t, timezone.utc)

    def publish(self, started, generated, watts):
        self.plan.update(solve_started_at=self.dt(started).isoformat(),
                         generated_at=self.dt(generated).isoformat())
        self.row.update(power_w=watts)
        return self.plan["solve_started_at"]

    def automatic(self, at):
        since = self.select.last_changed.timestamp()
        self.select.state = "Automatisch"
        self.select.last_changed = self.dt(at)
        change = self.select.last_changed.timestamp()
        self.op.update(return_to_auto_ts=change, nom_return_from_ts=since,
                       house_transition=dict(from_mode="NOM", from_ts=since,
                                             to_mode="Automatisch", to_ts=change))
        if int(self.writer.state) < 0:
            self.writer.attributes["house_dispatch"] = dict(mode="NOM", since=since,
                                                            watts=int(self.writer.state))

    def frame(self, t, grid, ac, *, ac_at=None, p1_at=None):
        f = self.f
        self.now = f.now_s + t
        for state in self.s.values():
            if state is not self.peak:
                state.last_reported = self.dt(t)
        # ACK clocks and AC clocks are independent. Refresh the readback
        # every 4.5 s, and 350 ms after an actual change of the command.
        reply = self.writer.last_changed.timestamp() + .35
        if self.ack.state != self.writer.state and reply <= self.now:
            self.ack.state = self.writer.state
            self.ack.last_changed = datetime.fromtimestamp(reply, timezone.utc)
        self.ack.attributes["source_reported_ts"] = max(
            self.ack.last_changed.timestamp(), f.now_s + (t // 4.5) * 4.5)
        for key, value in (("grid_power", grid), ("grid_current", abs(grid)/230),
                           ("voltage", 230), ("battery_power", ac), ("soc", 55)):
            item = self.s["sensor.vp_" + key]
            stamp = {"battery_power": ac_at, "soc": t}.get(key, p1_at)
            stamp = t if stamp is None else stamp
            item.last_reported = self.dt(stamp)
            if str(value) != item.state:
                item.state, item.last_changed = str(value), item.last_reported
            item.attributes["source_reported_ts"] = f.now_s + stamp
        # The package tracks AC agreement even before returning to Auto.
        observed = self.s["sensor.vp_battery_power"].last_reported
        if self.peak.last_reported != observed:
            tracked = f.peak(f.hw, self.now, self.peak)
            if float(self.peak.state) != tracked:
                self.peak.state, self.peak.last_changed = str(tracked), observed
            self.peak.last_reported = observed
        self.status.attributes["nom_tracking"] = f.nom_tracking(f.hw, self.now, self.status)
        return f.current(f.hw, self.now, physical=True, check_wait=True)

    def permitted(self, watts, plan=None, assessed=None):
        mode = self.select.state
        at = self.now if assessed is None else assessed
        return self.f.permitted(self.f.hw, at, mode, plan or self.plan["solve_started_at"],
                                watts, self.now, intent=self.f.manual_intent(mode))


class NomPraktijk(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        f = cls.fixture = test_control.CommissioningTest()
        f.setUp()
        f.original = copy.deepcopy(f.states)
        module = test_control.control_template(states=f.states, state_attr=f.states.attr)
        f.peak = test_control.as_function(module.peak_tracking)

    def test_solar_residual_reset_and_periodic_plan_under_nom(self):
        # 705 W net PV surplus, 680 W charging, 25 W remaining export.
        # An intermittent surplus ends just before 8 s. A new surplus
        # persists across a periodic solve for the opposite direction.
        for extra in (10, 20, 30, 40):
            with self.subTest(extra=extra):
                r = Replay(self.fixture, 680)
                for t in range(18):
                    if t == 12:
                        r.publish(11.25, 11.98, -1733)
                    residual = 0 if t in (0, 8) else extra
                    # 900 ms AC polls, 1 s P1. At t=17 only P1 has aged 8 s.
                    ac_at = (10*t // 9) * .9
                    self.assertEqual(r.frame(t, -25-residual, -680, ac_at=ac_at), 680, t)
                self.assertEqual(r.frame(18, -25-extra, -680), 680+extra)
                self.assertTrue(r.permitted(680+extra))
                self.assertFalse(r.permitted(-1730))

    def test_solar_charge_does_not_inherit_the_house_discharge_bridge(self):
        r = Replay(self.fixture, 680)
        r.publish(.10, .80, -740)
        self.assertEqual(r.frame(1, -25, -680), 680)
        r.automatic(2)
        self.assertEqual(r.frame(2, -25, -680), 0)
        self.assertTrue(r.permitted(0))
        self.assertFalse(r.permitted(-740))
        self.assertFalse(r.permitted(680))
        # A fresh idle row after returning to Auto authorizes no house
        # discharge even though the old high-band row requested one.
        r.writer.state, r.writer.last_changed = "0", r.dt(2)
        r.publish(2.05, 2.85, 0)
        self.assertEqual(r.frame(3, -25, -680), 0)
        self.assertEqual(r.ack.state, "0")
        self.assertFalse(r.permitted(-740))

    def test_solve_straddling_nom_exit_cannot_restart_the_wait_or_grant_power(self):
        for delay in (.641, .965, None):
            with self.subTest(delay=delay):
                r = Replay(self.fixture, -650)
                for t in range(5):
                    if t == 2:
                        r.publish(1.10, 1.80, -1733)
                    self.assertEqual(r.frame(t, 0, 650), -650)
                r.automatic(5)
                self.assertEqual(r.frame(5, 0, 650), "wacht_op_huisplan")
                # This result was *delivered* after the edge, but the
                # solver had already started under NOM in this quarter.
                late = r.publish(4.95, 5.45, -740)
                self.assertEqual(r.frame(5.45, 0, 650, p1_at=5, ac_at=5), "wacht_op_huisplan")
                for watts in (-740, -650, 0):
                    self.assertFalse(r.permitted(watts))
                if delay is None:
                    self.assertEqual(r.frame(6.499, 0, 650, p1_at=6, ac_at=5.9), "wacht_op_huisplan")
                    self.assertEqual(r.frame(6.5, 0, 650, p1_at=6, ac_at=5.9), 0)
                    self.assertTrue(r.permitted(0))
                    continue
                r.publish(5.46, 5+delay, -650)
                ac_at = 5 if delay < .9 else 5.9
                self.assertEqual(r.frame(5+delay, 0, 650, p1_at=5, ac_at=ac_at), -650)
                self.assertFalse(r.permitted(-650, late))
                self.assertTrue(r.permitted(-650))
                assessed = r.now
                # A falling load between the solve and the write revokes
                # the just-calculated permission, even in the same quarter.
                self.assertEqual(r.frame(6.01, -530, 650, p1_at=6, ac_at=5.9), -120)
                self.assertFalse(r.permitted(-650, assessed=assessed))
                self.assertTrue(r.permitted(-120))

    def discharge_drop(self, final_load, lag, slew, ac_interval=9):
        """One synthetic load switches off. Times in deciseconds, slew in W/s."""
        r = Replay(self.fixture, -1670)
        changes = [(-80, -1670)]
        ac = 1670
        history = []
        frames = []
        for tick in range(261):
            target = -next(w for at, w in reversed(changes) if at + lag <= tick)
            ac += max(-slew/10, min(slew/10, target-ac))
            history.append(round(ac))
            if tick % 10:
                continue
            # P1 sees the circuit at this tick, AC is the latest independent
            # poll. Neither meter is synthesized from the new command.
            grid = (1670 if tick < 10 else final_load) - history[tick]
            poll = tick - tick % ac_interval
            cmd = r.frame(tick/10, grid, history[poll], ac_at=poll/10)
            frames.append(Sample(tick, poll, grid, history[poll], int(r.ack.state), cmd))
            if cmd != changes[-1][1]:
                self.assertTrue(r.permitted(cmd), frames)
                r.writer.state = str(cmd)
                r.writer.last_changed = r.dt(tick/10)
                changes.append((tick, cmd))
        return frames

    def test_equal_software_response_different_ac_settling_times(self):
        times = []
        for lag, slew in ((15, 500), (35, 300)):
            rows = self.discharge_drop(120, lag, slew)
            self.assertTrue(all(row.cmd == -120 for row in rows[1:]), rows)
            self.assertEqual((rows[2].ack, rows[2].ac), (-120, 1670))
            self.assertLess(rows[2].grid, -100)
            first = next(r.ac_tick for r in rows if r.ac < 1670)
            stable = next(b.ac_tick for a, b in zip(rows, rows[1:])
                          if b.ac_tick > a.ac_tick and max(abs(a.ac-120), abs(b.ac-120)) <= 20)
            self.assertLess(rows[1].tick, first)
            self.assertLess(first, stable)
            self.assertEqual(rows[-1].grid, 0)
            times.append((first, stable, sum(r.grid < -100 for r in rows)))
        # A slower plant delays both AC observations and prolongs export
        # even though exactly the same trim was requested at the first P1.
        self.assertTrue(all(b > a for a, b in zip(*times)), times)

    def test_load_drop_reverses_only_after_physical_zero_and_newer_p1(self):
        for lag, slew, poll in ((15, 500, 9), (35, 300, 9), (35, 300, 10)):
            with self.subTest(lag=lag, slew=slew, poll=poll):
                rows = self.discharge_drop(-705, lag, slew, poll)
                self.assertEqual(rows[1].cmd, 0)
                self.assertEqual((rows[2].ack, rows[2].ac), (0, 1670))
                zero = next(r for r in rows if abs(r.ac) <= 45 and r.ack == 0)
                start = next(r for r in rows if r.cmd > 0)
                self.assertGreater(start.tick, zero.ac_tick)
                self.assertLessEqual(abs(start.ac), 45)
                self.assertTrue(all(0 <= r.cmd <= 680 for r in rows[1:]), rows)
                for r in rows[-3:]:
                    self.assertEqual((r.grid, r.ac, r.ack, r.cmd), (-25, -680, 680, 680), rows)
