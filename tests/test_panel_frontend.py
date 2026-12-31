"""Offline Home Assistant boundary checks for the bundled card and panel."""
import asyncio
from collections import namedtuple
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components/vitapower_setup"


class EntityDouble:
    """Only the HA platform controls addition, removal and state publication."""

    async def async_added_to_hass(self):
        self.callbacks = []
        self.async_write_ha_state = Mock()

    def async_on_remove(self, callback):
        self.callbacks.append(callback)

    def detach(self):
        while self.callbacks:
            self.callbacks.pop()()


def module(name):
    key = "vp_panel_fixture." + name
    spec = importlib.util.spec_from_file_location(key, COMPONENT / (name + ".py"))
    result = importlib.util.module_from_spec(spec)
    sys.modules[key] = result
    spec.loader.exec_module(result)
    return result


def entry_for(mode="guided", name="test"):
    callbacks = []
    return SimpleNamespace(data={"installation_mode": mode}, entry_id=name,
                           runtime_data={"package_version": "0.6.24"}, callbacks=callbacks,
                           async_on_unload=callbacks.append)


class FrontendLifecycle(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        names = (
            "homeassistant", "homeassistant.components", "homeassistant.components.frontend",
            "homeassistant.components.http", "homeassistant.components.sensor",
            "homeassistant.core", "homeassistant.const", "homeassistant.config_entries",
            "homeassistant.auth", "homeassistant.auth.permissions", "homeassistant.auth.permissions.const",
            "homeassistant.exceptions", "homeassistant.helpers", "homeassistant.helpers.event",
            "homeassistant.helpers.entity_platform", "homeassistant.util", "vp_panel_fixture",
            "vp_panel_fixture.diagnose", "vp_panel_fixture.setup_files", "vp_panel_fixture.driver",
            "vp_panel_fixture.observation_entities", "vp_panel_fixture.cycle_entity")
        modules = {name: ModuleType(name) for name in names}
        ctx = patch.dict(sys.modules, modules)
        ctx.start()
        self.addCleanup(ctx.stop)
        modules["homeassistant.core"].callback = lambda fn: fn
        modules["homeassistant.core"].HomeAssistant = object
        modules["homeassistant.components.http"].StaticPathConfig = namedtuple(
            "StaticPathConfig", "url_path path cache_headers")
        self.js_add = modules["homeassistant.components.frontend"].add_extra_js_url = Mock()
        self.js_remove = modules["homeassistant.components.frontend"].remove_extra_js_url = Mock()
        modules["homeassistant.components.sensor"].SensorEntity = EntityDouble
        modules["homeassistant.config_entries"].ConfigEntry = object
        modules["homeassistant.const"].EntityCategory = SimpleNamespace(DIAGNOSTIC="diagnostic")
        modules["homeassistant.auth.permissions.const"].POLICY_CONTROL = "control"
        modules["homeassistant.exceptions"].HomeAssistantError = RuntimeError
        modules["homeassistant.exceptions"].Unauthorized = PermissionError
        modules["homeassistant.helpers"].entity_registry = Mock()
        modules["homeassistant.helpers.entity_platform"].AddEntitiesCallback = object
        self.unsubscribers = []

        def track(*args):
            unsubscribe = Mock()
            self.unsubscribers.append(unsubscribe)
            return unsubscribe

        events = modules["homeassistant.helpers.event"]
        self.track_change = events.async_track_state_change_event = Mock(side_effect=track)
        self.track_interval = events.async_track_time_interval = Mock(side_effect=track)
        modules["homeassistant.util"].dt = Mock()
        modules["vp_panel_fixture.diagnose"].check_installation = Mock()
        modules["vp_panel_fixture.diagnose"].daily_energy_entities = Mock()
        modules["vp_panel_fixture.setup_files"].INSTALLATION_PROFILES = {}
        modules["vp_panel_fixture.observation_entities"].setup_observations = Mock()
        modules["vp_panel_fixture.cycle_entity"].setup_cycle = Mock()
        self.driver_entities = modules["vp_panel_fixture.driver"].async_setup_sensors = AsyncMock()
        module("const")
        module("reserve")
        module("ev_priority")
        self.bediening = module("bediening")
        self.sensor = module("sensor")
        self.frontend = module("frontend")
        self.hass = Mock(data={}, is_running=True)
        self.hass.states.get.return_value = None
        self.hass.services.has_service.return_value = False
        self.hass.async_add_executor_job = AsyncMock(side_effect=lambda fn: fn())
        self.hass.http.async_register_static_paths = AsyncMock()

    async def test_route_module_and_unload_are_scoped_to_the_integration(self):
        first, other = entry_for(), entry_for(name="two")
        setup = self.frontend.async_setup_frontend
        await asyncio.gather(setup(self.hass, first), setup(self.hass, other), setup(self.hass, first))
        register = self.hass.http.async_register_static_paths
        register.assert_awaited_once()
        route, = register.await_args.args[0]
        self.assertEqual(route.url_path, "/vitapower_setup/static")
        self.assertFalse(route.cache_headers)
        root = Path(route.path)
        self.assertEqual(root, COMPONENT / "www")
        js = (root / "vitapower-plan-card.js").read_bytes()
        self.assertEqual(js, (ROOT / "dashboard/vitapower-plan-card.js").read_bytes())
        self.assertNotIn(b"marketplace/repository", js)
        self.assertFalse((COMPONENT / "statistics_resource.py").exists())
        self.assertTrue((root / "vitapower-hulp/index.html").is_file())
        for path in (ROOT / "dashboard").rglob("*.yaml"):
            self.assertEqual(path.read_bytes(), (root / "vitapower-hulp" / path.relative_to(ROOT / "dashboard")).read_bytes())
        self.assertFalse([p for p in root.rglob("*") if p.is_file() and p.suffix not in (".html", ".js", ".yaml")])
        rev = hashlib.sha256(js).hexdigest()[:16]
        expected = f"/vitapower_setup/static/vitapower-plan-card.js?vp_rev={rev}"
        self.js_add.assert_called_once_with(self.hass, expected)
        self.assertEqual(first.runtime_data["package_version"], json.loads((COMPONENT / "manifest.json").read_bytes())["version"])
        self.assertEqual(other.runtime_data["frontend_revision"], rev)
        self.assertEqual(len(first.callbacks), 1)
        first.callbacks.pop()()
        self.js_remove.assert_not_called()
        other.callbacks.pop()()
        self.js_remove.assert_called_once_with(self.hass, expected)
        await setup(self.hass, first)
        register.assert_awaited_once()
        self.assertEqual(self.js_add.call_count, 2)
        self.hass.services.async_call.assert_not_called()
        self.hass.config_entries.async_entries.assert_not_called()

    async def test_failed_registration_never_adds_a_broken_url(self):
        entry = entry_for()
        register = self.hass.http.async_register_static_paths
        register.side_effect = OSError("offline test")
        with self.assertRaises(OSError):
            await self.frontend.async_setup_frontend(self.hass, entry)
        self.js_add.assert_not_called()
        self.assertFalse(entry.callbacks)
        register.side_effect = None
        await self.frontend.async_setup_frontend(self.hass, entry)
        self.js_add.assert_called_once()

    async def entities_for(self, entry):
        result = []
        def add(entities, update=False):
            result.extend(entities)
        await self.sensor.async_setup_entry(self.hass, entry, add)
        self.driver_entities.assert_awaited_with(self.hass, entry, add)
        return result

    async def test_registered_panel_owns_the_heartbeat_and_service(self):
        entry = entry_for()
        status, panel = await self.entities_for(entry)
        self.assertIsInstance(panel, EntityDouble)
        self.assertEqual(panel._attr_unique_id, "test_bediening")
        self.assertFalse(panel._attr_should_poll)
        self.hass.services.async_register.assert_not_called()
        status.hass = panel.hass = self.hass
        panel.entity_id = "sensor.renamed_panel"
        await status.async_added_to_hass()
        self.assertIs(entry.runtime_data["status_entity"], status)
        await panel.async_added_to_hass()
        self.assertEqual(panel._attr_extra_state_attributes["package_version"], "0.6.24")
        self.assertTrue(panel._attr_extra_state_attributes["vitapower_panel"])
        self.assertNotIn("friendly_name", panel._attr_extra_state_attributes)
        self.hass.services.async_register.assert_called_once()
        controller = panel._panel
        self.track_change.assert_any_call(
            self.hass,
            ["input_boolean.vp_control_enabled", "input_boolean.vp_calibration_hold"],
            controller.on_restart_guard,
        )
        self.assertEqual(self.track_change.call_count, 4)
        # The fourth subscription is passive. Verify its event forwarding,
        # then verify its removal together with every other subscription.
        observer, = [call.args[2] for call in self.track_change.call_args_list
                     if call.args[1] == list(controller.peak_timing.WATCH)]
        event = SimpleNamespace(data={"entity_id": "sensor.vp_grid_power", "new_state": None})
        with patch.object(controller.peak_timing, "changed") as record:
            observer(event)
            record.assert_called_once_with(self.hass.states, event.data)
        self.hass.services.async_call.assert_not_called()
        self.track_interval.assert_called_once_with(
            self.hass, controller.tick, self.bediening.timedelta(seconds=1)
        )
        for unsubscribe in self.unsubscribers:
            unsubscribe.assert_not_called()
        # A fresh event must update the registered entity, never recreate its old name.
        controller.publish(self.bediening.time(), controller.snapshot(self.bediening.time()))
        panel.async_write_ha_state.assert_called_once_with()
        panel.detach()
        status.detach()
        self.assertNotIn("status_entity", entry.runtime_data)
        self.assertNotIn("vp_bediening", entry.runtime_data)
        self.assertTrue(controller.closed)
        self.assertEqual(len(self.unsubscribers), 5)
        for unsubscribe in self.unsubscribers:
            unsubscribe.assert_called_once_with()
        controller.publish(self.bediening.time(), {})
        panel.async_write_ha_state.assert_called_once_with()
        self.hass.services.async_remove.assert_called_once_with("vitapower_setup", "opdracht")
        self.hass.states.async_set.assert_not_called()
        self.hass.states.async_remove.assert_not_called()
        self.hass.services.async_call.assert_not_called()

    async def test_monitor_and_reader_do_not_open_command_service(self):
        for mode, read_only in (("monitor", False), ("guided", True)):
            entry = entry_for(mode)
            entry.runtime_data["confirmed_profile"] = "fixed_8"
            entry.data["read_only"] = read_only
            status, = await self.entities_for(entry)
            self.assertIsInstance(status, self.sensor.SetupStatus)
        self.hass.services.async_register.assert_not_called()
