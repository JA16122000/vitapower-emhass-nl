"""Optionele huisprognose voor vaatwasser, wasmachine en opvolgende droogbeurten."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
from functools import lru_cache
import json
import math
from pathlib import Path
import re
import sqlite3
from statistics import median
import time


STEP = 900
UNAVAILABLE = {"unknown", "unavailable", ""}


class ForecastError(ValueError):
    pass


def amount(value, key, low=0, high=math.inf):
    try:
        n = float(value)
    except (ValueError, TypeError):
        raise ForecastError(f"Ongeldig getal voor {key}") from None
    if isinstance(value, bool) or not math.isfinite(n) or not low <= n <= high:
        raise ForecastError(f"Ongeldige waarde voor {key}")
    return n


def timestamp(value):
    if not value:
        return 0
    d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if d.tzinfo is None:
        raise ForecastError("Tijdstip van apparaat mist tijdzone")
    return int(d.timestamp())


def bounded_minutes(value, name):
    return 60 * amount(value, name, 1 / 60, 1440)


def energy(cfg, read):
    if ("energy_entity" in cfg) == ("energy_kwh" in cfg):
        raise ForecastError("Kies één energiebron: energy_entity of energy_kwh")
    value = read(cfg["energy_entity"])["state"] if "energy_entity" in cfg else cfg["energy_kwh"]
    return amount(value, "energie per cyclus")


def overlap(a, b, start, end):
    return max(0, min(b, end) - max(a, start))


def empty_queue():
    return {"last_wash": 0, "last_dry": 0, "free_at": 0, "active": False, "pending": []}


def validate_queue(queue):
    for k in ("last_wash", "last_dry", "free_at"):
        amount(queue[k], k)
    if not isinstance(queue["active"], bool) or not isinstance(queue["pending"], list):
        raise ForecastError("Ongeldig formaat droogwachtrij")
    ids = []
    for item in queue["pending"]:
        cycle = amount(item["id"], "wasstart", 1, queue["last_wash"])
        amount(item["ready"], "einde was", cycle)
        ids.append(cycle)
    if ids != sorted(set(ids)):
        raise ForecastError("Ongeldige volgorde droogwachtrij")
    for event in queue.get("unmatched", []):
        amount(event["id"], "droogstart", 1, queue["last_dry"])
        if not set(event["candidates"]).issubset(ids):
            raise ForecastError("Onbekende was in opgeslagen droogstart")


def update_queue(previous, wash, dry, cfg, now):
    validate_queue(previous)
    transfer = 60 * amount(cfg["transfer_minutes"], "overdracht", 0, 1440)
    duration = bounded_minutes(cfg["expected_minutes"], "verwachte droogtijd")
    wait = bounded_minutes(cfg["wait_minutes"], "wachtvenster")
    free = previous["free_at"]
    if dry["active"]:
        free = dry["end"]
    elif dry["done"] or previous["active"] and dry["idle"]:
        free = dry["changed"]
    pending = [dict(item) for item in previous["pending"]]
    for item in pending:
        if item["id"] == wash["id"]:
            if wash["active"]:
                item["ready"] = wash["end"]
            elif wash["done"] and wash["changed"] >= wash["id"]:
                item["ready"] = wash["changed"]
    latest_wash = previous["last_wash"]
    if wash["active"] and wash["id"] > latest_wash:
        pending.append({"id": wash["id"], "ready": wash["end"]})
        latest_wash = wash["id"]
    latest_dry = previous["last_dry"]
    unmatched = [dict(event) for event in previous.get("unmatched", [])]
    if dry["id"] > latest_dry:
        unmatched.append({"id": dry["id"], "candidates": [item["id"] for item in pending if item["id"] <= dry["id"]]})
    keep, expected = [], []
    available = free
    for item in pending:
        # Een vertraagde was-eindmelding mag een al waargenomen droogstart alsnog bevestigen.
        event = next((e for e in unmatched if item["id"] in e["candidates"] and e["id"] >= item["ready"]), None)
        if event is not None:
            unmatched.remove(event)
            continue
        earliest = max(item["ready"], available)
        if now < earliest + wait:
            start = max(earliest + transfer, now)
            available = start + duration
            keep.append(item)
            expected.append((start, available))
    kept_ids = {item["id"] for item in keep}
    remaining = [{"id": e["id"], "candidates": [i for i in e["candidates"] if i in kept_ids]} for e in unmatched]
    return ({"last_wash": latest_wash, "last_dry": max(latest_dry, dry["id"]),
             "free_at": free, "active": dry["active"], "pending": keep,
             "unmatched": [e for e in remaining if e["candidates"]]}, expected)


def powers(rows, current_load, wash, dry, dish, prewash, expected, now):
    """Bouw de totale huisvraag op zonder de al aanwezige apparaatvraag dubbel te tellen."""
    base = sorted(row["load_w"] for row in rows)
    floor = base[int((len(base) - 1) * .1)]
    wash_base = max(floor, median(prewash)) if wash["active"] and wash["matched"] and len(prewash) >= 2 else floor
    result = []
    for i, row in enumerate(rows):
        t = row["t"]
        end = t + STEP
        dishwasher_w = 0
        if dish:
            dishwasher_w = dish["kwh"] * 3_600_000 / dish["duration"] * overlap(
                t, end, dish["start"], dish["start"] + dish["duration"]) / STEP
        baseline = current_load if i == 0 else row["load_w"]
        without_wash = max(baseline, floor + dishwasher_w) if dishwasher_w else baseline
        wash_w = 0
        if wash["active"]:
            start = max(t, now, wash["begin"])
            stop = min(end, wash["end"])
            phase_secs = wash["duration"] * wash["first_time"]
            early = overlap(start, stop, wash["begin"], wash["begin"] + phase_secs) if wash["first"] else 0
            late = max(0, stop - start) - early
            joules = wash["kwh"] * 3_600_000
            wash_w = joules * (wash["first_energy"] * early / phase_secs +
                               (1 - wash["first_energy"]) * late / (wash["duration"] - phase_secs)) / STEP
        with_wash = without_wash
        if i and wash_w:
            with_wash = max(without_wash, min(without_wash, wash_base + dishwasher_w) + wash_w)
        # De volgende modelstap gebruikt dezelfde afgeronde wasprognose als het dashboard.
        with_wash = round(with_wash, 1)
        wash_w = round(wash_w, 1)
        running_w = 0
        if dry["active"]:
            running_w = dry["kwh"] * 3_600_000 / max(60, dry["end"] - dry["begin"]) * overlap(
                max(t, now), end, dry["begin"], dry["end"]) / STEP
        expected_w = sum(dry["kwh"] * 3_600_000 / (b-a) * overlap(max(t, now), end, a, b) / STEP
                         for a, b in expected)
        total = with_wash
        if (i or not dry["active"] and expected_w > 0) and running_w + expected_w > 0:
            total = max(total, floor + dishwasher_w + wash_w + running_w + expected_w)
        result.append(round(total, 1))
    return result


def records(ha):
    @lru_cache(maxsize=None)
    def read(entity, allow_unknown=False):
        if not isinstance(entity, str) or not re.fullmatch(r"[a-z_][a-z0-9_]*\.[a-z0-9_]+", entity):
            raise ForecastError("Ongeldige entiteit voor apparaatprognose")
        rec = ha.state(entity)
        if (rec["state"] in UNAVAILABLE and not (allow_unknown and rec["state"] == "unknown")
                or rec.get("attributes", {}).get("restored")):
            raise ForecastError(f"Apparaatbron {entity} is onbeschikbaar")
        return rec
    return read


def cycle(cfg, read, now, washer, previous_id):
    phase = read(cfg["phase_entity"])
    phase_value = phase["state"]
    # Een input_datetime heeft een epoch-attribuut; een timestamp-sensor geeft ISO met tijdzone.
    active = phase_value in cfg["active_states"]
    start_record = read(cfg["last_start_entity"], allow_unknown=not active and previous_id == 0)
    attrs = start_record.get("attributes", {})
    cycle_id = (0 if start_record["state"] == "unknown" else
                int(amount(attrs["timestamp"], "geregistreerde start")) if "timestamp" in attrs else
                timestamp(start_record["state"]))
    if cycle_id > now:
        raise ForecastError("Geregistreerde apparaatstart ligt in de toekomst")
    result = dict(active=active, id=cycle_id, done=phase_value in cfg["finished_states"],
                  changed=timestamp(phase["last_changed"]), idle=phase_value in cfg.get("idle_states", []))
    if washer and active:
        result["kwh"] = energy(cfg, read)
    if not active:
        return result
    duration = bounded_minutes(read(cfg["duration_entity"])["state"], "programmaduur")
    end = timestamp(read(cfg["end_entity"])["state"])
    slack = 60 * amount(cfg["end_tolerance_minutes"], "eindtolerantie", 0, 1440)
    if not now < end <= now + duration + slack:
        raise ForecastError("Actieve cyclus heeft geen geldige resterende tijd")
    inferred = end - duration
    if washer:
        match = cycle_id > 0 and abs(cycle_id - inferred) <= 60 * amount(
            cfg["start_tolerance_minutes"], "starttolerantie", 0, 1440)
        if not cycle_id or now - cycle_id >= duration + 60 * amount(cfg["detection_grace_minutes"], "startdetectie", 0, 1440):
            raise ForecastError("Startregistratie past niet bij de lopende was")
        begin = cycle_id if match else min(now, inferred)
        for profile in cfg.get("programs", []):
            if profile["min_minutes"] <= duration / 60 <= profile["max_minutes"]:
                result["kwh"] = amount(profile["kwh"], "gemeten programma-energie")
                break
        result.update(matched=match, first=phase_value in cfg["first_phase_states"],
                      first_time=amount(cfg["first_time_fraction"], "eerste tijddeel", 0.0001, .9999),
                      first_energy=amount(cfg["first_energy_fraction"], "eerste energiedeel", 0, 1))
    else:
        max_age = bounded_minutes(cfg["start_valid_minutes"], "maximale ouderdom droogstart")
        begin = cycle_id if cycle_id and now - cycle_id < max_age else inferred
    return dict(result, duration=duration, end=end, begin=begin)


def predicted_dish(cfg, read, start):
    if not cfg or not all(read(c["entity"])["state"] in c["states"] for c in cfg["when"]):
        return None
    rec = read(cfg["start_entity"])
    raw = rec.get("attributes", {}).get("timestamp")
    begin = int(raw) if raw is not None else timestamp(rec["state"])
    if begin < start:
        return None
    return dict(start=begin, duration=bounded_minutes(cfg["duration_minutes"], "vaatwasduur"),
                kwh=energy(cfg, read))


def before_wash(ha, entity, wash):
    if not wash["active"] or not wash["matched"]:
        return []
    end = int(wash["id"] // 300) * 300
    def iso(t):
        return datetime.fromtimestamp(t, timezone.utc).isoformat()
    response = ha.service("recorder/get_statistics", {"statistic_ids": [entity], "start_time": iso(end - 900),
                          "end_time": iso(end), "period": "5minute", "types": ["mean"]})
    samples = {timestamp(row["start"]): amount(row["mean"], "bruto huisvraag voor start")
               for row in response["statistics"].get(entity, []) if row.get("mean") is not None}
    return [samples[t] for t in range(end - 900, end, 300) if t in samples]


def apply(ha, rows, folder, *, clock=time.time):
    """Wijzig alleen de huisprognose. Leg gebeurtenissen en wachtrij transactioneel vast."""
    path = Path(folder) / "apparaten.json"
    if not path.exists():
        return
    cfg = json.loads(path.read_text(encoding="utf-8"))
    read = records(ha)
    try:
        with closing(sqlite3.connect(path.with_name("vp_appliance_queue.sqlite3"), timeout=8)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS checkpoint (id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL)")
            found = db.execute("SELECT data FROM checkpoint WHERE id=1").fetchone()
            past = json.loads(found[0]) if found else None
            prior = past["queue"] if past else cfg.get("initial_queue", empty_queue())
            now = int(clock())
            if rows[0]["t"] != now // STEP * STEP:
                raise ForecastError("Kwartier wisselde tijdens de apparaatprognose")
            wash = cycle(cfg["washer"], read, now, True, prior["last_wash"])
            dry = cycle(cfg["dryer"], read, now, False, prior["last_dry"])
            if past:
                max_gap = bounded_minutes(cfg["max_observation_gap_minutes"], "toegestane meetpauze")
                if now < past["time"]:
                    raise ForecastError("Klok loopt achter op de opgeslagen droogwachtrij")
                if now - past["time"] > max_gap and (wash["id"], dry["id"]) != (past["wash_id"], past["dry_id"]):
                    raise ForecastError("Apparaatstart tijdens meetuitval: controleer en herstel de droogwachtrij")
            house = read(cfg["current_load_entity"])
            if house.get("attributes", {}).get("unit_of_measurement") != "W":
                raise ForecastError("De bruto huismeter moet watt leveren")
            observed = timestamp(house.get("last_reported") or house["last_updated"])
            if not 0 <= now - observed <= amount(cfg["load_max_age_seconds"], "ouderdom huismeting", 1, 900):
                raise ForecastError("Bruto huismeting is verouderd")
            dish = predicted_dish(cfg.get("dishwasher"), read, rows[0]["t"])
            queue, expected = update_queue(prior, wash, dry, cfg["followup"], now)
            dry["kwh"] = energy(cfg["dryer"], read) if dry["active"] or expected else 0
            loads = powers(rows, amount(house["state"], "actueel bruto huisverbruik"), wash, dry,
                           dish, before_wash(ha, cfg["current_load_entity"], wash), expected, now)
            state = dict(time=now, wash_id=wash["id"], dry_id=dry["id"], queue=queue)
            db.execute("INSERT OR REPLACE INTO checkpoint VALUES (1, ?)", (json.dumps(state, allow_nan=False),))
    except sqlite3.Error as error:
        raise ForecastError("Lokale droogwachtrij kon niet veilig worden gelezen of bijgewerkt") from error
    for row, load in zip(rows, loads):
        row["load_w"] = load
