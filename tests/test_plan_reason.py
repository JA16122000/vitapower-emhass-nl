"""The real planner YAML records requests independently of the control decision."""
import ast
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import yaml
from jinja2 import Environment, StrictUndefined


class PlanRequestTest(unittest.TestCase):
    def setUp(self):
        class Loader(yaml.SafeLoader):
            pass
        Loader.add_constructor("!include", lambda loader, node: loader.construct_scalar(node))
        path = Path(__file__).resolve().parents[1] / "packages/vitapower_planner.yaml"
        pkg = yaml.load(path.read_text(encoding="utf8"), Loader=Loader)
        self.refresh = next(a for a in pkg["automation"] if a["id"] == "vp_bundle_refresh_quarter_plan")
        observer = pkg["template"][0]
        self.event, update = self.refresh["actions"]
        self.assertTrue(self.event["continue_on_error"])
        self.assertEqual(update, {"action": "homeassistant.update_entity",
                                  "target": {"entity_id": "sensor.vp_plan"}})
        receiver, = [t for t in observer["triggers"] if t.get("id") == "plan_request"]
        self.assertEqual(receiver["event_type"], self.event["event"])
        self.assertEqual(receiver["trigger"], "event")
        self.t = 1800000120
        self.values = {"sensor.vp_grid_power": 3047, "sensor.vp_battery_power": -2853, "sensor.vp_soc": 61.6}
        self.slot = dict(load_w=2270, pv_w=0, soc_start_pct=60.4, soc_end_pct=63.12, lookahead=True)
        self.plan = dict(slots=[self.slot], valid=True, solve_started_at=self.t-120, valid_until=self.t+180)
        self.timestamps = {key: self.t-1 for key in self.values}
        self.env = Environment(undefined=StrictUndefined)
        self.env.globals.update(
            now=lambda: datetime.fromtimestamp(self.t, timezone.utc),
            is_state=lambda entity, value: entity == "sensor.vp_plan" and value == "ready",
            states=lambda entity: self.values[entity],
            as_timestamp=lambda v, default: datetime.fromisoformat(v).timestamp() if isinstance(v, str) else v,
            state_attr=lambda entity, attr: (self.plan.get(attr) if entity == "sensor.vp_plan"
                                             else self.timestamps[entity]),
        )
        self.attribute = self.env.from_string(observer["sensor"][0]["attributes"]["last_plan_request"])

    def render(self, **kwargs):
        data = {key: self.env.from_string(value).render(**kwargs)
                for key, value in self.event["event_data"].items()}
        trigger = SimpleNamespace(id="plan_request", platform="event", event=SimpleNamespace(data=data))
        return self.snapshot(trigger=trigger)

    def snapshot(self, **kwargs):
        return ast.literal_eval(self.attribute.render(**kwargs).strip())

    def test_all_triggers_and_manual_refresh_are_identifiable(self):
        for item in self.refresh["triggers"]:
            with self.subTest(trigger=item):
                self.assertTrue(item["id"])
                result = self.render(trigger=SimpleNamespace(id=item["id"]))
                self.assertEqual(result["reason"], item["id"])
                self.assertEqual(datetime.fromisoformat(result["requested_at"]).timestamp(), self.t)
        self.assertEqual(self.refresh["triggers"][0]["id"], "periodiek")
        self.assertEqual(self.render()["reason"], "handmatig")
        self.assertEqual(self.render(trigger=SimpleNamespace(id="sessie_of_instelling",
            entity_id="input_select.vp_strategy"))["source"], "input_select.vp_strategy")

    def test_house_load_change_at_request_and_stale_data(self):
        def observed():
            return self.render(trigger=SimpleNamespace(id="gewijzigde_vraag"))
        result = observed()
        self.assertEqual(result["house_delta_w"], -2076)
        self.assertEqual(result["deviation_at_request"], "huisvraag")
        self.values["sensor.vp_soc"] = 65
        self.assertEqual(observed()["deviation_at_request"], "beide")
        self.timestamps["sensor.vp_grid_power"] = self.t-17
        self.assertEqual(observed()["deviation_at_request"], "soc")
        self.assertIsNone(observed()["house_delta_w"])
        self.timestamps["sensor.vp_soc"] = self.t-301
        self.assertEqual(observed()["deviation_at_request"], "onbekend")
        self.plan["slots"] = None
        self.assertEqual(observed()["deviation_at_request"], "onbekend")

    def test_snapshot_keeps_last_request_but_does_not_restore_it_as_a_new_request(self):
        info = self.render(trigger=SimpleNamespace(id="periodiek"))
        state = SimpleNamespace(attributes={"last_plan_request": info})
        self.assertEqual(self.snapshot(trigger={"platform": "state"}, this=state), info)
        self.assertIsNone(self.snapshot(trigger={"platform": "homeassistant"}, this=state))
        state.attributes["restored"] = True
        self.assertIsNone(self.snapshot(trigger={"platform": "state"}, this=state))
