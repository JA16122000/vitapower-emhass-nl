"""Nord Pool-wireformaat, tariefberekening en geldigheid van het contract."""
from ast import literal_eval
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
            self.assertEqual(call["action"], "{{ price_action }}")
            self.assertEqual(call["data"]["areas"],["NL"])
            self.assertEqual(call["data"]["currency"],"EUR")
            self.assertIn("resolution_minutes",call["data"]["resolution"])


class OptionalAdapters(unittest.TestCase):
    """Render each package's actual guards, action, response and sensor with a simulated HA registry."""

    def setUp(self):
        self.provider = "Tibber (EUR)"
        self.sources = yaml.safe_load((ROOT / "vitapower/prijsbronnen.yaml").read_text())
        self.contract = {"confirmed": True, "valid_from": "2027-01-01", "valid_through": "2027-01-02",
                         "resolution_minutes": 15, "purchase_fee_ex_vat_eur_kwh": 0.01,
                         "energy_tax_ex_vat_eur_kwh": 0.08, "vat_percent": 21}
        self.market = {"config_entry": "entry_nordpool", "contracts": {"ANWB Energie": self.contract}}
        self.tibber = {"price_sensor": "sensor.tibber", "home_name": "Huis"}
        self.entries = {f"entry_{key}": {"domain": key, "state": "loaded"}
                        for key in ("tibber", "nordpool")}
        self.hour, self.unit = 13, "EUR/kWh"
        self.start = datetime(2027, 1, 1, tzinfo=TZ)
        self.restored = set()
        self.env = Environment(loader=FileSystemLoader(ROOT / "custom_templates"), undefined=StrictUndefined,
                               extensions=["jinja2.ext.do", "jinja2.ext.loopcontrols"])
        self.env.filters["as_function"] = as_function
        self.env.globals.update(
            today_at=lambda: self.start, now=lambda: self.start.replace(hour=self.hour),
            timedelta=timedelta, as_datetime=as_datetime, as_timestamp=lambda d: as_datetime(d).timestamp(),
            is_number=is_number, states=lambda _: self.provider, is_state=lambda _, p: p == self.provider,
            has_value=lambda e: bool(e), integration_entities=lambda d: ["sensor." + d],
            state_attr=lambda e, a: self.unit if a == "unit_of_measurement" else e in self.restored,
            config_entry_id=lambda e: {"sensor.tibber": "entry_tibber"}.get(e),
            config_entry_attr=self.entry_attr)

    def entry_attr(self, entry, key):
        self.assertIsInstance(entry, str)
        return self.entries.get(entry, {}).get(key)

    def run_adapter(self, adapter, during_call=None):
        class Loader(yaml.SafeLoader):
            pass
        includes = {"tibber.yaml": self.tibber, "marktcontract.yaml": self.market, "prijsbronnen.yaml": self.sources}
        Loader.add_constructor("!include", lambda _, node: includes[Path(node.value).name])
        block = yaml.load((ROOT / f"optional/vitapower_{adapter}.yaml").read_text(), Loader=Loader)["template"][0]
        values, calls = dict(block.get("variables", {})), []

        def render(value):
            if not isinstance(value, str):
                return value
            result = self.env.from_string(value).render(**values).strip()
            try:
                return literal_eval(result)
            except (SyntaxError, ValueError):
                return result

        for step in block["actions"]:
            if "variables" in step:
                values.update({key: render(value) for key, value in step["variables"].items()})
                continue
            call, = step["then"]
            self.assertIn("{{", call["action"])  # No unconditional service reference in HA's script tree.
            if not all(render(check["value_template"]) for check in step["if"]):
                continue
            name = render(call["action"])
            calls.append(name)
            if during_call:
                during_call()
            if adapter == "tibber":
                response = {"prices": {"Huis": [{"price": 0.23}]}}
            else:
                start = as_datetime(render(call["data"]["date"])).replace(tzinfo=TZ)
                response = {"NL": [{"start": (start + timedelta(minutes=i)).isoformat(),
                                    "end": (start + timedelta(minutes=i+15)).isoformat(),
                                    "price": 15} for i in range(0, 1440, 15)]}
            values[call["response_variable"]] = response
        return calls, render(block["sensor"][0]["state"])

    def test_missing_disabled_wrong_domain_and_recovery(self):
        for adapter, provider in (("tibber", "Tibber (EUR)"), ("nordpool", "ANWB Energie")):
            self.provider = provider
            entry = self.entries["entry_" + adapter]
            for broken in ({}, {"domain": "script", "state": "loaded"},
                           {"domain": adapter, "state": "loaded", "disabled_by": "user"},
                           *({"domain": adapter, "state": s} for s in ("not_loaded", "setup_retry", "unload_in_progress"))):
                with self.subTest(adapter=adapter, entry=broken):
                    self.entries["entry_" + adapter] = broken
                    self.assertEqual(self.run_adapter(adapter), ([], 0))
            self.entries["entry_" + adapter] = entry
            self.assertGreater(self.run_adapter(adapter)[1], 0)
            self.restored.add("input_select.vp_price_source")
            self.assertEqual(self.run_adapter(adapter), ([], 0))
            self.restored.clear()

    def test_switches_and_explicit_profiles_win_over_old_contracts(self):
        self.provider = "Zonneplan"
        self.market["contracts"][self.provider] = self.contract
        self.assertEqual(self.run_adapter("tibber"), ([], 0))
        self.assertEqual(self.run_adapter("nordpool"), ([], 0))
        self.provider = "Tibber (EUR)"
        self.assertEqual(self.run_adapter("tibber"), (["tibber.get_prices"], 1))
        self.sources[self.provider] = {"entity": "sensor.my_own_prices"}
        self.assertEqual(self.run_adapter("tibber"), ([], 0))
        self.provider = "ANWB Energie"
        self.assertEqual(self.run_adapter("tibber"), ([], 0))
        self.assertEqual(self.run_adapter("nordpool"), (["nordpool.get_price_indices_for_date"] * 2, 192))
        self.hour = 11
        self.assertEqual(self.run_adapter("nordpool"), (["nordpool.get_price_indices_for_date"], 96))
        self.contract["confirmed"] = False
        self.assertEqual(self.run_adapter("nordpool"), ([], 0))

    def test_discard_in_flight_prices_after_switch_or_unload(self):
        self.assertEqual(self.run_adapter("tibber", lambda: setattr(self, "provider", "ANWB Energie")),
                         (["tibber.get_prices"], 0))
        self.assertEqual(self.run_adapter("nordpool", lambda: self.entries["entry_nordpool"].update(disabled_by="user")),
                         (["nordpool.get_price_indices_for_date"], 0))
        self.entries["entry_nordpool"].pop("disabled_by")
        self.assertEqual(self.run_adapter("nordpool", self.entries.clear),
                         (["nordpool.get_price_indices_for_date"], 0))

    def test_unconfigured_adapters_do_not_require_integrations(self):
        self.entries.clear()
        self.tibber = yaml.safe_load((ROOT / "vitapower/tibber.yaml").read_text())
        self.market = yaml.safe_load((ROOT / "vitapower/marktcontract.yaml").read_text())
        for self.provider in ("Zonneplan", "Tibber (EUR)", "ANWB Energie"):
            self.assertEqual(self.run_adapter("tibber"), ([], 0))
            self.assertEqual(self.run_adapter("nordpool"), ([], 0))

    def test_local_currency_sensor_does_not_imply_tibber_service(self):
        self.tibber["price_sensor"] = "sensor.local"
        self.assertEqual(self.run_adapter("tibber"), (["tibber.get_prices"], 1))
        self.unit = "NOK/kWh"
        self.assertEqual(self.run_adapter("tibber"), ([], 0))
        self.unit = "€/kWh"
        self.entries.clear()
        self.assertEqual(self.run_adapter("tibber"), ([], 0))


if __name__ == "__main__":
    unittest.main()
