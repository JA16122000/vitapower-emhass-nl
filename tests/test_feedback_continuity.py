"""Closed-loop regressions for independent P1 and inverter reporting clocks."""

import math
import unittest
from datetime import datetime, timezone

import test_control
from test_control import as_function, control_template


class FeedbackContinuityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        module = control_template()
        cls.discharge = staticmethod(as_function(module.discharge_request))
        cls.setpoint = staticmethod(as_function(module.setpoint))

    def request(self, grid, ac, fb, **changes):
        values = dict(
            band="economic_house", plan_w=-400, grid_w=grid, ac_w=ac,
            volts=230, amps=abs(grid)/230, charge_cap=3680,
            discharge_cap=3680, charge_setting=3680, branch_amps=16,
            house_amps=25, soc=50, minimum=10, maximum=95,
            feedback=fb, inverter_volts=230,
        )
        values.update(changes)
        return -self.setpoint(**values)

    def simulate(self, changes=((20, 400),), lag=2.7, poll=5, phase=0,
                 response_seconds=2, duration=75):
        """Evolve physical power between commands; telemetry never follows the test target.

        P1 reports once per second but describes the circuit ``lag`` seconds
        ago. AC and ACK have their own polling clock. This is deliberately a
        model of delayed measurements, rather than a list of expected outputs.
        """
        request = accepted = actual = house = 2470.0
        command_at = accepted_at = -30.0
        ac, ac_at = actual, -5.0
        step = 0.1
        rate = 1 - math.exp(-step / response_seconds)
        history = [0.0]
        result = []
        for tick in range(1, int(duration/step)+1):
            t = tick/10
            for at, load in changes:
                if tick == at*10:
                    house = load
            actual += (request-actual)*rate
            history.append(house-actual)
            if tick % 10:
                continue
            if (int(t)-phase) % poll == 0:
                ac, ac_at = actual, t
                if accepted != request:
                    accepted, accepted_at = request, t
            grid = history[max(0, round((t-lag)*10))]
            fb = dict(previous=-request, accepted=-accepted, remote=True,
                      command_at=command_at, accepted_at=accepted_at,
                      ac_at=ac_at, meter_at=t, now_s=t)
            desired = self.request(grid, ac, fb)
            if desired != request:
                request, command_at = desired, t
            result.append(dict(at=t, request=request, actual=actual,
                               house=house, grid=house-actual, reported_grid=grid))
        return result

    def test_recorded_load_drop_does_not_subtract_the_same_export_twice(self):
        # Replay two recorded controller inputs independently. A P1 update
        # with the retained pre-command AC anchor may reduce further.
        fb = dict(previous=-1280, accepted=-2450, remote=True,
                  command_at=46.259, accepted_at=40.03, ac_at=44.680,
                  meter_at=47.028, now_s=47.259)
        self.assertEqual(self.request(-1959, 2454, fb), 490)
        # AC has now polled DURING the reduction. P1 still describes the
        # earlier output: naively adding -1958 + 1949 produces a false zero.
        fb.update(previous=-490, accepted=-490, command_at=47.259,
                  accepted_at=50.033, ac_at=49.699, meter_at=50.027, now_s=50.259)
        self.assertEqual(self.request(-1958, 1949, fb), 490)

    def test_house_demand_stays_supplied_during_delayed_reduction(self):
        for lag in (0, 1.2, 2.7):
            for phase in (0, 2, 4):
                for response in (1, 2, 4):
                    with self.subTest(lag=lag, phase=phase, response=response):
                        rows = self.simulate(lag=lag, phase=phase, response_seconds=response)
                        self.assertTrue(all(r["request"] > 0 for r in rows))
                        self.assertTrue(all(abs(r["grid"]) < 40 for r in rows[-10:]))

    def test_second_real_load_drop_is_processed_without_waiting_forever(self):
        for phase in range(5):
            with self.subTest(phase=phase):
                rows = self.simulate(changes=((20, 800), (25, 350)), phase=phase)
                # Initial feedback latency plus one observation window; the
                # second decrease is not hidden until a new economic plan.
                reductions = [r for r in rows if 25 <= r["at"] <= 34 and r["request"] < 800]
                self.assertTrue(reductions)
                self.assertTrue(all(r["request"] > 0 for r in rows))
                self.assertTrue(all(abs(r["grid"]) < 40 for r in rows[-10:]))

    def test_actual_zero_house_demand_can_still_stop_discharge(self):
        rows = self.simulate(changes=((20, 800), (25, 0)))
        self.assertTrue(any(r["request"] == 0 for r in rows if 25 <= r["at"] <= 50))
        self.assertTrue(all(abs(r["grid"]) < 40 for r in rows[-10:]))

    def test_fast_ac_polling_does_not_extend_the_guard_indefinitely(self):
        # A one-second AC clock never gives a 3.2 s between-poll window. The
        # independent command-age bound must still permit convergence.
        rows = self.simulate(changes=((20, 800), (25, 350)), poll=1)
        self.assertTrue(all(abs(r["grid"]) < 40 for r in rows[-10:]))

    def test_pending_observation_never_overrides_safety_or_confirmations(self):
        fb = dict(previous=-490, accepted=-490, remote=True,
                  command_at=47.259, accepted_at=50.033, ac_at=49.699,
                  meter_at=50.027, now_s=50.259)
        self.assertEqual(self.request(-1958, 1949, fb, discharge_cap=200), 200)
        self.assertEqual(self.request(-1958, 1949, fb, discharge_cap=0), 0)
        self.assertEqual(self.request(-1958, 1949, fb, soc=10), 0)
        self.assertEqual(self.request(-1958, 1949, fb, amps=30), 0)
        self.assertEqual(self.request(-1958, 1949, fb, band="standby"), 0)
        self.assertEqual(self.request(-1958, 1949, fb | dict(remote=False)), 0)
        self.assertEqual(self.request(-1958, 1949, fb | dict(accepted=-2450, now_s=60)), 0)
        # A peak/sale target is a separate explicit ceiling, not house-follow.
        self.assertEqual(self.request(-1958, 1949, fb, band="peak", peak_w=0), 0)
        self.assertEqual(self.request(-1958, 1949, fb, band="sale", export_w=0), 0)

    def test_stale_or_missing_measurements_still_invalidate_physical_control(self):
        fixture = test_control.CommissioningTest()
        fixture.setUp()
        fixture.states["input_select.vp_mode"].state = "Ontladen"
        fixture.states[fixture.hw["remote_active"]].state = "on"
        fixture.states[fixture.hw["writer_select"]].state = "on"
        fixture.states[fixture.hw["writer_number"]].state = "-400"
        fixture.states["sensor.vp_confirmed_setpoint"].state = "-400"
        fixture.states["sensor.vp_battery_power"].state = "400"
        fixture.states["sensor.vp_grid_power"].state = "0"
        fixture.states["sensor.vp_grid_current"].state = "0"
        fixture.states[fixture.hw["writer_number"]].last_changed = datetime.fromtimestamp(
            fixture.now_s-5, timezone.utc)
        self.assertEqual(fixture.current(fixture.hw, fixture.now_s, physical=True), -400)
        for name in ("battery_power", "confirmed_setpoint", "grid_power"):
            state = fixture.states["sensor.vp_"+name]
            original = state.attributes["source_reported_ts"]
            with self.subTest(name=name):
                state.attributes["source_reported_ts"] = fixture.now_s-25
                self.assertIsNone(fixture.current(fixture.hw, fixture.now_s, physical=True))
                state.attributes["source_reported_ts"] = original
                state.state = "unavailable"
                self.assertIsNone(fixture.current(fixture.hw, fixture.now_s, physical=True))
                state.state = "0" if name == "grid_power" else ("-400" if name == "confirmed_setpoint" else "400")


if __name__ == "__main__":
    unittest.main()
