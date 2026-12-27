"""Read-only round-trip tests with synthetic paired reports and no HA runtime."""
from datetime import datetime, timezone
from importlib import import_module
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components/vitapower_setup"


def module(name, **attrs):
    result = ModuleType(name)
    result.__dict__.update(attrs)
    return result


class Restore:
    async def async_added_to_hass(self):
        pass

    async def async_get_last_extra_data(self):
        return getattr(self, "saved", None)


def load():
    registry = module("homeassistant.helpers.entity_registry", async_get=lambda hass: hass.registry)
    events = module("homeassistant.helpers.event", async_track_time_interval=Mock(),
                    async_track_state_change_event=Mock())
    imports = [
        module("cycle_test_package", __path__=[str(COMPONENT)]),
        module("homeassistant"), module("homeassistant.components"),
        module("homeassistant.components.sensor", SensorEntity=type("Sensor", (), {})),
        module("homeassistant.core", callback=lambda f: f),
        module("homeassistant.helpers", entity_registry=registry), registry, events,
        module("homeassistant.helpers.device_registry", DeviceInfo=dict),
        module("homeassistant.helpers.restore_state", ExtraStoredData=object, RestoreEntity=Restore),
        module("homeassistant.util", dt=Mock()),
    ]
    with patch.dict(sys.modules, {item.__name__: item for item in imports}):
        return import_module("cycle_test_package.cycle_entity")


