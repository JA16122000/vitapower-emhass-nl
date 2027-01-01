"""Passive small-peak candidates on the existing normalized P1 state events."""
import json
import unittest

import test_b6_timing as timing


class SmallStart(unittest.TestCase):
    def setUp(self):
        source = timing.Observer()
        source.setUp()
        self.observer, self.put = source.o, source.put
        self.put("input_boolean.vp_control_enabled", "on", 99)
        self.put("input_boolean.vp_control_paused", "off", 99)
        self.put("input_select.vp_strategy", "Vooruit plannen", 99)
        self.put("sensor.vp_bediening", "ok", 99, active=False, peak_allowed=True)
        self.put("sensor.vp_confirmed_setpoint", 0, 99)
        # The house-peak indicator may update two seconds after the edge.
        self.put("binary_sensor.vp_huispiek", "off", 99)
        self.row = dict(start="1970-01-01T00:00:00+00:00", end="1970-01-01T00:15:00+00:00",
                        power_w=0, lookahead=True, forecast_net_w=577)
        self.put("input_select.vp_netverkoop", "Uit", 98)
        session = "1970-01-01T00:00:01+00:00"
        self.put("input_text.vp_plan_session", session, 1)
        self.plan = dict(valid=True, slots=[self.row], session_id=session, valid_until=self.row["end"],
                         solve_started_at="1970-01-01T00:01:38+00:00", generated_at="1970-01-01T00:01:39+00:00")
        self.put("sensor.vp_plan", "ready", 99, **self.plan)

    def frame(self, t, extra, *, w=None, v=None, a=None, volts=230, amps=12, **kw):
        self.put("sensor.vp_grid_power", 577+extra, t, source_reported_ts=t if w is None else w, **kw)
        self.put("sensor.vp_voltage", volts, t, source_reported_ts=t if v is None else v, unit_of_measurement="V")
        self.put("sensor.vp_grid_current", amps, t, source_reported_ts=t if a is None else a, unit_of_measurement="A")

    def report(self, now=110):
        report = self.observer.summary(now)
        self.assertEqual(report["errors"], 0)
        self.assertNotIn("private_id", json.dumps(report, allow_nan=False))
        return report["small_start"]

    def test_exact_thresholds_and_first_new_set_only(self):
        for start, follow, result in ((500, 500, "small"), (999, 999, "small"),
                                      (810, 1000, "large"), (700, 499, "gone"), (850, -800, "gone")):
            with self.subTest(start=start, follow=follow):
                self.setUp()
                self.frame(100, start)
                self.frame(101.5, follow)
                self.frame(102, 1200)
                data = self.report()
                self.assertEqual(data[result], 1)
                self.assertEqual(data["last"], dict(p1_ts=100, forecast_w=577, excess_w=start,
                                  next_excess_w=follow, interval_ms=1500, result=result))
                data["last"].clear()
                self.assertTrue(self.report()["last"])

    def test_renewals_partial_sets_and_replays_cannot_vote_or_restart(self):
        self.frame(100, 550)
        self.put("script.vp_apply_control", "on", 100.1)
        self.put("sensor.vp_confirmed_setpoint", 0, 100.2)
        for clocks in (dict(w=100, v=100, a=100), dict(w=100), dict(v=100), dict(a=100)):
            self.frame(100.4, 1500, **clocks)
        self.assertEqual(self.report(100.5)["pending"]["p1_ts"], 100)
        self.frame(101, 550)
        self.frame(102, 650)
        self.frame(103, 990)
        self.assertEqual(self.report()["small"], 1)
        self.assertEqual(self.report()["missing"], 0)
        self.frame(104, 0)
        self.frame(105, 900)
        self.put("sensor.vp_confirmed_setpoint", -900, 105.2)
        self.frame(106, 1200)
        self.assertEqual(self.report()["large"], 1)
        self.assertEqual(self.report()["last"]["next_excess_w"], 1200)

    def test_ack_change_only_rearms_after_a_measured_drop(self):
        for during, expected in ((560, 1), (499, 2)):
            with self.subTest(during=during):
                self.setUp()
                self.frame(100, 560)
                self.frame(101, 560)
                self.put("sensor.vp_confirmed_setpoint", -600, 101.2)
                self.frame(102, during)
                self.put("sensor.vp_confirmed_setpoint", 0, 102.2)
                self.frame(103, 560)
                self.frame(104, 560)
                self.assertEqual(self.report()["small"], expected)

    def test_new_plan_sets_threshold_for_the_next_edge(self):
        self.frame(100, 550)
        self.row["forecast_net_w"] = 1500
        self.frame(101, 960)  # 1537 W is only 37 W above the new forecast.
        changed = self.report()["last"]
        self.assertEqual((changed["result"], changed["comparison"]), ("plan_changed", "small"))
        self.frame(102, 1475)
        self.frame(103, 1480)
        data = self.report()
        self.assertEqual((data["plan_changed"], data["small"]), (1, 1))
        self.assertEqual((data["last"]["p1_ts"], data["last"]["excess_w"]), (102, 552))

    def test_changed_plan_is_separate_but_preserves_original_comparison(self):
        for change in ("forecast", "solve", "quarter"):
            with self.subTest(change=change):
                self.setUp()
                start = 899 if change == "quarter" else 100
                self.put("sensor.vp_confirmed_setpoint", 0, start-.1)
                self.frame(start, 550)
                if change == "forecast":
                    self.row["forecast_net_w"] = 1000
                elif change == "solve":
                    self.plan["solve_started_at"] = self.plan["generated_at"] = "1970-01-01T00:01:40+00:00"
                    self.put("sensor.vp_plan", "ready", 100.1, **self.plan)
                self.frame(start+1, 1200)
                data = self.report(start+2)
                self.assertEqual((data["large"], data["plan_changed"]), (0, 1))
                self.assertEqual((data["last"]["comparison"], data["last"]["next_excess_w"]), ("large", 1200))

    def test_stale_plan_or_sale_cannot_open(self):
        for key, value in (("session_id", "private_id"), ("valid_until", "bad"),
                           ("generated_at", "1970-01-01T00:01:41+00:00")):
            self.setUp()
            self.put("sensor.vp_plan", "ready", 99, **dict(self.plan, **{key: value}))
            self.frame(100, 550)
            self.assertIsNone(self.report()["last"])
        self.setUp()
        self.put("input_select.vp_netverkoop", "Alleen met knop", 99)
        self.put("input_button.vp_netexport_kwartier", self.plan["generated_at"], 99)
        self.frame(100, 550)
        self.assertIsNone(self.report()["last"])

    def test_missing_including_silence_or_invalid_telegram(self):
        self.frame(100, 800)
        for bad in (dict(w=100.1), dict(restored=True), dict(volts=200), dict(amps=0),
                    dict(a=101.2), dict(amps="NaN"), dict(unit_of_measurement="kW")):
            self.frame(101, 1300, **bad)
        self.assertIsNotNone(self.report(101.5)["pending"])
        self.assertEqual(self.report(101.501)["missing"], 1)
        self.assertEqual(self.report()["missing"], 1)
        self.frame(102, 1200, w=101.501, a=101.501, v=101.501)
        report = self.report()
        self.assertEqual((report["missing"], report["large"]), (1, 0))
        self.assertNotIn("next_excess_w", report["last"])

    def test_source_completion_times_decide_even_if_publication_is_delayed(self):
        self.frame(100, 550, w=99.92, v=99.99)
        self.frame(102, 1100, w=101.41, v=101.50, a=101.48)
        self.assertEqual(self.report()["last"]["interval_ms"], 1500)
        self.assertEqual(self.report()["large"], 1)
        self.frame(103, 0)
        self.frame(105, 650, w=104, v=104, a=104)
        self.frame(106, 550, w=105.4, v=105.6, a=105.4)
        self.assertEqual(self.report()["missing"], 1)
        self.assertEqual(self.report()["small"], 0)

    def test_automatic_zero_plan_and_confirmation_required(self):
        for key, val, attrs in (("sensor.vp_confirmed_setpoint", -1, {}),
                                ("sensor.vp_confirmed_setpoint", 0, dict(source_reported_ts=70)),
                                ("input_select.vp_mode", "NOM", {}), ("input_boolean.vp_remote_owned", "off", {}),
                                ("input_select.vp_mode", "Automatisch", dict(restored=True)),
                                ("input_boolean.vp_control_paused", "on", {}), ("sensor.vp_p1_status", "invalid", {}),
                                ("sensor.vp_bediening", "ok", dict(active=False, peak_allowed=False))):
            with self.subTest(key=key):
                self.setUp()
                self.put(key, val, 99.1, **attrs)
                self.frame(100, 700)
                self.assertIsNone(self.report()["last"])
        for bad in (dict(end="broken"), dict(power_w=-30), dict(forecast_net_w=True), dict(sale={})):
            self.setUp()
            self.row.update(bad)
            self.frame(100, 700)
            self.assertIsNone(self.report()["last"])

    def test_falling_from_a_large_peak_is_not_a_small_start(self):
        for t, extra in enumerate((499, 1000, 800, 700, 200), 100):
            self.frame(t, extra)
        self.assertIsNone(self.report()["last"])
