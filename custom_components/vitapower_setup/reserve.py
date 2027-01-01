"""Beslisregels zonder apparaatverkeer. Een oude tijdgrens kan alleen uitstel beperken."""
from collections import deque
from collections.abc import Mapping
from datetime import datetime, timedelta
from math import ceil, isfinite
import re

DEFAULTS = dict(minimum_pct=10, peak_floor_pct=20, enabled=False, margin_pct=1.0, recovery_limit_w=800,
                delay_s=30, wait_min=60)
RANGES = dict(minimum_pct=(10, 95, 1), peak_floor_pct=(10, 95, 1),
              margin_pct=(0.4, 5, 0.1), recovery_limit_w=(100, 3680, 10),
              delay_s=(0, 300, 1), wait_min=(0, 120, 1))


def numeric(value):
    return (type(value) is int and abs(value) <= 10**15) or (type(value) is float and isfinite(value))


class SignalWatch:
    """Track gaps in observed inputs. No authority, commands or raw log data."""

    def __init__(self):
        self.events = deque(maxlen=24)
        self.active = self.last_tick = None
        self.ready = False
        self.omitted = self.breaks = 0

    def _end(self, now, reason):
        if self.active is None:
            return
        if len(self.events) == self.events.maxlen:
            self.omitted += 1
        self.events.append(dict(self.active, end_ts=now, end_reason=reason,
                                elapsed_s=round(now-self.active["start_ts"], 3)))
        self.active = None

    def observe(self, now, v, p1_status):
        # Only classify once both streams have been observed together. Avoid
        # turning startup, a long pause or wall clock changes into an outage.
        if self.last_tick is not None and not 0 <= now-self.last_tick <= 3:
            self._end(self.last_tick, "observer_gap")
            self.breaks += 1
            self.ready = False
        self.last_tick = now

        def fresh(key, stamp):
            ts = v.get(stamp)
            return numeric(v.get(key)) and numeric(ts) and ts > 0 and 0 <= now-ts <= 5

        grid = fresh("grid", "tg")
        p1 = grid and p1_status == "ok"
        ac = fresh("ac", "ta")
        if p1 and ac:
            self._end(now, "both_valid")
            self.ready = True
        elif self.ready:
            if self.active is None:
                self.active = dict(start_ts=now, p1_since=None, ac_since=None,
                                   grid_missing=False, overlap=False)
            row = self.active
            for key, valid in (("p1_since", p1), ("ac_since", ac)):
                if not valid and row[key] is None:
                    row[key] = now
            row["overlap"] |= not p1 and not ac
            row["grid_missing"] |= not grid

    def summary(self):
        return dict(ready=self.ready, last_tick_ts=self.last_tick,
                    active=self.active.copy() if self.active else None,
                    events=[r.copy() for r in self.events],
                    observer_gaps=self.breaks, events_dropped=self.omitted)


class _FloorDrop:
    """Distinguish loss of established house supply from a slow start."""

    def __init__(self):
        self.clear()

    def clear(self):
        self.target = self.ack = self.running_at = self.quiet_at = self.first = None
        self.matches = 0

    def observe(self, now, v, dc, *, duplicate):
        """Changes can revoke evidence at any time. Only new AC receipts vote."""
        ack, ac, ta, tg, tc, soc, ts, target = (
            v.get(k) for k in ("ack", "ac", "ta", "tg", "tc", "soc", "ts", "ack_target"))
        if (not all(numeric(x) for x in (soc, ts, target)) or not 0 <= now-ts <= 8
                or not 10 <= target < 100 or not 0 <= soc <= target+.800001
                or ack > -100 or ac < -45 or v["grid"] < 0
                or (ac <= 45 and (soc > target+.400001 or v["grid"] < 120))):
            self.clear()
            return None
        if (self.target != target or ack < self.ack or (self.quiet_at is not None and ac > 45)
                or (self.quiet_at is None and self.running_at is not None and ta-self.running_at > 4)):
            self.clear()
        self.target, self.ack = target, ack
        if self.first and (self.first["ack"] != ack or not dc or not numeric(dc[0]) or abs(dc[0]) > 45):
            self.first = None
        if duplicate:
            return None
        if ac > 45:
            if abs(ac+ack) <= max(45, -ack*.15):
                self.matches += 1
                self.running_at = ta
            elif self.matches < 2:
                self.matches = 0
            return None
        if self.matches < 2:
            self.clear()
            return None
        if self.quiet_at is None:
            self.quiet_at = ta
        # SOC and DC are published together from the battery group. A new
        # raw DC may already be visible before the normalized SOC catches up.
        if not dc or not all(numeric(x) for x in dc) or abs(dc[0]) > 45:
            self.first = None
            return None
        watts, td = dc
        if not (0 <= now-td <= 8 and abs(ts-td) <= .5 and min(td, ts, tc) >= self.quiet_at):
            return None
        if self.first is None:
            self.first = dict(ack=ack, through=max(ta, tg, tc, ts, td), td=td, watts=watts)
            return None
        # No second vote from a replayed battery reading or a new heartbeat.
        if (watts == 0 and min(ta, tg, tc, ts, td) > self.first["through"]
                and min(ta-self.quiet_at, td-self.first["td"]) >= 3.2):
            return dict(proof="house_ac_dc_stop", dc_w=watts, first_dc_w=self.first["watts"],
                        dc_interval_s=round(td-self.first["td"], 3),
                        quiet_s=round(ta-self.quiet_at, 3))
        return None


