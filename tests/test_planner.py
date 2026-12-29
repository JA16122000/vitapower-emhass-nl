"""Zelfstandige tests, inclusief een volledige berekening tegen een lokale API-dubbel."""
import copy
import json
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from unittest.mock import patch
from datetime import date, datetime, timedelta
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from zoneinfo import ZoneInfo

from jinja2 import Environment, StrictUndefined
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "planner"))
import emhass_plan as plan

TZ = ZoneInfo("Europe/Amsterdam")
MODEL = {"capacity_wh": 8000, "charge_w": 2000, "discharge_w": 2200,
         "grid_w": 4000, "soc_min": 10, "soc_max": 95,
         "charge_efficiency": 0.92, "discharge_efficiency": 0.92}


class PackageLoader(yaml.SafeLoader):
    """HA includes are unrelated to the planner trigger/schema assertions below."""


PackageLoader.add_constructor("!include", lambda loader, node: loader.construct_scalar(node))


def planner_package():
    return yaml.load((Path(__file__).parents[1] / "packages/vitapower_planner.yaml").read_text(), Loader=PackageLoader)


def day_prices(day):
    start, end = plan.midnight(day, TZ), plan.midnight(day + timedelta(days=1), TZ)
    return [{"start": plan.iso(t), "end": plan.iso(t + 900), "price": 0.25} for t in range(start, end, 900)]


