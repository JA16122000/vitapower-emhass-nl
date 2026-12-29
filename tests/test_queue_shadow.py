"""Counterfactual queue tests, using only synthetic planner input."""

from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "planner"))
from queue_shadow import observe_queue


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


class ShadowQueueTests(unittest.TestCase):
    q = 1800000000

    def setUp(self):
        q = self.q
        sid = iso(q - 300)
        states = {
            "input_text.vp_plan_session": sid,
            "input_text.vp_release_session": sid,
            "input_select.vp_mode": "Automatisch",
            "input_select.vp_strategy": "Vooruit plannen",
            "input_boolean.vp_control_enabled": "on",
            "input_select.vp_price_source": "Private supplier",
            "input_number.vp_main_limit_a": "25",
            "input_number.vp_branch_limit_a": "16",
            "input_number.vp_charge_limit_w": "3200",
            "input_number.vp_discharge_limit_w": "3680",
            "input_number.vp_avondbuffer_kwh": "0.5",
            "input_number.vp_app_charge_limit_w": 2700,
            "input_number.vp_app_discharge_limit_w": 3680,
            "sensor.vp_bediening": 15,
        }
        self.context = dict(config_revision="c"*64, session_id=sid, price_source="Private supplier",
                            prices_updated_at=iso(q - 180),
                            bindings={k: dict(state=v, changed=q - 300) for k, v in states.items()})
        self.inputs = {
            "rows": [dict(t=q+i*900, band="high", load_w=500, pv_w=260, price=.26, sell=.15)
                     for i in range(4)],
            "model": dict(installation_profile="fixed_8", capacity_wh=8000, soc_min=15, soc_max=100,
                          grid_w=5600, charge_w=2700, discharge_w=3680,
                          charge_efficiency=.94, discharge_efficiency=.93),
            "soc": 47.2,
        }

    def observe(self, last=None, offset=101, **kwargs):
        at = self.q + offset
        args = dict(reason="periodiek", requested_at=at-.1, started_at=at, finished_at=at+.5,
                    context=self.context, inputs=self.inputs, accepted=True)
        args.update(kwargs)
        result = observe_queue(last, **args)
        self.assertEqual(result["avoided"], int(result["action"] == "coalesce"))
        self.assertEqual(result, json.loads(json.dumps(result, allow_nan=False)))
        return result

    def test_periodic_wakeups_covering_the_same_inputs_do_not_extend_the_window(self):
        last = self.observe(reason="automatisch")
        self.assertEqual(last["action"], "solve")
        for offset in range(102, 107):
            last = self.observe(last, offset, reason="inhalen" if offset % 2 else "periodiek")
            self.assertEqual(last["avoided"], 1)
            self.assertEqual(last["anchor_at"], self.q+101)
        last = self.observe(last, 106.001, requested_at=self.q+106.001)
        self.assertEqual(last["reason"], "overlap")
        self.assertEqual(last["avoided"], 0)
        original = self.observe()
        self.assertEqual(self.observe(original, 106.001)["reason"], "window_elapsed")
        self.assertEqual(self.observe(original, 401)["action"], "solve")

    def test_automatic_return_is_never_suppressed(self):
        prior = self.observe()
        for reason in ("automatisch", "volgend_kwartier", "einde_huispiek", "gewijzigde_vraag",
                       "prijzen", "prijsbron", "reserve", "sessie_of_instelling",
                       "sturing_ingeschakeld", "handmatig"):
            with self.subTest(reason=reason):
                result = self.observe(prior, 102, reason=reason)
                self.assertEqual(result["action"], "solve")
        resumed = self.observe(prior, 102, reason="automatisch", resumed=True)
        self.assertEqual(resumed["action"], "background")
        self.assertEqual(self.observe(resumed, 103)["avoided"], 1)
        self.assertEqual(self.observe(resumed, 103, resumed=True)["avoided"], 0)

    def test_each_input_and_each_binding_timestamp_matters(self):
        first = self.observe()
        for entity in self.context["bindings"]:
            with self.subTest(entity=entity):
                changed = deepcopy(self.context)
                changed["bindings"][entity]["changed"] = self.q + 101.5
                self.assertEqual(self.observe(first, 102, context=changed)["reason"], "inputs_changed")
        for changed in (dict(config_revision="d"*64), dict(prices_updated_at=iso(self.q+101))):
            self.assertEqual(self.observe(first, 102, context={**self.context, **changed})["avoided"], 0)
        for k in self.inputs["model"]:
            with self.subTest(model=k):
                changed = deepcopy(self.inputs)
                changed["model"][k] = "fixed_16" if k == "installation_profile" else .91
                self.assertEqual(self.observe(first, 102, inputs=changed)["avoided"], 0)
        for i in range(len(self.inputs["rows"])):
            for k in ("load_w", "pv_w", "price", "sell", "band", "cooking_w", "upside_w"):
                with self.subTest(row=i, field=k):
                    changed = deepcopy(self.inputs)
                    changed["rows"][i][k] = "low" if k == "band" else .17
                    self.assertEqual(self.observe(first, 102, inputs=changed)["reason"], "inputs_changed")
        self.assertEqual(self.observe(first, 102, inputs=dict(self.inputs, soc=47.6))["avoided"], 0)

    def test_unknown_or_unavailable_input_cannot_be_evidence(self):
        first = self.observe()
        public = dict(self.inputs, rows=[dict(start=iso(self.q), power_w=500)]*2)
        for key in ("reason", "requested_at", "started_at", "finished_at", "busy_count",
                    "accepted", "inputs", "context"):
            self.assertEqual(self.observe(first, 102, **{key: None})["action"], "unknown")
        for missing in (dict(inputs=public), dict(inputs={}), dict(inputs=dict(self.inputs, rows=[])),
                        dict(inputs=dict(self.inputs, soc=True)), dict(context={}),
                        dict(started_at=float("inf")), dict(finished_at=False),
                        dict(requested_at=self.q+102.1), dict(finished_at=self.q+101),
                        dict(accepted=1), dict(busy_count=-1), dict(busy_count=False),
                        dict(context=dict(self.context, session_id="2026-12-29T00:00:00")),
                        dict(context=dict(self.context, prices_updated_at=iso(self.q+500))),
                        dict(reason="unknown"), dict(inputs=dict(self.inputs, bad=float("nan")))):
            with self.subTest(keys=list(missing)):
                invalid = self.observe(first, 102, **missing)
                self.assertEqual(invalid["action"], "unknown")
                self.assertEqual(self.observe(invalid, 103)["avoided"], 0)

    def test_errors_and_http_429_are_not_avoided_solves(self):
        first = self.observe()
        for accepted, count in ((True, 1), (True, 2), (False, 0), (False, 3)):
            result = self.observe(first, 102, accepted=accepted, busy_count=count)
            self.assertEqual(result["reason"], "busy" if count else "not_accepted")
            self.assertEqual(result["busy_count"], count)
            self.assertEqual(result["avoided"], 0)
            self.assertEqual(self.observe(result, 103)["avoided"], 0)

    def test_no_manual_inactive_or_new_session_reuse(self):
        first = self.observe()
        for entity, state in [("input_select.vp_mode", mode)
                              for mode in ("Laden", "Ontladen", "Stand-by", "NOM", "Verkopen")] + [
                                  ("input_boolean.vp_control_enabled", "off"),
                                  ("input_text.vp_release_session", "pending")]:
            probe = deepcopy(self.context)
            probe["bindings"][entity]["state"] = state
            result = self.observe(first, 102, context=probe)
            self.assertEqual(result["reason"], "manual_or_inactive")
            self.assertEqual(self.observe(result, 103, context=probe)["avoided"], 0)
        self.context["session_id"] = sid = iso(self.q+101)
        for key in ("input_text.vp_plan_session", "input_text.vp_release_session"):
            self.context["bindings"][key] = dict(state=sid, changed=self.q+101)
        self.assertEqual(self.observe(first, 102)["reason"], "inputs_changed")

    def test_no_concurrent_simulation_even_when_an_overlapping_request_fails(self):
        first = self.observe(finished_at=self.q+105)
        second = self.observe(first, 102, accepted=False)
        self.assertEqual(second["reason"], "overlap")
        self.assertEqual(second["finished_at"], first["finished_at"])
        third = self.observe(second, 104)
        self.assertEqual(third["reason"], "overlap")
        fourth = self.observe(third, 105)
        self.assertEqual(fourth["reason"], "no_success")
        self.assertEqual(self.observe(fourth, 106, requested_at=self.q+104.9)["reason"], "replayed_request")

    def test_boundary_and_end_of_quarter_are_reserved_for_a_new_plan(self):
        first = self.observe(offset=869)
        for offset in (870, 899, 900):
            result = self.observe(first, offset)
            self.assertEqual(result["reason"], "quarter_boundary")
        self.assertEqual(self.observe(first, 869.75, finished_at=self.q+900)["avoided"], 0)
        self.assertEqual(self.observe(first, 901)["action"], "unknown")  # still old rows
        self.inputs["rows"] = self.inputs["rows"][1:]
        self.assertEqual(self.observe(first, 901)["action"], "solve")

    def test_observer_is_a_pure_function_and_does_not_echo_planner_data(self):
        first = self.observe()
        snapshot = deepcopy((first, self.context, self.inputs))
        repeated = self.observe(first, 102)
        self.assertEqual(repeated, self.observe(dict(reversed(list(first.items()))), 102))
        self.assertEqual(snapshot, (first, self.context, self.inputs))
        for text in ("Private supplier", "fixed_8", "47.2", "load_w", "session_id", "input_text"):
            self.assertNotIn(text, json.dumps(repeated))
