"""Offline regression tests of the NL HA register entities. No hardware access."""

from dataclasses import dataclass
from importlib import import_module
import json
from pathlib import Path
import sys
from time import monotonic
from types import ModuleType, SimpleNamespace as NS
import unittest
from unittest.mock import patch, Mock


DRIVER = Path(__file__).resolve().parents[1] / "driver_nl" / "alphaess_modbus_vitapower"


def platforms():
    """Exercise the real platform registration and entity properties with HA stubs."""
    @dataclass(frozen=True, kw_only=True)
    class Description:
        key: str
        translation_key: str | None = None
        name: str | None = None
        native_unit_of_measurement: object = None
        device_class: object = None
        state_class: object = None
        entity_category: object = None
        suggested_display_precision: int | None = None

    class Base:
        available = True

        @classmethod
        def __class_getitem__(cls, item):
            return cls

        def __init__(self, coordinator):
            self.coordinator = coordinator

    def stub(name, **attrs):
        module = ModuleType(name)
        vars(module).update(attrs)
        sys.modules[name] = module

    with patch.dict(sys.modules):
        stub("reg_nl", __path__=[str(DRIVER)])
        stub("reg_nl.vendor.alphaess_modbus_vitapower", VitaPower=object)
        stub("reg_nl.coordinator", VitaPowerDataUpdateCoordinator=object,
             VitaPowerConfigEntry=object, VitaPowerRuntimeData=object)
        stub("homeassistant")
        stub("homeassistant.const", **{k: Mock() for k in (
            "PERCENTAGE", "EntityCategory", "UnitOfElectricCurrent", "UnitOfElectricPotential",
            "UnitOfEnergy", "UnitOfFrequency", "UnitOfPower", "UnitOfTemperature", "UnitOfTime",
        )})
        stub("homeassistant.components")
        stub("homeassistant.components.sensor", SensorDeviceClass=Mock(), SensorStateClass=Mock(),
             SensorEntity=type("Sensor", (), {}), SensorEntityDescription=Description)
        stub("homeassistant.components.binary_sensor", BinarySensorDeviceClass=Mock(),
             BinarySensorEntity=type("Binary", (), {}), BinarySensorEntityDescription=Description)
        stub("homeassistant.helpers")
        stub("homeassistant.core", HomeAssistant=object, callback=lambda f: f)
        stub("homeassistant.helpers.entity", EntityDescription=object)
        stub("homeassistant.helpers.update_coordinator", CoordinatorEntity=Base)
        stub("homeassistant.helpers.entity_platform", AddConfigEntryEntitiesCallback=object)
        stub("homeassistant.helpers.event", async_track_time_change=Mock())
        stub("homeassistant.helpers.restore_state", RestoreEntity=type("Restore", (), {}),
             ExtraStoredData=object)
        stub("homeassistant.helpers.typing", StateType=object)
        stub("homeassistant.util", dt=Mock())
        return tuple(import_module("reg_nl." + key) for key in
                     ("register_codes", "register_entities", "sensor", "binary_sensor"))


codes, reg, sensor, binary = platforms()


