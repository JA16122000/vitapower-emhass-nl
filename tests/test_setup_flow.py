"""Isolated onboarding tests. The Core-container CI job also uses the genuine HA forms."""
import importlib
import importlib.util
import json
from pathlib import Path
import shutil
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
HAS_CORE = importlib.util.find_spec("homeassistant") is not None


class _Selector:
    def __init__(self, *args, **kwargs):
        self.config = args[0] if args else kwargs


class _FlowAPI:
    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__()

    @property
    def source(self):
        return self.context["source"]

    def add_suggested_values_to_schema(self, schema, values):
        for key in schema.schema:
            if key in values:
                key.description = {"suggested_value": values[key]}
        return schema

    def async_show_form(self, **kwargs):
        return {"type": "form", **kwargs}

    def async_create_entry(self, **kwargs):
        return {"type": "create_entry", **kwargs}

    def async_abort(self, **kwargs):
        return {"type": "abort", **kwargs}


class _Marker(str):
    def __new__(cls, name, **kwargs):
        item = super().__new__(cls, name)
        item.description = kwargs.get("description")
        item.default = kwargs.get("default")
        return item


def _module(name, **attrs):
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    return module


def _local_modules():
    """Only the HA form, event and registry boundaries are doubled locally."""
    selectors = _module("homeassistant.helpers.selector")
    selectors.__getattr__ = lambda name: (
        types.SimpleNamespace(PASSWORD="password", TEXT="text", URL="url", NUMBER="number",
                              DROPDOWN="dropdown", LIST="list", BOX="box")
        if name.endswith(("Mode", "Type")) else dict if name.endswith(("Config", "Dict")) else _Selector)
    registry = _module("homeassistant.helpers.entity_registry", async_get=lambda hass: hass.registry)
    events = _module("homeassistant.helpers.event", async_track_state_change_event=Mock())
    core = _module("homeassistant.core", callback=lambda method: method, HomeAssistant=object)
    entries = _module("homeassistant.config_entries", ConfigFlow=_FlowAPI, ConfigEntry=object, SOURCE_RECONFIGURE="reconfigure")
    helpers = _module("homeassistant.helpers", selector=selectors, entity_registry=registry, event=events)
    constants = _module("homeassistant.const", Platform=types.SimpleNamespace(SENSOR="sensor"),
                        EVENT_HOMEASSISTANT_STARTED="homeassistant_started")
    modules = [selectors, registry, events, core, entries, helpers, constants,
               _module("homeassistant", config_entries=entries, helpers=helpers),
               _module("homeassistant.exceptions", HomeAssistantError=RuntimeError),
               _module("probatio", Schema=lambda schema: types.SimpleNamespace(schema=schema),
                       Optional=_Marker, Required=_Marker)]
    return {m.__name__: m for m in modules}


def _load_component():
    package_name = "custom_components.vitapower_setup"
    if HAS_CORE:
        sys.path.insert(0, str(ROOT))
        try:
            package = importlib.import_module(package_name)
            return package, importlib.import_module(package_name + ".config_flow")
        finally:
            sys.path.pop(0)
    with patch.dict(sys.modules, _local_modules()):
        sys.path.insert(0, str(ROOT))
        try:
            package = importlib.import_module(package_name)
            return package, importlib.import_module(package_name + ".config_flow")
        finally:
            sys.path.pop(0)


class GuardTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.package, cls.flow = _load_component()

    async def test_pending_helpers_wait_for_release_and_never_dispatch(self):
        hass = Mock()
        hass.config_entries.async_forward_entry_setups = AsyncMock()
        hass.services.async_call = AsyncMock()
        hass.async_add_executor_job = AsyncMock(return_value={})
        hass.config.path.return_value = "/unused"
        selected = {"input_select.vp_price_source": "Tibber (EUR)"}
        entry = Mock()
        entry.data = {"pending_helpers": selected.copy()}
        hass.states.get.return_value = types.SimpleNamespace(
            state="Zonneplan", attributes={"options": ["Zonneplan", "Tibber (EUR)"]})
        for owned in ("on", "unavailable", "unknown", None):
            with self.subTest(owned=owned):
                hass.states.is_state.side_effect = lambda name, value: (
                    "off" if name.endswith("vp_control_enabled") else owned) == value
                with patch.object(self.package, "async_track_state_change_event", return_value=lambda: None):
                    await self.package.async_setup_entry(hass, entry)
                hass.services.async_call.assert_not_awaited()
                hass.config_entries.async_update_entry.assert_not_called()
        hass.states.is_state.side_effect = lambda _name, value: value == "off"
        with patch.object(self.package, "async_track_state_change_event", return_value=lambda: None):
            await self.package.async_setup_entry(hass, entry)
        hass.services.async_call.assert_awaited_once_with(
            "input_select", "select_option", {"entity_id": "input_select.vp_price_source", "option": "Tibber (EUR)"},
            blocking=True)
        self.assertEqual(hass.config_entries.async_update_entry.call_args.kwargs["data"]["pending_helpers"], {})


