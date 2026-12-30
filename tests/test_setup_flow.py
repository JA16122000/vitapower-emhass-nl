"""Isolated onboarding tests. The Core-container CI job also uses the genuine HA forms."""
import asyncio
import importlib
import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
import shutil
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
HAS_CORE = importlib.util.find_spec("homeassistant") is not None
NL = ZoneInfo("Europe/Amsterdam")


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
    dt = _module("homeassistant.util.dt", get_default_time_zone=lambda: NL)
    modules = [devices, selectors, registry, events, core, entries, helpers, constants, dt,
               _module("homeassistant.util", dt=dt),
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
        entity = Mock()
        entry = types.SimpleNamespace(entry_id="instance", data={"installation_mode":"guided"},
                runtime_data={"confirmed_profile":"fixed_8", "status_entity":entity})
        hass.config_entries.async_update_entry.side_effect = lambda old, *, data: setattr(old, "data", data)
        revision = self.package.async_invalidate_profile(hass, entry)
        self.assertTrue(entry.data["profile_change_pending"])
        self.assertEqual(entry.data["profile_revision"], revision)
        self.assertIsNone(entry.runtime_data["confirmed_profile"])
        entity.async_write_ha_state.assert_called_once()
        hass.states.async_set.assert_not_called()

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

    async def test_observation_refresh_uses_loaded_zone_and_invalidates_price_cache(self):
        name = self.package.__name__ + ".observation_entities"
        if HAS_CORE:
            module = importlib.import_module(name)
        else:
            mods = _local_modules()
            mods["homeassistant.const"].EntityCategory = types.SimpleNamespace(DIAGNOSTIC="diagnostic")
            mods["homeassistant.components.sensor"] = _module("homeassistant.components.sensor", SensorEntity=object)
            mods["homeassistant.helpers.device_registry"].DeviceInfo = dict
            mods["homeassistant.helpers.event"].async_track_time_interval = Mock()
            with patch.dict(sys.modules, mods), patch.object(sys, "path", [str(ROOT), *sys.path]):
                module = importlib.import_module(name)
        now = datetime(2026, 3, 29, 1, tzinfo=UTC)
        slot = {"start": now, "end": now + timedelta(minutes=15), "price": 0.25}
        prices = types.SimpleNamespace(state="ok", last_updated=now, attributes={"slots": [slot]})
        hass = types.SimpleNamespace(states={"sensor.test": prices})
        with (patch.object(module, "dt_util") as dt, patch.object(module, "async_track_state_change_event"),
              patch.object(module, "FIELDS", {})):
            dt.utcnow.return_value = now
            dt.get_default_time_zone.return_value = NL
            feed = module.ObservationFeed(hass, types.SimpleNamespace(entry_id="test", data={}))
            feed._sources = lambda: {"prices": "sensor.test"}
            feed.refresh()
            self.assertEqual(feed.quarters[0]["start"], "2026-03-29T03:00:00+02:00")
            dt.get_default_time_zone.return_value = UTC
            feed.refresh()
            self.assertEqual(feed.quarters[0]["start"], now.isoformat())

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
                    await self.package._async_sync_settings(hass, entry)
                hass.services.async_call.assert_not_awaited()
                hass.config_entries.async_update_entry.assert_not_called()
        hass.states.is_state.side_effect = lambda _name, value: value == "off"
        with patch.object(self.package, "async_track_state_change_event", return_value=lambda: None):
            await self.package._async_sync_settings(hass, entry)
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


    def _manual(self, values=None):
        """The test, acting as owner, merges only the settings the wizard displayed."""
        import re
        import yaml
        if values is None:
            text = self.wiz.review["instructions"]
        else:
            text = self.flow.preview_settings(self.root,values)["instructions"]

        def merge(old, new):
            for key, value in new.items():
                if isinstance(value,dict) and isinstance(old.get(key),dict) and key not in ("export_price",):
                    merge(old[key],value)
                else:
                    old[key]=value
        for path,lang,part in re.findall(r"\*\*([^*]+)\*\*\n\n```(json|yaml)\n(.*?)\n```",text,flags=re.S):
            target = self.root/path
            template = target if target.exists() else self.root / "planner/config.example.json"
            contents = json.loads(template.read_bytes()) if lang=="json" else yaml.safe_load(template.read_bytes())
            patch_data = json.loads(part) if lang=="json" else yaml.safe_load(part)
            if target.name=="prijsbronnen.yaml":
                contents.update(patch_data)
            else:
                merge(contents,patch_data)
            target.write_bytes((json.dumps(contents) if lang=="json" else yaml.safe_dump(contents)).encode())

    def _guided(self):
        data={"driver":{"read_only":False}, "installation_mode":"guided", "read_only":False}
        entry=types.SimpleNamespace(data=data)
        self.wiz.context["source"]="reconfigure"
        self.wiz._get_reconfigure_entry=Mock(return_value=entry)
        self.wiz.async_update_reload_and_abort=Mock(side_effect=lambda entry,data:dict(data=data))
        return entry

    def _snapshot(self):
        return {p.relative_to(self.root):p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    async def test_hacs_controls_updates_and_review_has_no_installer(self):
        menu=await self.wiz.async_step_user()
        self.assertEqual(list(menu["data_schema"].schema),["route"])
        self.assertFalse(hasattr(self.wiz,"async_step_install_beta"))
        self.assertFalse(hasattr(self.wiz,"async_step_legacy_update"))
        self.assertFalse(hasattr(self.flow,"async_install_emhass"))
        result=await self.wiz.async_step_user({"route":"status"})
        self.assertEqual(result["data"],{})
        self.hass.services.async_call.assert_not_awaited()

    async def test_read_only_is_integration_native_and_has_no_side_effects(self):
        before = self._snapshot()
        await self.wiz.async_step_user()
        self.assertEqual((await self.wiz.async_step_user({"route":"read_only"}))["step_id"],"read_only")
        probe = AsyncMock(return_value={"host":"192.168.1.10","read_only":True,"serial":"sample"})
        active = Mock()
        driver = _module(self.package.__name__+".driver", async_probe=probe, check_available=active)
        with patch.dict(sys.modules,{driver.__name__:driver}):
            for host in ("127.0.0.1","8.8.8.8","host","::1"):
                result=await self.wiz.async_step_read_only({"host":host,"confirm":True})
                self.assertIn("host",result["errors"])
            await self.wiz.async_step_read_only({"host":"192.168.1.10","confirm":False})
            probe.assert_not_awaited()
            result=await self.wiz.async_step_read_only({"host":"192.168.1.10","confirm":True})
            probe.assert_awaited_once_with(self.hass,"192.168.1.10",read_only=True,entry=None)
            self.assertEqual(result["data"]["driver"],probe.return_value)
            self.assertTrue(result["data"]["read_only"])
            self.assertIsNone(result["data"]["confirmed_profile"])
            active.side_effect=self.flow.HomeAssistantError("driver_conflict")
            rejected=await self.wiz.async_step_driver({"host":"192.168.1.10","confirm":True})
            self.assertEqual(rejected["errors"]["base"],"driver_conflict")
            active.side_effect=None
            probe.side_effect=self.flow.HomeAssistantError("private details")
            failed=await self.wiz.async_step_driver({"host":"192.168.1.10","confirm":True})
            self.assertEqual(failed["errors"]["base"],"cannot_connect")
            self.assertNotIn("private details",repr(failed))
        self.assertEqual(self._snapshot(),before)
        self.hass.services.async_call.assert_not_awaited()

    async def test_manual_configuration_examples_and_driver_consent_are_separate(self):
        config=self.root/"configuration.yaml"
        config.write_text("default_config: # keep",encoding="utf8")
        before=self._snapshot()
        await self.wiz.async_step_user()
        guided=await self.wiz.async_step_user({"route":"guided"})
        self.assertIn("packages:",guided["description_placeholders"]["yaml"])
        self.assertNotIn("extra_module_url",guided["description_placeholders"]["yaml"])
        self.assertEqual((await self.wiz.async_step_install({"confirm":True}))["step_id"],"driver")
        probe=AsyncMock(return_value={"host":"192.168.1.10","read_only":False,"serial":"device"})
        driver=_module(self.package.__name__+".driver",async_probe=probe,check_available=Mock())
        with patch.dict(sys.modules,{driver.__name__:driver}):
            result=await self.wiz.async_step_driver({"host":"192.168.1.10","confirm":False})
            self.assertIn("confirm", result["errors"])
            probe.assert_not_awaited()
            result=await self.wiz.async_step_driver({"host":"192.168.1.10","confirm":True})
            self.assertEqual(result["data"]["installation_mode"],"guided")
            self.assertIsNone(result["data"]["confirmed_profile"])
        self.assertEqual(self._snapshot(),before)
        self.hass.services.async_call.assert_not_awaited()

    async def test_readonly_emhass_availability_check(self):
        self.hass.config.components={"hassio"}
        with patch.object(self.flow, "async_emhass_status", AsyncMock(side_effect=["repository_missing","installed"])):
            self.assertEqual((await self.wiz.async_step_planner())["step_id"], "emhass_source")
            form=await self.wiz.async_step_emhass_source({"route":"inspect"})
            self.assertEqual(form["step_id"],"emhass_retry")
            ready=await self.wiz.async_step_emhass_retry({"route":"retry"})
            self.assertEqual(ready["step_id"],"emhass_result")
            self.assertEqual((await self.wiz.async_step_emhass_result({"route":"continue"}))["step_id"],"planner")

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
        self._guided()
        self._manual()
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
        self._manual({"installation_profile": "fixed_8"})
        entry = types.SimpleNamespace(data={"driver":{"read_only":False},"confirmed_profile":"fixed_8","installation_mode": "guided", "reserve": {"minimum_pct": 15}})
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
            step = await self.wiz.async_step_user({"route": "shadow"})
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
        step = await self.wiz.async_step_user({"route": "observations"})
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
        self.assertEqual(result["data"], {"observations": chosen})
        self.hass.services.async_call.assert_not_awaited()

    async def test_existing_package_shows_checks_and_status_only_entry(self):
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

    async def test_prevents_self_referential_meter_and_mixing_up_power(self):
        self._guided()
        await self.wiz.async_step_user()
        form = await self.wiz.async_step_user({"route": "guided"})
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
                page = await self.wiz.async_step_user({"route": "guided"})
                self.assertEqual(page["errors"]["base"], "busy")
                self.hass.services.async_call.assert_not_awaited()

    async def _to_review(self):
        await self.wiz.async_step_user()
        await self.wiz.async_step_user({"route": "guided"})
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


    async def test_manual_guided_check_must_match_and_never_writes_files(self):
        self._guided()
        before=self._snapshot()
        review=await self._to_review()
        self.assertEqual(review["step_id"],"review")
        self.assertNotIn("fake-private-token",str(review))
        self.assertNotIn("fake-emhass-key",str(review))
        self.assertEqual((await self.wiz.async_step_review({"save":True}))["errors"]["base"],"manual_changes")
        self.assertEqual(before,self._snapshot())
        self._manual()
        after=self._snapshot()
        done=await self.wiz.async_step_review({"save":True})
        self.assertEqual(done["data"]["confirmed_profile"],"fixed_8")
        self.assertEqual(done["data"]["pending_helpers"]["input_number.vp_charge_limit_w"],300)
        self.assertEqual(after,self._snapshot())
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
        self._manual()
        await self.wiz.async_step_review({"save": True})
        self.wiz.before = self.flow.read_settings(self.root)
        self.assertEqual(self.wiz._stored_profile(), "monitor_only")
        self.assertEqual(self.flow.read_settings(self.root)["hardware"]["installation_profile"],"monitor_only")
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
            self._manual()
            await self.wiz.async_step_review({"save": True})
        saved = self.flow.read_settings(self.root)
        self.assertEqual(saved["hardware"]["installation_profile"], "monitor_only")
        self.assertEqual(saved["planner"]["model"]["installation_profile"], "monitor_only")
        self.assertEqual(saved["planner"]["model"]["capacity_wh"], 4000)
        self.assertEqual(saved["planner"]["pv"]["mode"], "no_pv")
        self.hass.services.async_call.assert_not_awaited()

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
        self.assertEqual(result["errors"]["base"], "manual_changes")
        self.assertEqual(path.read_bytes(), later)
        self.assertFalse((self.root / "planner/config.json").exists())

    async def test_stored_credentials_are_not_reused_at_a_new_server(self):
        path = self.root / "planner/config.json"
        cfg = json.loads((self.root / "planner/config.example.json").read_bytes())
        cfg.update(emhass_token="previous-emhass-token")
        path.write_text(json.dumps(cfg))
        await self.wiz.async_step_user()
        page = await self.wiz.async_step_planner({"emhass_url": "http://other-emhass.test:5000"})
        self.assertEqual(page["errors"].get("emhass_url"), "new_token_required")
        self.assertNotIn("previous-emhass-token", repr(page))
        self.assertEqual(json.loads(path.read_bytes()), cfg)

    async def test_meter_autosuggestions_require_one_unambiguous_tower(self):
        def device(eid, owner):
            return types.SimpleNamespace(entity_id=eid, domain="sensor", platform="vitapower_setup",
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
            return types.SimpleNamespace(entity_id=entity_id, domain="sensor", platform="vitapower_setup",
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
        self._manual()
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


    async def test_driver_tower_check_excludes_local_cycle_and_observation_devices(self):
        entry=types.SimpleNamespace(entry_id="tower", source="user",disabled_by=None)
        self.hass.config_entries.async_entries.return_value=[entry]
        def device(key, device_id):
            return types.SimpleNamespace(platform=self.flow.DOMAIN,config_entry_id="tower",device_id=device_id,
                         translation_key=key,domain="sensor",disabled_by=None,unique_id="abc_"+key)
        self.hass.registry.entities={"sensor.one":device("state_of_charge","one"),
            "sensor.cycle":device("ac_cycle_efficiency","cycle"),
            "sensor.soc":device("soc_pct","observations")}
        self.assertFalse(self.wiz._multiple_driver_towers())
        self.hass.registry.entities["sensor.two"]=device("state_of_charge","two")
        self.assertTrue(self.wiz._multiple_driver_towers())

    async def test_monitor_route_never_edits_an_existing_configuration(self):
        p=self.root/"configuration.yaml"
        p.write_bytes(b"homeassistant: !include local.yaml\n")
        before=self._snapshot()
        await self.wiz.async_step_user()
        preview=await self.wiz.async_step_user({"route":"monitor"})
        self.assertNotIn("packages:",preview["description_placeholders"]["yaml"])
        self.assertEqual((await self.wiz.async_step_install({"confirm": True}))["data"],{"installation_mode":"monitor"})
        self.assertEqual(self._snapshot(),before)
        self.hass.services.async_call.assert_not_awaited()

    async def test_only_explicit_repairing_clears_legacy_hold_and_stale_helpers(self):
        entry=self._guided()
        existing={"release_update_pending":{"resume":True},"release_update_resume":True,
                  "auto_update_enabled":True,"auto_update_prereleases":True,"show_beta_releases":True,
                  "legacy_update_guard":"old","pending_helpers":{"input_number.vp_charge_limit_w":3000}}
        entry.data.update(existing)
        self.assertFalse(self.wiz._writable_driver())
        observed=self.wiz._finish({"observations":{"grid":"sensor.meter"}})["data"]
        for key,value in existing.items():
            self.assertEqual(observed[key],value)
        await self.wiz.async_step_user()
        probe=AsyncMock(return_value={"host":"192.168.1.10","port":502,"unit_id":85,
                                     "read_only":False,"serial":"device"})
        driver=_module(self.package.__name__+".driver",async_probe=probe,check_available=Mock())
        with patch.dict(sys.modules,{driver.__name__:driver}):
            rejected=await self.wiz.async_step_driver({"host":"192.168.1.10","confirm":False})
            self.assertIn("confirm",rejected["errors"])
            self.assertTrue(entry.data["release_update_pending"])
            saved=(await self.wiz.async_step_driver({"host":"192.168.1.10","confirm":True}))["data"]
            probe.assert_awaited_once_with(self.hass,"192.168.1.10",read_only=False,entry=entry)
        for key in existing.keys()-{"pending_helpers"}:
            self.assertNotIn(key,saved)
        self.assertEqual(saved["pending_helpers"],{})
        self.assertIsNone(saved["confirmed_profile"])
        self.hass.services.async_call.assert_not_awaited()