class RegisterEntities(unittest.TestCase):
    def setUp(self):
        self.words = {}
        self.battery = NS(status=0x0201, relay_status=2, module_count=2, bms_version=102,
                          fault=0, warning=1 << 31, max_charge_voltage=55, min_discharge_voltage=40)
        device = NS(serial_number="TEST", battery=self.battery, inverter=NS(fault=0),
                    system=NS(fault=0), identity=NS(_ems_major=1, _ems_minor=2, _ems_patch=3))
        groups = {"battery", "inverter", "system", "identity"}
        self.cache = NS(enabled=True, value=self.words.get)
        self.readings = NS(device=device, device_info={}, last_update_success=True,
                           data=NS(failed={}, updated=groups, captured_s=dict.fromkeys(groups, monotonic())),
                           extra_registers=self.cache)
        entry = NS(runtime_data=NS(coordinator_for=lambda _: self.readings, readings=self.readings))
        entities = []
        for platform in (sensor, binary):
            # Registration is synchronous. An unexpected wait (e.g. I/O) must fail.
            stable = NS(build_meter=lambda _: None)
            with patch.dict(sys.modules, {"reg_nl.stable": stable}), self.assertRaises(StopIteration):
                platform.async_setup_entry(None, entry, entities.extend).send(None)
        self.entities = {e.entity_description.key: e for e in entities if e}
        self.assertEqual(len(self.entities), len(entities) - 1)  # stable meter stub
        self.assertIn("module_2_serial", self.entities)
        self.assertNotIn("module_3_serial", self.entities)

    def value(self, key):
        return self.entities[key].native_value

    def test_permissions_and_relays_exhaustive(self):
        for raw in range(65536):
            self.battery.status = self.battery.relay_status = raw
            high, low = divmod(raw, 256)
            self.assertEqual(reg.register_value(self.readings, "charge_state"),
                             {0: "disabled", 1: "enabled", 2: "forced"}.get(high))
            self.assertEqual(reg.register_value(self.readings, "discharge_state"),
                             {0: "disabled", 1: "enabled"}.get(low))
            for key, bit in (("relay_discharge", 1), ("relay_charge", 2)):
                expected = ("closed" if raw & bit else "open") if raw < 4 else None
                self.assertEqual(reg.register_value(self.readings, key), expected)

    def test_status_freshness_and_unknown_calibration(self):
        shadow = self.entities["soc_calibration_shadow"]
        self.assertEqual(self.value("charge_state"), "forced")
        self.assertEqual(self.value("relay_charge"), "closed")
        self.assertEqual(self.value("relay_discharge"), "open")
        for raw in (None, False, True, -1, 1.0, 65535, 65536, "1", 0, 1, 255, 65534):
            self.words["soc_calibration"] = raw
            valid = type(raw) is int and 0 <= raw < 65535
            self.assertEqual(shadow.available, valid)
            self.assertEqual(self.value("soc_calibration"), raw if valid else None)
            self.assertEqual(shadow.native_value, ("nonzero" if raw else "zero") if valid else None)
            if valid:
                attrs = shadow.extra_state_attributes
                self.assertEqual(attrs["raw"], raw)
                self.assertTrue(attrs["read_only"])
                self.assertFalse(attrs["meaning_confirmed"])
        self.cache.enabled = False
        self.assertFalse(shadow.available)
        self.assertIsNone(shadow.extra_state_attributes)
        self.assertEqual(self.value("charge_state"), "forced")
        self.cache.enabled = True
        self.readings.data.captured_s["battery"] -= 11
        self.assertFalse(shadow.available)
        self.assertIsNone(self.value("charge_state"))
        self.assertIsNone(self.entities["battery_warning"].extra_state_attributes)

    def test_all_bits_including_unassigned_and_malformed(self):
        self.assertEqual(sum(map(len, codes.CODES.values())), 233)
        for key, labels in codes.CODES.items():
            for bit in range(32):
                attrs = codes.mask_attributes({key: 1 << bit})
                self.assertEqual(attrs["masks"][key], f"0x{1 << bit:08X}")
                self.assertEqual(attrs["bits"][key], [bit])
                name, nl = (labels[bit] if bit < len(labels) else
                            (f"bit_{bit}", f"Onbekend bit {bit}"))
                self.assertTrue(nl and name and name != nl)
                self.assertEqual((attrs["codes"], attrs["codes_nl"]), ([name], [nl]))
            self.assertEqual(len(codes.mask_attributes({key: 0xFFFFFFFF})["codes"]), 32)
            for raw in (-1, None, False, 1.0, 1 << 32):
                self.assertIsNone(codes.mask_attributes({key: raw}))
                self.assertIsNone(codes.any_active({key: raw}))
        self.assertEqual(self.value("warning_mask"), "0x80000000")
        self.assertEqual(self.entities["battery_warning"].extra_state_attributes["codes"], ["bit_31"])
        self.battery.warning = 1 << 11
        self.assertEqual(self.entities["warning_mask"].extra_state_attributes["codes_nl"],
                         ["Verbinding met BMS verbroken"])

    def test_additional_faults_do_not_change_primary_fault(self):
        extra = self.entities["inverter_extra_fault"]
        self.words["inverter_fault_2"] = 0
        self.assertIsNone(extra.is_on)
        self.assertFalse(extra.extra_state_attributes["complete"])
        self.words["inverter_extended_fault_1"] = 1 << 7
        self.assertTrue(extra.is_on)
        self.assertFalse(self.entities["inverter_fault"].is_on)
        self.assertEqual(extra.extra_state_attributes["codes"], ["utility_loss"])
        self.words.update(inverter_extended_fault_1=0, inverter_extended_fault_2=0)
        self.assertFalse(extra.is_on)
        self.assertTrue(extra.extra_state_attributes["complete"])
        self.readings.data.failed["inverter"] = "test"
        self.assertIsNone(extra.is_on)
        self.assertIsNone(extra.extra_state_attributes)

    def test_identity_firmware_and_module_count(self):
        self.words.update(arm_firmware="v1.2.3", lmu_version=103, iso_version=99)
        self.assertEqual(self.value("bms_firmware"), "V1.02")
        self.assertEqual(self.value("lmu_version"), "V1.03")
        self.assertEqual(self.value("iso_version"), "V0.99")
        self.assertEqual(self.value("arm_firmware"), "v1.2.3")
        for raw in (None, "1234567890", "AAAA", "0.0", "v1.2\n"):
            self.words["arm_firmware"] = raw
            self.assertIsNone(self.value("arm_firmware"))
        for key in ("module_2_serial", "wifi_serial", "inverter_serial"):
            for raw in ("SN-X0001", "****12/4", "****Å123", None, True, 1234):
                self.words[key] = raw
                self.assertIsNone(self.value(key))
                self.assertIsNone(self.entities[key].extra_state_attributes)
            self.words[key] = "****1234"
            self.assertEqual(self.value(key), "****1234")
        for count in (0, 1, 13, None, False):
            self.battery.module_count = count
            self.assertIsNone(self.value("module_2_serial"))
        self.battery.module_count = 12
        self.assertEqual(set(reg.register_keys(self.readings)), reg.ADDRESSES.keys())
        del self.readings.extra_registers
        self.assertEqual(set(reg.register_keys(self.readings)), reg.PRIMARY.keys())

    def test_electrical_channels(self):
        for key, value in (("backup_power", 120), ("backup_voltage", 232.8),
                           ("backup_current", -0.5), ("reactive_power", -120), ("apparent_power", 150)):
            self.words[key] = value
            self.assertEqual(self.value(key), value)
            for bad in (None, False, float("nan"), float("inf"), 65535):
                self.words[key] = bad
                self.assertIsNone(self.value(key))

    def test_full_snapshot_and_optional_ems_suffix(self):
        self.words["soc_calibration"] = 0
        row = {"at": "2026-12-28T03:05:00Z", "ac_w": -200, "confirmed_w": -210,
               "calibration_raw": 0}
        snapshot = {"first_100": {**row, "battery": {"status": 0x0101}}}
        self.readings.practice = NS(summary=lambda: {"full": snapshot})
        attrs = self.entities["soc_calibration_shadow"].extra_state_attributes
        self.assertEqual(attrs["last_full"], {"first_100": row})
        self.readings.device.identity._ems_suffix = "CFU1"
        self.words["ems_suffix"] = "CFU11812"
        self.assertEqual(self.value("ems_firmware_full"), "1.2.3-CFU11812")
        for raw in ("CFU118120", "CFU1!", "OTHER", None):
            self.words["ems_suffix"] = raw
            self.assertIsNone(self.value("ems_firmware_full"))
            self.assertEqual(self.value("ems_version_core"), "1.2.3")

    def test_labels_and_icons(self):
        for file in ("translations/en.json", "translations/nl.json", "icons.json"):
            entities = json.loads((DRIVER / file).read_text(encoding="utf-8"))["entity"]
            for group, keys in (("sensor", reg.ADDRESSES), ("binary_sensor", codes.EXTRA_MASKS)):
                for key in keys:
                    self.assertTrue(entities[group][key]["default" if file == "icons.json" else "name"])
            if file != "icons.json":
                for key, states in reg.STATES.items():
                    self.assertEqual(set(states), entities["sensor"][key]["state"].keys())


if __name__ == "__main__":
    unittest.main()
