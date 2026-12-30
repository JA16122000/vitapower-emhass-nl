"""Replay the low-reserve observation and the HA command lifetime without I/O."""
import importlib.util
import sys
import types
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1] / "custom_components/vitapower_setup"
Q = 1798288200 // 900 * 900
NOW = Q + 450


def load(name):
    spec = importlib.util.spec_from_file_location("panel_fixture."+name, ROOT/(name+".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


r = load("reserve")


def iso(t):
    return datetime.fromtimestamp(t, UTC).isoformat()


def rows(q=Q, when=2):
    return [dict(start=iso(q+i*900), end=iso(q+(i+1)*900), power_w=800 if i == when else 0,
                 lookahead=True, price=.11 if i == when else .27, export_price=.09)
            for i in range(6)]


class DischargeWatchTest(unittest.TestCase):
    def setUp(self):
        self.watch = r.DischargeWatch()

    def sample(self, t, ack=-2580, ac=-15, grid=574, auto=True, allowed=True,
               valid=True, reset=False, guard_floor=False, **other):
        v = dict(ta=t, tc=t, tg=t, ac=ac, grid=grid, ack=ack, soc=20.4, ack_target=15.2)
        v.update(other)
        return self.watch.observe(t, v, auto=auto, allowed=allowed, valid=valid, reset=reset, guard_floor=guard_floor)

    def wait(self):
        for t in range(26):
            a = self.sample(t, ack=-2580 if t < 16 else -540)
            self.assertEqual(a["fault"], t >= 20)
        self.assertEqual(a["status"], "retry_wait")
        self.assertEqual(a["requested_w"], 540)

    def retry(self):
        self.wait()
        for t in range(26, 42):
            a = self.sample(t, ack=0)
            self.assertEqual(a["status"], "retry_wait" if t < 41 else "retry")
        self.assertEqual(a["attempts"], 0)

    def test_recovery_requires_two_physical_samples(self):
        self.retry()
        self.assertEqual(self.sample(42, -300, 298)["status"], "retry")
        self.assertEqual(self.sample(42, -300, 298)["status"], "retry")
        a = self.sample(43, -300, 297)
        self.assertEqual((a["status"], a["recovered"], a["events"]), ("ok", 1, 1))
        self.assertFalse(a["fault"])

    def test_no_loop_if_inverter_remains_idle(self):
        self.retry()
        for t in range(42, 500):
            a = self.sample(t, ack=-300 if t < 74 else 0)
        self.assertEqual((a["status"], a["attempts"], a["failed"]), ("blocked", 1, 1))
        self.assertEqual(self.sample(500, 200, -190)["status"], "idle")

    def test_short_recovery_cannot_rearm_a_retry_loop(self):
        for duration in (2, 59, 62):
            self.setUp()
            self.retry()
            for t in (42, 43):
                self.sample(t, -300, 297)
            for t in range(44, 44+duration):
                self.sample(t, -650, 642)
            for t in range(44+duration, 70+duration):
                a = self.sample(t)
            self.assertEqual(a["attempts"], 1)
            self.assertEqual(a["status"], "blocked" if duration < 61 else "retry_wait")

    def test_no_retry_without_rest_or_fresh_ack(self):
        self.wait()
        for t in range(26, 59):
            a = self.sample(t, ack=0, tc=24)
        self.assertEqual((a["status"], a["attempts"]), ("retry_wait", 0))

    def test_interruption_is_not_a_second_start_or_a_failed_discharge(self):
        self.retry()
        self.assertEqual(self.sample(42, -180)["retry_limit_w"], 180)
        for t in range(43, 55):
            a = self.sample(t, ack=0 if t%2 else -180)
            self.assertEqual((a["status"], a["attempts"], a["interrupted"], a["failed"]),
                             ("blocked", 1, 1, 0))

    def test_wait_for_fresh_inputs_and_current_house_plan(self):
        self.wait()
        self.assertEqual(self.sample(31, ack=0)["status"], "retry_wait")
        for t in range(32, 80):
            a = self.sample(t, ack=0, allowed=t!=48, grid=60)
            self.assertEqual(a["status"], "retry_wait")
        self.assertEqual(self.sample(80, ack=0)["status"], "retry")

    def test_eligibility_must_be_continuous(self):
        for kw in (dict(auto=False), dict(allowed=False), dict(ac=-2200)):
            self.setUp()
            for t in range(27):
                self.sample(t, **kw)
            for t in range(27, 52):
                self.assertEqual(self.sample(t)["status"], "stalled")
            self.assertEqual(self.sample(52)["status"], "retry_wait")

    def test_last_step_holds_original_floor_across_zero_and_missing_measurements(self):
        for target in (15.2, 20):
            self.setUp()
            for t in range(21):
                a = self.sample(t, ack=-610, ac=-15, grid=611, allowed=False, guard_floor=True,
                                ack_target=target, soc=target+.4)
                self.assertEqual(a["status"], "pending" if t < 20 else "near_floor")
            for t in range(21, 155):
                a = self.sample(t, ack=0, ack_target=target+.4, soc=target+.4, allowed=False,
                                guard_floor=True, valid=not 65 <= t <= 78)
                self.assertEqual((a["status"], a["attempts"], a["target_pct"], a["requested_w"]),
                                 ("near_floor", 0, target, 610))
            for t in (155, 156):
                a = self.sample(t, ack=200, ac=-184, soc=target+.8, ts=155)
                self.assertEqual(a["status"], "near_floor")
            self.assertEqual(self.sample(157, ack=0, soc=target+.8, ts=157)["status"], "idle")

    def test_floor_change_requires_full_new_observation_and_lower_plan_requires_rest(self):
        for t in range(42):
            a = self.sample(t, allowed=False, guard_floor=True, ack_target=15.2 if t < 21 else 20)
            self.assertEqual(a["status"], "pending" if t < 20 else "stalled" if t < 41 else "near_floor")
        self.assertEqual(self.sample(42, ack=0, minimum=20)["status"], "near_floor")
        for t in range(43, 60):
            a = self.sample(t, ack=0, minimum=15)
            self.assertEqual(a["status"], "retry_wait" if t < 59 else "retry")
        for t in (60, 61):
            a = self.sample(t, ack=-300, ac=296)
        self.assertEqual((a["status"], a["attempts"], a["held_floor_pct"]), ("ok", 1, 20))

    def test_diagnostic_only_when_floor_guard_disabled_or_manual_or_export(self):
        for kw in (dict(auto=False), dict(allowed=False, ack_target=20), dict(grid=-90)):
            self.setUp()
            for t in range(70):
                a = self.sample(t, **kw)
            self.assertEqual((a["status"], a["attempts"]), ("stalled", 0))

    def test_no_evidence_from_repeated_ac_or_missing_p1_or_charging(self):
        for kw in (dict(ta=0), dict(valid=False), dict(ack=None), dict(ack=1800, ac=-1800)):
            self.setUp()
            for t in range(70):
                a = self.sample(t, **kw)
            self.assertFalse(a["fault"])
        self.assertEqual(self.sample(70, -600, 0)["status"], "pending")
        self.assertEqual(self.sample(71, -600, 587)["status"], "ok")

    def test_abort_retry_when_plan_or_grid_changes(self):
        for kw in (dict(allowed=False), dict(grid=-150), dict(ack=-310)):
            self.setUp()
            self.retry()
            self.assertEqual(self.sample(42, **kw)["status"], "blocked")
            self.assertEqual(self.sample(43, reset=True)["status"], "idle")


class ChargeWatchTest(unittest.TestCase):
    def setUp(self):
        self.watch = r.ChargeWatch()

    def point(self, sec, ac, soc=15.2, ack=1720, target=15.6, command="one", age=0):
        return self.watch.observe(NOW+sec+age, NOW+sec, ac, soc, ack, target, "manual", command)

    def test_taper_steps_clip_to_ack_and_never_round_up(self):
        for soc, wanted in [(14, 1720), (14.4, 1000), (14.8, 500), (15.2, 250),
                            (15.6, None), (16, None)]:
            for ack in (100, 250, 350, 500, 710, 1000, 1720):
                shadow = self.watch.shadow("manual", 15.6, soc, ack)
                self.assertEqual(shadow["proposed_w"], None if wanted is None else min(wanted, ack))
                self.assertEqual(shadow["confirmed_w"], ack)
        for target in (None, False, float("nan"), 0, 110):
            shadow, _ = self.point(1, -800, target=target)
            self.assertEqual(shadow["status"], "target_unknown")
            self.assertNotIn("proposed_w", shadow)

    def test_replay_short_rest_at_last_step_then_real_end(self):
        # Representative source report offsets. No new time from repeated
        # publication of the same measurement. No 10 s filter on observation.
        for t, ac in [(0,-134), (.903,-38), (2.741,-20), (3.607,-14), (5.410,-13),
                      (6.330,-16), (8.482,-15), (8.482,-15), (8.615,-290), (10.439,-828)]:
            shadow, dips = self.point(t, ac)
            self.assertEqual(shadow["proposed_w"], 250)
            if t == .903:
                first = dips
        self.assertEqual((dips["count"],dips["resumed"]),(1,1))
        self.assertEqual(dips["last"]["duration_s"], 7.712)
        self.assertEqual(dips["last"]["result"], "resumed")
        self.assertEqual(dips["last"]["hint"], "near_target")
        self.assertEqual(dips["last"]["confirmed_w"], 1720)
        self.assertEqual(dips["last"]["remaining_pct"], .4)
        self.assertNotIn("result", first["active"])
        self.assertNotIn("'one'", repr(dips))
        for t in range(11, 25):
            _, pending = self.point(t, -14)
            self.assertEqual(pending["active"]["started_ts"], NOW+11)
        _, done = self.watch.reset("command_ended")
        self.assertEqual((done["count"], done["resumed"]),(2,1))
        self.assertEqual(done["last"]["duration_s"],13)
        self.assertEqual(done["last"]["result"], "command_ended")
        self.assertEqual(first["resumed"], 0)

    def test_boundaries_end_without_implying_recovery(self):
        for t, ac, kwargs, result in [
                (9, -100, {}, "measurement_gap"), (2, -1500, {}, "measurement_gap"),
                (1, -15, {}, "measurement_gap"), (3, -100, {"age": 5.1}, "measurement_gap"),
                (3, -100, {"ack": None}, "confirmation_lost"), (3, -100, {"ack":0}, "not_charging"),
                (3, -100, {"ack": 800}, "request_changed"), (3, -100, {"target":16}, "request_changed"),
                (3, -100, {"command":"other"}, "request_changed"), (3, 200, {}, "direction_changed")]:
            with self.subTest(t=t, ac=ac, **kwargs):
                self.setUp()
                self.point(0, -500)
                self.point(1, -45)
                self.point(2, 45)
                _, dips = self.point(t, ac, **kwargs)
                self.assertEqual(dips["last"]["result"], result)
                self.assertEqual(dips["resumed"], 0)
                self.assertIsNone(dips["active"])
                if result != "direction_changed":
                    self.assertEqual(dips["last"]["duration_s"], 1)

    def test_no_false_start_no_double_count_and_no_restore(self):
        for t in range(15):
            _, dips = self.point(t, -10)
        self.assertEqual(dips["count"], 0)
        self.point(15, -550)
        self.point(16, -5)
        for age in range(6):
            _, dips = self.point(16, -5, age=age)
        self.assertEqual(dips["count"],1)
        self.assertIsNone(dips["last"])
        self.setUp()
        _, dips = self.point(17,-100)
        self.assertEqual(dips, dict(count=0, resumed=0, last=None, active=None))
        for i in range(1,25):
            self.point(16+i*2,-5)
            _, dips = self.point(17+i*2,-100)
        self.assertEqual((dips["count"],dips["resumed"]), (24,24))
        self.assertLess(len(repr(dips)),600)


class ReserveTest(unittest.TestCase):
    def setUp(self):
        self.cfg = r.settings(dict(enabled=True, minimum_pct=15))
        self.control = r.Recovery()

    def sample(self, soc=14, t=NOW, plan=None, healthy=True):
        return self.control.update(t,soc,self.cfg,15,10,rows() if plan is None else plan,healthy)

    def stable(self):
        for n in range(-360,0,5):
            self.assertEqual(0,self.sample(14.4 if n < -30 else 14,NOW+n))

    def test_real_low_charge_and_hysteresis(self):
        for value in (2.4, 2.8, 9.6, 10.0):
            self.assertEqual(self.sample(value),800)
        for value in (10.4,14,14.8):
            self.assertEqual(self.sample(value),800)
        for value in (15.2,14.8,14.4):
            self.assertEqual(self.sample(value),0)

    def test_price_aware_wait_then_postponed_slot(self):
        self.stable()
        self.assertEqual(self.sample(),0)
        self.assertEqual(self.control.deadline,Q+1800)
        self.assertGreater(self.control.predicted,11)
        self.assertEqual(self.sample(t=NOW+5,plan=rows(when=3)),800)

    def test_acceleration_or_lost_plan_cancels_delay(self):
        for cause in ("lost","drops","expensive","too_late","negative","bad_time","tiny"):
            with self.subTest(cause=cause):
                self.setUp()
                self.stable()
                self.assertEqual(0,self.sample())
                plan = rows()
                if cause == "lost": plan = []
                if cause == "expensive": plan[2]["price"] = .31
                if cause == "too_late": plan = rows(when=5)
                if cause == "negative": plan[1]["power_w"] = -1
                if cause == "bad_time": plan[1]["end"] = "missing"
                if cause == "tiny": plan[2]["power_w"] = 1
                self.assertEqual(800,self.sample(13.2 if cause=="drops" else 14,NOW+5,plan))

    def test_no_history_no_delay_and_no_restart_latch(self):
        self.assertEqual(0,self.sample())
        self.assertEqual(0,self.sample(t=NOW+29))
        self.assertEqual(800,self.sample(t=NOW+30))
        self.assertEqual(0,self.sample(None,NOW+31))
        self.assertEqual(0,self.sample(9,NOW+32,healthy=False))
        self.cfg["enabled"]=False
        self.assertEqual(0,self.sample(9,NOW+33))

    def test_threshold_unreliable_and_higher_hardware_floor(self):
        c = r.Recovery()
        for n in range(-360,0,5):
            c.update(NOW+n,11.2,self.cfg,15,10,rows(),True)
        self.assertEqual(800,c.update(NOW,11.2,self.cfg,15,10,rows(),True))
        self.assertEqual(800,c.update(NOW+1,14,self.cfg,15,14,rows(),True))

    def boot(self, soc=12.8, cfg=None, plan=None, limit=None, idle=True):
        c = r.Recovery(startup_at=NOW-45, wait_limit=limit)
        for n in range(31):
            watts = c.update(NOW+n, soc, cfg or self.cfg, 15, 10,
                             rows() if plan is None else plan, True, idle=idle)
        return c, watts

    def test_startup_builds_history_while_waiting_for_cheaper_charge(self):
        c, watts = self.boot()
        self.assertEqual(watts, 0)
        self.assertEqual(c.deadline, Q+1800)
        self.assertIn("herstart", c.reason)
        self.assertGreater(c.predicted, 11.4)
        for n in range(31, 301):
            self.assertEqual(0, c.update(NOW+n, 12.8, self.cfg, 15, 10, rows(), True, idle=True))
        self.assertEqual(c.reason, "Wacht op goedkopere laadbeurt")
        self.assertEqual(c.deadline, Q+1800)
        self.assertIsNone(c.startup_at)
        c, watts = self.boot(soc=14.8, plan=[])
        self.assertEqual(watts, 0)
        self.assertEqual(c.reason, "Binnen herstelmarge")
        self.assertIsNone(c.deadline)

    def test_startup_needs_headroom_cheaper_plan_and_idle_proof(self):
        expensive = rows()
        expensive[2]["price"] = expensive[0]["price"]
        for args in (dict(soc=11.6), dict(idle=False), dict(plan=[]), dict(plan=expensive),
                     dict(cfg=dict(self.cfg,wait_min=0)), dict(cfg=dict(self.cfg,delay_s=0)),
                     dict(plan=rows(when=4))):
            with self.subTest(args=args):
                c, watts = self.boot(**args)
                self.assertEqual(watts, 800)
                self.assertIsNone(c.deadline)
        c = r.Recovery(startup_at=NOW)
        self.assertEqual(800, c.update(NOW, 10, self.cfg, 15, 10, rows(), True, idle=True))
        self.assertEqual(c.reason, "Reserve direct aanvullen")

    def test_startup_disarms_on_drop_activity_plan_loss_or_gap(self):
        for cause in ("drop", "activity", "no_plan", "later", "gap", "clock", "lost"):
            with self.subTest(cause=cause):
                c, _ = self.boot()
                t = NOW+31
                if cause == "lost":
                    self.assertEqual(0, c.update(t, None, self.cfg, 15, 10, [], False))
                    for n in range(1, 31):
                        c.update(t+n, 12.8, self.cfg, 15, 10, rows(), True, idle=True)
                    t += 31
                t += {"gap": 6, "clock": -2}.get(cause, 0)
                plan = {"no_plan": [], "later": rows(when=3)}.get(cause, rows())
                if cause == "clock":
                    for n in range(30):
                        c.update(t+n, 12.8, self.cfg, 15, 10, rows(), True, idle=True)
                    t += 30
                watts = c.update(t, 12.4 if cause == "drop" else 12.8, self.cfg, 15, 10,
                                 plan, True, idle=cause != "activity")
                self.assertEqual(watts, 800)
                self.assertIsNone(c.deadline)

    def test_restart_cannot_renew_or_roll_forward_a_wait(self):
        for limit in (NOW-60, NOW+10, Q+900, "kapot", True):
            c, watts = self.boot(limit=limit)
            self.assertEqual(watts, 800)
            self.assertIsNone(c.deadline)
            self.assertEqual(0, c.update(NOW+31, 15.2, self.cfg, 15, 10, [], True))
            self.assertIsNone(c.wait_limit)
        c, watts = self.boot(limit=Q+1800)
        self.assertEqual(watts, 0)
        self.assertEqual(c.wait_limit, Q+1800)
        self.assertEqual(0, c.update(NOW+31, 12.8, self.cfg, 15, 10, rows(when=1), True, idle=True))
        self.assertEqual(c.wait_limit, Q+900)
        self.assertEqual(800, self.boot(limit=c.wait_limit)[1])
        self.assertEqual(800, self.boot(limit=Q+1800, plan=[])[1])

    def test_handover_does_not_create_or_extend_wait(self):
        self.stable()
        self.assertEqual(0,self.sample())
        self.assertEqual(0,self.control.update(NOW+5,14,self.cfg,15,10,None,True))
        self.assertEqual(Q+1800,self.control.deadline)
        self.assertEqual(800,self.control.update(NOW+10,13.2,self.cfg,15,10,None,True))
        self.setUp()
        self.stable()
        self.assertEqual(800,self.control.update(NOW,14,self.cfg,15,10,None,True))

    def test_stopped_near_target_requires_continuous_independent_samples(self):
        stopped = r.StoppedNearTarget()
        for n in range(20):
            self.assertFalse(stopped.observed(14.8,15,-15,NOW,800))
        for soc, ac, confirm in ((14.4,-14,800),(14.8,-760,800),(14.8,-14,None),(14.8,0,0)):
            for n in range(30):
                self.assertFalse(stopped.observed(soc,15,ac,NOW+n,confirm))
        self.assertFalse(stopped.observed(14.8,15,-15,NOW,800))
        self.assertFalse(stopped.observed(14.8,15,-15,NOW+11,800))
        self.assertFalse(stopped.observed(14.8,15,-15,NOW+16,800))
        self.assertTrue(stopped.observed(14.8,15,-15,NOW+21,800))
        self.assertFalse(stopped.observed(14.8,15,-740,NOW+22,800))

    def test_hard_cutoff_cannot_be_relaxed_by_idle_signal(self):
        self.assertEqual(800,self.control.update(NOW,9.6,self.cfg,10,10,[],True))
        self.assertEqual(800,self.control.update(NOW+1,9.6,self.cfg,10,10,[],True,stopped=True))

    def test_variable_settings(self):
        self.assertFalse(r.settings({})["enabled"])
        for patch_ in ({"enabled":"yes"},{"unknown":1},{"minimum_pct":9},{"recovery_limit_w":-100},
                       {"margin_pct":.01},{"delay_s":301},{"wait_min":121},{"delay_s":False},
                       {"wait_min":float("nan")},{"recovery_limit_w":101}):
            with self.assertRaises(ValueError):r.settings(patch_)


class PeakWindowTest(unittest.TestCase):
    def test_defaults_apply_to_new_and_existing_installations(self):
        defaults = r.settings({})
        self.assertEqual(defaults["peak_floor_pct"], 20)
        self.assertEqual(defaults["minimum_pct"], 10)
        self.assertFalse(defaults["enabled"])
        legacy = dict(minimum_pct=17, enabled=True, recovery_limit_w=420, delay_s=5,
                      wait_min=40, margin_pct=1.2)
        self.assertEqual(r.settings(legacy), dict(legacy, peak_floor_pct=20))
        for floor in (10, 19, 95, 33.0):
            self.assertIs(type(r.settings(dict(peak_floor_pct=floor))["peak_floor_pct"]), int)
        for bad in (True, False, None, "20", 9, 19.9, 96, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                r.settings(dict(peak_floor_pct=bad))

    def test_two_directions_and_restart(self):
        peak = r.PeakWindow()
        series = [20.8, 21, 20.8, 20.4, 20, 19.6, 20, 20.4, 20.8, 21.2, 20.4]
        self.assertEqual([peak.update(NOW+i, soc, 20, 15)[0] for i, soc in enumerate(series)],
                         [False, True, True, True, False, False, False, False, False, True, True])
        self.assertFalse(r.PeakWindow().update(NOW+11, 20.4, 20, 15)[0])

    def test_bad_samples_and_lost_heartbeat_require_rearming(self):
        peak = r.PeakWindow()
        for missing in (None, False, -1, 101, float("nan"), float("inf"), "21"):
            self.assertTrue(peak.update(NOW, 21, 20, 15)[0])
            allowed, reason = peak.update(NOW+1, missing, 20, 15)
            self.assertIs(allowed, False)
            self.assertIn("actuele accustand", reason)
            self.assertFalse(peak.update(NOW+2, 20.8, 20, 15)[0])
        self.assertTrue(peak.update(NOW, 22, 20, 15)[0])
        self.assertFalse(peak.update(NOW+6, 20.8, 20, 15)[0])

    def test_custom_threshold_change_and_higher_reserve(self):
        peak = r.PeakWindow()
        self.assertTrue(peak.update(NOW, 22.8, 20, 15)[0])
        self.assertFalse(peak.update(NOW+1, 22.8, 22, 15)[0])
        self.assertTrue(peak.update(NOW+2, 23.2, 22, 15)[0])
        self.assertFalse(peak.update(NOW+3, 25.2, 22, 25)[0])
        self.assertTrue(peak.update(NOW+4, 25.6, 22, 25)[0])


class Sessions(unittest.TestCase):
    def setUp(self):
        self.t = datetime.fromtimestamp(NOW,ZoneInfo("Europe/Amsterdam"))

    def job(self, kind="charge", source="mixed", floor=None, **kwargs):
        return r.start(dict(kind=kind,source=source,**kwargs),self.t,60,15,100,floor)

    def test_time_energy_and_goal(self):
        for s in ("solar","grid","mixed"):
            j = self.job(source=s,minutes=15,energy_kwh=.2,target_pct=85,quarter_end=True)
            self.assertEqual(j["until_ts"],Q+900)
            self.assertEqual(j["target_pct"],85.2)
            self.assertEqual(j["energy_kwh"],.2)
            self.assertTrue(j["quarter_end"])
        self.assertEqual(self.job(target_pct=75)["until_ts"], NOW+86400)
        self.assertEqual(self.job(minutes=2,end_time="23:00")["until_ts"],NOW+120)

    def test_financial_exception_never_weakens_reserve(self):
        for source in ("fixed","max"):
            with self.assertRaises(ValueError):self.job("sell",source,minutes=4,power_w=800)
            j = self.job("sell",source,minutes=4,power_w=800,override=True)
            self.assertTrue(j["override"])
            self.assertEqual(j["target_pct"],15.2)
            with self.assertRaises(ValueError):self.job("sell",source,minutes=4,power_w=800,override=True,target_pct=10)
        self.assertEqual(self.job("sell","surplus",floor=47,minutes=1)["target_pct"],47.2)
        with self.assertRaises(ValueError):self.job("sell","surplus",minutes=5,override=True)
        self.assertEqual(self.job("sell","solar",minutes=3)["source"],"solar")

    def test_invalid_values(self):
        for d in ({},{"minutes":0},{"end_time":"31:70"},{"minutes":.5},{"energy_kwh":-1},
                  {"power_w":3690,"minutes":2},{"minutes":1,"override":"yes"},{"minutes":True},
                  {"target_pct":float("inf")},{"target_pct":60},{"minutes":1,"extra":True}):
            with self.assertRaises(ValueError):self.job(**d)

    def test_dst_gap_never_turns_into_an_extra_hour(self):
        when = datetime(2027,3,28,1,45,tzinfo=ZoneInfo("Europe/Amsterdam"))
        with self.assertRaises(ValueError):r.deadline(dict(end_time="02:30"),when)
        self.assertEqual(r.deadline(dict(minutes=30),when)-when.timestamp(),1800)

    def test_accounting_and_gaps(self):
        meter=r.Meter()
        for t in range(3601):
            meter.add(t,1000,.23,5)
            meter.add(t,1000,.23,5)
        self.assertAlmostEqual(meter.energy,1)
        self.assertAlmostEqual(meter.money,.23)
        with self.assertRaises(ValueError):meter.add(3610,1000,.23,5)
        meter.add(3601,1000,None,5)
        meter.add(3602,1000,.11,5)
        self.assertIsNone(meter.money)

    def test_sale_floor_tracks_higher_reserve(self):
        row = rows()[0]
        row["sale"]=dict(floor_pct=45,house_reserve_pct=35,ac_wh_per_pct=72)
        self.assertEqual(r.sale_info(row,15,60),(50,.72))
        row["power_w"]=500
        self.assertEqual(r.sale_info(row,15,60),(None,0))

    def test_trapezoid_splits_every_billed_watt_at_the_quarter(self):
        meter = r.Meter()
        # Measured energy and purchased energy differ in the presence of PV.
        meter.add(Q-2, 1200, .19, 16, billed=600, source="A")
        meter.add(Q+2, 2000, None, 16, billed=1800, source="A")
        self.assertIsNone(meter.money)
        self.assertAlmostEqual(meter.energy, 6400/3600000)
        # The next validated quote can arrive before the next AC sample.
        meter.add(Q+2, 2000, -.04, 16, billed=1800, now=Q+4, source="A")
        self.assertAlmostEqual(meter.money, (1800*.19-3000*.04)/3600000)
        self.assertAlmostEqual(meter.energy, 6400/3600000)

    def test_lagging_measurement_keeps_its_own_quarter_price(self):
        meter = r.Meter()
        meter.add(Q-4, 1000, .20, 16, source="A")
        meter.add(Q-1, 1000, .10, 16, now=Q+1, source="A")
        meter.add(Q+1, 1000, .10, 16, now=Q+2, source="A")
        self.assertAlmostEqual(meter.money, (4*.2+.1)/3600)
        meter.add(Q+4, 1000, .10, 16, now=Q+5, source="A", billed=0)
        self.assertAlmostEqual(meter.money, (4*.2+2.5*.1)/3600)

    def test_pricing_never_guesses_after_timeout_or_supplier_change(self):
        for t, provider in ((60,"A"), (900,"A"), (3,"B"), (3,None)):
            meter = r.Meter()
            meter.add(Q-1, 1000, .20, 16, source="A")
            meter.add(Q+2, 1000, None, 16, source="A")
            self.assertIsNone(meter.money)
            meter.settle(Q+t, provider, .15)
            meter.settle(Q+t+1, "A", .20)
            self.assertIsNone(meter.money)
            self.assertAlmostEqual(meter.energy, 3/3600)
        meter = r.Meter()
        meter.add(Q, 2000, None, 16, source="A", billed=0)
        meter.add(Q+1, 2000, None, 16, source="A", billed=0)
        self.assertEqual(meter.money, 0)
        with self.assertRaises(ValueError):
            meter.add(Q+2, 1000, .2, 16, billed=1100)


class PanelTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        modules = {k:types.ModuleType(k) for k in (
            "panel_fixture","homeassistant","homeassistant.auth","homeassistant.auth.permissions",
            "homeassistant.auth.permissions.const","homeassistant.core","homeassistant.exceptions",
            "homeassistant.helpers","homeassistant.helpers.event","homeassistant.util")}
        modules["panel_fixture.const"]=load("const")
        modules["panel_fixture.ev_priority"]=load("ev_priority")
        modules["panel_fixture.reserve"]=r
        modules["homeassistant.core"].callback=lambda fn:fn
        modules["homeassistant.auth.permissions.const"].POLICY_CONTROL="control"
        modules["homeassistant.exceptions"].HomeAssistantError=RuntimeError
        modules["homeassistant.exceptions"].Unauthorized=lambda **kwargs:PermissionError()
        modules["homeassistant.helpers"].entity_registry=Mock()
        modules["homeassistant.helpers.event"].async_track_time_interval=Mock()
        modules["homeassistant.util"].dt=Mock()
        with patch.dict(sys.modules,modules):
            self.b=load("bediening")
        self.hass = Mock()
        entry=types.SimpleNamespace(entry_id="test",data={},runtime_data={})
        self.report = Mock()
        self.p=self.b.Panel(self.hass,entry,self.report)
        self.b.time=lambda:self.t
        self.b.dt_util.now=lambda:datetime.fromtimestamp(self.t,UTC)
        self.t=NOW
        self.mode="Automatisch"
        self.states={"input_select.vp_netverkoop":"Alleen met knop","input_text.vp_kookstatus":""}
        self.p.value=lambda e:self.mode if e==self.b.MODE else self.states.get(e)
        self.v=dict(soc=35,minimum=15,high=100,guard=10,healthy=True,grid=800,ac=-800,ta=NOW,tg=NOW,
                    rows=rows(),sale_floor=None,available=0,buy=.25,sell=.12)
        self.p.snapshot=lambda t:self.v
        self.p.entity=lambda e:None
        self.hass.services.async_call=AsyncMock(side_effect=self.change)
        self.context=types.SimpleNamespace(user_id=None)

    def change(self,domain,service,data,**kw):
        self.assertEqual((domain,service),("input_select","select_option"))
        self.mode=data["option"]

    def discharge_sample(self, t, *, ack=-550, target=15.2, soc=15.6, ac=-15, grid=565, **changes):
        self.t = NOW + t
        self.v.update(ta=self.t, tg=self.t, ts=self.t, tc=self.t, soc=soc, ac=ac,
                      grid=grid, ack=ack, ack_target=target)
        self.v.update(changes)
        self.p.publish(self.t, self.v)
        return self.report.call_args.args[1]["discharge_watch"]

    def test_house_floor_with_button_sales_stops_once_and_waits_for_real_soc_rise(self):
        self.states.update({"sensor.vp_p1_status":"ok", "binary_sensor.vp_netverkoop_vrijgegeven":"off"})
        self.v["rows"][0]["power_w"] = -500
        for t in range(21):
            watch = self.discharge_sample(t, ack=-360 if t < 10 else -550)
            self.assertEqual(watch["status"], "pending" if t < 20 else "near_floor")
        self.assertEqual((watch["target_pct"], watch["requested_w"]), (15.2, 550))
        # A zero acknowledgement may echo the current SOC instead of the original cutoff.
        for t in range(21, 94):
            watch = self.discharge_sample(t, ack=0, target=15.6, healthy=not 29 <= t < 37)
            self.assertEqual((watch["status"], watch["held_floor_pct"], watch["events"], watch["attempts"]),
                             ("near_floor", 15.2, 1, 0))
        self.assertEqual(self.discharge_sample(94, ack=0, soc=16)["status"], "near_floor")
        self.assertEqual(self.discharge_sample(95, ack=0, soc=16)["status"], "idle")
        self.hass.services.async_call.assert_not_awaited()

    def test_button_sales_add_only_a_house_floor_stop(self):
        for case in ("high", "above", "wrong_target", "peak", "sale", "manual", "nom", "export",
                     "unknown_sale", "active_sale", "auto_sale", "ev", "no_plan", "not_fresh"):
            with self.subTest(case=case):
                self.p.discharge_watch = r.DischargeWatch()
                self.mode = {"manual":"Ontladen", "nom":"NOM", "sale":"Verkopen"}.get(case, "Automatisch")
                self.states["sensor.vp_p1_status"] = "ok"
                self.states["input_select.vp_netverkoop"] = "Automatisch na koken" if case == "auto_sale" else "Alleen met knop"
                self.states["binary_sensor.vp_netverkoop_vrijgegeven"] = {
                    "active_sale":"on", "unknown_sale":"unavailable"}.get(case, "off")
                self.p.ev_status = lambda now, v: (0 if case == "ev" else None, "")
                self.v["rows"] = [] if case == "no_plan" else rows()
                if self.v["rows"]:
                    self.v["rows"][0].update(power_w=0 if case == "peak" else -500,
                                              lookahead=case != "high", band="high" if case == "high" else "middle")
                for t in range(45):
                    watch = self.discharge_sample(t, target=15.6 if case == "wrong_target" else 15.2,
                                                  soc=16 if case == "above" else 15.6,
                                                  grid=-200 if case == "export" else 565,
                                                  tc=NOW if case == "not_fresh" else NOW+t)
                self.assertEqual(watch["attempts"], 0)
                self.assertEqual(watch["status"], {"high":"near_floor", "not_fresh":"unknown"}.get(case, "stalled"))

    def test_only_configured_writer_provides_the_driver_label(self):
        writer = types.SimpleNamespace(state="0", attributes={"driver": "VitaPower NL 0.6.14"})
        self.hass.states.get.side_effect = lambda name: writer if name == "number.linked" else None
        self.p.entity = self.b.Panel.entity.__get__(self.p)
        def read():
            self.p.publish(self.t, self.v)
            return self.report.call_args.args[1].get("driver")
        self.assertIsNone(read())
        self.p.hw["writer_number"] = "number.linked"
        self.assertEqual(read(), "VitaPower NL 0.6.14")
        writer.attributes["driver"] = "VitaPower NL 2027.1.0b1"
        self.assertEqual(read(), "VitaPower NL 2027.1.0b1")
        writer.attributes["restored"] = True
        self.assertIsNone(read())
        writer.attributes = {"driver": "untrusted text"}
        self.assertIsNone(read())
        writer.state = "unavailable"
        writer.attributes = {"driver": "VitaPower NL 0.6.14"}
        self.assertIsNone(read())

    async def call(self,action="start",**data):
        await self.p.handle(types.SimpleNamespace(data=dict(action=action,**data),context=self.context))

    def nom_writer(self):
        writer = types.SimpleNamespace(state="0", attributes={"driver": "VitaPower NL 0.6.22", "nom_supported": True})
        self.hass.states.get.side_effect = lambda name: writer if name == "number.linked" else None
        self.p.entity = self.b.Panel.entity.__get__(self.p)
        self.p.hw["writer_number"] = "number.linked"
        self.states["sensor.vp_p1_status"] = "ok"
        return writer

    def test_nom_support_requires_the_linked_live_driver_and_an_explicit_capability(self):
        writer = self.nom_writer()
        def read():
            self.p.publish(self.t, self.v)
            return self.report.call_args.args[1]
        self.assertIs(read()["nom_supported"], True)
        self.assertEqual(read()["nom_block"], "")
        self.p.hw["writer_number"] = "number.other"
        self.assertIs(read()["nom_supported"], False)
        self.p.hw["writer_number"] = "number.linked"
        for flag in (None, False, 1, "true"):
            writer.attributes["nom_supported"] = flag
            self.assertIs(read()["nom_supported"], False)
        writer.attributes["nom_supported"] = True
        for state in ("unknown", "unavailable", "nan"):
            writer.state = state
            self.assertIs(read()["nom_supported"], False)
        writer.state = "-700"
        writer.attributes["restored"] = True
        self.assertIs(read()["nom_supported"], False)
        del writer.attributes["restored"]
        writer.attributes["driver"] = "ander"
        self.assertIs(read()["nom_supported"], False)
        writer.attributes["driver"] = "VitaPower NL 2027.1.0b1"
        self.assertIs(read()["nom_supported"], True)
        self.states["sensor.vp_p1_status"] = "unknown"
        self.assertIn("P1", read()["nom_block"])
        self.v.update(healthy=False, problem="Waarschuwing")
        self.assertEqual(read()["nom_block"], "Waarschuwing")

    async def test_nom_remains_manual_across_plan_refresh_and_ev_hold(self):
        self.nom_writer()
        self.mode = "NOM"
        self.p.notice = "Eindtijd bereikt"
        self.p.return_to_auto_ts = self.t
        self.p.cfg["enabled"] = True
        self.v["soc"] = 11
        for plan in (rows(), [], rows()):
            self.v["rows"] = plan
            await self.p.tick(None)
            state, attrs = self.report.call_args.args
            self.assertEqual(state, "Nul op de meter")
            self.assertEqual(attrs["status_text"], state)
            self.assertFalse(attrs["active"])
            self.assertEqual(attrs["recovery_w"], 0)
            self.assertIsNone(attrs["return_to_auto_ts"])
        self.p.ev = Mock()
        for limit in (0, 1380):
            self.p.ev_status = lambda now, v: (limit, "Laadsessie actief")
            await self.p.tick(None)
            state, attrs = self.report.call_args.args
            self.assertEqual(state, "Thuisaccu wacht")
            self.assertEqual(attrs["nom_block"], self.b.EV_BLOCK)
            self.assertFalse(attrs["peak_allowed"])
        self.p.ev_status = lambda now, v: (None, "Vrij")
        await self.call(action="settings", peak_floor_pct=22)
        self.assertEqual(self.mode, "NOM")
        self.assertEqual(self.report.call_args.args[1]["nom_block"], "")
        self.hass.services.async_call.assert_not_awaited()

    async def test_nom_and_timed_jobs_do_not_restore_each_other(self):
        self.nom_writer()
        for request in (dict(kind="charge", source="mixed", minutes=1),
                        dict(kind="sell", source="fixed", power_w=500, minutes=2, override=True)):
            self.mode = "NOM"
            await self.call(**request)
            self.assertEqual(self.mode, "Laden" if request["kind"] == "charge" else "Verkopen")
            self.assertTrue(self.report.call_args.args[1]["nom_block"])
            await self.call(action="stop")
            self.assertEqual(self.mode, "Automatisch")
            await self.call(**request)
            self.mode = "NOM"
            await self.p.tick(None)
            self.assertEqual(self.mode, "NOM")
            self.assertIsNone(self.p.job)
            self.assertEqual(self.report.call_args.args[0], "Nul op de meter")

    def probe_event(self, previous="Ontladen"):
        self.mode = "Automatisch"
        now = self.t
        session = iso(now-60)
        def entity(value, changed=now-30, **attrs):
            return types.SimpleNamespace(state=str(value), attributes=attrs,
                last_changed=datetime.fromtimestamp(changed, UTC), last_reported=datetime.fromtimestamp(now, UTC))
        self.entities = e = {
            self.b.MODE: entity(self.mode, now-.2),
            "sensor.vp_regelstatus": entity("Rust", last_plan_request=dict(reason="automatisch",
                requested_at=iso(now-.1), triggered_at=iso(now-.2), source="private")),
            "sensor.vp_installatiestatus": entity("gereed", confirmed_profile="fixed_8@single-25"),
            "sensor.vp_voltage": entity(230, unit_of_measurement="V", source_reported_ts=now),
            "sensor.vp_grid_current": entity(4, unit_of_measurement="A", source_reported_ts=now),
            "number.linked": entity(0, driver="VitaPower NL 0.6.22", min=-3680, max=3680,
                unit_of_measurement="W", step=1, opstartbeveiliging=1, nom_supported=True),
            "select.linked": entity("on", options=["on", "auto"]),
        }
        self.b.er.async_get.return_value.async_get_entity_id.return_value = "sensor.vp_installatiestatus"
        self.p.hw.update(installation_profile="fixed_8@single-25", writer_number="number.linked",
                         writer_select="select.linked", remote_option="on", release_option="auto")
        self.states.update({"input_text.vp_plan_session":session, "input_text.vp_release_session":session,
            "input_boolean.vp_remote_owned":"on", "input_boolean.vp_control_enabled":"on",
            "input_boolean.vp_control_paused":"off", "input_boolean.vp_calibration_hold":"off",
            "automation.vp_regulate":"on", "sensor.vp_p1_status":"ok", "select.linked":"on",
            "binary_sensor.vp_netverkoop_vrijgegeven":"off"})
        for name, value in (("main_limit_a", 25), ("branch_limit_a", 16), ("charge_limit_w", 3200),
                            ("discharge_limit_w", 3680), ("app_charge_limit_w", 3100),
                            ("app_discharge_limit_w", 0)):
            self.states["input_number.vp_"+name] = str(value)
        for key, value, unit in (("soc_min", 10, "%"), ("soc_max", 100, "%"),
                                 ("inverter_voltage", 229, "V"), ("charge_limit", 3400, "W"),
                                 ("charge_ac_limit", 3500, "W"), ("discharge_limit", 3600, "W"),
                                 ("discharge_ac_limit", 3500, "W")):
            self.p.hw[key] = "sensor."+key
            e[self.p.hw[key]] = entity(value, unit_of_measurement=unit)
        for key in ("battery_fault", "battery_warning", "inverter_fault", "system_fault", "remote_active"):
            self.p.hw[key] = "binary_sensor."+key
            state = "on" if key == "remote_active" else "off"
            e[self.p.hw[key]] = entity(state)
            self.states[self.p.hw[key]] = state
        self.p.entity = self.b.Panel.entity.__get__(self.p)
        self.hass.states.get.side_effect = e.get
        self.v.update(ts=now, tc=now, ack=0, ac=0, grid=800)
        return types.SimpleNamespace(data=dict(old_state=entity(previous), new_state=e[self.b.MODE]))

    def read_probe(self):
        self.p.publish(self.t, self.v)
        return self.report.call_args.args[1]["plan_probe"]

    async def test_probe_records_all_manual_returns_even_inside_finish_lock(self):
        for mode in ("NOM", "Stand-by", "Laden", "Verkopen", "Ontladen"):
            with self.subTest(mode=mode):
                event = self.probe_event(mode)
                self.report.reset_mock()
                async with self.p.lock:
                    self.p.job = {"kind":"charge"} if mode=="Laden" else None
                    self.p.on_mode_change(event)
                    self.p.job = None
                self.report.assert_not_called()
                before = self.read_probe()
                self.report.assert_called_once()
                self.assertEqual(before["request"], dict(reason="automatisch", requested_at=iso(NOW-.1),
                                                        triggered_at=iso(NOW-.2)))
                evidence = before["transition"]
                self.assertEqual(evidence["changed"], NOW-.2)
                self.assertEqual(evidence["sampled_at"], NOW)
                live = evidence["live"]
                self.assertTrue(live["healthy"])
                self.assertEqual(live["previous_mode"], mode)
                self.assertEqual(live["previous_changed"], NOW-30)
                self.assertEqual((live["charge_limit_w"], live["discharge_limit_w"]), (3100,3500))
                self.assertEqual(live["minimum_pct"], 15)
                self.assertNotIn("private", str(before))
        self.hass.services.async_call.assert_not_awaited()

    def test_probe_retains_first_valid_sample_and_clears_it_on_session_or_mode_change(self):
        event = self.probe_event()
        self.p.on_mode_change(event)
        self.v["ta"] = self.t-1
        first = self.read_probe()["transition"]
        self.assertFalse(first["live"]["healthy"])
        self.assertTrue(first["live"]["waiting_for_meters"])
        self.t += .8
        self.v["ta"] = self.t
        second = self.read_probe()["transition"]
        self.assertTrue(second["live"]["healthy"])
        self.assertFalse(first["live"]["healthy"])
        self.v["ac"] = 1000
        self.assertEqual(self.read_probe()["transition"]["live"]["ac_w"], 0)
        self.t += 12
        self.assertEqual(self.read_probe()["transition"], second)
        self.states["input_text.vp_plan_session"] = iso(self.t)
        self.assertIsNone(self.read_probe()["transition"])
        event = self.probe_event()
        self.p.on_mode_change(event)
        self.assertIsNotNone(self.read_probe()["transition"])
        self.mode = self.entities[self.b.MODE].state = "Laden"
        self.assertIsNone(self.read_probe()["transition"])

    def test_probe_refuses_bad_inputs_and_cannot_repair_its_sample_after_five_seconds(self):
        for key, value in (("sensor.vp_voltage", "201"), ("sensor.vp_grid_current", "0"),
                           ("sensor.inverter_voltage", "254"), ("sensor.charge_ac_limit", "-1"),
                           ("sensor.discharge_limit", "unavailable"), ("binary_sensor.remote_active", "off"),
                           ("binary_sensor.battery_warning", "on"), ("sensor.soc_min", "101"),
                           ("sensor.soc_max", "0"), ("select.linked", "auto"), ("number.linked", "unknown")):
            with self.subTest(entity=key):
                event = self.probe_event()
                self.p.on_mode_change(event)
                self.entities[key].state = value
                sample = self.read_probe()["transition"]
                self.assertFalse(sample["live"]["healthy"])
        self.t += 4.8
        self.entities["number.linked"].state = "0"
        self.assertEqual(self.read_probe()["transition"], sample)
        self.assertIsNone(self.p.return_to_auto_ts)
        self.assertIsNone(self.p.nom_return_from_ts)

    def test_probe_applies_zero_limit_only_in_its_own_direction(self):
        for key, allowed, blocked in (
                ("charge_ac_limit", "discharge_limit_w", "charge_limit_w"),
                ("discharge_limit", "charge_limit_w", "discharge_limit_w")):
            self.p.on_mode_change(self.probe_event())
            self.entities["sensor."+key].state = "0"
            live = self.read_probe()["transition"]["live"]
            self.assertTrue(live["healthy"])
            self.assertEqual(live[blocked], 0)
            self.assertGreater(live[allowed], 0)
        self.p.on_mode_change(self.probe_event())
        self.entities["sensor.charge_limit"].state = self.entities["sensor.discharge_limit"].state = "0"
        self.assertFalse(self.read_probe()["transition"]["live"]["healthy"])
        self.hass.services.async_call.assert_not_awaited()

    def test_probe_optional_ac_limits_never_replace_bms_or_a_linked_limit(self):
        self.p.on_mode_change(self.probe_event())
        self.p.hw.pop("discharge_ac_limit")
        self.p.hw["charge_ac_limit"] = None
        live = self.read_probe()["transition"]["live"]
        self.assertTrue(live["healthy"])
        self.assertEqual((live["charge_limit_w"], live["discharge_limit_w"]), (3100, 3600))
        for key in ("charge_limit", "discharge_limit", "charge_ac_limit", "discharge_ac_limit"):
            self.p.on_mode_change(self.probe_event())
            self.entities["sensor."+key].state = "unavailable"
            self.assertFalse(self.read_probe()["transition"]["live"]["healthy"], key)
        self.hass.services.async_call.assert_not_awaited()

    def test_probe_respects_phase_settings_fuse_and_real_measured_headroom(self):
        event = self.probe_event()
        self.p.on_mode_change(event)
        self.states["input_number.vp_main_limit_a"] = "40"
        self.v.update(grid=5000, ac=0)
        self.entities["sensor.vp_grid_current"].state = str(5000/230)
        sample = self.read_probe()["transition"]["live"]
        self.assertTrue(sample["healthy"])
        self.assertEqual(sample["charge_limit_w"], 630)  # (25 - 0.5) * 230 - 5000, in 10 W steps
        event = self.probe_event()
        self.p.on_mode_change(event)
        self.states["input_number.vp_branch_limit_a"] = "6"
        sample = self.read_probe()["transition"]["live"]
        self.assertEqual(sample["discharge_limit_w"], 1370)
        for blocked in ("input_boolean.vp_calibration_hold", "input_boolean.vp_control_paused",
                        "binary_sensor.vp_netverkoop_vrijgegeven"):
            self.p.on_mode_change(self.probe_event())
            self.states[blocked] = "on"
            self.assertFalse(self.read_probe()["transition"]["live"]["healthy"])
        self.p.on_mode_change(self.probe_event())
        self.entities["number.linked"].attributes["opstartbeveiliging"] = True
        self.assertFalse(self.read_probe()["transition"]["live"]["healthy"])
        self.p.on_mode_change(self.probe_event())
        self.entities["number.linked"].attributes["step"] = True
        self.assertFalse(self.read_probe()["transition"]["live"]["healthy"])
        self.p.on_mode_change(self.probe_event())
        self.p.ev_status = lambda now, v: (400, "EV")
        self.assertTrue(self.read_probe()["transition"]["live"]["ev_hold"])
        self.assertFalse(self.read_probe()["transition"]["live"]["healthy"])

    def test_probe_cannot_refresh_real_operation_on_diagnostic_error(self):
        event = self.probe_event()
        self.p.on_mode_change(event)
        self.entities["sensor.vp_voltage"].attributes["source_reported_ts"] = NOW-5
        self.assertFalse(self.read_probe()["transition"]["live"]["healthy"])
        self.entities["sensor.vp_regelstatus"].attributes["last_plan_request"]["reason"] = "secret"
        self.assertIsNone(self.read_probe()["request"])
        with patch.object(self.p, "_plan_probe", side_effect=RuntimeError("diagnostic")):
            self.p.publish(self.t, self.v)
        a = self.report.call_args.args[1]
        self.assertNotIn("plan_probe", a)
        self.assertFalse(a["active"])
        self.assertIsNone(a["return_to_auto_ts"])
        self.hass.services.async_call.assert_not_awaited()

    def nom_exit_event(self):
        self.nom_writer()
        self.p.hw.update(remote_active="binary_sensor.remote", writer_select="select.linked", remote_option="on")
        self.states.update({"input_boolean.vp_remote_owned": "on", "binary_sensor.remote": "on", "select.linked": "on"})
        def state(mode, when):
            return types.SimpleNamespace(state=mode, attributes={}, last_changed=datetime.fromtimestamp(when, UTC))
        old, new = state("NOM", self.t-30.375), state("Automatisch", self.t-.125)
        self.mode = new.state
        original = self.p.entity
        self.p.entity = lambda entity: new if entity == self.b.MODE and not new.attributes.get("restored") else (
            None if entity == self.b.MODE else original(entity))
        return types.SimpleNamespace(data={"old_state": old, "new_state": new})

    def nom_markers(self):
        attrs = self.report.call_args.args[1]
        return attrs["nom_return_from_ts"], attrs["return_to_auto_ts"]

    def house_event(self, previous="Automatisch", current="NOM"):
        event = self.probe_event(previous)
        self.mode = event.data["new_state"].state = current
        self.entities["number.linked"].state = "-630"
        self.v.update(ack=-630, ac=632, grid=0, tc=self.t-1, ta=self.t-.4, tg=self.t-.5)
        release = "input_text.vp_release_session"
        self.entities[release] = types.SimpleNamespace(state=self.states[release], attributes={},
            last_changed=datetime.fromtimestamp(self.t-50, UTC))
        return event

    def house_marker(self):
        return self.report.call_args.args[1]["house_transition"]

    def test_house_transition_immediate_on_direct_edges_only(self):
        for previous, current in (("Automatisch", "NOM"), ("Ontladen", "NOM"),
                                  ("NOM", "Automatisch"), ("Ontladen", "Automatisch")):
            with self.subTest(previous=previous, current=current):
                event = self.house_event(previous, current)
                self.report.reset_mock()
                self.p.on_mode_change(event)
                self.report.assert_called_once()
                self.assertEqual(self.house_marker(), dict(from_mode=previous, from_ts=self.t-30,
                                                           to_mode=current, to_ts=self.t-.2))
                if previous == "NOM":
                    self.assertEqual(self.nom_markers(), (self.t-30, self.t-.2))
                else:
                    self.assertEqual(self.nom_markers(), (None, None))
                self.t += 10
        self.hass.services.async_call.assert_not_awaited()

    async def test_manual_house_return_is_only_a_short_observation(self):
        event = self.house_event("Ontladen", "Automatisch")
        # A previous timed operation cannot turn this edge into a job exit.
        self.p.return_to_auto_ts = self.t-2
        self.entities["number.linked"].state = "-720"
        self.v.update(ack=-720, ac=719, grid=-16)
        self.p.on_mode_change(event)
        first = self.house_marker()
        self.assertEqual(first, dict(from_mode="Ontladen", from_ts=self.t-30,
                                     to_mode="Automatisch", to_ts=self.t-.2))
        self.assertEqual(self.nom_markers(), (None, None))
        self.t = first["to_ts"] + 1.49
        self.v.update(tc=self.t, ta=self.t, tg=self.t)
        await self.p.tick(None)
        self.assertEqual(self.house_marker(), first)
        self.t = first["to_ts"] + 1.5
        await self.p.tick(None)
        self.assertIsNone(self.house_marker())
        self.p.on_mode_change(event)
        self.assertIsNone(self.house_marker())
        self.assertEqual(self.nom_markers(), (None, None))
        self.hass.services.async_call.assert_not_awaited()

    def test_manual_house_return_cannot_recover_missing_evidence(self):
        for key, bad in (("writer", "0"), ("ack", -650), ("tg", self.t-3), ("healthy", False)):
            with self.subTest(key=key):
                event = self.house_event("Ontladen", "Automatisch")
                writer = self.entities["number.linked"]
                if key == "writer":
                    writer.state = bad
                else:
                    self.v[key] = bad
                self.p.on_mode_change(event)
                self.p.publish(self.t, self.v)
                self.assertIsNone(self.house_marker())
                writer.state = "-630"
                self.v.update(ack=-630, tg=self.t, healthy=True)
                self.p.on_mode_change(event)
                self.p.publish(self.t, self.v)
                self.assertIsNone(self.house_marker())
                self.assertEqual(self.nom_markers(), (None, None))
                self.t += .5
        self.hass.services.async_call.assert_not_awaited()

    def test_house_transition_uses_live_grant_even_when_auto_predates_boot(self):
        event = self.house_event()
        event.data["old_state"].last_changed = datetime.fromtimestamp(self.t-3600, UTC)
        self.p.on_mode_change(event)
        self.assertEqual(self.house_marker()["from_ts"], self.t-3600)
        self.t += 1
        event = self.house_event()
        self.entities["input_text.vp_release_session"].last_changed = datetime.fromtimestamp(self.t-.1, UTC)
        self.p.on_mode_change(event)
        self.assertIsNone(self.house_marker())

    async def test_house_transition_cannot_be_extended_by_an_update_or_a_replay(self):
        event = self.house_event()
        self.p.on_mode_change(event)
        first = self.house_marker()
        self.assertIsNotNone(first)
        self.t += 4.7
        self.v.update(ta=self.t, tg=self.t, tc=self.t)
        new = event.data["new_state"]
        self.p.on_mode_change(types.SimpleNamespace(data=dict(old_state=new, new_state=new)))
        await self.p.tick(None)
        self.assertEqual(self.house_marker(), first)
        self.t = first["to_ts"] + 5
        await self.p.tick(None)
        self.assertIsNone(self.house_marker())
        self.p.on_mode_change(event)
        self.assertIsNone(self.house_marker())
        self.hass.services.async_call.assert_not_awaited()

    async def test_house_transition_lost_authority_is_final(self):
        for key, bad in (("input_boolean.vp_remote_owned", "off"), ("binary_sensor.remote_active", "off"),
                         ("input_boolean.vp_control_enabled", "off"), ("input_boolean.vp_control_paused", "on"),
                         ("input_boolean.vp_calibration_hold", "on"), ("sensor.vp_p1_status", "unknown"),
                         ("binary_sensor.vp_netverkoop_vrijgegeven", "on"), ("select.linked", "auto"),
                         ("input_text.vp_plan_session", iso(self.t-10))):
            with self.subTest(key=key):
                event = self.house_event()
                self.p.on_mode_change(event)
                self.assertIsNotNone(self.house_marker())
                good, self.states[key] = self.states[key], bad
                await self.p.tick(None)
                self.assertIsNone(self.house_marker())
                self.states[key] = good
                await self.p.tick(None)
                self.assertIsNone(self.house_marker())
                self.p.on_mode_change(event)
                self.assertIsNone(self.house_marker())
                self.t += 1
        self.hass.services.async_call.assert_not_awaited()

    def test_house_transition_requires_healthy_matched_discharge(self):
        for patch_ in (dict(healthy=False), dict(soc=15), dict(ack=None), dict(ack=0),
                       dict(ack=-640), dict(ack=630), dict(ac=584), dict(tc=NOW-9),
                       dict(ta=NOW-3), dict(tg=NOW-2.49), dict(ta=None)):
            with self.subTest(patch_=patch_):
                event = self.house_event()
                self.v.update(patch_)
                self.p.on_mode_change(event)
                self.assertIsNone(self.house_marker())
                self.v.update(healthy=True, soc=35)
                self.t += .01
        self.p.recovery.started = self.t-15
        self.p.on_mode_change(self.house_event())
        self.assertIsNone(self.house_marker())
        self.t += 1
        self.p.ev_status = lambda *args: (0, "Geblokkeerd")
        self.p.on_mode_change(self.house_event())
        self.assertIsNone(self.house_marker())

    def test_house_transition_rejects_restored_missing_and_indirect_edges(self):
        for previous in ("Stand-by", "Laden", "Verkopen", "unknown"):
            self.p.on_mode_change(self.house_event(previous))
        event = self.house_event()
        event.data["old_state"].attributes["restored"] = True
        self.p.on_mode_change(event)
        event = self.house_event()
        event.data["new_state"].attributes["restored"] = True
        self.p.on_mode_change(event)
        self.p.on_mode_change(self.house_event("NOM", "Ontladen"))
        first = self.house_event()
        self.house_event()
        self.p.on_mode_change(first)
        self.report.assert_not_called()
        self.p.on_mode_change(self.house_event())
        self.assertIsNotNone(self.house_marker())
        self.p.on_mode_change(types.SimpleNamespace(data={"old_state":None, "new_state":None}))
        self.assertIsNone(self.house_marker())

    async def test_house_transition_may_not_outlive_or_restore_an_operation(self):
        event = self.house_event()
        async with self.p.lock:
            self.p.on_mode_change(event)
        self.report.assert_not_called()
        self.p.on_mode_change(event)
        self.assertIsNone(self.house_marker())
        self.t += 1
        self.p.on_mode_change(self.house_event())
        self.assertIsNotNone(self.house_marker())
        await self.call(kind="charge", source="mixed", minutes=1)
        self.assertIsNone(self.house_marker())
        self.assertTrue(self.report.call_args.args[1]["active"])
        self.assertEqual(self.mode, "Laden")

    async def test_nom_exit_publishes_immediately_and_expires_from_event_not_heartbeat(self):
        event = self.nom_exit_event()
        expected = (self.t-30.375, self.t-.125)
        self.p.on_mode_change(event)
        self.assertEqual(self.nom_markers(), expected)
        self.assertFalse(self.report.call_args.args[1]["active"])
        self.t += 4.874
        await self.p.tick(None)
        self.assertEqual(self.nom_markers(), expected)
        self.t = expected[1]+5
        await self.p.tick(None)
        self.assertEqual(self.nom_markers(), (None, None))
        self.p.on_mode_change(event)
        self.assertEqual(self.nom_markers(), (None, None))
        self.hass.services.async_call.assert_not_awaited()

    def test_nom_exit_rejects_restored_stale_and_indirect_events(self):
        event = self.nom_exit_event()
        old, new = event.data["old_state"], event.data["new_state"]
        for prior in (None, types.SimpleNamespace(**{**vars(old), "state": "Ontladen"}),
                      types.SimpleNamespace(**{**vars(old), "attributes": {"restored": True}}),
                      types.SimpleNamespace(**{**vars(old), "last_changed": new.last_changed})):
            self.p.on_mode_change(types.SimpleNamespace(data={"old_state": prior, "new_state": new}))
        for current in (None, types.SimpleNamespace(**vars(new))):
            self.p.on_mode_change(types.SimpleNamespace(data={"old_state": old, "new_state": current}))
        new.attributes["restored"] = True
        self.p.on_mode_change(event)
        del new.attributes["restored"]
        self.t -= 1
        self.p.on_mode_change(event)
        self.report.assert_not_called()
        self.assertIsNone(self.p.nom_return_from_ts)
        self.assertIsNone(self.p.return_to_auto_ts)

    async def test_nom_exit_forgets_both_markers_on_safety_or_ownership_loss(self):
        for key, broken in (("input_boolean.vp_remote_owned", "off"), ("binary_sensor.remote", "off"),
                            ("select.linked", "auto"), ("sensor.vp_p1_status", "unknown"), (None, False)):
            with self.subTest(key=key):
                event = self.nom_exit_event()
                self.p.on_mode_change(event)
                self.assertEqual(self.nom_markers(), (self.t-30.375, self.t-.125))
                if key:
                    self.states[key] = broken
                else:
                    self.v["healthy"] = broken
                await self.p.tick(None)
                self.assertEqual(self.nom_markers(), (None, None))
                self.p.on_mode_change(event)
                self.assertEqual(self.nom_markers(), (None, None))
                self.v["healthy"] = True
                self.t += .25
        self.hass.services.async_call.assert_not_awaited()

    async def test_nom_exit_never_survives_another_mode_or_job(self):
        event = self.nom_exit_event()
        self.p.on_mode_change(event)
        self.mode = "Stand-by"
        self.p.on_mode_change(types.SimpleNamespace(data={"old_state": event.data["new_state"],
                                                       "new_state": types.SimpleNamespace(state=self.mode)}))
        self.assertEqual(self.nom_markers(), (None, None))
        event = self.nom_exit_event()
        self.p.on_mode_change(event)
        await self.call(kind="charge", source="mixed", minutes=1)
        self.assertEqual(self.nom_markers(), (None, None))
        self.p.on_mode_change(event)
        self.assertEqual(self.nom_markers(), (None, None))
        await self.call(action="stop")
        self.assertEqual(self.nom_markers(), (None, self.t))

    def boot_panel(self):
        self.hass.is_running = False
        entry = self.p.entry
        entry.data.update(reserve=dict(enabled=True, minimum_pct=15), profile_revision="A")
        entry.runtime_data["hardware"] = {k:k for k in (
            "soc_min", "soc_max", "remote_active", "battery_fault", "battery_warning", "inverter_fault", "system_fault")}
        self.hass.config_entries.async_get_entry.return_value = entry
        self.hass.config_entries.async_update_entry.side_effect = lambda e,data:setattr(e,"data",data)
        p = self.b.Panel(self.hass, entry, self.report)
        self.b.er.async_get.return_value.async_get_entity_id.return_value = "status"
        self.states.update({"soc_min":"10", "soc_max":"100", "status":"gereed", "remote_active":"on",
                            "input_boolean.vp_control_enabled":"on", "input_boolean.vp_control_paused":"off",
                            "input_boolean.vp_remote_owned":"on", "sensor.vp_p1_status":"ok",
                            "binary_sensor.vp_dispatch_confirmed":"on"})
        self.readings = dict(soc=12.8, battery_power=-15, grid_power=500, confirmed_setpoint=0)
        p.value = lambda e: self.mode if e == self.b.MODE else self.states.get(e, "off")
        p.rows = lambda t: rows()
        p.entity = lambda e: types.SimpleNamespace(attributes=dict(solve_started_at=iso(NOW)))
        p.sample = lambda k,*args: (self.readings[k], self.t)
        return p

    async def test_boot_requires_p1_measured_idle_and_confirmed_zero(self):
        p = self.boot_panel()
        self.assertTrue(p.snapshot(self.t)["idle"])
        for key, val in (("battery_power", 46), ("battery_power", -3201), ("confirmed_setpoint", 800)):
            with patch.dict(self.readings, {key:val}):
                self.assertFalse(p.snapshot(self.t)["idle"])
        for key, val in (("sensor.vp_p1_status", "unknown"), ("binary_sensor.vp_dispatch_confirmed", "off")):
            with patch.dict(self.states, {key:val}):
                self.assertFalse(p.snapshot(self.t)["idle"])
        p.sample = lambda k,*args: (self.readings[k], self.t-1)
        self.assertFalse(p.snapshot(self.t)["idle"])
        self.hass.is_running = True
        self.assertIsNone(self.b.Panel(self.hass, p.entry, self.report).recovery.startup_at)

    async def test_boot_persists_only_deadline_after_setup_until_recovered(self):
        p = self.boot_panel()
        initial = dict(p.entry.data)
        for n in range(31):
            self.t = NOW+n
            await p.tick(None)
        self.assertEqual(p.recovery.deadline, Q+1800)
        update = self.hass.config_entries.async_update_entry
        update.assert_not_called()
        self.hass.is_running = True
        self.hass.config_entries.async_get_entry.return_value = None
        await p.tick(None)
        update.assert_not_called()
        self.hass.config_entries.async_get_entry.return_value = p.entry
        for n in range(31, 35):
            self.t = NOW+n
            await p.tick(None)
        self.assertEqual(p.entry.data, {**initial, self.b.WAIT_LIMIT:Q+1800})
        update.assert_called_once()
        fresh = self.b.Panel(self.hass, p.entry, self.report)
        self.assertIsNone(fresh.job)
        self.assertIsNone(fresh.recovery.deadline)
        self.assertEqual(fresh.recovery.wait_limit, Q+1800)
        self.readings["soc"] = 15.2
        await p.tick(None)
        self.assertEqual(p.entry.data, initial)
        self.assertEqual(update.call_count, 2)
        self.hass.services.async_call.assert_not_awaited()

    async def test_peak_permission_survives_plan_handover_even_when_topup_is_off(self):
        self.v.update(soc=21.2)
        await self.p.tick(None)
        self.t += 1
        self.v.update(soc=20.4, rows=[])
        await self.p.tick(None)
        attrs = self.report.call_args.args[1]
        self.assertIs(attrs["peak_allowed"], True)
        self.assertFalse(attrs["enabled"])
        self.assertEqual((attrs["peak_floor_pct"], attrs["peak_resume_pct"]), (20, 21))
        self.t += 1
        self.v.update(soc=20, rows=rows())
        await self.p.tick(None)
        attrs = self.report.call_args.args[1]
        self.assertIs(attrs["peak_allowed"], False)
        self.assertIn("21%", attrs["peak_reason"])
        self.assertEqual(attrs["minimum_pct"], 15)
        self.assertEqual(attrs["recovery_w"], 0)
        self.hass.services.async_call.assert_not_awaited()

    async def test_peak_only_save_keeps_recovery_and_older_clients_keep_peak(self):
        self.p.cfg = r.settings(dict(minimum_pct=15, enabled=True, recovery_limit_w=620))
        self.v.update(soc=14)
        await self.p.tick(None)
        self.t += 30
        await self.p.tick(None)
        self.v.update(soc=14.4)
        await self.call(action="settings", peak_floor_pct=24)
        attrs = self.report.call_args.args[1]
        self.assertEqual(attrs["recovery_w"], 620)
        self.assertEqual(attrs["peak_resume_pct"], 25)
        self.assertIs(attrs["peak_allowed"], False)
        await self.call(action="settings", wait_min=50)
        saved = self.hass.config_entries.async_update_entry.call_args.kwargs["data"]["reserve"]
        self.assertEqual(saved["peak_floor_pct"], 24)
        with self.assertRaises(RuntimeError):
            await self.call(action="settings", peak_floor_pct=96)
        self.assertEqual(self.p.cfg["peak_floor_pct"], 24)
        self.hass.services.async_call.assert_not_awaited()

    async def test_charger_priority_stops_existing_job_and_rejects_restart(self):
        await self.call(kind="charge",source="mixed",minutes=5,target_pct=40)
        self.p.ev = Mock()
        self.p.ev_status = lambda now, v: (1380, "Laadsessie actief")
        await self.p.tick(None)
        self.assertIsNone(self.p.job)
        self.assertEqual(self.mode, "Automatisch")
        self.assertIn("laadpaalvoorrang", self.p.final["reason"])
        status = self.report.call_args.args[-1]
        self.assertEqual(status["ev_limit_w"], 1380)
        self.assertEqual(status["return_to_auto_ts"], self.t)
        self.assertFalse(status["peak_allowed"])
        self.assertFalse(status["sale_ok"])
        self.assertEqual(status["recovery_w"], 0)
        for kind in ("charge","sell"):
            with self.assertRaisesRegex(RuntimeError, "Laadpaalvoorrang"):
                await self.call(kind=kind,source="mixed",minutes=5,target_pct=40)
        self.p.ev_status = lambda now, v: (None, "Vrij")
        await self.p.tick(None)
        self.assertIsNone(self.p.job)
        self.assertEqual(self.mode, "Automatisch")

    async def test_stops_first_limit_and_does_not_rearm(self):
        await self.call(kind="charge",source="mixed",minutes=5,target_pct=40)
        self.assertEqual(self.mode,"Laden")
        self.v["soc"]=40
        await self.p.tick(None)
        self.assertEqual(self.mode,"Automatisch")
        self.assertFalse(self.p.job)
        self.assertEqual(self.p.final["reason"],"Laaddoel bereikt")
        self.assertIsNone(self.b.Panel(self.hass,self.p.entry,self.report).job)

    async def test_change_stop_deadline_and_interruption(self):
        await self.call(kind="charge",source="solar",minutes=4)
        old=self.p.job["id"]
        await self.call(kind="charge",source="grid",minutes=2)
        self.assertNotEqual(self.p.job["id"],old)
        self.t+=121
        await self.p.tick(None)
        self.assertEqual(self.p.final["reason"],"Eindtijd bereikt")
        await self.call(kind="charge",source="mixed",minutes=1)
        self.v["healthy"]=False
        await self.p.tick(None)
        self.assertEqual(self.mode,"Automatisch")
        self.assertFalse(self.p.job)

    async def test_user_mode_wins(self):
        await self.call(kind="charge",source="mixed",minutes=1)
        self.mode="Stand-by"
        await self.p.tick(None)
        self.assertEqual(self.mode,"Stand-by")
        self.assertIsNone(self.p.job)

    async def test_sale_policy_has_priority_over_explicit_confirmation(self):
        self.states["input_select.vp_netverkoop"]="Uit"
        data=dict(kind="sell",source="fixed",power_w=1000,minutes=25,override=True)
        with self.assertRaises(RuntimeError):await self.call(**data)
        self.states["input_select.vp_netverkoop"]="Alleen met knop"
        await self.call(**data)
        self.assertEqual(self.mode,"Verkopen")
        self.states["input_select.vp_netverkoop"]="Uit"
        await self.p.tick(None)
        self.assertEqual(self.mode,"Automatisch")

    async def test_sale_option_is_added_only_for_an_accepted_request(self):
        options = ["Automatisch", "Laden", "Ontladen", "Stand-by", "NOM"]
        selector = types.SimpleNamespace(state=self.mode, attributes={"options":options})
        self.p.entity = lambda name: selector if name == self.b.MODE else None
        data = dict(kind="sell", source="fixed", power_w=500, minutes=2, override=True)
        self.states["input_text.vp_kookstatus"] = "unknown"
        with self.assertRaises(RuntimeError):
            await self.call(**data)
        self.hass.services.async_call.assert_not_awaited()
        self.assertEqual(self.mode, "Automatisch")
        self.assertNotIn("Verkopen", options)
        def handle(domain, service, payload, **kwargs):
            self.assertEqual(payload["entity_id"], self.b.MODE)
            if service == "set_options":
                self.assertTrue(kwargs["blocking"])
                self.assertEqual(payload["options"], [*options, "Verkopen"])
                selector.attributes.update(options=payload["options"])
                return
            self.assertIn(payload["option"], selector.attributes["options"])
            self.change(domain, service, payload)
        self.hass.services.async_call.side_effect = handle
        self.states["input_text.vp_kookstatus"] = ""
        await self.call(**data)
        self.assertEqual(self.mode, "Verkopen")
        self.assertEqual(self.hass.services.async_call.await_count, 2)
        self.assertEqual(self.p.sale_attempts["accepted"], 1)

    async def test_sale_preserves_previous_yaml_options_until_restart_and_rejects_unknown_options(self):
        old = ["Automatisch", "Laden", "Ontladen", "Stand-by"]
        selector = types.SimpleNamespace(state=self.mode, attributes={"options": old + ["Unknown"]})
        self.p.entity = lambda name: selector if name == self.b.MODE else None
        with self.assertRaises(RuntimeError):
            await self.p.mode("Verkopen")
        self.hass.services.async_call.assert_not_awaited()
        selector.attributes["options"] = old
        def handle(domain, service, payload, **kwargs):
            if service == "set_options":
                self.assertEqual(payload["options"], old + ["Verkopen"])
            else:
                self.change(domain, service, payload)
        self.hass.services.async_call.side_effect = handle
        await self.p.mode("Verkopen")
        self.assertEqual(self.mode, "Verkopen")

    async def test_sale_waits_only_through_bounded_handover(self):
        await self.call(kind="sell",source="fixed",power_w=1000,minutes=25,override=True)
        self.p.last_progress=Q+899
        self.t=Q+903
        self.v.update(rows=[],tg=self.t)
        self.p.entity=lambda e:types.SimpleNamespace(state="ready",attributes={"valid":True,"valid_until":iso(Q+900)})
        await self.p.tick(None)
        self.assertTrue(self.p.job["sale_hold"])
        self.t+=3
        self.v.update(rows=rows(Q+900),tg=self.t)
        await self.p.tick(None)
        self.assertFalse(self.p.job["sale_hold"])
        await self.call(action="stop")
        self.assertEqual(self.mode,"Automatisch")

    async def test_reserve_finishes_after_inverter_stops_at_last_step(self):
        self.p.cfg = r.settings(dict(minimum_pct=15, enabled=True))
        self.v.update(soc=10.8, ack=0)
        for n in range(31):
            self.t=NOW+n
            self.v.update(ta=self.t)
            await self.p.tick(None)
        attrs=lambda:self.report.call_args.args[1]
        self.assertEqual(attrs()["recovery_w"],800)
        self.states["sensor.vp_p1_status"]="ok"
        self.v.update(soc=14.8,ack=800,ack_target=15.2)
        for n in range(1,25):
            self.t+=1
            self.v.update(ta=self.t,tc=self.t,ac=-800 if n < 4 else -15)
            await self.p.tick(None)
            self.assertEqual(attrs()["recovery_w"],800 if n<14 else 0)
            if n>=14:self.v.update(ack=0)
        self.assertEqual(attrs()["minimum_pct"],15)
        self.assertEqual(attrs()["status_text"],"Binnen herstelmarge")
        self.v.update(soc=14)
        for n in range(31):
            self.t+=1
            self.v.update(ta=self.t)
            await self.p.tick(None)
        self.assertEqual(attrs()["recovery_w"],800)

    async def test_planned_ack_and_wrong_limit_do_not_end_recovery(self):
        self.p.cfg = r.settings(dict(minimum_pct=15, enabled=True, delay_s=0))
        self.states["sensor.vp_p1_status"]="ok"
        await self.sample(NOW, soc=13.6, ack=0)
        for n in range(1,36):
            await self.sample(NOW+n, soc=14.8, ack=1720 if n<12 else 800, ac=-15, tc=NOW+n,
                              ack_target=100 if n<24 else 15.2, rows=rows(when=0 if n<12 or n>=24 else 2))
            self.assertIsNone(self.p.recovery.finished_at)
            self.assertIsNone(self.p.stopped.first)
        for n in range(36,47):
            await self.sample(NOW+n, rows=rows(), tc=NOW+n)
        self.assertEqual(self.p.recovery.finished_at,14.8)

    async def test_wrong_ack_energy_does_not_prove_this_command_charged(self):
        self.v.update(soc=14.8)
        await self.call(kind="charge", source="mixed", power_w=800, target_pct=15.2, minutes=5)
        for n in range(1,14):
            await self.sample(NOW+n, tc=NOW+n, ack=800, ack_target=100 if n<3 else 15.2,
                              ac=-820 if n<3 else -15)
        self.assertGreater(self.p.final["session_kwh"],0)
        self.assertEqual(self.p.final["reason"],self.b.NO_CHARGE_NEAR_TARGET)

    async def test_lower_stop_requires_explicit_adjacent_percentages_and_is_not_sticky(self):
        self.v.update(soc=14.8,ack=1720,ack_target=16)
        base = dict(kind="charge",source="mixed",power_w=1720,minutes=3,target_pct=16,stop_pct=15.6)
        for delta in (dict(target_pct=100.4,stop_pct=100),dict(target_pct=16.1),
                      dict(stop_pct=15.2), dict(stop_pct=True),dict(stop_pct=None),
                      dict(stop_pct=15.5),dict(stop_pct=16),dict(minutes=1441),
                      dict(source="surplus"),dict(stop_pct=14.8,target_pct=15.2),dict(power_w=3690),
                      dict(kind="sell",source="solar"),dict(override=True),dict(energy_kwh=0),
                      dict(stop_pct=15.600000001),dict(target_pct=16.000000001)):
            with self.subTest(delta=delta), self.assertRaises(RuntimeError):
                await self.call(**{**base, **delta})
            self.assertIsNone(self.p.job)
        await self.call(**base)
        self.assertEqual(self.p.job["target_pct"],16)
        self.assertEqual(self.p.job["stop_pct"],15.6)
        attrs = self.report.call_args.args[1]
        self.assertEqual(attrs["status_text"], "Laden tot 15,6%")
        self.assertEqual((attrs["stop_pct"],attrs["target_pct"]), (15.6,16))
        for n in range(1,13):
            await self.sample(NOW+n,soc=15.2,tc=NOW+n,ac=-1720)
        self.assertEqual(self.mode,"Laden")
        await self.sample(NOW+13,soc=15.6,ts=NOW+13,tc=NOW+13)
        self.assertIsNone(self.p.job)
        self.assertEqual(self.mode,"Automatisch")
        self.assertEqual(self.p.final["measured_pct"],15.6)
        self.assertEqual(self.p.final["goal_pct"],15.6)
        self.assertEqual(self.p.final["limit_pct"],16)
        self.assertIn("Laaddoel bereikt",self.p.final["reason"])
        await self.sample(NOW+14,soc=15.2)
        self.assertIsNone(self.p.job)
        del base["stop_pct"]
        await self.call(**base)
        await self.sample(NOW+15,soc=15.6,tc=NOW+15)
        self.assertNotIn("stop_pct", self.p.job)
        self.assertEqual(self.mode,"Laden")

    async def test_goal_at_physical_ceiling_requires_verified_rest_and_never_restarts(self):
        self.states["sensor.vp_p1_status"]="ok"
        for goal,stable,expected in ((100,99.6,"under"), (100,100,"exact"),
                                     (79.6,79.2,"under"), (79.6,79.6,"exact")):
            below = round(goal-.4,1)
            self.v.update(soc=below, high=goal, ac=-12, ack=0, ack_target=goal)
            await self.call(kind="charge", source="mixed", power_w=800, target_pct=goal)
            self.assertNotIn("stop_pct",self.p.job)
            t = self.t
            await self.sample(t+1, ac=-800, ack=800, tc=t+1, ts=t+1)
            await self.sample(t+2, soc=goal, tc=t+2, ts=t+2)
            self.assertIsNone(self.p.job)
            self.assertEqual(self.p.final["outcome"], "pending")
            self.assertEqual((self.p.final["goal_pct"],self.p.final["limit_pct"]), (goal,goal))
            self.assertNotIn("doel bevestigd", self.p.notice)
            calls = self.hass.services.async_call.await_count
            for n in range(3,55):
                await self.sample(t+n,soc=stable,ac=-12,tc=t+n,ts=t+n,ack=0)
                self.assertEqual(self.mode,"Automatisch")
                self.assertIsNone(self.p.job)
            self.assertEqual(self.hass.services.async_call.await_count,calls)
            self.assertEqual(self.p.final["outcome"],expected)
            self.assertEqual("doel bevestigd" in self.p.notice,expected=="exact")

    async def test_manual_pair_respects_maximum_source_and_earliest_limit(self):
        attrs = lambda: self.report.call_args.args[1]
        args = dict(kind="charge", power_w=3200, minutes=15, stop_pct=79.6, target_pct=80,
                    quarter_end=True, energy_kwh=.01)
        for high in (None, 101, 15, True, float("nan")):
            self.v.update(healthy=False,high=high)
            await self.p.tick(None)
            self.assertIsNone(attrs()["maximum_pct"])
        self.v.update(soc=79.2, high=79.9, healthy=True)
        with self.assertRaises(RuntimeError):
            await self.call(source="grid", **args)
        self.v.update(high=80)
        for source in ("mixed", "grid", "solar"):
            await self.call(source=source, **args)
            j = self.p.job
            self.assertEqual((j["source"],j["stop_pct"],j["target_pct"],j["power_w"]), (source,79.6,80,3200))
            self.assertEqual(attrs()["maximum_pct"],80)
            self.assertEqual(j["until_ts"], Q+900)
            self.assertNotIn("proef",attrs()["status_text"].lower())
            t = self.t
            await self.sample(t+1, ac=-3200)
            await self.sample(t+13, ac=-3200)
            self.assertIsNone(self.p.job)
            self.assertTrue(self.p.final["reason"].startswith("Energiehoeveelheid bereikt"))
        self.v.update(high=100)
        await self.call(kind="charge", source="solar", stop_pct=99.6, target_pct=100)
        self.assertEqual(self.p.job["until_ts"], self.t+86400)
        await self.call("stop")
        with self.assertRaises(RuntimeError):
            await self.call(kind="charge", source="solar", stop_pct=99.6, minutes=1)

    async def test_delayed_conditional_edit_cannot_restart_or_replace_another_command(self):
        args = dict(kind="charge", source="mixed", minutes=5, stop_pct=60, target_pct=60.4)
        await self.call(**args)
        first = self.p.job["id"]
        await self.call(command_id=first, **args)
        second = self.p.job["id"]
        self.assertNotEqual(first, second)
        self.assertNotIn("command_id", self.p.job)
        for invalid in (first, True, None, ""):
            with self.assertRaises(RuntimeError):
                await self.call(command_id=invalid, **args)
            self.assertEqual(self.p.job["id"], second)
        self.t += 300
        with self.assertRaises(RuntimeError):
            await self.call(command_id=second, **args)
        await self.p.tick(None)
        self.assertIsNone(self.p.job)
        with self.assertRaises(RuntimeError):
            await self.call(command_id=second, **args)
        await self.call(**args)
        latest = self.p.job["id"]
        await self.sample(self.t+1,soc=60)
        await self.sample(self.t+2,soc=59.6)
        with self.assertRaises(RuntimeError):
            await self.call(command_id=latest, **args)
        self.assertIsNone(self.p.job)
        self.assertEqual(self.mode, "Automatisch")

    async def test_driver_completion_before_panel_blocks_edit_and_preserves_peak(self):
        self.states["sensor.vp_p1_status"]="ok"
        args = dict(kind="charge", source="mixed", minutes=5, stop_pct=60, target_pct=60.4)
        for peak,level,outcome in ((60.4,60,"over"), (60,59.6,"unknown")):
            self.v.update(soc=59.6)
            await self.call(**args)
            current = self.p.job["id"]
            self.p.entry.runtime_data.update(vp_charge_completed_id=current, vp_charge_completed_soc=peak)
            with self.assertRaises(RuntimeError):
                await self.call(command_id=current, **args)
            t=self.t+1
            await self.sample(t,soc=level,tc=t,ts=t,ack=800)
            self.assertIsNone(self.p.job)
            for n in range(1,52):
                await self.sample(t+n,soc=60,ac=-12,tc=t+n,ts=t+n,ack=0)
            self.assertEqual(self.p.final["outcome"],outcome)
            self.assertEqual(self.p.final["max_seen_pct"],peak)

    async def test_manual_pair_never_inherits_a_lower_inverter_cutoff_as_success(self):
        self.v.update(soc=14.8,ack=1720,ack_target=16)
        await self.call(kind="charge",source="mixed",power_w=1720,minutes=3,target_pct=16,stop_pct=15.6)
        await self.sample(NOW+1,soc=15.2,high=15.2,tc=NOW+1)
        self.assertIsNone(self.p.job)
        self.assertIn("verlaagd",self.p.final["reason"])
        self.v["high"] = 100
        await self.call(kind="charge",source="solar",target_pct=80.4,stop_pct=80)
        self.p.entry.runtime_data["vp_charge_limit_changed_id"] = self.p.job["id"]
        await self.sample(NOW+2,tc=NOW+2)
        self.assertIsNone(self.p.job)
        self.assertIn("verlaagd",self.p.final["reason"])

    async def test_event_uses_same_guarded_stop_and_rejects_stale_report(self):
        self.states["sensor.vp_p1_status"]="ok"
        self.v.update(soc=15.6,ack_target=16.4,ack=1720)
        await self.call(kind="charge",source="mixed",power_w=1720,minutes=3,target_pct=16.4,stop_pct=16)
        def event(level=16, at=NOW+.3, restored=False, unit="%"):
            sample = types.SimpleNamespace(state=str(level),attributes=dict(
                source_reported_ts=at,unit_of_measurement=unit,restored=restored))
            return types.SimpleNamespace(data={"new_state":sample})
        self.t = NOW+.33
        self.v.update(soc=16,ts=NOW+.3,tc=NOW+.2,ta=NOW+.15)
        for wrong in (event(at=NOW-.5),event(level=15.6),event(restored=True),
                      event(at=NOW+1),event(unit="W"),event(level="unavailable")):
            await self.p.on_charge_sample(wrong)
            self.assertEqual(self.mode,"Laden")
        async with self.p.lock:
            await self.p.on_charge_sample(event())
        self.assertEqual(self.mode,"Laden")
        await self.p.on_charge_sample(event())
        self.assertEqual(self.mode,"Automatisch")
        self.assertEqual(self.p.final["finished_ts"],NOW+.33)
        self.assertEqual(self.p.final["outcome"],"pending")
        await self.p.on_charge_sample(event())
        self.assertEqual(self.hass.services.async_call.await_count,2)

    async def test_end_reading_observes_only_and_detects_a_later_increase(self):
        for later,expected in [(16.4,"over"), (16.0,"exact"), (15.6,"under")]:
            self.v.update(soc=15.6,ack_target=16.4,ack=1720)
            self.states['sensor.vp_p1_status']="ok"
            await self.call(kind="charge",source="mixed",power_w=1720,minutes=3,target_pct=16.4,stop_pct=16)
            t=self.t+1
            await self.sample(t,tc=t,ts=t,soc=16,ac=-1720)
            original=self.p.final
            self.assertEqual(original["outcome"],"pending")
            self.assertNotIn("bereikt",self.p.notice)
            calls=self.hass.services.async_call.await_count
            for n in range(1,61):
                ts=t+5*(n//5)
                await self.sample(t+n,tc=t+n,ts=ts,ack=0 if n>=2 else 1720,
                                  soc=later if n>=5 else 16, ac=-600 if n<7 else -15)
                if n<52:self.assertEqual(self.p.final["outcome"],"pending")
            self.assertEqual(self.p.final["outcome"],expected)
            self.assertEqual(self.p.final["stable_pct"],later)
            self.assertEqual(self.hass.services.async_call.await_count,calls)
            self.assertEqual(self.p.notice,self.p.final["verdict"])
            self.assertEqual(original["outcome"],"pending")
            self.assertEqual("doel bevestigd" in self.p.notice,expected=="exact")
            self.assertIsNone(self.p.job)

    async def test_no_false_end_confirmation_on_rebound_or_changed_dispatch_during_runout(self):
        def observe(n,ack=0,soc=16,ts=None):
            return monitor.observe(NOW+n,eligible=True,ac=-15,ta=NOW+n,soc=soc,
                                   ts=NOW+n if ts is None else ts,ack=ack,tc=NOW+n)
        for ack in (800,-1720,250):
            monitor=r.ChargeEndCheck(NOW,16,16,1720)
            self.assertEqual(observe(1,1720,ts=NOW-1),"pending")
            self.assertEqual(observe(2,ack,ts=NOW-1),"changed")
        monitor=r.ChargeEndCheck(NOW,16,16,1720)
        self.assertEqual(observe(1,ts=NOW-1),"pending")
        self.assertEqual(observe(2,1720,ts=NOW-1),"changed")
        monitor=r.ChargeEndCheck(NOW,16,16,1720)
        for n in range(1,46):
            self.assertEqual(observe(n,soc=15.6 if n==7 else 16),"pending")
        self.assertEqual(observe(46),"unknown")

    async def test_end_reading_rejects_missing_evidence_and_replacement(self):
        for mutation, expected in ((dict(ack=800),"changed"),(dict(ac=-120),"changed"),
                                   (dict(ts=NOW),"unknown"),(dict(healthy=False),"unknown"),
                                   (dict(tc=NOW),"unknown"),(dict(ta=NOW),"unknown")):
            monitor=r.ChargeEndCheck(NOW,16,16)
            def observe(n,**edits):
                row=dict(eligible=True,ac=-13,ta=NOW+n,soc=16,ts=NOW+n,ack=0,tc=NOW+n)
                if "healthy" in edits:edits["eligible"]=edits.pop("healthy")
                return monitor.observe(NOW+n,**{**row,**edits})
            for n in range(1,15):self.assertEqual(observe(n),"pending")
            self.assertEqual(observe(15,**mutation),expected)
        self.v.update(soc=14.8,ack_target=15.2,ack=800)
        self.states['sensor.vp_p1_status']="ok"
        await self.call(kind="charge",source="mixed",power_w=800,minutes=3,target_pct=15)
        await self.sample(NOW+1,soc=15.2,ts=NOW+1,tc=NOW+1)
        self.assertEqual(self.p.final["goal_pct"],15)
        self.assertEqual(self.p.final["limit_pct"],15.2)
        await self.call(kind="charge",source="mixed",power_w=800,minutes=3,target_pct=16)
        self.assertIsNone(self.p.end_check)
        self.assertEqual(self.p.final["outcome"],"unknown")
        self.assertTrue(self.p.job)

    async def test_trial_idle_and_conditional_cancellation(self):
        self.v.update(soc=14.8,ack=1720,ack_target=16)
        args = dict(kind="charge",source="mixed",power_w=1720,minutes=3,target_pct=16,stop_pct=15.6)
        await self.call(**args)
        old = self.p.job["id"]
        await self.call(**args)
        with self.assertRaises(RuntimeError):
            await self.call("stop",command_id=old)
        await self.sample(NOW+1,soc=14.8,tc=NOW+1,ac=-1720)
        for n in range(2,13):
            await self.sample(NOW+n,soc=15.2,tc=NOW+n,ac=-14)
            if n<12:self.assertIsNotNone(self.p.job)
        self.assertIsNone(self.p.job)
        self.assertIn("meetstap",self.p.final["reason"])
        self.assertNotIn("bereikt",self.p.final["reason"])
        await self.call(**args)
        await self.call("stop",command_id=self.p.job["id"])
        self.assertIsNone(self.p.job)

    async def test_trial_stop_never_calls_overshoot_or_rebound_exact(self):
        for end,expected in [(16,"overschreden"), (15.2,"teruggezakt")]:
            self.v.update(soc=14.8,ack=1720,ack_target=16)
            await self.call(kind="charge",source="mixed",power_w=1720,minutes=3,target_pct=16,stop_pct=15.6)
            if end < 15.6:
                self.p.entry.runtime_data["vp_charge_completed_id"] = self.p.job["id"]
            await self.sample(self.t+1,soc=end,tc=self.t)
            self.assertIsNone(self.p.job)
            self.assertIn(expected,self.p.final["reason"])
            self.assertEqual(self.p.return_to_auto_ts,self.t)

    async def test_manual_charge_stops_on_real_idle_near_target(self):
        self.v.update(soc=10.8)
        await self.call(kind="charge",source="mixed",minutes=15,target_pct=15)
        self.v.update(soc=14.8,ack=800,ac=-15,ack_target=15.2)
        for n in range(11):
            self.t+=1
            self.v.update(ta=self.t,tc=self.t)
            await self.p.tick(None)
        self.assertEqual(self.mode,"Automatisch")
        self.assertIn("meetstap",self.p.final["reason"])

    async def sample(self, t, **values):
        self.t = t
        self.v.update(ta=t, tg=t, **values)
        await self.p.tick(None)

    async def test_replay_edits_quarter_gap_and_physical_stop(self):
        # Reproduce the four dashboard commands, including two identical edits.
        self.states["input_select.vp_price_source"] = "A"
        self.p.model = dict(capacity_wh=8000)
        edits = {-158:800, -119:1500, -89:1500, -63:1720}
        energy = amount = 0
        previous = None
        for delta in range(-158,47):
            self.t = Q+delta
            if delta in edits:
                requested = edits[delta]
                await self.call(kind="charge", source="mixed", power_w=requested, minutes=15, target_pct=40)
                self.assertEqual(self.p.job["progress_kwh"], 0)
            idle = -53 <= delta < -45 or delta >= 36
            soc = 39.6 if idle else 39.2
            measured = 0 if idle else requested
            price = .1911533 if delta < 0 else .189677
            await self.sample(self.t, ac=-measured if measured else -15, soc=soc, ack=requested, ack_target=40, tc=self.t, grid=2400,
                              buy=None if 0 <= delta < 4 else price)
            if previous is not None:
                part = (previous+measured)/7200000
                energy += part
                amount += part*(.1911533 if delta <= 0 else .189677)
            previous = measured
            if delta == 46:
                break
            a = self.report.call_args.args[1]
            self.assertTrue(a["active"])
            self.assertEqual(a["capacity_kwh"], 8)
            self.assertEqual(a["session_started_ts"], Q-158)
            self.assertEqual(a["session_count"], sum(i <= delta for i in edits))
            self.assertAlmostEqual(a["session_kwh"], energy, delta=.0000051)
            if 1 <= delta < 4:
                self.assertIsNone(a["session_eur"])
            else:
                self.assertAlmostEqual(a["session_eur"], amount, delta=.0000051)
        self.assertEqual(self.mode, "Automatisch")
        result = self.p.final
        self.assertIn("meetstap", result["reason"])
        self.assertEqual(result["session_count"], 4)
        self.assertGreater(result["session_kwh"], result["progress_kwh"])
        self.assertAlmostEqual(result["session_eur"], amount, delta=.0000051)
        self.assertAlmostEqual(result["session_kwh"], energy, delta=.0000051)

    async def test_session_does_not_advance_replacement_energy_limit(self):
        cmd = dict(kind="charge", source="mixed", minutes=15)
        await self.call(**cmd)
        for n in range(46):
            await self.sample(NOW+n)
        self.assertAlmostEqual(self.p.job["session_kwh"], .01)
        await self.call(**cmd, energy_kwh=.01)
        for n in range(45, 90):
            await self.sample(NOW+n)
            self.assertTrue(self.p.job)
        await self.sample(NOW+90)
        self.assertEqual(self.p.final["reason"], "Energiehoeveelheid bereikt")
        self.assertAlmostEqual(self.p.final["progress_kwh"], .01)
        self.assertAlmostEqual(self.p.final["session_kwh"], .02)
        await self.call(**cmd)
        self.assertEqual(self.p.job["session_count"], 1)
        self.assertEqual(self.p.job["session_kwh"], 0)

    async def test_replacement_sale_session_resets_on_direction_and_restart(self):
        cmd = dict(kind="sell", source="fixed", minutes=10, power_w=1200, override=True)
        await self.call(**cmd)
        for n in range(10):
            await self.sample(NOW+n, grid=-1200)
        await self.call(**cmd)
        await self.call(**cmd)
        for n in range(10, 16):
            await self.sample(NOW+n, grid=-1200)
        self.assertEqual(self.p.job["session_count"], 3)
        self.assertEqual(self.p.job["session_kwh"], .005)
        self.assertEqual(self.p.job["session_eur"], .0006)
        await self.call(kind="charge", source="mixed", minutes=5)
        self.assertEqual(self.p.job["session_count"], 1)
        self.assertEqual(self.p.job["session_kwh"], 0)
        self.assertFalse(self.b.Panel(self.hass,self.p.entry,self.report).final)

    async def test_pending_cost_can_be_completed_after_stop_without_restarting(self):
        self.states["input_select.vp_price_source"] = "A"
        self.t = Q-1
        await self.call(kind="charge", source="mixed", minutes=4)
        await self.sample(Q-1)
        await self.sample(Q+1, buy=None)
        await self.call(action="stop")
        old_result = self.p.final
        self.assertIsNone(old_result["session_eur"])
        await self.sample(Q+4, buy=.12)
        self.assertIsNone(old_result["session_eur"])
        self.assertEqual(self.p.final["session_eur"], round((.25+.12)*800/3600000,5))
        self.assertEqual(self.p.final["amount_eur"], self.p.final["session_eur"])
        self.assertEqual(self.mode,"Automatisch")

    async def test_short_return_marker_before_and_after_stop(self):
        for cmd in (dict(kind="charge",source="mixed"),dict(kind="sell",source="solar")):
            await self.call(**cmd,minutes=5)
            attrs = lambda:self.report.call_args.args[1]
            self.assertIsNone(attrs()["return_to_auto_ts"])
            await self.call(action="stop")
            before = self.report.call_args_list[-2].args[1]
            self.assertTrue(before["active"])
            self.assertEqual(before["until_ts"],0)
            self.assertEqual(before["return_to_auto_ts"],self.t)
            self.assertFalse(attrs()["active"])
            self.assertEqual(attrs()["return_to_auto_ts"],self.t)
            await self.sample(self.t+4)
            self.assertEqual(attrs()["return_to_auto_ts"],self.t-4)
            await self.sample(self.t+1)
            self.assertIsNone(attrs()["return_to_auto_ts"])

    async def test_no_marker_for_interruption_or_other_mode_or_expired_retry(self):
        cmd = dict(kind="charge",source="mixed",minutes=5)
        await self.call(**cmd)
        await self.sample(NOW+1,healthy=False)
        self.assertIsNone(self.p.return_to_auto_ts)
        self.v["healthy"] = True
        await self.call(**cmd)
        self.mode = "Stand-by"
        await self.sample(NOW+2)
        self.assertIsNone(self.p.return_to_auto_ts)
        await self.call(**cmd)
        self.hass.services.async_call.side_effect = RuntimeError("interrupted")
        with self.assertRaises(RuntimeError):
            await self.call(action="stop")
        self.hass.services.async_call.side_effect = self.change
        await self.sample(NOW+9)
        self.assertIsNone(self.p.return_to_auto_ts)

    def setup_diagnostics(self):
        self.p.hw.update(remote_active="binary_sensor.own", writer_number="number.setpoint")
        self.states.update({"sensor.vp_p1_status":"ok", "number.setpoint":"800"})
        self.v.update(ts=NOW, tc=NOW, ack=800, ack_target=15.2, ac=-798, soc=14.8)
        values = {"binary_sensor.own": "demo_dispatch_active",
                  "sensor.renamed":"demo_dispatch_soc_target"}
        self.links = {e: types.SimpleNamespace(disabled_by=None, config_entry_id="own",
                       device_id="battery", platform=self.b.DRIVER, unique_id=u)
                      for e,u in values.items()}
        registry = self.b.er.async_get.return_value
        registry.async_get.side_effect = self.links.get
        registry.async_get_entity_id.side_effect = lambda kind, platform, uid: next(
            (k for k,v in values.items() if v == uid),None)
        self.target=types.SimpleNamespace(state="15.2", last_reported=datetime.fromtimestamp(NOW,UTC),
                                          attributes={"unit_of_measurement":"%"})
        self.p.entity=lambda eid: self.target if eid == "sensor.renamed" else None
        return lambda:self.report.call_args.args[1]

    async def test_shadow_diagnostics_do_not_mutate_manual_request_or_meter(self):
        status=self.setup_diagnostics()
        await self.call(kind="charge",source="mixed",power_w=800,target_pct=15.2,minutes=10)
        self.report.reset_mock()
        for n, level in enumerate((-798, -16, -15, -780),1):
            await self.sample(NOW+n, ac=level)
            attrs = status()
            self.assertEqual(attrs["power_w"],800)
            self.assertEqual(attrs["charge_shadow"]["proposed_w"],250)
            self.assertEqual(attrs["charge_shadow"]["context"],"manual")
        self.assertEqual(attrs["charge_dips"]["resumed"],1)
        self.assertEqual(attrs["actual_w"],780)
        self.assertAlmostEqual(self.p.meter.energy,(798+780)/7200000)
        self.assertEqual(self.report.call_count,4)
        self.assertEqual(self.hass.services.async_call.await_count,1)
        self.assertEqual(self.mode,"Laden")
        await self.sample(NOW+5, ac=-12)
        await self.call("stop")
        self.assertEqual(status()["charge_dips"]["last"]["result"],"command_ended")
        self.assertEqual(status()["charge_shadow"]["status"],"inactive")
        self.assertEqual(self.mode,"Automatisch")

    async def test_confirmed_charge_that_never_started_is_not_a_resumed_dip(self):
        status = self.setup_diagnostics()
        await self.call(kind="charge", source="mixed", power_w=800, target_pct=15.2, minutes=5)
        for n in range(1, 12):
            self.target.last_reported = datetime.fromtimestamp(NOW+n, UTC)
            await self.sample(NOW+n, ts=NOW+n, tc=NOW+n, ac=-15)
        self.assertEqual(self.mode, "Automatisch")
        self.assertEqual(self.p.final["reason"], self.b.NO_CHARGE_NEAR_TARGET)
        self.assertEqual(self.p.final["progress_kwh"], 0)
        self.assertEqual(status()["charge_dips"]["count"], 0)
        self.assertEqual(self.p.return_to_auto_ts, NOW+11)

    async def test_same_power_after_edit_still_requires_the_new_hardware_target(self):
        self.v.update(soc=15.6, ack=250, ac=-15, ta=NOW, tc=NOW)
        await self.call(kind="charge", source="mixed", power_w=250, target_pct=16, minutes=3)
        for n in range(1, 24):
            target = 18.4 if n < 12 else None if n == 12 else 16.0
            await self.sample(NOW+n, tc=NOW+n, ack_target=target)
            if n < 13:
                self.assertIsNone(self.p.manual_stop.first)
            if n < 23:
                self.assertEqual(self.mode, "Laden")
        self.assertEqual(self.mode, "Automatisch")
        self.assertEqual(self.p.final["reason"], self.b.NO_CHARGE_NEAR_TARGET)

    async def test_new_goal_rejects_pre_command_and_pre_ack_rest(self):
        self.v.update(soc=15.6, ack=250, ack_target=16, ac=-15, ta=NOW-3, tc=NOW-1)
        await self.call(kind="charge", source="mixed", power_w=250, target_pct=16, minutes=3)
        self.t = NOW+1
        await self.p.tick(None)
        self.assertIsNone(self.p.manual_stop.first)
        await self.sample(NOW+2, tc=NOW+1.8)
        self.assertEqual(self.p.manual_stop.first, NOW+2)
        for n in range(3, 12):
            await self.sample(NOW+n, tc=NOW+n)
            self.assertEqual(self.mode, "Laden")
        await self.sample(NOW+12, tc=NOW+12)
        self.assertEqual(self.mode, "Automatisch")

    async def test_actual_250_w_start_uses_only_samples_since_confirmation(self):
        # Seconds relative to a real command. The AC sample at 0.48 s was
        # observed before the 0.87 s HA confirmation. Do not use it as rest.
        self.v.update(soc=15.6, ack=250, ac=-15)
        await self.call(kind="charge", source="mixed", power_w=250, target_pct=16, minutes=3)
        self.v.update(ack_target=16)
        for wall, ac, tc in ((1.11,.48,.87), (3.11,2.29,.87), (4.11,3.20,.87),
                             (6.11,5.92,5.79), (9.11,8.60,5.79), (12.11,11.31,10.81)):
            self.t = NOW+wall
            self.v.update(ta=NOW+ac, tc=NOW+tc)
            await self.p.tick(None)
            self.assertEqual(self.mode, "Laden")
        self.assertEqual(self.p.manual_stop.first, NOW+2.29)
        # Synthetic continuation. No assumption about what the hardware
        # would have done after the original command ended.
        await self.sample(NOW+12.28, tc=NOW+10.81)
        self.assertEqual(self.mode, "Laden")
        await self.sample(NOW+12.30, tc=NOW+10.81)
        self.assertEqual(self.mode, "Automatisch")
        self.assertEqual(self.p.final["reason"], self.b.NO_CHARGE_NEAR_TARGET)

    async def test_late_first_charge_interrupts_rest_before_ten_seconds(self):
        self.v.update(soc=15.6, ack=250, ac=-15)
        await self.call(kind="charge", source="mixed", power_w=250, target_pct=16, minutes=3)
        for n in range(1, 13):
            await self.sample(NOW+n, tc=NOW+n, ack_target=15.6 if n < 3 else 16)
        await self.sample(NOW+12.99, tc=NOW+12.9, ack_target=16, ac=-249)
        self.assertIsNone(self.p.manual_stop.first)
        await self.sample(NOW+14, tc=NOW+14, ack_target=16, ac=-251)
        self.assertEqual(self.mode, "Laden")
        await self.sample(NOW+15, soc=16)
        self.assertEqual(self.p.final["reason"], "Laaddoel bereikt")

    async def test_edit_ack_loss_and_power_change_start_fresh_rest_intervals(self):
        self.v.update(soc=15.6, ack=800, ack_target=16, ac=-15)
        cmd = dict(kind="charge", source="mixed", power_w=1720, target_pct=16, minutes=3)
        await self.call(**cmd)
        for n in range(1, 11):
            await self.sample(NOW+n, tc=NOW+n)
        await self.call(**cmd)
        await self.sample(NOW+11, tc=NOW+9)
        self.assertIsNone(self.p.manual_stop.first)
        for n in range(12, 34):
            ack = None if n == 21 else 800 if n < 26 else 1720
            await self.sample(NOW+n, tc=NOW+n, ack=ack)
            self.assertEqual(self.mode, "Laden")
        self.assertEqual(self.p.manual_stop.first, NOW+26)
        await self.sample(NOW+34, tc=NOW+34, ac=-700)
        self.assertIsNone(self.p.manual_stop.first)
        await self.sample(NOW+35, tc=NOW+35, soc=16)
        self.assertEqual(self.p.final["reason"], "Laaddoel bereikt")

    async def test_prior_power_sample_only_updates_continuous_session(self):
        self.v.update(soc=15.6, ack=800, ac=-800)
        cmd = dict(kind="charge", source="mixed", power_w=800, target_pct=16, minutes=3)
        await self.call(**cmd)
        await self.sample(NOW+1, tc=NOW+1)
        self.t = NOW+3
        await self.call(**cmd)
        self.t = NOW+4
        self.v.update(ta=NOW+2, tc=NOW+2)
        await self.p.tick(None)
        self.assertEqual(self.p.last_progress, NOW+3)
        self.assertIsNone(self.p.job["actual_w"])
        self.assertEqual(self.p.meter.energy, 0)
        self.assertGreater(self.p.session_meter.energy, 0)

    async def test_record_final_idle_sample_without_extending_stop(self):
        status = self.setup_diagnostics()
        await self.call(kind="charge", source="mixed", power_w=800, target_pct=15.2, minutes=5)
        for n in range(1, 13):
            self.target.last_reported = datetime.fromtimestamp(NOW+n, UTC)
            await self.sample(NOW+n, ts=NOW+n, tc=NOW+n, ac=-790 if n == 1 else -15)
            if n < 12:
                self.assertEqual(self.mode, "Laden")
        self.assertEqual(self.mode, "Automatisch")
        self.assertEqual(self.p.final["reason"], "Laden gestopt binnen één meetstap van het doel")
        observed = status()["charge_dips"]
        self.assertEqual((observed["count"], observed["resumed"]), (1, 0))
        self.assertEqual(observed["last"]["duration_s"], 10)
        self.assertEqual(observed["last"]["last_idle_ts"], NOW+12)
        self.assertEqual(observed["last"]["result"], "command_ended")

    async def test_monitor_follows_registered_dispatch_target_only(self):
        status=self.setup_diagnostics()
        self.v.update(rows=rows(when=0))
        await self.sample(NOW)
        self.assertEqual(status()["charge_shadow"]["context"],"planned")
        self.assertEqual(status()["charge_shadow"]["proposed_w"],250)
        for field,val in [("device_id","other"),("config_entry_id","other"),("disabled_by","user")]:
            with patch.object(self.links["sensor.renamed"],field,val):
                await self.sample(NOW+1)
                self.assertEqual(status()["charge_shadow"]["status"],"target_unknown")
        for field, val in [("state","unavailable"), ("attributes",{"unit_of_measurement":"W"}),
                           ("last_reported",datetime.fromtimestamp(NOW-11, UTC))]:
            with patch.object(self.target,field,val):
                await self.sample(NOW+2)
                self.assertEqual(status()["charge_shadow"]["status"],"target_unknown")
        self.mode="Verkopen"
        await self.sample(NOW+3)
        self.assertEqual(status()["charge_shadow"]["status"],"inactive")

    async def test_shadow_fault_does_not_interrupt_heartbeat_or_recovery(self):
        status=self.setup_diagnostics()
        self.p.cfg.update(enabled=True, minimum_pct=15, delay_s=0)
        self.v.update(soc=14,rows=[])
        await self.sample(NOW)
        self.assertEqual(status()["charge_shadow"]["context"],"recovery")
        with patch.object(self.p, "dispatch_target", side_effect=RuntimeError("no target")):
            await self.sample(NOW+1)
            self.assertEqual(status()["charge_shadow"]["status"],"unavailable")
        await self.sample(NOW+2)
        self.assertEqual(status()["charge_shadow"]["proposed_w"],800)
        self.assertEqual(status()["recovery_w"],800)
        self.hass.services.async_call.assert_not_awaited()

    async def test_shadow_excludes_unconfirmed_stale_p1_and_writer_change(self):
        status=self.setup_diagnostics()
        await self.sample(NOW)
        await self.sample(NOW+1, ac=-15)
        self.states["sensor.vp_p1_status"]="unknown"
        await self.sample(NOW+2)
        self.assertEqual(status()["charge_dips"]["last"]["result"],"p1_invalid")
        self.states["sensor.vp_p1_status"]="ok"
        self.states["number.setpoint"]="0"
        await self.sample(NOW+3)
        self.assertEqual(status()["charge_shadow"]["status"],"inactive")
        self.states["number.setpoint"]="800"
        await self.sample(NOW+4,tc=NOW-7)
        self.assertEqual(status()["charge_shadow"]["status"],"inactive")
        await self.sample(NOW+5,ack=None)
        self.assertEqual(status()["charge_shadow"]["status"],"inactive")
        self.assertEqual(status()["charge_dips"]["resumed"],0)
        self.hass.services.async_call.assert_not_awaited()

    async def test_driver_witness_ends_only_same_charge_despite_soc_rebound(self):
        self.v.update(soc=15.2, ac=-14, ack=800)
        data = dict(kind="charge", source="mixed", target_pct=15.6, power_w=800, minutes=5)
        await self.call(**data)
        token = self.p.job["id"]
        runtime = self.p.entry.runtime_data
        for n, value in enumerate((None, "", "other", True),1):
            runtime["vp_charge_completed_id"] = value
            await self.sample(NOW+n)
            self.assertEqual(self.p.job["id"], token)
        runtime["vp_charge_completed_id"] = token
        await self.sample(NOW+5, soc=14.8)
        self.assertIsNone(self.p.job)
        self.assertEqual(self.mode, "Automatisch")
        self.assertEqual(self.p.final["reason"], "Laaddoel bereikt")
        self.assertEqual(self.p.return_to_auto_ts, NOW+5)
        await self.call(**data)
        await self.sample(NOW+6)
        self.assertNotEqual(self.p.job["id"], token)
        self.assertEqual(self.mode, "Laden")
        # The marker has no meaning for a sale, even with a matching id.
        await self.call(kind="sell",source="solar",minutes=1)
        runtime["vp_charge_completed_id"] = self.p.job["id"]
        await self.sample(NOW+7)
        self.assertEqual(self.mode, "Verkopen")

    async def test_user_permissions_before_mutations(self):
        self.hass.auth.async_get_user=AsyncMock(return_value=None)
        self.context.user_id="denied"
        with self.assertRaises(PermissionError):await self.call(action="settings",enabled=True)
        self.assertFalse(self.p.cfg["enabled"])
        self.hass.config_entries.async_update_entry.assert_not_called()
        with self.assertRaises(PermissionError):await self.call(kind="charge",source="mixed",minutes=3)
        self.assertIsNone(self.p.job)

    async def test_auto_observation_waits_for_ac_after_first_matching_ack_only(self):
        status = self.setup_diagnostics()
        self.v.update(rows=rows(when=0), ta=NOW+.3, tc=NOW+.8, ac=-820)
        self.t = NOW+1
        await self.p.tick(None)
        self.assertEqual(status()["charge_shadow"]["status"], "inactive")
        await self.sample(NOW+2, ac=-15)
        self.assertEqual(status()["charge_dips"]["count"], 0)
        await self.sample(NOW+3, ac=-795)
        # An unchanged renewal and a new plan revision can both arrive
        # before the next distinct AC reading. Neither is a new charge.
        self.t = NOW+4
        self.v.update(tc=NOW+3.8, rows=rows(when=0))
        await self.p.tick(None)
        await self.sample(NOW+5, ac=-15)
        self.t = NOW+6
        self.v.update(tc=NOW+5.8)
        await self.p.tick(None)
        await self.sample(NOW+7, ac=-784)
        dips = status()["charge_dips"]
        self.assertEqual((dips["count"], dips["resumed"]), (1, 1))
        self.assertEqual(dips["last"]["duration_s"], 2)
        self.assertEqual(dips["last"]["context"], "planned")
        self.assertEqual(self.report.call_count, 7)
        self.hass.services.async_call.assert_not_awaited()

    async def test_shadow_rejects_crossed_targets_then_observes_new_recovery(self):
        status = self.setup_diagnostics()
        await self.sample(NOW, rows=rows(when=0))
        await self.sample(NOW+1, ac=-15)
        await self.sample(NOW+2, tc=NOW+2, ack_target=100)
        self.assertEqual(status()["charge_shadow"]["status"], "target_unknown")
        self.assertNotIn("proposed_w", status()["charge_shadow"])
        self.assertEqual(status()["charge_dips"]["last"]["result"], "request_changed")
        await self.sample(NOW+3, ac=-805, tc=NOW+3, ack_target=None)
        self.assertEqual(status()["charge_shadow"]["status"], "target_unknown")
        self.target.state = "15.600000000000001"
        self.v.update(rows=[], tc=NOW+3.9, ack_target=15.6)
        shadow, _ = self.p.observe_charge(NOW+4, self.v, "Automatisch", 800)
        self.assertEqual(shadow["status"], "inactive")
        self.v.update(ta=NOW+5, ac=-15)
        shadow, dips = self.p.observe_charge(NOW+5, self.v, "Automatisch", 800)
        self.assertEqual((shadow["context"], shadow["target_pct"], shadow["proposed_w"]),
                         ("recovery", 15.6, 500))
        self.assertEqual((dips["count"], dips["resumed"]), (1, 0))
        self.assertIsNone(dips["active"])

    async def test_new_power_or_target_at_equal_power_needs_new_ac(self):
        status = self.setup_diagnostics()
        await self.sample(NOW)
        for n, watts, target in ((1, 800, 15.6), (4, 700, 15.6)):
            self.target.state = str(target)
            self.states["number.setpoint"] = str(watts)
            self.t = NOW+n
            self.v.update(ta=self.t-.5, tc=self.t-.1, ac=-758, ack=watts, ack_target=target)
            await self.p.tick(None)
            self.assertEqual(status()["charge_shadow"]["status"], "inactive")
            await self.sample(self.t+1, ac=-10)
            self.assertEqual(status()["charge_dips"]["count"], 0)
            await self.sample(self.t+1, ac=-700)
        await self.sample(NOW+7, ac=-10)
        self.assertEqual(status()["charge_dips"]["count"], 1)
        self.assertEqual(status()["charge_dips"]["active"]["confirmed_w"], 700)

    async def test_shadow_target_mismatch_cannot_reset_manual_stop(self):
        status = self.setup_diagnostics()
        await self.call(kind="charge", source="mixed", power_w=800, target_pct=15.2, minutes=5)
        await self.sample(NOW+1, tc=NOW+1)
        await self.sample(NOW+2, ac=-15)
        self.target.state = "100"
        await self.sample(NOW+3, tc=NOW+3)
        self.assertEqual(status()["charge_shadow"]["status"], "target_unknown")
        self.assertIsNone(status()["charge_dips"]["active"])
        self.assertEqual(self.p.manual_stop.first, NOW+2)
        self.target.state = "15.2"
        await self.sample(NOW+4, tc=NOW+4)
        self.assertEqual(status()["charge_shadow"]["status"], "observing")
        self.assertEqual(self.p.manual_stop.first, NOW+2)
        self.assertEqual(self.mode, "Laden")
