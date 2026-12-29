"""Keep copy-and-paste snippets, the full dashboard and the real HA helpers in sync."""
import re
import unittest
from pathlib import Path

import yaml
from jinja2 import Environment, StrictUndefined
from test_control import control_environment


ROOT = Path(__file__).resolve().parents[1]
CARD_DIR = ROOT / "dashboard" / "kaarten"
ORDER = ("meters", "planning", "bediening", "dagtellers", "installatiestatus", "prijs-en-status")


def read_card(name):
    return yaml.safe_load((CARD_DIR / f"{name}.yaml").read_text())


class DashboardCards(unittest.TestCase):
    def test_every_snippet_is_pasteable_and_in_order_in_full_dashboard(self):
        guide = (ROOT / "docs/dashboard.md").read_text()
        snippets = [yaml.safe_load(block) for block in re.findall(r"^```yaml\n(.*?)^```", guide, re.S | re.M)]
        dashboard = yaml.safe_load((ROOT / "dashboard/vitapower-dashboard.yaml").read_text())
        view = dashboard["views"][0]
        self.assertEqual((view["type"], view["max_columns"]), ("sections", 2))
        cards = [card for section in view["sections"] for card in section["cards"]]
        self.assertEqual(cards, [read_card(name) for name in ORDER])
        for card in cards:
            self.assertIn(card, snippets)
            self.assertIn("type", card)
            self.assertNotIn("views", card)

    def test_physical_master_has_no_direct_action_and_all_modes_are_exact(self):
        class Loader(yaml.SafeLoader):
            pass
        Loader.add_constructor("!include", lambda loader, node: loader.construct_scalar(node))
        config = yaml.load((ROOT / "packages/vitapower_control.yaml").read_text(), Loader=Loader)
        modes = config["input_select"]["vp_mode"]["options"]
        self.assertEqual(modes, ["Automatisch", "Laden", "Ontladen", "Stand-by", "NOM"])
        sequence = config["script"]["vp_netexport_kwartier"]["sequence"]
        open_at = next(i for i,s in enumerate(sequence) if s.get("action") == "input_select.set_options")
        self.assertTrue(any("toegelaten" in s.get("if","") for s in sequence[:open_at]))
        self.assertEqual(sequence[open_at]["data"]["options"], [*modes, "Verkopen"])
        self.assertEqual(sequence[open_at+2]["data"], {"option":"Verkopen"})
        reset = next(a for a in config["automation"] if a["id"] == "vp_bundle_verkoop_keuzelijst")
        self.assertEqual(reset["triggers"][0]["from"], "Verkopen")
        self.assertEqual(reset["conditions"][0]["state"], modes)
        self.assertEqual(reset["actions"][0]["data"]["options"], modes)
        self.assertEqual(read_card("bediening"), {"type": "custom:vitapower-bediening"})
        code = (ROOT / "dashboard/vitapower-plan-card.js").read_text()
        self.assertIn('customElements.define("vitapower-bediening"', code)
        self.assertIn('callService("vitapower_setup", "opdracht", payload)', code)
        rows = read_card("prijs-en-status")["entities"]
        mode, = [r for r in rows if r.get("entity") == "input_select.vp_mode"]
        self.assertEqual(mode["type"], "simple-entity")
        for key in ("tap_action", "hold_action", "double_tap_action"):
            self.assertEqual(mode[key], {"action": "none"})
        self.assertTrue({"sensor.vp_opdrachtstatus", "sensor.vp_p1_status"} <= {r.get("entity") for r in rows})
        master, = [r for r in rows if r.get("entity") == "input_boolean.vp_control_enabled"]
        self.assertEqual(master["type"], "simple-entity")
        for key in ("tap_action", "hold_action", "double_tap_action"):
            self.assertEqual(master[key], {"action": "none"})

    def test_nom_fast_tick_and_disarm_never_restore_the_manual_mode(self):
        class Loader(yaml.SafeLoader):
            pass
        Loader.add_constructor("!include", lambda loader, node: loader.construct_scalar(node))
        config = yaml.load((ROOT / "packages/vitapower_control.yaml").read_text(), Loader=Loader)
        self.assertEqual(config["input_select"]["vp_mode"]["initial"], "Automatisch")
        self.assertIs(config["input_boolean"]["vp_control_paused"]["initial"], True)
        rules = {rule["id"]: rule for rule in config["automation"]}
        regulate = rules["vp_bundle_regulate"]
        self.assertIn({"trigger": "time_pattern", "seconds": "/1", "id": "nom"}, regulate["triggers"])
        env = control_environment(states=lambda entity: {"input_select.vp_mode": "NOM"}[entity])
        tick = env.from_string(regulate["conditions"][-1]["value_template"])
        for event, expected in (("nom", "True"), ("normal", "False"), ("p1_lost", "True"),
                                ("load_step", "False"), ("p1_recovered", "True")):
            self.assertEqual(tick.render(trigger={"id": event}).strip(), expected)
        reset, = [step for step in rules["vp_bundle_control_watchdog"]["actions"]
                  if "disarm" in str(step.get("if"))]
        condition = env.from_string(reset["if"][0]["value_template"])
        self.assertEqual(condition.render(reason="disarm", enabled=False).strip(), "True")
        self.assertEqual(condition.render(reason="poll", enabled=True).strip(), "False")
        self.assertEqual(reset["then"], [{"action": "input_select.select_option",
                                         "target": {"entity_id": "input_select.vp_mode"},
                                         "data": {"option": "Automatisch"}}])

    def test_energy_life_planning_fields_allow_zero_and_restore_after_restart(self):
        class Loader(yaml.SafeLoader):
            pass
        Loader.add_constructor("!include", lambda loader, node: loader.construct_scalar(node))
        config = yaml.load((ROOT / "packages/vitapower_planner.yaml").read_text(), Loader=Loader)
        rows = read_card("prijs-en-status")["entities"]
        for direction, name in (("charge", "Laden"), ("discharge", "Ontladen")):
            with self.subTest(direction=direction):
                key = f"vp_app_{direction}_limit_w"
                row, = [r for r in rows if r.get("entity") == f"input_number.{key}"]
                self.assertEqual(row["name"], name)
                helper = config["input_number"][key]
                self.assertEqual((helper["min"], helper["max"], helper["step"]), (0, 3680, 1))
                self.assertEqual((helper["mode"], helper["unit_of_measurement"]), ("box", "W"))
                self.assertNotIn("initial", helper)

    def test_requested_power_row_tracks_the_measurement(self):
        rows = read_card("prijs-en-status")["entities"]
        advice = "sensor.vp_control_advice"
        row, = [r for r in rows if r.get("row", {}).get("entity") == advice]
        self.assertEqual(row["type"], "conditional")
        condition, = row["conditions"]
        self.assertEqual(condition["condition"], "state")
        self.assertEqual(condition["entity"], advice)
        states = {}
        for value, visible in [(None, False), ("unknown", False), ("unavailable", False),
                               ("0", True), ("-300", True), ("300", True), ("unavailable", False)]:
            with self.subTest(value=value):
                if value is not None:
                    states[advice] = value
                self.assertEqual(states.get(condition["entity"], "unknown") not in condition["state_not"], visible)
        self.assertTrue(any(r.get("entity") == "sensor.vp_confirmed_setpoint" for r in rows))

    def test_kooksensor_empty_unavailable_and_configured(self):
        rows = [r for r in read_card("prijs-en-status")["entities"]
                if r.get("conditions", [{}])[0].get("entity") == "input_text.vp_kookstatus"]
        for state, label in [("", "Geen kooksensor gekoppeld"), ("unknown", "Kooksensor nog niet ingesteld"),
                             ("unavailable", "Kooksensorinstelling tijdelijk niet beschikbaar"),
                             ("binary_sensor.fornuis", "Gekoppelde kooksensor (binary_sensor)")]:
            visible = []
            for row in rows:
                condition, = row["conditions"]
                matches = condition.get("state")
                if isinstance(matches, str):
                    matches = [matches]
                if (state in matches if matches is not None else state not in condition["state_not"]):
                    visible.append(row["row"])
            active, = visible
            self.assertEqual(active.get("name") or active["label"], label)
            if state in ("", "unknown"):
                self.assertEqual(active["tap_action"]["action"], "more-info")

    def test_status_without_and_with_setup_integration(self):
        template = Environment(undefined=StrictUndefined).from_string(read_card("installatiestatus")["content"])
        self.assertIn("Apparaten & diensten", template.render(has_value=lambda _: False))
        text = template.render(has_value=lambda _: True, states=lambda _: "ontbreekt",
                               state_attr=lambda _, attr: {"summary": "1 punt", "next_step": "Koppel P1",
                                                           "next_title": "Netmeter", "next_url": "/config/integrations"}.get(attr))
        for expected in ("Ontbreekt", "1 punt", "Koppel P1", "[Verder met Netmeter](/config/integrations)"):
            self.assertIn(expected, text)

        ready = template.render(has_value=lambda _: True, states=lambda _: "gereed",
                                state_attr=lambda _, key: {"summary": "Gereed"}.get(key))
        self.assertNotIn("[Verder met", ready)

    def test_daily_energy_distinguishes_zero_missing_and_units(self):
        template = Environment(undefined=StrictUndefined).from_string(read_card("dagtellers")["content"])
        def render(meters, readings):
            def attribute(entity, name):
                if entity == "sensor.vp_installatiestatus" and name == "daily_energy":
                    return meters
                return readings[entity][1]
            return template.render(state_attr=attribute, states=lambda entity: readings[entity][0],
                                   is_number=lambda value: value.replace(".", "", 1).isdigit())

        self.assertEqual(render(None, {}).count("geen meting"), 2)
        meters = {"charged_ac": "sensor.ac", "discharged": "sensor.out"}
        text = render(meters, {"sensor.ac": ("0", "kWh"), "sensor.out": ("1.257", "kWh")})
        self.assertIn("**Geladen (AC)** · 0,00 kWh", text)
        self.assertIn("**Ontladen** · 1,26 kWh", text)
        text = render(meters, {"sensor.ac": ("unavailable", "kWh"), "sensor.out": ("152", "Wh")})
        self.assertEqual(text.count("geen meting"), 2)
