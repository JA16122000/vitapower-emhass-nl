"""Regression tests for the physical templates at a direct selector edge."""
from datetime import datetime, timezone
import unittest

import test_control as control


def dt(at):
    return datetime.fromtimestamp(at, timezone.utc)


class HouseTransition(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        control.PackageTest.setUpClass()
        seq = control.PackageTest.package["script"]["vp_apply_control"]["sequence"]
        cls.dispatch = next(step["if"][0]["value_template"] for step in seq if any(
            action.get("action") == "number.set_value" and action["data"]["value"] == "{{ desired }}"
            for action in step.get("then", [])))

    def setUp(self):
        f = self.f = control.CommissioningTest()
        f.setUp()
        self.row, self.op = f.prepare_nom()
        self.s = f.states
        self.t = f.now_s
        self.change = self.t - 0.3
        self.origin = self.t - 28
        self.writer = self.s[f.hw["writer_number"]]
        self.ack = self.s["sensor.vp_confirmed_setpoint"]
        self.grid = self.s["sensor.vp_grid_power"]
        self.ac = self.s["sensor.vp_battery_power"]
        self.select = self.s["input_select.vp_mode"]
        self.plan = self.s["sensor.vp_plan"].attributes
        self.row.update(power_w=-652, band="high")
        self.op.update(recovery_w=0,discharge_watch={"status":"ok"})
        for key, value in (("input_select.vp_netverkoop", "Alleen met knop"),
                           ("input_boolean.vp_calibration_hold", "off"),
                           ("binary_sensor.vp_dispatch_confirmed", "on"),
                           ("input_number.vp_app_discharge_limit_w", 3680),
                           ("input_number.vp_app_charge_limit_w", 3200)):
            f.add(key, value)
            self.s[key].last_changed = dt(self.t-38)
        for entity in (self.writer, self.ack):
            entity.state = "-650"
            entity.last_changed = dt(self.t-16)
        self.ack.attributes.update(dispatch_target_pct=15.2)
        self.grid.state = "0"
        self.ac.state = "651"
        self.s["sensor.vp_grid_current"].state = "0.12"
        self.env = control.control_environment(
            states=self.s, state_attr=self.s.attr, is_state=lambda eid, val: self.s(eid) == val,
            integration_entities=lambda domain: f.status_entities if domain == "vitapower_setup" else [],
            device_id=lambda eid: None, config_entry_id=lambda eid: "setup_entry" if eid == f.status_id else None,
            config_entry_attr=lambda entry, key: f.entry_info[key] if entry == "setup_entry" else None)
        self.status = control.as_function(self.env.get_template("vitapower_control.jinja").module.control_status)
        self.edge("Automatisch", "NOM")

    def edge(self, before, after):
        self.select.state = after
        self.select.last_changed = dt(self.change)
        self.s["sensor.vp_bediening"].last_reported = dt(self.t)
        self.op["house_transition"] = dict(from_mode=before,from_ts=self.origin,to_mode=after,to_ts=self.change)
        self.writer.attributes["house_dispatch"] = dict(mode=before,since=self.origin,watts=-650)
        if before == "NOM" and after == "Automatisch":
            self.op.update(nom_return_from_ts=self.origin,return_to_auto_ts=self.change)

    def actual(self, *, check=False):
        return self.f.current(self.f.hw,self.t,physical=True,check_wait=check)

    def permitted(self, watts, plan=None):
        return self.f.permitted(self.f.hw,self.t,self.select.state,
                                plan or self.plan["solve_started_at"],watts,self.t,
                                intent=self.f.manual_intent(self.select.state))

    def write_due(self):
        return self.env.from_string(self.dispatch).render(
            hw=self.f.hw,desired=-650,mode=self.select.state,retry_age=0.1,now_s=self.t).strip().lower()

    def test_equal_watts_need_one_new_grant_then_normal_nom(self):
        for before in ("Automatisch","Ontladen"):
            self.edge(before, "NOM")
            self.assertEqual(self.actual(),-650)
            self.assertTrue(self.permitted(-650))
            self.assertFalse(self.permitted(0))
            self.assertEqual(self.write_due(), "true")
            # The HA numeric state remains unchanged across an equal write.
            self.writer.attributes["house_dispatch"].update(mode="NOM",since=self.change)
            self.assertEqual(self.write_due(), "false")
            self.assertEqual(self.actual(),-650)
            self.grid.state = "310"
            self.s["sensor.vp_grid_current"].state = "1.5"
            self.assertEqual(self.actual(),-650)
            self.grid.state = "0"
            self.ack.attributes.update(source_reported_ts=self.t-0.1)
            self.assertEqual(self.actual(),-650)
            self.ack.attributes.update(source_reported_ts=self.t-1)

    def test_first_trim_is_already_verified_while_normalization_catches_up(self):
        self.ac.state = "649"
        self.assertEqual(self.actual(),-640)
        self.writer.state = "-640"
        self.writer.last_changed = dt(self.t-0.1)
        self.writer.attributes["house_dispatch"].update(mode="NOM",since=self.change,watts=-640)
        self.assertEqual(self.actual(),-640)
        self.assertFalse(self.permitted(0))
        self.assertFalse(self.permitted(-650))
        self.writer.attributes["house_dispatch"]["watts"] = -650
        self.assertEqual(self.actual(),0)
        self.writer.attributes["house_dispatch"]["watts"] = -640
        self.ack.state = "650"
        self.assertEqual(self.actual(),0)
        self.ack.state = "-640"
        self.ack.attributes.update(source_reported_ts=self.t-0.05)
        self.assertEqual(self.actual(),-640)

    def test_entry_can_shrink_but_cannot_reverse_or_increase(self):
        self.s["sensor.vp_grid_current"].state = "6.0"
        self.grid.state = "1000"
        self.assertEqual(self.actual(),-650)
        self.assertFalse(self.permitted(-1650))
        self.s["input_number.vp_app_discharge_limit_w"].state = "490"
        self.assertEqual(self.actual(),-490)
        self.grid.state = "-1000"
        self.assertEqual(self.actual(),0)
        self.assertFalse(self.permitted(-490))
        self.assertFalse(self.permitted(300))

    def test_no_inheritance_from_another_mode_or_lease(self):
        edge = self.op["house_transition"]
        ack = self.writer.attributes["house_dispatch"]
        for item, key, wrong in ((edge,"from_mode","Verkopen"),(edge,"to_mode","Ontladen"),
                                 (edge,"to_ts",self.change-1),(edge,"from_ts",self.origin-1),
                                 (ack,"watts",-600),(ack,"mode","NOM"),(ack,"since",self.origin-1),
                                 (self.op,"house_transition",None),(self.writer.attributes,"house_dispatch",None),
                                 (self.op,"recovery_w",400),(self.op,"ev_limit_w",1000),
                                 (self.op,"discharge_watch",{"status":"blocked"})):
            old,item[key] = item[key],wrong
            with self.subTest(key=key,wrong=wrong):
                self.assertEqual(self.actual(),0)
                self.assertFalse(self.permitted(-650))
            item[key] = old
        self.change = self.t-5
        self.edge("Automatisch","NOM")
        self.assertEqual(self.actual(),0)

    def test_return_never_uses_an_old_plan_to_renew_power(self):
        self.edge("NOM","Automatisch")
        self.assertEqual(self.actual(),0)
        self.assertEqual(self.actual(check=True),"wacht_op_huisplan")
        self.assertFalse(self.permitted(0))
        self.assertFalse(self.permitted(-650))
        diag = self.status(self.f.hw,self.t)
        self.assertEqual((diag["activity"],diag["reason"],diag["proposed_w"]),
                         ("Wachten","wacht_op_huisplan",None))
        self.assertEqual(diag["requested_w"],-650)
        old = self.plan["solve_started_at"]
        stamp = dt(self.t-0.1).isoformat()
        self.plan.update(solve_started_at=stamp,generated_at=stamp)
        self.assertEqual(self.actual(check=True),-650)
        self.assertTrue(self.permitted(-650))
        self.assertFalse(self.permitted(-650,old))
        self.row["power_w"] = 0
        self.assertEqual(self.actual(check=True),0)
        self.assertTrue(self.permitted(0))

    def test_timeout_and_loss_of_headroom_stop_the_wait(self):
        self.edge("NOM","Automatisch")
        for entity,value in ((self.ac,"604"),(self.grid,"-10"),(self.ack,"-640"),
                             (self.s["input_number.vp_app_discharge_limit_w"],"640"),
                             (self.s["sensor.vp_soc"],"15.2"),
                             (self.s[self.f.hw["discharge_ac_limit"]],"500"),
                             (self.s["input_select.vp_netverkoop"],"Automatisch na koken")):
            old,entity.state = entity.state,value
            with self.subTest(value=value):
                self.assertEqual(self.actual(check=True),0)
                self.assertTrue(self.permitted(0))
            entity.state = old
        self.change = self.t-1.5
        self.edge("NOM","Automatisch")
        self.assertEqual(self.actual(check=True),0)
        self.assertTrue(self.permitted(0))

    def test_manual_return_holds_without_renewing_then_trims_once(self):
        self.edge("Ontladen","Automatisch")
        self.grid.state = "-16"
        self.ac.state = "649"
        self.writer.last_changed = self.ack.last_changed = dt(self.t-7)
        old = self.plan["solve_started_at"]
        self.assertEqual(self.actual(),0)
        self.assertEqual(self.actual(check=True),"wacht_op_huisplan")
        for w in (0,-650,-630):
            self.assertFalse(self.permitted(w))
        self.assertEqual(self.status(self.f.hw,self.t)["activity"],"Wachten")
        stamp = dt(self.t-0.1).isoformat()
        self.plan.update(solve_started_at=stamp,generated_at=stamp)
        self.assertFalse(self.permitted(-630,old))
        self.assertEqual(self.actual(),-630)
        self.assertTrue(self.permitted(-630))
        self.assertFalse(self.permitted(-650))
        self.assertFalse(self.permitted(0))
        app = self.s["input_number.vp_app_discharge_limit_w"]
        app.state = "427"
        self.assertEqual(self.actual(),-420)
        self.assertFalse(self.permitted(-630))
        app.state = "unavailable"
        self.assertEqual(self.actual(),0)
        app.state = "3680"
        self.writer.state = self.ack.state = "-630"
        self.writer.last_changed = self.ack.last_changed = dt(self.t-0.05)
        self.writer.attributes["house_dispatch"].update(mode="Automatisch",since=self.change,watts=-630)
        # A newer AC sample can already describe the trim while the P1
        # telegram still describes the previous discharge.
        self.t += 0.6
        self.ack.attributes.update(source_reported_ts=self.t-0.5)
        self.ac.state = "630"
        self.ac.attributes.update(source_reported_ts=self.t-0.1)
        self.assertEqual(self.actual(),-630)
        self.row.update(power_w=0)
        self.assertEqual(self.actual(),0)

    def test_manual_wait_has_no_margin_on_limits_or_telemetry(self):
        self.edge("Ontladen","Automatisch")
        self.grid.state = "-25"
        self.ac.state = "650"
        self.assertEqual(self.actual(check=True),"wacht_op_huisplan")
        for item,field,bad in (
                (self.grid.__dict__,"state","-26"), (self.ac.__dict__,"state","649"),
                (self.s["input_number.vp_app_discharge_limit_w"].__dict__,"state","649"),
                (self.s[self.f.hw["discharge_ac_limit"]].__dict__,"state","649"),
                (self.s["sensor.vp_grid_current"].__dict__,"state","25"),
                (self.s["sensor.vp_soc"].__dict__,"state","15.2"),
                (self.ack.attributes,"dispatch_target_pct",14),
                (self.ack.attributes,"source_reported_ts",self.t-9),
                (self.writer.attributes["house_dispatch"],"mode","NOM"),
                (self.op["house_transition"],"from_ts",self.origin-1),
                (self.op,"recovery_w",200), (self.op,"ev_limit_w",500),
                (self.op,"nom_return_from_ts",self.origin),
                (self.op,"return_to_auto_ts",self.change)):
            with self.subTest(field=field,bad=bad):
                old = item.get(field)
                item[field] = bad
                self.assertIsNone(self.actual(check=True))
                self.assertIsNone(self.actual())
                self.assertFalse(self.permitted(0))
                item[field] = old
        self.change = self.t-1.5
        self.edge("Ontladen","Automatisch")
        self.assertIsNone(self.actual(check=True))
        self.assertIsNone(self.actual())
        self.assertFalse(self.permitted(0))

    def test_manual_return_respects_new_plan_and_loss_of_the_old_one(self):
        self.edge("Ontladen","Automatisch")
        self.assertEqual(self.actual(check=True),"wacht_op_huisplan")
        self.row.update(power_w=0)
        self.assertIsNone(self.actual(check=True))
        self.row.update(power_w=-650)
        stamp = dt(self.t-0.1).isoformat()
        self.plan.update(solve_started_at=stamp,generated_at=stamp)
        self.assertEqual(self.actual(),-650)
        self.assertTrue(self.permitted(-650))
        self.row.update(power_w=0)
        self.assertEqual(self.actual(),0)
        self.assertTrue(self.permitted(0))

    def test_skew_loss_of_control_and_direction_change(self):
        for before,after in [("Automatisch","NOM"),("NOM","Automatisch")]:
            self.edge(before,after)
            for entity,value in (("sensor.vp_battery_power",self.t-2.4),
                                 ("sensor.vp_confirmed_setpoint",self.t-9)):
                a = self.s[entity].attributes
                old,a["source_reported_ts"] = a["source_reported_ts"],value
                for channel in ("grid_power","grid_current","voltage"):
                    self.s["sensor.vp_"+channel].attributes["source_reported_ts"] = self.t-0.1
                self.assertEqual(self.actual(check=True),0)
                a["source_reported_ts"] = old
            self.s[self.f.hw["battery_fault"]].state = "on"
            self.assertIsNone(self.actual(check=True))
            self.s[self.f.hw["battery_fault"]].state = "off"
            self.s["input_boolean.vp_remote_owned"].state = "off"
            self.assertNotEqual(self.actual(check=True),"wacht_op_huisplan")
            self.assertFalse(self.permitted(-650))
            self.s["input_boolean.vp_remote_owned"].state = "on"
