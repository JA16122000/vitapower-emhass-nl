"""Passive HA timing. No connection to the writer or the network."""
from datetime import UTC, datetime
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
import unittest


spec = spec_from_file_location("vp_timing", Path(__file__).resolve().parents[1] /
                               "custom_components/vitapower_setup/reserve.py")
module = module_from_spec(spec)
spec.loader.exec_module(module)
Timing = module.PeakTiming


class States(dict):
    def is_state(self, key, value):
        return key in self and self[key].state == value


class Observer(unittest.TestCase):
    def setUp(self):
        self.s = States()
        self.o = Timing()
        for name, value in [(Timing.MODE, "Automatisch"), (Timing.OWN, "on"), (Timing.P1, "ok"),
                            ("binary_sensor.vp_huispiek", "on"), (Timing.ACK, -600),
                            (Timing.GRID, 872), (Timing.SCRIPT, "on"), ("sensor.vp_voltage", 236),
                            ("sensor.vp_grid_current", 2), ("sensor.vp_battery_power", 600),
                            ("sensor.vp_peak_tracking", 600)]:
            self.put(name, value, 99)

    def put(self, name, value, when, **extra):
        old = self.s.get(name)
        moment = datetime.fromtimestamp(when, UTC)
        attributes = dict(unit_of_measurement="W", source_reported_ts=when-.01,
                          source_entity="sensor.private_id")
        attributes.update(extra)
        new = self.s[name] = SimpleNamespace(state=str(value), last_updated=moment, last_changed=moment,
                                            attributes=MappingProxyType(attributes))
        self.o.changed(self.s, dict(entity_id=name, new_state=new, old_state=old))

    def test_renewal_and_clocks(self):
        self.put(Timing.GRID, -411, 100)
        self.put(Timing.SCRIPT, "off", 100.3)
        self.put(Timing.ACK, -600, 100.5)
        self.put(Timing.GRID, -410, 101)
        proof = MappingProxyType(dict(peak_end=MappingProxyType(dict(ready=True, first=99.87))))
        self.put(Timing.POWER, "ok", 101.1, proof=proof)
        self.put(Timing.SCRIPT, "on", 101.2)
        self.put(Timing.RETRY, "time", 101.3, timestamp=101.21)
        snap = self.o.summary()
        self.put(Timing.ACK, 0, 101.7)
        data = self.o.summary()
        self.assertEqual(len(data["events"]), 1)
        self.assertIsNone(data["active"])
        row = data["events"][0]
        self.assertEqual((row["edge_ts"], row["busy_since_ts"], row["ready_ts"],
                          row["first_match_ts"], row["next_w"]), (100, 99, 101.1, 99.87, 0))
        self.assertEqual(row["evaluations"][0]["p1_ts"], 98.99)
        self.assertEqual(row["evaluations"][0]["ac_ts"], 98.99)
        self.assertEqual(row["attempts"][0]["assessed_ts"], 101.21)
        self.assertNotIn("private_id", json.dumps(data, allow_nan=False))
        self.assertNotIn("result", snap["active"])
        row["evaluations"].clear()
        self.assertTrue(self.o.summary()["events"][0]["evaluations"])

    def test_invalid_input(self):
        for attr in (dict(restored=True), dict(unit_of_measurement="kW"), dict(source_reported_ts=1),
                     dict(source_reported_ts=103), dict(source_reported_ts="old")):
            self.put(Timing.GRID, 30, 100)
            self.put(Timing.GRID, -400, 101, **attr)
            self.assertIsNone(self.o.current)
        self.put(Timing.GRID, 30, 102)
        self.put(Timing.GRID, "nan", 103)
        self.assertIsNone(self.o.current)
        self.assertEqual(self.o.errors, 0)

    def test_interruption(self):
        self.put(Timing.GRID, -411, 100)
        self.put(Timing.OWN, "off", 100.2)
        self.put(Timing.GRID, 30, 101)
        self.put(Timing.GRID, -411, 102)
        self.assertIsNone(self.o.current)
        self.assertEqual(self.o.events[-1]["result"], "control_or_input_changed")

    def test_bounded(self):
        for i in range(19):
            t = 100 + i*2
            self.put(Timing.ACK, -600, t)
            self.put(Timing.GRID, -411, t+.1)
            self.put(Timing.GRID, 0, t+1)
        self.assertEqual((len(self.o.events), self.o.dropped), (12, 7))
        self.assertEqual(self.o.events[-1]["result"], "export_ended_or_unknown")

    def test_no_peak(self):
        self.put("binary_sensor.vp_huispiek", "off", 100)
        self.put(Timing.GRID, -411, 101)
        self.assertIsNone(self.o.current)

    def test_timeout(self):
        self.put(Timing.GRID, -411, 100)
        self.put(Timing.ACK, -600, 121)
        self.assertEqual(self.o.events[-1]["result"], "clock_or_window_end")