class DischargeWatch:
    """Compare acknowledged discharge with fresh AC. Only restrict the single writer.

    No new command, release, mode change or stored permission. Even a retry
    is just a ceiling on a new, independently permitted house request.
    """
    def __init__(self):
        self.status = "idle"
        self.since = self.last_ac = self.phase_at = self.zero_at = None
        self.request = self.retries = self.samples = self.good = 0
        self.events = self.attempts = self.recovered = self.failed = 0
        self.rearming = False
        self.normal_since = None
        self.retry_limit = None
        self.eligible_since = None
        self.interrupted = 0
        self.last = None
        self.cutoff = None
        self.held_floor = self.above_ts = None
        self.near_since = self.near_target = None
        self.drop = _FloorDrop()

    def clear(self, status="idle"):
        self.status = status
        self.cutoff = None
        self.near_since = self.near_target = None
        self.eligible_since = None
        self.retry_limit = None
        self.since = self.phase_at = self.zero_at = None
        self.request = self.retries = self.samples = self.good = 0

    def report(self, now, ac):
        status = self.status
        messages = {
            "stalled": "Opdracht bevestigd, maar geen ontlading gemeten. Controleer de omvormer.",
            "near_floor": "Afgifte uitgebleven bij de ontlaadgrens. Geen herpoging bij deze grens.",
            "retry_wait": "Wachten op bevestigde rust en verse metingen.",
            "retry": "Eén begrensde poging voor het huisverbruik.",
            "blocked": "Automatische ontlading gepauzeerd. Controleer de omvormer. Laden blijft mogelijk.",
        }
        return dict(status=status, fault=status in messages, requested_w=self.request,
                    measured_w=ac if numeric(ac) else None, retries=self.retries,
                    duration_s=int(max(0, now-self.since)) if self.since is not None else 0,
                    reason=messages.get(status, ""), events=self.events, attempts=self.attempts,
                    retry_limit_w=self.retry_limit, recovered=self.recovered, failed=self.failed,
                    interrupted=self.interrupted, last=self.last, target_pct=self.cutoff, held_floor_pct=self.held_floor,
                    soc_pct=self.last.get("soc_pct") if self.cutoff is not None else None)

    def block(self, now, interrupted=False):
        self.status = "blocked"
        if interrupted:
            self.interrupted += 1
        else:
            self.failed += 1
        self.last = dict(at=now, result="interrupted" if interrupted else "blocked",
                         requested_w=self.request, retry_limit_w=self.retry_limit)

    def observe(self, now, v, *, auto, allowed, valid, reset=False, guard_floor=False,
                house_floor=False, floor_dc=None):
        ac, ack, ta, tg, tc = (v.get(k) for k in ("ac", "ack", "ta", "tg", "tc"))
        guarded = self.status in ("near_floor", "retry_wait", "retry", "blocked")
        if reset or (guarded and not auto):
            self.drop.clear()
            self.clear()
            self.held_floor = self.above_ts = None
            self.rearming = False
            self.normal_since = None
            self.last_ac = None
            return self.report(now, ac)
        feedback = (valid and all(numeric(x) for x in (ac, ack, ta, tg, tc, v.get("grid")))
                    and 0 <= now-tg <= 2.5 and 0 <= now-tc <= 8)
        fresh = feedback and 0 <= now-ta <= 2.5 and abs(ta-tg) <= 2
        gap = self.last_ac is not None and (not numeric(ta) or ta < self.last_ac or ta-self.last_ac > 4)
        # Measure continuity on the source clock. A repeated AC receipt
        # cannot vote or restart the clock while waiting for the next one.
        duplicate = ta == self.last_ac
        proof = None
        if (auto and house_floor and guard_floor and feedback and not (guarded or gap)
                and (fresh or (duplicate and 0 <= now-ta <= 4))):
            proof = self.drop.observe(now, v, floor_dc, duplicate=duplicate)
        else:
            self.drop.clear()
        if not fresh or gap:
            self.near_since = self.near_target = self.above_ts = None
            self.normal_since = None
            self.eligible_since = None
            if not guarded and (gap or self.last_ac is None or now-self.last_ac > 4):
                self.clear("unknown")
            if self.status == "retry" and (gap or not valid or now-self.phase_at > 30):
                self.block(now, interrupted=True)
            self.zero_at = None
            self.good = 0
            if gap:
                self.last_ac = None
            return self.report(now, ac)
        # A return to confirmed zero ends the attempt even if the same
        # physical reading is still current. Do not start another ramp.
        if self.status == "retry" and self.retry_limit is not None and ack == 0:
            self.block(now, interrupted=True)
        if duplicate:
            return self.report(now, ac)
        self.last_ac = ta
        soc, target = v.get("soc"), v.get("ack_target")
        if self.held_floor is not None:
            ts = v.get("ts")
            if not (numeric(soc) and soc > self.held_floor+.400001 and numeric(ts) and 0 <= now-ts <= 20):
                self.above_ts = None
            elif self.above_ts is None:
                self.above_ts = ts
            elif ts > self.above_ts:
                self.held_floor = self.above_ts = None
        if self.status == "near_floor":
            # A zero readback can carry the current SoC as its target.
            # Keep the original discharge cutoff across new plans and gaps.
            if self.held_floor is None:
                self.clear()
            elif allowed and ack == 0 and self.request >= 100 and numeric(v.get("minimum")) and (
                    ceil(v["minimum"]*2.5)/2.5 < self.cutoff):
                # A planned house request with a genuinely lower cutoff
                # still has to wait for rest and pass the bounded retry.
                self.status, self.phase_at = "retry_wait", now
                self.cutoff = None
            return self.report(now, ac)
        if self.rearming:
            # Two good retry samples allow normal regulation, not a new
            # attempt. Require a full minute of actual supply to rearm.
            if ack > 0 and ac < -45:
                self.rearming = False
            if ack <= -50 and ac > 45 and abs(ac+ack) <= max(45, -ack*.15):
                if self.normal_since is None:
                    self.normal_since = ta
                if ta-self.normal_since >= 60:
                    self.rearming = False
            else:
                self.normal_since = None
        if self.status == "blocked":
            # Mere zero readbacks, price changes or new P1 telegrams must
            # not rearm a failed request. A real charge starts a new cycle.
            if ack > 0 and ac < -45:
                self.clear()
            return self.report(now, ac)
        if guarded:
            if self.status == "retry_wait":
                if ack > 0 and ac < -45:
                    self.clear()
                elif not allowed or ack != 0 or abs(ac) > 45 or min(ta, tg, tc) <= self.phase_at:
                    self.zero_at = None
                    if ack < 0 and now-self.phase_at > 30:
                        self.block(now, interrupted=True)
                elif self.zero_at is None:
                    self.zero_at = ta
                elif min(ta, tg, tc) >= self.zero_at+15 and v["grid"] >= 120:
                    self.status, self.phase_at = "retry", now
            else:
                if (not allowed or ack > 0 or ac < -45 or v["grid"] < -45
                        or ack < -min(300, self.request, self.retry_limit or 300)):
                    self.block(now, interrupted=True)
                elif now-self.phase_at > 30:
                    self.block(now, interrupted=self.retry_limit is None)
                else:
                    if ack < 0:
                        if self.retry_limit is None:
                            self.retries = 1
                            self.attempts += 1
                        self.retry_limit = -ack
                    ok = (min(ta, tg, tc) > self.phase_at and ack <= -50 and ac > 45
                          and abs(ac+ack) <= max(45, -ack*.15))
                    self.good = self.good+1 if ok else 0
                    if self.good >= 2:
                        self.recovered += 1
                        self.last = dict(at=now, result="recovered", requested_w=self.request,
                                         retry_limit_w=self.retry_limit, ac_w=ac)
                        self.rearming = True
                        self.normal_since = None
                        self.clear("ok")
            return self.report(now, ac)
        if ack > -50 or ac > 45:
            self.clear("ok" if ack <= -50 else "idle")
            return self.report(now, ac)
        if self.since is None:
            self.since, self.status = ta, "pending"
        self.samples += 1
        self.request = -ack
        if self.status == "pending" and ta-self.since >= 20 and self.samples >= 5:
            self.status = "stalled"
            self.events += 1
            self.last = dict(at=now, result="stalled", requested_w=-ack,
                             ac_w=ac, grid_w=v["grid"], soc_pct=v.get("soc"),
                             target_pct=v.get("ack_target"))
        if (auto and guard_floor and abs(ac) <= 45
                and numeric(soc) and numeric(target) and 10 <= target < 100
                and 0 <= soc <= target + .400001):
            if self.near_target != target:
                self.near_target, self.near_since = target, ta
        else:
            self.near_since = self.near_target = None
        if proof or (self.status == "stalled" and self.near_since is not None and ta-self.near_since >= 20):
            if self.status != "stalled":
                self.events += 1
            self.status, self.cutoff, self.held_floor = "near_floor", target, target
            self.above_ts = None
            self.last = dict(at=now, result="near_floor", requested_w=-ack, ac_w=ac,
                             grid_w=v["grid"], soc_pct=soc, target_pct=target, **(proof or {}))
            return self.report(now, ac)
        eligible = auto and allowed and abs(ac) <= 45 and v["grid"] >= 120 and ack <= -100
        if not eligible:
            self.eligible_since = None
        elif self.eligible_since is None:
            self.eligible_since = ta
        if self.status == "stalled" and eligible and ta-self.eligible_since >= 25:
            if self.rearming:
                self.block(now)
            else:
                self.status, self.phase_at = "retry_wait", now
        return self.report(now, ac)


