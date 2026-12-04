"""Two Recorder measurement periods for one household demand forecast."""
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "planner"))
import emhass_plan as plan


UTC = timezone.utc
DAY = 86400
BASE = int(datetime(2024, 1, 20, 12, 0, tzinfo=UTC).timestamp())


def transition(until, since):
    return {"previous_entity": "sensor.old_house", "previous_until": plan.iso(until),
            "current_from": plan.iso(since)}


class Recorder:
    def __init__(self, old=(), new=()):
        self.points = {"sensor.old_house": old, "sensor.new_house": new}
        self.requests = []

    def state(self, entity):
        assert entity == "sensor.new_house"  # The old meter may already be retired.
        return {"attributes": {"unit_of_measurement": "W"}}

    def service(self, service, query):
        assert service == "recorder/get_statistics"
        self.requests.append(query)
        return {"statistics": {key: [{"start": plan.iso(t), "mean": v} for t, v in self.points[key]]
                               for key in query["statistic_ids"]}}


def enrich(recorder, times, window):
    cfg = {"load": {"mode": "history", "history_entity": "sensor.new_house",
                    "history_method": "previous_three_days", "history_transition": window},
           "pv": {"mode": "no_pv"}, "export_price": {"mode": "fixed", "eur_kwh": 0}}
    return plan.enrich(recorder, cfg, [{"t": t, "band": "middle"} for t in times], UTC, times[0])


class HistoryTransitionTests(unittest.TestCase):
    def test_source_boundaries_and_complete_corrected_quarters(self):
        t = BASE - DAY
        previous = [(t + i * 300, 900 + i) for i in range(12)]
        corrected = [(t + i * 300, 400 + i) for i in range(12)]
        complete, available = plan.house_history(Recorder(previous, corrected), "sensor.new_house", BASE,
                                                 transition(t + 900, t + 2100))
        self.assertEqual(available, {t: 901, t + 1800: 407.5, t + 2700: 410})
        self.assertEqual(complete, {t + 2700: 410})

    def test_mixed_quarter_cannot_contribute_a_cooking_peak(self):
        t = BASE - DAY
        old = [(t + i * 300, 2000) for i in range(3)]
        new = [(t + i * 300, 500) for i in range(3)]
        complete, available = plan.house_history(Recorder(old, new), "sensor.new_house", BASE,
                                                 transition(t + 600, t + 600))
        self.assertEqual(available[t], 1500)
        self.assertFalse(complete)

    def test_forecast_stops_before_first_missing_quarter(self):
        t = BASE - DAY
        old = [(t, 300), (t + 300, 300.12), (t + 900, 420), (t + 2700, 750)]
        new = [(t - DAY, 500), (t - DAY + 900, 620)]  # Before the new source is valid.
        forecast = enrich(Recorder(old, new), [BASE + i * 900 for i in range(4)],
                          transition(t + 3600, t + 7200))
        self.assertEqual([r["load_w"] for r in forecast], [300.1, 420])
        with self.assertRaisesRegex(plan.PlanError, "twee opeenvolgende"):
            enrich(Recorder([(t, 42)], []), [BASE, BASE + 900], transition(t + 3600, t + 7200))

    def test_gap_beyond_current_quarters_without_transition(self):
        t = BASE - DAY
        recorder = Recorder([], [(t, 300), (t + 900, 420), (t + 2700, 750)])
        forecast = enrich(recorder, [BASE + i * 900 for i in range(4)], None)
        self.assertEqual([row["load_w"] for row in forecast], [300, 420])
        with self.assertRaises(plan.PlanError):
            enrich(Recorder([], [(t, 300)]), [BASE, BASE + 900], None)

    def test_new_meter_reports_wizard_choices(self):
        with self.assertRaisesRegex(plan.PlanError, "Mijn dagprofiel"):
            enrich(Recorder(), [BASE, BASE + 900], None)

    def test_day_type_gap_can_stop_a_partial_forecast(self):
        self.assertIsNone(plan.past_quarters(BASE, UTC, {}, "day_type", allow_missing=True))

    def test_bad_bounds_and_missing_source_are_rejected(self):
        for value in (transition(BASE + 300, BASE), {"previous_until": plan.iso(BASE)},
                      dict(transition(BASE, BASE), current_from="2024-01-20T12:00:00")):
            with self.subTest(value=value), self.assertRaises(plan.PlanError):
                plan.house_history(Recorder(), "sensor.new_house", BASE, value)

    def test_previous_meter_falls_out_of_the_requested_period(self):
        recorder = Recorder()
        plan.house_history(recorder, "sensor.new_house", BASE, transition(BASE-21*DAY, BASE-20*DAY))
        self.assertEqual(recorder.requests[0]["statistic_ids"], ["sensor.new_house"])
        self.assertEqual(recorder.requests[0]["units"], {"power": "W"})

    def test_transition_estimates_cooking_only_for_unstarted_quarters(self):
        start = BASE + 5 * 3600  # 17:00 UTC.
        data = [(start - days*DAY + n*300, watts)
                for days, watts in [(1, 2500), (2, 500), (3, 600)] for n in range(24)]
        recorder = Recorder(new=data)
        cfg = {"load": {"mode": "history", "history_entity": "sensor.new_house",
                        "history_method": "previous_three_days", "cooking_hours": [17, 19]},
               "pv": {"mode": "no_pv"}, "export_price": {"mode": "fixed", "eur_kwh": 0}}

        def margins():
            rows = [{"t": start + i*900, "band": "high"} for i in range(2)]
            return [r["cooking_w"] for r in plan.enrich(recorder, cfg, rows, UTC, start)]

        self.assertEqual(margins(), [1300.0, 1300.0])
        cfg["load"]["history_transition"] = transition(start - 10*DAY, start - 9*DAY)
        self.assertEqual(margins(), [0, 1300.0])

    def test_three_previous_days_have_equal_weight_regardless_of_sample_count(self):
        t = BASE - DAY
        rec = Recorder([(t - 2*DAY, 1000), (t - DAY, 200), (t - DAY + 300, 600)],
                       [(t + i*300, 100) for i in range(3)])
        _, available = plan.house_history(rec, "sensor.new_house", BASE, transition(t-DAY+900, t))
        self.assertEqual(plan.past_quarters(BASE, UTC, available, "previous_three_days"), 500)
