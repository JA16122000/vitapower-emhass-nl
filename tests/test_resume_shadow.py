"""Pure transition replays. No optimizer, HA service or device is invoked."""
import copy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "planner"))
import resume_shadow as shadow


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def seal(plan):
    plan.pop("plan_revision", None)
    plan["plan_revision"] = hashlib.sha256(json.dumps(plan, sort_keys=True, allow_nan=False).encode()).hexdigest()[:16]


class ResumeReplay(unittest.TestCase):
    q = 1800000000
    now = q + 302

    def sample(self, mode="NOM", watts=-600, ahead=True, profile="fixed_8"):
        q = self.q
        values = {
            "input_text.vp_plan_session": iso(q-700),
            "input_text.vp_release_session": iso(q-700),
            "input_boolean.vp_control_enabled": "on",
            shadow.MODE: mode,
            "input_select.vp_price_source": "Example",
            "input_select.vp_strategy": "Vooruit plannen" if ahead else "Prijsbanden",
            "input_number.vp_main_limit_a": "25.0", "input_number.vp_branch_limit_a": "16",
            "input_number.vp_charge_limit_w": "3680", "input_number.vp_discharge_limit_w": "3680",
            "input_number.vp_app_charge_limit_w": 3200, "input_number.vp_app_discharge_limit_w": 0,
            "input_number.vp_avondbuffer_kwh": "0.5", "sensor.vp_bediening": 15,
        }
        before = {k: dict(state=v, changed=q-600) for k, v in values.items()}
        before[shadow.MODE]["changed"] = q+10
        context = dict(bindings=before, config_revision="d"*64, session_id=iso(q-700),
                       prices_updated_at=iso(q-500), price_source="Example")
        after = copy.deepcopy(context)
        after["bindings"][shadow.MODE] = dict(state="Automatisch", changed=q+300)
        slots = [dict(start=iso(t), end=iso(t+900), load_w=900, pv_w=100, price=0.28,
                      export_price=0.14, band="high" if watts < 0 else "low", power_w=watts,
                      soc_end_pct=50+watts/600, cooking_w=0) for t in (q, q+900)]
        slots[0].update(soc_start_pct=50, modeled_seconds=810)
        if ahead:
            slots[0].update(lookahead=True, forecast_net_w=4000, sale={"floor_pct": 25})
        plan = dict(state="ready", valid=True, reason="", solve_started_at=iso(q+90),
                    generated_at=iso(q+93), valid_until=iso(q+900), installation_profile=profile,
                    session_id=iso(q-700), price_source="Example", prices_updated_at=iso(q-500),
                    slots=slots, planned_charge_limit_w=800, planned_discharge_limit_w=800)
        seal(plan)
        record = {"plan": plan, "context": context}
        live = dict(previous_mode=mode, previous_changed=q+10, profile=profile, soc_pct=50,
                    soc_at=q+299, grid_w=800, grid_at=q+301.2, ac_w=0, ac_at=q+301.5,
                    charge_limit_w=3200, discharge_limit_w=3680, minimum_pct=15, maximum_pct=98,
                    limits_at=q+296, healthy=True, owned=True, ev_hold=False, job_active=False,
                    override=False, warning=False, remote=True, paused=False, sale_active=False)
        return record, after, live

    def rejected(self, args, why=None, now=None):
        out = shadow.assess_resume(*args, self.now if now is None else now)
        self.assertIs(out["eligible"], False, out)
        self.assertIs(out["shadow"], True)
        self.assertIsNone(out["direction"])
        self.assertIsNone(out["planned_w"])
        if why:
            self.assertEqual(out["reason"], why)

    def test_manual_edges_are_observations_only(self):
        for mode in ("Laden", "Verkopen", "Ontladen", "Stand-by", "NOM"):
            for ahead in (True, False):
                for watts, expected in ((600, "charge"), (-600, "discharge"), (0, "idle")):
                    args = self.sample(mode, watts, ahead)
                    immutable = copy.deepcopy(args)
                    result = shadow.assess_resume(*args, self.now)
                    self.assertTrue(result["eligible"], (mode, ahead, watts, result))
                    self.assertEqual(result["direction"], expected)
                    self.assertEqual(result["planned_w"], watts)
                    self.assertEqual(result["net_delta_w"], 0)
                    self.assertEqual(args, immutable)
                    self.assertEqual(result, shadow.assess_resume(*args, self.now))
                    for forbidden in ("slots", "state", "valid", "sale", "power_w", "target", "override"):
                        self.assertNotIn(forbidden, result)

    def test_settings_must_match_including_the_original_change_times(self):
        for key in self.sample()[1]["bindings"]:
            args = self.sample()
            args[1]["bindings"][key]["changed"] += 30
            self.rejected(args)
        for key in ("price_source", "prices_updated_at", "session_id", "config_revision"):
            args = self.sample()
            args[1][key] = "different"
            self.rejected(args)
        for key in ("input_boolean.vp_control_enabled", "input_text.vp_release_session",
                    "input_number.vp_app_charge_limit_w", "sensor.vp_bediening", "input_select.vp_strategy"):
            args = self.sample()
            del args[0]["context"]["bindings"][key], args[1]["bindings"][key]
            self.rejected(args)

    def test_mode_provenance_does_not_reset_the_clock(self):
        for mode in ("Automatisch", "", "Rust", "unknown"):
            self.rejected(self.sample(mode))
        for change in (dict(previous_mode="Stand-by"), dict(previous_changed=self.q+11),
                       dict(previous_changed=None)):
            args = self.sample()
            args[2].update(change)
            self.rejected(args)
        for t in (self.q+91, self.now+1):
            args = self.sample()
            args[1]["bindings"][shadow.MODE]["changed"] = t
            self.rejected(args, "mode_history")
        self.rejected(self.sample(), "window_closed", self.q+305)
        self.rejected(self.sample(), "quarter", self.q+900)

    def test_malformed_overlap_late_or_incomplete_result(self):
        for change in (dict(valid=1), dict(state="invalid"), dict(slots=[]),
                       dict(solve_started_at=iso(self.q-1)), dict(generated_at=iso(self.q+301)),
                       dict(valid_until=iso(self.q+1800)), dict(valid_until="2099-12-31T22:00:00")):
            args = self.sample()
            plan = args[0]["plan"]
            plan.update(change)
            seal(plan)
            self.rejected(args)
        args = self.sample()
        args[0]["plan"]["slots"][1] = args[0]["plan"]["slots"][0]
        seal(args[0]["plan"])
        self.rejected(args, "slots")
        args = self.sample()
        args[0]["plan"]["slots"][0]["power_w"] = -100
        self.rejected(args, "plan_revision")

    def test_all_live_conditions_are_required_and_fail_closed(self):
        for key, value in self.sample()[2].items():
            args = self.sample()
            del args[2][key]
            self.rejected(args)
            for invalid in ((not value, int(value), str(value)) if isinstance(value, bool)
                            else (None, float("nan"), float("inf"), True)):
                args[2][key] = invalid
                self.rejected(args)
        for malformed in (None, 42, False, [], {}, {"plan": "unavailable"}):
            for i in range(3):
                args = list(self.sample())
                args[i] = malformed
                self.rejected(args)

    def test_fresh_samples_after_transition(self):
        for key, age in (("grid_at", 2.5), ("ac_at", 2.5), ("limits_at", 16), ("soc_at", 20)):
            for timestamp in (self.now-age-.01, self.now+.01):
                args = self.sample()
                args[2][key] = timestamp
                self.rejected(args)
        args = self.sample()
        args[2]["grid_at"] = self.q+299.9
        self.rejected(args, "pre_transition_sample")
        args[2].update(grid_at=self.q+300.5, ac_at=self.q+302.6)
        self.rejected(args, "sample_skew", self.now+.7)

    def test_profile_and_effective_physical_power_limits(self):
        for connection in ("plug", "fixed"):
            for kwh in (4, 8, 12, 16):
                for suffix in ("", "@L3-25", "@single-40"):
                    args = self.sample(profile=f"{connection}_{kwh}{suffix}")
                    self.assertTrue(shadow.assess_resume(*args, self.now)["eligible"])
        for bad in ("monitor_only", "unknown", "fixed_8@L4-25", "plug_6"):
            self.rejected(self.sample(profile=bad), "profile")
        for key, value in (("installation_profile", "fixed_16"), ("planned_charge_limit_w", 3201),
                           ("planned_discharge_limit_w", 801)):
            args = self.sample(profile="plug_8")
            args[0]["plan"][key] = value
            seal(args[0]["plan"])
            self.rejected(args)
        for power in (600, -600):
            args = self.sample(watts=power)
            args[2]["charge_limit_w" if power > 0 else "discharge_limit_w"] = 599
            self.rejected(args)

    def test_no_stale_forecast_or_soc_after_a_manual_task(self):
        args = self.sample(watts=0)
        args[2].update(grid_w=1199, ac_w=100, soc_pct=50.4)
        self.assertTrue(shadow.assess_resume(*args, self.now)["eligible"])
        args[2]["ac_w"] = 101
        self.rejected(args, "load_changed")
        args[2].update(ac_w=0, soc_pct=50.401)
        self.rejected(args, "soc_changed")
        args = self.sample()
        args[2].update(minimum_pct=50)
        self.rejected(args, "soc_limits")
        args = self.sample(watts=600)
        args[2].update(maximum_pct=50)
        self.rejected(args, "soc_limits")

    def test_no_inherited_export_or_direct_power_reversal(self):
        for power in (600, -600):
            args = self.sample(watts=power)
            args[2].update(ac_w=power, grid_w=800-power)
            self.rejected(args, "direction_change")
        args = self.sample("Verkopen")
        args[2]["grid_w"] = 400
        self.rejected(args, "export_risk")
        for key in ("sale_active", "job_active", "override", "ev_hold"):
            args = self.sample("Verkopen")
            args[2][key] = True
            args[2]["healthy"] = False
            del args[2]["grid_at"]
            self.rejected(args, key)
        args = self.sample(watts=600, ahead=False)
        args[0]["plan"]["slots"][0].update(band="middle", load_w=100, pv_w=900)
        seal(args[0]["plan"])
        args[2].update(grid_w=-610)
        self.rejected(args, "solar_shortfall")
        args[2].update(grid_w=-625)
        self.assertTrue(shadow.assess_resume(*args, self.now)["eligible"])


if __name__ == "__main__":
    unittest.main()
