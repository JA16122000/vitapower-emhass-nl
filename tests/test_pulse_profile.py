"""Exercise the installed meter templates and embedded P1 guard without a Pulse or HA.

The signed input is synthetic. No Pulse stream, cloud delivery time or physical
meter identity is inferred from these reports.
"""
from datetime import datetime, timezone
from importlib import import_module
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace as NS
import unittest
from unittest.mock import patch

from test_control import StateMap, as_function, control_environment

SETUP = Path(__file__).resolve().parents[1] / "custom_components" / "vitapower_setup"
NOW = 1_800_000_300
SINGLE = "fixed_8@single-25"


class Denied(Exception):
    """Stand-in for HomeAssistantError."""


def load_checks():
    setup = ModuleType("_pulse_setup")
    setup.__path__ = [str(SETUP)]
    driver = ModuleType("_pulse_setup.driver")
    driver.__path__ = [str(SETUP / "driver")]
    helpers = NS(entity_registry=NS(async_get=lambda h: h.registry),
                 device_registry=NS(async_get=lambda h: h.devices))
    with patch.dict(sys.modules, {
        "homeassistant": NS(helpers=helpers),
        "homeassistant.helpers": helpers,
        "homeassistant.exceptions": NS(HomeAssistantError=Denied),
        setup.__name__: setup,
        driver.__name__: driver,
        "_pulse_setup.driver.entity": NS(source_available=None),
    }):
        return (import_module("_pulse_setup.driver.limits"),
                import_module("_pulse_setup.phase_meter"))


limits, wizard = load_checks()


def at(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc)


class PulseProfile(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(limits, "time", return_value=NOW))
        self.states = StateMap()
        self.rows = {}
        self.devices = {}
        self.hass = NS(states=self.states, registry=NS(async_get=self.rows.get),
                       devices=NS(async_get=self.devices.get))
        self.sources = {"grid": "sensor.pulse_signed_net", "voltage": "sensor.pulse_voltage",
                        "current": "sensor.pulse_current"}
        self.meters = {key: dict(entity=eid, polarity=1) for key, eid in self.sources.items()}
        self.status = NS(attributes={"phase_sources": self.sources})
        env = control_environment(states=self.states, state_attr=self.states.attr)
        macros = env.get_template("vp_meter.jinja").module
        self.reading = as_function(macros.reading)
        self.source_time = macros.source_time
        self.report("grid", 920, "W")
        self.report("voltage", 230, "V")
        self.report("current", 4, "A")

    def report(self, key, value, unit, age=1, restored=False):
        """Normalize a source report through the project's real Jinja macros."""
        mapping = self.meters[key]
        src = mapping["entity"]
        self.states[src] = NS(state=str(value), last_reported=at(NOW - age),
                              attributes=dict(unit_of_measurement=unit, restored=restored))
        eid, kind, normalized_unit, _ = limits.P1[key]
        reading = self.reading(mapping, kind)
        self.states[eid] = NS(
            state="unknown" if reading is None else str(reading), last_reported=at(NOW),
            attributes=dict(unit_of_measurement=normalized_unit, source_entity=src,
                            source_polarity=mapping["polarity"],
                            source_reported_ts=self.source_time(mapping).strip()),
        )

    def check(self, profile=SINGLE, session=NOW - 60):
        return limits.p1(self.hass, limits.parse_profile(profile), self.meters, self.status, session)

    def test_signed_import_zero_export_and_reverse_polarity(self):
        for watts in (920, 0, -920):
            with self.subTest(watts=watts):
                self.report("grid", watts, "W")
                self.assertEqual(self.check(), (watts, 230, 4))
        self.meters["grid"]["polarity"] = -1
        self.report("grid", 0.92, "kW")
        self.assertEqual(self.check(), (-920, 230, 4))

    def test_recent_template_cannot_renew_expired_or_future_source(self):
        for age in (5, 5.01, -0.01):
            for key, value, unit in (("grid", 920, "W"), ("voltage", 230, "V"), ("current", 4, "A")):
                self.report(key, value, unit, age=age)
            if age == 5:
                self.assertEqual(self.check(), (920, 230, 4))
            else:
                with self.subTest(age=age), self.assertRaisesRegex(Denied, "stale P1 sample"):
                    self.check()

    def test_session_and_template_timestamps_also_matter(self):
        with self.assertRaisesRegex(Denied, "stale P1 sample"):
            self.check(session=NOW - 0.5)
        self.states["sensor.vp_voltage"].last_reported = at(NOW - 6)
        with self.assertRaisesRegex(Denied, "stale sensor.vp_voltage"):
            self.check()

    def test_fresh_channels_from_different_cycles(self):
        self.report("current", 4, "A", age=1.59)
        self.assertEqual(self.check(), (920, 230, 4))
        self.report("current", 4, "A", age=1.61)
        with self.assertRaisesRegex(Denied, "inconsistent P1 sample"):
            self.check()

    def test_invalid_missing_and_restored_input_is_not_zero(self):
        for value, unit, restored in (("unavailable", "W", False), ("nan", "W", False),
                                      (0, "kWh", False), (920, "W", True)):
            self.report("grid", value, unit, restored=restored)
            with self.subTest(value=value, unit=unit), self.assertRaises(Denied):
                self.check()

    def test_source_substitution_and_duplicate_channels(self):
        voltage = self.states["sensor.vp_voltage"].attributes
        for key, wrong in (("source_entity", "sensor.other_meter"), ("source_polarity", -1)):
            with patch.dict(voltage, {key: wrong}), self.assertRaisesRegex(Denied, "meter mapping"):
                self.check()
        voltage["source_entity"] = self.meters["voltage"]["entity"] = self.sources["grid"]
        with self.assertRaisesRegex(Denied, "inconsistent P1 sample"):
            self.check()

    def test_electrical_consistency_in_both_directions(self):
        for volts, amps, watts in ((206, 5, 920), (254, 5, 920), (230, 101, 920),
                                   (230, 4, 1151), (230, 4, -1151)):
            self.report("voltage", volts, "V")
            self.report("current", amps, "A")
            self.report("grid", watts, "W")
            with self.subTest(volts=volts, amps=amps, watts=watts), self.assertRaises(Denied):
                self.check()

    def test_three_phase_requires_one_native_hwe_p1_in_wizard_and_driver(self):
        profile = "fixed_8@L2-25"
        device = self.devices["meter"] = NS(model_id="HWE-P1", config_entries={"entry"})
        for key, src in self.sources.items():
            channel, unit = wizard.CHANNELS[key]
            self.rows[src] = NS(platform="homewizard", disabled_by=None, device_id="meter",
                                config_entry_id="entry", unique_id=f"id_active_{channel}_l2_{unit.lower()}")
        self.assertEqual(wizard.phase_sources(self.hass, profile, self.meters), self.sources)
        self.assertEqual(self.check(profile), (920, 230, 4))
        current = self.rows[self.sources["current"]]
        for obj, field, wrong in (
            (current, "platform", "tibber"),
            (device, "model_id", "Tibber Pulse"),
            (current, "device_id", "other"),
            (current, "unique_id", "id_active_current_l1_a"),
        ):
            with self.subTest(field=field), patch.object(obj, field, wrong):
                self.assertIsNone(wizard.phase_sources(self.hass, profile, self.meters))
                with self.assertRaises(Denied):
                    self.check(profile)
