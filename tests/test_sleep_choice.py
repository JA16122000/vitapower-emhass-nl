"""Whole-energy comparisons with the actual quarter scaling and driver receipt."""
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "planner"))
import emhass_plan as plan


def proposal(now, profile="fixed_8", seconds=740, request=65, price=.301, later=.308):
    start = int(now // 900) * 900
    fraction = seconds / 900
    rows = [dict(t=start+i*900, price=cost, sell=.01, load_w=450., pv_w=0.,
                 band="middle", cooking_w=0) for i, cost in enumerate([price, .26, later])]
    model = dict(installation_profile=profile, capacity_wh=8000, charge_w=3200, discharge_w=3680,
                 grid_w=5000, soc_min=15, soc_max=100, charge_efficiency=.922, discharge_efficiency=.922)
    body = plan.solve_body(rows, model, 96.4, True, first_step_fraction=fraction)
    raw = []
    soc = .964
    for i, w in enumerate([request*fraction, 0, 100]):
        soc -= w/(4*8000*.922)
        raw.append(dict(timestamp=plan.iso(rows[i]["t"]), optim_status="Optimal", P_batt=w, SOC_opt=soc,
                        P_Load=body["load_power_forecast"][i], P_PV=0, unit_load_cost=rows[i]["price"],
                        unit_prod_price=.01))
    started = start+900-seconds
    result = dict(plan=raw, dry_run=True, status="ok", action=plan.ACTION, timestamp=plan.iso(started))
    slots = plan.validate(result, rows, body, started, started+.1, True,
                          physical_model=model, first_step_fraction=fraction)["slots"]
    plan.add_reserve_charge(rows, slots, model, 0, started)
    for slot in slots:
        slot["lookahead"] = True
    slots[0].update(modeled_seconds=seconds, reserve_credit_wh=0)
    return dict(rows=rows, slots=slots, result=result, body=body, model=model,
                source="Test", session=plan.iso(now-10), now=now)


class Choice(unittest.TestCase):
    def setUp(self):
        self.now = 1800000160
        self.ref = dict(profile="fixed_8", end=self.now//900*900+900, origin="regular",
                        seen=self.now-1, until=self.now+15, revision="ab"*8, source="Test")
        self.args = proposal(self.now)

    def decide(self, args=None, **ref):
        return plan.rest_choice(**(args or self.args), reference={**self.ref, **ref})

    def test_regular_preserves_final_soc_and_original(self):
        original = deepcopy(self.args)
        new = self.decide()
        self.assertEqual([x["power_w"] for x in new], [0, 0, -153])
        self.assertEqual(new[0]["soc_end_pct"], 96.4)
        self.assertEqual(new[-1]["soc_end_pct"], self.args["slots"][-1]["soc_end_pct"])
        self.assertEqual(new[0]["solver_power_w"], -65)
        self.assertEqual(new[0]["sleep_choice"], "regular")
        self.assertAlmostEqual(new[0]["moved_wh"], 65*740/3600, places=5)
        self.assertEqual(original, self.args)

    def test_equal_price_is_enough(self):
        self.assertEqual(self.decide(proposal(self.now, later=.301))[0]["saving_eur"], 0)

    def test_restart_and_shrinking_quarter(self):
        for secs, watts in [(743.5,64), (739.48,65), (598,80), (298,161)]:
            new = self.decide(proposal(self.now, seconds=secs, request=watts), origin="restart")
            self.assertEqual((new[0]["power_w"], new[0]["solver_power_w"]), (0, -watts))

    def test_no_arbitrary_threshold_or_partial_shift(self):
        self.assertIsNone(self.decide(proposal(self.now, request=10, later=.30)))
        self.assertIsNone(self.decide(proposal(self.now, request=445)))
        self.assertEqual(self.decide(proposal(self.now, request=380))[0]["power_w"], 0)

    def test_unavailable_changed_and_stale_hint(self):
        for change in [dict(origin="other"), dict(end=self.ref["end"]-900), dict(seen=self.now-11),
                       dict(until=self.now), dict(seen=self.now+1), dict(profile="plug_8"),
                       dict(revision="???"), dict(source="Changed")]:
            with self.subTest(change=change):
                self.assertIsNone(self.decide(**change))

    def test_one_shot_session_boundary(self):
        self.args["session"] = plan.iso(self.now)
        self.assertIsNone(self.decide())

    def test_no_charge_no_unchanged_no_negative_prices(self):
        for w in [-100,0]:
            self.assertIsNone(self.decide(proposal(self.now, request=w)))
        self.assertIsNone(self.decide(proposal(self.now, price=-.03)))

    def test_reserve_sale_charge_or_changed_conversion(self):
        for path,key,value in [(("slots",1),"sale",{}), (("slots",1),"reserve_charge_w",15),
                               (("slots",0),"reserve_credit_wh",1), (("slots",0),"lookahead",False),
                               (("result","plan",1),"P_batt",-15),
                               (("result","plan",1),"SOC_opt",.92),
                               (("result","plan",1),"optim_status","Optimal_Inaccurate"),
                               (("body","load_power_forecast"),1,0),
                               (("body","maximum_power_from_grid"),0,120),
                               (("body","battery_discharge_availability"),2,0),
                               (("body","weight_battery_discharge"),1,1)]:
            args = deepcopy(self.args)
            target = args
            for x in path:
                target = target[x]
            target[key] = value
            with self.subTest(path=path,key=key):
                self.assertIsNone(self.decide(args))

    def test_split_between_multiple_later_slots(self):
        self.args["rows"][1]["price"] = .32
        self.args["body"]["load_power_forecast"][1] = 30
        self.assertEqual([x["power_w"] for x in self.decide()], [0,-30,-123])

    def test_real_panel_path(self):
        from unittest.mock import patch, Mock
        ha = Mock()
        a = self.args
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromtimestamp(self.now, tz)
        for active, restored, recovery, ref, ok in [
                (False,False,0,self.ref,True), (True,False,0,self.ref,False),
                (False,True,0,self.ref,False), (False,False,50,self.ref,False),
                (False,False,0,{},False), (False,False,0,None,False)]:
            ha.state.return_value = dict(state="ok", attributes=dict(active=active, restored=restored,
                                          recovery_w=recovery, sleeping_reference=ref))
            with patch.object(plan, "datetime", Clock):
                out = plan.sleeping_alternative(ha,a["rows"],a["slots"],a["result"],a["model"],
                                                a["body"],"Test",a["session"],ZoneInfo("Europe/Amsterdam"),0)
            self.assertEqual(out is not None,ok)
