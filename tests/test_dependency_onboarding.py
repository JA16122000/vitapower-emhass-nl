"""Dependency handoffs for optional pricing, forecasting and planning services."""
import importlib.util
import sys
import unittest
from datetime import UTC
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


module = Path(__file__).resolve().parents[1] / "custom_components/vitapower_setup/diagnose.py"
spec = importlib.util.spec_from_file_location("vp_onboarding", module)
diagnose = importlib.util.module_from_spec(spec)
dt = SimpleNamespace(get_default_time_zone=lambda: UTC)
with patch.dict(sys.modules, {"homeassistant.util": SimpleNamespace(dt=dt)}):
    spec.loader.exec_module(diagnose)


class EntryState(Enum):
    LOADED = "loaded"
    SETUP_RETRY = "setup_retry"
    NOT_LOADED = "not_loaded"


class DependencyHandoffs(unittest.TestCase):
    def setUp(self):
        self.entries = []
        self.hass = SimpleNamespace(
            config=SimpleNamespace(components=set()),
            config_entries=SimpleNamespace(
                async_entries=lambda domain: [entry for entry in self.entries if entry.domain == domain],
                async_get_entry=lambda entry_id: None,
            ),
        )

    def price(self, supplier, source=None):
        config = {"price_profiles": {supplier: {"entity": source}}} if source else {}
        return diagnose._price_instruction(self.hass, supplier, None, config)

    def test_existing_entries_offer_configuration_or_repair(self):
        self.assertEqual(self.price("Tibber (EUR)")[1], diagnose.TIBBER)
        entry = SimpleNamespace(domain="tibber", source="ignore", state=EntryState.NOT_LOADED)
        self.entries.append(entry)
        self.assertEqual(self.price("Tibber (EUR)")[1], diagnose.TIBBER)
        entry.source = "user"
        self.assertEqual(self.price("Tibber (EUR)")[1], "/config/integrations/integration/tibber")
        entry.state = EntryState.LOADED
        self.assertEqual(self.price("Tibber (EUR)")[1], diagnose.SETTINGS)

    def test_price_selection_is_respected_before_data_arrives(self):
        self.assertEqual(self.price("Zonneplan")[1], diagnose.ZONNEPLAN)
        self.assertEqual(self.price("Tibber (EUR)", "sensor.vp_contracttarief")[1], diagnose.NORDPOOL)
        self.assertEqual(self.price("Zonneplan", "sensor.mijn_contract")[1], diagnose.SETTINGS)
        self.assertEqual(self.price("Mijn leverancier", "sensor.mijn_contract")[1], diagnose.SETTINGS)
        old_prices = SimpleNamespace(attributes={"source": "Vorige leverancier", "source_entity": "sensor.vp_contracttarief"})
        self.assertEqual(diagnose._price_instruction(self.hass, "Tibber (EUR)", old_prices, {})[1], diagnose.TIBBER)

    def test_solar_only_when_selected_and_missing(self):
        planner = {"load": {"mode": "hourly_profile", "hourly_w": [50] * 24}, "pv": {"mode": "no_pv"}}
        self.assertEqual(diagnose._forecast_check(self.hass, planner, False)["status"], "ok")
        planner["pv"] = {"mode": "forecast_solar"}
        self.assertEqual(diagnose._forecast_check(self.hass, planner, False)["url"], diagnose.SETUP_FLOW + "forecast_solar")
        self.entries.append(SimpleNamespace(domain="forecast_solar", state=EntryState.LOADED))
        self.assertEqual(diagnose._forecast_check(self.hass, planner, False)["url"], diagnose.SETTINGS)

    def test_existing_server_and_different_ha_installations(self):
        self.assertEqual(diagnose._emhass_setup(self.hass, {})[1], diagnose.EMHASS)
        self.hass.config.components.add("hassio")
        message, link = diagnose._emhass_setup(self.hass, {})
        self.assertIn("Draait EMHASS al?", message)
        self.assertEqual(link, diagnose.EMHASS_REPOSITORY)
        for flag in ("has_emhass_token", "has_ha_token"):
            self.assertEqual(diagnose._emhass_setup(self.hass, {flag: True})[1], diagnose.SETTINGS)

    def test_readonly_monitor_needs_no_planner_or_p1(self):
        report = diagnose.check_installation(self.hass, installation_mode="monitor")
        self.assertEqual(report["status"], "meekijken")
        self.assertEqual([item["id"] for item in report["checks"]], ["driver"])
        self.assertIsNone(report["next_url"])
        self.assertIsNone(report["next_title"])
        self.entries.append(SimpleNamespace(domain="vitapower_setup", data={"driver": {"read_only": False}}, state=EntryState.SETUP_RETRY))
        report = diagnose.check_installation(self.hass, installation_mode="monitor")
        self.assertEqual(report["next_title"], report["checks"][0]["label"])
        self.assertEqual(report["next_url"], "/config/integrations/integration/vitapower_setup")
        self.entries[0].state = EntryState.LOADED
        self.assertIsNone(diagnose.check_installation(self.hass, installation_mode="monitor")["next_url"])