def validated(value, lo, hi, step=0):
    if not numeric(value) or not lo <= value <= hi or (step and abs(round(value/step)-value/step) > 1e-6):
        raise ValueError(f"Kies een geldige waarde tussen {lo:g} en {hi:g}.")
    return int(value) if step >= 1 else value


def settings(values):
    if values.keys() - DEFAULTS.keys() or type(values.get("enabled", False)) is not bool:
        raise ValueError("Ongeldige instellingen voor de reserve.")
    cfg = {**DEFAULTS, **values}
    for key, limits in RANGES.items():
        cfg[key] = validated(cfg[key], *limits)
    return cfg


def stamp(t):
    try:
        dt = datetime.fromisoformat(t)
        return dt.timestamp() if dt.tzinfo else 0
    except (TypeError, ValueError, OverflowError, OSError):
        return 0


def next_charge(now, rows, horizon):
    """Only a contiguous plan with a real, cheaper charging slot earns a delay."""
    if not rows or not horizon or not isinstance(rows[0], dict):
        return None
    price = rows[0].get("price")
    if not numeric(price):
        return None
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            return None
        start = stamp(row.get("start"))
        watts = row.get("power_w")
        if (start != (now//900+i)*900 or stamp(row.get("end")) != start+900
                or not numeric(watts) or watts < 0 or start-now > horizon*60):
            return None
        if watts > 0:
            if (i and 100 <= watts <= 3680 and numeric(row.get("price")) and row["price"] < price
                    and (row.get("lookahead") is True or row.get("band") == "low")):
                return start
            return None
    return None


class StoppedNearTarget:
    """An ACK is the requested power, not proof of continued physical charging."""
    def __init__(self):
        self.reset()

    def reset(self):
        self.first = self.last = self.level = None
        self.ack_since = self.ack_last = self.ack_power = None

    def confirmed_sample(self, now, started, tc, ack, ta):
        """Associate an AC sample with this command's uninterrupted readback.

        tc is the source time, not the UI update. Repeated readbacks of an
        unchanged command must not move its start. Losing confirmation, or
        a changed power, starts a new observation period. Never write here.
        """
        if (not all(numeric(x) for x in (started, tc, ack))
                or not 0 < started <= tc <= now or now-tc > 10
                or not 45 < ack <= 3680):
            self.reset()
            return False
        if (self.ack_power != ack or self.ack_since is None
                or not 0 <= tc-self.ack_last <= 10 or self.ack_since < started):
            self.first = self.last = self.level = None
            self.ack_since = tc
        self.ack_last, self.ack_power = tc, ack
        return numeric(ta) and self.ack_since <= ta <= now and now-ta <= 5

    def observed(self, soc, target, ac_w, at, confirmed_w):
        # Reports use 0.4-point steps. Require primary sample time to advance,
        # rather than counting repeats of one idle reading on the UI clock.
        if (not all(numeric(v) for v in (soc, target, ac_w, at, confirmed_w))
                or not 0 < target-soc <= .400001 or abs(ac_w) > 45 or confirmed_w <= 45):
            self.first = self.last = self.level = None
            return False
        if self.level != (soc,target) or self.last is None or not 0 <= at-self.last <= 5:
            self.first = at
            self.level = soc,target
        self.last = at
        return at-self.first >= 10


class ChargeEndCheck:
    """Observe the end of one job, without authority to start or extend it."""

    def __init__(self, finished, goal, level, previous_ack=None):
        self.finished, self.goal = finished, goal
        self.previous_ack = previous_ack
        self.fell_back = False
        self.peak = level if numeric(level) else None
        self.last_ac = self.last_soc = self.last_ack = self.first = None
        self.zero = False
        self.level = self.level_since = None
        self.samples = 0

    def observe(self, now, *, eligible, ac, ta, soc, ts, ack, tc):
        """Require confirmed zero, fresh AC and a stable independent SoC series."""
        if (not eligible or not numeric(now) or not 0 <= now-self.finished <= 105):
            return "unknown"
        if numeric(ts) and self.finished <= ts <= now and numeric(soc) and 0 <= soc <= 100:
            if self.peak is not None and self.peak >= self.goal > soc:
                self.fell_back = True
            self.peak = max(self.peak, soc) if self.peak is not None else soc
        # Do not hide a new setpoint behind a slower SoC or AC report.
        if numeric(tc) and self.finished <= tc <= now and numeric(ack):
            if ack == 0:
                self.previous_ack = 0
            elif ack != self.previous_ack or ack <= 0:
                return "changed"
        fresh = (all(numeric(v) for v in (ac,ta,soc,ts,ack,tc))
                 and 0 <= soc <= 100 and 0 <= now-ta <= 5 and 0 <= now-ts <= 10 and 0 <= now-tc <= 10
                 and min(ta,ts,tc) >= self.finished)
        if not fresh:
            return "unknown" if self.zero or now-self.finished > 16 else "pending"
        if ack != 0:
            return "changed" if self.zero or now-self.finished > 16 else "pending"
        self.zero = True
        if abs(ac)>45:
            if self.first is not None or now-self.finished > 20:
                return "changed"
            return "pending"
        if self.first is None:
            self.first = ta
        elif (not 0 <= ta-self.last_ac <= 5 or not 0 <= ts-self.last_soc <= 10
              or not 0 <= tc-self.last_ack <= 10 or (ts == self.last_soc and soc != self.level)):
            return "unknown"
        if soc != self.level:
            self.level = soc
            self.level_since = ts
            self.samples = 0
        if ts != self.last_soc:
            self.samples += 1
        self.last_ac, self.last_soc, self.last_ack = ta, ts, tc
        if ta-self.first < 45 or ts-self.level_since < 20 or self.samples < 4:
            return "pending"
        if self.peak is not None and self.peak > self.goal:
            return "over"
        if soc < self.goal:
            return "under"
        return "unknown" if self.fell_back else "exact"


class ChargeWatch:
    """Observe physical pauses and estimate a taper. Never supply a control input."""

    def __init__(self):
        self.count = self.resumed = 0
        self.last = self.active = None
        self._previous = self._key = None

    @staticmethod
    def shadow(context, target, soc, confirmed):
        # This is the measured dispatch target, not a planner forecast.
        if not (numeric(soc) and 0 <= soc <= 100 and numeric(target) and 0 < target <= 100):
            return dict(status="target_unknown", context=context, confirmed_w=confirmed)
        left = round(target-soc, 6)
        if left <= 0:
            proposal = None
        else:
            cap = 250 if left <= .4 else 500 if left <= .8 else 1000 if left <= 1.2 else confirmed
            proposal = min(confirmed, cap)
        return dict(status="observing" if proposal is not None else "at_target",
                    context=context, confirmed_w=confirmed, proposed_w=proposal,
                    target_pct=target, remaining_pct=left)

    def _close(self, result, at=None, ac=None):
        if self.active is not None:
            last_idle = self._previous[0]
            # Unknown tails end at the last witnessed rest sample. Never
            # count a gap, a timer tick or naloop as measured idle time.
            end = at if at is not None else last_idle
            self.last = dict(self.active, last_idle_ts=last_idle, end_ts=end,
                             duration_s=round(end-self.active["started_ts"], 3),
                             result=result, end_ac_w=ac)
            self.resumed += int(result == "resumed")
        self.active = self._previous = self._key = None

    def summary(self):
        # Never mutate an object already passed to HA. Do not publish an
        # elapsed timer every second just to keep the Recorder busy.
        return dict(count=self.count, resumed=self.resumed, active=self.active, last=self.last)

    def reset(self, reason):
        self._close(reason)
        return dict(status="inactive"), self.summary()

    def observe(self, now, at, ac, soc, confirmed, target, context, command):
        """One call on the existing panel heartbeat. Only fresh AC can advance time."""
        if not (numeric(now) and numeric(at) and 0 < at <= now and now-at <= 5
                and numeric(ac) and abs(ac) <= 4500):
            return self.reset("measurement_gap")
        if not numeric(confirmed) or not 45 < confirmed <= 3680:
            return self.reset("not_charging" if confirmed == 0 else "confirmation_lost")
        shadow = self.shadow(context, target, soc, confirmed)
        key = command, confirmed, shadow.get("target_pct")
        if self._previous:
            previous_at, previous_ac = self._previous
            if at < previous_at or (at == previous_at and ac != previous_ac):
                return self.reset("measurement_gap")
            if at-previous_at > 5:
                self._close("measurement_gap")
            elif key != self._key:
                self._close("request_changed")
                if at == previous_at:
                    return shadow, self.summary()
            elif at == previous_at:
                return shadow, self.summary()
        if ac > 45:
            self._close("direction_changed", at, ac)
        elif ac < -45:
            if self.active:
                self._close("resumed", at, ac)
        elif self._previous and self._previous[1] < -45:
            # First rest after physical charging. A delayed start or a solar
            # order without surplus can never start a pause on its own.
            left = shadow.get("remaining_pct")
            hint = ("target_unknown" if left is None else "at_target" if left <= 0
                    else "near_target" if left <= .4 else "away_from_target")
            self.count += 1
            self.active = dict(started_ts=at, context=context, hint=hint,
                               soc_pct=soc, target_pct=shadow.get("target_pct"), remaining_pct=left,
                               confirmed_w=confirmed, before_ac_w=self._previous[1], idle_ac_w=ac,
                               proposed_w=shadow.get("proposed_w"))
        self._previous, self._key = (at, ac), key
        return shadow, self.summary()


class PeakWindow:
    """SoC permission for unexpected peaks only. Never restore an open window."""
    def __init__(self):
        self.floor = self.last = None
        self.open = False

    def update(self, now, soc, floor, minimum):
        resume = floor + 1
        # A new threshold or an expired panel heartbeat needs a new crossing.
        if floor != self.floor or self.last is None or not 0 <= now-self.last <= 5:
            self.open = False
        self.floor, self.last = floor, now
        if not numeric(soc) or not 0 <= soc <= 100:
            self.open = False
            return False, "Piekopvang wacht op een actuele accustand."
        if soc <= floor:
            self.open = False
        elif soc >= resume:
            self.open = True
        if not self.open:
            return False, f"Piekopvang geblokkeerd bij {floor}% of lager. Weer mogelijk vanaf {resume}%."
        # An independent, stricter reserve is rounded up to an inverter step.
        cutoff = ceil(max(minimum, floor) * 2.5) / 2.5
        if soc <= cutoff:
            limit = f"{cutoff:g}".replace(".", ",")
            return False, f"Piekopvang wacht tot de accustand boven de ontlaadgrens van {limit}% ligt."
        return True, f"Accustand laat piekopvang toe. De piekgrens is {floor}%."


class Recovery:
    """Gebruik uitsluitend nieuwe metingen. Een begonnen herstel blijft actief."""
    def __init__(self, startup_at=None, wait_limit=None):
        self.history = deque(maxlen=750)
        self.startup_at = startup_at
        self.idle_since = self.last_tick = None
        self.wait_limit = wait_limit if wait_limit is None or numeric(wait_limit) else 0
        self.since = self.deadline = self.started = None
        self.reason = ""
        self.predicted = None
        self.floor = None
        self.finished_at = None

    def reset(self):
        self.finished_at = None
        self.since = self.deadline = self.started = None
        self.predicted = None

    def observe(self, now, soc):
        h = self.history
        if h and not 0 <= now - h[-1][0] <= 30:
            h.clear()
            self.reset()
        if not h or now-h[-1][0] >= 5 or h[-1][1] != soc:
            h.append((now, soc))
        while h and h[0][0] < now - 3600:
            h.popleft()

    def observe_startup(self, now, soc, minimum, eligible, idle):
        # Eenmalig bij het opstarten. Een meetgat mag geen nieuwe kans geven.
        if self.startup_at is None:
            return
        begin = self.history[0][0] if self.history else self.startup_at
        if (not 0 <= now-begin < 300 or
                (self.last_tick is not None and (not eligible or not 0 <= now-self.last_tick <= 5
                 or minimum != self.floor or soc < self.history[-1][1]))):
            self.startup_at = self.idle_since = None
            return
        if eligible:
            self.last_tick = now
            if not idle:
                self.idle_since = None
            elif self.idle_since is None:
                self.idle_since = now

    def safe_to_wait(self, now, soc, guard, deadline):
        # Use the steepest decline over several windows, plus a full percentage
        # point of headroom and two minutes of dispatch/measurement allowance.
        h = self.history
        if not h or now-h[0][0] < 300:
            if self.idle_since is None or now-self.idle_since < 30:
                return False
            # Tot er vijf minuten historie is, dubbel rustverbruik rekenen
            # en een extra meetstap van 0,4 procentpunt vrijhouden.
            self.predicted = round(soc-2*(deadline-now+120)/3600, 3)
            return self.predicted > guard + 1.4
        rate = 1.0  # percentage points/hour, even on an apparently flat plateau
        for seconds in (60, 300, 900, 3600):
            peak = max((v for t, v in h if now-t <= seconds), default=soc)
            # Do not extrapolate one 0.4-point reporting step as a sustained
            # drop of 24 points/hour. It is covered by the one-point buffer.
            step = .4 if seconds == 60 else 0
            rate = max(rate, (peak-soc-step)*3600/min(seconds, now-h[0][0]))
        self.predicted = round(soc-rate*(deadline-now+120)/3600, 3)
        return self.predicted > guard + 1

    def update(self, now, soc, cfg, minimum, guard, rows, eligible, stopped=False, idle=False):
        self.predicted = None
        eligible = eligible and cfg["enabled"] and numeric(soc) and 0 <= soc <= 100
        self.observe_startup(now, soc, minimum, eligible, idle)
        if not eligible:
            self.reset()
            self.history.clear()
            self.reason = "Herstel uit" if not cfg["enabled"] else "Herstel niet actief"
            return 0
        self.observe(now, soc)
        if self.floor != minimum:
            self.reset()
            self.floor = minimum
        if soc >= minimum:
            self.reset()
            self.wait_limit = None
            self.reason = "Reserve op peil"
            return 0
        urgent = soc <= guard
        # Accept one idle measurement step on the safe side of the hard
        # cutoff. A new drop or changed settings releases this latch.
        if not urgent and 0 < minimum-soc <= .400001 and (
                self.finished_at == soc or (self.started is not None and stopped)):
            self.reset()
            self.finished_at = soc
            self.wait_limit = None
            self.reason = "Binnen herstelmarge"
            return 0
        self.finished_at = None
        if self.started is None and not urgent:
            if soc > minimum-cfg["margin_pct"]:
                self.reset()
                self.reason = "Binnen herstelmarge"
                return 0
            if self.since is None:
                self.since = now
            if now-self.since < cfg["delay_s"] and (self.wait_limit is None or now < self.wait_limit):
                self.reason = "Daling bevestigen"
                return 0
            # Only an already granted delay may bridge a legitimate handover.
            planned = self.deadline if rows is None else next_charge(now, rows, cfg["wait_min"])
            if (planned is not None and now < planned <= now+cfg["wait_min"]*60
                    and (self.wait_limit is None or planned <= self.wait_limit)
                    and self.safe_to_wait(now, soc, guard, planned)):
                self.deadline = self.wait_limit = planned
                self.reason = ("Wacht op goedkopere laadbeurt na herstart" if now-self.history[0][0] < 300
                               else "Wacht op goedkopere laadbeurt")
                return 0
        if self.started is None:
            self.started = now
        self.deadline = None
        self.reason = "Reserve direct aanvullen" if urgent else "Reserve aanvullen"
        return cfg["recovery_limit_w"]


def deadline(data, local):
    """All limits apply simultaneously. Use elapsed seconds for durations and DST-safe wall times."""
    now = local.timestamp()
    limits = [now+86400]
    if "minutes" in data:
        limits.append(now+60*validated(data["minutes"], 1, 1440, 1))
    if data.get("quarter_end") is True:
        limits.append((now//900+1)*900)
    if "end_time" in data:
        clock = data["end_time"]
        if not isinstance(clock, str) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", clock):
            raise ValueError("Gebruik een eindtijd in uu:mm.")
        hour, minute = map(int, clock.split(":"))
        end = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if end.timestamp() <= now:
            end += timedelta(days=1)
        real = datetime.fromtimestamp(end.timestamp(), local.tzinfo)
        if (real.hour, real.minute) != (hour, minute):
            raise ValueError("Deze eindtijd bestaat niet door de klokwissel.")
        limits.append(end.timestamp())
    if len(limits) == 1 and not ({"target_pct", "energy_kwh"} & data.keys()):
        raise ValueError("Kies een eindtijd, tijdsduur, energiehoeveelheid of doelpercentage.")
    return min(limits)


def sale_info(row, minimum, soc):
    sale = row.get("sale")
    if (soc is None or not isinstance(sale, dict) or row.get("lookahead") is not True
            or not numeric(row.get("power_w")) or row["power_w"] > 0
            or not all(numeric(sale.get(k)) for k in ("floor_pct","house_reserve_pct","ac_wh_per_pct"))
            or not 0 < sale["ac_wh_per_pct"] <= 160 or not 0 <= sale["house_reserve_pct"] <= 100
            or not 0 <= sale["floor_pct"] < 100):
        return None, 0.0
    floor = max(sale["floor_pct"], minimum+sale["house_reserve_pct"])
    return floor, max(0, soc-floor)*sale["ac_wh_per_pct"]/1000


def start(data, local, soc, minimum, high, sale_floor):
    if data.keys() - {"action","kind","source","power_w","minutes","end_time","quarter_end",
                      "target_pct","energy_kwh","override","stop_pct"}:
        raise ValueError("Onbekende opdrachtinstelling.")
    kind, source = data.get("kind"), data.get("source")
    if (kind, source) not in (("charge","grid"), ("charge","mixed"), ("charge","solar"),
                              ("sell","solar"), ("sell","surplus"), ("sell","fixed"), ("sell","max")):
        raise ValueError("Kies een geldige laadbron of verkoopwijze.")
    manual = data.get("override", False)
    if type(manual) is not bool or type(data.get("quarter_end", False)) is not bool:
        raise ValueError("Ongeldige bevestiging.")
    if manual and not (kind == "sell" and source in ("fixed","max")):
        raise ValueError("Deze keuze staat geen uitzondering toe.")
    watts = validated(data.get("power_w", 0), 0, 3680, 10)
    if kind == "sell" and source == "fixed" and not watts:
        raise ValueError("Kies een vast terugleververmogen.")
    energy = validated(data["energy_kwh"], 0.01, 100) if "energy_kwh" in data else None
    stop = validated(data.get("target_pct", high if kind == "charge" else minimum), 0, 100)
    # The optional lower HA stop applies to this manual charge only. Never infer a
    # higher hardware limit from a goal, a saved preference or a previous job.
    extra = {}
    if "stop_pct" in data:
        early = validated(data["stop_pct"], 10, 100, .4)
        if (kind != "charge" or "target_pct" not in data
                or not numeric(high) or not numeric(soc) or not 0 <= soc < early < stop <= high <= 100
                or stop != round(stop*2.5)/2.5 or early != round(early*2.5)/2.5
                or round(early*2.5)+1 != round(stop*2.5)):
            raise ValueError("Kies een hoger stopdoel en een bovengrens van precies 0,4 procentpunt daarboven binnen de laadgrens.")
        extra = {"stop_pct":early}
    if kind == "charge":
        if not (10 <= stop <= high and soc < stop):
            raise ValueError("Kies een hoger doel binnen de laadgrens.")
        stop = min(high, ceil(stop*2.5-1e-8)/2.5)
    elif source == "solar":
        if "target_pct" in data and not ({"minutes","end_time","energy_kwh"} & data.keys()
                                         or data.get("quarter_end")):
            raise ValueError("Zonneoverschot vraagt een tijdslimiet of hoeveelheid.")
        stop = minimum
    else:
        if not manual:
            if sale_floor is None or soc <= sale_floor:
                raise ValueError("Geen rendabele verkoopruimte. Kies zo nodig expliciet vast of maximaal.")
            stop = max(stop, sale_floor)
        if not minimum <= stop < soc:
            raise ValueError("Kies een verkoopgrens boven de reserve en onder de huidige lading.")
        stop = ceil(stop*2.5-1e-8)/2.5
        if stop >= soc:
            raise ValueError("Onvoldoende verkoopruimte na afronding van de accugrens.")
    return dict(kind=kind, source=source, power_w=watts or 3680, target_pct=stop,
                energy_kwh=energy, override=manual, started_ts=local.timestamp(),
                until_ts=deadline(data, local), progress_kwh=0.0, amount_eur=0.0, **extra,
                **{k:data[k] for k in ("minutes","end_time","quarter_end") if k in data})


class Meter:
    """Integrate energy separately from the part bought or sold on the grid."""
    def __init__(self):
        self.previous = None
        self.energy = self._amount = 0.0
        self.pending = None

    @property
    def money(self):
        return self._amount if self.pending is None else None

    def settle(self, now, source, price):
        """Only a validated quote for the same supplier and quarter can fill a gap."""
        if self.pending is None:
            return
        q, provider, energy = self.pending
        if not 0 <= now-q < 60 or source != provider:
            self._amount = None
        elif not numeric(price):
            return
        else:
            self._amount += energy*price
        self.pending = None

    def _bill(self, energy, quarter, rate, source, now):
        if not energy or self._amount is None:
            return
        if numeric(rate):
            self._amount += energy*rate
        elif source and 0 <= now-quarter < 60:
            missing = self.pending[2] if self.pending else 0.0
            self.pending = (quarter, source, missing+energy)
        else:
            self._amount = None
            self.pending = None

    def add(self, at, watts, price, gap, *, billed=None, now=None, source=None):
        if not numeric(at) or not numeric(watts) or watts < 0:
            raise ValueError("Meting ontbreekt.")
        if billed is None:
            billed = watts
        if not numeric(billed) or not 0 <= billed <= watts:
            raise ValueError("Netmeting ontbreekt.")
        now = at if now is None else now
        self.settle(now, source, price)
        # Quotes refer to the current wall quarter. Measurements can still
        # originate from the previous one during a plan change.
        quarter = at//900*900
        rate = price if quarter == now//900*900 else None
        if self.previous is not None:
            t, w, grid, old_source, old_rate = self.previous
            if at == t:
                return
            if not 0 < at-t <= gap:
                raise ValueError("Meetonderbreking tijdens opdracht.")
            self.energy += (at-t)*(w+watts)/7200000
            if source != old_source and (grid or billed):
                # The actual switching instant between samples is unknown.
                self._amount = self.pending = None
            if t < quarter:
                # Split the trapezoid at the exact boundary, including a
                # proportionate share of a ramp in measured power.
                middle = grid+(billed-grid)*(quarter-t)/(at-t)
                self._bill((quarter-t)*(grid+middle)/7200000, quarter-900, old_rate, old_source, now)
                t, grid, old_rate = quarter, middle, rate
            elif quarter < now//900*900 and source == old_source:
                rate = old_rate
            if not numeric(old_rate) and source:
                old_rate = rate
            self._bill((at-t)*(grid+billed)/7200000, quarter, old_rate, source, now)
        self.previous = at, watts, billed, source, rate


class SaleTail:
    """Observe an existing export ramp only. This never extends a sale or its limits."""
    def __init__(self, end, previous, limit, ac, old_request):
        self.meter = Meter()
        self.end = end
        self.old_request = old_request
        self.status = "incomplete"
        self.falling = False
        if previous is None or not numeric(ac):
            return
        at, watts, _, source, price = previous
        initial = min(watts, ac, limit)
        if initial <= 45 or not 0 <= end-at <= 3 or not source:
            return
        self.initial_ac = self.minimum_ac = ac
        # Reuse the last sample, never the already integrated energy.
        self.meter.previous = at, initial, initial, source, price
        self.status = "pending"

    def observe(self, now, v, source, eligible):
        if self.status != "pending":
            return
        t, last, _, provider, _ = self.meter.previous
        ta, tg, ac, grid = (v.get(k) for k in ("ta", "tg", "ac", "grid"))
        if (not eligible or source != provider or not 0 <= now-self.end <= 15
                or not all(numeric(x) for x in (ta, tg, ac, grid))
                or not 0 <= now-ta <= 4 or not 0 <= now-tg <= 3
                or not 0 <= tg-t <= 3 or abs(tg-ta) > 3
                or (not self.falling and now-self.end > 6)):
            self.status = "incomplete"
            return
        if tg == t:
            return
        # No solar-only residual or rising export. Credit at most the lower
        # of AC discharge, net P1 export and the preceding ramp sample.
        watts = min(-grid, ac)
        if watts > last+60 or ac < -45 or ac > self.minimum_ac+60:
            self.status = "incomplete"
            return
        # More demand at home alone can make P1 fall. Require a real drop
        # in the inverter's AC output before counting any ramp energy.
        self.minimum_ac = min(self.minimum_ac, ac)
        if ac < self.initial_ac-45 or ac <= 45:
            self.falling = True
        if watts <= 45:
            self.status = "complete" if self.falling else "incomplete"
            watts = 0
        self.meter.add(tg, min(watts, last), v.get("sell"), 3, now=now, source=source)

    def totals(self, command, session):
        # Never bill an unconfirmed plateau, or use a new quarter's price
        # to fill a missing old one. A late valid quote can still settle.
        energy = self.meter.energy if self.falling else 0
        amount = self.meter.money if self.falling else 0
        status = self.status
        if status == "complete" and amount is None:
            status = "pending" if self.meter.pending else "incomplete"
        def total(m):
            return round(m.money+amount, 5) if m.money is not None and amount is not None else None
        return dict(sale_tail_status=status, sale_tail_kwh=round(energy, 5),
                    sale_tail_eur=round(amount, 5) if amount is not None else None,
                    progress_kwh=round(command.energy+energy, 5), amount_eur=total(command),
                    session_kwh=round(session.energy+energy, 5), session_eur=total(session))


class PeakTiming:
    """Observe small start candidates and export during automatic peak support.

    All times are HA Unix seconds. Only store numbers and fixed labels, never
    the HA context, command ID, entity IDs, complete states or raw diagnostics.
    The script may be running for a previous request when a new edge arrives.
    """

    GRID = "sensor.vp_grid_power"
    ACK = "sensor.vp_confirmed_setpoint"
    POWER = "sensor.vp_power_tracking"
    SCRIPT = "script.vp_apply_control"
    RETRY = "input_datetime.vp_control_last_retry"
    OWN = "input_boolean.vp_remote_owned"
    P1 = "sensor.vp_p1_status"
    MODE = "input_select.vp_mode"
    CURRENT = "sensor.vp_grid_current"
    WATCH = (GRID, ACK, POWER, SCRIPT, RETRY, OWN, P1, MODE, CURRENT)

    def __init__(self):
        self.events = deque(maxlen=12)
        self.current = None
        self.errors = self.dropped = 0
        self._through = 0
        self._above = False
        self._pending = None
        self._starts = dict(small=0, large=0, gone=0, missing=0, plan_changed=0, last=None)

    @staticmethod
    def _reading(state, unit):
        if not state or state.attributes.get("restored") or state.attributes.get("unit_of_measurement") != unit:
            return None
        try:
            value = float(state.state)
        except (TypeError, ValueError, OverflowError):
            return None
        return value if isfinite(value) else None

    @classmethod
    def _watts(cls, state):
        return cls._reading(state, "W")

    @staticmethod
    def _clock(state, now, age, key="source_reported_ts"):
        value = state.attributes.get(key) if state and not state.attributes.get("restored") else None
        return value if numeric(value) and 0 < value and 0 <= now-value <= age else None

    def _opening_allowed(self, states, now):
        # vp_huispiek can lag a short step by two seconds. Count only candidates,
        # without inferring an actual dispatch from the size of the P1 step.
        for eid, value in (
                (self.MODE, "Automatisch"), (self.OWN, "on"), (self.P1, "ok"),
                ("input_boolean.vp_control_enabled", "on"), ("input_boolean.vp_control_paused", "off"),
                ("input_select.vp_strategy", "Vooruit plannen")):
            s = states.get(eid)
            if not s or s.state != value or s.attributes.get("restored"):
                return False
        ack, panel = states.get(self.ACK), states.get("sensor.vp_bediening")
        peak = states.get("binary_sensor.vp_huispiek")
        if (self._watts(ack) != 0 or self._clock(ack, now, 16) is None
                or not panel or panel.attributes.get("restored") or panel.attributes.get("active") is not False
                or panel.attributes.get("peak_allowed") is not True
                or not peak or peak.attributes.get("restored") or peak.state not in ("on", "off")):
            return False
        return True

    @staticmethod
    def _plan_forecast(states, now, first_source):
        quarter = now//900*900
        policy = states.get("input_select.vp_netverkoop")
        button = states.get("input_button.vp_netexport_kwartier")
        if (not policy or policy.attributes.get("restored") or not (policy.state == "Uit"
                or (policy.state == "Alleen met knop" and button and not button.attributes.get("restored")
                    and (button.state == "unknown" or 0 < stamp(button.state) < quarter)))):
            return None
        plan, session = states.get("sensor.vp_plan"), states.get("input_text.vp_plan_session")
        if (not plan or plan.attributes.get("restored") or plan.state != "ready"
                or plan.attributes.get("valid") is not True or not session or session.attributes.get("restored")
                or plan.attributes.get("session_id") != session.state):
            return None
        began = stamp(plan.attributes.get("solve_started_at"))
        if (not 0 < stamp(session.state) <= began or stamp(plan.attributes.get("valid_until")) != quarter+900
                or not quarter <= began <= stamp(plan.attributes.get("generated_at")) <= first_source):
            return None
        slots = plan.attributes.get("slots")
        if not isinstance(slots, (list, tuple)) or not slots or not isinstance(slots[0], Mapping):
            return None
        row = slots[0]
        forecast = row.get("forecast_net_w")
        if (row.get("lookahead") is True and "sale" not in row and numeric(row.get("power_w"))
                and row["power_w"] == 0 and numeric(forecast) and forecast >= 0
                and stamp(row.get("start")) == quarter and stamp(row.get("end")) == quarter+900):
            return forecast, began
        return None

    def _observe_start(self, states, current):
        """Current is published last in the normalized W/V/A set. No script or ACK is a P1 vote."""
        now = current.last_updated.timestamp()
        power, voltage = states.get(self.GRID), states.get("sensor.vp_voltage")
        clocks = [self._clock(s, now, 5) for s in (power, voltage, current)]
        if None in clocks or min(clocks) <= self._through or max(clocks)-min(clocks) > .6:
            return
        grid, volts, amps = self._watts(power), self._reading(voltage, "V"), self._reading(current, "A")
        if (None in (grid, volts, amps) or not 207 <= volts <= 253 or not 0 <= amps <= 100
                or abs(grid) > (amps+1)*volts):
            return
        at = self._through = max(clocks)
        # A new edge depends on the current plan and P1, even while the ACK
        # prevents opening. Losing permission alone cannot rearm a high load.
        plan = self._plan_forecast(states, now, min(clocks))
        was_above = self._above
        if plan is not None:
            self._above = grid-plan[0] >= 500
        if self._pending:
            # Keep the original forecast, even if a plan or ACK changed in the meantime.
            first = dict(self._pending)
            began = first.pop("plan_ts")
            elapsed = at-first["p1_ts"]
            extra = grid-first["forecast_w"]
            if elapsed <= 1.5:
                result = "large" if extra >= 1000 else "small" if extra >= 500 else "gone"
                first.update(next_excess_w=extra, interval_ms=round(elapsed*1000))
                if plan != (first["forecast_w"], began):
                    first["comparison"] = result
                    result = "plan_changed"
            else:
                result = "missing"
            self._starts[result] += 1
            self._starts["last"] = dict(first, result=result)
            self._pending = None
            return
        if plan is None or was_above:
            return
        forecast, began = plan
        extra = grid-forecast
        if 500 <= extra < 1000 and self._opening_allowed(states, now):
            self._pending = dict(p1_ts=at, forecast_w=forecast, excess_w=extra, plan_ts=began)

    def _end(self, now, reason):
        if len(self.events) == self.events.maxlen:
            self.dropped += 1
        self.events.append(dict(self.current, end_ts=now, result=reason))
        self.current = None

    def changed(self, states, event):
        """One malformed update can only invalidate the current observation."""
        shadow = isinstance(event, Mapping) and event.get("entity_id") == self.CURRENT
        try:
            if shadow:
                if event.get("new_state"):
                    self._observe_start(states, event["new_state"])
                return
            self._record(states, event)
        except (AttributeError, TypeError, ValueError, IndexError, KeyError, OverflowError):
            if not shadow:
                self.current = None
            self.errors += 1

    def _record(self, states, event):
        key = event["entity_id"]
        new, old = event.get("new_state"), event.get("old_state")
        if not new or new.attributes.get("restored"):
            if self.current:
                self._end(self.current["last_ts"], "interrupted")
            return
        now = new.last_updated.timestamp()
        if self.current and not self.current["last_ts"] <= now <= self.current["edge_ts"] + 20:
            self._end(self.current["last_ts"], "clock_or_window_end")
        if self.current is None and (key != self.GRID or self._watts(new) is None
                or self._watts(new) >= 0 or self._watts(old) is None or self._watts(old) < 0):
            return
        if not all(states.is_state(eid, value) for eid, value in (
                (self.MODE, "Automatisch"), (self.OWN, "on"), (self.P1, "ok"))):
            if self.current:
                self._end(now, "control_or_input_changed")
            return
        get = states.get
        ack = new if key == self.ACK else get(self.ACK)
        previous = self._watts(ack)
        if previous is None or self._clock(ack, now, 16) is None:
            if self.current:
                self._end(now, "unknown_ack")
            return
        if self.current is None:
            if (previous > -50 or self._clock(new, now, 5) is None
                    or not states.is_state("binary_sensor.vp_huispiek", "on")):
                return
            script = get(self.SCRIPT)
            busy = script.last_changed.timestamp() if script and script.state == "on" else None
            self.current = dict(edge_ts=now, grid_reported_ts=self._clock(new, now, 5),
                                grid_w=self._watts(new), confirmed_w=previous, busy_since_ts=busy,
                                ready_ts=None, last_ts=now, evaluations=[], attempts=[], omitted=0)
        row = self.current
        row["last_ts"] = now
        if key == self.ACK and previous != row["confirmed_w"]:
            row.update(next_w=previous, next_report_ts=self._clock(ack, now, 16))
            self._end(now, "confirmation_changed")
        elif key == self.GRID and (self._watts(new) is None or self._watts(new) >= 0):
            self._end(now, "export_ended_or_unknown")
        elif key == self.POWER:
            proof = new.attributes.get("proof")
            end = proof.get("peak_end") if isinstance(proof, Mapping) else None
            if isinstance(end, Mapping) and end.get("ready") is True and row["ready_ts"] is None:
                row.update(ready_ts=now, first_match_ts=end.get("first") if numeric(end.get("first")) else None)
        elif key == self.RETRY:
            start = self._clock(new, now, 20, "timestamp")
            if start is not None and len(row["attempts"]) < 12:
                row["attempts"].append(dict(assessed_ts=start, recorded_ts=now))
        elif key == self.SCRIPT and new.state == "on" and old and old.state == "off":
            if len(row["evaluations"]) >= 24:
                row["omitted"] += 1
                return
            stamps = [self._clock(get("sensor.vp_"+k), now, 5)
                      for k in ("grid_power", "voltage", "grid_current")]
            ac = get("sensor.vp_battery_power")
            track = get("sensor.vp_peak_tracking")
            matched = (track.last_changed.timestamp() if self._watts(track) == -previous else None)
            row["evaluations"].append(dict(script_ts=now, grid_w=self._watts(get(self.GRID)),
                                           p1_ts=min(stamps) if None not in stamps else None,
                                           ac_ts=self._clock(ac, now, 16), ac_w=self._watts(ac),
                                           tracker_ts=matched, ack_ts=self._clock(ack, now, 16)))

    def summary(self, now=None):
        from copy import deepcopy
        from time import time
        starts = dict(self._starts, pending=self._pending)
        # Account for complete silence at download time, without a timer or mutating the observer.
        if self._pending and (time() if now is None else now) > self._pending["p1_ts"]+1.5:
            starts.update(missing=starts["missing"]+1, last=dict(self._pending, result="missing"), pending=None)
        return deepcopy(dict(time_basis="HA Unix seconds", active=self.current,
                             events=list(self.events), dropped=self.dropped, errors=self.errors, small_start=starts))
