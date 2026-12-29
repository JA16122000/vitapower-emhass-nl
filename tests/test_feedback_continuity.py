"""Closed-loop regressions for independent P1 and inverter reporting clocks."""

import copy
import math
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

import yaml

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
        # A rejected peak and an empty sale budget still request no discharge.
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


class RunningPowerTest(unittest.TestCase):
    """Replay the observer and physical actor with separate P1, AC and ACK clocks."""
    @classmethod
    def setUpClass(cls):
        cls.f = test_control.CommissioningTest()
        cls.f.setUp()
        cls.s, cls.hw, cls.start = cls.f.states, cls.f.hw, cls.f.now_s
        cls.original = copy.deepcopy(cls.s)
        m = control_template(states=cls.s, state_attr=cls.s.attr)
        cls.observe = staticmethod(as_function(m.power_tracking))

    def dt(self, t):
        return datetime.fromtimestamp(self.start+t, timezone.utc)

    def configure(self, mode="Ontladen", watts=-600, band="high", source="mixed"):
        self.s.clear()
        self.s.update(copy.deepcopy(self.original))
        self.watts = watts
        self.request = self.s[self.hw["writer_number"]]
        self.request.state = str(watts)
        self.request.attributes.update(driver="VitaPower NL 0.6.24", step=10)
        self.s[self.hw["writer_select"]].state = self.s[self.hw["remote_active"]].state = "on"
        self.s["input_select.vp_mode"].state = mode
        self.s["input_number.vp_branch_limit_a"].state = "16"
        self.s["input_number.vp_charge_limit_w"].state = "2400"
        self.s["input_number.vp_discharge_limit_w"].state = "2400"
        self.f.add("input_boolean.vp_remote_owned", "on")
        self.f.add("input_boolean.vp_calibration_hold", "off")
        self.f.add("input_select.vp_netverkoop", "Alleen met knop" if mode == "Verkopen" else "Uit")
        self.f.add("input_text.vp_kookstatus", "")
        self.f.add("input_select.vp_price_source", "Test")
        self.f.add("sensor.vp_prices", 96, source="Test")
        self.s["sensor.vp_prices"].last_updated = self.dt(-25)
        economic = mode == "Verkopen" or band == "economic_charge"
        self.f.add("input_select.vp_strategy", "Vooruit plannen" if economic else "Prijsbanden")
        q = self.start // 900 * 900
        self.f.add("sensor.vp_plan", "ready", valid=True, installation_profile="fixed_8",
                   session_id=self.s("input_text.vp_plan_session"), price_source="Test",
                   prices_updated_at=self.dt(-25).isoformat(), solve_started_at=self.dt(-20).isoformat(),
                   generated_at=self.dt(-19).isoformat(), valid_until=self.dt(q+900-self.start).isoformat(),
                   slots=[dict(start=q, end=q+900, band="low" if economic else band,
                               power_w=1500 if watts > 0 else -600, lookahead=economic)])
        self.f.add("sensor.vp_bediening", "Test", active=mode in ["Laden", "Verkopen"],
                   minimum_pct=10, recovery_w=0)
        self.op = self.s["sensor.vp_bediening"].attributes
        if self.op["active"]:
            sell = mode == "Verkopen"
            self.op.update(id="original", started_ts=self.start-5, until_ts=self.start+60,
                           power_w=500 if sell else 1500, target_pct=15 if sell else 90,
                           override=sell, source="fixed" if sell else source,
                           kind="sell" if sell else "charge")
        self.f.add("sensor.vp_power_tracking", watts)
        self.tracker = self.s["sensor.vp_power_tracking"]
        for item in self.s.values():
            item.last_changed = self.dt(-30)
        self.request.last_changed = self.dt(-2)
        self.ack = self.s["sensor.vp_confirmed_setpoint"]
        self.ack.state, self.ack.last_changed = str(watts), self.dt(-1)

    def frame(self, t, grid=900, ac=None, ack=None, observe=True, **stamps):
        for item in self.s.values():
            if item is not self.tracker:
                item.last_reported = self.dt(t)
        for name, value in (("grid_power",grid), ("voltage",230), ("grid_current",abs(grid)/230),
                            ("battery_power",-self.watts if ac is None else ac),
                            ("confirmed_setpoint",self.watts if ack is None else ack), ("soc",50)):
            item = self.s["sensor.vp_"+name]
            if item.state != str(value):
                item.state, item.last_changed = str(value), self.dt(t)
            item.attributes["source_reported_ts"] = self.start+stamps.get(name,t)
        if observe:
            event = dict(entity_id="sensor.vp_confirmed_setpoint", to_state=self.ack)
            self.tracker.attributes["proof"] = self.observe(self.hw, self.start+t, self.tracker, event=event)
            self.tracker.last_reported = self.dt(t)
        return self.f.current(self.hw, self.start+t, physical=True)

    def test_same_direction_step_after_physical_plateau(self):
        for mode, watts, band, source, grid, expected in (
            ("Ontladen", -600, "high", "", 900, -1500),
            ("Ontladen", -1200, "high", "", -475, -720),
            ("Automatisch", -600, "high", "", 900, -1500),
            ("Verkopen", -600, "high", "fixed", 400, -1500),
            ("Automatisch", 600, "low", "", 800, 1500),
            ("Automatisch", 600, "middle", "", -925, 1500),
            ("Automatisch", 600, "economic_charge", "", 800, 1500),
            ("Laden", 600, "low", "mixed", 800, 1500),
            ("Laden", 600, "low", "solar", -925, 1500),
            ("Laden", 600, "low", "grid", 800, 1500),
        ):
            with self.subTest(mode=mode, band=band, source=source, watts=watts):
                self.configure(mode, watts, band, source)
                for t in (0, 1, 2, 3.19):
                    self.assertEqual(self.frame(t, grid), watts)
                self.assertEqual(self.frame(3.2, grid), expected)
                self.assertEqual(self.frame(3.2, grid), expected)
                self.assertEqual(self.frame(4, grid, observe=False), watts)
                self.assertEqual(self.frame(4, grid), expected)

    def test_each_clock_and_live_readback_must_confirm_the_command(self):
        for bad in (dict(ac=554), dict(ack=-599), dict(grid_current=1.3),
                    dict(grid_power=1.9), dict(voltage=1.9), dict(battery_power=1.9),
                    dict(confirmed_setpoint=1.9), dict(confirmed_setpoint=4)):
            with self.subTest(bad=bad):
                self.configure()
                for t in (0, 1, 2):
                    self.assertEqual(self.frame(t), -600)
                invalid = any(k in bad for k in ("grid_power", "voltage", "grid_current")) or bad.get("confirmed_setpoint") == 4
                self.assertEqual(self.frame(3, **bad), None if invalid else -600)
                self.assertEqual(self.frame(4), -600)
                for t in (5, 6, 7):
                    self.frame(t)
                self.assertEqual(self.frame(8), -1500)

    def test_bms_drift_only_allows_a_settled_export_reduction(self):
        for mode in ("Ontladen", "Automatisch"):
            self.configure(mode, -1400)
            for name in ("charge_limit","discharge_limit"):
                limit = self.s[self.hw[name]]
                limit.state, limit.last_changed = "3900", self.dt(-0.5)
            self.assertEqual(self.frame(0, -180, ac=1170), -1400)
            for t in (1, 2, 3, 4, 4.19):
                if t == 3:
                    limit.state, limit.last_changed = "3880", self.dt(t)
                self.assertEqual(self.frame(t, -520), -1400)
                self.assertTrue(self.tracker.attributes["proof"]["trim_only"])
            self.assertEqual(self.frame(4.2, -520), -880)
            self.assertEqual(self.frame(4.2, -520), -880)
            self.assertEqual(self.frame(4.2, -99), -1400)
            self.assertEqual(self.frame(4.2, 520), -1400)
            self.assertEqual(self.frame(4.2, -520), -880)
            # A second drop must not reuse observations of the old request.
            self.request.state = "-880"
            self.request.last_changed = self.dt(4.3)
            self.watts = -880
            self.assertEqual(self.frame(5, -520), -880)
            self.assertEqual(self.frame(6, -520), -880)

    def test_bms_drift_does_not_replace_other_protection(self):
        for case in ("soc", "profile", "delayed_ack", "ac_gap", "stale", "restored",
                     "new_limit", "sale", "charge", "app_limit"):
            with self.subTest(case=case):
                self.configure("Verkopen" if case == "sale" else "Ontladen",
                               600 if case == "charge" else -1200)
                bms = self.s[self.hw["discharge_limit"]]
                bms.state, bms.last_changed = "3800",self.dt(-0.5)
                for t in (0,1,2):
                    self.frame(t,-500,confirmed_setpoint=0 if case == "delayed_ack" else t)
                if case == "soc":
                    self.s[self.hw["soc_min"]].last_changed = self.dt(2)
                if case == "profile":
                    self.s["input_number.vp_main_limit_a"].last_changed = self.dt(2)
                if case == "app_limit":
                    self.s["input_number.vp_discharge_limit_w"].last_changed = self.dt(2)
                if case == "new_limit":
                    bms.state = "410"
                if case == "restored":
                    bms.attributes["restored"] = True
                v = self.frame(4, -500, confirmed_setpoint=0 if case == "delayed_ack" else 4,
                               battery_power=1 if case == "ac_gap" else 4,
                               voltage=1 if case == "stale" else 4)
                if case == "new_limit":
                    self.assertEqual(v,-410)
                elif case in ("soc","profile","app_limit","delayed_ack","ac_gap"):
                    self.assertEqual(v,-1200)
                elif case in ("stale","restored"):
                    self.assertIsNone(v)
                if case != "delayed_ack":
                    self.assertIsNone(self.tracker.attributes.get("proof"))

    def test_delayed_clock_updates_do_not_count_as_new_samples(self):
        self.configure()
        for t in range(5):
            self.assertEqual(self.frame(t, confirmed_setpoint=0), -600)
        # A later ACK at the same HA instant completes the existing plateau.
        self.assertEqual(self.frame(4), -1500)
        delayed = copy.deepcopy(self.ack)
        delayed.attributes["source_reported_ts"] -= 1
        event = dict(entity_id="sensor.vp_confirmed_setpoint", to_state=delayed)
        self.assertIsNone(self.observe(self.hw, self.start+4, self.tracker, event=event))

    def test_no_early_proof_from_repeated_missing_or_restored_reports(self):
        self.configure()
        for t in (0, 1, 2):
            self.frame(t)
        self.assertEqual(self.frame(4, battery_power=2), -600)
        self.assertEqual(self.frame(5), -600)  # 3 s AC gap, even with active P1
        self.assertEqual(self.frame(6), -600)
        self.tracker.attributes["restored"] = True
        self.assertEqual(self.frame(7), -600)
        del self.tracker.attributes["restored"]
        self.assertEqual(self.frame(8), -600)
        self.assertEqual(self.frame(9), -600)
        self.assertEqual(self.frame(10), -600)
        self.assertEqual(self.frame(11), -1500)
        self.frame(14)
        self.assertIsNone(self.tracker.attributes["proof"])

    def test_new_intent_limits_and_faults_invalidate_even_a_recent_proof(self):
        for eid in ("input_select.vp_mode", "input_boolean.vp_control_paused",
                    "input_boolean.vp_remote_owned", "input_text.vp_release_session",
                    "binary_sensor.test_battery_fault", "input_number.vp_main_limit_a",
                    "sensor.test_discharge_limit", "select.test_mode", "number.test_watts"):
            with self.subTest(eid=eid):
                self.configure()
                for t in range(5):
                    self.frame(t)
                self.s[eid].last_changed = self.dt(4)
                self.assertEqual(self.frame(4, observe=False), -600)
        self.configure("Laden", 600)
        for t in range(5):
            self.frame(t)
        self.op["id"] = "replacement"
        self.assertEqual(self.frame(4, observe=False), 600)
        self.op["power_w"] = 300
        self.assertEqual(self.frame(4), 300)
        self.op["until_ts"] = self.start+8
        self.assertEqual(self.frame(4), 0)

    def test_no_fast_zero_reversal_or_nom(self):
        for mode, watts in (("Ontladen", 0), ("Laden", 0), ("NOM", -600),
                            ("Verkopen", 600), ("Laden", -600), ("Stand-by", -600)):
            with self.subTest(mode=mode, watts=watts):
                self.configure(mode, watts)
                for t in range(5):
                    self.frame(t)
                    self.assertIsNone(self.tracker.attributes["proof"])


class PeakFeedbackContinuityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        module = control_template()
        cls.peak = staticmethod(as_function(module.peak_watts))
        cls.setpoint = staticmethod(as_function(module.setpoint))
        class Loader(yaml.SafeLoader):
            pass
        Loader.add_constructor("!include", lambda loader, node: None)
        package = yaml.load((test_control.RELEASE / "packages/vitapower_control.yaml").read_text(), Loader=Loader)
        cls.observer_template = next(entity["state"] for block in package["template"]
                                     for entity in block.get("binary_sensor", [])
                                     if entity.get("unique_id") == "vp_bundle_huispiek")

    def fixture(self):
        fixture = test_control.CommissioningTest()
        fixture.setUp()
        states, now = fixture.states, fixture.now_s
        dt = lambda t: datetime.fromtimestamp(t, timezone.utc)
        fixture.add("input_select.vp_strategy", "Vooruit plannen")
        fixture.add("input_select.vp_price_source", "Test")
        fixture.add("sensor.vp_prices", 96, source="Test")
        fixture.add("binary_sensor.vp_huispiek", "on")
        fixture.add("sensor.vp_bediening", "Rust", active=False, minimum_pct=10, recovery_w=0,
                    peak_floor_pct=20, peak_resume_pct=21, peak_allowed=True)
        states["input_select.vp_mode"].state = "Automatisch"
        states[fixture.hw["writer_select"]].state = "on"
        states[fixture.hw["remote_active"]].state = "on"
        for state in states.values():
            state.last_changed = dt(now-30)
        states["sensor.vp_prices"].last_updated = dt(now-20)
        quarter = now // 900 * 900
        fixture.add("sensor.vp_plan", "ready", valid=True, installation_profile="fixed_8",
                    session_id=states("input_text.vp_plan_session"), price_source="Test",
                    prices_updated_at=dt(now-20).isoformat(),
                    solve_started_at=dt(now-20).isoformat(), generated_at=dt(now-19).isoformat(),
                    valid_until=dt(quarter+900).isoformat(), slots=[
                        dict(start=quarter, end=quarter+900, band="middle", power_w=0,
                             lookahead=True, forecast_net_w=332, peak_min_soc_pct=10,
                             solar_charge_soc_limit=95)])
        origin = now-54.212320
        states[fixture.hw["writer_number"]].state = "-190"
        states[fixture.hw["writer_number"]].last_changed = dt(origin+49.553425)
        states["sensor.vp_confirmed_setpoint"].state = "-190"
        states["sensor.vp_confirmed_setpoint"].last_changed = dt(origin+54.177664)
        states["sensor.vp_confirmed_setpoint"].attributes["source_reported_ts"] = origin+53.943230
        states["sensor.vp_battery_power"].state = "491"
        states["sensor.vp_battery_power"].attributes["source_reported_ts"] = origin+53.942180
        states["sensor.vp_grid_power"].state = "-76"
        states["sensor.vp_grid_current"].state = str(76/230)
        for name in ("grid_power", "grid_current", "voltage"):
            states["sensor.vp_"+name].attributes["source_reported_ts"] = origin+53.423985
        return fixture

    def observe(self, fixture):
        env = test_control.control_environment(
            states=fixture.states, state_attr=fixture.states.attr,
            is_state=lambda entity, value: fixture.states(entity) == value,
        )
        rendered = env.from_string(self.observer_template).render(
            hw=fixture.hw, sample_ts=fixture.now_s,
            this=SimpleNamespace(state=fixture.states("binary_sensor.vp_huispiek")))
        return rendered.strip().lower() == "true"

    def request(self, grid, ac, fb, active=True, forecast=332, planned=0, **changes):
        row = dict(power_w=planned, lookahead=True, forecast_net_w=forecast)
        peak = self.peak(row, dict(value=grid, at=fb["meter_at"]),
                         dict(value=ac, at=fb["ac_at"]), active, feedback=fb)
        values = dict(
            band="peak" if peak > 0 else "standby", plan_w=planned,
            grid_w=grid, ac_w=ac, volts=230, amps=abs(grid)/230,
            charge_cap=3680, discharge_cap=3680, charge_setting=3680,
            branch_amps=16, house_amps=25, soc=50, minimum=10, maximum=95,
            feedback=fb, inverter_volts=230, peak_w=peak,
        )
        values.update(changes)
        return -self.setpoint(**values), peak > 0

    def simulate(self, changes=((20, 632),), lag=2.7, poll=5, phase=0,
                 response_seconds=2, duration=80, initial=1030,
                 forecast_changes=()):
        """Run the peak observer and actor against an independent physical circuit.

        The observer updates every two seconds, the actor every second, and
        both receive the same independently polled AC/P1 data. Changes are
        genuine circuit demand, not desired commands supplied to the plant.
        """
        forecast = 332.0
        request = accepted = actual = float(initial)
        house = forecast + initial
        active = initial > 0
        command_at = accepted_at = -30.0
        ac, ac_at = actual, 0.0
        rate = 1 - math.exp(-0.1 / response_seconds)
        history = [forecast]
        result = []
        for tick in range(1, duration*10+1):
            t = tick/10
            for at, load in changes:
                if tick == at*10:
                    house = load
            for at, value in forecast_changes:
                if tick == at*10:
                    forecast = value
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
            if int(t) % 2 == 0:
                _, active = self.request(grid, ac, fb, active=active, forecast=forecast)
            desired, _ = self.request(grid, ac, fb, active=active, forecast=forecast)
            if desired != request:
                request, command_at = desired, t
            result.append(dict(at=t, request=request, actual=actual, house=house,
                               grid=house-actual, reported_grid=grid, active=active,
                               forecast=forecast))
        return result

    def test_recorded_peak_reduction_cannot_bypass_observation_or_recapture_ceiling(self):
        # Exact recorded inputs, with all timestamps relative to one origin.
        # The first pair superficially permits only 199 W; the second appears
        # to be below the 100 W end threshold while AC is still ramping down.
        snapshots = (
            (-790, -790, 48.557792, 49.175927, 1031, 49.084381, -500, 48.429019, 49.209944, 790),
            (-190, -190, 49.553425, 54.177664, 491, 53.942180, -76, 53.423985, 54.212320, 190),
        )
        for previous, accepted, command_at, accepted_at, ac, ac_at, grid, meter_at, now, expected in snapshots:
            with self.subTest(now=now):
                fb = dict(previous=previous, accepted=accepted, remote=True,
                          command_at=command_at, accepted_at=accepted_at,
                          ac_at=ac_at, meter_at=meter_at, now_s=now)
                requested, active = self.request(grid, ac, fb)
                self.assertEqual(requested, expected)
                self.assertTrue(active)

    def test_recorded_unfinished_rise_remains_a_peak_before_ac_has_responded(self):
        # Replay the accepted rise, then the last pending trim before the
        # recorded zero. The old AC sample precedes that last command.
        snapshots = (
            (-300, 63.560459, 626, 63.419276, 64.219933, 300),
            (-260, 65.554064, 614, 64.444898, 66.122549, 260),
            (-230, 66.570195, 415, 66.431834, 67.400000, 230),
        )
        for previous, command_at, grid, meter_at, now, expected in snapshots:
            with self.subTest(now=now):
                fb = dict(previous=previous, accepted=-300, remote=True,
                          command_at=command_at, accepted_at=64.187570,
                          ac_at=64.127231, meter_at=meter_at, now_s=now)
                requested, active = self.request(grid, -14, fb)
                self.assertEqual(requested, expected)
                self.assertTrue(active)

    def test_sustained_extra_demand_survives_the_full_closed_loop(self):
        for lag in (0, 1.2, 2.7):
            for phase in (0, 2, 4):
                for response in (1, 2, 4):
                    with self.subTest(lag=lag, phase=phase, response=response):
                        rows = self.simulate(lag=lag, phase=phase, response_seconds=response)
                        self.assertTrue(all(r["request"] > 0 and r["active"] for r in rows))
                        self.assertTrue(all(abs(r["grid"]-332) < 40 for r in rows[-10:]))

    def test_a_new_peak_can_rise_without_cancelling_its_own_response(self):
        for lag in (0, 1.2, 2.7):
            for phase in range(5):
                with self.subTest(lag=lag, phase=phase):
                    rows = self.simulate(changes=((20, 1132),), initial=0,
                                         lag=lag, phase=phase, response_seconds=1)
                    onset = next(r["at"] for r in rows if r["request"] > 0)
                    self.assertLessEqual(onset, 25)
                    self.assertTrue(all(r["request"] > 0 for r in rows if r["at"] >= onset))
                    self.assertTrue(all(abs(r["grid"]-332) < 40 for r in rows[-10:]))

    def test_first_ac_poll_before_physical_rise_is_not_a_new_household_drop(self):
        # The ACK/first AC poll sees the newly accepted request before physical
        # output responds. Later P1 telegrams can already include its rise.
        # Only a later AC poll can describe that same physical interval.
        for lag in (0, 1.2, 2.7):
            request, actual, active = 300.0, 0.0, True
            ac, ac_at, command_at = 0.0, 0.2, 0.0
            history = [632.0]
            rows = []
            for tick in range(1, 151):
                t = tick/10
                if t >= 1.2:
                    actual += (request-actual) * (1-math.exp(-0.1))
                history.append(632-actual)
                if tick % 10:
                    continue
                if tick % 50 == 0:
                    ac, ac_at = actual, t
                grid = history[max(0, round((t-lag)*10))]
                fb = dict(previous=-request, accepted=-300, remote=True,
                          command_at=command_at, accepted_at=0.1,
                          ac_at=ac_at, meter_at=t, now_s=t)
                desired, active = self.request(grid, ac, fb, active=active)
                if desired != request:
                    request, command_at = desired, t
                rows.append((t, request, active))
            with self.subTest(lag=lag):
                self.assertTrue(all(request > 0 and active for _, request, active in rows), rows)

    def test_real_peak_end_and_a_changed_forecast_are_not_held_indefinitely(self):
        for poll in (1, 5):
            for phase in range(poll):
                for remaining_house in (0, 332):
                    with self.subTest(poll=poll, phase=phase, remaining_house=remaining_house):
                        rows = self.simulate(changes=((20, 632), (40, remaining_house)), poll=poll, phase=phase)
                        self.assertTrue(all(r["request"] == 0 and not r["active"] for r in rows[-10:]))
                        first_stop = next(r["at"] for r in rows if r["at"] >= 40 and r["request"] == 0)
                        self.assertLessEqual(first_stop, 60)
        rows = self.simulate(changes=(), forecast_changes=((20, 1500),))
        self.assertTrue(all(r["request"] == 0 and not r["active"] for r in rows[-10:]))
        self.assertTrue(any(r["request"] == 0 for r in rows if 20 <= r["at"] <= 35))

    def test_a_second_genuine_load_drop_is_processed_while_peak_support_continues(self):
        for phase in range(5):
            with self.subTest(phase=phase):
                rows = self.simulate(changes=((20, 1132), (25, 482)), phase=phase)
                self.assertTrue(any(r["request"] < 800 for r in rows if 25 <= r["at"] <= 34))
                self.assertTrue(all(r["request"] > 0 and r["active"] for r in rows))
                self.assertTrue(all(abs(r["grid"]-332) < 40 for r in rows[-10:]))

    def test_import_during_a_new_rise_retains_the_real_remaining_peak(self):
        for lag in (0, 1.2, 2.7):
            for phase in range(5):
                for response in (1, 2, 4):
                    with self.subTest(lag=lag, phase=phase, response=response):
                        rows = self.simulate(initial=0, forecast_changes=((1, 1000),),
                                             changes=((20, 1800), (25, 1200)),
                                             lag=lag, phase=phase, response_seconds=response)
                        onset = next(r["at"] for r in rows if r["request"] > 0)
                        self.assertTrue(all(r["grid"] > 0 and r["reported_grid"] > 0 for r in rows))
                        self.assertTrue(all(r["request"] > 0 for r in rows if r["at"] >= onset))
                        self.assertTrue(all(abs(r["grid"]-1000) < 40 for r in rows[-10:]))

    def test_actual_export_during_a_rise_can_still_reduce_or_stop_peak_support(self):
        # Unlike import below the forecast, real measured net export retains
        # its existing safety priority. A correction to zero is allowed here.
        for lag in (0, 1.2, 2.7):
            for phase in range(5):
                for response in (1, 2, 4):
                    with self.subTest(lag=lag, phase=phase, response=response):
                        rows = self.simulate(initial=0, changes=((20, 1132), (25, 532)),
                                             lag=lag, phase=phase, response_seconds=response)
                        onset = next(r["at"] for r in rows if r["request"] > 0)
                        exports = [r for r in rows if r["reported_grid"] < -10]
                        stops = [r for r in rows if r["at"] >= onset and r["request"] == 0]
                        if stops:
                            self.assertTrue(any(r["at"] <= stops[0]["at"] for r in exports))
                        if exports:
                            first_export = exports[0]["at"]
                            self.assertTrue(any(r["request"] < 800 for r in rows
                                                if first_export <= r["at"] <= first_export+5))
                        self.assertTrue(all(r["grid"] >= -40 for r in rows[-10:]))

    def test_stalled_ac_and_fast_new_polls_cannot_restart_the_same_stop_window(self):
        for elapsed in range(1, 21):
            fb = dict(previous=-300, accepted=-300, remote=True,
                      command_at=100, accepted_at=100.1, ac_at=100+elapsed,
                      meter_at=100+elapsed-.5, now_s=100+elapsed)
            requested, active = self.request(332, 0, fb)
            if elapsed < 15:
                self.assertEqual(requested, 300)
            else:
                self.assertEqual(requested, 0)
                self.assertFalse(active)
        # A small, fully observed request also obeys the 100 W end threshold.
        fb.update(previous=-50, accepted=-50, command_at=80, accepted_at=81,
                  ac_at=116, meter_at=120, now_s=120)
        self.assertEqual(self.request(350, 50, fb), (0, False))

    def test_pending_peak_respects_physical_caps_and_new_policy(self):
        fb = dict(previous=-190, accepted=-190, remote=True,
                  command_at=49.553425, accepted_at=54.177664,
                  ac_at=53.942180, meter_at=53.423985, now_s=54.212320)
        self.assertEqual(self.request(-76, 491, fb, discharge_cap=100)[0], 100)
        for changes in (dict(discharge_cap=0), dict(soc=10), dict(amps=30), dict(band="standby")):
            with self.subTest(changes=changes):
                self.assertEqual(self.request(-76, 491, fb, **changes)[0], 0)
        self.assertEqual(self.request(-76, 491, fb | dict(remote=False)), (0, False))
        self.assertEqual(self.request(-76, 491, fb | dict(accepted=-790, now_s=62)), (0, False))
        # Existing household discharge alone is not proof of an active peak
        # when a new plan changes its economic intent to rest.
        self.assertEqual(self.request(-76, 491, fb, active=False), (0, False))
        self.assertEqual(self.request(1000, 0, fb, active=False, planned=500), (0, False))

    def test_real_actor_and_binary_sensor_share_the_same_observation(self):
        fixture = self.fixture()
        self.assertEqual(fixture.current(fixture.hw, fixture.now_s, physical=True), -190)
        self.assertTrue(self.observe(fixture))
        fixture.states["binary_sensor.vp_huispiek"].state = "off"
        self.assertEqual(fixture.current(fixture.hw, fixture.now_s, physical=True), 0)
        self.assertFalse(self.observe(fixture))

    def test_mixed_peak_cannot_be_reclassified_as_unexpected_solar(self):
        fixture = self.fixture()
        states, now = fixture.states, fixture.now_s
        dt = lambda t: datetime.fromtimestamp(t, timezone.utc)
        states[fixture.hw["writer_number"]].state = "-300"
        states[fixture.hw["writer_number"]].last_changed = dt(now-5)
        states["sensor.vp_confirmed_setpoint"].state = "-300"
        states["sensor.vp_battery_power"].state = "100"
        states["sensor.vp_battery_power"].attributes["source_reported_ts"] = now-1
        states["sensor.vp_grid_power"].state = "-200"
        states["sensor.vp_grid_current"].state = str(200/230)
        for name in ("grid_power", "grid_current", "voltage"):
            states["sensor.vp_"+name].attributes["source_reported_ts"] = now-1.5
        self.assertEqual(fixture.current(fixture.hw, now, physical=True), -300)
        self.assertTrue(self.observe(fixture))
        # Once the confirmed battery is actually idle, the same physical PV
        # surplus may be absorbed through the existing solar-charge path.
        states[fixture.hw["writer_number"]].state = "0"
        states[fixture.hw["writer_number"]].last_changed = dt(now-30)
        states["sensor.vp_confirmed_setpoint"].state = "0"
        states["sensor.vp_confirmed_setpoint"].last_changed = dt(now-25)
        states["sensor.vp_battery_power"].state = "0"
        self.assertEqual(fixture.current(fixture.hw, now, physical=True), 170)
        self.assertFalse(self.observe(fixture))

    def test_new_planned_charging_cannot_start_an_unwanted_peak(self):
        fixture = self.fixture()
        states, now = fixture.states, fixture.now_s
        states["sensor.vp_plan"].attributes["slots"][0]["power_w"] = 500
        states["binary_sensor.vp_huispiek"].state = "off"
        for entity in (fixture.hw["writer_number"], "sensor.vp_confirmed_setpoint", "sensor.vp_battery_power"):
            states[entity].state = "0"
            states[entity].last_changed = datetime.fromtimestamp(now-30, timezone.utc)
        states["sensor.vp_grid_power"].state = "2500"
        states["sensor.vp_grid_current"].state = str(2500/230)
        self.assertEqual(fixture.current(fixture.hw, now, physical=True), 500)
        self.assertFalse(self.observe(fixture))

    def test_peak_observation_never_bypasses_invalid_feedback_or_hard_limits(self):
        for name in ("battery_power", "confirmed_setpoint", "grid_power"):
            fixture = self.fixture()
            with self.subTest(stale=name):
                fixture.states["sensor.vp_"+name].attributes["source_reported_ts"] = fixture.now_s-25
                self.assertIsNone(fixture.current(fixture.hw, fixture.now_s, physical=True))
                self.assertFalse(self.observe(fixture))
        for invalid in ("stale_remote", "restored_command", "unknown_ack"):
            fixture = self.fixture()
            if invalid == "stale_remote":
                fixture.states[fixture.hw["remote_active"]].last_reported = datetime.fromtimestamp(
                    fixture.now_s-25, timezone.utc)
            elif invalid == "restored_command":
                fixture.states[fixture.hw["writer_number"]].attributes["restored"] = True
            else:
                fixture.states["sensor.vp_confirmed_setpoint"].state = "unavailable"
            with self.subTest(invalid=invalid):
                self.assertIsNone(fixture.current(fixture.hw, fixture.now_s, physical=True))
                self.assertFalse(self.observe(fixture))
        for entity, value in (("sensor.vp_soc", "10"), ("sensor.test_discharge_limit", "0"),
                              ("sensor.test_discharge_ac_limit", "0"), ("sensor.vp_grid_current", "30")):
            fixture = self.fixture()
            with self.subTest(hard_limit=entity):
                fixture.states[entity].state = value
                self.assertEqual(fixture.current(fixture.hw, fixture.now_s, physical=True), 0)
        fixture = self.fixture()
        fixture.states[fixture.hw["battery_fault"]].state = "on"
        self.assertIsNone(fixture.current(fixture.hw, fixture.now_s, physical=True))
        fixture = self.fixture()
        fixture.states["input_select.vp_mode"].state = "Stand-by"
        self.assertEqual(fixture.current(fixture.hw, fixture.now_s, physical=True), 0)
        self.assertFalse(self.observe(fixture))


