"""Test the Jinja used by the installed HA package with synthetic meter reports."""
import math
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from test_control import as_function


class States(dict):
    def __call__(self, key):
        state = self.get(key)
        return state.state if state else "unknown"


class Normalization(unittest.TestCase):
    def setUp(self):
        self.states = States()
        directory = Path(__file__).resolve().parents[1] / "custom_templates"
        env = Environment(loader=FileSystemLoader(directory), undefined=StrictUndefined,
                          extensions=["jinja2.ext.do"])
        env.filters["as_function"] = as_function
        env.globals.update(
            states=self.states,
            is_number=lambda v: v != "unknown" and math.isfinite(float(v)),
            state_attr=lambda key, name: getattr(self.states.get(key), "attributes", {}).get(name),
            as_timestamp=lambda value, default: value.timestamp() if value else default,
        )
        self.env = env
        self.macros = env.get_template("vp_meter.jinja").module
        self.report = datetime(2024, 1, 1, tzinfo=timezone.utc)
        self.source = {"entity": "sensor.example", "polarity": 1}

    def read(self, value, unit, kind, restored=False):
        self.states[self.source["entity"]] = SimpleNamespace(
            state=str(value), attributes={"unit_of_measurement": unit, "restored": restored},
            last_reported=self.report)
        output = []
        self.macros.reading(self.source, kind, output.append)
        return output[0]

    def test_direction_and_units(self):
        self.assertEqual(self.read(1.5, "kW", "power"), 1500)
        self.source["polarity"] = -1
        self.assertEqual(self.read(-436, "W", "power"), 436)
        self.assertEqual(float(self.macros.source_time(self.source)), self.report.timestamp())
        self.assertEqual(self.read(3.8, "A", "current"), 3.8)

    def test_invalid_and_restored(self):
        self.assertIsNone(self.read(4, "kWh", "power"))
        self.assertIsNone(self.read(101, "%", "soc"))
        self.assertIsNone(self.read(9, "W", "power", restored=True))
        self.assertEqual(self.macros.source_time(self.source).strip(), "None")
        self.source["polarity"] = 0
        self.assertIsNone(self.read(5, "W", "power"))

    def test_verified_target_is_read_from_the_same_power_meter(self):
        template = (Path(__file__).resolve().parents[1] / "packages" / "vitapower_meters.yaml").read_text(encoding="utf8")
        body = template.split("default_entity_id: sensor.vp_confirmed_setpoint")[1]
        line = next(x for x in body.splitlines() if x.strip().startswith("dispatch_target_pct:"))
        render = self.env.from_string(line.split(": ", 1)[1].strip('"')).render
        self.source["polarity"] = -1
        self.assertEqual(self.read(-250, "W", "power"), 250)
        self.assertEqual(render(confirmed=self.source), "None")
        attrs = self.states["sensor.example"].attributes
        for target in (15.6,16,16.4):
            attrs["dispatch_target_pct"] = target
            self.assertEqual(float(render(confirmed=self.source)), target)

    def test_missing_source(self):
        output = []
        self.macros.reading(self.source, "power", output.append)
        self.assertEqual(output, [None])
        self.assertEqual(self.macros.source_time(self.source).strip(), "None")
