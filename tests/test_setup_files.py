"""Local file transaction and configuration migration tests; no HA installation required."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("vp_setup_files", ROOT / "custom_components/vitapower_setup/setup_files.py")
sf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sf)


class FileSetup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for name in (sf.HARDWARE, sf.PROFILES, sf.MARKET, sf.METERS, sf.TIBBER, sf.EXAMPLE, sf.SUPPLIERS):
            dest = self.root / name
            dest.parent.mkdir(exist_ok=True)
            dest.write_bytes((ROOT/name).read_bytes())

    def test_comparison_cannot_modify_hardware_or_overtake_confirmed_profile(self):
        edit = {"planning_only": True, "planner": {"model": {"capacity_wh": 6500}}}
        path = self.root / sf.HARDWARE
        before = path.read_bytes()
        review = sf.preview_settings(self.root, edit)
        sf.apply_settings(self.root, edit, expected=review["versions"])
        self.assertEqual(before, path.read_bytes())
        self.assertIsNone(sf.read_settings(self.root)["confirmed_profile"])
        for update in ({"hardware": {"writer_number": "number.other"}},
                       {"installation_profile": "fixed_8"},
                       {"planner": {"model": {"installation_profile": "fixed_8"}}}):
            with self.assertRaises(sf.ConfigConflict):
                sf.preview_settings(self.root, dict(edit, **update))
        review = sf.preview_settings(self.root, edit)
        sf.apply_settings(self.root, {"installation_profile": "fixed_8"}, confirm_profile_change=True)
        with self.assertRaises(sf.ConfigConflict):
            sf.apply_settings(self.root, edit, expected=review["versions"])
        self.assertEqual("fixed_8", sf.read_settings(self.root)["confirmed_profile"])

    def test_profile_binds_both_files_and_preserves_lower_power(self):
        sf.apply_settings(self.root, {"planner": {"model": {"charge_w": 300, "discharge_w": 3500}}})
        for profile, kwh, limit in (("fixed_4", 4, 2000), ("plug_12", 12, 800), ("fixed_16", 16, 800)):
            update = {"installation_profile": profile}
            review = sf.preview_settings(self.root, update)
            self.assertEqual(set(review["changed"]), {sf.HARDWARE, sf.PLANNER})
            sf.apply_settings(self.root, update, expected=review["versions"])
            current = sf.read_settings(self.root)
            self.assertEqual(current["hardware"]["installation_profile"], profile)
            model = current["planner"]["model"]
            self.assertEqual(model["installation_profile"], profile)
            self.assertEqual((model["capacity_wh"], model["charge_w"], model["discharge_w"]), (kwh * 1000, 300, limit))
        with self.assertRaises(sf.ConfigConflict):
            sf.preview_settings(self.root, {"installation_profile": "fixed_99"})

    def test_planner_choices_survive_reopen_and_removed_years_stay_removed(self):
        rate = {"mode": "components", "entity": "sensor.export_rates", "attribute": "forecast",
                "start_field": "from", "end_field": "until", "price_field": "spot.net",
                "scale_to_eur_kwh": 0.001, "add_eur_kwh_by_year": {"2030": 0.03, "2031": 0.01},
                "daylight_positive_fraction": 0.04}
        planner = {"model": {"soc_min": 12, "soc_max": 93, "charge_efficiency": 0.94,
                             "discharge_efficiency": 0.90},
                   "load": {"history_method": "previous_three_days"}, "export_price": rate,
                   "additional_load_entities": ["sensor.appliance_forecast"]}
        sf.apply_settings(self.root, {"planner": planner})
        saved = sf.read_settings(self.root)["planner"]
        for key in ("model", "load", "export_price"):
            for k, v in planner[key].items():
                self.assertEqual(saved[key][k], v)
        self.assertEqual(saved["additional_load_entities"], planner["additional_load_entities"])
        rate = {**rate, "add_eur_kwh_by_year": {"2031": 0.02}}
        sf.apply_settings(self.root, {"planner": {"export_price": rate, "additional_load_entities": []}})
        saved = sf.read_settings(self.root)["planner"]
        self.assertEqual(saved["export_price"]["add_eur_kwh_by_year"], {"2031": 0.02})
        self.assertEqual(saved["additional_load_entities"], [])

    def test_failed_profile_commit_holds_physical_confirmation_until_a_confirmed_retry(self):
        sf.apply_settings(self.root, {"installation_profile": "fixed_4"}, confirm_profile_change=True)
        self.assertEqual(sf.read_settings(self.root)["confirmed_profile"], "fixed_4")
        desired = {"installation_profile": "plug_4"}
        review = sf.preview_settings(self.root, desired)
        hardware = self.root / sf.HARDWARE
        hardware.write_text(hardware.read_text() + "# Handmatige wijziging\n")
        with self.assertRaises(sf.ConfigConflict):
            sf.apply_settings(self.root, desired, expected=review["versions"], confirm_profile_change=True)
        holding = sf.read_settings(self.root)
        self.assertTrue(holding["profile_change_pending"])
        self.assertIsNone(holding["confirmed_profile"])
        sf.apply_settings(self.root, {"planner": {"load": {"mode": "no_pv"}}})
        self.assertIsNone(sf.read_settings(self.root)["confirmed_profile"])
        # Explicit reconfirmation of the original settings also resolves an abandoned change.
        sf.apply_settings(self.root, {"installation_profile": "fixed_4"}, confirm_profile_change=True)
        self.assertEqual(sf.read_settings(self.root)["confirmed_profile"], "fixed_4")
        self.assertFalse((self.root / sf.PROFILE_HOLD).exists())
        sf.apply_settings(self.root, desired, confirm_profile_change=True)
        self.assertEqual(sf.read_settings(self.root)["confirmed_profile"], "plug_4")

    def test_planner_example_never_grants_physical_confirmation(self):
        sf.apply_settings(self.root, {"installation_profile": "fixed_8"}, confirm_profile_change=True)
        planner = self.root / sf.PLANNER
        (self.root / sf.EXAMPLE).write_bytes(planner.read_bytes())
        planner.unlink()
        settings = sf.read_settings(self.root)
        self.assertNotIn("installation_profile", settings["planner"]["model"])
        self.assertIsNone(settings["confirmed_profile"])

    def test_fresh_setup_preview_commit_reconfigure(self):
        changes = {"meters": {"grid": {"entity": "sensor.meter_actual"}},
                   "planner": {"ha_token": "actual-private-token", "emhass_token": "a-second-token"}}
        snapshot = (self.root/sf.METERS).read_text()
        view = sf.preview_settings(self.root, changes)
        self.assertEqual((self.root/sf.METERS).read_text(), snapshot)
        self.assertFalse((self.root/sf.PLANNER).exists())
        self.assertNotIn("actual-private-token", str(view))
        self.assertEqual(sf.apply_settings(self.root, changes, expected=view["versions"])["changed"], [sf.METERS,sf.PLANNER])
        self.assertTrue((self.root/sf.METERS).read_text().endswith(snapshot.splitlines(keepends=True)[-1]))
        state = sf.read_settings(self.root)
        self.assertTrue(state["has_ha_token"] and state["has_emhass_token"])
        self.assertNotIn("actual-private-token", str(state))
        self.assertEqual(sf.apply_settings(self.root, changes)["changed"], [])
        sf.apply_settings(self.root, {"planner": {"model": {"capacity_wh": 4000}, "ha_token": ""}})
        planner = json.loads((self.root/sf.PLANNER).read_text())
        self.assertEqual(planner["ha_token"],"actual-private-token")
        self.assertEqual(planner["model"]["capacity_wh"],4000)
        self.assertEqual((self.root/sf.PLANNER).stat().st_mode & 0o077, 0)

    def test_unrelated_profiles_and_flags_retained(self):
        prices = self.root/sf.PROFILES
        before = prices.read_text()
        updates = {"supplier": "NextEnergy", "price_profile": {"entity": "sensor.next", "interval_minutes": 60},
                   "market_contract": {"confirmed": True, "resolution_minutes": 60}, "market_config_entry": "local-entry",
                   "tibber": {"home_name": "Mijn huis", "price_sensor": "sensor.eur"}}
        sf.apply_settings(self.root, updates)
        self.assertIn(before.strip(), prices.read_text())
        data = sf.read_settings(self.root)
        self.assertEqual(data["tibber"]["home_name"],"Mijn huis")
        self.assertIn("Voorbeeld",data["market_contracts"])
        self.assertTrue(data["market_contracts"]["NextEnergy"]["confirmed"])
        sf.apply_settings(self.root, {"supplier":"NextEnergy", "price_profile":None})
        self.assertNotIn("NextEnergy", yaml.safe_load(prices.read_text()))
        self.assertIn(before.strip(),prices.read_text())

    def test_reject_changed_file_and_stay_read_only(self):
        settings = {"hardware":{"writer_number":"number.example"}}
        view = sf.preview_settings(self.root, settings)
        path = self.root/sf.HARDWARE
        path.write_text(path.read_text()+"# manual edit\n")
        with self.assertRaises(sf.ConfigConflict):
            sf.apply_settings(self.root, settings, expected=view["versions"])
        self.assertTrue(path.read_text().endswith("# manual edit\n"))
        (self.root/sf.METERS).write_text("x: !secret not-for-errors\n")
        self.assertTrue(sf.read_settings(self.root)["warnings"])
        with self.assertRaises(sf.ConfigConflict) as raised:
            sf.apply_settings(self.root, {"meters":{"grid":{"entity":"sensor.grid"}}})
        self.assertNotIn("not-for-errors",str(raised.exception))
        self.assertIn("!secret", (self.root/sf.METERS).read_text())

    def test_old_custom_tibber_adapter_does_not_silently_ignore_wizard(self):
        path=self.root/sf.TIBBER_ADAPTER
        path.parent.mkdir()
        path.write_text("template:\n  - variables: {home_name: mijn-oude-huis}\n")
        self.assertTrue(sf.read_settings(self.root)["warnings"])
        new={"tibber":{"home_name":"nieuw","price_sensor":"sensor.tarief"}}
        with self.assertRaises(sf.ConfigConflict):
            sf.preview_settings(self.root,new)
        path.write_bytes((ROOT/"optional/vitapower_tibber.yaml").read_bytes())
        self.assertIn(sf.TIBBER, sf.apply_settings(self.root,new)["changed"])

    def test_malformed_profile_does_not_break_read_only_check(self):
        (self.root/sf.PROFILES).write_text("Zonneplan: some-unexpected-value\n")
        (self.root/sf.MARKET).write_text("contracts: null\n")
        (self.root/sf.METERS).write_text("grid: null\n")
        settings=sf.read_settings(self.root)
        self.assertEqual(settings["meters"], {})
        self.assertEqual(settings["market_contracts"], {})
        self.assertEqual(settings["price_profiles"], {})
        self.assertEqual(len(settings["warnings"]), 3)

    def test_incomplete_layout_does_not_expose_or_generate_defaults(self):
        (self.root/sf.EXAMPLE).unlink()
        self.assertIn(sf.EXAMPLE,sf.read_settings(self.root)["missing_files"])
        with self.assertRaises(sf.ConfigConflict):
            sf.apply_settings(self.root, {"planner":{"ha_token":"private"}})
        self.assertFalse((self.root/sf.PLANNER).exists())

    def test_simulated_interruption_and_recovery(self):
        baseline = (self.root/sf.METERS).read_bytes()
        settings = {"meters":{"grid":{"entity":"sensor.new"}}, "planner":{"ha_token":"secret-value"}}
        old_write = sf._write_private
        def interrupt(path, data, mode=0o600):
            if path == self.root/sf.PLANNER:
                raise SystemExit()  # simulate process exit, skip normal error recovery
            return old_write(path,data,mode)
        with patch.object(sf,"_write_private",side_effect=interrupt):
            with self.assertRaises(SystemExit):
                sf.apply_settings(self.root,settings)
        self.assertTrue((self.root/sf.PENDING).exists())
        self.assertNotEqual((self.root/sf.METERS).read_bytes(),baseline)
        sf.read_settings(self.root)
        self.assertEqual((self.root/sf.METERS).read_bytes(),baseline)
        self.assertFalse((self.root/sf.PLANNER).exists())
        self.assertFalse((self.root/sf.PENDING).exists())

    def test_mid_update_manual_edit_preserved_and_previous_write_undone(self):
        original = (self.root/sf.METERS).read_bytes()
        settings = {"meters":{"grid":{"entity":"sensor.new"}}, "hardware":{"writer_number":"number.new"}}
        old_write = sf._write_private
        def concurrent(path, data, mode=0o600):
            old_write(path, data, mode)
            if path == self.root/sf.METERS and data != original:
                (self.root/sf.HARDWARE).write_text("manual: true\n")
        with patch.object(sf,"_write_private",side_effect=concurrent):
            with self.assertRaises(sf.ConfigConflict):
                sf.apply_settings(self.root,settings)
        self.assertEqual((self.root/sf.METERS).read_bytes(),original)
        self.assertEqual((self.root/sf.HARDWARE).read_text(),"manual: true\n")
        self.assertFalse((self.root/sf.PENDING).exists())
        self.assertEqual(len(list(self.root.glob(".vp-review-*"))),1)

    def test_symlinks_and_credential_urls(self):
        path=self.root/sf.PLANNER
        path.write_text(json.dumps({"ha_url":"http://pw:private-value@localhost/", "ha_token":"abc",
                                   "model":{"api_token":"hidden-model-value"},
                                   "unexpected_extra":{"password":"hidden-password"}}))
        safe=sf.read_settings(self.root)
        for sensitive in ("private-value", "hidden-model-value", "hidden-password", "abc"):
            self.assertNotIn(sensitive, str(safe))
        with self.assertRaises(sf.ConfigConflict):
            sf.apply_settings(self.root,{"planner":{"ha_url":"https://ha.local/?access_token=secret"}})
        with self.assertRaises(sf.ConfigConflict):
            sf.apply_settings(self.root,{"planner":{"ha_url":"https://other.example"}})
        path.unlink()
        path.symlink_to(self.root/"external-config")
        with self.assertRaises(sf.ConfigConflict):
            sf.preview_settings(self.root,{"planner":{"ha_token":"abc"}})
        self.assertFalse((self.root/"external-config").exists())