class HouseRiseContinuityTest(unittest.TestCase):
    """House-following runs through the complete physical actor, not a copied rule."""

    def fixture(self):
        fixture = PeakFeedbackContinuityTest().fixture()
        states, now = fixture.states, fixture.now_s
        states["sensor.vp_plan"].attributes["slots"][0]["power_w"] = -355
        states["binary_sensor.vp_huispiek"].state = "off"
        for entity in (fixture.hw["writer_number"], "sensor.vp_confirmed_setpoint", "sensor.vp_battery_power"):
            states[entity].state = "0"
            states[entity].last_changed = datetime.fromtimestamp(now-30, timezone.utc)
        return fixture

    def frame(self, fixture, *, previous, accepted, ac, grid, command_at,
              accepted_at, ac_at, meter_at, now_s):
        """Supply the actor with an observed frame on a relative clock."""
        origin = fixture.now_s-now_s
        states = fixture.states
        dt = lambda t: datetime.fromtimestamp(origin+t, timezone.utc)
        requested = states[fixture.hw["writer_number"]]
        requested.state, requested.last_changed = str(previous), dt(command_at)
        confirmed = states["sensor.vp_confirmed_setpoint"]
        confirmed.state, confirmed.last_changed = str(accepted), dt(accepted_at)
        confirmed.attributes["source_reported_ts"] = origin+ac_at
        states["sensor.vp_battery_power"].state = str(ac)
        states["sensor.vp_battery_power"].attributes["source_reported_ts"] = origin+ac_at
        states["sensor.vp_grid_power"].state = str(grid)
        states["sensor.vp_grid_current"].state = str(abs(grid)/230)
        for name in ("grid_power", "grid_current", "voltage"):
            states["sensor.vp_"+name].attributes["source_reported_ts"] = origin+meter_at
        return fixture.current(fixture.hw, fixture.now_s, physical=True)

    def simulate(self, changes=((20, 780),), lag=2.7, phase=0, response_seconds=2,
                 actuation_delay=1.2, wrapper_delay=.8, duration=75, poll=5):
        """Independent load, inverter response, polling, normalization and actor clocks.

        The inverter follows a delayed command through a physical first-order
        response. P1 observes circuit power, and AC/ACK are only published after
        their own poll and normalization delay. The actor sees those published
        states through current(..., physical=True); it never sees the model's
        hidden actual power or its desired load.
        """
        fixture = self.fixture()
        states, origin = fixture.states, fixture.now_s
        dt = lambda t: datetime.fromtimestamp(origin+t, timezone.utc)
        request, actual, house = 0.0, -14.0, 0.0
        commands = [(-30.0, 0.0)]
        pending_samples = []
        history = [14.0]
        rate = 1-math.exp(-.1/response_seconds)
        for name in ("battery_power", "confirmed_setpoint"):
            states["sensor.vp_"+name].attributes["source_reported_ts"] = origin
        states["sensor.vp_battery_power"].state = "-14"
        result = []
        for tick in range(1, duration*10+1):
            t = tick/10
            for at, load in changes:
                if tick == at*10:
                    house = load
            applied = next(value for at, value in reversed(commands) if at <= t-actuation_delay)
            actual += ((applied if applied else -14)-actual)*rate
            history.append(house-actual)
            # Each raw poll occurs 0.2 s after an integer second. A first
            # post-command poll can therefore precede physical actuation.
            if (tick-phase*10-2) % (poll*10) == 0:
                pending_samples.append((t+wrapper_delay, t, actual, request))
            while pending_samples and pending_samples[0][0] <= t+1e-8:
                published, sampled, ac, accepted = pending_samples.pop(0)
                for name, value in (("battery_power", ac), ("confirmed_setpoint", -accepted)):
                    state = states["sensor.vp_"+name]
                    if float(state.state) != value:
                        state.last_changed = dt(published)
                    state.state = str(value)
                    state.attributes["source_reported_ts"] = origin+sampled
            if tick % 10:
                continue
            fixture.now_s = origin+t
            # Other hardware limits/flags remain freshly healthy; only the
            # independent meter and inverter observations are delayed.
            for state in states.values():
                state.last_reported = dt(t)
            states["sensor.vp_soc"].attributes["source_reported_ts"] = origin+t
            grid = history[max(0, round((t-lag)*10))]
            states["sensor.vp_grid_power"].state = str(grid)
            states["sensor.vp_grid_current"].state = str(abs(grid)/230)
            for name in ("grid_power", "grid_current", "voltage"):
                states["sensor.vp_"+name].attributes["source_reported_ts"] = origin+t
            desired = fixture.current(fixture.hw, fixture.now_s, physical=True)
            if desired is None:
                raise AssertionError(f"Unexpected invalid physical frame at {t}")
            if -desired != request:
                request = -desired
                commands.append((t, request))
                states[fixture.hw["writer_number"]].state = str(desired)
                states[fixture.hw["writer_number"]].last_changed = dt(t)
            result.append(dict(at=t, request=request, actual=actual, house=house,
                               grid=house-actual, reported_grid=grid))
        return result

    def test_recorded_house_rise_does_not_turn_its_own_response_into_a_zero(self):
        # The first AC poll still shows standby consumption. P1 already sees
        # the physical rise; the newer AC report has not reached normalization.
        fixture = self.fixture()
        actual = self.frame(fixture, previous=-760, accepted=-760, ac=-14, grid=20,
                            command_at=5.230643, accepted_at=7.439930,
                            ac_at=6.683211, meter_at=11.461172, now_s=12.224162)
        self.assertEqual(actual, -760)
        # Manual house-following uses the same observation, not a second rule.
        fixture.states["input_select.vp_mode"].state = "Ontladen"
        self.assertEqual(fixture.current(fixture.hw, fixture.now_s, physical=True), -760)

    def test_recorded_sawtooth_does_not_trim_a_rise_using_pre_response_ac(self):
        fixture = self.fixture()
        self.assertEqual(self.frame(fixture, previous=-770, accepted=-770, ac=-14, grid=187,
                                    command_at=26.219692, accepted_at=27.518574,
                                    ac_at=26.771031, meter_at=30.465038, now_s=31.216148), -770)

    def test_house_load_remains_supplied_after_rising_from_idle(self):
        for lag in (0, 1.2, 2.7):
            for phase in (0, 2, 4):
                for response in (1, 2, 4):
                    for wrapper_delay in (0, .8):
                        with self.subTest(lag=lag, phase=phase, response=response, wrapper_delay=wrapper_delay):
                            rows = self.simulate(lag=lag, phase=phase, response_seconds=response,
                                                 wrapper_delay=wrapper_delay)
                            onset = next(r["at"] for r in rows if r["request"] > 0)
                            self.assertLessEqual(onset, 24)
                            self.assertTrue(all(r["request"] >= 750 for r in rows if r["at"] >= onset))
                            self.assertTrue(all(abs(r["grid"]) < 40 for r in rows[-10:]))

    def test_real_load_loss_during_a_house_rise_can_still_reduce_or_stop(self):
        for remaining in (0, 200):
            for phase in range(5):
                with self.subTest(remaining=remaining, phase=phase):
                    rows = self.simulate(changes=((20, 780), (25, remaining)), phase=phase)
                    exports = [r for r in rows if r["reported_grid"] < -10]
                    if exports:
                        first_export = exports[0]["at"]
                        self.assertTrue(any(r["request"] < 750 for r in rows
                                            if first_export <= r["at"] <= first_export+5))
                    self.assertTrue(all(r["grid"] >= -40 for r in rows[-10:]))
                    if remaining == 0:
                        self.assertTrue(all(r["request"] == 0 for r in rows[-10:]))

    def test_stalled_house_rise_can_end_with_fast_fresh_polls(self):
        fixture = self.fixture()
        for elapsed in range(1, 21):
            with self.subTest(elapsed=elapsed):
                advised = self.frame(fixture, previous=-760, accepted=-760, ac=-14, grid=20,
                                     command_at=0, accepted_at=.1, ac_at=elapsed-.5,
                                     meter_at=elapsed-.1, now_s=elapsed)
                self.assertEqual(advised, -760 if elapsed < 15 else 0)

    def test_pending_house_rise_preserves_hard_limits_and_new_plan_intent(self):
        fixture = self.fixture()
        def frame(**changes):
            values = dict(previous=-760, accepted=-760, ac=-14, grid=20,
                          command_at=5.230643, accepted_at=7.439930,
                          ac_at=6.683211, meter_at=11.461172, now_s=12.224162)
            values.update(changes)
            return self.frame(fixture, **values)
        for entity, value, expected in (("sensor.test_discharge_limit", "200", -200),
                                        ("sensor.test_discharge_limit", "0", 0),
                                        ("sensor.test_discharge_ac_limit", "0", 0),
                                        ("sensor.vp_soc", "10", 0)):
            with self.subTest(entity=entity, value=value):
                original = fixture.states[entity].state
                fixture.states[entity].state = value
                self.assertEqual(frame(), expected)
                fixture.states[entity].state = original
        frame()
        fixture.states["sensor.vp_grid_current"].state = "30"
        self.assertEqual(fixture.current(fixture.hw, fixture.now_s, physical=True), 0)
        self.assertEqual(frame(grid=-1000), 0)
        self.assertEqual(frame(accepted=0, command_at=0), 0)
        fixture.states[fixture.hw["remote_active"]].state = "off"
        self.assertEqual(frame(), 0)
        fixture.states[fixture.hw["remote_active"]].state = "on"
        fixture.states["sensor.vp_plan"].attributes["slots"][0]["power_w"] = 0
        self.assertEqual(frame(), 0)
        fixture.states["input_select.vp_mode"].state = "Stand-by"
        self.assertEqual(frame(), 0)


if __name__ == "__main__":
    unittest.main()