class WizardTests(unittest.IsolatedAsyncioTestCase):
    """Exercise real wizard step bodies and file operations against a temporary config."""
    @classmethod
    def setUpClass(cls):
        cls.package, cls.flow = _load_component()

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for folder in ("vitapower", "planner"):
            shutil.copytree(ROOT / folder, self.root / folder, ignore=shutil.ignore_patterns("__pycache__"))
        self.hass = Mock()
        self.hass.registry.entities = {}
        self.hass.registry.async_get.return_value = None
        self.hass.config.path.return_value = str(self.root)
        self.hass.config.time_zone = "Europe/Amsterdam"
        self.hass.services.async_call = AsyncMock()
        self.hass.config_entries.async_entries.return_value = []
        self.hass.states.get.return_value = None
        self.hass.states.is_state.return_value = False
        self.hass.states.async_all.return_value = []

        async def executor(job, *args):
            return job(*args)

        self.hass.async_add_executor_job = executor
        self.wiz = self.flow.VitaPowerFlow()
        self.wiz.context = {"source": "user"}
        self.wiz.hass = self.hass
        self.wiz.handler = "vitapower_setup"
        self.wiz.flow_id = "qa"
        self.wiz.async_set_unique_id = AsyncMock()
        self.wiz._abort_if_unique_id_configured = Mock()
        self.enterContext(patch.object(self.flow.er, "async_get", return_value=self.hass.registry))

    async def test_empty_install_shows_checks_and_status_only_entry(self):
        page = await self.wiz.async_step_user()
        self.assertEqual(page["step_id"], "user")
        text = page["description_placeholders"]["checks"].lower()
        for expected in ("emhass", "p1", "modbus"):
            self.assertIn(expected, text)
        result = await self.wiz.async_step_user({"route": "status"})
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(result["data"], {})
        self.hass.services.async_call.assert_not_awaited()
        self.assertFalse((self.root / "planner/config.json").exists())

    async def test_missing_release_can_still_add_status_without_writes(self):
        (self.root / "vitapower/leveranciers.yaml").unlink()
        await self.wiz.async_step_user()
        page = await self.wiz.async_step_user({"route": "guided"})
        self.assertEqual(page["step_id"], "install")
        self.assertFalse((self.root / "vitapower/leveranciers.yaml").exists())
        result = await self.wiz.async_step_user({"route": "status"})
        self.assertEqual(result["type"], "create_entry")
        self.hass.services.async_call.assert_not_awaited()

    async def _fresh_marketplace(self, route):
        shutil.rmtree(self.root / "vitapower")
        shutil.rmtree(self.root / "planner")
        (self.root / "configuration.yaml").write_text("default_config:\n", encoding="utf-8")
        await self.wiz.async_step_user()
        return await self.wiz.async_step_user({"route": route})

    async def test_monitor_route_has_its_own_confirmation_and_only_installs_status_dashboard(self):
        form = await self._fresh_marketplace("monitor")
        self.assertEqual(form["errors"], {})
        self.assertEqual(form["step_id"], "install")
        self.assertIn("vitapower-monitor.yaml", form["description_placeholders"]["files"])
        self.assertFalse((self.root / "vitapower-monitor.yaml").exists())
        form = await self.wiz.async_step_install({"confirm": False})
        self.assertEqual(form["errors"]["base"], "install_confirm")
        completed = await self.wiz.async_step_install({"confirm": True})
        self.assertEqual(completed["step_id"], "installed")
        self.assertTrue((self.root / "vitapower-monitor.yaml").exists())
        self.assertFalse((self.root / "packages").exists())
        self.assertFalse((self.root / "planner").exists())
        self.assertFalse((self.root / "custom_components" / self.flow.DRIVER).exists())
        self.assertNotIn("packages:", (self.root / "configuration.yaml").read_text())
        self.assertIn("vitapower-accu", (self.root / "configuration.yaml").read_text())
        self.assertEqual((await self.wiz.async_step_installed({"next": "finish"}))["data"]["installation_mode"], "monitor")
        self.hass.services.async_call.assert_not_awaited()

    async def test_registration_conflict_leaves_fresh_configuration_and_assets_untouched(self):
        form = await self._fresh_marketplace("guided")
        self.assertEqual(form["errors"], {})
        changed = "default_config:\n# local edit\n"
        (self.root / "configuration.yaml").write_text(changed, encoding="utf-8")
        rejected = await self.wiz.async_step_install({"confirm": True})
        self.assertEqual(rejected["errors"]["base"], "install_conflict")
        self.assertEqual((self.root / "configuration.yaml").read_text(), changed)
        self.assertFalse((self.root / "vitapower-dashboard.yaml").exists())
        self.assertFalse((self.root / "packages").exists())
        self.hass.services.async_call.assert_not_awaited()

    async def test_guided_install_driver_confirmation_recovery_and_preservation_of_entry_settings(self):
        form = await self._fresh_marketplace("guided")
        self.assertEqual(form["errors"], {})
        self.assertIn("vitapower-dashboard.yaml", form["description_placeholders"]["files"])
        completed = await self.wiz.async_step_install({"confirm": True})
        self.assertEqual(completed["step_id"], "installed")
        driver = self.root / "custom_components" / self.flow.DRIVER
        self.assertFalse(driver.exists())
        self.assertTrue((self.root / "vitapower-dashboard.yaml").exists())
        old = {"custom_setting": "preserved", "pending_helpers": {"input_number.vp_charge_limit_w": 300}}
        for _ in range(2):
            preview = await self.wiz.async_step_installed({"next": "driver"})
            self.assertEqual(preview["step_id"], "driver")
            self.assertEqual(preview["description_placeholders"]["state"], "afwezig")
            self.assertFalse(driver.exists())
            self.assertIn("base", (await self.wiz.async_step_driver({"confirm": False}))["errors"])
            self.assertEqual((await self.wiz.async_step_driver({"back": True}))["step_id"], "installed")
        await self.wiz.async_step_installed({"next": "driver"})
        self.hass.states.is_state.side_effect = lambda key, value: key.endswith("remote_owned") and value == "on"
        self.assertEqual((await self.wiz.async_step_driver({"confirm": True}))["errors"]["base"], "driver_busy")
        self.assertFalse(driver.exists())
        self.hass.states.is_state.side_effect = lambda *args: False
        done = await self.wiz.async_step_driver({"confirm": True})
        self.assertEqual(done["step_id"], "installed")
        self.assertTrue((driver / "manifest.json").exists())
        self.assertRegex(done["description_placeholders"]["recovery"], r"^[0-9a-f]{32}$")
        restore = await self.wiz.async_step_installed({"next": "restore"})
        self.assertEqual(restore["step_id"], "driver_restore")
        await self.wiz.async_step_driver_restore({"confirm": True})
        self.assertFalse(driver.exists())
        self.wiz.context["source"] = "reconfigure"
        self.wiz._get_reconfigure_entry = Mock(return_value=types.SimpleNamespace(data=old))
        self.wiz.async_update_reload_and_abort = Mock()
        await self.wiz.async_step_installed({"next": "finish"})
        saved = self.wiz.async_update_reload_and_abort.call_args.kwargs["data"]
        self.assertEqual(saved["installation_mode"], "guided")
        self.assertEqual(saved["pending_helpers"], old["pending_helpers"])
        self.assertEqual(saved["custom_setting"], "preserved")
        self.hass.services.async_call.assert_not_awaited()

    async def test_active_command_on_an_existing_driver_blocks_replacement(self):
        self.wiz.install_mode = "guided"
        eid = "binary_sensor.custom_dispatch_feedback"
        self.hass.registry.entities = {eid: types.SimpleNamespace(
            entity_id=eid, domain="binary_sensor", platform=self.flow.DRIVER, translation_key="dispatch_active",
            unique_id="tower_dispatch_active", disabled_by=None)}
        self.hass.states.get.side_effect = lambda key: types.SimpleNamespace(state="on", attributes={}) if key == eid else None
        with patch.object(self.flow, "check_guarded_driver", return_value="0.4.0 standaard"), \
                patch.object(self.flow, "install_guarded_driver") as install:
            await self.wiz.async_step_installed({"next": "driver"})
            form = await self.wiz.async_step_driver({"confirm": True})
            self.assertEqual(form["errors"]["base"], "driver_busy")
            install.assert_not_called()

    async def test_prevents_self_referential_meter_and_mixing_up_power(self):
        await self.wiz.async_step_user()
        meters = await self.wiz.async_step_user({"route": "guided"})
        self.assertEqual(meters["step_id"], "meters")
        self.hass.states.get.return_value = types.SimpleNamespace(state="485", attributes={"unit_of_measurement": "W"})
        page = await self.wiz.async_step_meters({"grid": "sensor.vp_grid_power"})
        self.assertIn("grid", page["errors"])
        page = await self.wiz.async_step_meters({"battery": "sensor.watt", "confirmed": "sensor.watt"})
        self.assertIn("confirmed", page["errors"])

    async def test_prevents_config_edits_while_control_or_release_is_active(self):
        for guard in ("input_boolean.vp_control_enabled", "input_boolean.vp_remote_owned"):
            with self.subTest(guard=guard):
                await self.wiz.async_step_user()
                self.hass.states.is_state.side_effect = lambda key, value: key == guard and value == "on"
                page = await self.wiz.async_step_user({"route": "guided"})
                self.assertEqual(page["errors"]["base"], "busy")
                self.hass.services.async_call.assert_not_awaited()

    async def _to_review(self):
        await self.wiz.async_step_user()
        await self.wiz.async_step_user({"route": "guided"})
        self.assertEqual((await self.wiz.async_step_meters({}))["step_id"], "price")
        result = await self.wiz.async_step_price({"supplier": "ANWB Energie", "kind": "custom"})
        self.assertEqual(result["step_id"], "price_profile")
        result = await self.wiz.async_step_price_profile({
            "source": "sensor.contract_uren", "attribute": "prices", "start": "start",
            "end": "end", "price": "price", "unit": "EUR/kWh", "interval": "60",
        })
        self.assertEqual(result["step_id"], "planner")
        result = await self.wiz.async_step_planner({
            "ha_token": "fake-private-token", "emhass_token": "fake-emhass-key",
            "capacity_wh": 8000, "load_mode": "hourly_profile", "pv_mode": "no_pv",
        })
        self.assertEqual(result["step_id"], "forecasts")
        result = await self.wiz.async_step_forecasts({"hourly_w": " ".join(["450"] * 24)})
        self.assertEqual(result["step_id"], "power")
        return await self.wiz.async_step_power({"charge_limit_w": 300, "discharge_limit_w": 400})

    async def test_guided_hour_contract_waits_for_consent_and_writes_private_config(self):
        review = await self._to_review()
        self.assertEqual(review["step_id"], "review")
        path = self.root / "planner/config.json"
        original = (self.root / "vitapower/prijsbronnen.yaml").read_bytes()
        self.assertFalse(path.exists())
        self.assertNotIn("fake-private-token", str(review))
        decline = await self.wiz.async_step_review({"save": False})
        self.assertIn("base", decline["errors"])
        self.assertFalse(path.exists())
        self.assertEqual((self.root / "vitapower/prijsbronnen.yaml").read_bytes(), original)
        self.hass.states.is_state.side_effect = lambda key, value: key.endswith("vp_remote_owned") and value == "on"
        self.assertEqual((await self.wiz.async_step_review({"save": True}))["errors"]["base"], "busy")
        self.assertFalse(path.exists())
        self.hass.states.is_state.side_effect = lambda key, value: False
        entry = await self.wiz.async_step_review({"save": True})
        self.assertEqual(entry["type"], "create_entry")
        self.assertNotIn("fake-private-token", repr(entry))
        self.assertNotIn("fake-emhass-key", repr(entry))
        cfg = json.loads(path.read_text())
        self.assertEqual(cfg["ha_token"], "fake-private-token")
        self.assertEqual(cfg["load"]["hourly_w"], [450]*24)
        self.assertEqual(cfg["pv"]["mode"], "no_pv")
        self.assertEqual(path.stat().st_mode & 0o077, 0)
        import yaml
        profiles = yaml.safe_load((self.root / "vitapower/prijsbronnen.yaml").read_bytes())
        self.assertIn("Zonneplan", profiles)
        self.assertEqual(profiles["ANWB Energie"]["interval_minutes"], 60)
        self.assertEqual(entry["data"]["pending_helpers"]["input_select.vp_price_source"], "ANWB Energie")
        self.hass.services.async_call.assert_not_awaited()

    async def test_parallel_file_change_is_not_overwritten_by_wizard(self):
        await self._to_review()
        path = self.root / "vitapower/prijsbronnen.yaml"
        later = path.read_bytes() + b"\n# Newly saved local changes\n"
        path.write_bytes(later)
        result = await self.wiz.async_step_review({"save": True})
        self.assertEqual(result["errors"]["base"], "conflict")
        self.assertEqual(path.read_bytes(), later)
        self.assertFalse((self.root / "planner/config.json").exists())

    async def test_stored_credentials_are_not_reused_at_a_new_server(self):
        path = self.root / "planner/config.json"
        cfg = json.loads((self.root / "planner/config.example.json").read_bytes())
        cfg.update(emhass_token="previous-emhass-token")
        path.write_text(json.dumps(cfg))
        await self.wiz.async_step_user()
        page = await self.wiz.async_step_planner({"emhass_url": "http://other-emhass.test:5000"})
        self.assertEqual(page["errors"].get("emhass_token"), "new_token_required")
        self.assertNotIn("previous-emhass-token", repr(page))
        self.assertEqual(json.loads(path.read_bytes()), cfg)

    async def test_meter_autosuggestions_require_one_unambiguous_tower(self):
        def device(eid, owner):
            return types.SimpleNamespace(entity_id=eid, domain="sensor", platform="alphaess_modbus_vitapower",
                    unique_id=owner + "_dispatch_power", translation_key="dispatch_power",
                    device_id=owner, config_entry_id=owner, disabled_by=None)
        items = {"sensor.renamed_power": device("sensor.renamed_power", "tower1")}
        self.hass.registry.entities = items
        self.hass.states.get.side_effect = lambda key: types.SimpleNamespace(state="300", attributes={
            "unit_of_measurement": "W"}) if key in items else None
        await self.wiz.async_step_user()
        self.assertEqual(self.wiz._meter_suggestion("confirmed"), "sensor.renamed_power")
        items["sensor.second_tower"] = device("sensor.second_tower", "tower2")
        self.assertIsNone(self.wiz._meter_suggestion("confirmed"))

    async def test_upgrade_adds_inverter_voltage_preserving_old_bindings_and_limits(self):
        import yaml
        path = self.root / "vitapower/hardware.yaml"
        previous = yaml.safe_load(path.read_bytes())
        previous.pop("inverter_voltage", None)
        path.write_text(yaml.safe_dump(previous))
        eid = "sensor.renamed_ac_voltage"
        battery = "sensor.battery_pack_voltage"
        def device(entity_id, key):
            return types.SimpleNamespace(entity_id=entity_id, domain="sensor", platform="alphaess_modbus_vitapower",
                                         translation_key=key, unique_id="tower_" + key, device_id="tower",
                                         config_entry_id="entry", disabled_by=None)
        items = {eid: device(eid, "grid_voltage"), battery: device(battery, "battery_voltage")}
        self.hass.registry.entities = items
        self.hass.registry.async_get.side_effect = items.get
        self.hass.states.get.side_effect = lambda key: (
            types.SimpleNamespace(state="230", attributes={"unit_of_measurement": "V"}) if key in items else None)
        await self.wiz.async_step_user()
        page = await self.wiz.async_step_power({"inverter_voltage": battery})
        self.assertEqual(page["errors"].get("inverter_voltage"), "driver_source")
        self.assertTrue(any(str(k) == "inverter_voltage" and k.description == {"suggested_value": eid}
                            for k in page["data_schema"].schema))
        page = await self.wiz.async_step_power({"inverter_voltage": eid})
        self.assertEqual(page["step_id"], "review")
        result = await self.wiz.async_step_review({"save": True})
        self.assertEqual(result["data"]["pending_helpers"], {})
        self.assertEqual(yaml.safe_load(path.read_bytes()), {**previous, "inverter_voltage": eid})
        self.assertEqual(self.flow.read_settings(self.root)["hardware"]["inverter_voltage"], eid)
        self.hass.services.async_call.assert_not_awaited()

    def test_limits_and_labels_match_published_profile(self):
        self.assertEqual(self.flow.LIMITS["charge_limit_w"], (3680, 10, "W"))
        self.assertEqual(self.flow.LIMITS["branch_limit_a"], (16, 0.1, "A"))
        for path in ("strings.json", "translations/nl.json", "translations/en.json"):
            flow = json.loads((ROOT / "custom_components/vitapower_setup" / path).read_text())["config"]
            self.assertIn("inverter_voltage", flow["step"]["power"]["data"])
            self.assertIn("voltage_unit", flow["error"])

    async def test_optional_adapters_have_separate_guidance_and_validate_before_saving(self):
        await self.wiz.async_step_user()
        result = await self.wiz.async_step_price({"supplier": "ANWB Energie", "kind": "native"})
        self.assertEqual(result["errors"].get("kind"), "no_native")
        result = await self.wiz.async_step_price({"supplier": "Tibber (EUR)", "kind": "native"})
        self.assertEqual(result["step_id"], "tibber")
        invalid = await self.wiz.async_step_tibber({"home_name": "Voorbeeld"})
        self.assertEqual(invalid["errors"].get("base"), "incomplete")
        result = await self.wiz.async_step_price({"supplier": "ANWB Energie", "kind": "market"})
        self.assertEqual(result["step_id"], "market")
        invalid = await self.wiz.async_step_market({"resolution": "60", "confirmed": True})
        self.assertIn("purchase_fee_ex_vat_eur_kwh", invalid["errors"])
        self.assertFalse((self.root / "planner/config.json").exists())
        self.hass.services.async_call.assert_not_awaited()

    async def test_invalid_address_cannot_echo_credentials_in_suggested_form_values(self):
        await self.wiz.async_step_user()
        result = await self.wiz.async_step_planner({
            "ha_url": "http://user:sample-password@host.example",
            "ha_token": "sample-token", "emhass_url": "http://host.example/?token=sample-query-key"})
        self.assertEqual(result["errors"]["ha_url"], "invalid_url")
        suggestions = [getattr(key, "description", None) for key in result["data_schema"].schema]
        for secret in ("sample-password", "sample-token", "sample-query-key"):
            self.assertNotIn(secret, repr(suggestions))
            self.assertNotIn(secret, repr(result["description_placeholders"]))
