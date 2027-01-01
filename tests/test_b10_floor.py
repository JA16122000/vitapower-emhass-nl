"""House-floor brake. Synthetic independent source clocks, no device I/O."""
from datetime import UTC, datetime
from types import SimpleNamespace
import unittest

import test_bediening as fixture


class FloorTest(unittest.TestCase):
    def setUp(self):
        panel = self.panel = fixture.PanelTest()
        panel.setUp()
        panel.setup_diagnostics()
        panel.states["binary_sensor.vp_netverkoop_vrijgegeven"] = "off"
        panel.v["rows"][0]["power_w"] = -600
        self.link = panel.links["sensor.renamed_dc"] = SimpleNamespace(
            disabled_by=None, config_entry_id="own", device_id="battery",
            platform=panel.b.DRIVER, unique_id="demo_battery_power")
        registry = panel.b.er.async_get.return_value
        registry.async_get_entity_id.side_effect = lambda kind, platform, uid: next(
            (k for k, row in panel.links.items() if row.unique_id == uid and row.platform == platform), None)
        self.dc = SimpleNamespace(attributes={"unit_of_measurement": "W"})
        self.sensors = {"sensor.renamed_dc": self.dc, "sensor.renamed": panel.target}
        panel.p.entity = self.sensors.get

    def sample(self, t, *, ac=0, ack=-250, dc=0, td=None, writer=None, **kwargs):
        p = self.panel
        p.states["number.setpoint"] = str(ack if writer is None else writer)
        self.dc.state = str(dc)
        self.dc.last_reported = datetime.fromtimestamp(fixture.NOW+(t if td is None else td), UTC)
        for key in ("ta", "tg", "ts", "tc"):
            if key in kwargs:
                kwargs[key] += fixture.NOW
        return p.discharge_sample(t, ac=ac, ack=ack, **kwargs)

    def flowing(self):
        for t in range(3):
            self.assertEqual(self.sample(t, ac=480, ack=-480, soc=16 if t < 2 else 15.6)["status"], "ok")
        self.sample(3, ac=165, ack=-480)

    def first(self):
        self.flowing()
        self.sample(4, ack=-480, dc=520, td=2, ts=2)
        self.assertEqual(self.sample(5, dc=20)["status"], "pending")

    def test_running_to_quiet_with_two_battery_reports_and_no_retries(self):
        self.first()
        for t in (6, 7):
            self.assertEqual(self.sample(t, dc=20, td=5, ts=5, tc=5)["status"], "pending")
        # A late duplicate cannot vote. The next valid AC receipt is 2 s later.
        self.assertEqual(self.sample(9.6, ta=7, ts=5, td=9, tc=5)["status"], "pending")
        watch = self.sample(10, ta=9, ts=9, td=9, tc=9.5)
        self.assertEqual(watch["status"], "near_floor")
        self.assertEqual(watch["last"]["proof"], "house_ac_dc_stop")
        self.assertEqual(watch["last"]["dc_interval_s"], 4)
        self.assertEqual(watch["requested_w"], 250)
        for t in range(11, 55):
            watch = self.sample(t, ack=0, target=15.6)
            self.assertEqual((watch["status"], watch["held_floor_pct"]), ("near_floor", 15.2))
            self.assertEqual((watch["events"], watch["attempts"]), (1, 0))
        for t in (55, 56):
            self.assertEqual(self.sample(t, ack=0, soc=16, ts=55)["status"], "near_floor")
        self.assertIsNone(self.sample(59, ack=0, soc=16)["held_floor_pct"])
        self.panel.hass.services.async_call.assert_not_called()

    def test_unproven_start_still_requires_the_long_observation(self):
        for t in range(20):
            self.assertEqual(self.sample(t)["status"], "pending")
        watch = self.sample(20)
        self.assertEqual(watch["status"], "near_floor")
        self.assertNotIn("proof", watch["last"])

    def test_sustained_discharge_is_left_alone(self):
        self.flowing()
        for t in range(4, 35):
            watch = self.sample(t, ac=240)
            self.assertEqual((watch["status"], watch["events"]), ("ok", 0))

    def test_no_votes_from_replayed_inconsistent_or_unconfirmed_data(self):
        for variant in (dict(tc=5), dict(ts=5), dict(td=5), dict(td=7), dict(ta=5),
                        dict(td=10), dict(ts=10), dict(ac=49), dict(ac=-49),
                        dict(dc=1), dict(dc=-1), dict(dc="unavailable"), dict(writer=-200),
                        dict(soc=16), dict(target=15.6), dict(ack=-350), dict(ack=-200),
                        dict(ack=0), dict(grid=119), dict(healthy=False), dict(tg=5)):
            with self.subTest(variant=variant):
                self.setUp()
                self.first()
                self.assertFalse(self.sample(9, **variant)["fault"])

    def test_dc_source_is_optional_and_bound_to_the_configured_inverter(self):
        for bad in ("entry", "device", "disabled", "units", "missing", "platform"):
            with self.subTest(bad=bad):
                self.setUp()
                self.first()
                if bad == "entry":
                    self.link.config_entry_id = "other"
                elif bad == "device":
                    self.link.device_id = "other"
                elif bad == "disabled":
                    self.link.disabled_by = "user"
                elif bad == "units":
                    self.dc.attributes["unit_of_measurement"] = "kW"
                elif bad == "platform":
                    self.link.platform = "other"
                else:
                    self.sensors.clear()
                self.assertEqual(self.sample(9)["status"], "pending")
                for t in range(10, 25):
                    watch = self.sample(t)
                self.assertEqual(watch["status"], "near_floor")
                self.assertNotIn("proof", watch["last"])

    def test_interruption_breaks_evidence(self):
        for variant in (dict(ac=115), dict(ack=0), dict(grid=-1), dict(dc=95),
                        dict(ack=-500), dict(healthy=False), dict(target=16), dict(writer=0),
                        dict(ta=5, ack=-500), dict(ta=5, grid=0), dict(ta=5, dc=110)):
            with self.subTest(variant=variant):
                self.setUp()
                self.first()
                self.sample(6, **variant)
                self.assertFalse(self.sample(9)["fault"])
        self.setUp()
        self.first()
        self.sample(10)
        self.assertFalse(self.sample(11)["fault"])

    def test_only_automatic_house_discharge(self):
        for case in ("manual", "nom", "peak", "sale", "auto_sale", "no_plan", "no_p1", "off"):
            with self.subTest(case=case):
                self.setUp()
                self.first()
                p = self.panel
                if case in ("manual", "nom"):
                    p.mode = "Ontladen" if case == "manual" else "NOM"
                elif case == "peak":
                    p.v["rows"][0]["power_w"] = 0
                elif case == "sale":
                    p.states["binary_sensor.vp_netverkoop_vrijgegeven"] = "on"
                elif case == "no_plan":
                    p.v["rows"] = []
                elif case == "no_p1":
                    p.states["sensor.vp_p1_status"] = "unknown"
                else:
                    p.states["input_select.vp_netverkoop"] = "Uit" if case == "off" else "Automatisch na koken"
                self.assertEqual(self.sample(9)["status"] == "near_floor", case == "off")
