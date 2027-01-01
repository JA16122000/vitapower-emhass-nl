"""Run from the repository root with python -m unittest discover -s tests."""
import ast
from copy import deepcopy
import math
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from zoneinfo import ZoneInfo

import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined
from jinja2.nativetypes import NativeEnvironment


TEMPLATES = Path(__file__).resolve().parents[1] / "custom_templates"
UTC = timezone.utc
TZ = ZoneInfo("Europe/Amsterdam")
GENERIC = {"unit": "EUR/kWh", "start": "start", "end": "end", "price": "price"}


def as_function(macro):
    def call(*args):
        result = []
        macro(*args, returns=result.append)
        return result.pop()
    return call


def as_datetime(value, default=None):
    if isinstance(value, datetime):
        return value
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, UTC)
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return default


def is_number(value):
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


class PriceSourcesTest(unittest.TestCase):
    def setUp(self):
        env = Environment(loader=FileSystemLoader(TEMPLATES), undefined=StrictUndefined,
                          extensions=["jinja2.ext.do", "jinja2.ext.loopcontrols"])
        env.filters["as_function"] = as_function
        env.globals.update(as_datetime=as_datetime, as_timestamp=lambda d: d.timestamp(), is_number=is_number,
                           timedelta=timedelta)
        self.env = env
        self.normalize = as_function(env.get_template("vp_prices.jinja").module.normalize)
        self.rollover = as_function(env.get_template("vp_prices.jinja").module.price_rollover)
        self.midnight = datetime(2026, 2, 1, tzinfo=TZ)

    def price_days(self, interval=15):
        begin = (self.midnight - timedelta(days=1)).timestamp()
        end = (self.midnight + timedelta(days=1)).timestamp()
        before = int((self.midnight.timestamp() - begin) / 900)
        after = int((end - self.midnight.timestamp()) / 900)
        cfg = dict(GENERIC, entity="sensor.markt", interval_minutes=interval)
        step = interval // 15
        rows = [dict(self.row(i, (i-10) / 1000), end=self.row(i+step-1)["end"])
                for i in range(-before, after, step)]
        old = self.normalize(rows, cfg, begin, end)
        previous = SimpleNamespace(state=str(before+after), attributes=dict(
            old, source="Markt", source_entity=cfg["entity"], unit="EUR/kWh", interval_minutes=interval))
        return previous, self.result(rows, cfg), cfg

    def test_exact_calendar_rollover_preserves_every_slot_including_dst(self):
        for month, day, nprev, ncur in ((2, 1, 96, 96), (3, 29, 96, 92), (3, 30, 92, 96),
                                      (10, 25, 96, 100), (10, 26, 100, 96)):
            self.midnight = datetime(2026, month, day, tzinfo=TZ)
            for interval in (15, 60):
                with self.subTest(month=month, day=day, interval=interval):
                    previous, fresh, cfg = self.price_days(interval)
                    for _ in range(2):
                        publication = self.rollover(previous, fresh, "Markt", cfg, self.midnight)
                        self.assertEqual(publication["outcome"], "behouden")
                        self.assertEqual(len(publication["slots"]), nprev+ncur)
                        self.assertEqual(publication["slots"][nprev:], fresh["slots"])
                        self.assertEqual(previous.attributes["slots"], publication["slots"])
                        previous.attributes["slots"] = publication["slots"]

    def test_new_price_or_third_day_immediately_replaces_expired_prefix(self):
        previous, fresh, cfg = self.price_days()
        for index in range(len(fresh["slots"])):
            changed = deepcopy(fresh)
            changed["slots"][index]["price"] += 1e-10
            result = self.rollover(previous, changed, "Markt", cfg, self.midnight)
            self.assertEqual(result["outcome"], "kwartieren_gewijzigd")
            self.assertEqual(result["slots"], changed["slots"])
        for future in (1, 96):
            extended = self.result([self.row(i, (i-10)/1000) for i in range(96+future)])
            result = self.rollover(previous, extended, "Markt", cfg, self.midnight)
            self.assertEqual(result["outcome"], "horizon_uitgebreid")
            self.assertEqual(result["slots"], extended["slots"])
        truncated = dict(fresh, slots=fresh["slots"][:-1])
        self.assertEqual(self.rollover(previous, truncated, "Markt", cfg, self.midnight)["slots"],
                         truncated["slots"])

    def test_read_only_previous_slots_and_regular_dict_list_compare_by_value(self):
        class FrozenRows(list):
            def __setitem__(self, key, value):
                raise TypeError("read-only")
        previous, fresh, cfg = self.price_days()
        for wrapper in (FrozenRows, tuple):
            rows = wrapper(MappingProxyType(row) for row in previous.attributes["slots"])
            old = SimpleNamespace(state="192", attributes=MappingProxyType(dict(previous.attributes, slots=rows)))
            result = self.rollover(old, fresh, "Markt", cfg, self.midnight)
            self.assertEqual(result["outcome"], "behouden")
            self.assertEqual(result["slots"], previous.attributes["slots"])
            self.assertEqual(ast.literal_eval(str(result)), result)

    def test_restored_or_unreliable_prior_state_never_authorizes_retention(self):
        original, fresh, cfg = self.price_days()
        for changes in (dict(source="Anders"), dict(source_entity="sensor.anders"), dict(restored=True),
                        dict(unit="ct/kWh"), dict(interval_minutes=60), dict(status="fout"),
                        dict(slots=None), dict(slots=original.attributes["slots"][1:])):
            previous = SimpleNamespace(state="192", attributes=dict(original.attributes, **changes))
            result = self.rollover(previous, fresh, "Markt", cfg, self.midnight)
            self.assertEqual(result["slots"], fresh["slots"])
        for previous in (None, SimpleNamespace(state="unknown", attributes=original.attributes),
                         SimpleNamespace(state="191", attributes=original.attributes)):
            result = self.rollover(previous, fresh, "Markt", cfg, self.midnight)
            self.assertNotEqual(result["outcome"], "behouden")
        invalid = self.result([])
        self.assertEqual(self.rollover(original, invalid, "Markt", cfg, self.midnight)["slots"], [])

    def test_invalid_quarters_on_either_day_cannot_be_carried(self):
        original, fresh, cfg = self.price_days(60)
        for i in (0, 95, 96, 191):
            for field, value in (("price", True), ("price", float("inf")), ("price", "0.1"),
                                 ("price", 9.0), ("start", "wrong"), ("end", None)):
                previous = deepcopy(original)
                previous.attributes["slots"][i][field] = value
                # Even a malformed suffix that happens to compare equal must fail validation.
                data = dict(fresh, slots=previous.attributes["slots"][96:])
                result = self.rollover(previous, data, "Markt", cfg, self.midnight)
                self.assertNotEqual(result["outcome"], "behouden")

    def test_package_saves_first_minute_result_separately_and_only_once(self):
        text = (TEMPLATES.parent / "packages/vitapower_prices.yaml").read_text()
        block = yaml.safe_load(text.replace("!include ../vitapower/prijsbronnen.yaml", "{}")
                              .replace("!include ../vitapower/leveranciers.yaml", "[]"))["template"][0]
        prices, report = block["sensor"]
        previous, fresh, cfg = self.price_days()
        self.env.globals.update(today_at=lambda: self.midnight, state_attr=lambda *_: None,
                                states={"sensor.vp_prices": previous})
        action = self.env.from_string(block["actions"][-1]["variables"]["publication"])
        values = ast.literal_eval(action.render(normalized=fresh, provider="Markt", cfg=cfg).strip())
        self.assertEqual(values["outcome"], "behouden")
        ctx = dict(publication=values, normalized=fresh, provider="Markt", cfg=cfg)
        self.assertEqual(self.env.from_string(prices["state"]).render(ctx), previous.state)
        self.assertEqual(set(prices["attributes"]), set(previous.attributes))
        for name, template in prices["attributes"].items():
            value = self.env.from_string(template).render(ctx)
            self.assertEqual(value, str(previous.attributes[name]))
        self.assertEqual(report["default_entity_id"], "sensor.vp_prijsovergang")
        self.assertEqual(set(report["attributes"]), {"datum"})
        day = self.env.from_string(report["attributes"]["datum"]).render()
        status = self.env.from_string(report["state"])
        def display(seconds, this, outcome):
            return status.render(this=this, publication={"outcome":outcome},
                                 now=lambda: self.midnight + timedelta(seconds=seconds)).strip()
        yesterday = SimpleNamespace(state="ongeldig", attributes={"datum":"2026-01-31"})
        self.assertEqual(display(0, yesterday, "behouden"), "behouden")
        self.assertEqual(display(59, None, "bron_gewijzigd"), "bron_gewijzigd")
        self.assertEqual(display(60, yesterday, "behouden"), "niet_gemeten")
        first = SimpleNamespace(state="behouden", attributes={"datum":day})
        for seconds in (1, 59, 60, 3600, 86399):
            self.assertEqual(display(seconds, first, "horizon_uitgebreid"), "behouden")

    def result(self, rows, cfg=GENERIC):
        return self.normalize(rows, cfg, self.midnight.timestamp(), (self.midnight + timedelta(days=2)).timestamp())

    def row(self, quarter, price=0.1935):
        start = self.midnight.astimezone(UTC) + timedelta(minutes=15 * quarter)
        return {"price": price, "start": start.astimezone(TZ).isoformat(),
                "end": (start + timedelta(minutes=15)).astimezone(TZ).isoformat()}

    def test_zonneplan_nested_price_and_sort(self):
        cfg = dict(start="start_date", end="end_date", price="price_tax_included.amount", unit="Zonneplan-intern")
        def record(i, raw):
            row = self.row(i)
            return {"start_date": row["start"], "end_date": row["end"], "price_tax_included": {"amount": raw}}
        result = self.result([record(1, -873000), record(0, 3728711)], cfg)
        self.assertEqual(result["status"], "ok")
        self.assertEqual([r["price"] for r in result["slots"]], [0.3728711, -0.0873])

    def test_tibber_response_validates_cadence(self):
        # Matches the records inside prices[home_name] from tibber.get_prices.
        cfg = dict(start="start_time", end="", price="price", unit="EUR/kWh")
        def tib(i):
            return {"start_time": self.row(i)["start"], "price": 0.07}
        for idxs, expected in (([0, 1, 2], 3), ([0, 4, 8], 0), ([0, 2], 0), ([0], 0)):
            with self.subTest(idxs=idxs):
                self.assertEqual(len(self.result([tib(i) for i in idxs], cfg)["slots"]), expected)

    def test_tibber_selects_only_the_configured_home_in_euro(self):
        package = yaml.safe_load((TEMPLATES.parent / "optional" / "vitapower_tibber.yaml").read_text()
                                 .replace("!include ../vitapower/prijsbronnen.yaml", "{}")
                                 .replace("!include ../vitapower/tibber.yaml", "{}"))
        response_template = package["template"][0]["actions"][-1]["variables"]["prices"]
        env = NativeEnvironment(undefined=StrictUndefined)
        template = env.from_string(response_template)
        known = [{"price": 0.2, "start_time": self.row(0)["start"]}]
        response = {"prices": {"Voorbeeld": known, "Andere woning": [{"price": 8}]}}
        for selected, unit, expected in (
            ("Voorbeeld", "EUR/kWh", known),
            ("Voorbeeld", "€/kWh", known),
            ("Voorbeeld", "NOK/kWh", []),
            ("Ontbrekend", "EUR/kWh", []),
        ):
            with self.subTest(selected=selected, unit=unit):
                values = template.render(result=response, home_name=selected, price_sensor="sensor.voorbeeld",
                                         state_attr=lambda _, key: unit if key == "unit_of_measurement" else None,
                                         is_state=lambda *_: True, has_value=lambda _: True,
                                         tibber_entry="active",
                                         config_entry_attr=lambda _, key: "loaded" if key == "state" else None)
                self.assertEqual(values, expected)

    def test_explicit_units(self):
        for unit, price in (("ct/kWh", 23), ("EUR/MWh", 230), ("EUR/kWh", 0.23)):
            result = self.result([self.row(0, price)], dict(GENERIC, unit=unit))
            self.assertAlmostEqual(result["slots"][0]["price"], 0.23)

    def test_invalid_rows_never_produce_a_partial_plan(self):
        invalid_rows = [
            self.row(0),
            {**self.row(1), "end": self.row(6)["end"]},
            {**self.row(1), "start": "2026-02-01T00:15:00"},
            {**self.row(1), "start": 123},
            {**self.row(1), "end": None},
            {**self.row(1), "price": None},
            {**self.row(1), "price": float("inf")},
            {**self.row(1), "price": True},
            {**self.row(1), "price": "onbekend"},
        ]
        for row in invalid_rows:
            with self.subTest(row=row):
                self.assertEqual(self.result([self.row(0), row])["slots"], [])

    def test_dst_day_is_92_or_100_intervals(self):
        for month, day, length in ((3, 29, 92), (10, 25, 100)):
            with self.subTest(month=month):
                self.midnight = datetime(2026, month, day, tzinfo=TZ)
                result = self.result([self.row(i) for i in range(length)])
                slots = result["slots"]
                self.assertEqual(len(slots), length)
                self.assertEqual(len({r["start"] for r in slots}), length)
                self.assertEqual(as_datetime(slots[-1]["end"]).astimezone(TZ).hour, 0)

    def test_incomplete_series_remains_incomplete(self):
        result = self.result([self.row(0), self.row(2)])
        self.assertEqual(len(result["slots"]), 2)

    def test_hour_contract_preserves_its_true_price_even_on_dst_days(self):
        cfg = dict(GENERIC, interval_minutes=60)
        for month, day, hours in ((2, 1, 24), (3, 29, 23), (10, 25, 25)):
            with self.subTest(month=month):
                self.midnight = datetime(2026, month, day, tzinfo=TZ)
                hourly = [dict(self.row(i * 4, i - 1), end=self.row(4 * i + 3)["end"]) for i in range(hours)]
                slots = self.result(hourly, cfg)["slots"]
                self.assertEqual([v["price"] for v in slots], [i - 1 for i in range(hours) for _ in range(4)])
                self.assertEqual(len({s["start"] for s in slots}), hours * 4)
                self.assertEqual(as_datetime(slots[-1]["end"]).astimezone(TZ).hour, 0)
                self.assertEqual(self.result(hourly)["slots"], [])
                self.assertEqual(len(self.result(hourly, dict(cfg, end=""))["slots"]), hours * 4)
                self.assertEqual(self.result([self.row(0)], cfg)["slots"], [])

    def test_changing_provider_never_uses_another_providers_tariffs(self):
        class IncludeLoader(yaml.SafeLoader):
            pass

        def read_include(loader, node):
            return yaml.safe_load((TEMPLATES.parent / "packages" / loader.construct_scalar(node)).read_text())

        IncludeLoader.add_constructor("!include", read_include)
        doc = yaml.load((TEMPLATES.parent / "packages/vitapower_prices.yaml").read_text(), Loader=IncludeLoader)
        actions = doc["template"][0]["actions"]
        mapping = actions[0]["variables"]["sources"]
        options = doc["input_select"]["vp_price_source"]["options"]
        self.assertEqual(len(set(options)), len(options))
        self.assertTrue(set(mapping).issubset(options))
        self.assertIn("Overige leverancier", options)

        mapping["ANWB Energie"] = {"entity": "sensor.anwb_voorbeeld"}
        records = {"sensor.anwb_voorbeeld": {"prices": [self.row(0, 0.24)]},
                   "sensor.vp_contracttarief": {"supplier": "ANWB Energie", "prices": [self.row(0, 0.20)],
                                              "interval_minutes": 15, "unit": "EUR/kWh", "status": "ok"}}
        self.env.globals.update(has_value=lambda e: e in records,
                                state_attr=lambda e, a: records.get(e, {}).get(a),
                                today_at=lambda: self.midnight, timedelta=timedelta)
        def data(provider):
            cfg = ast.literal_eval(self.env.from_string(actions[1]["variables"]["cfg"]).render(
                sources=mapping, provider=provider).strip())
            output = self.env.from_string(actions[2]["variables"]["normalized"]).render(
                cfg=cfg, provider=provider)
            return ast.literal_eval(output.strip())

        self.assertEqual(data("ANWB Energie")["slots"][0]["price"], 0.24)
        for entity in ("sensor.anwb_voorbeeld", "input_select.vp_price_source"):
            records.setdefault(entity, {})["restored"] = True
            self.assertEqual(data("ANWB Energie")["slots"], [])
            del records[entity]["restored"]
        self.assertIn("Koppeling ontbreekt", data("Overige leverancier")["status"])
        # A matching market contract can supply an unconfigured brand; an explicit supplier sensor wins.
        market = records["sensor.vp_contracttarief"]
        market["supplier"] = "Overige leverancier"
        market["interval_minutes"] = 60
        market["prices"] = [{**self.row(0, 0.20), "end": self.row(3)["end"]}]
        self.assertEqual([r["price"] for r in data("Overige leverancier")["slots"]], [0.20] * 4)
        self.assertEqual(data("ANWB Energie")["slots"][0]["price"], 0.24)
        market["prices"] = [{**self.row(-4, 0.20), "end": self.row(-1)["end"]}]
        self.assertEqual(data("Overige leverancier")["slots"], [])
        market["status"] = "Tariefblad verlopen"
        self.assertIn("verlopen", data("Overige leverancier")["status"])
        market["supplier"] = "ANWB Energie"
        self.assertIn("Koppeling ontbreekt", data("Overige leverancier")["status"])
        mapping["Overige leverancier"] = {"entity": "sensor.vp_contracttarief"}
        self.assertIn("komt niet overeen", data("Overige leverancier")["status"])

    def test_old_data_does_not_look_current(self):
        self.assertEqual(self.result([self.row(-1)])["slots"], [])


if __name__ == "__main__":
    unittest.main()
