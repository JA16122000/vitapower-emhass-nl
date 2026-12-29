"""Use the actual meter triggers and renewal veto with synthetic HA states."""
from datetime import datetime, timezone
from types import SimpleNamespace
import unittest

from test_control import StateMap, as_function, control_environment
from test_p1_recovery import package


class ResponseWake(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = 1800000000 + 300
        cls.s = StateMap()
        env = control_environment(states=cls.s, state_attr=cls.s.attr, now=lambda: cls.at(0))
        meters = package("meters")["template"][0]
        cls.triggers = {x["id"]: env.from_string(x["value_template"]) for x in meters["triggers"]
                        if x.get("id") in ("power_step", "auto_feedback", "nom_feedback")}
        cls.frame = env.from_string(meters["sensor"][-1]["attributes"]["regulation_frame"])
        cls.block = staticmethod(as_function(env.get_template("vitapower_control.jinja").module.renewal_overlap))

    @classmethod
    def at(cls, offset):
        return datetime.fromtimestamp(cls.t + offset, timezone.utc)

    def add(self, name, value, age=0, **attrs):
        x = self.s[name] = SimpleNamespace(state=str(value), attributes=attrs,
            last_changed=self.at(-age), last_reported=self.at(-age))
        return x

    def setUp(self):
        self.s.clear()
        self.mode = self.add("input_select.vp_mode", "Automatisch")
        for key in ("control_enabled", "remote_owned", "control_paused"):
            self.add("input_boolean.vp_"+key, "off" if key == "control_paused" else "on")
        self.add("sensor.vp_p1_status", "ok")
        self.add("binary_sensor.vp_dispatch_confirmed", "on")
        self.track = self.add("sensor.vp_peak_tracking", 800, 4)
        self.raw, self.mirror = {}, {}
        for key, w, unit in (("grid_power", 1766, "W"), ("voltage", 230, "V"),
                             ("grid_current", 7.7, "A"), ("battery_power", 799, "W"),
                             ("confirmed_setpoint", -800, "W")):
            name = "sensor.src_" + key
            sign = -1 if key == "confirmed_setpoint" else 1
            self.raw[key] = self.add(name, w*sign, .1, unit_of_measurement=unit)
            self.mirror[key] = self.add("sensor.vp_" + key, w, 1, unit_of_measurement=unit,
                source_reported_ts=self.t-1, source_entity=name, source_polarity=sign)

    def fires(self, name="power_step"):
        return self.triggers[name].render().strip() == "True"

    def test_constant_residual_wakes_once_on_first_complete_pair(self):
        self.assertTrue(self.fires())
        self.track.last_changed = self.at(-3.29)
        self.assertFalse(self.fires())
        self.track.last_changed = self.at(-4)
        for key in self.raw:
            if key == "confirmed_setpoint":
                continue
            src = self.raw[key]
            src.last_reported = self.at(-1)
            self.assertFalse(self.fires(), key)
            src.last_reported = self.at(-.1)
            src.attributes["restored"] = True
            self.assertFalse(self.fires(), key)
            del src.attributes["restored"]
        self.raw["voltage"].last_reported = self.at(-.16)
        self.assertFalse(self.fires())
        self.raw["voltage"].last_reported = self.at(-.1)
        for item in self.mirror.values():
            item.attributes["source_reported_ts"] = self.t-.1
        self.assertFalse(self.fires())

    def test_idle_import_and_nom_need_their_own_trackers(self):
        self.mirror["confirmed_setpoint"].state = "0"
        self.assertFalse(self.fires())
        self.add("binary_sensor.vp_idle_import", "on", 4)
        self.assertTrue(self.fires())
        self.mode.state = "NOM"
        self.mirror["confirmed_setpoint"].state = "-800"
        self.assertFalse(self.fires())
        proof = dict(anchor=self.t-4, first=self.t-2, watts=-800)
        self.s["sensor.vp_p1_status"].attributes["nom_tracking"] = proof
        self.assertTrue(self.fires())
        proof["watts"] = -801
        self.assertFalse(self.fires())

    def test_do_not_create_periodic_or_unowned_wakeups(self):
        self.assertTrue(self.fires())
        for name in ("input_boolean.vp_remote_owned", "binary_sensor.vp_dispatch_confirmed",
                     "input_boolean.vp_control_enabled", "sensor.vp_p1_status",
                     "sensor.vp_peak_tracking", "sensor.vp_confirmed_setpoint"):
            value = self.s[name].state
            self.s[name].state = "unavailable"
            self.assertFalse(self.fires(), name)
            self.s[name].state = value
        self.mode.state = "Verkopen"
        self.assertFalse(self.fires())
        self.mode.state = "Automatisch"
        self.track.last_changed = self.at(-30)
        self.assertFalse(self.fires())
        self.raw["grid_power"].state = "500"
        self.assertTrue(self.fires())  # The ordinary reduction is still immediate.

    def test_auto_edges_never_generate_a_control_frame(self):
        def edge():
            return self.fires("auto_feedback")
        self.raw["confirmed_setpoint"].state = "1200"
        self.assertFalse(edge())  # Unpublished P1 changes take priority.
        for key in ("grid_power", "voltage", "grid_current"):
            self.raw[key].last_reported = self.at(-1)
        self.assertTrue(edge())
        self.assertFalse(self.fires("nom_feedback"))
        self.assertEqual(self.frame.render(trigger=dict(id="auto_feedback")).strip(), "None")
        self.raw["confirmed_setpoint"].state = "800"
        self.assertFalse(edge())
        self.raw["battery_power"].state = "754"
        self.assertTrue(edge())
        self.raw["battery_power"].attributes["restored"] = True
        self.assertFalse(edge())
        self.raw["battery_power"].attributes.clear()
        self.raw["battery_power"].attributes["unit_of_measurement"] = "W"
        self.mode.state = "NOM"
        self.assertFalse(edge())
        self.assertTrue(self.fires("nom_feedback"))

    def prepare_renewal(self):
        hw = dict(writer_number="number.vp", writer_select="select.vp", remote_option="on",
                  remote_active="binary_sensor.vp_remote")
        self.add("number.vp", -800, 10, driver="VitaPower NL 0.6.24")
        self.add("select.vp", "on")
        self.add("binary_sensor.vp_remote", "on", 3)
        self.add("sensor.vp_bediening", "auto", active=False)
        self.add("input_select.vp_netverkoop", "Alleen met knop")
        self.plan = self.at(-140).isoformat()
        self.add("sensor.vp_plan", "ready", valid_until=self.at(600), solve_started_at=self.plan)
        self.add("automation.vp_vernieuw_kwartierplan", "on", current=1)
        self.add("input_datetime.vp_control_last_retry", "on", timestamp=self.t-5.06)
        self.note = dict(reason="periodiek", requested_at=self.at(-.27).isoformat())
        self.add("sensor.vp_regelstatus", "Ontladen", last_plan_request=self.note, planned_intent="ontladen")
        self.args = dict(hw=hw, assessed=self.t-.06, mode="Automatisch", plan_id=self.plan,
                         desired=-800, now_s=self.t)

    def test_first_identical_renewal_skipped_only_during_periodic_refresh(self):
        self.prepare_renewal()
        self.assertTrue(self.block(**self.args))
        for overrides in (dict(desired=-810), dict(desired=-790), dict(desired=0), dict(desired=500),
                          dict(mode="NOM"), dict(mode="Verkopen"), dict(mode="Ontladen"),
                          dict(assessed=self.t-.1), dict(assessed=self.t+.94, now_s=self.t+1),
                          dict(plan_id=self.at(-123))):
            self.assertFalse(self.block(**(self.args | overrides)), overrides)
        self.note.update(reason="reserve")
        self.assertFalse(self.block(**self.args))
        self.note.update(reason="periodiek", requested_at=self.at(-2))
        self.assertFalse(self.block(**self.args))

    def test_uncertain_or_changed_feedback_never_skips_a_renewal(self):
        self.prepare_renewal()
        for name, value in (("sensor.vp_grid_power", "-766"), ("sensor.vp_battery_power", "754"),
                            ("sensor.vp_confirmed_setpoint", "-790"), ("binary_sensor.vp_remote", "off"),
                            ("sensor.vp_p1_status", "unknown"), ("number.vp", "-750"),
                            ("select.vp", "auto"), ("binary_sensor.vp_dispatch_confirmed", "off")):
            prior = self.s[name].state
            self.s[name].state = value
            self.assertFalse(self.block(**self.args), name)
            self.s[name].state = prior
        for name, attr, value in (("sensor.vp_bediening", "active", True),
                                  ("sensor.vp_plan", "valid_until", self.at(20)),
                                  ("automation.vp_vernieuw_kwartierplan", "current", 0),
                                  ("sensor.vp_confirmed_setpoint", "source_reported_ts", self.t-6),
                                  ("sensor.vp_regelstatus", "last_plan_request", None)):
            before = self.s[name].attributes[attr]
            self.s[name].attributes[attr] = value
            self.assertFalse(self.block(**self.args), name)
            self.s[name].attributes[attr] = before
        self.assertTrue(self.block(**self.args))
