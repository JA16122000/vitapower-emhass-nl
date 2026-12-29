"""A migration belongs to the user and must never change third-party registry state."""
from dataclasses import dataclass
from pathlib import Path
import sys
from types import SimpleNamespace as NS, ModuleType
from unittest import TestCase
from unittest.mock import patch
from importlib import import_module

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "vitapower_setup"


class Conflict(Exception):
    pass


@dataclass(frozen=True)
class OldEntry:
    disabled_by: object
    state: object
    runtime_data: object = None
    source: str = "user"


class LegacyOwnershipTests(TestCase):
    def setUp(self):
        components = ModuleType("guard24")
        components.__path__ = [str(ROOT / "driver")]
        with patch.dict(sys.modules, {"guard24": components,
                    "guard24.const": NS(DOMAIN="vitapower_setup"),
                    "homeassistant.exceptions": NS(HomeAssistantError=Conflict),
                    "modbus_connection": NS(ModbusError=OSError)}):
            self.module = import_module("guard24.guard")
        self.legacy = []
        self.current = NS(data={},source="user")
        self.hass = NS(data={}, config_entries=NS(async_entries=lambda domain:
            self.legacy if domain == "alphaess_modbus_vitapower" else [self.current]))

    def test_exclusion_matrix(self):
        for state in ("loaded", "setup_in_progress", "not_loaded", "setup_retry", "unload_in_progress", "unknown"):
            for disabled in (None, "user"):
                for runtime in (None, object()):
                    with self.subTest(state=state,disabled=disabled,runtime=runtime):
                        old = OldEntry(disabled,NS(value=state),runtime)
                        self.legacy[:] = [old]
                        if disabled and state == "not_loaded" and runtime is None:
                            self.module.check_available(self.hass, self.current)
                        else:
                            with self.assertRaises(Conflict):
                                self.module.check_available(self.hass, self.current)
                        self.assertIs(self.legacy[0],old)

    def test_legacy_activation_latches_conflict_without_modifying_it(self):
        link = self.module.Link.acquire(self.hass, self.current)
        self.legacy.append(OldEntry(None, NS(value="loaded")))
        with self.assertRaises(Conflict):
            link.check()
        self.legacy.clear()
        with self.assertRaises(Conflict):
            link.check()
        link.release()
        self.module.check_available(self.hass, self.current)
        self.assertFalse(self.hass.data)

    def test_no_legacy_registry_edits(self):
        for path in ROOT.rglob("*.py"):
            code = path.read_text(encoding="utf-8")
            for method in ("async_update_entity(", "async_set_disabled_by(", "async_remove_entity(",
                           "async_set_entity_disabled_by(", "legacy_driver_update(", "_sync_legacy_update("):
                self.assertNotIn(method, code, str(path))
