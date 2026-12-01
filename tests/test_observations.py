"""Read-only measurements and virtual advice on synthetic single-phase data."""
from datetime import datetime, timezone
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("obs", ROOT / "custom_components/vitapower_setup/observations.py")
obs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(obs)
NOW = datetime(2026, 12, 5, 16, tzinfo=timezone.utc).timestamp()


def signal(value, unit, *, age=1, **attrs):
    return SimpleNamespace(state=str(value), attributes={"unit_of_measurement": unit, **attrs},
                           last_reported=datetime.fromtimestamp(NOW - age, timezone.utc))


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


class Observations(unittest.TestCase):
    def setUp(self):
        self.data = {"grid": signal(3, "kW"), "battery": signal(-1, "kW"), "current": signal(15000, "mA"),
                     "voltage": signal(200, "V"), "soc": signal(50, "%"), "soh": signal(99, "%"),
                     "plan": signal(4000, "W")}
        self.cfg = {"limit_a": 20, "charge_w": 3500, "discharge_w": 2800}

    def get(self):
        return obs.observations(self.data, self.cfg, NOW, "current")

    def test_eight_quantities_and_unit_sign_conversion(self):
        self.assertEqual(self.get(), dict(ac_power_w=-1000, soc_pct=50, soh_pct=99, charge_room_w=2000,
                                         discharge_room_w=2800, app_charge_w=1000, planned_w=2000, reason="plan_limited"))
        self.data["battery"] = signal(1, "kW")
        self.data["grid"] = signal(-3, "kW")
        self.data["plan"] = signal(5000, "W")
        self.cfg.update(reverse_battery=True, reverse_grid=True, reverse_plan=True)
        self.assertEqual(self.get()["planned_w"], -2800)
        self.assertEqual(self.get()["charge_room_w"], 2000)

    def test_freshness_precision_and_unavailable_fields(self):
        self.data["grid"] = signal(3000, "W", source_reported_ts=NOW - 18)
        self.data["soc"] = signal(72, "%", age=901)
        self.data["soh"] = signal(101, "%")
        out = self.get()
        self.assertIsNone(out.get("planned_w"))
        self.assertIsNone(out["soc_pct"])
        self.assertIsNone(out["soh_pct"])
        self.assertEqual(out["reason"], "missing_or_stale_measurement")
        self.data["grid"] = signal(3000, "W", restored=True)
        self.assertIsNone(self.get().get("app_charge_w"))
        self.data["grid"] = signal(3000, "W")
        self.data["plan"] = signal(-200, "W", geldig_tot=iso(NOW))
        self.assertEqual(self.get()["reason"], "no_current_plan")
        self.assertEqual(self.get()["app_charge_w"], 1000)
        self.data["plan"] = signal(0, "W", geldig_vanaf=iso(NOW+1))
        self.assertIsNone(self.get().get("planned_w"))
        self.data["plan"] = signal(0, "W", age=901)
        self.assertIsNone(self.get().get("planned_w"))

    def test_nonactive_current_and_unreliable_measurements(self):
        self.data["current"] = signal(40, "A")
        out = self.get()
        self.assertEqual(out["reason"], "nonactive_current_limit")
        self.assertEqual([out[k] for k in ("planned_w", "charge_room_w", "discharge_room_w", "app_charge_w")], [0]*4)
        self.data["current"] = signal(13.99, "A")
        self.assertEqual(self.get()["reason"], "inconsistent_measurement")
        self.data["current"] = signal(14, "A")
        self.assertEqual(self.get()["reason"], "plan_limited")
        self.data["voltage"] = signal(0, "V")
        self.assertEqual(self.get()["reason"], "invalid_voltage")
        self.data["voltage"] = signal(float("inf"), "V")
        self.assertEqual(self.get()["reason"], "missing_or_stale_measurement")

    def test_package_plan_uses_current_session_and_slot(self):
        plan = signal("ready", None, session_id="current", valid=True, solve_started_at=iso(NOW),
                      valid_until=iso(NOW+900), slots=[{"start": iso(NOW), "end": iso(NOW+900), "power_w": 810}])
        self.data["plan"] = plan
        self.assertEqual(self.get()["planned_w"], 810)
        self.assertEqual(self.get()["reason"], "within_limits")
        for key, value in (("valid", False), ("session_id", "other"), ("solve_started_at", iso(NOW-901)),
                           ("valid_until", iso(NOW)), ("slots", [])):
            with self.subTest(key=key):
                old = plan.attributes[key]
                plan.attributes[key] = value
                self.assertEqual(self.get()["reason"], "no_current_plan")
                plan.attributes[key] = old

    def test_independent_price_estimate_dst_ties_missing_days_and_duplicates(self):
        zone = ZoneInfo("Europe/Amsterdam")
        for day, expected in (("2026-03-29", 92), ("2026-10-25", 100)):
            begin = datetime.fromisoformat(day).replace(tzinfo=zone).timestamp()
            rows = [{"start": iso(begin+i*900), "end": iso(begin+(i+1)*900), "price": 0.25}
                    for i in range(expected)]
            rows[0]["price"] = -0.03
            rows[-1]["price"] = 0.50
            state = signal("ok", "", slots=rows)
            active, quarters = obs.estimated_bands(state, begin, zone, 30, 30)
            self.assertEqual(active, "negative")
            self.assertEqual(len(quarters), expected)
            self.assertEqual(quarters[-1]["band"], "high")
            self.assertIsNone(quarters[1]["band"])
            rows.append(dict(rows[-1], price=99))
            self.assertEqual(len(obs.estimated_bands(state, begin, zone, 30, 30)[1]), expected-1)
            rows.pop(0)
            self.assertIsNone(obs.estimated_bands(state, begin, zone, 30, 30)[0])
