"""Offline regression checks for the actual Home Assistant control templates."""

import importlib.util
import math
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import jinja2
import yaml


RELEASE = Path(__file__).resolve().parents[1]


class StateMap(dict):
    def __missing__(self, key):
        return None

    def __call__(self, key):
        value = self[key]
        return value.state if value else "unknown"

    def attr(self, key, attribute):
        value = self[key]
        return value.attributes.get(attribute) if value else None


def as_function(macro):
    """Implement Home Assistant's callback convention for native macro results."""
    def call(*args, **kwargs):
        result = []
        macro(*args, **kwargs, returns=result.append)
        if len(result) != 1:
            raise AssertionError(f"Expected one result from {macro.name}: {result}")
        return result[0]

    return call


def control_environment(**globals_):
    def is_number(value):
        try:
            return math.isfinite(float(value))
        except (TypeError, ValueError):
            return False

    def as_timestamp(value, default=None):
        if isinstance(value, datetime):
            return value.timestamp()
        try:
            return datetime.fromisoformat(value).timestamp()
        except (TypeError, ValueError):
            return default

    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(RELEASE / "custom_templates"),
        extensions=["jinja2.ext.do", "jinja2.ext.loopcontrols"],
        undefined=jinja2.StrictUndefined,
    )
    env.filters["as_function"] = as_function
    env.globals.update(is_number=is_number, as_timestamp=as_timestamp, **globals_)
    return env


def control_template(**globals_):
    return control_environment(**globals_).get_template("vitapower_control.jinja").module


class ControlTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        module = control_template()
        cls.setpoint = staticmethod(as_function(module.setpoint))
        cls.discharge = staticmethod(as_function(module.discharge_request))
        cls.charge = staticmethod(as_function(module.charge_request))
        cls.peak = staticmethod(as_function(module.peak_watts))

    def test_nom_ignores_plan_export_and_reserve_recovery(self):
        # Base is the demand without the battery. The meter is already
        # affected by the AC power, so the AC reading must be added once.
        for base in (-4600, -960, -75, -74, -25, -1, 0, 49, 50, 803, 4600):
            for ac in (-2400, -15, 0, 760, 3200):
                for soc in (9.6, 15.2, 15.6, 20, 74, 95, 100):
                    for plan in (-3680, 0, 3680):
                        for cap in (0, 80, 2531, 3680):
                            actual = self.advice("nom", plan_w=plan, grid_w=base-ac,
                                ac_w=ac, minimum=15.2, soc=soc, charge_cap=cap,
                                discharge_cap=cap, export_w=3000, recovery=True, peak_w=2000)
                            expected = 0
                            if soc > 15.2 and base >= 50:
                                expected = -(min(cap, base)//10 * 10)
                            if soc < 95 and base <= -75:
                                expected = min(cap, -base-25, 3000)//10 * 10
                            self.assertEqual(actual, expected, (base, ac, soc, plan, cap))
        for grid in (-3000, 3000):
            for restriction in (dict(ev_limit_w=0), dict(ev_limit_w=3000), dict(amps=40)):
                self.assertEqual(self.advice("nom", grid_w=grid, **restriction), 0)
            self.assertEqual(abs(self.advice("nom", grid_w=grid, branch_amps=6)), 1380)
        self.assertEqual(self.advice("nom", grid_w=-800, inverter_volts=None), 0)
        self.assertEqual(self.advice("nom", grid_w=-800, charge_setting=535), 530)

    def test_nom_requires_fresh_own_zero_then_tracks_without_integral_windup(self):
        def request(grid, ac=0, prev=0, **changes):
            fb = dict(previous=prev, accepted=prev, meter_at=99, ac_at=99.5, ack_at=99, matched_at=95,
                      command_at=89, accepted_at=90, nom_since=85)
            return self.advice("nom", grid_w=grid, ac_w=ac, feedback=self.feedback(**{**fb, **changes}))
        for grid in (-800, 600):
            for fail in (dict(remote=False), dict(ack_at=91), dict(ack_at=101), dict(matched_at=None),
                         dict(matched_at=99), dict(matched_at=99.4), dict(matched_at=90),
                         dict(ac_at=97.4), dict(meter_at=97.4), dict(ac_at=97.5, meter_at=99.9),
                         dict(accepted_at=99), dict(nom_since=99.1), dict(accepted=60),
                         dict(accepted=-60), dict(ac=46), dict(ac=-46)):
                self.assertEqual(request(grid, **fail), 0, fail)
        self.assertEqual(request(-800), 770)
        self.assertEqual(request(600), -600)
        self.assertEqual(request(-30, -770, 770), 770)
        self.assertEqual(request(0, 600, -600), -600)
        self.assertEqual(request(260, -770, 770), 480)
        self.assertEqual(request(-270, 600, -600), -330)
        self.assertEqual(request(1300, -770, 770), 0)
        self.assertEqual(request(-1300, 600, -600), 0)
        self.assertEqual(request(200, 600, -600, nom_since=93), 0)
        self.assertEqual(request(200, 600, -600, accepted_at=98), -600)
        self.assertEqual(request(200, 600, -600, accepted=0), 0)
        self.assertEqual(request(200, 600, -600, accepted=0, command_at=99), -600)
        self.assertEqual(request(200, 600, -600), -800)
        self.assertEqual(request(600, 600, -600, matched_at=99.5), -600)
        self.assertEqual(request(-795, -770, 770, matched_at=99.5), 770)
        self.assertEqual(request(600, 600, -600, matched_at=None), -600)
        self.assertEqual(request(-700, -10, 700), 680)
        self.assertEqual(request(810, 50, -600), -600)
        self.assertEqual(request(12, 0, -500), -10)
        self.assertEqual(request(12), 0)

    def test_nom_replay_with_delayed_inverter_and_sun_breaks(self):
        # A one-second controller with three seconds of physical latency.
        demands = [-800, 600, 1200, 0, -2000, -80, 380, 15, -450, 0]
        history, prev, changed = [0]*3, 0, 50
        for step, base in enumerate(demands):
            for i in range(18):
                now = 100 + step*18 + i
                ac = -history[-3]
                grid = base-ac
                fb = self.feedback(previous=prev, accepted=prev, now_s=now, command_at=changed,
                    accepted_at=changed+0.2, ack_at=now-0.2, meter_at=now-0.3, ac_at=now-0.4,
                    matched_at=changed+3.5)
                cmd = self.advice("nom", grid_w=grid, ac_w=ac, feedback=fb)
                self.assertGreaterEqual(cmd * prev, 0)
                if cmd and not prev:
                    self.assertLessEqual(abs(ac), 45)
                self.assertLessEqual(cmd*base, 0)
                if prev != cmd:
                    changed = now
                prev = cmd
                history.append(cmd)
            if abs(base) >= 75:
                self.assertLessEqual(abs(grid), 34, (base, history[-18:]))
            if not base:
                self.assertEqual(cmd, 0)

    def test_nom_asynchronous_meter_and_ac_do_not_restart_or_count_old_power_twice(self):
        # Sweep sub-second poll offsets. The inverter responds after a delay,
        # AC polling is every 900 ms and the P1 telegram arrives every second.
        for delay in (1, 2.6, 3.2, 3.4, 3.8, 4.3, 4.8, 5.4):
            for p_lag in (0.05, 0.2, 0.5, 0.9):
                for a_lag in (0.05, 0.2, 0.5, 0.9):
                    for goal in (770, -800):
                        for initial in (0, -800 if goal == 770 else 770):
                            base = -800 if goal == 770 else 800
                            timeline = [(50, initial)]
                            matched = None if initial else 51

                            def measured(t):
                                return -next(v for start, v in reversed(timeline) if start+delay <= t)

                            for now in range(100, 125):
                                changed, prev = timeline[-1]
                                actime = now-((now-a_lag) % 0.9)
                                grid = base-measured(now-p_lag)
                                ac = measured(actime)
                                if abs(prev+ac) > 45:
                                    matched = None
                                elif matched is None:
                                    matched = actime
                                fb = self.feedback(previous=prev, accepted=prev, now_s=now, command_at=changed,
                                    accepted_at=changed+0.1, ack_at=now-0.2, meter_at=now-p_lag,
                                    ac_at=actime, matched_at=matched)
                                cmd = self.advice("nom", grid_w=grid, ac_w=ac, feedback=fb)
                                if cmd != prev:
                                    timeline.append((now, cmd))
                                    matched = None
                            self.assertEqual([v for _,v in timeline[1:]], [0, goal] if initial else [goal],
                                             (delay, p_lag, a_lag, initial, goal, timeline))

    def test_nom_never_extends_mixed_pair_on_loss_of_limits_or_real_reversal(self):
        for prev, grid in ((-800, 0), (770, -30)):
            fb = self.feedback(previous=prev, accepted=prev, now_s=100, command_at=96,
                               accepted_at=96.2, ac_at=99.2, meter_at=99.8, ack_at=99)
            self.assertEqual(self.advice("nom", grid_w=grid, feedback=fb), prev)
            for stop in (dict(charge_cap=0,discharge_cap=0), dict(ev_limit_w=300),
                         dict(soc=95 if prev>0 else 10)):
                self.assertEqual(self.advice("nom", grid_w=grid, feedback=fb, **stop), 0)
            self.assertEqual(self.advice("nom", grid_w=600 if prev>0 else -600, feedback=fb), 0)
            self.assertEqual(self.advice("nom", grid_w=grid, feedback=dict(fb,now_s=103,ac_at=102.2,meter_at=102.8)), 0)

    def test_idle_peak_follows_only_the_extra_demand(self):
        row = dict(power_w=0, lookahead=True, forecast_net_w=300)
        def watts(grid, ac, active=False, offset=0, slot=row):
            return self.peak(slot, dict(value=grid, at=100), dict(value=ac, at=100-offset), active)
        self.assertEqual(watts(799, 0), 0)
        self.assertEqual(watts(800, 0), 500)
        self.assertEqual(watts(2100, 0), 1800)
        self.assertEqual(watts(300, 1800, True), 1800)
        self.assertEqual(watts(300, 250, True), 250)
        self.assertEqual(watts(-1500, 1800, True), 0)
        self.assertEqual(watts(2100, 0, offset=6), 0)
        self.assertEqual(watts(2100, 0, slot=dict(row, power_w=1000)), 0)
        self.assertEqual(watts(2100, 0, slot=None), 0)
        self.assertEqual(self.advice("peak", grid_w=2100, peak_w=1800), -1800)
        self.assertEqual(self.advice("peak", grid_w=2100, peak_w=1800, discharge_cap=600), -600)
        self.assertEqual(self.advice("peak", grid_w=2100, peak_w=1800, soc=10), 0)
        self.assertEqual(self.advice("standby", grid_w=2100, peak_w=1800), 0)

    def advice(self, band, **overrides):
        values = dict(
            plan_w=2000, grid_w=500, ac_w=0, volts=230, amps=3,
            charge_cap=3000, discharge_cap=3000, charge_setting=3000,
            branch_amps=16, house_amps=25, soc=50, minimum=10, maximum=95, inverter_volts=230,
        )
        values.update(overrides)
        return self.setpoint(band, **values)

    def feedback(self, **overrides):
        # Accepted commands use the writable control's sign, opposite AC telemetry.
        values = dict(previous=-500, accepted=-500, remote=True,
                      command_at=60, accepted_at=65, ac_at=90, meter_at=97,
                      now_s=100, charging_since=None)
        values.update(overrides)
        return values

    def test_low_band_never_requests_grid_export(self):
        self.assertEqual(self.advice("low"), 2000)
        self.assertEqual(self.advice("low", plan_w=-500), 0)

    def test_middle_band_only_uses_measured_surplus(self):
        self.assertEqual(self.advice("middle"), 0)
        # Inverter is currently DISCHARGING 400 W, meter reads 900 W export:
        # just 500 W of surplus would remain with the battery idle.
        advised = self.advice("middle", grid_w=-900, ac_w=400, amps=4)
        self.assertGreater(advised, 0)
        self.assertLessEqual(advised, 500)
        self.assertEqual(advised % 10, 0)

    def test_high_band_covers_demand_without_scheduling_export(self):
        self.assertEqual(self.advice("high", grid_w=193, ac_w=302), -490)
        self.assertEqual(self.advice("high", grid_w=-800, ac_w=200, amps=4), 0)

    def test_soc_cutoffs_apply_to_manual_and_automatic_modes(self):
        for mode in ["manual_charge", "low", "middle"]:
            with self.subTest(mode=mode):
                self.assertEqual(self.advice(mode, soc=95, grid_w=-800, amps=4), 0)
        self.assertEqual(self.advice("high", soc=10), 0)
        self.assertEqual(self.advice("standby", grid_w=-800, amps=4), 0)

    def test_charge_direction_respects_bms_and_branch(self):
        self.assertEqual(self.advice("manual_charge", charge_cap=477), 470)
        self.assertEqual(self.advice("manual_charge", branch_amps=3), 690)
        self.assertEqual(self.advice("low", charge_setting=643), 640)
        self.assertEqual(self.advice("manual_charge", charge_cap=0), 0)

    def test_opt_in_full_power_and_lower_voltage_with_household_load(self):
        args = dict(plan_w=3680, charge_cap=4000, charge_setting=3680, amps=500/230)
        self.assertEqual(self.advice("low", **args), 3680)
        self.assertEqual(self.advice("low", inverter_volts=222, **args), 3550)
        self.assertEqual(self.advice("low", volts=220, **args), 3520)
        self.assertEqual(self.advice("low", **(args | {"grid_w":4000,"amps":4000/230})), 1630)
        self.assertEqual(self.advice("low", **(args | {"grid_w":5800,"amps":5800/230})), 0)

    def test_discharge_direction_respects_bms_and_branch(self):
        self.assertEqual(self.advice("high", grid_w=2800, amps=13, discharge_cap=499), -490)
        self.assertEqual(self.advice("high", grid_w=2800, amps=13, branch_amps=3), -690)
        self.assertEqual(self.advice("high", discharge_cap=0), 0)

    def test_export_targets_total_meter_flow_and_respects_hardware_limits(self):
        self.assertEqual(self.advice("sale", export_w=600, grid_w=400), -1000)
        self.assertEqual(self.advice("sale", export_w=600, grid_w=-350), -250)
        self.assertEqual(self.advice("sale", export_w=600, grid_w=-800), 0)
        self.assertEqual(self.advice("sale", export_w=3000, branch_amps=3), -690)
        self.assertEqual(self.advice("sale", export_w=3000, discharge_cap=220), -220)
        self.assertEqual(self.advice("sale", export_w=3000, soc=10), 0)
        self.assertEqual(self.advice("economic_house", plan_w=-300, grid_w=800), -800)
        self.assertEqual(self.advice("economic_house", plan_w=-213, grid_w=82, ac_w=209), -290)
        self.assertEqual(self.advice("economic_house", plan_w=-300, grid_w=-500), 0)
        self.assertEqual(self.advice("economic_charge", plan_w=600), 600)

    def test_main_current_budget_accounts_for_reactive_current(self):
        # At 9 A with only 500 W active, less charging current remains than a
        # real-power-only calculation would suggest on a 10 A main connection.
        reference = self.advice("manual_charge", house_amps=10)
        loaded = self.advice("manual_charge", house_amps=10, amps=9)
        self.assertGreater(loaded, 0)
        self.assertLess(loaded, reference)
        self.assertEqual(self.advice("manual_charge", house_amps=10, amps=12), 0)
        self.assertEqual(self.advice("manual_charge", house_amps=10, amps=12, grid_w=2700), 0)

    def test_charge_takeover_uses_the_writer_step_for_every_integer_plan(self):
        # Issue 47. Re-evaluate while dispatch is still off and the accepted
        # setpoint is still zero, including after the number has been written.
        for watts in range(3681):
            previous = 0
            for _ in range(2):
                fb = self.feedback(previous=previous, accepted=0, remote=False)
                previous = self.advice("economic_charge", plan_w=watts, charge_setting=3680,
                                       charge_cap=3680, feedback=fb)
                self.assertEqual(previous, watts // 10 * 10, watts)
        fb = self.feedback(previous=70, accepted=0, remote=False)
        self.assertEqual(self.advice("economic_charge", plan_w=80, feedback=fb), 0)
        self.assertEqual(self.advice("economic_charge", plan_w=78, charge_cap=69, feedback=fb), 60)
        self.assertEqual(self.advice("economic_charge", plan_w=78, soc=95, feedback=fb), 0)

    def test_ev_limit_never_widens_a_live_charge_and_cannot_recreate_issue_47(self):
        for ceiling in range(3681):
            previous = 0
            for _ in range(2):
                fb = self.feedback(previous=previous, accepted=0, remote=False)
                previous = self.advice("economic_charge", plan_w=3680, charge_setting=3680,
                                       charge_cap=3680, feedback=fb, ev_limit_w=ceiling)
                self.assertEqual(previous, ceiling // 10 * 10, ceiling)
        # An EV ceiling must not reduce the ordinary P1 margin and so raise
        # the final command. Re-evaluate under load as well as at takeover.
        for grid in (0, 3000, 4500, 5200, 5800):
            args = dict(grid_w=grid, amps=grid/230, ac_w=-500, plan_w=2997,
                        feedback=self.feedback(previous=500, accepted=500))
            normal = self.advice("economic_charge", **args)
            for ceiling in (0, 77, 503, 900, 1300, 2200, 2900, 3680):
                with self.subTest(grid=grid, ceiling=ceiling):
                    self.assertEqual(self.advice("economic_charge", ev_limit_w=ceiling, **args),
                                     min(normal, ceiling // 10 * 10))

    def test_charge_reduction_is_not_reversed_by_an_older_ac_sample(self):
        # A load step was followed by a 3220 W command. P1 already sees the
        # reduction, while the five-second AC sample still says 3590 W charge.
        fb = self.feedback(previous=3220, accepted=3220, command_at=97.3,
                           accepted_at=99, ac_at=95.7, meter_at=100, now_s=100.3)
        args = dict(plan_w=3680, charge_cap=3680, charge_setting=3680,
                    grid_w=5632, ac_w=-3590, amps=24.605, volts=228.9,
                    inverter_volts=228.9, feedback=fb)
        for band in ("low", "manual_charge", "economic_charge"):
            with self.subTest(band=band):
                self.assertGreater(self.advice(band, **(args | {"feedback":None})), 3220)
                self.assertEqual(self.advice(band, **args), 3220)
        self.assertEqual(self.charge(3100, -350, -3590, fb), 3100)
        self.assertEqual(self.charge(800, -2500, -3590, fb), 800)
        self.assertEqual(self.charge(0, -5000, -3590, fb), 0)

    def test_charge_increase_requires_ack_actual_power_and_caught_up_meter(self):
        fb = self.feedback(previous=3100, accepted=3100)
        self.assertEqual(self.charge(3680, 125, -3100, fb), 3225)
        self.assertEqual(self.charge(3680, -5, -3100, fb), 3100)
        for changes in (dict(accepted=3200), dict(ac_at=59), dict(meter_at=66),
                        dict(command_at=95, accepted_at=96, ac_at=99, meter_at=100)):
            with self.subTest(changes=changes):
                self.assertEqual(self.charge(3680, 500, -3100, fb | changes), 3100)
        self.assertEqual(self.charge(3680, 500, -3400, fb), 3100)
        self.assertEqual(self.charge(2500, 500, -3400, fb), 2500)
        self.assertEqual(self.charge(3680, 500, -3100, fb | dict(remote=False)), 0)
        initial = fb | dict(previous=0, accepted=0, remote=False)
        self.assertEqual(self.charge(2500, 5000, 0, initial), 2500)
        self.assertEqual(self.charge(2500, 5000, 0, initial | dict(accepted=100)), 0)

    def test_charge_feedback_settles_a_sudden_house_load_with_delayed_polls(self):
        # Closed loop using the real macro: slow inverter, five-second AC/ACK,
        # and two seconds P1 telegram latency. No electrical limit is relaxed.
        def simulate():
            request = accepted = actual = 3600.0
            command_at = accepted_at = 0.0
            sampled_ac = -actual
            ac_at = 0.0
            samples = []
            confirmed_at = 0
            longest_unconfirmed = 0
            for t in range(1, 161):
                actual += (request-actual) * 0.25
                house = 320 if t < 20 else 2366
                grid = house+actual
                samples.append(grid)
                if t % 5 == 0:
                    sampled_ac, ac_at = -actual, t
                    if accepted != request:
                        accepted, accepted_at = request, t
                meter = samples[max(0,len(samples)-3)]
                fb = dict(previous=request, accepted=accepted, remote=True,
                          command_at=command_at, accepted_at=accepted_at,
                          ac_at=ac_at, meter_at=t, now_s=t, charging_since=None)
                target = self.advice("economic_charge", plan_w=3680,
                    charge_setting=3680, charge_cap=3680, grid_w=meter,
                    ac_w=sampled_ac, amps=meter/228.7, volts=228.7,
                    inverter_volts=228.7, feedback=fb)
                if target != request:
                    request, command_at = target, t
                if accepted == request:
                    confirmed_at = t
                longest_unconfirmed = max(longest_unconfirmed,t-confirmed_at)
            return samples, longest_unconfirmed
        after, unconfirmed = simulate()
        self.assertGreater(max(after[20:30]), 25*228.7)
        self.assertLessEqual(max(after[50:]), 24.5*228.7+20)
        self.assertLess(unconfirmed, 30)

    def test_remote_inactive_or_old_unconfirmed_request_blocks_discharge(self):
        self.assertEqual(self.discharge(800, 1000, 300, 500, self.feedback(remote=False)), 0)
        self.assertEqual(self.discharge(800, 1000, 300, 500, self.feedback(accepted=-200)), 0)

    def test_unsettled_increase_holds_and_pre_command_ac_allows_export_reduction(self):
        fb = self.feedback(ac_at=97, meter_at=97, command_at=94, accepted_at=95)
        self.assertEqual(self.discharge(800, 1000, 300, 210, fb), 500)
        # A post-command AC poll with a lagging P1 telegram is not a second
        # observation of the load. A retained pre-command AC anchor is.
        self.assertEqual(self.discharge(280, 1000, -220, 500, fb), 500)
        self.assertEqual(self.discharge(280, 1000, -220, 500, fb | dict(ac_at=93)), 280)
        self.assertEqual(self.discharge(280, 1000, -220, 500, fb | dict(meter_at=100.2)), 280)

    def test_settled_increase_can_use_only_new_import(self):
        self.assertEqual(self.discharge(1200, 1000, 200, 500, self.feedback()), 700)

    def test_stalled_discharge_replays_measured_evening_pairs(self):
        # Replay each observation independently with a long-running ACK.
        # The third pair uses simultaneous samples to test the zero-skew boundary.
        for previous, grid, ac, skew, expected in (
            (1290, 570, -15, .080, 550),
            (2580, 558, -14, -.530, 540),
            (730, 694, -15, 0, 670),
            (730, 705, -17, -.301, 680),
        ):
            for band in ("economic_house", "high"):
                with self.subTest(previous=previous, grid=grid, band=band):
                    fb = self.feedback(previous=-previous, accepted=-previous, ack_at=99,
                                       meter_at=99+skew, ac_at=99)
                    self.assertEqual(self.advice(band, plan_w=-previous, grid_w=grid, ac_w=ac,
                                                 soc=20.4, minimum=15.2, feedback=fb), -expected)

    def test_stall_trim_requires_fresh_coherent_post_response_pair_and_ack(self):
        fb = self.feedback(previous=-2580, accepted=-2580, command_at=83, accepted_at=84,
                           meter_at=99, ac_at=99, ack_at=99)

        def request(**changes):
            return self.advice("economic_house", grid_w=558, ac_w=-14, feedback=fb | changes)

        self.assertEqual(request(), -540)
        self.assertEqual(request(remote=False), 0)
        self.assertEqual(request(accepted=-1290), 0)
        for changes in (
            dict(command_at=84.01), dict(accepted_at=84.01),
            dict(ack_at=None), dict(ack_at=91), dict(ack_at=101),
            dict(meter_at=97, ac_at=97, accepted_at=79, command_at=78),
            dict(meter_at=100, ac_at=97.9, accepted_at=79, command_at=78),
            dict(meter_at=100.1), dict(ac_at=100.1),
        ):
            with self.subTest(changes=changes):
                self.assertEqual(request(**changes), -2580)
        self.assertEqual(request(meter_at=100, ac_at=98, accepted_at=79, command_at=78), -540)

    def test_stall_trim_is_absolute_downward_only_and_preserves_limits(self):
        fb = self.feedback(previous=-730, accepted=-730, meter_at=99, ac_at=99, ack_at=99)

        def request(grid, ac=-15, **changes):
            return self.advice("economic_house", grid_w=grid, ac_w=ac, feedback=fb, **changes)

        self.assertEqual(request(1800), -730)  # No increase from an ACK alone.
        self.assertEqual(request(720), -730)   # Ignore 25 W of noise.
        self.assertEqual(request(715), -700)
        self.assertEqual(request(300, ac=46), -730)  # Partial response is not idle.
        self.assertEqual(request(300, ac=-46), -730)
        self.assertEqual(request(600, discharge_cap=250), -250)
        self.assertEqual(request(600, soc=10), 0)
        self.assertEqual(request(600, amps=30), 0)
        self.assertEqual(request(600, ev_limit_w=1200), 0)
        self.assertEqual(request(10), 0)
        self.assertEqual(request(694), -670)
        fb.update(previous=-670, accepted=-670, command_at=97, accepted_at=98)
        self.assertEqual(request(350), -670)  # A trim starts its own observation.
        fb.update(now_s=120, meter_at=119, ac_at=119, ack_at=119)
        self.assertEqual(request(694), -670)  # Same demand, no cumulative subtraction.
        self.assertEqual(request(705), -670)
        self.assertEqual(request(350), -330)

    def test_stall_trim_respects_peak_forecast_stop_and_sale(self):
        fb = self.feedback(previous=-1290, accepted=-1290, meter_at=99, ac_at=99, ack_at=99)
        row = dict(lookahead=True, power_w=0, forecast_net_w=300)
        for plan in (0, 500):
            for grid, expected in ((570, 255), (2500, 1290), (415, 0)):
                self.assertEqual(self.peak(row | dict(power_w=plan), dict(value=grid, at=99),
                                           dict(value=-15, at=99), True, feedback=fb), expected)
        self.assertEqual(self.advice("sale", grid_w=570, ac_w=-15, feedback=fb, export_w=1500), -1290)

    def test_charge_to_discharge_reversal_requires_valid_ac_confirmation(self):
        fb = self.feedback(previous=1380, accepted=1380, command_at=95,
                           accepted_at=96, ac_at=98, meter_at=99, charging_since=75)
        self.assertEqual(self.discharge(480, 3000, 1860, -1380, fb), 480)
        self.assertEqual(self.discharge(480, 3000, 1860, -1100, fb), 0)
        fb["charging_since"] = 98
        self.assertEqual(self.discharge(480, 3000, 1860, -1380, fb), 0)


class SampleTest(unittest.TestCase):
    def setUp(self):
        self.quarter = 1_700_000_000 // 900 * 900
        self.now_s = self.quarter + 90
        to_dt = lambda t: datetime.fromtimestamp(t, timezone.utc)
        self.session = to_dt(self.quarter-300).isoformat()
        self.plan = {
            "valid": True, "session_id": self.session,
            "solve_started_at": to_dt(self.now_s-20).isoformat(),
            "generated_at": to_dt(self.now_s-15).isoformat(), "valid_until": to_dt(self.quarter+900).isoformat(),
            "price_source": "Nord Pool", "prices_updated_at": to_dt(self.now_s-30).isoformat(),
            "slots": [{"start": self.quarter, "end": self.quarter+900, "band": "low", "power_w": 800}],
        }
        def state(value, attrs=None):
            return SimpleNamespace(state=value, attributes=attrs or {}, last_changed=to_dt(self.now_s-30),
                                   last_updated=to_dt(self.now_s-30))
        self.frame = StateMap({
            "input_text.vp_plan_session": state(self.session),
            "input_text.vp_release_session": state(self.session),
            "input_select.vp_price_source": state("Nord Pool"),
            "input_select.vp_mode": state("Automatisch"),
            "input_boolean.vp_control_enabled": state("on"),
            "sensor.vp_prices": state("96", {"source": "Nord Pool"}),
            "sensor.vp_plan": state("ready", self.plan),
        })
        for key, value, unit in [("grid_power", 800, "W"), ("voltage", 230, "V"), ("grid_current", 4, "A")]:
            self.frame["sensor.vp_" + key] = SimpleNamespace(
                state=str(value),
                attributes={"source_reported_ts": self.now_s - 1, "unit_of_measurement": unit},
            )
        module = control_template(state_attr=self.frame.attr, states=self.frame)
        self.row = as_function(module.plan_row)
        self.p1 = as_function(module.p1)

    def test_manual_export_expires_at_quarter_and_respects_buffer_and_real_soc_minimum(self):
        at = self.now_s
        dt = lambda t: datetime.fromtimestamp(t, timezone.utc)
        module = control_template(state_attr=self.frame.attr, states=self.frame, as_local=lambda d:d, as_datetime=dt)
        watts = as_function(module.sale_watts)
        row = {"lookahead":True, "power_w":0, "sale":{"floor_pct":50, "house_reserve_pct":30,
               "ac_wh_per_pct":72, "automatic":True}}
        def set_state(key, value, changed=at-20):
            self.frame[key] = SimpleNamespace(state=value, last_changed=dt(changed), attributes={})
        set_state("input_select.vp_mode", "Verkopen")
        set_state("input_text.vp_kookstatus", "")
        set_state("input_select.vp_netverkoop", "Alleen met knop")
        set_state("input_button.vp_netexport_kwartier", dt(at-1).isoformat())
        self.assertEqual(watts(row,55,10,at), 5*72*4)
        self.assertEqual(watts(row,55,25,at), 0)
        self.assertEqual(watts(row,49,10,at), 0)
        self.assertEqual(watts(row,55,10,self.quarter+900), 0)
        set_state("input_select.vp_netverkoop", "Uit")
        self.assertEqual(watts(row,80,10,at), 0)
        set_state("input_select.vp_mode", "Automatisch")
        set_state("input_select.vp_netverkoop", "Automatisch na koken")
        set_state("input_button.vp_netexport_kwartier", dt(at-3600).isoformat())
        self.assertEqual(watts(row,55,10,at), 0)
        set_state("input_button.vp_koken_klaar", dt(at-2).isoformat())
        self.assertGreater(watts(row,55,10,at), 0)
        row["sale"]["automatic"] = False
        self.assertEqual(watts(row,55,10,at), 0)
        row["sale"]["automatic"] = True
        set_state("input_text.vp_kookstatus", "binary_sensor.koken")
        set_state("binary_sensor.koken", "on")
        self.assertEqual(watts(row,55,10,at), 0)
        set_state("binary_sensor.koken", "unavailable")
        self.assertEqual(watts(row,55,10,at), 0)
        set_state("binary_sensor.koken", "off", at-400)
        self.assertGreater(watts(row,55,10,at), 0)
        self.assertEqual(watts(row,55,10,at+86400), 0)

    def test_energy_life_edit_invalidates_an_older_plan(self):
        for direction in ("charge", "discharge"):
            with self.subTest(direction=direction):
                entity = f"input_number.vp_app_{direction}_limit_w"
                self.frame[entity] = SimpleNamespace(state="0", last_changed=datetime.fromtimestamp(self.now_s-30, timezone.utc))
                self.assertIsNotNone(self.row(self.now_s, physical=True))
                self.frame[entity].state = "3200"
                self.frame[entity].last_changed = datetime.fromtimestamp(self.now_s-1, timezone.utc)
                self.assertIsNone(self.row(self.now_s, physical=True))
                self.assertIsNone(self.row(self.now_s))
                del self.frame[entity]

    def test_stale_future_and_half_open_plan_windows(self):
        self.assertEqual(self.row(self.now_s)["power_w"], 800)
        self.assertIsNone(self.row(self.now_s - 16))
        self.assertIsNone(self.row(self.now_s + 900))
        self.plan["generated_at"] = datetime.fromtimestamp(self.now_s-1200, timezone.utc).isoformat()
        self.assertIsNone(self.row(self.now_s))
        self.plan["generated_at"] = datetime.fromtimestamp(self.now_s+10, timezone.utc).isoformat()
        self.assertIsNone(self.row(self.now_s))

    def test_overlapping_and_broken_plan_rows(self):
        self.plan["slots"] *= 2
        self.assertIsNone(self.row(self.now_s))
        self.plan["slots"].pop()
        self.plan["slots"][0]["band"] = "unexpected"
        self.assertIsNone(self.row(self.now_s))
        self.plan["slots"][0].update(band="high", power_w="unknown")
        self.assertIsNone(self.row(self.now_s))

    def prepare_handover(self):
        to_dt = lambda t: datetime.fromtimestamp(t,timezone.utc)
        start = self.quarter+870
        self.plan.update(solve_started_at=to_dt(start).isoformat(),
                         generated_at=to_dt(start+1).isoformat())
        self.plan["slots"].append({"start":self.quarter+900,"end":self.quarter+1800,
                                   "band":"high","power_w":-400})
        return self.quarter+900

    def test_prepared_next_row_bridges_only_first_minute(self):
        edge = self.prepare_handover()
        self.assertEqual(self.row(edge,physical=True)["power_w"],800)
        self.assertEqual(self.row(edge+59.999,physical=True)["power_w"],800)
        self.assertIsNone(self.row(edge+60,physical=True))
        self.assertIsNone(self.row(edge+900,physical=True))
        # A failed prefetch may leave an earlier valid solve from this quarter.
        self.plan["solve_started_at"] = datetime.fromtimestamp(edge-300,timezone.utc).isoformat()
        self.assertEqual(self.row(edge,physical=True)["power_w"],800)
        self.plan["solve_started_at"] = datetime.fromtimestamp(edge-901,timezone.utc).isoformat()
        self.assertIsNone(self.row(edge,physical=True))

    def test_handover_keeps_running_intent_until_current_quarter_plan_is_ready(self):
        edge = self.prepare_handover()
        previous, following = self.plan["slots"]
        for running, proposed in ((1380, 0), (0, 3680), (-450, 0), (1380, -450)):
            with self.subTest(running=running, proposed=proposed):
                previous["power_w"] = running
                following["power_w"] = proposed
                self.assertEqual(self.row(edge+2,physical=True)["power_w"], running)
        # A completed calculation for the new quarter takes effect immediately.
        self.plan.update(solve_started_at=datetime.fromtimestamp(edge+2,timezone.utc).isoformat(),
                         generated_at=datetime.fromtimestamp(edge+3,timezone.utc).isoformat(),
                         valid_until=datetime.fromtimestamp(edge+900,timezone.utc).isoformat())
        self.assertEqual(self.row(edge+3,physical=True)["power_w"], -450)

    def test_handover_rejects_missing_or_ambiguous_previous_and_following_rows(self):
        edge = self.prepare_handover()
        original = list(self.plan["slots"])
        for rows in ([original[0]], [original[1]], [*original,dict(original[0])],
                     [*original,dict(original[1])], [original[0],dict(original[1],band="bad")]):
            with self.subTest(rows=rows):
                self.plan["slots"] = rows
                self.assertIsNone(self.row(edge,physical=True))
        self.plan["slots"] = original

    def test_handover_requires_same_inputs_one_row_and_live_session(self):
        edge = self.prepare_handover()
        self.assertIsNotNone(self.row(edge,physical=True))
        self.plan["slots"].append(dict(self.plan["slots"][-1]))
        self.assertIsNone(self.row(edge,physical=True))
        self.plan["slots"].pop()
        for entity in ("input_number.vp_charge_limit_w","input_select.vp_strategy"):
            self.frame[entity] = SimpleNamespace(state="1000",last_changed=datetime.fromtimestamp(edge-1,timezone.utc))
            self.assertIsNone(self.row(edge,physical=True))
            del self.frame[entity]
        prices = self.frame["sensor.vp_prices"]
        saved = prices.last_updated
        prices.last_updated = datetime.fromtimestamp(edge-1,timezone.utc)
        self.assertIsNone(self.row(edge,physical=True))
        prices.last_updated = saved
        self.frame["sensor.vp_plan"].state = "invalid"
        self.assertIsNone(self.row(edge,physical=True))

    def test_supplier_change_invalidates_old_plan_and_price_feed(self):
        self.frame["input_select.vp_price_source"].state = "Tibber"
        self.assertIsNone(self.row(self.now_s))
        self.frame["sensor.vp_prices"].attributes["source"] = "Tibber"
        self.assertIsNone(self.row(self.now_s))
        self.plan["price_source"] = "Tibber"
        self.assertEqual(self.row(self.now_s)["band"], "low")
        self.frame["sensor.vp_prices"].state = "0"
        self.assertIsNone(self.row(self.now_s))

    def test_same_supplier_requires_the_exact_current_price_revision(self):
        prices = self.frame["sensor.vp_prices"]
        self.assertIsNotNone(self.row(self.now_s, physical=True))
        for offset in [-1, 1]:
            prices.last_updated = datetime.fromtimestamp(self.now_s-30+offset, timezone.utc)
            self.assertIsNone(self.row(self.now_s, physical=True))
        self.plan.pop("prices_updated_at")
        self.assertIsNone(self.row(self.now_s))

    def test_auto_refuses_different_session_and_pre_quarter_solve(self):
        self.assertIsNotNone(self.row(self.now_s, physical=True))
        self.plan["session_id"] = "old-boot"
        self.assertIsNone(self.row(self.now_s))
        self.plan["session_id"] = self.session
        self.plan["solve_started_at"] = datetime.fromtimestamp(self.quarter-1, timezone.utc).isoformat()
        self.assertIsNone(self.row(self.now_s))

    def test_unavailable_restored_or_replaced_inputs_and_stopping_session(self):
        for entity in ["sensor.vp_plan", "sensor.vp_prices", "input_text.vp_plan_session"]:
            with self.subTest(entity=entity):
                self.frame[entity].attributes["restored"] = True
                self.assertIsNone(self.row(self.now_s))
                del self.frame[entity].attributes["restored"]
        self.frame["sensor.vp_plan"].state = "unavailable"
        self.assertIsNone(self.row(self.now_s))
        self.frame["sensor.vp_plan"].state = "ready"
        self.frame["sensor.vp_prices"].last_updated = datetime.fromtimestamp(self.now_s-10, timezone.utc)
        self.assertIsNone(self.row(self.now_s))
        self.frame["input_text.vp_plan_session"].state = "stopped"
        self.assertIsNone(self.row(self.now_s))

    def test_pre_release_and_pre_enable_plan_permitted_in_shadow_only(self):
        for entity in ["input_select.vp_mode", "input_boolean.vp_control_enabled", "input_text.vp_release_session"]:
            with self.subTest(entity=entity):
                saved = self.frame[entity].last_changed
                self.frame[entity].last_changed = datetime.fromtimestamp(self.now_s-5, timezone.utc)
                self.assertIsNotNone(self.row(self.now_s))
                self.assertIsNone(self.row(self.now_s, physical=True))
                self.frame[entity].last_changed = saved

    def test_p1_rejects_stale_source_and_skewed_telegrams(self):
        self.assertEqual(self.p1({}, self.now_s)["grid"], 800)
        self.assertIsNone(self.p1({}, self.now_s + 20))
        self.frame["sensor.vp_voltage"].attributes["source_reported_ts"] -= 1
        self.assertIsNone(self.p1({}, self.now_s))

    def test_same_response_lagged_total_is_rejected_but_matching_l1_is_accepted(self):
        # Observed one-phase HomeWizard JSON: total is the preceding L1 sample.
        # Equal HA timestamps must not bypass the existing electrical consistency check.
        for total, phase, volts, amps in ((1179,715,230,3.109), (1656,1179,229.7,5.133),
                                         (715,312,230.4,1.354), (1591,1140,229.7,4.963)):
            with self.subTest(total=total):
                self.frame["sensor.vp_voltage"].state = str(volts)
                self.frame["sensor.vp_grid_current"].state = str(amps)
                self.frame["sensor.vp_grid_power"].state = str(total)
                self.assertIsNone(self.p1({},self.now_s))
                self.frame["sensor.vp_grid_power"].state = str(phase)
                self.assertEqual(self.p1({},self.now_s)["grid"],phase)

    def test_p1_rejects_restored_or_inconsistent_data(self):
        self.frame["sensor.vp_voltage"].attributes["restored"] = True
        self.assertIsNone(self.p1({}, self.now_s))
        del self.frame["sensor.vp_voltage"].attributes["restored"]
        self.frame["sensor.vp_grid_power"].state = "8000"
        self.assertIsNone(self.p1({}, self.now_s))


class CommissioningTest(unittest.TestCase):
    def setUp(self):
        self.now_s = 1_700_000_000
        self.states = StateMap()
        self.hw = {"installation_profile": "fixed_8"}
        stamp = datetime.fromtimestamp(self.now_s - 1, timezone.utc)

        def add(entity_id, value, unit=None, **attrs):
            self.states[entity_id] = SimpleNamespace(
                state=str(value), last_reported=stamp, last_changed=stamp,
                attributes=dict(unit_of_measurement=unit, **attrs),
            )

        self.add = add
        for key, val, unit in [("charge_limit", 3000, "W"), ("charge_ac_limit", 2800, "W"),
                               ("discharge_limit", 3000, "W"), ("discharge_ac_limit", 2800, "W"),
                               ("soc_min", 10, "%"), ("soc_max", 95, "%"), ("inverter_voltage", 230, "V")]:
            self.hw[key] = "sensor.test_" + key
            add(self.hw[key], val, unit)
        for key in ["battery_fault", "battery_warning", "inverter_fault", "system_fault", "remote_active"]:
            self.hw[key] = "binary_sensor.test_" + key
            add(self.hw[key], "off")
        self.hw.update(writer_number="number.test_watts", writer_select="select.test_mode",
                       release_option="auto", remote_option="on")
        add(self.hw["writer_number"], 0, "W", min=-3000, max=3000, step=1, opstartbeveiliging=1)
        add(self.hw["writer_select"], "auto", options=["auto", "on"])
        for key, value, unit in [("grid_power", 800, "W"), ("voltage", 230, "V"), ("grid_current", 4, "A"),
                                 ("soc", 50, "%"), ("battery_power", 0, "W"), ("confirmed_setpoint", 0, "W")]:
            add("sensor.vp_" + key, value, unit, source_reported_ts=stamp.timestamp())
        for key, value in [("charge_limit_w", 1000), ("discharge_limit_w", 1000),
                           ("branch_limit_a", 6), ("main_limit_a", 25)]:
            add("input_number.vp_" + key, value)
        add("input_select.vp_mode", "Laden")

        sid = datetime.fromtimestamp(self.now_s-40, timezone.utc).isoformat()
        add("input_text.vp_plan_session", sid)
        add("input_text.vp_release_session", sid)
        add("input_boolean.vp_control_enabled", "on")
        add("input_boolean.vp_control_paused", "off")
        self.status_id = "sensor.renamed_vitapower_status"
        self.status_entities = [self.status_id]
        self.entry_info = {"domain": "vitapower_setup", "state": "loaded"}
        add(self.status_id, "gereed", confirmed_profile="fixed_8", checks=[])
        module = control_template(
            states=self.states, state_attr=self.states.attr,
            integration_entities=lambda domain: self.status_entities if domain == "vitapower_setup" else [],
            device_id=lambda eid: "observations" if eid.startswith("sensor.read_only_") else None,
            config_entry_id=lambda eid: "setup_entry" if eid == self.status_id else None,
            config_entry_attr=lambda entry, key: self.entry_info[key] if entry == "setup_entry" else None,
        )
        self.current = as_function(module.current)
        self.nom_tracking = as_function(module.nom_tracking)
        self.neutral = as_function(module.neutral)
        self.permitted = as_function(module.permitted)
        self.manual_intent = as_function(module.manual_intent)
        self.recovery_healthy = as_function(module.recovery_healthy)
        self.recovery_allowed = as_function(module.recovery_allowed)

    def prepare_recovery(self):
        self.states["input_boolean.vp_control_paused"].state = "on"
        self.states["input_boolean.vp_control_paused"].last_changed = datetime.fromtimestamp(self.now_s-35, timezone.utc)
        self.states["input_boolean.vp_control_enabled"].last_changed = datetime.fromtimestamp(self.now_s-50, timezone.utc)
        self.add("input_boolean.vp_remote_owned", "off")
        self.add("automation.vp_regulate", "on")
        self.add("input_datetime.vp_control_recovery_after", "past", timestamp=self.now_s-1)
        self.add("binary_sensor.vp_control_recovery_ready", "on")
        self.states["binary_sensor.vp_control_recovery_ready"].last_changed = datetime.fromtimestamp(self.now_s-25, timezone.utc)

    def test_healthy_recovery_does_not_bypass_the_physical_pause(self):
        self.prepare_recovery()
        self.assertTrue(self.recovery_healthy(self.hw,self.now_s))
        self.assertTrue(self.recovery_allowed(self.hw,self.now_s))
        self.assertFalse(self.permitted(self.hw,self.now_s,"Laden",None,1000,self.now_s))
        self.states["input_boolean.vp_control_paused"].state = "off"
        self.assertTrue(self.permitted(self.hw,self.now_s,"Laden",None,1000,self.now_s))

    def test_recovery_rechecks_manual_stop_driver_release_and_live_safety(self):
        self.prepare_recovery()
        for entity, rejected in [("input_boolean.vp_control_enabled","off"),
                                 ("input_boolean.vp_remote_owned","on"),
                                 ("automation.vp_regulate","off"),
                                 (self.hw["remote_active"],"on"),
                                 (self.hw["writer_number"],"1000"),
                                 ("sensor.vp_confirmed_setpoint","1000"),
                                 (self.hw["battery_fault"],"on"),
                                 (self.hw["battery_warning"],"unavailable"),
                                 ("input_text.vp_release_session","pending"),
                                 ("sensor.vp_grid_current","0"),
                                 ("input_select.vp_mode","Automatisch")]:
            with self.subTest(entity=entity,value=rejected):
                state = self.states[entity]
                previous = state.state
                state.state = rejected
                self.assertFalse(self.recovery_healthy(self.hw,self.now_s))
                # Even a cached ready=on must never authorize recovery now.
                self.assertFalse(self.recovery_allowed(self.hw,self.now_s))
                state.state = previous
        self.assertTrue(self.recovery_allowed(self.hw,self.now_s))

    def test_recovery_requires_fresh_continuous_readiness_and_backoff(self):
        self.prepare_recovery()
        ready = self.states["binary_sensor.vp_control_recovery_ready"]
        deadline = self.states["input_datetime.vp_control_recovery_after"]
        for elapsed,expected in [(19.9,False),(20,True),(25,True)]:
            ready.last_changed = datetime.fromtimestamp(self.now_s-elapsed,timezone.utc)
            self.assertEqual(self.recovery_allowed(self.hw,self.now_s),expected)
        ready.last_changed = datetime.fromtimestamp(self.now_s-25,timezone.utc)
        deadline.attributes["timestamp"] = self.now_s+1
        self.assertFalse(self.recovery_allowed(self.hw,self.now_s))
        deadline.attributes["timestamp"] = self.now_s
        self.assertTrue(self.recovery_allowed(self.hw,self.now_s))
        ready.attributes["restored"] = True
        self.assertFalse(self.recovery_allowed(self.hw,self.now_s))
        ready.attributes["restored"] = False
        ready.last_reported = datetime.fromtimestamp(self.now_s-6,timezone.utc)
        self.assertFalse(self.recovery_allowed(self.hw,self.now_s))
        ready.last_reported = datetime.fromtimestamp(self.now_s-1,timezone.utc)
        ready.last_changed = datetime.fromtimestamp(self.now_s-50,timezone.utc)
        self.assertFalse(self.recovery_allowed(self.hw,self.now_s))
        del deadline.attributes["timestamp"]
        self.assertFalse(self.recovery_allowed(self.hw,self.now_s))

    def test_update_entities_do_not_revoke_a_confirmed_physical_profile(self):
        for entity, value in (("switch.release_updates", "on"), ("update.complete_release", "off"),
                              ("sensor.extra_diagnostic", "ok"), ("sensor.read_only_extra", "10")):
            self.status_entities.append(entity)
            self.add(entity, value)
        self.assertEqual(self.current(self.hw, self.now_s, physical=True), 1000)
        self.states["input_select.vp_mode"].state = "Automatisch"
        self.add("input_select.vp_strategy", "Vooruit plannen")
        self.add("input_select.vp_price_source", "Test")
        self.add("sensor.vp_prices", 96, source="Test")
        stamp = datetime.fromtimestamp(self.now_s - 1, timezone.utc)
        self.states["sensor.vp_prices"].last_updated = stamp
        quarter = self.now_s // 900 * 900
        self.add("sensor.vp_plan", "ready", valid=True, installation_profile="fixed_8",
                 session_id=self.states("input_text.vp_plan_session"), price_source="Test",
                 prices_updated_at=stamp.isoformat(), solve_started_at=stamp.isoformat(), generated_at=stamp.isoformat(),
                 valid_until=datetime.fromtimestamp(quarter+900,timezone.utc).isoformat(),
                 slots=[{"start":quarter,"end":quarter+900,"band":"middle","power_w":0,
                         "lookahead":True,"forecast_net_w":354}])
        self.states["sensor.vp_grid_power"].state = "20"
        self.states["sensor.vp_grid_current"].state = "0.1"
        self.states["sensor.vp_battery_power"].state = "430"
        self.assertEqual(self.current(self.hw,self.now_s,physical=True),0)
        self.assertTrue(self.permitted(self.hw,self.now_s,"Automatisch",stamp.isoformat(),0,self.now_s))
        self.states[self.status_id].attributes["confirmed_profile"] = None
        self.assertIsNone(self.current(self.hw, self.now_s, physical=True))

    def prepare_l3_plan(self, power=2097):
        profile = "fixed_16@L3-25"
        self.hw["installation_profile"] = profile
        self.states[self.status_id].attributes["confirmed_profile"] = profile
        sources = {"grid": "sensor.test_power_l3", "voltage": "sensor.test_voltage_l3",
                   "current": "sensor.test_current_l3"}
        self.states[self.status_id].attributes["phase_sources"] = sources
        for key, sensor in (("grid", "grid_power"), ("voltage", "voltage"), ("current", "grid_current")):
            self.states["sensor.vp_" + sensor].attributes.update(source_entity=sources[key], source_polarity=1)
        for key, value in (("charge_limit_w", 3680), ("branch_limit_a", 16), ("main_limit_a", 22.5)):
            self.states["input_number.vp_" + key].state = str(value)
        self.states["input_select.vp_mode"].state = "Automatisch"
        self.add("input_select.vp_strategy", "Vooruit plannen")
        self.add("input_select.vp_price_source", "Test")
        self.add("sensor.vp_prices", 96, source="Test")
        dt = lambda t: datetime.fromtimestamp(t, timezone.utc)
        self.states["sensor.vp_prices"].last_updated = dt(self.now_s - 35)
        edge = self.now_s // 900 * 900
        for entity in self.states.values():
            entity.last_changed = dt(self.now_s - 38)
        row = dict(start=edge, end=edge+900, band="low", power_w=power, lookahead=True)
        self.add("sensor.vp_plan", "ready", valid=True, installation_profile=profile,
                 session_id=self.states("input_text.vp_plan_session"), price_source="Test",
                 prices_updated_at=dt(self.now_s - 35).isoformat(),
                 solve_started_at=dt(self.now_s - 30).isoformat(),
                 generated_at=dt(self.now_s - 29).isoformat(),
                 valid_until=dt(edge + 900).isoformat(), slots=[row])
        return row

    def test_stalled_setpoint_uses_automatic_mode_only_and_rechecks_before_writing(self):
        row = self.prepare_l3_plan(power=-730)
        row["band"] = "high"
        for key in ("writer_select", "remote_active"):
            self.states[self.hw[key]].state = "on"
        self.states[self.hw["writer_number"]].state = "-730"
        self.states["sensor.vp_confirmed_setpoint"].state = "-730"
        self.states["sensor.vp_grid_power"].state = "705"
        self.states["sensor.vp_grid_current"].state = "3.1"
        self.states["sensor.vp_battery_power"].state = "-17"
        self.states["sensor.vp_soc"].state = "20.4"
        plan_id = self.states.attr("sensor.vp_plan", "solve_started_at")
        for strategy in ("Vooruit plannen", "Prijsbanden"):
            self.states["input_select.vp_strategy"].state = strategy
            row["lookahead"] = strategy == "Vooruit plannen"
            self.assertEqual(self.current(self.hw, self.now_s, physical=True), -680)
            self.assertTrue(self.permitted(self.hw, self.now_s, "Automatisch", plan_id, -680, self.now_s))
            self.assertFalse(self.permitted(self.hw, self.now_s, "Automatisch", plan_id, -730, self.now_s))
        self.states["input_select.vp_mode"].state = "Ontladen"
        self.assertEqual(self.current(self.hw, self.now_s, physical=True), -730)

    def test_watch_limits_only_newly_authorized_discharge(self):
        row = self.prepare_l3_plan(power=-475)
        self.add("input_select.vp_netverkoop", "Uit")
        watch = dict(status="retry_wait", requested_w=730)
        self.add("sensor.vp_bediening", "Reserve op peil", minimum_pct=15, recovery_w=0,
                 active=False, discharge_watch=watch)
        for key in ("writer_select", "remote_active"):
            self.states[self.hw[key]].state = "on"
        self.states["sensor.vp_grid_power"].state = "705"
        self.states["sensor.vp_grid_current"].state = "3.1"
        self.states["sensor.vp_battery_power"].state = "-17"
        self.states["sensor.vp_soc"].state = "20.4"
        actual = lambda: self.current(self.hw, self.now_s, physical=True)
        for status, expected in [("idle", -680), ("near_floor", 0), ("retry_wait", 0), ("retry", -300), ("blocked", 0)]:
            watch["status"] = status
            self.assertEqual(actual(), expected)
        watch.update(status="ok", held_floor_pct=20)
        self.assertEqual(actual(), -680)
        watch["held_floor_pct"] = 15.2
        self.assertEqual(actual(), 0)
        row["power_w"] = 300
        self.assertEqual(actual(), 300)
        row["power_w"] = -475
        del watch["held_floor_pct"]
        watch["status"] = "retry"
        ack = self.states["sensor.vp_confirmed_setpoint"]
        reported = ack.attributes["source_reported_ts"]
        ack.attributes["source_reported_ts"] = self.now_s - 8.01
        self.assertEqual(actual(), 0)
        ack.attributes["source_reported_ts"] = reported
        watch["retry_limit_w"] = 180
        self.assertEqual(actual(), 0)
        watch["retry_limit_w"] = None
        writer = self.states[self.hw["writer_number"]]
        old_at = writer.last_changed
        writer.state = "-250"
        writer.last_changed = datetime.fromtimestamp(self.now_s-.6, timezone.utc)
        self.assertEqual(actual(), -250)
        writer.last_changed = old_at
        self.assertEqual(actual(), 0)
        writer.state = "0"
        self.states["sensor.vp_grid_power"].state = "224"
        self.assertEqual(actual(), -170)
        self.states["sensor.vp_soc"].state = "15.6"
        self.assertEqual(actual(), 0)
        self.states["sensor.vp_soc"].state = "20.4"
        self.states["sensor.vp_grid_power"].state = "unavailable"
        self.assertIsNone(actual())
        self.states["sensor.vp_grid_power"].state = "705"
        watch["status"] = "blocked"
        row["power_w"] = 300
        self.assertEqual(actual(), 300)
        self.states["input_select.vp_mode"].state = "Stand-by"
        self.assertEqual(actual(), 0)
        self.states["input_select.vp_mode"].state = "Automatisch"
        row["power_w"] = -475
        watch["status"] = "idle"
        self.assertEqual(actual(), -680)

    def test_issue_47_takeover_for_a_fixed_16_kwh_profile_on_l3(self):
        row = self.prepare_l3_plan()
        for plan, expected in ((70, 70), (78, 70), (2090, 2090), (2097, 2090)):
            with self.subTest(plan=plan):
                row["power_w"] = plan
                writer = self.states[self.hw["writer_number"]]
                writer.state = "0"
                for _ in range(4):
                    request = self.current(self.hw, self.now_s, physical=True)
                    self.assertEqual(request, expected)
                    writer.state = str(request)
                    writer.last_changed = datetime.fromtimestamp(self.now_s - 1, timezone.utc)
                    plan_id = self.states.attr("sensor.vp_plan", "solve_started_at")
                    self.assertTrue(self.permitted(self.hw, self.now_s, "Automatisch", plan_id, request, self.now_s))

        self.states["sensor.vp_grid_current"].attributes["source_entity"] = "sensor.test_current_l1"
        self.assertIsNone(self.current(self.hw, self.now_s, physical=True))

    def prepare_ev(self, *, owned=True):
        row = self.prepare_l3_plan()
        if owned:
            self.states[self.hw["writer_select"]].state = "on"
            self.states[self.hw["remote_active"]].state = "on"
        self.states[self.hw["writer_number"]].attributes.update(driver="VitaPower NL test", step=10)
        self.add("sensor.vp_bediening", "Automatisch", minimum_pct=15, recovery_w=0, active=False,
                 ev_enabled=True, ev_limit_w=1387, peak_floor_pct=20, peak_resume_pct=21, peak_allowed=True)
        return row, self.states["sensor.vp_bediening"].attributes

    def prepare_nom(self):
        row, op = self.prepare_ev()
        op.update(nom_supported=True, ev_limit_w=None, recovery_w=800)
        self.add("input_boolean.vp_remote_owned", "on")
        self.states[self.hw["writer_number"]].attributes.update(nom_supported=True)
        self.states["input_select.vp_mode"].state = "NOM"
        for key in ("input_select.vp_mode", "input_boolean.vp_remote_owned"):
            self.states[key].last_changed = datetime.fromtimestamp(self.now_s-11, timezone.utc)
        self.add("sensor.vp_p1_status", "ok")
        self.states["sensor.vp_battery_power"].attributes["source_reported_ts"] = self.now_s-2
        status = self.states["sensor.vp_p1_status"]
        status.attributes["nom_tracking"] = self.nom_tracking(self.hw,self.now_s,status)
        self.states["sensor.vp_battery_power"].attributes["source_reported_ts"] = self.now_s-1
        return row, op

    def test_nom_requires_p1_strictly_after_first_physical_zero(self):
        self.prepare_nom()
        status = self.states["sensor.vp_p1_status"]
        actual = lambda: self.current(self.hw,self.now_s,physical=True)
        self.assertEqual(actual(), -800)
        status.attributes["nom_tracking"] = None
        self.states["sensor.vp_battery_power"].attributes["source_reported_ts"] = self.now_s-0.5
        self.assertEqual(actual(), 0)
        proof = self.nom_tracking(self.hw,self.now_s,status)
        self.assertEqual(proof["first"], self.now_s-0.5)
        status.attributes["nom_tracking"] = proof
        for key in ("grid_current", "grid_power", "voltage"):
            self.states["sensor.vp_"+key].attributes["source_reported_ts"] = self.now_s-0.2
        self.assertEqual(actual(), -800)
        self.states["sensor.vp_battery_power"].state = "46"
        self.assertIsNone(self.nom_tracking(self.hw,self.now_s,status))
        self.assertEqual(actual(), 0)

    def test_nom_ignores_price_and_replan_but_requires_live_permits(self):
        row, op = self.prepare_nom()
        actual = lambda: self.current(self.hw, self.now_s, physical=True)
        self.assertEqual(actual(), -800)
        intent = self.manual_intent("NOM")
        self.assertTrue(intent.startswith("manual:"))
        def allowed():
            return self.permitted(self.hw, self.now_s-1, "NOM", "expired", -800, self.now_s, intent=intent)
        row.update(power_w=3200, sale=dict(floor_pct=15))
        self.states["sensor.vp_plan"].state = "unavailable"
        self.assertTrue(allowed())
        self.states["sensor.vp_grid_power"].state = "-800"
        self.assertFalse(allowed())
        self.assertEqual(actual(), 770)
        self.add("input_number.vp_app_charge_limit_w", 275)
        self.assertEqual(actual(), 270)
        self.states["sensor.vp_soc"].state = "95"
        self.assertEqual(actual(), 0)
        self.states["sensor.vp_grid_power"].state = "800"
        self.add("input_number.vp_app_discharge_limit_w", 357)
        self.assertEqual(actual(), -350)
        self.states["sensor.vp_soc"].state = "15.2"
        self.assertEqual(actual(), 0)
        self.states["sensor.vp_soc"].state = "14.8"
        self.assertEqual(actual(), 0)
        self.states["sensor.vp_grid_power"].state = "-800"
        self.assertEqual(actual(), 270)
        op.update(ev_limit_w=700)
        self.assertEqual(actual(), 0)
        op.update(ev_limit_w=None)
        self.states["input_select.vp_mode"].last_changed = datetime.fromtimestamp(self.now_s-0.1, timezone.utc)
        self.assertEqual(actual(), 0)
        self.assertNotEqual(self.manual_intent("NOM"), intent)

    def test_nom_return_can_only_hold_owned_zero_until_a_fresh_plan(self):
        row, op = self.prepare_nom()
        actual = lambda: self.current(self.hw, self.now_s, physical=True)
        mode = self.states["input_select.vp_mode"]
        start = mode.last_changed.timestamp()
        self.assertEqual(actual(), -800)
        mode.state = "Automatisch"
        mode.last_changed = datetime.fromtimestamp(self.now_s-2, timezone.utc)
        self.assertIsNone(actual())
        op.update(return_to_auto_ts=self.now_s-2, nom_return_from_ts=start)
        self.assertEqual(actual(), 0)
        for key, val in (("nom_supported",False), ("nom_return_from_ts",self.now_s-2),
                         ("nom_return_from_ts",self.now_s-50), ("return_to_auto_ts",self.now_s-3)):
            old, op[key] = op[key], val
            self.assertIsNone(actual())
            op[key] = old
        for key, value in (("input_boolean.vp_remote_owned","off"),
                           (self.hw["battery_fault"],"on"), ("sensor.vp_grid_current","unavailable")):
            state = self.states[key]
            old, state.state = state.state, value
            self.assertIsNone(actual())
            state.state = old
        mode.last_changed = datetime.fromtimestamp(self.now_s-5, timezone.utc)
        op["return_to_auto_ts"] = self.now_s-5
        self.assertIsNone(actual())
        dt = datetime.fromtimestamp(self.now_s-1, timezone.utc).isoformat()
        self.states["sensor.vp_plan"].attributes.update(solve_started_at=dt, generated_at=dt)
        self.assertGreater(actual(), 0)

    def test_nom_refuses_mixed_versions_stale_data_and_unowned_control(self):
        row, op = self.prepare_nom()
        actual = lambda: self.current(self.hw, self.now_s, physical=True)
        self.assertEqual(actual(), -800)
        for key in ("input_boolean.vp_remote_owned", self.hw["remote_active"], self.hw["writer_select"],
                    "sensor.vp_voltage", "sensor.vp_battery_power", "sensor.vp_confirmed_setpoint",
                    "sensor.vp_bediening", self.hw["battery_fault"], self.hw["inverter_voltage"]):
            s = self.states[key]
            value, s.state = s.state, "unavailable"
            self.assertIn(actual(), (0, None), key)
            s.state = value
        for attrs in (op, self.states[self.hw["writer_number"]].attributes):
            del attrs["nom_supported"]
            self.assertIsNone(actual())
            attrs["nom_supported"] = "true"
            self.assertIsNone(actual())
            attrs["nom_supported"] = True
        self.states["sensor.vp_battery_power"].attributes["source_reported_ts"] = self.now_s-2.6
        self.assertEqual(actual(), 0)
        del self.states["sensor.vp_bediening"]
        self.assertIsNone(actual())

    def test_manual_requests_survive_only_a_safe_replan(self):
        row, op = self.prepare_ev()
        now = self.now_s
        dt = lambda t: datetime.fromtimestamp(t, timezone.utc)
        plan = self.states["sensor.vp_plan"].attributes
        first = plan["solve_started_at"]
        self.add("input_text.vp_kookstatus", "")
        self.add("input_select.vp_netverkoop", "Alleen met knop")
        self.states["input_select.vp_netverkoop"].last_changed = dt(now - 35)
        self.add("input_button.vp_netexport_kwartier", dt(now - 3).isoformat())
        row.update(sale=dict(floor_pct=25, house_reserve_pct=10, ac_wh_per_pct=72))
        op.update(ev_limit_w=None)
        for mode, sources in (("Laden", ["mixed", "grid", "solar"]), ("Ontladen", [None]),
                              ("Stand-by", [None]), ("Verkopen", ["surplus", "fixed", "max", "solar", None])):
            for source in sources:
                with self.subTest(mode=mode, source=source):
                    self.states["input_select.vp_mode"].state = mode
                    self.states["input_select.vp_mode"].last_changed = dt(now-10)
                    row.update(power_w=-508)
                    plan.update(solve_started_at=first)
                    op.update(active=source is not None, id="one", kind="charge" if mode=="Laden" else "sell",
                              source=source, started_ts=now-10, until_ts=now+40, power_w=500,
                              target_pct=90 if mode=="Laden" else 25, override=False)
                    key = self.manual_intent(mode)
                    # A script variable must survive HA's native type conversion.
                    self.assertIsInstance(key, str)
                    self.assertTrue(key.startswith("manual:"))
                    key = str(key)
                    desired = self.current(self.hw, now, physical=True)
                    self.assertIsNotNone(desired)
                    if source != "solar" and mode != "Stand-by":
                        self.assertNotEqual(desired, 0)
                    row.update(power_w=-1085)
                    plan.update(solve_started_at=dt(now-2).isoformat(), generated_at=dt(now-1).isoformat())
                    def check():
                        return self.permitted(self.hw,now,mode,first,desired,now,intent=key)
                    self.assertTrue(check())
                    self.states["sensor.vp_grid_power"].state = "unavailable"
                    self.assertFalse(check())
                    self.states["sensor.vp_grid_power"].state = "800"
                    if mode == "Verkopen":
                        plan["valid"] = False
                        self.assertFalse(check())
                        plan["valid"] = True
                        if source != "solar":
                            row["power_w"] = 450
                            self.assertFalse(check())
                            row["power_w"] = -1085
                    if source:
                        op.update(id="two")
                    elif mode == "Verkopen":
                        self.states["input_button.vp_netexport_kwartier"].state = dt(now-2).isoformat()
                    else:
                        self.states["input_select.vp_mode"].last_changed = dt(now-.5)
                    self.assertFalse(check())
        self.states["input_select.vp_mode"].state = "Automatisch"
        self.assertEqual(self.manual_intent("Automatisch"), [])
        self.assertFalse(self.permitted(self.hw,now,"Automatisch",first,0,now,intent=[]))

    def test_ev_priority_on_l3_under_load_then_resume_with_real_feedback(self):
        # Use the actual EV observer, bus guard and HA control template together.
        spec = importlib.util.spec_from_file_location(
            "ev_priority", RELEASE / "custom_components/vitapower_setup/ev_priority.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        row, op = self.prepare_ev()
        cfg = dict(enabled=True, session="binary_sensor.ev", power="sensor.ev_l3", max_a=16, margin_a=3)
        self.add(cfg["session"], "on")
        self.add(cfg["power"], "3680", "W")
        priority = module.Priority(self.states, cfg, self.now_s-1)
        writer = self.states[self.hw["writer_number"]]
        ack = self.states["sensor.vp_confirmed_setpoint"]

        def step(tick, house=0, solar=0, ev=3680, session="on"):
            now = self.now_s + tick
            at = datetime.fromtimestamp(now, timezone.utc)
            # The prior setpoint has reached the inverter by this observation.
            ac = -int(writer.state)
            grid = house + ev - solar - ac
            amps = abs(grid)/230
            self.states[cfg["session"]].state = session
            self.states[cfg["power"]].state = str(ev)
            self.states["sensor.vp_grid_power"].state = str(grid)
            self.states["sensor.vp_grid_current"].state = str(amps)
            self.states["sensor.vp_battery_power"].state = str(ac)
            for item in self.states.values():
                item.last_reported = at
                if "source_reported_ts" in item.attributes:
                    item.attributes["source_reported_ts"] = now
            live = dict(now=now, grid_w=grid, ac_w=ac, volts=230, amps=amps,
                        main_a=22.5, fuse_a=25, p1_at=now)
            cap, _ = priority.observe(**live)
            op["ev_limit_w"] = cap
            request = self.current(self.hw, now, physical=True)
            self.assertEqual(priority.guard(**live), cap)
            if cap is not None:
                self.assertTrue(0 <= request <= min(cap, max(0, row["power_w"])))
            if str(request) != writer.state:
                writer.state = ack.state = str(request)
                writer.last_changed = ack.last_changed = at
            return cap, request

        for t in range(3):
            self.assertEqual(step(t), (0, 0))
        # 25 A minus 3 A margin and 16 A for the car leaves at most
        # 1,380 W. The existing controller leaves additional headroom.
        self.assertEqual(step(3), (1380, 1260))
        self.assertEqual(step(4, house=1300), (80, 60))
        self.assertEqual(step(5, house=1600), (0, 0))
        for t in range(6, 9):
            self.assertEqual(step(t), (0, 0))
        for t in range(9, 20):
            self.assertEqual(step(t), (1380, 0))
        self.assertEqual(step(20), (1380, 1260))
        for t in range(21, 24):
            self.assertEqual(step(t, solar=2990), (1380, 1260))
        for t in range(24, 35):
            self.assertEqual(step(t, solar=2990), (3680, 1260))
        self.assertEqual(step(35, solar=2990), (3680, 2090))
        row["power_w"] = -300
        self.assertEqual(step(36, house=800, ev=0), (1380-800, 0))
        for t in range(37, 67):
            self.assertEqual(step(t, house=800, ev=0, session="off"), (0, 0))
        self.assertEqual(step(67, house=800, ev=0, session="off"), (None, -800))

    def test_ev_only_planned_charge_while_car_has_priority_on_l3(self):
        row, op = self.prepare_ev()
        self.add("binary_sensor.vp_huispiek", "on")
        row["forecast_net_w"] = 100
        for watts, expected in ((2097, 1380), (78, 70), (0, 0), (-300, 0)):
            with self.subTest(plan=watts):
                row["power_w"] = watts
                self.assertEqual(self.current(self.hw, self.now_s, physical=True), expected)
        # An ongoing session may include a pause. Only an explicit release
        # permits the normal automatic household demand to resume.
        op["ev_limit_w"] = 0
        self.assertEqual(self.current(self.hw, self.now_s, physical=True), 0)
        op["ev_limit_w"] = None
        self.assertLess(self.current(self.hw, self.now_s, physical=True), 0)
        op.update(ev_enabled=False, ev_limit_w=0)
        self.assertLess(self.current(self.hw, self.now_s, physical=True), 0)

    def test_ev_price_bands_never_convert_surplus_into_unplanned_charging(self):
        row, op = self.prepare_ev()
        self.states["input_select.vp_strategy"].state = "Prijsbanden"
        self.states["sensor.vp_grid_power"].state = "-2000"
        self.states["sensor.vp_grid_current"].state = "9"
        row.update(lookahead=False, power_w=451)
        for band, expected in (("low", 450), ("middle", 0), ("unknown", 0), ("high", 0)):
            row["band"] = band
            with self.subTest(band=band):
                self.assertEqual(self.current(self.hw, self.now_s, physical=True), expected)
        row.update(band="low", power_w=0)
        self.assertEqual(self.current(self.hw, self.now_s, physical=True), 0)
        op["ev_limit_w"] = None
        self.assertGreater(self.current(self.hw, self.now_s, physical=True), 0)

    def test_ev_blocks_recovery_idle_solar_and_unplanned_manual_operations(self):
        row, op = self.prepare_ev()
        row.update(power_w=0, solar_charge_soc_limit=80)
        self.states["sensor.vp_grid_power"].state = "-800"
        self.assertEqual(self.current(self.hw, self.now_s, physical=True), 0)
        self.states["sensor.vp_grid_power"].state = "800"
        self.states["sensor.vp_soc"].state = "12"
        op["recovery_w"] = 300
        self.assertEqual(self.current(self.hw, self.now_s, physical=True), 0)
        op["ev_limit_w"] = None
        self.assertEqual(self.current(self.hw, self.now_s, physical=True), 300)
        op.update(ev_limit_w=1380, recovery_w=0)
        self.states["sensor.vp_soc"].state = "50"
        self.states["input_select.vp_mode"].state = "Ontladen"
        self.assertEqual(self.current(self.hw, self.now_s, physical=True), 0)
        self.add("input_text.vp_kookstatus", "")
        self.add("input_select.vp_netverkoop", "Alleen met knop")
        self.states["input_select.vp_netverkoop"].last_changed = datetime.fromtimestamp(self.now_s-15, timezone.utc)
        for mode, kind, source, goal in (("Laden", "charge", "mixed", 95), ("Verkopen", "sell", "fixed", 20)):
            with self.subTest(mode=mode):
                self.states["input_select.vp_mode"].state = mode
                op.update(active=True, id="job", kind=kind, source=source, power_w=500, target_pct=goal,
                          override=True, started_ts=self.now_s-5, until_ts=self.now_s+300)
                self.assertEqual(self.current(self.hw, self.now_s, physical=True), 0)
                op["ev_limit_w"] = None
                self.assertEqual(self.current(self.hw, self.now_s, physical=True), 500 if mode == "Laden" else -1000)
                op["ev_limit_w"] = 1380

    def test_ev_rechecks_the_ceiling_at_takeover_and_before_write(self):
        _, op = self.prepare_ev(owned=False)
        plan_id = self.states.attr("sensor.vp_plan", "solve_started_at")
        request = self.current(self.hw, self.now_s, physical=True)
        self.assertEqual(request, 1380)
        self.states[self.hw["writer_number"]].state = str(request)
        permit = lambda w: self.permitted(self.hw, self.now_s, "Automatisch", plan_id, w, self.now_s)
        self.assertTrue(permit(request))
        op["ev_limit_w"] = 605
        self.assertFalse(permit(request))
        self.assertTrue(permit(600))
        op["ev_limit_w"] = 0
        self.assertTrue(permit(0))
        self.assertFalse(permit(600))
        op["ev_limit_w"] = 1380
        self.states[self.hw["charge_limit"]].state = "377"
        self.assertTrue(permit(370))
        self.states["sensor.vp_soc"].state = "95"
        self.assertTrue(permit(0))

    def test_ev_invalid_cap_holds_zero_without_weakening_any_safety_release(self):
        _, op = self.prepare_ev()
        for bad in (True, False, -10, 3710, 500.0, "1380", "unknown", [], {}):
            with self.subTest(value=bad):
                op["ev_limit_w"] = bad
                self.assertEqual(self.current(self.hw, self.now_s, physical=True), 0)
        del op["ev_limit_w"]
        self.assertEqual(self.current(self.hw, self.now_s, physical=True), 0)
        op.update(ev_enabled="on", ev_limit_w=None)
        self.assertEqual(self.current(self.hw, self.now_s, physical=True), 0)
        op.update(ev_enabled=True, ev_limit_w=0)
        for sensor in ("sensor.vp_grid_power", "sensor.vp_bediening", self.hw["battery_fault"]):
            with self.subTest(sensor=sensor):
                item = self.states[sensor]
                original = item.last_reported
                item.last_reported = datetime.fromtimestamp(self.now_s-31, timezone.utc)
                self.assertIsNone(self.current(self.hw, self.now_s, physical=True))
                item.last_reported = original
        self.states["sensor.vp_grid_current"].attributes["source_entity"] = "sensor.test_current_l1"
        self.assertIsNone(self.current(self.hw, self.now_s, physical=True))

    def test_physical_handover_preserves_charge_discharge_and_rest_with_live_guards(self):
        for running, proposed in ((1000, 0), (-500, 0), (0, 1000)):
            with self.subTest(running=running, proposed=proposed):
                self.setUp()
                edge = (self.now_s//900+1)*900
                self.now_s = edge+2
                dt = lambda value: datetime.fromtimestamp(value, timezone.utc)
                self.states["input_select.vp_mode"].state = "Automatisch"
                self.add("input_select.vp_strategy", "Vooruit plannen")
                self.add("input_select.vp_price_source", "Test")
                self.add("sensor.vp_prices", 96, source="Test")
                self.states["sensor.vp_prices"].last_updated = dt(edge-100)
                self.add("sensor.vp_plan", "ready", valid=True, installation_profile="fixed_8",
                         session_id=self.states("input_text.vp_plan_session"), price_source="Test",
                         prices_updated_at=dt(edge-100).isoformat(),
                         solve_started_at=dt(edge-30).isoformat(), generated_at=dt(edge-29).isoformat(),
                         valid_until=dt(edge).isoformat(), slots=[
                             dict(start=edge-900,end=edge,band="high" if running < 0 else "low",
                                  power_w=running,lookahead=True),
                             dict(start=edge,end=edge+900,band="low",power_w=proposed,lookahead=True)])
                self.states[self.hw["writer_select"]].state = "on"
                self.states[self.hw["remote_active"]].state = "on"
                self.states[self.hw["writer_number"]].state = str(running)
                self.states["sensor.vp_confirmed_setpoint"].state = str(running)
                self.states["sensor.vp_battery_power"].state = str(-running)
                self.states["sensor.vp_grid_power"].state = str(running+300 if running >= 0 else 0)
                self.states["sensor.vp_grid_current"].state = "6" if running >= 0 else "0"
                for state in self.states.values():
                    state.last_reported = dt(self.now_s-1)
                    if "source_reported_ts" in state.attributes:
                        state.attributes["source_reported_ts"] = self.now_s-1
                self.assertEqual(self.current(self.hw,self.now_s,physical=True), running)
                self.add("sensor.vp_bediening", "Automatisch", minimum_pct=15, recovery_w=0, active=False,
                         ev_enabled=True, ev_limit_w=2000)
                self.states["sensor.vp_bediening"].last_reported = dt(self.now_s-1)
                self.assertEqual(self.current(self.hw,self.now_s,physical=True), 0)
                del self.states["sensor.vp_bediening"]
                plan_id = self.states.attr("sensor.vp_plan","solve_started_at")
                self.assertTrue(self.permitted(self.hw,self.now_s,"Automatisch",plan_id,running,self.now_s))
                for entity, bad in (("input_boolean.vp_control_enabled","off"),
                                    ("input_boolean.vp_control_paused","on")):
                    saved = self.states[entity].state
                    self.states[entity].state = bad
                    self.assertFalse(self.permitted(self.hw,self.now_s,"Automatisch",plan_id,running,self.now_s))
                    self.states[entity].state = saved
                self.states[self.hw["battery_fault"]].state = "on"
                self.assertIsNone(self.current(self.hw,self.now_s,physical=True))
                self.states[self.hw["battery_fault"]].state = "off"
                self.states["sensor.vp_grid_power"].attributes["source_reported_ts"] -= 20
                self.assertIsNone(self.current(self.hw,self.now_s,physical=True))
                self.states["sensor.vp_grid_power"].attributes["source_reported_ts"] += 20
                if running < 0:
                    self.states["sensor.vp_soc"].state = "10"
                    self.assertEqual(self.current(self.hw,self.now_s,physical=True), 0)
                    self.states["sensor.vp_soc"].state = "50"
                self.assertIsNone(self.current(self.hw,edge+60,physical=True))

    def test_unknown_installation_cannot_take_or_hold_physical_control(self):
        self.hw.pop("installation_profile")
        for profile in (None, "monitor_only", "three_phase", "fixed_6", []):
            if profile is not None:
                self.hw["installation_profile"] = profile
            for mode in ("Laden", "Ontladen", "Automatisch", "Stand-by"):
                with self.subTest(profile=profile, mode=mode):
                    self.states["input_select.vp_mode"].state = mode
                    self.assertIsNone(self.current(self.hw, self.now_s, physical=True))
                    self.assertFalse(self.permitted(self.hw, self.now_s, mode, None, 0, self.now_s))

    def test_energy_life_planning_values_do_not_limit_manual_commands(self):
        self.states[self.hw["remote_active"]].state = "on"
        self.states[self.hw["writer_select"]].state = "on"
        for entity in (self.hw["writer_number"], "sensor.vp_confirmed_setpoint"):
            self.states[entity].last_changed = datetime.fromtimestamp(self.now_s-20, timezone.utc)
        self.add("input_number.vp_app_charge_limit_w", 250, "W")
        self.add("input_number.vp_app_discharge_limit_w", 300, "W")
        for mode, expected in (("Laden", 1000), ("Ontladen", -800)):
            with self.subTest(mode=mode):
                self.states["input_select.vp_mode"].state = mode
                self.assertEqual(self.current(self.hw, self.now_s, physical=True), expected)
                self.assertTrue(self.permitted(self.hw, self.now_s, mode, None, expected, self.now_s))

    def test_profile_limits_manual_charge_and_discharge_with_raised_helpers(self):
        for key in ("charge_limit", "charge_ac_limit", "discharge_limit", "discharge_ac_limit"):
            self.states[self.hw[key]].state = "5000"
        self.states["input_number.vp_charge_limit_w"].state = "3680"
        self.states["input_number.vp_discharge_limit_w"].state = "3680"
        self.states["input_number.vp_branch_limit_a"].state = "16"
        writer = self.states[self.hw["writer_number"]]
        writer.attributes.update(min=-5000, max=5000)
        # Emulate a previous discharge command which exceeds the new ceiling.
        writer.state = "-3680"
        self.states["sensor.vp_battery_power"].state = "3680"
        self.states["sensor.vp_confirmed_setpoint"].state = "-3680"
        # A direction reversal may increase charge only after both telemetry
        # paths have caught up with this deliberately settled old command.
        writer.last_changed = datetime.fromtimestamp(self.now_s-30, timezone.utc)
        self.states["sensor.vp_confirmed_setpoint"].last_changed = datetime.fromtimestamp(self.now_s-25, timezone.utc)
        self.states[self.hw["remote_active"]].state = "on"
        self.states[self.hw["writer_select"]].state = "on"
        for kwh in (4, 8, 12, 16):
            for connection, ceiling in (("plug", 800), ("fixed", 2000 if kwh == 4 else 3680)):
                self.hw["installation_profile"] = f"{connection}_{kwh}"
                self.states[self.status_id].attributes["confirmed_profile"] = self.hw["installation_profile"]
                for mode in ("Laden", "Ontladen"):
                    with self.subTest(profile=self.hw["installation_profile"], mode=mode):
                        # Plenty of current headroom when charging; demand when discharging.
                        self.states["sensor.vp_grid_power"].state = "-3600" if mode == "Laden" else "800"
                        self.states["sensor.vp_grid_current"].state = "16" if mode == "Laden" else "4"
                        self.states["input_select.vp_mode"].state = mode
                        expected = ceiling if mode == "Laden" else -ceiling
                        self.assertEqual(self.current(self.hw, self.now_s, physical=True), expected)
                        self.assertTrue(self.permitted(self.hw, self.now_s, mode, None, expected, self.now_s))

    def test_selected_phase_limits_and_legacy_cap(self):
        self.states["sensor.vp_grid_power"].state = "5750"
        self.states["sensor.vp_grid_current"].state = "25"
        self.states["input_number.vp_main_limit_a"].state = "40"
        status = self.states[self.status_id].attributes
        for profile, expected in (("fixed_8", 0), ("fixed_8@single-35", 1000), ("fixed_8@single-40", 1000)):
            self.hw["installation_profile"] = status["confirmed_profile"] = profile
            self.assertEqual(self.current(self.hw, self.now_s, physical=True), expected)
        self.hw["installation_profile"] = status["confirmed_profile"] = "fixed_8@L3-35"
        self.assertIsNone(self.current(self.hw, self.now_s, physical=True))
        sources = {}
        for key, entity in (("grid","grid_power"), ("current","grid_current"), ("voltage","voltage")):
            sources[key] = "sensor.p1_" + key + "_l3"
            self.states["sensor.vp_" + entity].attributes.update(source_entity=sources[key], source_polarity=1)
        status["phase_sources"] = sources
        self.assertEqual(self.current(self.hw, self.now_s, physical=True), 1000)
        self.states["sensor.vp_grid_power"].attributes["source_entity"] = "sensor.total"
        self.assertFalse(self.permitted(self.hw, self.now_s, "Laden", None, 1000, self.now_s))

    def test_automatic_mode_requires_a_plan_for_the_current_profile(self):
        self.hw["installation_profile"] = "plug_4"
        self.states[self.status_id].attributes["confirmed_profile"] = "plug_4"
        self.states["input_select.vp_mode"].state = "Automatisch"
        quarter = self.now_s // 900 * 900
        stamp = datetime.fromtimestamp(self.now_s - 1, timezone.utc)
        self.add("input_select.vp_price_source", "Test")
        self.add("sensor.vp_prices", 96, source="Test")
        self.states["sensor.vp_prices"].last_updated = stamp
        self.add("sensor.vp_plan", "ready", valid=True,
                 session_id=self.states("input_text.vp_plan_session"),
                 price_source="Test", prices_updated_at=stamp.isoformat(),
                 solve_started_at=stamp.isoformat(), generated_at=stamp.isoformat(),
                 valid_until=datetime.fromtimestamp(quarter + 900, timezone.utc).isoformat(),
                 slots=[{"start": quarter, "end": quarter + 900, "band": "low", "power_w": 3000}])
        attrs = self.states["sensor.vp_plan"].attributes
        self.assertIsNone(self.current(self.hw, self.now_s, physical=True))
        attrs["installation_profile"] = "fixed_8"
        self.assertIsNone(self.current(self.hw, self.now_s, physical=True))
        attrs["installation_profile"] = "plug_4"
        self.assertEqual(self.current(self.hw, self.now_s, physical=True), 800)
        # The wizard invalidates its live snapshot before replacing a file. Both
        # the YAML loaded into this automation and its last plan still say plug_4.
        self.states[self.status_id].attributes.pop("confirmed_profile")
        self.assertIsNone(self.current(self.hw, self.now_s, physical=True))
        self.states[self.status_id].attributes["confirmed_profile"] = "monitor_only"
        self.assertIsNone(self.current(self.hw, self.now_s, physical=True))

    def test_stale_yaml_cannot_preserve_manual_dispatch_after_profile_change(self):
        for mode in ("Laden", "Ontladen", "Stand-by"):
            self.states["input_select.vp_mode"].state = mode
            status = self.states[self.status_id]
            status.attributes["confirmed_profile"] = "fixed_8"
            previous = self.current(self.hw, self.now_s, physical=True)
            self.assertIsNotNone(previous)
            for profile in (None, "plug_4", "monitor_only"):
                with self.subTest(mode=mode, live_profile=profile):
                    status.attributes["confirmed_profile"] = profile
                    self.assertIsNone(self.current(self.hw, self.now_s, physical=True))
                    self.assertFalse(self.permitted(self.hw, self.now_s, mode, None, previous, self.now_s))

    def test_profile_confirmation_requires_one_current_sensor_owned_by_the_integration(self):
        status = self.states[self.status_id]
        for state in ("unknown", "unavailable"):
            status.state = state
            self.assertIsNone(self.current(self.hw, self.now_s, physical=True))
        status.state = "gereed"
        status.attributes["restored"] = True
        self.assertIsNone(self.current(self.hw, self.now_s, physical=True))
        status.attributes.pop("restored")
        for age in (-1, 36):
            status.last_reported = datetime.fromtimestamp(self.now_s-age, timezone.utc)
            self.assertIsNone(self.current(self.hw, self.now_s, physical=True))
        status.last_reported = datetime.fromtimestamp(self.now_s-15, timezone.utc)
        self.assertEqual(self.current(self.hw, self.now_s, physical=True), 1000)
        self.entry_info["state"] = "setup_in_progress"
        self.assertIsNone(self.current(self.hw, self.now_s, physical=True))
        self.entry_info.update(domain="foreign", state="loaded")
        self.assertIsNone(self.current(self.hw, self.now_s, physical=True))
        self.entry_info["domain"] = "vitapower_setup"
        self.add("sensor.duplicate", "gereed", checks=[], confirmed_profile="fixed_8")
        for ids in ([], ["sensor.foreign"], [self.status_id, "sensor.duplicate"]):
            self.status_entities[:] = ids
            self.assertIsNone(self.current(self.hw, self.now_s, physical=True))
        self.status_entities[:] = ["sensor.read_only_health", self.status_id, "sensor.read_only_limits"]
        self.assertEqual(self.current(self.hw, self.now_s, physical=True), 1000)
        del self.states[self.status_id]
        self.assertIsNone(self.current(self.hw, self.now_s, physical=True))

    def test_nl_discharge_uses_both_voltages_and_respects_lower_helper(self):
        self.states["input_select.vp_mode"].state = "Ontladen"
        writer = self.states[self.hw["writer_number"]]
        writer.attributes.update(driver="VitaPower NL 0.6.1", min=-3680, max=3680)
        writer.state = "-3680"
        self.states["sensor.vp_battery_power"].state = "3680"
        self.states["sensor.vp_confirmed_setpoint"].state = "-3680"
        self.states[self.hw["remote_active"]].state = "on"
        self.states[self.hw["writer_select"]].state = "on"
        for key in ("discharge_limit", "discharge_ac_limit"):
            self.states[self.hw[key]].state = "3680"
        self.states["input_number.vp_discharge_limit_w"].state = "3680"
        self.states["input_number.vp_branch_limit_a"].state = "16"
        for grid_v, inverter_v, expected in ((230, 230, -3680), (230, 225, -3600), (222, 230, -3550)):
            with self.subTest(grid_v=grid_v, inverter_v=inverter_v):
                self.states["sensor.vp_voltage"].state = str(grid_v)
                self.states[self.hw["inverter_voltage"]].state = str(inverter_v)
                self.assertEqual(self.current(self.hw, self.now_s, physical=True), expected)
                self.assertTrue(self.permitted(self.hw, self.now_s, "Ontladen", None, expected, self.now_s))
        self.states["input_number.vp_discharge_limit_w"].state = "1250"
        self.assertEqual(self.current(self.hw, self.now_s, physical=True), -1250)
        self.states[self.hw["inverter_voltage"]].state = "unavailable"
        self.assertIsNone(self.current(self.hw, self.now_s, physical=True))
        del writer.attributes["driver"]
        self.assertEqual(self.current(self.hw, self.now_s, physical=True), -1250)

    def test_nl_requires_five_second_p1_source_and_report_before_claim_and_recovery(self):
        writer = self.states[self.hw["writer_number"]]
        writer.attributes["driver"] = "VitaPower NL 0.6.1"
        for key in ("grid_power", "voltage", "grid_current"):
            self.states["sensor.vp_" + key].attributes["source_reported_ts"] = self.now_s - 5
        self.assertEqual(self.current(self.hw, self.now_s, physical=True), 1000)
        self.assertTrue(self.permitted(self.hw, self.now_s, "Laden", None, 1000, self.now_s))
        self.assertFalse(self.permitted(self.hw, self.now_s, "Laden", None, 1000, self.now_s + 0.01))
        self.prepare_recovery()
        self.assertTrue(self.recovery_healthy(self.hw, self.now_s))
        self.assertFalse(self.recovery_healthy(self.hw, self.now_s + 0.01))
        self.assertFalse(self.recovery_allowed(self.hw, self.now_s + 0.01))
        for key in ("grid_power", "voltage", "grid_current"):
            with self.subTest(channel=key):
                sensor = self.states["sensor.vp_" + key]
                previous = sensor.last_reported
                sensor.last_reported = datetime.fromtimestamp(self.now_s - 6, timezone.utc)
                self.assertIsNone(self.current(self.hw, self.now_s, physical=True))
                sensor.last_reported = previous
        del writer.attributes["driver"]
        self.assertTrue(self.recovery_healthy(self.hw, self.now_s + 0.01))

    def test_missing_stale_and_restored_inverter_voltage_block_charge(self):
        state = self.states[self.hw["inverter_voltage"]]
        saved = state.last_reported
        state.last_reported = datetime.fromtimestamp(self.now_s-20, timezone.utc)
        self.assertIsNone(self.current(self.hw, self.now_s))
        state.last_reported = saved
        state.attributes["restored"] = True
        self.assertIsNone(self.current(self.hw, self.now_s))
        del self.hw["inverter_voltage"]
        self.assertIsNone(self.current(self.hw, self.now_s))

    def test_unsupported_driver_can_preview_but_never_claim(self):
        writer = self.states[self.hw["writer_number"]]
        self.assertTrue(self.neutral(self.hw, self.now_s))
        for marker in [None, 0, "1", 2, True]:
            with self.subTest(marker=marker):
                writer.attributes["opstartbeveiliging"] = marker
                self.assertEqual(self.current(self.hw, self.now_s), 1000)
                self.assertIsNone(self.current(self.hw, self.now_s, physical=True))
                self.assertFalse(self.neutral(self.hw, self.now_s))

    def test_actual_current_must_follow_boot_neutral_and_enabled_switch(self):
        self.assertEqual(self.current(self.hw,self.now_s,physical=True), 1000)
        self.assertTrue(self.neutral(self.hw,self.now_s))
        self.states[self.hw["remote_active"]].state = "on"
        self.assertFalse(self.neutral(self.hw,self.now_s))
        self.states[self.hw["remote_active"]].state = "off"
        self.states["sensor.vp_confirmed_setpoint"].attributes["source_reported_ts"] = self.now_s-55
        self.assertFalse(self.neutral(self.hw,self.now_s))
        self.states["sensor.vp_confirmed_setpoint"].attributes["source_reported_ts"] = self.now_s-1
        self.states["input_text.vp_release_session"].state = "pending"
        self.assertIsNone(self.current(self.hw,self.now_s, physical=True))
        self.states["input_text.vp_release_session"].state = self.states("input_text.vp_plan_session")
        self.states["input_boolean.vp_control_enabled"].state = "off"
        self.assertIsNone(self.current(self.hw,self.now_s, physical=True))

    def test_write_expiry_quarter_changed_mode_or_stale_input_cancels_pending_action(self):
        self.assertTrue(self.permitted(self.hw,self.now_s-1,"Laden",None,1000,self.now_s))
        self.assertFalse(self.permitted(self.hw,self.now_s-5,"Laden",None,1000,self.now_s))
        self.assertFalse(self.permitted(self.hw,self.now_s-1,"Stand-by",None,1000,self.now_s))
        self.assertFalse(self.permitted(self.hw,self.now_s-1,"Laden",None,1100,self.now_s))
        edge = (self.now_s//900+1)*900
        self.assertFalse(self.permitted(self.hw,edge-0.1,"Laden",None,1000,edge+0.1))

    def test_no_remote_takeover_between_evaluation_and_first_write(self):
        self.states[self.hw["remote_active"]].state = "on"
        self.assertFalse(self.permitted(self.hw,self.now_s,"Laden",None,1000,self.now_s))
        self.states[self.hw["remote_active"]].state = "off"
        self.states[self.hw["writer_select"]].attributes["restored"] = True
        self.assertFalse(self.permitted(self.hw,self.now_s,"Laden",None,1000,self.now_s))

    def test_final_transport_window_preserves_current_action_with_live_interlocks(self):
        quarter_end = (self.now_s//900+1)*900
        for state in self.states.values():
            state.last_reported = datetime.fromtimestamp(quarter_end-9, timezone.utc)
            if "source_reported_ts" in state.attributes:
                state.attributes["source_reported_ts"] = quarter_end-9
        self.assertTrue(self.permitted(self.hw,quarter_end-5,"Laden",None,1000,quarter_end-5))
        self.assertEqual(self.current(self.hw,quarter_end-5,physical=True),1000)
        self.assertTrue(self.permitted(self.hw,quarter_end-1,"Laden",None,1000,quarter_end-1))
        self.states[self.hw["battery_fault"]].state = "on"
        self.assertFalse(self.permitted(self.hw,quarter_end-1,"Laden",None,1000,quarter_end-1))

    def test_optional_ac_ceiling_may_be_omitted_but_configured_sensor_must_work(self):
        self.hw["charge_ac_limit"] = self.hw["discharge_ac_limit"] = None
        self.assertEqual(self.current(self.hw, self.now_s), 1000)
        self.hw["charge_ac_limit"] = "sensor.missing_configured_ceiling"
        self.assertIsNone(self.current(self.hw, self.now_s))

    def test_manual_still_requires_all_physical_interlocks(self):
        self.assertEqual(self.current(self.hw, self.now_s), 1000)
        for fault in ["battery_fault", "battery_warning", "inverter_fault", "system_fault"]:
            with self.subTest(fault=fault):
                sensor = self.states[self.hw[fault]]
                sensor.state = "on"
                self.assertIsNone(self.current(self.hw, self.now_s))
                sensor.state = "unavailable"
                self.assertIsNone(self.current(self.hw, self.now_s))
                sensor.state = "off"
        self.states["input_number.vp_main_limit_a"].state = "0"
        self.assertIsNone(self.current(self.hw, self.now_s))

    def test_fresh_normalized_state_cannot_hide_old_soc_or_missing_ack(self):
        soc = self.states["sensor.vp_soc"]
        soc.attributes["source_reported_ts"] -= 20
        self.assertIsNone(self.current(self.hw, self.now_s))
        soc.attributes["source_reported_ts"] += 20
        del self.states["sensor.vp_confirmed_setpoint"]
        self.assertIsNone(self.current(self.hw, self.now_s))


class PackageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # The package imports its local hardware map. Here we examine the automation
        # structure; no platform setup, external files or service calls are needed.
        class Loader(yaml.SafeLoader):
            pass

        Loader.add_constructor("!include", lambda loader, node: loader.construct_scalar(node))
        path = RELEASE / "packages" / "vitapower_control.yaml"
        cls.package = yaml.load(path.read_text(encoding="utf-8"), Loader=Loader)

    def test_writer_identifies_the_live_manual_request_without_sibling_variables(self):
        seq = self.package["script"]["vp_apply_control"]["sequence"]
        capture = next(step["variables"]["intent"] for step in seq if "intent" in step.get("variables", {}))
        states = StateMap()
        states["input_select.vp_mode"] = SimpleNamespace(state="Verkopen", last_changed=datetime.now(timezone.utc))
        states["sensor.vp_bediening"] = SimpleNamespace(attributes=dict(active=True, id="current"))
        env = control_environment(states=states, state_attr=states.attr)
        # HA script values must also work when a YAML loader sorts the keys.
        template = env.from_string(capture)
        key = template.render().strip()
        self.assertTrue(key.startswith("manual:"))
        self.assertIn("current", key)
        self.assertEqual(template.render(mode="Automatisch").strip(), key)
        states["sensor.vp_bediening"].attributes.update(id="replacement")
        self.assertNotEqual(template.render().strip(), key)
        self.assertEqual(str(seq).count("intent=intent"), 3)

    def test_sale_fallback_allows_a_normal_end_but_never_extends_power(self):
        rule = next(a for a in self.package["automation"] if a["id"] == "vp_bundle_verkoop_einde")
        now = datetime.fromtimestamp(1800000300, timezone.utc)
        t = now.timestamp()
        panel = SimpleNamespace(state="Verkopen", last_reported=now,
                                attributes=dict(active=True, kind="sell", until_ts=t))
        states = StateMap({
            "input_select.vp_mode": SimpleNamespace(state="Verkopen",
                                                      last_changed=datetime.fromtimestamp(t-60, timezone.utc)),
            "input_select.vp_netverkoop": SimpleNamespace(state="Alleen met knop"),
            "sensor.vp_bediening": panel,
        })
        env = control_environment(states=states, now=lambda: now, is_state=lambda k,v: states(k) == v)
        condition = env.from_string(rule["conditions"][1]["value_template"])
        def fallback():
            return condition.render().strip()
        for delta in (1, 0, -1.9):
            panel.attributes["until_ts"] = t+delta
            self.assertEqual(fallback(), "False")
        panel.attributes["until_ts"] = t-2
        self.assertEqual(fallback(), "True")
        panel.attributes.update(until_ts=0, return_to_auto_ts=t-.1)
        self.assertEqual(fallback(), "False")
        states["input_select.vp_netverkoop"].state = "Uit"
        self.assertEqual(fallback(), "True")
        states["input_select.vp_netverkoop"].state = "Alleen met knop"
        panel.attributes.update(until_ts=t, restored=True)
        self.assertEqual(fallback(), "True")
        panel.attributes["restored"] = False
        panel.last_reported = datetime.fromtimestamp(t-6, timezone.utc)
        self.assertEqual(fallback(), "True")

    def test_installation_starts_in_shadow_mode(self):
        self.assertNotIn("initial", self.package["input_boolean"]["vp_control_enabled"])
        self.assertIs(self.package["input_boolean"]["vp_control_paused"]["initial"], True)
        self.assertEqual(self.package["input_text"]["vp_release_session"]["initial"], "pending")

    def test_watchdog_never_overwrites_user_intent_and_backs_off(self):
        watchdog = next(a for a in self.package["automation"] if a["id"] == "vp_bundle_control_watchdog")
        def flatten(tree):
            if isinstance(tree,dict):
                yield tree
                for value in tree.values(): yield from flatten(value)
            elif isinstance(tree,list):
                for value in tree: yield from flatten(value)
        steps = list(flatten(watchdog["actions"]))
        self.assertFalse(any(s.get("action","").startswith("input_boolean.turn_")
                             and s.get("target",{}).get("entity_id") == "input_boolean.vp_control_enabled" for s in steps))
        delay = next(s["variables"]["recovery_delay"] for s in steps if "recovery_delay" in s.get("variables",{}))
        template = jinja2.Environment(undefined=jinja2.StrictUndefined).from_string(delay)
        for attempt,expected in [(1,60),(2,120),(3,240),(4,480),(5,900)]:
            self.assertEqual(float(template.render(states=lambda _:str(attempt))),expected)
        recovery = next(s for s in steps if s.get("action") == "input_boolean.turn_off"
                        and s.get("target",{}).get("entity_id") == "input_boolean.vp_control_paused")
        self.assertIsNotNone(recovery)

    def test_unarmed_unowned_writer_stops_before_any_device_calls(self):
        writer = self.package["script"]["vp_apply_control"]
        first = next(step for step in writer["sequence"] if "variables" not in step)
        self.assertEqual(first.get("condition"), "template")
        guard = jinja2.Environment(undefined=jinja2.StrictUndefined).from_string(first["value_template"])
        self.assertEqual(guard.render(enabled=False, owned=False).strip().lower(), "false")
        self.assertEqual(guard.render(enabled=False, owned=True).strip().lower(), "true")
        regulate = next(a for a in self.package["automation"] if a["id"] == "vp_bundle_regulate")
        self.assertIn(
            {"condition": "state", "entity_id": "input_boolean.vp_control_enabled", "state": "on"},
            regulate["conditions"],
        )

    def test_all_physical_writes_share_one_guarded_entry_point(self):
        def actions(tree):
            if isinstance(tree, dict):
                for key, value in tree.items():
                    if key in ("action", "service") and isinstance(value, str):
                        yield value
                    yield from actions(value)
            elif isinstance(tree, list):
                for value in tree:
                    yield from actions(value)

        physical = {"number.set_value", "select.select_option"}
        scripts = dict(self.package["script"])
        writer = scripts.pop("vp_apply_control")
        self.assertEqual(physical.intersection(actions(writer)), physical)
        other_actions = dict(self.package, script=scripts)
        self.assertTrue(physical.isdisjoint(actions(other_actions)))

    def test_invalid_or_releasing_job_cannot_claim_the_inverter(self):
        # HA condition failures inside an if/then stop only that nested sequence.
        # Even when a release branch exits early, the following normal path must
        # independently re-check the desired command, ownership and master switch.
        seq = self.package["script"]["vp_apply_control"]["sequence"]
        claim = next(i for i, step in enumerate(seq)
                     if any(action.get("action") == "input_boolean.turn_on" for action in step.get("then", [])))
        check = seq[claim - 2]
        self.assertIn("neutral|as_function", seq[claim - 1]["value_template"])
        self.assertEqual(check.get("condition"), "template")
        guard = jinja2.Environment(undefined=jinja2.StrictUndefined).from_string(check["value_template"])
        base = dict(hw={"release_option": "auto"}, owned=False, native="auto", physical="off",
                    desired=0, is_state=lambda entity, value: True, force_release=False, available_to_claim=True)
        self.assertEqual(guard.render(**base).strip().lower(), "true")
        for rejected in [{"desired": None}, {"force_release": True}, {"available_to_claim": False}, {"is_state": lambda *args: False}]:
            with self.subTest(overrides=rejected):
                self.assertEqual(guard.render(**(base | rejected)).strip().lower(), "false")

    def test_stable_requested_power_is_renewed_even_after_a_delayed_tick(self):
        seq = self.package["script"]["vp_apply_control"]["sequence"]
        dispatch = next(step for step in seq if any(
            action.get("action") == "number.set_value" and action["data"]["value"] == "{{ desired }}"
            for action in step.get("then", [])
        ))
        check = jinja2.Environment(undefined=jinja2.StrictUndefined).from_string(dispatch["if"][0]["value_template"])
        args = dict(hw={"remote_option":"on","writer_select":"select.mode","writer_number":"number.command"},
                    is_state=lambda *args: True, states=lambda *args: "1000", desired=1000, mode="Automatisch")
        writer = StateMap()
        writer["number.command"] = SimpleNamespace(last_changed=100, state="1000")
        nom = dict(args, mode="NOM", states=writer, as_timestamp=lambda v,default: v)
        for t, expected in ((104.9, "false"), (106.9, "false"), (107, "true")):
            self.assertEqual(check.render(**nom, now_s=t, retry_age=5).strip().lower(), expected)
        for age, required in [(0,False),(4.9,False),(5,True),(8.7,True),(16.3,True),(-2,True)]:
            self.assertEqual(check.render(**args,retry_age=age).strip().lower(), str(required).lower())
        self.assertEqual(check.render(**(args | {"desired": 600}),retry_age=1).strip().lower(), "true")
        self.assertEqual(dispatch["then"][1]["target"]["entity_id"], "input_datetime.vp_control_last_retry")


if __name__ == "__main__":
    unittest.main()
