"""Replay loss, simultaneous recovery and bad combinations without any I/O."""

import unittest
from datetime import datetime, timezone

import yaml

import test_control


def package(name):
    class Loader(yaml.SafeLoader):
        pass

    Loader.add_constructor("!include", lambda loader, node: loader.construct_scalar(node))
    return yaml.load((test_control.RELEASE / f"packages/vitapower_{name}.yaml").read_text("utf-8"), Loader)


def assert_regular_writes(case, regulate):
    action, = regulate["actions"]
    case.assertEqual(set(action), {"action", "data"})
    case.assertEqual(action["action"], "script.vp_apply_control")
    data = test_control.control_environment().from_string(action["data"])
    for tick in ("nom", "normal", "p1_lost", "p1_recovered", "power_step", "load_step",
                 "new_plan", "new_command", "other"):
        case.assertEqual(data.render(trigger=dict(id=tick)).strip(), "{}")
    case.assertEqual(data.render().strip(), "{}")


def dt(t):
    return datetime.fromtimestamp(t, timezone.utc)


class P1RecoveryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        f = cls.f = test_control.CommissioningTest()
        f.setUp()
        env = test_control.control_environment(states=f.states, state_attr=f.states.attr,
                                               now=lambda: dt(f.now_s))
        control = package("control")
        p1 = next(s for group in control["template"] for s in group.get("sensor", [])
                  if s["default_entity_id"] == "sensor.vp_p1_status")
        cls.render = env.from_string(p1["state"])
        cls.normalized = staticmethod(test_control.as_function(
            env.get_template("vitapower_control.jinja").module.p1))
        triggers = package("meters")["template"][0]["triggers"]
        cls.retry_trigger = env.from_string(next(t["value_template"] for t in triggers
                                                if t["trigger"] == "template"))
        cls.regulate = next(a for a in control["automation"] if a["id"] == "vp_bundle_regulate")

    def setUp(self):
        f = self.f
        f.states[f.hw["writer_number"]].attributes["driver"] = "VitaPower NL 0.6.6"
        f.add("sensor.vp_p1_status", "ok")
        self.normal = []
        self.raw = []
        for i, (channel, value, unit) in enumerate([("grid_power", 413, "W"), ("voltage", 236, "V"),
                                                    ("grid_current", 1.75, "A")]):
            eid, src = f"sensor.vp_{channel}", f"sensor.p1_{i}"
            f.add(src, value, unit)
            f.add(eid, value, unit, source_reported_ts=f.now_s-1, source_entity=src)
            self.normal.append(f.states[eid])
            self.raw.append(f.states[src])

    def status(self):
        status = self.render.render(hw=self.f.hw).strip()
        sample = self.normalized(self.f.hw, self.f.now_s)
        self.assertEqual(status == "ok", sample is not None)
        self.f.states["sensor.vp_p1_status"].state = status
        return status

    def retry(self):
        return self.retry_trigger.render().strip().lower() == "true"

    def test_age_limits_cannot_be_stretched_by_changing_only_one_clock(self):
        for age, driver in ((5, "VitaPower NL 0.6.6"), (10, "Andere driver")):
            self.f.states[self.f.hw["writer_number"]].attributes["driver"] = driver
            for n in self.normal:
                n.attributes["source_reported_ts"] = self.f.now_s - age
                n.last_reported = dt(self.f.now_s - age)
            self.assertEqual(self.status(), "ok")
            self.normal[1].attributes["source_reported_ts"] -= 0.01
            self.assertIn("V brontijd", self.status())
            self.normal[1].attributes["source_reported_ts"] += 0.01
            self.normal[2].last_reported = dt(self.f.now_s - age - 0.01)
            self.assertIn("A HA-tijd" if age == 5 else "ok", self.status())

    def test_loss_then_recovery_only_after_complete_new_set(self):
        self.assertEqual(self.status(), "ok")
        for n in self.normal:
            n.state = "unknown"
        self.assertEqual(self.status(), "W ontbreekt, V ontbreekt, A ontbreekt")
        for raw in self.raw:
            self.assertFalse(self.retry())
            raw.last_reported = dt(self.f.now_s - 0.1)
        self.assertTrue(self.retry())
        self.assertIsNone(self.normalized(self.f.hw, self.f.now_s))  # no bypass
        for n, r in zip(self.normal, self.raw):
            n.state = r.state
            n.attributes["source_reported_ts"] = r.last_reported.timestamp()
        self.assertFalse(self.retry())
        self.assertEqual(self.status(), "ok")
        for raw in self.raw:
            raw.last_reported = dt(self.f.now_s)
        self.assertFalse(self.retry())  # silent in normal operation
        self.assertIn(dict(trigger="state", entity_id="sensor.vp_p1_status", to="ok", id="p1_recovered"),
                      self.regulate["triggers"])
        assert_regular_writes(self, self.regulate)
        self.assertIn(dict(condition="state", entity_id="input_boolean.vp_control_paused", state="off"),
                      self.regulate["conditions"])

    def test_retry_rejects_missing_mixed_restored_future_or_silent_reports(self):
        self.normal[0].state = "unknown"
        self.assertIn("W ontbreekt", self.status())
        for r in self.raw:
            r.last_reported = dt(self.f.now_s)
        for age in (-1, 0.7, 6):
            self.raw[0].last_reported = dt(self.f.now_s - age)
            self.assertFalse(self.retry())
        self.raw[0].last_reported = dt(self.f.now_s)
        self.raw[0].attributes["restored"] = True
        self.assertFalse(self.retry())
        self.raw[0].attributes.clear()
        self.raw[2].state = "unavailable"
        self.assertFalse(self.retry())
        self.normal[1].attributes.pop("source_entity")
        self.assertFalse(self.retry())

    def test_reasons_for_incoherent_reports(self):
        w, v, a = self.normal
        v.attributes["source_reported_ts"] -= 0.61
        self.assertIn("0,6", self.status())
        v.attributes["source_reported_ts"] = w.attributes["source_reported_ts"]
        v.state = "206"
        self.assertIn("207", self.status())
        v.state = "230"
        w.state = "3200"
        self.assertIn("past niet", self.status())
        a.state = "101"
        self.assertIn("meetbereik", self.status())
        a.attributes["unit_of_measurement"] = "mA"
        self.assertIn("eenheid", self.status())


if __name__ == "__main__":
    unittest.main()
