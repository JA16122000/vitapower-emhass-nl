"""Replay a near-gap between two confirmed discharge reports offline."""

import unittest
from unittest.mock import patch

import test_response_wake
from test_control import as_function
from test_p1_recovery import package


class DischargeReport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_response_wake.ResponseWake.setUpClass()
        cls.f = test_response_wake.ResponseWake()
        env = cls.f.frame.environment
        cls.peak = staticmethod(as_function(env.get_template("vitapower_control.jinja").module.peak_tracking))
        battery = next(m for m in package("meters")["template"][0]["sensor"]
                       if m["default_entity_id"] == "sensor.vp_battery_power")
        cls.source = env.from_string(battery["attributes"]["source_reported_ts"])
        cls.value = env.from_string(battery["state"])

    def setUp(self):
        f = self.f
        f.setUp()
        # Relative b4 times. A clock refresh of the same mirror does not
        # trigger peak_tracking. Model 5 ms processing for that observer.
        self.receipt = 181.981937
        self.hw = dict(writer_number="number.request", remote_active="binary_sensor.remote")
        f.add("number.request", -210, unit_of_measurement="W")
        f.add("binary_sensor.remote", "on").last_reported = f.at(181.5)
        f.track.state = "210"
        f.track.last_changed = f.at(177.189172)
        f.track.last_reported = f.at(179.638731 + .005)
        for key, w, stamp in (("grid_power", 465, 181.311547), ("voltage", 232.7, 181.313468),
                              ("grid_current", 1.998, 181.416790), ("confirmed_setpoint", -210, 181.502651),
                              ("battery_power", 193, 179.486700)):
            raw, mirror = f.raw[key], f.mirror[key]
            raw.state = str(w * mirror.attributes["source_polarity"])
            raw.last_reported = f.at(stamp)
            mirror.state = str(w)
            mirror.attributes["source_reported_ts"] = raw.last_reported.timestamp()
            mirror.last_reported = f.at(181.635)
        self.raw, self.ac = f.raw["battery_power"], f.mirror["battery_power"]
        self.raw.state = "207"
        self.raw.last_reported = f.at(self.receipt)

    def fires(self, when=None, name="auto_feedback"):
        dt = self.f.at(self.receipt if when is None else when)
        return self.f.triggers[name].render(now=lambda: dt).strip() == "True"

    def test_one_copy_retains_source_clock_and_observer_deadline(self):
        f = self.f
        # A HA template trigger needs a false-to-true transition. The raw
        # b4 entity changed from 193 to 207 W, so it raised state_changed.
        with patch.object(self.raw, "state", "193"), \
                patch.object(self.raw, "last_reported", f.at(179.486700)):
            self.assertFalse(self.fires(181.635780))
        self.assertTrue(self.fires())
        self.assertFalse(self.fires(name="power_step"))
        self.assertEqual(f.frame.render(trigger=dict(id="auto_feedback")).strip(), "None")
        mapping = dict(entity=self.ac.attributes["source_entity"], polarity=1)
        self.ac.state = self.value.render(battery=mapping).strip()
        self.ac.attributes["source_reported_ts"] = float(self.source.render(battery=mapping))
        self.assertEqual(float(self.ac.state), 207)
        self.assertEqual(self.ac.attributes["source_reported_ts"], self.raw.last_reported.timestamp())
        # Even before the observer catches up the same report cannot wake again.
        self.assertFalse(self.fires())
        self.assertFalse(self.fires(182.305598))
        for delay, expected in ((.005, 210), (.150, 210), (.250, 0), (182.305598-self.receipt, 0)):
            self.ac.last_reported = f.at(self.receipt + delay)
            self.assertEqual(self.peak(self.hw, self.ac.last_reported.timestamp(), f.track), expected)

    def test_only_new_in_band_reports_near_the_deadline(self):
        f = self.f
        for age, expected in ((.01, False), (1.999, False), (2, True), (2.34, True)):
            f.track.last_reported = f.at(self.receipt - age)
            self.assertEqual(self.fires(), expected)
        self.assertFalse(self.fires(self.receipt + .161))
        for age, expected in ((2.5, True), (2.501, False), (0, False), (-.01, False)):
            self.ac.attributes["source_reported_ts"] = f.at(self.receipt - age).timestamp()
            self.assertEqual(self.fires(), expected)
        self.setUp()
        # Same watts, distinct reports. Eligible on re-evaluation only.
        # A last_reported update alone does not wake a HA template trigger.
        self.raw.state = self.ac.state = "165"
        self.assertTrue(self.fires())
        self.raw.state = self.ac.state = "164"
        self.assertFalse(self.fires())

    def test_only_confirmed_owned_automatic_discharge(self):
        f = self.f
        for name, value in (("input_select.vp_mode", "NOM"), ("input_boolean.vp_control_paused", "on"),
                            ("input_boolean.vp_remote_owned", "off"), ("input_boolean.vp_control_enabled", "off"),
                            ("binary_sensor.vp_dispatch_confirmed", "off"), ("sensor.vp_peak_tracking", "0"),
                            ("sensor.vp_peak_tracking", "220"), ("sensor.vp_p1_status", "unknown")):
            with patch.object(f.s[name], "state", value):
                self.assertFalse(self.fires(), name)
                self.assertFalse(self.fires(name="nom_feedback"))
        for item in [*f.raw.values(), *f.mirror.values(), f.track,
                     f.s["binary_sensor.vp_dispatch_confirmed"], f.s["sensor.vp_p1_status"]]:
            with patch.dict(item.attributes, restored=True):
                self.assertFalse(self.fires())
        for key in ("confirmed_setpoint", "battery_power"):
            with patch.object(f.raw[key], "last_reported", f.at(self.receipt+.01)):
                self.assertFalse(self.fires())
        with patch.object(f.raw["confirmed_setpoint"], "last_reported", f.at(181.9)):
            self.assertFalse(self.fires())
        with patch.object(f.raw["confirmed_setpoint"], "last_reported", f.at(173)), \
                patch.dict(f.mirror["confirmed_setpoint"].attributes, source_reported_ts=f.at(173).timestamp()):
            self.assertFalse(self.fires())

    def test_unpublished_or_incoherent_p1_waits_for_normal_sampling(self):
        f = self.f
        for key in ("grid_power", "voltage", "grid_current"):
            with patch.object(f.raw[key], "state", "0"):
                self.assertFalse(self.fires(), key)
            with patch.dict(f.raw[key].attributes, unit_of_measurement="kWh"):
                self.assertFalse(self.fires(), key)
            with patch.object(f.raw[key], "last_reported", f.at(181.95)):
                self.assertFalse(self.fires(), key)
            for stamp in (179, 181.96, 182):
                with patch.object(f.raw[key], "last_reported", f.at(stamp)), \
                     patch.dict(f.mirror[key].attributes, source_reported_ts=f.at(stamp).timestamp()):
                    self.assertFalse(self.fires(), (key, stamp))
