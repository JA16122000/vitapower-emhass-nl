"""Nord Pool-wireformaat, tariefberekening en geldigheid van het contract."""
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from test_prices import as_function, as_datetime, is_number

ROOT = Path(__file__).resolve().parents[1]
TZ = ZoneInfo("Europe/Amsterdam")


class MarketContractTest(unittest.TestCase):
    def setUp(self):
        env = Environment(loader=FileSystemLoader(ROOT / "custom_templates"),
                          undefined=StrictUndefined, extensions=["jinja2.ext.do", "jinja2.ext.loopcontrols"])
        env.globals.update(as_datetime=as_datetime, is_number=is_number, as_timestamp=lambda d: d.timestamp())
        module = env.get_template("vp_market.jinja").module
        self.config_error, self.parse_day = as_function(module.config_error), as_function(module.price_day)
        self.cfg = {"confirmed": True, "resolution_minutes": 15, "valid_from": "2026-01-01",
                    "valid_through": "2026-12-31", "purchase_fee_ex_vat_eur_kwh": 0.01,
                    "energy_tax_ex_vat_eur_kwh": 0.08, "vat_percent": 21}

    def make_day(self, day, count_minutes=15):
        start = datetime.fromisoformat(day).replace(tzinfo=TZ)
        end = start + timedelta(days=1)
        utc = timezone.utc
        t = start.astimezone(utc)
        records = []
        while t < end.astimezone(utc):
            stop = t + timedelta(minutes=count_minutes)
            records.append({"start": t.isoformat(), "end": stop.isoformat(), "price": -200 if not records else 30})
            t = stop
        return {"NL": records}, start.timestamp(), end.timestamp()

    def test_negative_prices_unit_conversion_and_resolution(self):
        self.assertEqual(self.config_error(self.cfg), "")
        for day, resolution, count in [("2026-03-29", 15, 92), ("2026-10-25", 60, 25)]:
            raw, a, b = self.make_day(day, resolution)
            parsed = self.parse_day(raw, {**self.cfg, "resolution_minutes":resolution}, day, a, b)
            self.assertEqual(parsed["status"], "ok")
            self.assertEqual(len(parsed["prices"]), count)
            self.assertAlmostEqual(parsed["prices"][0]["price"], -0.1331)
            self.assertAlmostEqual(parsed["prices"][1]["price"], 0.1452)

    def test_terms_require_explicit_confirmation_full_dates_and_all_components(self):
        for bad in [{"confirmed":False}, {"valid_through":"2026-02-30"}, {"valid_from":"2028-01-01"},
                    {"resolution_minutes":30}, {"vat_percent":None}, {"energy_tax_ex_vat_eur_kwh": True}]:
            self.assertTrue(self.config_error({**self.cfg, **bad}))
        day = "2027-01-01"
        raw, a, b = self.make_day(day)
        self.assertEqual(self.parse_day(raw, self.cfg, day, a, b)["prices"], [])

    def test_partial_duplicate_wrong_currency_and_stale_api_result(self):
        day = "2026-07-01"
        raw, a, b = self.make_day(day)
        items = raw["NL"]
        for broken in [items[:-1], [items[1]] + items[1:], [{**items[0], "currency":"DKK"}] + items[1:],
                       [{**items[0],"price": "unknown"}]+items[1:], [{**items[0],"unit":"EUR/kWh"}]+items[1:]]:
            self.assertEqual(self.parse_day({"NL":broken}, self.cfg, day, a, b)["prices"], [])
        self.assertEqual(self.parse_day(raw, self.cfg, "2026-07-02", b, b+86400)["prices"], [])

    def test_example_is_inert_and_calls_are_fixed_to_nl_eur(self):
        class Loader(yaml.SafeLoader):
            pass
        Loader.add_constructor("!include", lambda loader,node: loader.construct_scalar(node))
        cfg = yaml.safe_load((ROOT / "vitapower/marktcontract.yaml").read_text())
        self.assertFalse(cfg["config_entry"])
        self.assertTrue(self.config_error(cfg["contracts"]["Voorbeeld"]))
        body = yaml.load((ROOT / "optional/vitapower_nordpool.yaml").read_text(), Loader=Loader)
        actions = body["template"][0]["actions"]
        self.assertEqual(actions[1]["variables"]["cfg"], "{{ market.get('contracts', {}).get(provider, {}) }}")
        services = [call for action in actions if "then" in action for call in action["then"]]
        self.assertEqual(len(services), 2)
        for call in services:
            self.assertEqual(call["action"],"nordpool.get_price_indices_for_date")
            self.assertEqual(call["data"]["areas"],["NL"])
            self.assertEqual(call["data"]["currency"],"EUR")
            self.assertIn("resolution_minutes",call["data"]["resolution"])


if __name__ == "__main__":
    unittest.main()
