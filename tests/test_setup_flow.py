"""Isolated onboarding tests. The Core-container CI job also uses the genuine HA forms."""
import asyncio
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

    def async_show_progress(self, **kwargs):
        return {"type": "progress", **kwargs}

    def async_show_progress_done(self, *, next_step_id):
        return {"type": "progress_done", "step_id": next_step_id}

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
    devices = _module("homeassistant.helpers.device_registry", async_get=lambda hass: hass.devices)
    helpers = _module("homeassistant.helpers", device_registry=devices, selector=selectors, entity_registry=registry, event=events)
    constants = _module("homeassistant.const", Platform=types.SimpleNamespace(SENSOR="sensor", SWITCH="switch", UPDATE="update"),
                        EVENT_HOMEASSISTANT_STARTED="homeassistant_started")
    modules = [devices, selectors, registry, events, core, entries, helpers, constants,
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

    async def test_active_profile_is_revoked_synchronously_on_renamed_status_sensor(self):
        hass = Mock()
        entry = types.SimpleNamespace(entry_id="instance", data={"installation_mode": "guided"})
        registry = Mock()
        registry.async_get_entity_id.return_value = "sensor.renamed_status"
        hass.states.get.return_value = types.SimpleNamespace(state="gereed", attributes={
            "confirmed_profile": "fixed_8", "summary": "installatie"})
        hass.config_entries.async_update_entry.side_effect = lambda old, *, data: setattr(old, "data", data)
        with patch.object(self.package.er, "async_get", return_value=registry):
            revision = self.package.async_invalidate_profile(hass, entry)
        self.assertTrue(entry.data["profile_change_pending"])
        self.assertEqual(entry.data["profile_revision"], revision)
        registry.async_get_entity_id.assert_called_once_with("sensor", "vitapower_setup", "instance_installation_status")
        hass.states.async_set.assert_called_once_with("sensor.renamed_status", "wachten",
            {"confirmed_profile": None, "summary": "De installatiehulp verwerkt de profielwijziging."})

    async def test_queued_sensor_write_cannot_republish_a_profile_from_an_older_snapshot(self):
        if HAS_CORE:
            module = importlib.import_module(self.package.__name__ + ".sensor")
        else:
            mods = _local_modules()
            mods["homeassistant.const"].EntityCategory = types.SimpleNamespace(DIAGNOSTIC="diagnostic")
            mods["homeassistant.components.sensor"] = _module("homeassistant.components.sensor", SensorEntity=object)
            mods["homeassistant.helpers.entity_platform"] = _module("homeassistant.helpers.entity_platform", AddEntitiesCallback=object)
            with patch.dict(sys.modules, mods), patch.object(sys, "path", [str(ROOT), *sys.path]):
                module = importlib.import_module(self.package.__name__ + ".sensor")
        entry = types.SimpleNamespace(entry_id="instance", data={},
                                      runtime_data={"confirmed_profile": "fixed_8", "read_profile_revision": None})
        sensor = module.SetupStatus(entry)
        sensor._attr_extra_state_attributes = {"confirmed_profile": "fixed_8"}
        self.assertEqual(sensor.extra_state_attributes["confirmed_profile"], "fixed_8")
        entry.data = {"profile_revision": "next", "profile_change_pending": True}
        self.assertIsNone(sensor.extra_state_attributes["confirmed_profile"])
        entry.data["profile_change_pending"] = False
        self.assertIsNone(sensor.extra_state_attributes["confirmed_profile"])
        entry.runtime_data = {"read_profile_revision": "next", "confirmed_profile": "plug_4"}
        self.assertIsNone(sensor.extra_state_attributes["confirmed_profile"])
        sensor._attr_extra_state_attributes = {"confirmed_profile": "plug_4"}
        self.assertEqual(sensor.extra_state_attributes["confirmed_profile"], "plug_4")

    async def test_pending_helpers_wait_for_release_and_never_dispatch(self):
        updater = _module("custom_components.vitapower_setup.release_update", ReleaseUpdater=Mock(), disk_version=Mock(), installed_graph_revision=Mock())
        boundary = patch.dict(sys.modules, {updater.__name__: updater})
        boundary.start()
        self.addCleanup(boundary.stop)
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
        self.hass.config.components = set()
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

    async def test_new_setup_requests_beta_visibility_without_enabling_beta_installation(self):
        form = await self.wiz.async_step_user()
        fields = form["data_schema"].schema
        default = next(k.default for k in fields if str(k) == "auto_update_enabled")
        self.assertIs(default() if callable(default) else default, True)
        self.assertEqual(fields["show_beta_releases"].config["options"], ["yes", "no"])
        for params in ({}, {"show_beta_releases": True}, {"show_beta_releases": "maybe"}):
            result = await self.wiz.async_step_user({"route": "status", **params})
            self.assertEqual(result["errors"], {"show_beta_releases": "choose_beta_visibility"})
        for auto in (True, False):
            for visible in ("yes", "no"):
                result = await self.wiz.async_step_user(
                    {"route": "status", "auto_update_enabled": auto, "show_beta_releases": visible})
                self.assertEqual(result["data"], {
                    "auto_update_enabled": auto, "show_beta_releases": visible == "yes"})
        self.hass.services.async_call.assert_not_awaited()

    async def test_reconfigure_preserves_update_choices_and_absent_legacy_keys(self):
        self.wiz.context["source"] = "reconfigure"
        entry = types.SimpleNamespace(data={})
        self.wiz._get_reconfigure_entry = Mock(return_value=entry)
        self.wiz.async_update_reload_and_abort = Mock()
        for prefs in ({}, {"auto_update_prereleases": True},
                      {"auto_update_enabled": False, "show_beta_releases": True}):
            entry.data = prefs
            form = await self.wiz.async_step_reconfigure()
            self.assertEqual(set(form["data_schema"].schema), {"route"})
            self.assertNotIn("install_beta", form["data_schema"].schema["route"].config["options"])
            self.wiz._finish({"supplier": "test"})
            self.assertEqual(self.wiz.async_update_reload_and_abort.call_args.kwargs["data"],
                             {**prefs, "supplier": "test"})

    @unittest.skipUnless(HAS_CORE, "Requires the Home Assistant config entry states")
    async def test_legacy_guard_understands_real_core_entry_states(self):
        from homeassistant.config_entries import ConfigEntryState
        from custom_components.vitapower_setup.release_update import _driver_loaded
        for state in ConfigEntryState:
            entry = types.SimpleNamespace(state=state, disabled_by=None)
            self.assertEqual(_driver_loaded(entry), state is ConfigEntryState.LOADED)
            entry.disabled_by = "user"
            self.assertFalse(_driver_loaded(entry))

    async def test_legacy_action_requires_reconfiguration_review_and_fresh_confirmation(self):
        self.wiz.context["source"] = "reconfigure"
        manager = types.SimpleNamespace(busy=False, pending=None, restart_requested=False)
        entry = types.SimpleNamespace(data={}, runtime_data={"release_updater": manager})
        self.wiz._get_reconfigure_entry = Mock(return_value=entry)
        step = self.wiz.async_step_legacy_update
        key = "update.original_driver"
        with patch.object(self.wiz, "_legacy_candidate", AsyncMock(return_value=key)) as verify:
            menu = await self.wiz.async_step_reconfigure()
            self.assertIn("legacy_update", menu["data_schema"].schema["route"].config["options"])
            self.assertEqual((await step({"confirm": True}))["reason"], "legacy_changed")
            form = await self.wiz.async_step_reconfigure({"route": "legacy_update"})
            self.assertEqual(form["description_placeholders"]["entity_id"], key)
            self.assertEqual((await step({"confirm": False}))["reason"], "legacy_cancelled")
            await step()
            manager.busy = True
            self.assertEqual((await step({"confirm": True}))["reason"], "legacy_changed")
            manager.busy = False
            await step()
            verify.reset_mock()
            self.assertEqual((await step({"confirm": True}))["reason"], "legacy_disabled")
            verify.assert_awaited_once_with(disable=key)
            self.assertEqual((await step({"confirm": True}))["reason"], "legacy_changed")
            verify.assert_awaited_once_with(disable=key)
        self.hass.services.async_call.assert_not_awaited()
        self.assertEqual(entry.data, {})

    async def test_beta_confirmation_is_bound_to_version_and_manager(self):
        self.wiz.context["source"] = "reconfigure"
        manager = types.SimpleNamespace(beta_offer={"tag_name": "2027.1.0b1"}, install_beta=AsyncMock(return_value=True))
        entry = types.SimpleNamespace(data={}, runtime_data={"release_updater": manager})
        self.wiz._get_reconfigure_entry = Mock(return_value=entry)
        menu = await self.wiz.async_step_reconfigure()
        self.assertIn("install_beta", menu["data_schema"].schema["route"].config["options"])
        step = self.wiz.async_step_install_beta
        self.assertEqual((await step({"confirm": True}))["reason"], "beta_changed")
        with patch.object(self.wiz, "_installation_busy", return_value=True):
            form = await self.wiz.async_step_reconfigure({"route": "install_beta"})
        self.assertEqual(form["step_id"], "install_beta")
        self.assertTrue(form["description_placeholders"]["release_url"].endswith("/2027.1.0b1"))
        key, = form["data_schema"].schema
        self.assertIs(key.default() if callable(key.default) else key.default, False)
        self.assertEqual((await step({"confirm": False}))["reason"], "beta_cancelled")
        self.assertEqual((await step({"confirm": True}))["reason"], "beta_changed")
        await step()
        manager.beta_offer["tag_name"] = "2027.1.0b2"
        self.assertEqual((await step({"confirm": True}))["reason"], "beta_changed")
        await step()
        entry.runtime_data["release_updater"] = types.SimpleNamespace(beta_offer=manager.beta_offer)
        self.assertEqual((await step({"confirm": True}))["reason"], "beta_changed")
        entry.runtime_data["release_updater"] = manager
        manager.install_beta.assert_not_awaited()
        await step()
        self.assertEqual((await step({"confirm": True}))["reason"], "beta_started")
        manager.install_beta.assert_awaited_once_with("2027.1.0b2")
        self.assertEqual((await step({"confirm": True}))["reason"], "beta_changed")
        manager.install_beta.return_value = False
        await step()
        self.assertEqual((await step({"confirm": True}))["reason"], "beta_failed")
        for missing in (None, {}, {"tag_name": "2027.1.0"}, {"tag_name": "other"}):
            manager.beta_offer = missing
            self.assertEqual((await step())["reason"], "beta_unavailable")
        self.hass.services.async_call.assert_not_awaited()

    async def test_peak_floor_default_edit_validation_and_monitor_only(self):
        self.wiz.edits["installation_profile"] = "fixed_8"
        key = "reserve_peak_floor_pct"
        form = await self.wiz.async_step_planner()
        field = next(k for k in form["data_schema"].schema if str(k) == key)
        self.assertEqual(field.description["suggested_value"], 20)
        existing = types.SimpleNamespace(data={"reserve": {"minimum_pct": 17, "enabled": True}})
        with patch.object(self.wiz, "_editing", return_value=existing):
            invalid = await self.wiz.async_step_planner({key: 19.5})
            self.assertEqual(invalid["errors"], {key: "invalid_peak_floor"})
            result = await self.wiz.async_step_planner({key: 25})
            self.assertEqual(result["step_id"], "power")
            self.assertEqual(self.wiz.reserve_config["peak_floor_pct"], 25)
            self.assertEqual(self.wiz.reserve_config["minimum_pct"], 17)
            self.assertTrue(self.wiz.reserve_config["enabled"])
            existing.data["reserve"] = self.wiz.reserve_config
            await self.wiz.async_step_planner({"reserve_minimum_pct": 18})
            self.assertEqual(self.wiz.reserve_config["peak_floor_pct"], 25)
        self.wiz.planning_only = True
        monitor = await self.wiz.async_step_planner()
        self.assertNotIn(key, monitor["data_schema"].schema)
        self.hass.services.async_call.assert_not_awaited()

    def _ev_inputs(self):
        from datetime import UTC, datetime
        now = datetime.now(UTC)
        data = {"session": "binary_sensor.car_session", "power": "sensor.car_l3",
                "max_a": 16.0, "margin_a": 3.0, "confirm": True}
        samples = {
            data["session"]: types.SimpleNamespace(state="on", attributes={}, last_reported=now),
            data["power"]: types.SimpleNamespace(state="3.62", attributes={"unit_of_measurement": "kW"},
                                                  last_reported=now),
        }
        self.hass.states.get.side_effect = samples.get
        return data, samples

    async def test_ev_default_off_and_activation_requires_review(self):
        await self.wiz.async_step_user()
        self.wiz.edits["installation_profile"] = "fixed_8"
        form = await self.wiz.async_step_power()
        default = next(k.default for k in form["data_schema"].schema if str(k) == "ev_enabled")
        self.assertIs(default() if callable(default) else default, False)
        self.assertEqual((await self.wiz.async_step_power({}))["step_id"], "review")
        self.assertIsNone(self.wiz.ev_config)
        self.wiz.review = None
        step = await self.wiz.async_step_power({"ev_enabled": True})
        self.assertEqual(step["step_id"], "ev_priority")
        params, samples = self._ev_inputs()
        form = await self.wiz.async_step_ev_priority({**params, "confirm": False})
        self.assertIn("confirm", form["errors"])
        self.assertIsNone(self.wiz.ev_config)
        form = await self.wiz.async_step_ev_priority(params)
        self.assertEqual(form["step_id"], "review")
        self.assertIn("Laadpaalvoorrang", form["description_placeholders"]["selections"])
        samples[params["session"]].state = "unknown"
        rejected = await self.wiz.async_step_review({"save": True})
        self.assertEqual(rejected["step_id"], "ev_priority")
        self.assertIn("session", rejected["errors"])
        samples[params["session"]].state = "on"
        await self.wiz.async_step_ev_priority(params)
        result = await self.wiz.async_step_review({"save": True})
        cfg = result["data"]["ev_priority"]
        self.assertEqual(cfg, {"session": params["session"], "power": params["power"],
                               "enabled": True, "max_a": 16, "margin_a": 3})
        self.assertIs(type(cfg["max_a"]), int)
        self.assertNotIn("ev_priority", self.wiz.edits)
        self.hass.services.async_call.assert_not_awaited()

    async def test_ev_sources_and_phase_current_are_validated(self):
        from datetime import timedelta
        profile = "fixed_16@L3-16"
        self.wiz.edits["installation_profile"] = profile
        self.wiz.edits["meters"] = {"grid": {"entity": "sensor.grid"}, "battery": {"entity": "sensor.battery"}}
        params, samples = self._ev_inputs()
        p, s = samples[params["power"]], samples[params["session"]]
        samples["sensor.grid"] = samples["sensor.battery"] = samples["sensor.other_channel"] = p
        devices = {eid: types.SimpleNamespace(platform="homewizard", device_id="p1")
                   for eid in ("sensor.grid", "sensor.other_channel")}
        self.hass.registry.async_get.side_effect = devices.get
        for key, value in (("session", None), ("session", "sensor.grid"), ("power", None),
                           ("power", "sensor.grid"), ("power", "sensor.other_channel"),
                           ("power", "sensor.battery"), ("max_a", 0), ("max_a", True),
                           ("max_a", 64), ("max_a", float("nan")), ("max_a", 15.5),
                           ("margin_a", -1), ("margin_a", 16), ("margin_a", 0.1)):
            with self.subTest(key=key, value=value):
                form = await self.wiz.async_step_ev_priority({**params, key: value})
                self.assertIn(key, form["errors"])
                self.assertEqual(form["description_placeholders"]["phase"], "L3")
        for unit, value in (("kW", "11"), ("kWh", "2"), ("W", "-1"), ("W", "nan"), ("W", "unavailable")):
            p.attributes["unit_of_measurement"], p.state = unit, value
            self.assertIn("power", self.wiz._ev_errors(params, profile))
        p.state = "3680"
        self.assertEqual(self.wiz._ev_errors(params, profile), {})
        s.state = "off"
        self.assertEqual(self.wiz._ev_errors(params, profile), {"session": "ev_mismatch"})
        p.state = "0"
        self.assertEqual(self.wiz._ev_errors(params, profile), {})
        p.attributes["restored"] = True
        self.assertIn("power", self.wiz._ev_errors(params, profile))
        p.attributes.clear()
        p.attributes["unit_of_measurement"] = "W"
        p.last_reported -= timedelta(seconds=61)
        s.last_reported += timedelta(seconds=30)
        self.assertEqual(set(self.wiz._ev_errors(params, profile)), {"power", "session"})
        self.hass.services.async_call.assert_not_awaited()

    async def test_ev_shortcut_preserves_settings_and_checks_control_on_submit(self):
        self.flow.apply_settings(self.root, {"installation_profile": "fixed_8"})
        entry = types.SimpleNamespace(data={"installation_mode": "guided", "reserve": {"minimum_pct": 15}})
        self.wiz.context["source"] = "reconfigure"
        self.wiz._get_reconfigure_entry = Mock(return_value=entry)
        self.wiz.async_update_reload_and_abort = Mock()
        menu = await self.wiz.async_step_reconfigure()
        self.assertIn("ev_priority", menu["data_schema"].schema["route"].config["options"])
        form = await self.wiz.async_step_reconfigure({"route": "ev_priority"})
        self.assertEqual(form["step_id"], "ev_priority")
        params, samples = self._ev_inputs()
        with patch.object(self.wiz, "_driver_busy", return_value=True):
            form = await self.wiz.async_step_ev_priority({**params, "enabled": True})
            self.assertEqual(form["errors"]["base"], "busy")
            self.wiz.async_update_reload_and_abort.assert_not_called()
        await self.wiz.async_step_ev_priority({**params, "enabled": True})
        saved = self.wiz.async_update_reload_and_abort.call_args.kwargs["data"]
        self.assertTrue(saved["ev_priority"]["enabled"])
        self.assertEqual(saved["reserve"], entry.data["reserve"])
        entry.data = saved
        samples.clear()
        await self.wiz.async_step_ev_priority({"enabled": False})
        disabled = self.wiz.async_update_reload_and_abort.call_args.kwargs["data"]["ev_priority"]
        self.assertEqual(disabled, {**saved["ev_priority"], "enabled": False})
        self.wiz.edits["installation_profile"] = "fixed_8@L2-25"
        form = await self.wiz.async_step_power({})
        self.assertEqual(form["step_id"], "ev_priority")
        power = next(k for k in form["data_schema"].schema if str(k) == "power")
        self.assertFalse(power.description)
        rejected = await self.wiz.async_step_ev_priority({k: v for k, v in params.items() if k != "power"})
        self.assertIn("power", rejected["errors"])
        self.assertEqual(rejected["description_placeholders"]["phase"], "L2")
        self.assertTrue(entry.data["ev_priority"]["enabled"])
        with patch.object(self.wiz, "async_step_review", new=AsyncMock()):
            await self.wiz.async_step_power({"ev_enabled": False})
            self.assertEqual(self.wiz.ev_config, {"enabled": False})
        self.wiz.edits["installation_profile"] = "monitor_only"
        self.assertEqual((await self.wiz.async_step_ev_priority())["reason"], "ev_profile")
        self.hass.services.async_call.assert_not_awaited()

    async def test_planning_alongside_an_external_controller(self):
        await self.wiz.async_step_user()
        with patch.object(self.wiz, "_driver_busy", return_value=True):
            step = await self.wiz.async_step_user({"show_beta_releases": "no", "route": "shadow"})
            self.assertEqual(step["step_id"], "monitor_meters")
            self.assertNotIn("confirmed", step["data_schema"].schema)
            self.assertNotIn("installation_profile", self.wiz.edits)
            self.assertTrue(self.wiz.edits["planning_only"])
            self.wiz.edits["planner"] = {"model": {"capacity_wh": 6000}}
            step = await self.wiz.async_step_power()
            self.assertEqual(step["step_id"], "review")
            self.assertEqual(self.wiz.review["changed"], ["planner/config.json"])
            self.hass.services.async_call.assert_not_awaited()

    async def test_observations_configure_without_physical_commands(self):
        step = await self.wiz.async_step_user({"show_beta_releases": "no", "route": "observations"})
        self.assertEqual(step["step_id"], "observations")
        chosen = {"battery": "sensor.selected_battery", "soh": "sensor.health", "limit_a": 11,
                  "charge_w": 800, "discharge_w": 800, "low_pct": 35, "high_pct": 70,
                  "reverse_grid": False, "reverse_battery": True, "reverse_plan": False, "max_age_s": 12}
        self.assertIn("high_pct", (await self.wiz.async_step_observations(chosen))["errors"])
        chosen["high_pct"] = 25
        self.hass.registry.async_get.return_value = types.SimpleNamespace(platform="vitapower_setup")
        self.assertIn("soh", (await self.wiz.async_step_observations(chosen))["errors"])
        self.hass.registry.async_get.return_value = None
        result = await self.wiz.async_step_observations(chosen)
        self.assertEqual(result["data"], {"observations": chosen,
                                          "auto_update_enabled": True, "show_beta_releases": False})
        self.hass.services.async_call.assert_not_awaited()

    async def test_emhass_progress_and_consent(self):
        self.hass.config.components = {"hassio"}
        self.hass.async_create_task = asyncio.create_task
        ready = asyncio.Event()

        async def install(hass, *, confirmed):
            self.assertIs(hass, self.hass)
            self.assertIs(confirmed, True)
            await ready.wait()
            return "installed"

        with patch.object(self.flow, "async_emhass_status", AsyncMock(return_value="repository_missing")) as status, \
                patch.object(self.flow, "async_install_emhass", AsyncMock(side_effect=install)) as installer:
            await self.wiz.async_step_user()
            self.assertEqual((await self.wiz.async_step_user({"show_beta_releases": "no", "route": "status"}))["type"], "create_entry")
            self.wiz.install_mode = "guided"
            self.wiz.install_result = {"driver_backup": "backup-one"}
            select = await self.wiz.async_step_installed({"next": "emhass"})
            self.assertEqual(select["step_id"], "emhass_source")
            status.assert_not_awaited()
            self.assertEqual((await self.wiz.async_step_emhass_source({"route": "inspect"}))["step_id"], "emhass_confirm")
            refused = await self.wiz.async_step_emhass_confirm({"confirm": False})
            self.assertEqual(refused["errors"]["base"], "install_confirm")
            installer.assert_not_awaited()
            progress = await self.wiz.async_step_emhass_confirm({"confirm": True})
            self.assertEqual(progress["step_id"], "emhass_install")
            same = await self.wiz.async_step_emhass_confirm({"confirm": True})
            self.assertIs(progress["progress_task"], same["progress_task"])
            self.assertIs((await self.wiz.async_step_emhass_install())["progress_task"], progress["progress_task"])
            ready.set()
            await progress["progress_task"]
            self.assertEqual((await self.wiz.async_step_emhass_install())["step_id"], "emhass_result")
            result = await self.wiz.async_step_emhass_result()
            self.assertEqual(result["description_placeholders"]["app"], "/hassio/addon/5b918bf2_emhass/info")
            self.assertEqual((await self.wiz.async_step_emhass_result({"route": "continue"}))["step_id"], "installed")
            entry = await self.wiz.async_step_installed({"next": "finish"})
            self.assertEqual(entry["data"]["driver_backup"], "backup-one")
            self.assertEqual(entry["data"]["installation_mode"], "guided")
            installer.assert_awaited_once_with(self.hass, confirmed=True)
            self.hass.services.async_call.assert_not_awaited()

    async def test_emhass_retries_reinspect_and_keep_the_planner_context(self):
        self.hass.config.components = {"hassio"}
        self.hass.async_create_task = asyncio.create_task
        with patch.object(self.flow, "async_emhass_status", AsyncMock(side_effect=[
            "unsupported", "available", "alternative"])) as status, patch.object(
                self.flow, "async_install_emhass", AsyncMock(return_value="unavailable")) as install:
            self.wiz.edits = {"installation_profile": "fixed_8"}
            self.assertEqual((await self.wiz.async_step_planner())["step_id"], "emhass_source")
            retry = await self.wiz.async_step_emhass_source({"route": "inspect"})
            self.assertEqual(retry["errors"]["base"], "emhass_unsupported")
            confirm = await self.wiz.async_step_emhass_retry({"route": "retry"})
            self.assertEqual(confirm["step_id"], "emhass_confirm")
            install.assert_not_awaited()
            result = await self.wiz.async_step_emhass_confirm({"confirm": True})
            await result["progress_task"]
            await self.wiz.async_step_emhass_install()
            self.assertEqual((await self.wiz.async_step_emhass_result())["errors"]["base"], "emhass_unavailable")
            already = await self.wiz.async_step_emhass_retry({"route": "retry"})
            self.assertEqual(already["description_placeholders"]["app"], "/hassio/dashboard")
            self.assertEqual((await self.wiz.async_step_emhass_result({"route": "continue"}))["step_id"], "planner")
            self.assertEqual(self.wiz.edits["installation_profile"], "fixed_8")
            self.assertEqual(status.await_count, 3)
            self.assertEqual(install.await_count, 1)

    async def test_external_emhass_skips_supervisor_and_preserves_existing_setup(self):
        with patch.object(self.flow, "async_emhass_status", AsyncMock()) as status, \
                patch.object(self.flow, "async_install_emhass", AsyncMock()) as install:
            self.assertEqual((await self.wiz.async_step_planner())["step_id"], "planner")
            self.hass.config.components = {"hassio"}
            self.wiz.install_mode = "guided"
            self.wiz.context["source"] = "reconfigure"
            self.wiz._get_reconfigure_entry = Mock(return_value=types.SimpleNamespace(data={
                "driver_backup": "keep", "supplier": "Tibber (EUR)"}))
            self.wiz.async_update_reload_and_abort = Mock()
            await self.wiz.async_step_installed({"next": "emhass"})
            self.assertEqual((await self.wiz.async_step_emhass_source({"route": "existing"}))["step_id"], "installed")
            await self.wiz.async_step_installed({"next": "finish"})
            saved = self.wiz.async_update_reload_and_abort.call_args.kwargs["data"]
            self.assertEqual(saved["driver_backup"], "keep")
            self.assertEqual(saved["supplier"], "Tibber (EUR)")
            self.assertEqual(saved["installation_mode"], "guided")
            self.assertEqual((await self.wiz.async_step_planner())["step_id"], "emhass_source")
            self.assertEqual((await self.wiz.async_step_emhass_source({"route": "existing"}))["step_id"], "planner")
            install.assert_not_awaited()
            status.assert_not_awaited()


    async def test_existing_package_shows_checks_and_status_only_entry(self):
        page = await self.wiz.async_step_user()
        self.assertEqual(page["step_id"], "user")
        text = page["description_placeholders"]["checks"].lower()
        for expected in ("emhass", "p1", "modbus"):
            self.assertIn(expected, text)
        result = await self.wiz.async_step_user({"show_beta_releases": "no", "route": "status"})
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(result["data"], {"auto_update_enabled": True, "show_beta_releases": False})
        self.hass.services.async_call.assert_not_awaited()
        self.assertFalse((self.root / "planner/config.json").exists())

    async def test_missing_release_can_still_add_status_without_writes(self):
        (self.root / "vitapower/leveranciers.yaml").unlink()
        await self.wiz.async_step_user()
        page = await self.wiz.async_step_user({"show_beta_releases": "no", "route": "guided"})
        self.assertEqual(page["step_id"], "install")
        self.assertFalse((self.root / "vitapower/leveranciers.yaml").exists())
        result = await self.wiz.async_step_user({"show_beta_releases": "no", "route": "status"})
        self.assertEqual(result["type"], "create_entry")
        self.hass.services.async_call.assert_not_awaited()

    async def _fresh_marketplace(self, route):
        shutil.rmtree(self.root / "vitapower")
        shutil.rmtree(self.root / "planner")
        (self.root / "configuration.yaml").write_text("default_config:\n", encoding="utf-8")
        await self.wiz.async_step_user()
        return await self.wiz.async_step_user({"show_beta_releases": "no", "route": route})

    async def test_reader_places_only_dashboard_and_driver_and_pairs_once(self):
        form = await self._fresh_marketplace("read_only")
        self.assertEqual(form["step_id"], "read_only")
        self.assertEqual(set(form["data_schema"].schema), {"host", "confirm"})
        driver = self.root / "custom_components" / self.flow.DRIVER
        self.assertFalse(driver.exists())
        for address in ("127.0.0.1", "https://u:secret@host", "8.8.8.8", "10.0.0.5:502", ""):
            invalid = await self.wiz.async_step_read_only({"host": address, "confirm": True})
            self.assertEqual(invalid["errors"]["host"], "read_only_address")
            self.assertNotIn("secret", repr(invalid))
        host = "10.10.10.20"
        invalid = await self.wiz.async_step_read_only({"host": host, "confirm": False})
        self.assertIn("confirm", invalid["errors"])
        self.assertFalse(driver.exists())
        self.assertFalse((self.root / "vitapower-monitor.yaml").exists())
        result = await self.wiz.async_step_read_only({"host": host, "confirm": True})
        self.assertEqual(result["type"], "create_entry", result)
        self.assertTrue(result["data"]["read_only"])
        self.assertEqual(result["data"]["installation_mode"], "monitor")
        self.assertTrue((driver / "manifest.json").is_file())
        self.assertTrue((self.root / "vitapower-monitor.yaml").exists())
        for directory in ("planner", "packages", "vitapower", "www"):
            self.assertFalse((self.root / directory).exists())
        self.assertNotIn("packages:", (self.root / "configuration.yaml").read_text())
        entry = types.SimpleNamespace(data=result["data"])
        entries = self.hass.config_entries
        entries.async_update_entry.side_effect = lambda old, *, data: setattr(old, "data", data)
        entries.flow.async_init = AsyncMock(return_value={"type": "create_entry"})
        await self.package._async_pair_reader(self.hass, entry)
        await self.package._async_pair_reader(self.hass, entry)
        entries.flow.async_init.assert_awaited_once_with(
            self.flow.DRIVER, context={"source": "import"},
            data={"host": host, "port": 502, "unit_id": 85, "read_only": True})
        self.assertNotIn("read_only_pending", entry.data)
        self.assertIsNone(entry.data["read_only_error"])
        self.hass.services.async_call.assert_not_awaited()

    async def test_reader_respects_existing_entries_including_disabled_ones(self):
        await self._fresh_marketplace("read_only")
        self.hass.config_entries.async_entries.return_value = [types.SimpleNamespace(disabled_by="user")]
        result = await self.wiz.async_step_read_only({"host": "10.10.10.10", "confirm": True})
        self.assertEqual(result["reason"], "read_only_existing")
        self.assertFalse((self.root / "vitapower-monitor.yaml").exists())
        self.assertFalse((self.root / "custom_components").exists())

    async def test_reader_declines_changed_or_unrecognised_driver(self):
        await self._fresh_marketplace("read_only")
        driver = self.root / "custom_components" / self.flow.DRIVER
        driver.mkdir(parents=True)
        (driver / "custom.py").write_bytes(b"preserve")
        result = await self.wiz.async_step_read_only({"host": "10.10.10.10", "confirm": True})
        self.assertEqual(result["reason"], "read_only_conflict")
        self.assertEqual((driver / "custom.py").read_bytes(), b"preserve")
        self.assertFalse((self.root / "vitapower-monitor.yaml").exists())
        self.assertEqual((self.root / "configuration.yaml").read_bytes().splitlines(), [b"default_config:"])

    async def test_reader_failure_is_actionable_and_never_downgrades_existing_control(self):
        await self._fresh_marketplace("read_only")
        result = await self.wiz.async_step_read_only({"host": "10.10.10.20", "confirm": True})
        entry = types.SimpleNamespace(data=result["data"])
        entries = self.hass.config_entries
        entries.async_update_entry.side_effect = lambda old, *, data: setattr(old, "data", data)
        entries.flow.async_init = AsyncMock(return_value={"type": "abort", "reason": "cannot_connect"})
        await self.package._async_pair_reader(self.hass, entry)
        report = self.flow.check_installation(self.hass, installation_mode="monitor", reader=entry.data)
        self.assertIn("Opnieuw configureren", report["next_step"])
        self.assertNotIn("10.10.10.20", repr(report))
        self.assertNotIn("read_only_pending", entry.data)
        entry.data["read_only_pending"] = "10.10.10.20"
        entries.async_entries.return_value = [types.SimpleNamespace(data={}, state=types.SimpleNamespace(value="loaded"))]
        await self.package._async_pair_reader(self.hass, entry)
        entries.flow.async_init.assert_awaited_once()
        self.assertEqual(entry.data["read_only_error"], "already_configured")
        report = self.flow.check_installation(self.hass, installation_mode="monitor", reader=entry.data)
        self.assertEqual(report["checks"][0]["status"], "wachten")
        self.assertIsNone(report["confirmed_profile"])
        self.hass.services.async_call.assert_not_awaited()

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

    async def test_confirmed_full_install_gets_official_card_once(self):
        form = await self._fresh_marketplace("guided")
        self.assertIn("Statistics Graph", form["description_placeholders"]["scope"])
        self.hass.config.components = {"marketplace"}
        self.hass.data = {}
        repo = types.SimpleNamespace(data=types.SimpleNamespace(
            full_name="cataseven/Statistics-Graph-Chart-Card", installed=False), can_install=True)

        async def complete_install():
            repo.data.installed = True

        repo.async_install_repository = AsyncMock(side_effect=complete_install)
        manager = types.SimpleNamespace(repositories=types.SimpleNamespace(get_by_id=Mock(return_value=repo)),
                                        warning_acceptances={})
        self.hass.config_entries.async_entries.return_value = [types.SimpleNamespace(runtime_data=manager)]
        dispatch = Mock()
        modules = {
            "homeassistant.components.marketplace.const": types.SimpleNamespace(SIGNAL_REPOSITORY_INSTALLED="installed"),
            "homeassistant.components.marketplace.exceptions": types.SimpleNamespace(MarketplaceError=RuntimeError),
            "homeassistant.helpers.dispatcher": types.SimpleNamespace(async_dispatcher_send=dispatch),
        }
        with patch.dict(sys.modules, modules):
            self.assertFalse(await self.flow.async_prepare_statistics(self.hass))
            repo.async_install_repository.assert_not_awaited()
            manager.warning_acceptances = {"owner": True}
            step = await self.wiz.async_step_install({"confirm": True})
            self.assertEqual(step["step_id"], "installed")
            self.assertTrue(await self.flow.async_prepare_statistics(self.hass))
            repo.async_install_repository.assert_awaited_once()
            dispatch.assert_called_once_with(self.hass, "installed", repo)
            manager.repositories.get_by_id.assert_called_with("1034932856")

    async def test_graph_dependency_preserves_existing_and_handles_missing_catalog(self):
        self.hass.config.components = {"marketplace"}
        self.hass.data = {}
        repo = types.SimpleNamespace(data=types.SimpleNamespace(
            full_name="cataseven/Statistics-Graph-Chart-Card", installed=True), can_install=False,
            async_install_repository=AsyncMock())
        lookup = Mock(return_value=repo)
        manager = types.SimpleNamespace(repositories=types.SimpleNamespace(get_by_id=lookup), warning_acceptances={})
        self.hass.config_entries.async_entries.return_value = [types.SimpleNamespace(runtime_data=manager)]
        modules = {
            "homeassistant.components.marketplace.const": types.SimpleNamespace(SIGNAL_REPOSITORY_INSTALLED="installed"),
            "homeassistant.components.marketplace.exceptions": types.SimpleNamespace(MarketplaceError=RuntimeError),
            "homeassistant.helpers.dispatcher": types.SimpleNamespace(async_dispatcher_send=Mock()),
        }
        with patch.dict(sys.modules, modules):
            self.assertTrue(await self.flow.async_prepare_statistics(self.hass))
            repo.async_install_repository.assert_not_awaited()
            lookup.return_value = None
            self.assertFalse(await self.flow.async_prepare_statistics(self.hass))
            lookup.return_value = repo
            repo.data.full_name = "another/card"
            self.assertFalse(await self.flow.async_prepare_statistics(self.hass))
            repo.async_install_repository.assert_not_awaited()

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
        # The payload may be placed first. A driver can only be installed after the site is confirmed.
        self.assertEqual((await self.wiz.async_step_installed({"next": "driver"}))["step_id"], "installed")
        self.flow.apply_settings(self.root, {"installation_profile": "fixed_8"})
        self.wiz.before = self.flow.read_settings(self.root)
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
        self.assertEqual((driver / "limits.py").read_bytes(),
                         (ROOT / "driver_nl" / self.flow.DRIVER / "limits.py").read_bytes())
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
        form = await self.wiz.async_step_user({"show_beta_releases": "no", "route": "guided"})
        self.assertEqual(form["step_id"], "installation_profile")
        meters = await self.wiz.async_step_installation_profile({
            "phases": "1", "inverters": "1", "modules": "0", "connection": "fixed"})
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
                page = await self.wiz.async_step_user({"show_beta_releases": "no", "route": "guided"})
                self.assertEqual(page["errors"]["base"], "busy")
                self.hass.services.async_call.assert_not_awaited()

    async def _to_review(self):
        await self.wiz.async_step_user()
        await self.wiz.async_step_user({"show_beta_releases": "no", "route": "guided"})
        await self.wiz.async_step_installation_profile({
            "phases": "1", "inverters": "1", "modules": "1", "connection": "fixed"})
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

    async def test_optional_planner_choices_and_contract_components(self):
        self.wiz.before = {"planner": {"load": {"history_method": "previous_three_days"}}}
        self.hass.states.get.side_effect = lambda entity: (types.SimpleNamespace(
            state="450", attributes={"unit_of_measurement": "W"}) if entity == "sensor.house_load" else None)
        page = await self.wiz.async_step_planner({
            "load_mode": "history", "export_mode": "components", "soc_min": 13, "soc_max": 96,
            "charge_efficiency": 0.9, "discharge_efficiency": 0.91,
            "additional_load_entities": ["sensor.dishwasher_plan"]})
        self.assertEqual(page["step_id"], "forecasts")
        page = await self.wiz.async_step_forecasts({"load_entity": "sensor.house_load"})
        self.assertEqual(page["step_id"], "export")
        self.assertIn("annual_additions", page["data_schema"].schema)
        component = {"entity": "sensor.feed_in", "attribute": "forecast", "start_field": "from",
                     "end_field": "until", "price_field": "net.amount", "scale_to_eur_kwh": 0.001,
                     "daylight_positive_fraction": 0.05, "annual_additions": "2030=0,03"}
        invalid = await self.wiz.async_step_export({**component, "annual_additions": "2030=nan"})
        self.assertIn("annual_additions", invalid["errors"])
        self.assertEqual((await self.wiz.async_step_export(component))["step_id"], "power")
        cfg = self.wiz.edits["planner"]
        self.assertEqual(cfg["model"], {"soc_min": 13, "soc_max": 96, "charge_efficiency": 0.9,
                                        "discharge_efficiency": 0.91})
        self.assertEqual(cfg["load"]["history_method"], "previous_three_days")
        self.assertEqual(cfg["additional_load_entities"], ["sensor.dishwasher_plan"])
        self.assertEqual(cfg["export_price"]["add_eur_kwh_by_year"], {"2030": 0.03})
        self.assertEqual(cfg["export_price"]["price_field"], "net.amount")
        self.assertNotIn("annual_additions", cfg["export_price"])
        self.hass.services.async_call.assert_not_awaited()

    async def test_unchanged_rate_and_partial_soc_edit(self):
        self.wiz.before = {"planner": {"model": {"soc_min": 12, "soc_max": 90},
                                       "export_price": {"mode": "slots", "entity": "sensor.feed_in"}}}
        errors = (await self.wiz.async_step_planner({"soc_max": 11}))["errors"]
        self.assertEqual(errors["soc_max"], "invalid_soc_bounds")
        self.assertEqual((await self.wiz.async_step_planner({"soc_max": 95}))["step_id"], "power")
        self.assertEqual(self.wiz.edits["planner"], {"model": {"soc_max": 95}})
        for mode, settings in (("fixed", {"eur_kwh": -0.02}), ("slots", {"entity": "sensor.feed_in"})):
            self.assertEqual((await self.wiz.async_step_planner({"export_mode": mode}))["step_id"], "export")
            self.assertEqual((await self.wiz.async_step_export(settings))["step_id"], "power")
            self.assertEqual(self.wiz.edits["planner"]["export_price"], {"mode": mode, **settings})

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
        self.assertEqual(cfg["model"]["installation_profile"], "fixed_8")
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

    async def test_unsupported_or_unknown_topology_offers_review_to_disable_control(self):
        await self.wiz.async_step_user()
        supported = {"phases": "1", "inverters": "1", "modules": "0", "connection": "plug", "plug_checked": True}
        for update in ({"phases": "2"}, {"phases": "3"}, {"phases": "unknown"},
                       {"inverters": "multiple"}, {"modules": "unknown"},
                       {"connection": "unknown"}, {"plug_checked": False}):
            with self.subTest(update=update):
                review = await self.wiz.async_step_installation_profile({**supported, **update})
                self.assertEqual(review["step_id"], "review")
                self.assertIn("0 W", review["description_placeholders"]["selections"])
                self.assertEqual(self.wiz.edits["installation_profile"], "monitor_only")
        self.assertFalse((self.root / "planner/config.json").exists())
        await self.wiz.async_step_review({"save": True})
        self.wiz.before = self.flow.read_settings(self.root)
        self.assertEqual(self.wiz._stored_profile(), "monitor_only")
        with patch.object(self.flow, "install_guarded_driver") as install:
            self.assertEqual((await self.wiz.async_step_driver({"confirm": True}))["errors"]["base"], "profile_required")
            install.assert_not_called()
        self.hass.services.async_call.assert_not_awaited()

    async def test_solcast_forecasts_require_enabled_detail_sensors(self):
        await self.wiz.async_step_user()
        self.wiz.edits["planner"] = {}
        self.wiz.load_mode = "keep"
        self.wiz.pv_mode = "solcast"
        self.wiz.export_mode = "keep"
        state = types.SimpleNamespace(attributes={})
        self.hass.states.get.return_value = state
        sources = {"solcast_entities": ["sensor.forecast_today"]}
        form = await self.wiz.async_step_forecasts(sources)
        self.assertEqual(form["errors"], {"solcast_entities": "solcast_details"})
        state.attributes["detailedForecast"] = [{"pv_estimate": 0.5}]
        with patch.object(self.wiz, "async_step_export", new=AsyncMock(return_value={})) as step:
            await self.wiz.async_step_forecasts(sources)
            step.assert_awaited_once()
        self.assertEqual(self.wiz.edits["planner"]["pv"], {"mode": "solcast", "entities": sources["solcast_entities"]})

    async def test_three_phase_requires_original_phase_channels_from_one_p1(self):
        from types import SimpleNamespace as Row
        from unittest.mock import Mock
        phase_module = self.package.phase_meter
        entities = {}
        meter = {}
        for key, channel in (("grid", "power_l2_w"), ("current", "current_l2_a"), ("voltage", "voltage_l2_v")):
            eid = "sensor.renamed_" + key
            entities[eid] = Row(disabled_by=None, platform="homewizard", config_entry_id="entry", device_id="p1",
                                unique_id="123_active_" + channel)
            meter[key] = {"entity": eid, "polarity": 1}
        with patch.object(phase_module.er, "async_get", return_value=Mock(async_get=entities.get)), patch.object(
                phase_module.dr, "async_get", return_value=Mock(async_get=lambda _: Row(model_id="HWE-P1", config_entries={"entry"}))):
            self.assertEqual(self.wiz._phase_conflict("fixed_8@L2-35", meter), None)
            self.assertTrue(self.wiz._phase_conflict("fixed_8@L1-35", meter))
            grid = entities[meter["grid"]["entity"]]
            for field, bad in (("unique_id","123_active_power_w"), ("device_id","other"), ("platform","template")):
                old = getattr(grid, field)
                setattr(grid, field, bad)
                self.assertTrue(self.wiz._phase_conflict("fixed_8@L2-35", meter))
                setattr(grid, field, old)
            meter["grid"]["polarity"] = -1
            self.assertTrue(self.wiz._phase_conflict("fixed_8@L2-35", meter))
        form = await self.wiz.async_step_installation_profile({
            "phases": "3", "inverters": "1", "modules": "1", "connection": "fixed",
            "battery_phase": "L2", "fuse_rating": "35"})
        self.assertEqual(form["step_id"], "meters")
        self.assertEqual(self.wiz.edits["installation_profile"], "fixed_8@L2-35")

    def _native_p1_channels(self, owners=("p1",)):
        from datetime import UTC, datetime
        phase = self.package.phase_meter
        entries, values, devices = {}, {}, {}
        for owner in owners:
            entry_id = "entry_" + owner
            devices[owner] = types.SimpleNamespace(model_id="HWE-P1", config_entries={entry_id})
            for key, channel, unit, value in (("grid", "power_l1_w", "W", "715"),
                    ("current", "current_l1_a", "A", "3.109"),
                    ("voltage", "voltage_l1_v", "V", "230"),
                    ("total", "power_w", "W", "1179")):
                eid = "sensor.renamed_" + owner + "_" + key
                entries[eid] = types.SimpleNamespace(entity_id=eid, domain="sensor", platform="homewizard",
                    disabled_by=None, config_entry_id=entry_id, device_id=owner, unique_id=owner + "_active_" + channel)
                values[eid] = types.SimpleNamespace(state=value, attributes={"unit_of_measurement":unit},
                    last_reported=datetime.now(UTC))
        self.hass.registry.entities = entries
        self.hass.registry.async_get.side_effect = entries.get
        self.hass.states.get.side_effect = values.get
        self.enterContext(patch.object(phase.dr, "async_get", return_value=Mock(async_get=devices.get)))
        self.wiz.edits["installation_profile"] = "fixed_8"
        return entries, values, devices

    async def test_one_phase_wizard_suggests_one_native_l1_set_even_when_renamed(self):
        entries, values, _ = self._native_p1_channels()
        before = dict(self.wiz.before)
        page = await self.wiz.async_step_meters()
        suggested = {str(k): k.description.get("suggested_value")
                     for k in page["data_schema"].schema if str(k) in ("grid","current","voltage")}
        self.assertEqual(suggested, {key: "sensor.renamed_p1_" + key for key in ("grid","current","voltage")})
        self.assertEqual(self.wiz.before, before)
        self.hass.services.async_call.assert_not_awaited()
        self.assertFalse((self.root / "vitapower/meters.yaml").read_text().count("renamed_p1"))

    async def test_phase_suggestions_do_not_join_meters_or_guess_between_them(self):
        entries, values, _ = self._native_p1_channels(("p1", "p2"))
        self.assertIsNone(self.wiz._meter_suggestion("grid"))
        # Partial selections anchor all new suggestions to that same complete P1.
        self.wiz.before["meters"] = {"current":{"entity":"sensor.renamed_p2_current","polarity":1}}
        self.assertEqual(self.wiz._meter_suggestion("grid"), "sensor.renamed_p2_grid")
        self.assertEqual(self.wiz._meter_suggestion("voltage"), "sensor.renamed_p2_voltage")
        self.wiz.before = {}
        del values["sensor.renamed_p1_current"]
        del values["sensor.renamed_p2_voltage"]
        self.assertIsNone(self.wiz._meter_suggestion("grid"))

    async def test_phase_suggestions_reject_stale_disabled_duplicate_and_wrong_device(self):
        from datetime import timedelta
        entries, values, devices = self._native_p1_channels()
        phase = self.package.phase_meter
        current = entries["sensor.renamed_p1_current"]
        stamp = values[current.entity_id].last_reported
        values[current.entity_id].last_reported -= timedelta(seconds=30)
        self.assertEqual(phase.phase_choices(self.hass,"l1"), [])
        values[current.entity_id].last_reported = stamp
        current.disabled_by = "user"
        self.assertEqual(phase.phase_choices(self.hass,"l1"), [])
        current.disabled_by = None
        devices["p1"].model_id = "HWE-KWH1"
        self.assertEqual(phase.phase_choices(self.hass,"l1"), [])
        devices["p1"].model_id = "HWE-P1"
        duplicate = types.SimpleNamespace(**{**vars(current),"entity_id":"sensor.duplicate_current"})
        entries[duplicate.entity_id] = duplicate
        values[duplicate.entity_id] = values[current.entity_id]
        self.assertEqual(phase.phase_choices(self.hass,"l1"), [])

    async def test_live_secondary_phase_does_not_get_single_phase_suggestions(self):
        entries, values, _ = self._native_p1_channels()
        voltage = entries["sensor.renamed_p1_voltage"]
        eid = "sensor.secondary_voltage"
        entries[eid] = types.SimpleNamespace(**{**vars(voltage),"entity_id":eid,"unique_id":"p1_active_voltage_l2_v"})
        values[eid] = values[voltage.entity_id]
        self.assertIsNone(self.wiz._meter_suggestion("grid"))
        self.wiz.edits["installation_profile"] = "fixed_8@L2-25"
        self.assertIsNone(self.wiz._meter_suggestion("grid"))

    async def test_existing_custom_sources_stay_selected_and_are_not_mixed_with_native_suggestions(self):
        _, values, _ = self._native_p1_channels()
        values["sensor.private_fast_rest"] = values["sensor.renamed_p1_grid"]
        self.wiz.before["meters"] = {"grid":{"entity":"sensor.private_fast_rest","polarity":1}}
        self.assertEqual(self.wiz._meter_suggestion("grid"), "sensor.private_fast_rest")
        self.assertIsNone(self.wiz._meter_suggestion("current"))
        self.assertIsNone(self.wiz._meter_suggestion("voltage"))

    async def test_valid_topologies_and_plug_limit(self):
        for site, modules, expected in (("plug", "3", "plug_16"), ("fixed", "0", "fixed_4"), ("fixed", "2", "fixed_12")):
            form = await self.wiz.async_step_installation_profile({
                "phases": "1", "inverters": "1", "modules": modules, "connection": site, "plug_checked": True})
            self.assertEqual(form["step_id"], "meters")
            self.assertEqual(self.wiz.edits["installation_profile"], expected)
        self.wiz.edits["installation_profile"] = "plug_16"
        form = await self.wiz.async_step_power({"charge_limit_w": 810, "discharge_limit_w": 3500})
        self.assertEqual(form["errors"], {"charge_limit_w": "profile_limit", "discharge_limit_w": "profile_limit"})

    async def test_multiphase_shadow_can_configure_planner_without_writer_or_phase_current(self):
        await self.wiz.async_step_user()
        form = await self.wiz.async_step_installation_profile({
            "phases": "3", "inverters": "1", "modules": "0", "connection": "plug", "plan_monitor": True})
        self.assertEqual(form["step_id"], "monitor_meters")
        self.assertEqual(set(form["data_schema"].schema), {"grid", "reverse_grid", "battery", "reverse_battery", "soc", "solar"})
        with patch.object(self.wiz, "_extra_phase", return_value="sensor.live_l3"):
            form = await self.wiz.async_step_monitor_meters({})
            self.assertEqual(form["step_id"], "price")
            await self.wiz.async_step_price({"supplier": "Zonneplan", "kind": "keep"})
            form = await self.wiz.async_step_planner({"pv_mode": "no_pv"})
            self.assertEqual(form["step_id"], "review")
            await self.wiz.async_step_review({"save": True})
        saved = self.flow.read_settings(self.root)
        self.assertEqual(saved["hardware"]["installation_profile"], "monitor_only")
        self.assertEqual(saved["planner"]["model"]["installation_profile"], "monitor_only")
        self.assertEqual(saved["planner"]["model"]["capacity_wh"], 4000)
        self.assertEqual(saved["planner"]["pv"]["mode"], "no_pv")
        self.hass.services.async_call.assert_not_awaited()

    async def test_global_driver_change_veto_checks_enabled_entries_before_confirm(self):
        self.flow.apply_settings(self.root, {"installation_profile": "fixed_8"})
        self.wiz.before = self.flow.read_settings(self.root)
        self.wiz.driver_state = "afwezig"
        entries = [types.SimpleNamespace(entry_id=f"tower_{i}", source="user", disabled_by=None) for i in range(2)]
        self.hass.config_entries.async_entries.return_value = entries
        with patch.object(self.flow, "install_guarded_driver") as install:
            result = await self.wiz.async_step_driver({"confirm": True})
            self.assertEqual(result["errors"]["base"], "driver_multiple")
            install.assert_not_called()
        entries[1].disabled_by = "user"
        self.assertFalse(self.wiz._multiple_driver_towers())
        self.hass.registry.entities = {key: types.SimpleNamespace(
            platform=self.flow.DRIVER, config_entry_id=entries[0].entry_id, device_id=key)
            for key in ("device_a", "device_b")}
        self.assertTrue(self.wiz._multiple_driver_towers())

    async def test_multiphase_evidence_is_live_and_belongs_to_selected_meter(self):
        from datetime import UTC, datetime, timedelta
        await self.wiz.async_step_user()
        grid, voltage = "sensor.renamed_grid", "sensor.renamed_voltage"
        entries = {}
        for eid, suffix in ((grid, "active_power_w"), (voltage, "active_voltage_l3_v")):
            entries[eid] = types.SimpleNamespace(entity_id=eid, platform="homewizard", domain="sensor",
                device_id="selected", config_entry_id="entry", unique_id="serial_" + suffix, disabled_by=None)
        states = {grid: types.SimpleNamespace(state="50", attributes={"unit_of_measurement": "W"}),
                  voltage: types.SimpleNamespace(state="230", attributes={"unit_of_measurement": "V"},
                                                 last_reported=datetime.now(UTC))}
        self.hass.registry.entities = entries
        self.hass.registry.async_get.side_effect = entries.get
        self.hass.states.get.side_effect = states.get
        self.wiz.edits["installation_profile"] = "fixed_8"
        mappings = {"grid": {"entity": grid}}
        for key in ("device_id", "config_entry_id"):
            original = getattr(entries[voltage], key)
            setattr(entries[voltage], key, "different")
            self.assertIsNone(self.wiz._extra_phase(mappings))
            setattr(entries[voltage], key, original)
        states[voltage].last_reported -= timedelta(minutes=5)
        self.assertIsNone(self.wiz._extra_phase(mappings))
        states[voltage].last_reported = datetime.now(UTC)
        self.assertEqual((await self.wiz.async_step_meters({"grid": grid}))["step_id"], "phase_mismatch")
        self.assertEqual((await self.wiz.async_step_phase_mismatch({"next": "monitor"}))["step_id"], "review")
        self.assertEqual(self.wiz.edits, {"installation_profile": "monitor_only"})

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
            self.assertIn("ev_enabled", flow["step"]["power"]["data"])
            self.assertIn("{phase}", flow["step"]["ev_priority"]["description"])
            self.assertEqual(set(flow["step"]["ev_priority"]["data"]),
                             {"enabled", "session", "power", "max_a", "margin_a", "confirm"})
            self.assertIn("ev_profile", flow["abort"])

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
