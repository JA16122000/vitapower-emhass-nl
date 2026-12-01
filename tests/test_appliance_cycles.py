"""Synthetische programma's, lokale wachtrij en kwartierbelasting."""
import json
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest

from planner import appliance_forecast as ap


ROOT = Path(__file__).resolve().parents[1]
START = 1800000000


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


class Reader:
    def __init__(self, cfg, now):
        self.now = now
        self.entities = {}
        self.cfg = cfg
        self.value(cfg["current_load_entity"], 400, unit_of_measurement="W")
        for section in ["washer", "dryer"]:
            d = cfg[section]
            self.value(d["phase_entity"], "finished")
            self.value(d["last_start_entity"], "unknown")
            self.value(d["energy_entity"], .4 if section=="washer" else .9)
        self.value(cfg["dishwasher"]["when"][0]["entity"], "off")

    def value(self, entity, value, **attrs):
        self.entities[entity] = {"state": str(value), "attributes": attrs, "last_updated":iso(self.now), "last_changed":iso(self.now)}

    def start(self, name, state, start, end, duration):
        d = self.cfg[name]
        self.value(d["phase_entity"], state)
        self.value(d["last_start_entity"], iso(start))
        self.value(d["end_entity"], iso(end))
        self.value(d["duration_entity"], duration)

    def state(self, entity):
        return self.entities[entity]

    def service(self, action, args):
        assert action == "recorder/get_statistics"
        entity, = args["statistic_ids"]
        end = ap.timestamp(args["end_time"])
        return {"statistics":{entity:[{"start":iso(t),"mean":150} for t in range(end-900,end,300)]}}


class ForecastTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.config = json.loads((ROOT / "planner/apparaten.example.json").read_text())
        self.config["washer"].update(first_time_fraction=1/3, first_energy_fraction=.75)
        self.config["followup"].update(transfer_minutes=20, expected_minutes=80, wait_minutes=85)
        self.save()
        self.ha = Reader(self.config, START)

    def save(self):
        (self.folder / "apparaten.json").write_text(json.dumps(self.config))

    def run_at(self, now, count=105):
        self.ha.now = now
        self.ha.value(self.config["current_load_entity"], 400, unit_of_measurement="W")
        rows = [{"t":now//900*900+i*900,"load_w":200} for i in range(count)]
        ap.apply(self.ha, rows, self.folder, clock=lambda:now)
        return [r["load_w"] for r in rows]

    def checkpoint(self):
        with closing(sqlite3.connect(self.folder / "vp_appliance_queue.sqlite3")) as db:
            return json.loads(db.execute("SELECT data FROM checkpoint").fetchone()[0])

    def test_consecutive_programs_completion_duplicate_and_restart(self):
        self.ha.start("washer","wash",START,START+3600,60)
        result = self.run_at(START)
        self.assertEqual(len(result),105)
        self.assertEqual(result[:2],[400,600])
        self.assertTrue(any(w>200 for w in result[4:12]))
        self.run_at(START+3)
        self.assertEqual(len(self.checkpoint()["queue"]["pending"]),1)
        self.ha.start("washer","wash",START,START+3900,60)
        self.run_at(START+8)
        self.assertEqual(self.checkpoint()["queue"]["pending"][0]["ready"],START+3900)
        # A fresh planner invocation reopens the database on each run.
        for step in [900,1800,2700,3600]:
            self.run_at(START+step)
        self.ha.start("washer","wash",START+3990,START+7590,60)
        self.ha.start("dryer","dry",START+3950,START+9350,90)
        self.run_at(START+4000)
        queue=self.checkpoint()["queue"]
        self.assertEqual(queue["last_dry"],START+3950)
        self.assertEqual([i["id"] for i in queue["pending"]],[START+3990])
        self.assertEqual(queue["free_at"],START+9350)

    def test_late_washer_finish_confirms_only_matching_waiting_cycle(self):
        wash=dict(id=START,active=True,end=START+3600,done=False,changed=START)
        dry=dict(id=0,active=False,done=True,idle=True,changed=START-1)
        cfg=self.config["followup"]
        queue,_=ap.update_queue(ap.empty_queue(),wash,dry,cfg,START)
        dry.update(id=START+3500,end=START+7700,active=True)
        queue,_=ap.update_queue(queue,wash,dry,cfg,START+3500)
        self.assertEqual(len(queue["unmatched"]),1)
        wash.update(active=False,done=True,changed=START+3450)
        queue,expected=ap.update_queue(queue,wash,dry,cfg,START+3510)
        self.assertEqual((queue["pending"],expected,queue["unmatched"]),([],[],[]))

    def test_expiry_and_no_unrequested_second_dryer(self):
        self.config["washer"]["programs"]=[{"min_minutes":58,"max_minutes":61,"kwh":.8}]
        self.save()
        self.ha.start("washer","wash",START,START+3600,60)
        self.assertEqual(self.run_at(START)[1],1000)
        self.ha.value(self.config["washer"]["phase_entity"],"finished")
        self.ha.entities[self.config["washer"]["phase_entity"]]["last_changed"]=iso(START+3600)
        self.run_at(START+3600+90*60)
        self.assertEqual(self.checkpoint()["queue"]["pending"],[])

    def test_unavailable_and_missing_events_preserve_checkpoint(self):
        self.run_at(START)
        original=self.checkpoint()
        self.ha.start("washer","wash",START+7210,START+10810,60)
        with self.assertRaisesRegex(ap.ForecastError,"meetuitval"):
            self.run_at(START+7220)
        self.assertEqual(original,self.checkpoint())
        self.ha.value(self.config["washer"]["phase_entity"],"unavailable")
        with self.assertRaisesRegex(ap.ForecastError,"onbeschikbaar"):
            self.run_at(START+7250)
        self.assertEqual(original,self.checkpoint())

    def test_cold_start_and_planned_dishwasher(self):
        self.assertEqual(self.run_at(START)[:3],[400,200,200])
        dish=self.config["dishwasher"]
        self.ha.value(dish["when"][0]["entity"],"on")
        self.ha.value(dish["start_entity"],iso(START+450))
        self.ha.value(dish["energy_entity"],1)
        result=self.run_at(START)
        self.assertEqual(result[:2],[500,800])
        self.assertEqual(result[10],200)