class Efficiency(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load()

    def setUp(self):
        self.now = 1800000000
        self.ids = ("sensor.power", "sensor.charge")
        self.registry = {eid: SimpleNamespace(platform=self.mod.DRIVER, disabled_by=None,
                          device_id="device", config_entry_id="driver", unique_id="tower_" + key)
                         for eid, key in zip(self.ids, ("ac_power", "state_of_charge"))}
        self.hass = SimpleNamespace(states={}, registry=SimpleNamespace(async_get=self.registry.get))
        meters = dict(battery={"entity": self.ids[0]}, soc={"entity": self.ids[1]})
        self.entry = SimpleNamespace(entry_id="setup", runtime_data={"meters": meters}, data={})
        self.m = self.mod.CycleMeter()

    def feed(self, seconds, power, start_soc, end_soc=None):
        for elapsed in range(0, seconds, 5):
            soc = start_soc if end_soc is None else start_soc + (end_soc-start_soc)*elapsed/seconds
            self.m.feed(self.now, power, soc)
            self.now += 5

    def discharge(self, watts=2400, low=70):
        self.feed(15, -15, 100)
        self.feed(2700, watts, 100, low)
        self.feed(3600, -15, low)

    def recharge(self, incoming=-3000, low=70):
        self.feed(2700, incoming, low, 100)
        self.feed(10, -15, 100)

    def test_idle_only_counted_inside_the_cycle(self):
        self.feed(7200, -15, 100)
        self.feed(100, -190, 99.6)
        self.discharge()
        self.recharge()
        self.assertEqual(self.m.last, dict(efficiency_pct=79.47, in_kwh=2.265021, out_kwh=1.8,
                                           duration_s=9005, min_soc=70, ended_at=self.now-5))
        self.assertEqual(self.m.status, "ready")

    def test_both_minima_and_physics(self):
        for low, out, incoming in [(81, 2400, -3000), (80, 1200, -3000),
                                   (70, 2600, -2000), (70, 2400, -15)]:
            self.discharge(out, low)
            self.recharge(incoming, low)
            self.assertIsNone(self.m.last)

    def test_no_partial_cycle_after_boot_or_gap(self):
        self.feed(2700, 2400, 85, 55)
        self.recharge()
        self.assertIsNone(self.m.last)
        for delta in [0, -1, 8.01]:
            self.discharge()
            self.now += delta - 5
            self.recharge()
            self.assertIsNone(self.m.last)
        self.discharge()
        self.m.gap()
        self.recharge()
        self.assertIsNone(self.m.last)

    def test_invalid_sample_aborts_without_losing_previous_result(self):
        self.discharge()
        self.recharge()
        old = self.m.last.copy()
        for ac, soc in [(None, 42), (False, 50), (100, 101), (0, -1), (float("nan"), 80),
                        (float("inf"), 99), (5000, 70), (0, "unknown")]:
            self.discharge(2100)
            self.m.feed(self.now, ac, soc)
            self.assertEqual(self.m.status, "waiting_full")
            self.recharge()
            self.assertEqual(self.m.last, old)

    def test_confirm_recharged_full_after_taper(self):
        self.discharge()
        self.feed(2700, -3000, 70, 100)
        self.feed(10, -160, 100)
        self.feed(5, -12, 100)
        self.assertEqual(self.m.status, "confirming_full")
        self.assertIsNone(self.m.last)
        self.feed(5, -15, 100)
        self.assertIsNotNone(self.m.last)

    def test_no_cross_device_fallback_wrong_polarity_or_virtual_sources(self):
        add = Mock()
        power = self.registry[self.ids[0]]
        for field, value in [("device_id", "other"), ("config_entry_id", "other"),
                             ("platform", "template"), ("unique_id", "other_ac_power"),
                             ("unique_id", "tower_battery_power"), ("disabled_by", "user")]:
            with patch.object(power, field, value):
                self.mod.setup_cycle(self.hass, self.entry, add)
        self.entry.runtime_data["meters"]["battery"]["polarity"] = -1
        self.mod.setup_cycle(self.hass, self.entry, add)
        self.entry.data = {"observations": {"soc": self.ids[1]}}
        self.mod.setup_cycle(self.hass, self.entry, add)
        add.assert_not_called()
        self.entry.data["observations"]["battery"] = self.ids[0]
        self.mod.setup_cycle(self.hass, self.entry, add)
        add.assert_called_once()
        self.assertFalse(add.call_args.args[0][0]._attr_entity_registry_enabled_default)

    def entity(self):
        obj = self.mod.CycleEfficiency(self.entry, self.mod.sources(self.hass.registry, self.entry))
        obj.hass = self.hass
        obj.async_write_ha_state = Mock()
        obj.async_on_remove = Mock()
        return obj

    def sample(self, ac, soc, skew=0, unit="W"):
        def signal(value, unit, ts):
            return SimpleNamespace(state=str(value), attributes={"unit_of_measurement": unit},
                                   last_reported=datetime.fromtimestamp(ts, timezone.utc))
        self.hass.states = {self.ids[0]: signal(ac, unit, self.now),
                            self.ids[1]: signal(soc, "%", self.now-skew)}
        self.mod.dt_util.utcnow.return_value = datetime.fromtimestamp(self.now, timezone.utc)

    def added(self, obj):
        # All HA boundary calls are in-memory doubles and resolve synchronously.
        with self.assertRaises(StopIteration):
            obj.async_added_to_hass().send(None)

    def fast_sample(self, ac, soc, skew=0):
        self.sample(ac, soc, skew=skew)
        self.hass.states[self.ids[0]].attributes["vitapower_cadence"] = "ac900_soc4500"

    def fast_discharge(self):
        obj = self.entity()
        self.fast_sample(-15, 100)
        self.added(obj)
        start = self.now
        for i in range(1, 6):
            self.now = start + 0.9 * i
            self.fast_sample(1000, 100, skew=0.9 * i)
            obj._refresh(None)
        self.assertEqual(obj.extra_state_attributes["status"], "measuring")
        self.assertAlmostEqual(obj._meter._out_ws, 3600, places=2)
        return obj

    def standby_ready(self, watts=-15):
        obj = self.entity()
        self.fast_sample(-15, 100)
        self.added(obj)
        self.now += 1
        self.fast_sample(watts, 99.6)
        obj._refresh(None)
        self.assertEqual(obj._meter.status, "ready")
        return obj

    def test_fast_standby_jitter_preserves_arming_without_energy(self):
        for interval in (3, 3.047, 3.130, 3.196, 4):
            with self.subTest(interval=interval):
                obj = self.standby_ready()
                before = obj.extra_state_attributes
                self.now += interval
                self.fast_sample(-17, 99.6, skew=interval)
                obj._refresh(None)
                attrs = obj.extra_state_attributes
                self.assertEqual(attrs["status"], "ready")
                self.assertEqual(attrs["status_since"], before["status_since"])
                self.assertNotIn("last_gap", attrs)
                if interval == 3:
                    self.assertEqual(attrs, before)
                else:
                    self.assertEqual(attrs["last_idle_gap"], {
                        "seconds": interval, "at": obj._seen.ac_at, "soc_pct": 99.6,
                        "before_w": -15, "after_w": -17})
                self.now += 1
                self.fast_sample(850, 99.6)
                obj._refresh(None)
                self.assertEqual(obj._meter.status, "measuring")
                self.assertEqual(obj._meter._start, obj._seen.ac_at)
                self.assertEqual((obj._meter._in_ws, obj._meter._out_ws), (0, 0))
                self.assertIsNone(obj.native_value)

    def test_fast_standby_timer_waits_once_for_actual_report(self):
        obj = self.standby_ready(-45)
        old = obj._seen
        for age in (3.047, 3.13, 3.196):
            self.mod.dt_util.utcnow.return_value = datetime.fromtimestamp(self.now + age, timezone.utc)
            obj._refresh(None)
            self.assertIs(obj._seen, old)
            self.assertEqual(obj.extra_state_attributes["pending_idle_gap_since"], old.ac_at)
            self.assertNotIn("last_idle_gap", obj.extra_state_attributes)
            self.assertIsNone(obj.extra_restore_state_data)
        self.assertEqual(obj.async_write_ha_state.call_count, 1)
        self.now += 4
        self.fast_sample(-35, 99.6)
        obj._changed(SimpleNamespace(data={"entity_id": self.ids[0],
                                          "new_state": self.hass.states[self.ids[0]]}))
        obj._refresh(None)
        self.assertEqual(obj.extra_state_attributes["last_idle_gap"]["seconds"], 4)
        self.assertNotIn("pending_idle_gap_since", obj.extra_state_attributes)
        self.assertEqual(obj._meter.status, "ready")
        self.assertIsNone(obj.native_value)

    def test_fast_standby_rejects_long_gaps_and_transitions(self):
        for delay, watts, pct in ((4.001, -15, 99.6), (6.521, -15, 99.6), (30, -15, 99.6),
                                   (3.13, 1, 99.6), (3.13, -26, 99.6), (3.13, -15, 99.2),
                                   (3.13, -15, 100), (3.13, -3200, 99.6)):
            with self.subTest(seconds=delay, watts=watts, pct=pct):
                obj = self.standby_ready()
                self.now += delay
                self.fast_sample(watts, pct)
                obj._refresh(None)
                self.assertEqual(obj.extra_state_attributes["last_gap"]["reason"], "ac_gap")
                self.assertEqual(obj.extra_state_attributes["last_gap"]["seconds"], delay)
                self.assertEqual(obj._meter.status, "waiting_full")
                self.assertNotIn("last_idle_gap", obj.extra_state_attributes)
                self.assertIsNone(obj.native_value)

    def test_pending_standby_expires_without_a_valid_pair(self):
        for fault in ("expired", "changed_soc", "invalid_soc", "missing", "source", "cadence",
                      "skew", "stale_new_ac", "stale_source", "discharging"):
            with self.subTest(fault=fault):
                obj = self.standby_ready()
                self.mod.dt_util.utcnow.return_value = datetime.fromtimestamp(self.now + 3.13, timezone.utc)
                obj._refresh(None)
                self.assertIn("pending_idle_gap_since", obj.extra_state_attributes)
                ac, soc = (self.hass.states[eid] for eid in self.ids)
                if fault == "expired":
                    self.mod.dt_util.utcnow.return_value = datetime.fromtimestamp(self.now + 4.001, timezone.utc)
                elif fault == "changed_soc":
                    soc.last_reported = self.mod.dt_util.utcnow.return_value
                    soc.state = "99.2"
                elif fault == "invalid_soc":
                    soc.state = "101"
                elif fault == "missing":
                    obj._changed(SimpleNamespace(data={"new_state": None}))
                elif fault == "source":
                    self.entry.runtime_data["meters"]["battery"]["entity"] = "sensor.other"
                    obj._refresh(None)
                    self.entry.runtime_data["meters"]["battery"]["entity"] = self.ids[0]
                elif fault == "cadence":
                    del ac.attributes["vitapower_cadence"]
                elif fault == "stale_new_ac":
                    ac.last_reported = datetime.fromtimestamp(self.now + 0.02, timezone.utc)
                elif fault == "stale_source":
                    ac.attributes["source_reported_ts"] = self.now - 0.1
                else:
                    self.now += 3.9
                    self.fast_sample(1 if fault == "discharging" else -15, 99.6,
                                     skew=-1.1 if fault == "skew" else 0)
                    self.mod.dt_util.utcnow.return_value = datetime.fromtimestamp(self.now + 1.1, timezone.utc)
                obj._refresh(None)
                self.assertNotIn("pending_idle_gap_since", obj.extra_state_attributes)
                self.assertNotIn("last_idle_gap", obj.extra_state_attributes)
                self.assertIn("last_gap", obj.extra_state_attributes)
                self.assertEqual(obj._meter.status, "waiting_full")

    def test_ready_margin_cannot_start_from_charge_or_cross_a_restart(self):
        for watts, after in ((-46, -45), (-45, -46), (-3200, -3200)):
            obj = self.standby_ready(watts)
            self.now += 3.196
            self.fast_sample(after, 99.6)
            obj._refresh(None)
            self.assertEqual(obj.extra_state_attributes["last_gap"]["reason"], "ac_gap")
        first = self.standby_ready()
        snapshot = first.extra_restore_state_data
        self.now += 3.196
        self.fast_sample(-15, 99.6)
        for saved in (snapshot, Mock(as_dict=snapshot.as_dict)):
            later = self.entity()
            later.saved = saved
            self.added(later)
            self.assertEqual(later._meter.status, "waiting_full")
            self.assertNotIn("last_idle_gap", later.extra_state_attributes)
            self.assertIsNone(later.native_value)

    def test_fast_standby_tolerance_never_extends_an_integral_or_confirms_full(self):
        for soc in (80, 100):
            obj = self.fast_discharge()
            for pct in (80, soc):
                self.now += 1
                self.fast_sample(-15, pct)
                obj._refresh(None)
            self.assertEqual(obj._meter.status, "measuring" if soc == 80 else "confirming_full")
            before = obj._meter.partial("ac_gap")
            self.now += 3.047
            self.fast_sample(-15, soc)
            obj._refresh(None)
            self.assertEqual(obj.extra_state_attributes["interrupted_cycle"], before)
            self.assertNotIn("last_idle_gap", obj.extra_state_attributes)
            self.assertIsNone(obj.native_value)

    def late_soc(self, delay):
        # The full poll completed, but the last AC report is still on screen.
        ac = self.hass.states[self.ids[0]]
        self.now += delay
        self.fast_sample(1000, 99.8)
        self.hass.states[self.ids[0]] = ac

    def test_fast_defer_late_soc_until_next_real_ac(self):
        for soc_delay, ac_delay in ((1.351, 1.960), (1.292, 1.812)):
            with self.subTest(soc_delay=soc_delay):
                obj = self.fast_discharge()
                original = obj._seen
                before = obj.extra_state_attributes
                self.late_soc(soc_delay)
                obj._refresh(None)
                obj._refresh(None)
                self.assertIs(obj._seen, original)
                self.assertEqual(obj.extra_state_attributes, before)
                self.assertAlmostEqual(obj._meter._out_ws, 3600, places=2)
                self.now = original.ac_at + ac_delay
                self.fast_sample(-100, 99.8, skew=ac_delay - soc_delay)
                obj._changed(SimpleNamespace(data={"entity_id": self.ids[0],
                                                  "new_state": self.hass.states[self.ids[0]]}))
                obj._refresh(None)
                self.assertEqual(obj._meter._low, 99.8)
                self.assertEqual(obj.extra_state_attributes, before)
                self.assertEqual(obj.async_write_ha_state.call_count, 1)
                self.assertAlmostEqual(obj._meter._out_ws, 3600 + 1000 * ac_delay, places=2)
                self.assertEqual(obj._meter._in_ws, 0)

    def test_fast_deferral_never_extends_ac_deadline(self):
        obj = self.fast_discharge()
        stamp = self.now
        self.late_soc(1.351)
        obj._refresh(None)
        self.mod.dt_util.utcnow.return_value = datetime.fromtimestamp(stamp + 3, timezone.utc)
        obj._refresh(None)
        self.assertEqual(obj._meter.status, "measuring")
        self.mod.dt_util.utcnow.return_value = datetime.fromtimestamp(stamp + 3.001, timezone.utc)
        obj._refresh(None)
        attrs = obj.extra_state_attributes
        self.assertEqual(attrs["status"], "source_unavailable")
        self.assertEqual(attrs["last_gap"], {"reason": "ac_gap", "at": stamp + 3.001, "seconds": 3.001})
        self.assertEqual(attrs["interrupted_cycle"]["out_kwh"], 0.001)
        self.assertEqual(attrs["interrupted_cycle"]["measured_until"], stamp)
        self.assertEqual(attrs["interrupted_cycle"]["reason"], "ac_gap")
        self.assertIsNone(obj.native_value)
        self.mod.dt_util.utcnow.return_value = datetime.fromtimestamp(stamp + 9, timezone.utc)
        obj._refresh(None)
        self.assertEqual(obj.extra_state_attributes, attrs)
        self.assertEqual(obj.async_write_ha_state.call_count, 2)
        self.now = stamp + 10
        self.fast_sample(900, 99)
        obj._refresh(None)
        self.assertEqual(obj.extra_state_attributes["status"], "waiting_full")
        self.assertEqual(obj.extra_state_attributes["status_since"], self.now)
        self.assertEqual(obj.extra_state_attributes["last_gap"], attrs["last_gap"])
        self.assertEqual(obj._meter._out_ws, 0)

    def test_fast_deferral_rejects_untrusted_or_unseen_reports(self):
        for fault, reason in (("changed", "inconsistent_report"), ("unseen", "report_skew"),
                              ("missing", "source_unavailable"), ("bad", "invalid_soc"),
                              ("restored", "source_unavailable"), ("late_ac", "ac_gap")):
            with self.subTest(fault=fault):
                obj = self.fast_discharge()
                self.late_soc(1.351)
                ac, soc = (self.hass.states[eid] for eid in self.ids)
                if fault == "changed":
                    ac.state = "900"
                elif fault == "unseen":
                    ac.last_reported = datetime.fromtimestamp(self.now - 1.2, timezone.utc)
                elif fault == "missing":
                    del self.hass.states[self.ids[1]]
                elif fault == "bad":
                    soc.state = "105"
                elif fault == "restored":
                    soc.attributes["restored"] = True
                else:
                    obj._refresh(None)
                    self.now = obj._seen.ac_at + 3.01
                    self.fast_sample(1000, 99.8)
                obj._refresh(None)
                self.assertEqual(obj.extra_state_attributes["status"], "source_unavailable")
                self.assertEqual(obj.extra_state_attributes["last_gap"]["reason"], reason)
                self.assertIsNone(obj._meter._start)

    def test_fast_deferral_validates_soc_gap_first(self):
        obj = self.fast_discharge()
        self.now += 0.9
        self.fast_sample(1000, 100, skew=5.4)
        obj._refresh(None)
        self.late_soc(2.601)
        obj._refresh(None)
        self.assertEqual(obj.extra_state_attributes["last_gap"]["reason"], "soc_gap")
        self.assertAlmostEqual(obj.extra_state_attributes["last_gap"]["seconds"], 8.001)
        self.assertEqual(obj.extra_state_attributes["status"], "source_unavailable")

    def test_cycle_completes_after_delayed_soc_and_live_reload(self):
        # One half-hour in each direction, including the first 2 s after the
        # delayed SOC. No synthetic filling or extra sample at the reload.
        obj = self.entity()
        self.fast_sample(-10, 100)
        self.added(obj)
        self.now += 1
        start = self.now
        self.fast_sample(2400, 100)
        obj._refresh(None)
        self.late_soc(1.351)
        obj._refresh(None)
        for i in range(1, 1801):
            self.now = start + i * 2
            watts = 2400 if i < 900 else -3000 if i < 1800 else -10
            self.fast_sample(watts, 70 + abs(900 - i) / 30)
            obj._refresh(None)
            if i == 900:
                previous, obj = obj, self.entity()
                obj.saved = previous.extra_restore_state_data
                self.added(obj)
                self.assertEqual(obj.extra_state_attributes["status"], "measuring")
        self.assertIsNone(obj.native_value)
        for _ in range(2):
            self.now += 2
            self.fast_sample(-10, 100)
            obj._refresh(None)
        self.assertEqual(obj.native_value, 80)
        self.assertEqual(obj._meter.last["out_kwh"], 1.2)
        self.assertEqual(obj._meter.last["in_kwh"], 1.500011)
        self.assertEqual(obj._meter.last["duration_s"], 3604)
        self.assertNotIn("interrupted_cycle", obj.extra_state_attributes)

    def test_stale_or_restored_live_sources_do_not_resume(self):
        for fault in ("stale", "restored", "cadence", "value", "driver", "device"):
            with self.subTest(fault=fault):
                obj = self.fast_discharge()
                later = self.entity()
                later.saved = obj.extra_restore_state_data
                ac = self.hass.states[self.ids[0]]
                if fault == "stale":
                    self.mod.dt_util.utcnow.return_value = datetime.fromtimestamp(self.now + 3.01, timezone.utc)
                elif fault == "restored":
                    ac.attributes["restored"] = True
                elif fault == "cadence":
                    del ac.attributes["vitapower_cadence"]
                elif fault == "value":
                    ac.state = "900"
                else:
                    setattr(later.saved, fault, "other")
                self.added(later)
                self.assertIsNone(later._meter._start)
                self.assertEqual(later._meter._out_ws, 0)
                self.assertIsNone(later.native_value)

    def test_only_in_memory_reload_with_identical_live_reports_resumes(self):
        obj = self.fast_discharge()
        saved = obj.extra_restore_state_data
        self.assertNotIn("live", saved.as_dict())
        self.mod.dt_util.utcnow.return_value = datetime.fromtimestamp(self.now + 0.2, timezone.utc)
        later = self.entity()
        later.saved = saved
        self.added(later)
        self.assertEqual(later.extra_state_attributes, obj.extra_state_attributes)
        self.now += 0.9
        self.fast_sample(-500, 98)
        later._refresh(None)
        self.assertAlmostEqual(later._meter._out_ws, 4500, places=2)
        self.assertAlmostEqual(obj._meter._out_ws, 3600, places=2)
        self.assertIsNone(later.native_value)
        # A new AC report during a reload cannot prove that none were missed.
        changed = self.entity()
        changed.saved = saved
        self.added(changed)
        self.assertEqual(changed.extra_state_attributes["status"], "waiting_full")
        self.assertEqual(changed.extra_state_attributes["interrupted_cycle"]["reason"], "reload_gap")
        self.assertEqual(changed._meter._out_ws, 0)

    def test_restart_preserves_only_diagnostic_partial_and_completed_result(self):
        self.discharge()
        self.recharge()
        obj = self.fast_discharge()
        obj._meter.last = self.m.last
        disk = obj.extra_restore_state_data.as_dict()
        # Even still-fresh matching timestamps cannot authorize a disk restore.
        for delay in (0.2, 3600):
            with self.subTest(delay=delay):
                self.mod.dt_util.utcnow.return_value = datetime.fromtimestamp(self.now + delay, timezone.utc)
                later = self.entity()
                later.saved = Mock(as_dict=lambda: disk)
                self.added(later)
                self.assertEqual(later.native_value, 79.47)
                self.assertEqual(later._meter._out_ws, 0)
                self.assertIsNone(later._meter._start)
                detail = later.extra_state_attributes["interrupted_cycle"]
                self.assertEqual(detail["measured_until"], self.now)
                self.assertEqual(detail["reason"], "restart")
                self.assertEqual(detail["out_kwh"], 0.001)
                self.assertNotIn("efficiency_pct", detail)
                self.assertEqual(later.extra_restore_state_data.as_dict()["interrupted"], detail)
        for invalid in ({"pending": {**disk["pending"], "out_kwh": 1000}},
                        {"device": "other"}, {"driver": "other"}, {"version": 0}):
            later = self.entity()
            later.saved = Mock(as_dict=lambda: {**disk, **invalid})
            self.added(later)
            self.assertNotIn("interrupted_cycle", later.extra_state_attributes)

    def test_paired_freshness_repeated_readings_and_cleanup(self):
        obj = self.entity()
        self.sample(-15, 100)
        self.added(obj)
        self.assertEqual(obj.async_on_remove.call_count, 2)
        self.assertIsNone(obj.native_value)
        self.now += 5
        self.sample(1.6, 99.6, unit="kW")
        obj._refresh(None)
        obj._refresh(None)
        self.now += 5.2
        self.sample(1.6, 99.6, unit="kW")
        obj._refresh(None)
        self.assertAlmostEqual(obj._meter._out_ws, 1600*5.2, places=3)
        self.assertEqual(obj.async_write_ha_state.call_count, 1)
        self.now += 9
        self.mod.dt_util.utcnow.return_value = datetime.fromtimestamp(self.now, timezone.utc)
        obj._refresh(None)
        self.assertEqual(obj.extra_state_attributes["status"], "source_unavailable")
        for options in [dict(skew=2), dict(unit="kWh")]:
            self.sample(700, 100, **options)
            obj._refresh(None)
            self.assertEqual(obj.extra_state_attributes["status"], "source_unavailable")
        self.sample(-10, 100)
        obj._refresh(None)
        self.assertEqual(obj.extra_state_attributes["status"], "ready")
        obj._changed(SimpleNamespace(data={"new_state": None}))
        self.assertEqual(obj.extra_state_attributes["status"], "source_unavailable")

    def test_nl_keeps_independent_ac_and_soc_timestamps(self):
        obj = self.entity()
        def step(watts, age, delay=0.9):
            self.now += delay
            self.sample(watts, 100, skew=age)
            self.hass.states[self.ids[0]].attributes["vitapower_cadence"] = "ac900_soc4500"
            obj._refresh(None)
        step(-10, 0)
        for i in range(1, 5):
            step(1000, round(self.now+0.9-self.hass.states[self.ids[1]].last_reported.timestamp(), 6))
        self.assertAlmostEqual(obj._meter._out_ws, 2700, places=2)
        step(1000, 0)
        self.assertAlmostEqual(obj._meter._out_ws, 3600, places=2)
        step(1000, 0, 4)
        self.assertEqual(obj.extra_state_attributes["status"], "source_unavailable")
        step(-10, 0)
        step(1000, 7)
        self.assertEqual(obj.extra_state_attributes["status"], "source_unavailable")

    def test_repeated_full_soc_is_not_a_new_measurement(self):
        self.discharge()
        self.feed(3000, -2400, 70, 99)
        self.m.feed(self.now, -10, 100)
        for i in range(1, 6):
            self.m.feed(self.now+i, -10, 100, fresh_soc=False)
            self.assertIsNone(self.m.last)
        self.m.feed(self.now+6, -10, 100)
        self.assertIsNotNone(self.m.last)

    def test_restore_completed_only_for_same_device(self):
        self.discharge()
        self.recharge()
        first = self.entity()
        first._meter = self.m
        self.discharge()
        self.sample(-10, 70)
        later = self.entity()
        later.saved = first.extra_restore_state_data
        self.added(later)
        self.assertEqual(later.native_value, 79.47)
        self.assertEqual(later.extra_state_attributes["status"], "waiting_full")
        for key, bad in [("min_soc", 90), ("out_kwh", 100), ("efficiency_pct", 101),
                         ("duration_s", 4), ("ended_at", self.now+1), ("in_kwh", float("nan"))]:
            other = self.entity()
            other.saved = first.extra_restore_state_data
            other.saved.result = {**other.saved.result, key: bad}
            self.added(other)
            self.assertIsNone(other.native_value)
        wrong = self.entity()
        wrong.saved = first.extra_restore_state_data
        wrong.saved.device = "another"
        self.added(wrong)
        self.assertIsNone(wrong.native_value)


if __name__ == "__main__":
    unittest.main()