class ActivePlanTests(unittest.TestCase):
    """Exercise publication as a second process would, independently of the optimizer."""
    quarter = 1800000000  # UTC quarter boundary, independent of wall-clock test time.

    def context(self):
        states = {entity: {"state": "on", "changed": self.quarter - 5} for entity in (*plan.PLAN_BINDINGS, *plan.APP_LIMITS)}
        states["input_text.vp_plan_session"]["state"] = plan.iso(self.quarter - 10)
        return {"config_revision": "a" * 64, "bindings": states,
                "session_id": plan.iso(self.quarter - 10), "price_source": "Test",
                "prices_updated_at": plan.iso(self.quarter - 5)}

    def candidate(self, at, power=-400):
        context = self.context()
        q = int(at // 900) * 900
        return {"state": "ready", "valid": True, "reason": "", "solve_started_at": plan.iso(at),
                "generated_at": plan.iso(at + 1), "valid_until": plan.iso(q + 900),
                "session_id": context["session_id"], "price_source": context["price_source"],
                "prices_updated_at": context["prices_updated_at"], "plan_revision": str(at),
                "slots": [{"start": plan.iso(q + i * 900), "end": plan.iso(q + (i + 1) * 900),
                           "band": "high", "power_w": power if i == 0 else 0} for i in range(2)]}

    def clock(self, at):
        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromtimestamp(at, tz)
        return patch.object(plan, "datetime", Frozen)

    def test_failed_candidate_keeps_charge_discharge_and_idle_with_original_lease(self):
        for power in (2000, -400, 0):
            with self.subTest(power=power), tempfile.TemporaryDirectory() as tmp:
                config = Path(tmp) / "config.json"
                active = self.candidate(self.quarter + 100, power)
                with self.clock(self.quarter + 102), patch.object(plan, "plan_context", return_value=self.context()), patch.object(plan, "run", return_value=active):
                    first = plan.published_plan(config)
                self.assertEqual(first["candidate_status"], "accepted")
                with self.clock(self.quarter + 200), patch.object(plan, "plan_context", return_value=self.context()), patch.object(plan, "run", side_effect=plan.PlanError("EMHASS niet bereikbaar")):
                    held = plan.published_plan(config)
                self.assertTrue(held["valid"])
                self.assertEqual(held["slots"][0]["power_w"], power)
                self.assertEqual(held["activation_reason"], "active_retained")
                self.assertEqual(held["candidate_reason"], "EMHASS niet bereikbaar")
                for key in ("plan_revision", "solve_started_at", "generated_at", "valid_until"):
                    self.assertEqual(held[key], first[key])

    def test_expiry_has_one_absolute_bridge_even_after_repeated_failures(self):
        active = self.candidate(self.quarter + 100)
        record = {"context": self.context(), "plan": active}
        for at in (self.quarter + 899, self.quarter + 900, self.quarter + 959.999):
            self.assertTrue(plan.active_plan_usable(record, self.context(), at))
        for at in (self.quarter + 960, self.quarter + 1800, self.quarter + 20):
            self.assertFalse(plan.active_plan_usable(record, self.context(), at))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "active.sqlite3"
            plan.activate_plan(path, active, self.context(), self.quarter + 102)
            for at in (self.quarter + 910, self.quarter + 930, self.quarter + 959):
                self.assertEqual(plan.activate_plan(path, None, self.context(), at)[0]["valid_until"], active["valid_until"])
            with self.assertRaises(plan.PlanError):
                plan.activate_plan(path, None, self.context(), self.quarter + 960)

    def test_context_change_revokes_fallback_even_if_state_later_returns_to_same_value(self):
        record = {"context": self.context(), "plan": self.candidate(self.quarter + 100)}
        for entity in (*plan.PLAN_BINDINGS, *plan.APP_LIMITS):
            changed = self.context()
            changed["bindings"][entity]["changed"] = self.quarter + 120
            with self.subTest(entity=entity):
                self.assertFalse(plan.active_plan_usable(record, changed, self.quarter + 150))
        for key in ("config_revision", "session_id", "prices_updated_at", "price_source"):
            changed = self.context()
            changed[key] = "changed"
            with self.subTest(key=key):
                self.assertFalse(plan.active_plan_usable(record, changed, self.quarter + 150))

    def test_following_row_is_required_only_for_boundary_handover(self):
        record = {"context": self.context(), "plan": self.candidate(self.quarter + 100)}
        record["plan"]["slots"].pop()
        self.assertTrue(plan.active_plan_usable(record, self.context(), self.quarter + 200))
        self.assertFalse(plan.active_plan_usable(record, self.context(), self.quarter + 910))
        record["plan"]["slots"].append(copy.deepcopy(record["plan"]["slots"][0]))
        self.assertFalse(plan.active_plan_usable(record, self.context(), self.quarter + 200))

    def test_late_result_cannot_overwrite_newer_success_or_postpone_economic_rest(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "active.sqlite3"
            first = self.candidate(self.quarter + 100, -400)
            latest = self.candidate(self.quarter + 200, 0)
            plan.activate_plan(path, first, self.context(), self.quarter + 102)
            winner, adopted = plan.activate_plan(path, latest, self.context(), self.quarter + 202)
            self.assertTrue(adopted)
            self.assertEqual(winner["slots"][0]["power_w"], 0)
            held, adopted = plan.activate_plan(path, first, self.context(), self.quarter + 203)
            self.assertFalse(adopted)
            self.assertEqual(held, latest)
            self.assertEqual(plan.activate_plan(path, None, self.context(), self.quarter + 204)[0], latest)

    def test_malformed_cache_never_authorizes_fallback_but_valid_candidate_repairs_it(self):
        for broken in ("not json", json.dumps({"context": self.context(), "plan": {"solve_started_at": "bad"}})):
            with self.subTest(broken=broken), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "active.sqlite3"
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("CREATE TABLE active_plan (id INTEGER PRIMARY KEY, data TEXT)")
                    db.execute("INSERT INTO active_plan VALUES (1, ?)", (broken,))
                with self.assertRaises(plan.PlanError):
                    plan.activate_plan(path, None, self.context(), self.quarter + 202)
                winner, adopted = plan.activate_plan(path, self.candidate(self.quarter + 200), self.context(), self.quarter + 202)
                self.assertTrue(adopted)
                self.assertTrue(winner["valid"])

    def test_rejected_or_superseded_candidate_does_not_write_reserve_checkpoint(self):
        for scenario in ("revoked", "superseded", "accepted"):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as tmp:
                config = Path(tmp) / "config.json"
                context = self.context()
                after = copy.deepcopy(context)
                if scenario == "revoked":
                    after["config_revision"] = "b" * 64
                if scenario == "superseded":
                    plan.activate_plan(config.with_name("plan_actief.sqlite3"), self.candidate(self.quarter + 200), context, self.quarter + 202)
                def solve(_path, *, reserve_updates, bindings, solve_deadline, observation=None):
                    self.assertEqual(bindings, context["bindings"])
                    reserve_updates.append((Path(tmp) / "reserve.sqlite3", {"credit": 500, "started": self.quarter + 100}))
                    return self.candidate(self.quarter + 100)
                with self.clock(self.quarter + 300), patch.object(plan, "plan_context", side_effect=[context, after, after]), patch.object(plan, "run", side_effect=solve), patch.object(plan, "reserve_record") as reserve:
                    result = plan.published_plan(config)
                if scenario == "accepted":
                    reserve.assert_called_once()
                    self.assertEqual(result["candidate_status"], "accepted")
                else:
                    reserve.assert_not_called()
                    self.assertEqual(result["candidate_status"], "rejected" if scenario == "revoked" else "superseded")

    def test_context_read_delay_cannot_extend_expired_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config.json"
            plan.activate_plan(config.with_name("plan_actief.sqlite3"), self.candidate(self.quarter + 100), self.context(), self.quarter + 102)
            calls = 0
            class Clock(datetime):
                @classmethod
                def now(cls, tz=None):
                    nonlocal calls
                    calls += 1
                    return cls.fromtimestamp(self.quarter + (959 if calls == 1 else 961), tz)
            with patch.object(plan, "datetime", Clock), patch.object(plan, "plan_context", return_value=self.context()), patch.object(plan, "run", side_effect=plan.PlanError("timeout")):
                result = plan.published_plan(config)
            self.assertFalse(result["valid"])
            self.assertEqual(result["activation_reason"], "no_valid_active_plan")

    def test_only_emhass_dry_run_post_can_request_a_retry(self):
        for label, path, body, code, transient in (
            ("EMHASS", plan.DRY_RUN_PATH, {}, 429, True),
            ("EMHASS", plan.DRY_RUN_PATH, {}, 503, False),
            ("EMHASS", plan.DRY_RUN_PATH, None, 429, False),
            ("EMHASS", "/api/v1/action/" + plan.ACTION, {}, 429, False),
            ("Home Assistant", plan.DRY_RUN_PATH, {}, 429, False),
            ("Home Assistant", "/api/services/example", {}, 429, False),
        ):
            error = HTTPError(path, code, "busy", {"Retry-After": "2"}, None)
            with self.subTest(path=path, code=code, label=label), patch.object(plan, "urlopen", side_effect=error):
                with self.assertRaises(plan.PlanError) as caught:
                    plan.Client("http://test.invalid", "dummy", label).request(path, body)
                self.assertEqual(isinstance(caught.exception, plan.DryRunBusy), transient)
                if transient:
                    self.assertEqual(caught.exception.delay, 2)

    def test_busy_at_quarter_change_rebuilds_without_publishing_invalid_state(self):
        # A manual start just after the previous calculation revoked its context.
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config.json"
            db = config.with_name("plan_actief.sqlite3")
            old = self.context()
            plan.activate_plan(db, self.candidate(self.quarter + 870), old, self.quarter + 872)
            context = copy.deepcopy(old)
            context["bindings"]["input_select.vp_mode"] = {"state":"Laden", "changed":self.quarter + 873}
            new = self.candidate(self.quarter + 905)
            with self.clock(self.quarter + 907), patch.object(plan, "monotonic", return_value=200), \
                    patch.object(plan, "plan_context", return_value=context), patch.object(plan, "sleep") as pause, \
                    patch.object(plan, "run", side_effect=[plan.DryRunBusy(None), new]) as solve, \
                    patch.object(plan, "activate_plan", wraps=plan.activate_plan) as publish:
                result = plan.published_plan(config)
            pause.assert_called_once_with(1)
            self.assertEqual(solve.call_count, 2)
            self.assertEqual([call.kwargs["solve_deadline"] for call in solve.call_args_list], [245,245])
            self.assertEqual(publish.call_count, 1)
            self.assertEqual(result["activation_reason"], "candidate_accepted_after_429")
            self.assertEqual(result["candidate_status"], "accepted")
            self.assertEqual(result["valid_until"], plan.iso(self.quarter + 1800))

    def test_busy_retry_after_and_attempt_limits(self):
        when = self.quarter + 100
        until = format_datetime(datetime.fromtimestamp(when + 2, plan.UTC), usegmt=True)
        for header, delays in ((None, [1,2]), ("0", [1,2]), ("2", [2,2]), (until, [2,2]),
                               ("120", []), ("bogus", []), ("-1", [])):
            with self.subTest(header=header), tempfile.TemporaryDirectory() as tmp, self.clock(when):
                clock = [0]
                def advance(delay):
                    clock[0] += delay
                with patch.object(plan, "plan_context", return_value=self.context()), \
                        patch.object(plan, "monotonic", side_effect=lambda: clock[0]), \
                        patch.object(plan, "run", side_effect=plan.DryRunBusy(header)) as solve, \
                        patch.object(plan, "sleep", side_effect=advance) as pause:
                    result = plan.published_plan(Path(tmp) / "config.json")
                self.assertEqual([call.args[0] for call in pause.call_args_list], delays)
                self.assertEqual(solve.call_count, 1 + len(delays))
                self.assertFalse(result["valid"])
                self.assertIn("HTTP 429", result["reason"])

    def test_busy_retry_rechecks_inputs_and_deadline(self):
        for key in ("prices_updated_at", "session_id", "mode", "deadline"):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as tmp, self.clock(self.quarter + 100):
                context = self.context()
                after = copy.deepcopy(context)
                if key == "mode":
                    after["bindings"]["input_select.vp_mode"]["state"] = "Rust"
                elif key != "deadline":
                    after[key] = plan.iso(self.quarter + 99)
                with patch.object(plan, "plan_context", side_effect=[context,after,after]), \
                        patch.object(plan, "sleep"), patch.object(plan, "monotonic", side_effect=[0,0,7]), \
                        patch.object(plan, "run", side_effect=plan.DryRunBusy(None)) as solve:
                    result = plan.published_plan(Path(tmp) / "config.json")
                self.assertFalse(result["valid"])
                self.assertEqual(solve.call_count, 1)

    def test_process_lock_covers_stdout_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            first_print = threading.Event()
            release_print = threading.Event()
            second_solve = threading.Event()
            events = []
            errors = []
            def calculate(_path):
                events.append("solve")
                if len(events) > 1:
                    second_solve.set()
                return {"state": "ready"}
            def publish(*args, **kwargs):
                if not first_print.is_set():
                    first_print.set()
                    release_print.wait(2)
                events.append("published")
            def worker():
                try:
                    plan.main()
                except Exception as exc:
                    errors.append(exc)
            with patch.object(plan, "__file__", str(Path(tmp) / "emhass_plan.py")), patch.object(plan, "published_plan", side_effect=calculate), patch("builtins.print", side_effect=publish):
                one = threading.Thread(target=worker)
                two = threading.Thread(target=worker)
                one.start()
                self.assertTrue(first_print.wait(2))
                two.start()
                self.assertFalse(second_solve.wait(0.1))
                release_print.set()
                one.join(2)
                two.join(2)
            self.assertFalse(errors)
            self.assertEqual(events, ["solve", "published", "solve", "published"])


class PlannerTests(unittest.TestCase):
    def test_remaining_interval_preserves_physical_limits_and_future_rows(self):
        rows = [dict(t=i*900, band="low", price=.2, sell=.04, load_w=500, pv_w=100, cooking_w=0) for i in range(2)]
        for fraction in (1, 1/3, 1/900):
            with self.subTest(fraction=fraction):
                body = plan.solve_body(rows, MODEL, 50, True, first_step_fraction=fraction)
                for i, scale in enumerate((fraction, 1)):
                    # EMHASS 0.20.0 applies both a global AC cap and these
                    # battery-side availability caps. Check the resulting region.
                    availability = body["battery_availability"][i]
                    charge = min(body["battery_charge_power_max"], availability * body["battery_charge_power_max"] / MODEL["charge_efficiency"])
                    discharge = min(body["battery_discharge_power_max"], MODEL["discharge_efficiency"] * availability * body["battery_discharge_power_max"])
                    self.assertAlmostEqual(charge, scale * MODEL["charge_w"])
                    self.assertAlmostEqual(discharge, scale * MODEL["discharge_w"] * MODEL["discharge_efficiency"])
                    self.assertAlmostEqual(body["load_power_forecast"][i], scale * 500)
                    self.assertAlmostEqual(body["pv_power_forecast"][i], scale * 100)
                self.assertEqual(rows[0]["load_w"], 500)
                self.assertEqual(body["capacity_cost_per_kw"], 0)
                self.assertFalse(body["set_battery_dynamic"])
        for bad in (0, -1, .5/900, 1.1, float("nan")):
            with self.subTest(bad=bad), self.assertRaises(plan.PlanError):
                plan.solve_body(rows, MODEL, 50, first_step_fraction=bad)

    def test_price_band_terminal_target_uses_only_remaining_first_minutes(self):
        rows = [dict(t=0, band="high", price=.5, sell=.04, load_w=500, pv_w=0),
                dict(t=900, band="middle", price=.3, sell=.04, load_w=0, pv_w=0)]
        body = plan.solve_body(rows, MODEL, 50, first_step_fraction=1/3)
        expected = .5 - 500 / (12 * MODEL["capacity_wh"] * MODEL["discharge_efficiency"])
        self.assertAlmostEqual(body["soc_final"], expected)

    def test_partial_response_unscales_watts_but_keeps_soc_and_checks_original_caps(self):
        start = plan.midnight(date(2026, 11, 17), TZ)
        rows = [dict(t=start+i*900, band="high", price=.5, sell=.04, load_w=3000, pv_w=100, cooking_w=0) for i in range(2)]
        fraction = 1/3
        body = plan.solve_body(rows, MODEL, 60, True, first_step_fraction=fraction)
        reply = {"dry_run": True, "action": plan.ACTION, "status": "ok", "timestamp": plan.iso(start+602),
                 "plan": [dict(timestamp=plan.iso(row["t"]), P_PV=body["pv_power_forecast"][i], P_Load=body["load_power_forecast"][i],
                                unit_load_cost=.5, unit_prod_price=.04, P_batt=2000*fraction if i == 0 else 0,
                                SOC_opt=.55, optim_status="Optimal") for i, row in enumerate(rows)]}
        def checked(value):
            return plan.validate(value, rows, body, start+600, start+603, True, physical_model=MODEL, first_step_fraction=fraction)
        slot = checked(reply)["slots"][0]
        self.assertEqual((slot["power_w"], slot["load_w"], slot["pv_w"], slot["soc_end_pct"]), (-2000, 3000, 100, 55))
        for key, value in (("P_batt", (MODEL["discharge_w"]+20)*fraction),
                           ("P_batt", -(MODEL["charge_w"]+20)*fraction), ("P_Load", 3000)):
            wrong = copy.deepcopy(reply)
            wrong["plan"][0][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(plan.PlanError):
                checked(wrong)

    def test_current_net_demand_rejects_stale_or_misaligned_measurements(self):
        def sensor(w, at):
            return {"state": str(w), "attributes": {"unit_of_measurement": "W", "source_reported_ts": at}}
        row = {"load_w": 500, "pv_w": 100}
        for at in (970, 990):
            plan.update_current_net_load(row, sensor(1800, 999), sensor(200, at), 1000)
            self.assertEqual(row["load_w"], 500)
        plan.update_current_net_load(row, sensor(1800, 999), sensor(200, 997), 1000)
        self.assertEqual(row["load_w"] - row["pv_w"], 2000)
        plan.update_current_net_load(row, sensor(-2800, 999), sensor(800, 997), 1000)
        self.assertEqual(row["load_w"], 0)
        self.assertEqual(row["pv_w"], 2000)

    def test_unexpected_solar_values_only_avoidable_house_import(self):
        idle = {"power_w": 0, "export_price": 0.8925}
        later = {"power_w": -200, "load_w": 1000, "pv_w": 200, "price": 1.0113}
        self.assertEqual(plan.solar_charge_ceiling([idle, later], MODEL, 50), 50)
        idle["export_price"] = 0.10
        expected = 50 + 100 * 150 / (8000 * 0.92)
        self.assertAlmostEqual(plan.solar_charge_ceiling([idle, later], MODEL, 50), expected)
        self.assertEqual(plan.solar_charge_ceiling([idle, {"power_w": 100}, later], MODEL, 50), 50)
        self.assertEqual(plan.solar_charge_ceiling([idle, later], MODEL, 94.9), 95)

    def test_extra_charge_preserves_every_ordinary_discharge(self):
        # Evening demand first uses the original budget down to 10%. The last
        # night slot has spare import capacity to charge for tomorrow's peak.
        prices = [0.95, 0.90, 0.39, 0.395, 0.40, 0.55]
        bands = ["high", "high", "low", "low", "low", "high"]
        rows = [dict(t=900*i, band=b, price=p, sell=0.10, load_w=500, pv_w=0)
                for i, (p,b) in enumerate(zip(prices,bands))]
        levels = [16,10,15.75,21.5,21.5,10]
        ordinary = [-460,-460,2000,2000,0,-1000]
        slots = [dict(power_w=w,soc_end_pct=s) for w,s in zip(ordinary,levels)]
        plan.add_reserve_charge(rows, slots, MODEL, 0, 0)
        self.assertEqual([s["ordinary_power_w"] for s in slots], ordinary)
        self.assertEqual([s["power_w"] for s in slots], [-460,-460,2000,2000,2000,-1000])
        self.assertEqual(slots[1]["peak_reserve_soc_pct"], 10)
        self.assertEqual(slots[1]["soc_end_pct"], 10)
        self.assertGreater(slots[-1]["soc_end_pct"], 15)
        self.assertNotIn("soc_floor", plan.solve_body(rows, MODEL, 23, True))
        self.assertEqual(plan.solve_body(rows, MODEL, 23, True)["soc_final"], 0.10)

    def test_reserve_prefers_usable_solar_and_respects_future_headroom(self):
        rows = [dict(t=900*i, band=b, price=p, sell=sell, load_w=300, pv_w=pv)
                for i,(b,p,sell,pv) in enumerate([("low",0.2,0.10,0),
                    ("middle",0.3,0.10,2300), ("high",0.6,0.10,0)])]
        def simulate(levels, model=MODEL, start=0):
            slots=[dict(power_w=0,soc_end_pct=v) for v in levels]
            plan.add_reserve_charge(rows,slots,model,0,start)
            return slots
        slots=simulate([10,10,10])
        self.assertEqual(slots[1]["reserve_charge_w"],2000)
        self.assertGreater(slots[0]["reserve_charge_w"],0)
        self.assertLessEqual(simulate([10,94,10])[1]["soc_end_pct"],95)
        self.assertFalse(any(s["reserve_charge_w"] for s in simulate([10,95,10])))
        rows[1]["sell"]=0.7
        rows[0]["price"]=0.59
        self.assertFalse(any(s["reserve_charge_w"] for s in simulate([10,10,10])))
        rows[0]["price"]=0.2
        slots=simulate([10,10,10],dict(MODEL,grid_w=600),450)
        self.assertEqual(slots[0]["reserve_charge_w"],300)
        self.assertAlmostEqual(slots[0]["soc_end_pct"],10.43,places=2)

    def test_only_measured_extra_charge_earns_a_reserve(self):
        old=dict(profile=None,cap=8000,at=900,started=900,soc=50,until=1800,
                 credit=0,base_w=1000,extra_w=1000)
        self.assertEqual(plan.reserve_credit(None,MODEL,60,1800,800),0)
        self.assertEqual(plan.reserve_credit(old,MODEL,52,1800,800),0)
        self.assertAlmostEqual(plan.reserve_credit(old,MODEL,55,1800,800),170)
        self.assertEqual(plan.reserve_credit(old,MODEL,55,1800,1500),0)
        self.assertEqual(plan.reserve_credit(old,MODEL,55,2700,800),0)
        held=dict(old,credit=170,base_w=0,extra_w=0)
        self.assertAlmostEqual(plan.reserve_credit(held,MODEL,49,1800,800),90)
        self.assertEqual(plan.reserve_credit(held,MODEL,47,1800,800),0)
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"reserve.sqlite3"
            self.assertIsNone(plan.reserve_record(path))
            plan.reserve_record(path,dict(old,started=1000,credit=75))
            plan.reserve_record(path,old)
            self.assertEqual(plan.reserve_record(path)["credit"],75)

    def test_solcast_half_hours_keep_power_across_dst_and_reject_overlap(self):
        rows = [{"period_start": "2026-10-25T02:30:00+02:00", "pv_estimate": 1.25},
                {"period_start": "2026-10-25T02:00:00+01:00", "pv_estimate": 0}]
        ha = SimpleNamespace(state=lambda _: {"state": "2", "attributes": {"detailedForecast": rows}})
        first = plan.stamp(rows[0]["period_start"])
        self.assertEqual(plan.solcast_quarters(ha, ["sensor.today"]),
                         {first: 1250, first+900: 1250, first+1800: 0, first+2700: 0})
        with self.assertRaises(plan.PlanError):
            plan.solcast_quarters(ha, ["sensor.today", "sensor.duplicate"])
        rows.clear()
        with self.assertRaises(plan.PlanError):
            plan.solcast_quarters(ha, ["sensor.today"])

    def test_recovery_policy_retries_late_releases_and_stale_plans(self):
        pkg = planner_package()
        self.assertEqual(pkg["input_text"]["vp_plan_session"]["initial"], "pending")
        action = next(a for a in pkg["automation"] if a["id"] == "vp_bundle_refresh_quarter_plan")
        self.assertEqual({t["seconds"] for t in action["triggers"] if t.get("id") == "inhalen"}, {22, 52})
        t0 = plan.midnight(date(2026, 11, 17), TZ)
        now = t0 + 909
        sid = plan.iso(now - 8)
        states = {
            "input_select.vp_mode": ("Automatisch", now - 6),
            "input_boolean.vp_control_enabled": ("on", now - 4),
            "input_text.vp_release_session": (sid, now - 3),
            "input_text.vp_plan_session": (sid, now - 8),
            "sensor.vp_plan": ("ready", now - 1),
            "sensor.vp_prices": ("96", t0),
            "input_select.vp_price_source": ("Test", t0),
        }
        attrs = {"solve_started_at": plan.iso(now - 2), "valid_until": plan.iso(t0 + 1800),
                 "session_id": sid, "valid": True, "price_source": "Test"}
        active = 0

        class States:
            def __call__(self, entity):
                return states[entity][0]
            def __getitem__(self, entity):
                if entity in states:
                    stamp = states[entity][1]
                    return SimpleNamespace(last_changed=plan.iso(stamp), last_updated=plan.iso(stamp))
                return None

        def as_timestamp(value, default=None):
            try:
                return plan.timestamp(value)
            except (ValueError, TypeError):
                return default

        env = Environment(undefined=StrictUndefined)
        template = env.from_string(action["conditions"][1]["value_template"])
        def retry():
            result = template.render(now=lambda: datetime.fromtimestamp(now, plan.UTC),
                trigger=SimpleNamespace(id="inhalen"), this=SimpleNamespace(entity_id="automation.test"),
                states=States(), as_timestamp=as_timestamp,
                is_state=lambda entity, value: states[entity][0] == value,
                state_attr=lambda entity, attr: active if attr == "current" else attrs.get(attr))
            return result.strip() == "True"

        self.assertFalse(retry())
        for field, changed in (("session_id", plan.iso(t0 - 600)), ("solve_started_at", plan.iso(t0 + 899)),
                               ("solve_started_at", plan.iso(now - 5)), ("valid", False)):
            original = attrs[field]
            with self.subTest(field=field):
                attrs[field] = changed
                self.assertTrue(retry())
                attrs[field] = original
        states["sensor.vp_plan"] = ("unavailable", now)
        self.assertTrue(retry())
        active = 1
        self.assertFalse(retry())

    def test_ranks_cover_both_dst_transitions_and_ties(self):
        for day, n, low, high in [(date(2026, 3, 29), 92, 32, 28),
                                  (date(2026, 10, 25), 100, 35, 30),
                                  (date(2026, 9, 1), 96, 34, 29)]:
            slots = day_prices(day)
            rows = plan.ranked_slots(list(reversed(slots)), plan.stamp(slots[0]["start"]), TZ)
            self.assertEqual([r["band"] for r in rows], ["low"] * low + ["middle"] * (n-low-high) + ["high"] * high)
            self.assertEqual(len({r["t"] for r in rows}), n)

    def test_hourly_contract_keeps_whole_hours_on_short_and_long_days(self):
        for d in (date(2026, 3, 29), date(2026, 10, 25)):
            slots = day_prices(d)
            start = plan.stamp(slots[0]["start"])
            flat = plan.ranked_slots(slots, start, TZ, 60)
            self.assertEqual({r["band"] for r in flat}, {"middle"})
            for i, slot in enumerate(slots):
                slot["price"] = (i // 4) / 100
            rows = plan.ranked_slots(slots, start, TZ, 60)
            for i in range(0, len(rows), 4):
                self.assertEqual(len({r["band"] for r in rows[i:i+4]}), 1)
            slots[2]["price"] = -0.22
            with self.assertRaises(plan.PlanError):
                plan.ranked_slots(slots, start, TZ, 60)

    def test_missing_current_day_and_duplicates(self):
        prices = day_prices(date(2026, 11, 4))
        now = plan.stamp(prices[20]["start"])
        for bad in (prices[1:], prices + [prices[0]]):
            with self.assertRaises(plan.PlanError):
                plan.ranked_slots(bad, now, TZ)

    def test_history_and_cooking_use_complete_evening(self):
        day = date(2026, 11, 16)
        start = plan.stamp(datetime.combine(day, datetime.min.time().replace(hour=17), TZ))
        history = {start - d*86400 + i*900: 3000 if i == 0 else 200
                   for d in [1, 2] for i in range(8)}
        self.assertEqual(plan.past_quarters(start, TZ, history), 3000)
        rows = [{"t": start + i*900, "band": "high", "load_w": 400, "cooking_w": 0} for i in range(2)]
        plan.cooking_margin(rows, history, TZ, [17, 19])
        self.assertEqual([r["cooking_w"] for r in rows], [2400, 0])
        self.assertEqual(sum(r["load_w"] for r in rows), 3200)

    def test_sale_reserves_home_demand_and_values_replacement_after_losses(self):
        start = plan.stamp(datetime(2026, 12, 3, 23, 0, tzinfo=TZ))
        rows = [dict(t=start+i*900, band="high" if i < 4 else "low", price=0.25, sell=0.4,
                     load_w=800, pv_w=0) for i in range(12)]
        rows[2]["sell"] = 0.55
        slots = [{"power_w": 0} for _ in rows]
        def offers():
            return plan.sale_opportunities(rows, MODEL, TZ, 500, slots)
        first = offers()[0]
        self.assertAlmostEqual(first["house_reserve_pct"], 100*(800+500)/(8000*0.92))
        self.assertEqual(first["refill_at"], plan.iso(start+3600))
        self.assertFalse(first["automatic"])
        self.assertTrue(offers()[2]["automatic"])
        self.assertGreaterEqual(first["floor_pct"], 95 - 100*4000*0.92/8000)
        slots[2]["power_w"] = 300
        self.assertTrue(offers()[0]["automatic"])
        self.assertFalse(offers()[2])
        rows[0]["sell"] = 0.28  # The gross price difference cannot pay conversion losses.
        self.assertFalse(offers()[0])
        rows[1]["load_w"] = 40000
        self.assertFalse(offers()[1])
        self.assertFalse(plan.sale_opportunities(rows[:4], MODEL, TZ, 500, slots[:4])[2])

    def test_last_three_calendar_days_with_incomplete_quarters(self):
        start = plan.stamp(datetime(2026, 11, 16, 17, tzinfo=TZ))  # Monday
        points = [(4, 0, 900), (4, 300, 900), (4, 600, 900), (3, 0, 300),
                  (2, 300, 100), (2, 600, 200), (1, 600, 150)]
        class HA:
            def state(self, _):
                return {"attributes": {"unit_of_measurement": "W"}}
            def service(self, _, params):
                return {"statistics": {"meter": [{"start": plan.iso(start - n*86400 + offset), "mean": value}
                                                  for n, offset, value in points]}}
        complete, available = plan.house_history(HA(), "meter", start)
        self.assertEqual(plan.past_quarters(start, TZ, complete), 900)
        self.assertEqual(plan.past_quarters(start, TZ, available, "previous_three_days"), 200)
        self.assertEqual(len(complete), 1)  # Incomplete quarters never contribute a cooking margin.
        with self.assertRaises(plan.PlanError):
            plan.past_quarters(start + 900, TZ, available, "previous_three_days")

    def test_contract_export_preserves_negative_prices_and_changes_year_locally(self):
        year = 2026
        start = plan.stamp(datetime(year, 12, 31, 7, tzinfo=TZ))
        offsets = (0, 3600, 4500, 9*3600, 17*3600, 25*3600)
        values = (2, 2, -2, 2, 2, 2)
        source = [{"s": plan.iso(start+d), "e": plan.iso(start+d+900), "market": {"raw": v}}
                  for d, v in zip(offsets, values)]
        cfg = dict(entity="market", attribute="rows", start_field="s", end_field="e", price_field="market.raw",
                   scale_to_eur_kwh=0.1, add_eur_kwh_by_year={str(year): 0.05}, daylight_positive_fraction=0.25)
        class HA:
            def state(self, entity):
                if entity == "market":
                    return {"state": "ready", "attributes": {"rows": source}}
                return {"state": "below_horizon", "attributes": {"next_rising": plan.iso(start+3600),
                                                                 "next_setting": plan.iso(start+9*3600)}}
        prices = plan.contract_export_series(HA(), cfg, TZ, start)
        for actual, expected in zip(prices.values(), (0.25, 0.30, -0.15, 0.25, 0.20, 0.25)):
            self.assertAlmostEqual(actual, expected)
        with self.assertRaises(plan.PlanError):
            plan.contract_export_series(HA(), dict(cfg, scale_to_eur_kwh=0), TZ, start)
        with self.assertRaises(plan.PlanError):
            plan.contract_export_series(HA(), cfg, TZ, start+86400)

    def test_roundtrip_http_with_real_wire_schema(self):
        now = datetime.now(plan.UTC).timestamp()
        today = datetime.fromtimestamp(now, TZ).date()
        prices = day_prices(today) + day_prices(today + timedelta(days=1))
        start = int(now // 900) * 900
        seen = []
        requests = []
        scenario = {"solve": "ok", "solved": False}
        session = plan.iso(now - 10)
        price_revision = plan.iso(now - 2)
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def send(self, obj):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(obj).encode())
            def do_GET(self):
                switched = scenario["solved"]
                states = {"/api/config": {"time_zone": "Europe/Amsterdam"},
                          "/api/states/input_text.vp_plan_session": {
                              "state": "stopped" if switched and scenario["solve"] == "shutdown" else session},
                          "/api/states/input_number.vp_app_charge_limit_w": {"state": "675.0", "last_changed": session},
                          "/api/states/input_boolean.vp_control_enabled": {"state": "off"},
                          "/api/states/input_select.vp_strategy": {"state": "Prijsbanden"},
                          "/api/states/sensor.vp_soc": {"state":"50","attributes":{"source_reported_ts":now}},
                          "/api/states/sensor.vp_prices": {"state":str(len(prices)),
                              "last_updated": (plan.iso(now) if switched and scenario["solve"] == "tariff" else price_revision),
                              "attributes":{
                              "source":"Testbron", "status":"ok", "slots":prices}},
                          "/api/states/input_select.vp_price_source": {"state":"Testbron"}}
                if self.path in ("/api/states/input_number.vp_app_discharge_limit_w","/api/states/sensor.vp_bediening"):
                    self.send_error(404)
                    return
                self.send(states[self.path])
            def do_POST(self):
                scenario["solved"] = True
                seen.append(self.path)
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append(data)
                reply = {"action": plan.ACTION, "dry_run": True, "status": "ok", "plan": [],
                         "timestamp": datetime.now(plan.UTC).isoformat()}
                for i in range(data["prediction_horizon"]):
                    reply["plan"].append({"timestamp": plan.iso(start + i * 900),
                        "P_Load": data["load_power_forecast"][i], "P_PV": data["pv_power_forecast"][i], "P_batt": 0,
                        "unit_load_cost": data["load_cost_forecast"][i], "unit_prod_price": 0.04,
                        "optim_status": "Optimal", "SOC_opt": 0.5})
                self.send(reply)

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server, tempfile.TemporaryDirectory() as tmp:
            th = threading.Thread(target=server.serve_forever, daemon=True)
            th.start()
            addr = "http://127.0.0.1:" + str(server.server_port)
            config = {"ha_url":addr,"emhass_url":addr,"ha_token":"dummy","emhass_token":"dummy",
                      "model":dict(MODEL, installation_profile="plug_4"),"load":{"mode":"hourly_profile","hourly_w":[405]*24},
                      "pv":{"mode":"no_pv"},"export_price":{"mode":"fixed","eur_kwh":0.04}}
            path = Path(tmp, "config.json")
            path.write_text(json.dumps(config))
            try:
                answer = plan.run(path)
                for reason, message in (("shutdown", "startsessie"), ("tariff", "tarieven")):
                    scenario.update(solve=reason, solved=False)
                    with self.subTest(reason=reason), self.assertRaisesRegex(plan.PlanError, message):
                        plan.run(path)
            finally:
                server.shutdown()
                th.join(timeout=2)
        self.assertTrue(answer["valid"])
        self.assertEqual((answer["planned_charge_limit_w"], answer["planned_discharge_limit_w"]), (675, 800))
        self.assertEqual(requests[0]["battery_charge_power_max"], 675)
        self.assertEqual(requests[0]["inverter_ac_input_max"], 675)
        # EMHASS scales its virtual battery limit inversely to the availability
        # factor. The separate inverter limit below is already in AC watts.
        self.assertAlmostEqual(requests[0]["battery_discharge_power_max"] * MODEL["charge_efficiency"], 800)
        self.assertEqual(requests[0]["inverter_ac_output_max"], 800)
        self.assertEqual(answer["installation_profile"], "plug_4")
        package = planner_package()
        self.assertIn("installation_profile", package["command_line"][0]["sensor"]["json_attributes"])
        self.assertEqual(answer["slots"][0]["start"], plan.iso(start))
        self.assertEqual(answer["price_source"], "Testbron")
        self.assertEqual(answer["session_id"], session)
        self.assertEqual(answer["prices_updated_at"], price_revision)
        self.assertLessEqual(plan.timestamp(session), plan.timestamp(answer["solve_started_at"]))
        self.assertLessEqual(plan.timestamp(answer["solve_started_at"]), plan.timestamp(answer["generated_at"]))
        self.assertEqual(answer["valid_until"], plan.iso(start + 900))
        self.assertEqual(seen, ["/api/v1/dry-run/naive-mpc-optim"] * 3)

    def test_dashboard_minimum_never_relaxes_a_stricter_model(self):
        model = dict(MODEL, soc_min=12, soc_max=90)
        for value, expected in ((10,12),(15,15),(20,20)):
            result = plan.planning_model(model, {"sensor.vp_bediening": {"state": value}})
            self.assertEqual(result["soc_min"], expected)
        self.assertEqual(model["soc_min"], 12)
        with self.assertRaises(plan.PlanError):
            plan.planning_model(model, {"sensor.vp_bediening": {"state": 90}})

    def test_app_limits_are_optional_and_never_raise_a_limit(self):
        model = dict(MODEL, charge_w=3680, discharge_w=3565)
        charge, discharge = plan.APP_LIMITS
        self.assertEqual(plan.planning_model(model, {}), model)
        for given, expected in [((0, 0), (3680, 3565)), ((3200, 0), (3200, 3565)),
                                ((0, 1800), (3680, 1800)), ((3200, 3680), (3200, 3565)),
                                ((800, 900), (800, 900))]:
            with self.subTest(given=given):
                seen = {charge: {"state": given[0]}, discharge: {"state": given[1]}}
                use = plan.planning_model(model, seen)
                self.assertEqual((use["charge_w"], use["discharge_w"]), expected)
                self.assertEqual((model["charge_w"], model["discharge_w"]), (3680, 3565))
                row = dict(band="low", load_w=500, pv_w=0, price=.2, sell=.04)
                body = plan.solve_body([row], use, 50, True)
                self.assertEqual((body["inverter_ac_input_max"], body["inverter_ac_output_max"]), expected)
                plug = plan.model_config(None, dict(model, installation_profile="plug_8"))
                self.assertEqual(plan.planning_model(plug, seen), plug)

    def test_app_inputs_distinguish_missing_from_failed_reads(self):
        def read(value, restored=False):
            def state(entity):
                if isinstance(value, Exception):
                    raise value
                return {"state": value, "attributes": {"restored": restored}, "last_changed": plan.iso(1234)}
            return plan.app_bindings(SimpleNamespace(state=state))
        self.assertEqual(read(plan.MissingState("404")), {})
        self.assertEqual(read("3200.0")["input_number.vp_app_charge_limit_w"], {"state": 3200, "changed": 1234})
        for value in (None, True, "unknown", "unavailable", "nan", "0.5", -1, 3681, plan.PlanError("timeout")):
            with self.subTest(value=value), self.assertRaises(plan.PlanError):
                read(value)
        with self.assertRaises(plan.PlanError):
            read("0", restored=True)

    def test_app_limits_trigger_new_plan_and_expose_effective_watts(self):
        package = planner_package()
        routine = next(a for a in package["automation"] if "inhalen" in str(a["triggers"]))
        for entity in plan.APP_LIMITS:
            self.assertTrue(any(entity in t.get("entity_id", []) for t in routine["triggers"]))
            self.assertIn(entity, str(routine["conditions"]))
        for field in ("planned_charge_limit_w", "planned_discharge_limit_w"):
            self.assertIn(field, package["command_line"][0]["sensor"]["json_attributes"])

    def test_enabled_physical_control_always_caps_model(self):
        class Limits:
            values = {"main_limit_a": 25, "branch_limit_a": 16,
                      "charge_limit_w": 3680, "discharge_limit_w": 2400}

            def state(self, entity):
                return {"state": self.values[entity.removeprefix("input_number.vp_")]}

        ha = Limits()
        model = dict(MODEL, installation_profile="fixed_8", grid_w=30000,
                     charge_w=3680, discharge_w=3680, use_control_limits=False)
        physical = plan.model_config(ha, model, control_enabled=True)
        self.assertEqual((physical["grid_w"], physical["charge_w"], physical["discharge_w"]), (5635, 3680, 2400))
        ha.values["main_limit_a"] = 63
        for profile, budget in (("fixed_8", 5635), ("fixed_8@single-35", 7935), ("fixed_8@L3-40", 9085)):
            self.assertEqual(plan.model_config(ha, dict(model, installation_profile=profile), True)["grid_w"], budget)
        ha.values["branch_limit_a"] = 15.5
        self.assertEqual(plan.model_config(ha, model, True)["charge_w"], 3565)
        ha.values["charge_limit_w"] = 800
        self.assertEqual(plan.model_config(ha, model, True)["charge_w"], 800)
        ha.values["charge_limit_w"] = 0
        with self.assertRaises(plan.PlanError):
            plan.model_config(ha, model, True)
        self.assertEqual(plan.model_config(ha, model, False)["charge_w"], 3680)
        self.assertEqual(plan.model_config(ha, dict(model, charge_w=4000))["charge_w"], 3680)

    def test_design_ceiling_applies_independent_of_control_helpers(self):
        for kwh in (4, 8, 12, 16):
            for connection, watts in (("plug", 800), ("fixed", 2000 if kwh == 4 else 3680)):
                profile = f"{connection}_{kwh}"
                model = dict(MODEL, installation_profile=profile, capacity_wh=100000,
                             charge_w=10000, discharge_w=20000)
                with self.subTest(profile=profile):
                    planned = plan.model_config(None, model)
                    self.assertEqual((planned["capacity_wh"], planned["charge_w"], planned["discharge_w"]),
                                     (1000 * kwh, watts, watts))
                    lowered = plan.model_config(None, dict(model, capacity_wh=3900, discharge_w=600))
                    self.assertEqual((lowered["capacity_wh"], lowered["discharge_w"]), (3900, 600))

    def test_unconfirmed_models_can_simulate_but_never_plan_physical_dispatch(self):
        for value in (None, "monitor_only", "fixed_7", []):
            model = dict(MODEL) if value is None else dict(MODEL, installation_profile=value)
            with self.subTest(value=value):
                self.assertEqual(plan.model_config(None, model)["charge_w"], MODEL["charge_w"])
                with self.assertRaisesRegex(plan.PlanError, "installatieprofiel"):
                    plan.model_config(None, model, control_enabled=True)
        with self.assertRaises(plan.PlanError):
            plan.model_config(None, dict(MODEL, charge_w=4000))

    def test_mismatched_or_out_of_band_solve_rejected(self):
        start = plan.midnight(date(2026, 11, 17), TZ)
        rows = [{"t":start+i*900,"band":band,"price":price, "sell":0.05,
                 "load_w":800,"pv_w":100,"cooking_w":0}
                for i,(band,price) in enumerate([("middle",0.21),("high",0.32)])]
        body = plan.solve_body(rows, MODEL, 60)
        self.assertEqual(body["maximum_power_from_grid"], [700,700])
        self.assertEqual(body["battery_discharge_availability"], [0,1])
        self.assertLess(body["weight_battery_discharge"][1], 0)
        response = {"dry_run":True,"action":plan.ACTION,"status":"ok","timestamp":plan.iso(start+2),
                    "plan":[{"timestamp":plan.iso(r["t"]),"P_PV":100,"P_Load":800,"unit_load_cost":r["price"],
                    "unit_prod_price":0.05,"P_batt":0 if i==0 else 700,"SOC_opt":0.55,"optim_status":"Optimal"}
                    for i,r in enumerate(rows)]}
        accepted = plan.validate(response,rows,body,start+2,start+3,physical_model=MODEL)
        self.assertEqual(accepted["slots"][1]["power_w"], -700)
        for idx, field, value in [(0,"P_batt",-200),(1,"P_batt",850),(1,"timestamp",plan.iso(start)),
                                  (1,"unit_load_cost",0.9),(0,"P_Load",1000),(1,"SOC_opt",0.99)]:
            wrong=copy.deepcopy(response)
            wrong["plan"][idx][field]=value
            with self.assertRaises(plan.PlanError):
                plan.validate(wrong,rows,body,start+2,start+3,physical_model=MODEL)
        with self.assertRaises(plan.PlanError):
            plan.validate(response,rows,body,start+2,start+902,physical_model=MODEL)


if __name__ == "__main__":
    unittest.main()
