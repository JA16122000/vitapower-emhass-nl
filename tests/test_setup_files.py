"""Read-only owner-managed planning and profile tests; no HA installation required."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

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


    def snapshot(self):
        return {p.relative_to(self.root):p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def manual(self, filename, **patch):
        path=self.root/filename
        src=path if path.exists() else self.root/sf.EXAMPLE
        if filename==sf.PLANNER:
            current=json.loads(src.read_bytes())
            current.update(patch)
            path.write_bytes(json.dumps(current).encode())
        else:
            current=yaml.safe_load(src.read_bytes())
            current.update(patch)
            path.write_bytes(yaml.safe_dump(current).encode())

    def test_shadow_cannot_select_hardware_on_behalf_of_the_owner(self):
        edits={"planning_only":True,"planner":{"model":{"capacity_wh":6500}}}
        before=self.snapshot()
        self.assertIn("6500",sf.preview_settings(self.root,edits)["instructions"])
        for change in ({"hardware":{"writer_number":"number.other"}},{"installation_profile":"fixed_8"},
                       {"planner":{"model":{"installation_profile":"fixed_8"}}}):
            with self.assertRaises(sf.ConfigConflict):
                sf.preview_settings(self.root,{**edits,**change})
        self.assertEqual(self.snapshot(),before)

    def test_all_profiles_include_correct_capacity_and_keep_lower_limit(self):
        before=self.snapshot()
        for profile,(capacity,limit) in sf.INSTALLATION_PROFILES.items():
            with self.subTest(profile=profile):
                result=sf.preview_settings(self.root,{"installation_profile":profile,
                            "planner":{"model":{"charge_w":300,"discharge_w":5000}}})
                self.assertEqual(set(result["changed"]),{sf.PLANNER,sf.HARDWARE})
                payload=result["instructions"].split("```json")[1].split("```")[0]
                model=json.loads(payload)["model"]
                self.assertEqual(model,dict(charge_w=300,discharge_w=limit,
                                 installation_profile=profile,capacity_wh=capacity))
        with self.assertRaises(sf.ConfigConflict):
            sf.preview_settings(self.root,{"installation_profile":"fixed_99"})
        self.assertEqual(self.snapshot(),before)

    def test_entry_and_both_manual_files_must_authorize_profile(self):
        data=dict(driver={"read_only":False},confirmed_profile="fixed_8",installation_mode="guided")
        self.manual(sf.HARDWARE,installation_profile="fixed_8")
        self.assertIsNone(sf.read_settings(self.root,data)["confirmed_profile"])
        self.manual(sf.PLANNER,model={"installation_profile":"fixed_8"})
        self.assertEqual(sf.read_settings(self.root,data)["confirmed_profile"],"fixed_8")
        for edit in ({"installation_mode":"monitor"},{"driver":{"read_only":True}},
                     {"confirmed_profile":"plug_4"},{"driver":None},{"profile_change_pending":True},{"read_only":True}):
            self.assertIsNone(sf.read_settings(self.root,{**data,**edit})["confirmed_profile"])
        self.assertIsNone(sf.read_settings(self.root,{})["confirmed_profile"])
        (self.root/sf.PROFILE_HOLD).write_bytes(b"pending")
        self.assertIsNone(sf.read_settings(self.root,data)["confirmed_profile"])
        with self.assertRaises(sf.ConfigConflict):
            sf.preview_settings(self.root,{"installation_profile":"fixed_8"})

    def test_pending_transaction_never_recovered_automatically(self):
        (self.root/sf.PENDING).mkdir()
        (self.root/sf.PENDING/"pending.json").write_bytes(b"do not touch")
        before=self.snapshot()
        with self.assertRaises(sf.ConfigConflict):
            sf.read_settings(self.root)
        with self.assertRaises(sf.ConfigConflict):
            sf.preview_settings(self.root,{"installation_profile":"monitor_only"})
        self.assertEqual(self.snapshot(),before)

    def test_preview_contains_only_selected_changes_and_no_stored_keys(self):
        token="private-value-not-for-wizard"
        self.manual(sf.PLANNER,ha_token=token,emhass_token=token,secret=token)
        before=self.snapshot()
        read=sf.read_settings(self.root)
        self.assertTrue(read["has_ha_token"] and read["has_emhass_token"])
        self.assertNotIn(token,repr(read))
        preview=sf.preview_settings(self.root,{"planner":{"load":{"mode":"history"}}})
        self.assertNotIn(token,repr(preview))
        for sub in ({"ha_url":"http://different.test"},{"ha_token":token},{"emhass_token":token}):
            with self.assertRaises(sf.ConfigConflict) as error:
                sf.preview_settings(self.root,{"planner":sub})
            self.assertNotIn(token,str(error.exception))
        self.assertEqual(before,self.snapshot())

    def test_urls_with_credentials_and_untrusted_nested_input(self):
        for url in ("http://user:password@server","http://host/?token=secret","http://host/#secret","ftp://host"):
            self.manual(sf.PLANNER,ha_url=url)
            self.assertEqual(sf.read_settings(self.root)["planner"]["ha_url"],"")
            with self.assertRaises(sf.ConfigConflict):
                sf.preview_settings(self.root,{"planner":{"ha_url":url}})
        with self.assertRaises(sf.ConfigConflict):
            sf.preview_settings(self.root,{"planner":{"pv":{"mode":"```"}}})

    def test_local_tibber_override_left_untouched(self):
        adapter=self.root/sf.TIBBER_ADAPTER
        adapter.parent.mkdir()
        adapter.write_bytes(b"template: []")
        before=self.snapshot()
        self.assertTrue(sf.read_settings(self.root)["warnings"])
        with self.assertRaises(sf.ConfigConflict):
            sf.preview_settings(self.root,{"tibber":{"home_name":"test"}})
        self.assertEqual(before,self.snapshot())

    def test_missing_or_malformed_files_never_created_or_repaired(self):
        (self.root/sf.PLANNER).write_bytes(b'{"ha_token":"private"')
        (self.root/sf.HARDWARE).write_bytes(b"key: one\nkey: two")
        (self.root/sf.METERS).unlink()
        before=self.snapshot()
        read=sf.read_settings(self.root)
        self.assertIn(sf.METERS,read["missing_files"])
        self.assertNotIn("private",repr(read))
        self.assertTrue(read["warnings"])
        self.assertIsNone(read["confirmed_profile"])
        self.assertEqual(before,self.snapshot())

    def test_duplicate_profile_key_cannot_be_implicitly_approved(self):
        (self.root/sf.PLANNER).write_bytes(
            b'{"model":{"installation_profile":"plug_4","installation_profile":"fixed_8"}}')
        self.manual(sf.HARDWARE,installation_profile="fixed_8")
        data=dict(driver={"read_only":False},confirmed_profile="fixed_8",installation_mode="guided")
        report=sf.read_settings(self.root,data)
        self.assertIsNone(report["confirmed_profile"])
        self.assertTrue(report["warnings"])
