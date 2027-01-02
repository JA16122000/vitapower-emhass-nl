# Embedded under vitapower_setup, December 2026. See WIJZIGINGEN.txt.
"""VitaPower NL transport. One HA unit, one command path, matched acknowledgements."""
import asyncio
from collections import Counter, deque
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from math import isfinite
from time import monotonic, time
from homeassistant.exceptions import HomeAssistantError
from modbus_connection import ModbusError
from .extra_registers import ENABLE_ENTITY, TIMEOUT_S, ExtraRegisters
from .passive import ReadOnlyBus
from .panel import panel_state
from .vendor.protocol.dispatch import DISPATCH_ADDRESS,STOP_REGISTERS,DispatchCommand
from .limits import (CeasePower, ChargeHandover, DeferSleepingZero, IdleTransition, WakeObservation, WakeRequired,
                     KeepZero, NomLimit, SaleHandover, observe_nom_match, permit, require)


def _number(value):
    return value if type(value) in (int, float) and isfinite(value) else None


def _stamp(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat(timespec="milliseconds")


def _snapshot(row, prefix, words):
    """No register dumps. Convert the power to HA's sign (positive charge)."""
    if words is None:
        return
    raw = (words[1] << 16) + words[2]
    row[prefix + "_active"] = bool(words[0])
    row[prefix + "_w"] = 32000 - raw if raw else None
    row[prefix + "_target_pct"] = round(words[6] * 0.4, 1)
    row[prefix + "_duration_s"] = (words[7] << 16) + words[8]


class DispatchTrace:
    """Observe existing pre-reads and readbacks only. Never authorize a write."""

    def __init__(self):
        self.recent = deque(maxlen=16)
        self.anomalies = deque(maxlen=16)
        self.counters = Counter()
        self.last_charge_end = None
        self._ack_at = None
        self._pre_reads = deque(maxlen=16)
        self._dip_windows = deque(maxlen=4)
        # Independent from routine renewals. Group closely spaced retries and
        # retain the first refusal and preceding decisions through a long idle.
        self._steps = deque(maxlen=9)
        self._incidents = deque(maxlen=12)
        self._window_at = None
        # Keep transitions independently of successful five-second renewals.
        self._changes = deque(maxlen=24)
        self._watch = None
        self._last_ac = None
        self._wake_windows = deque(maxlen=6)
        self._wake_phase = None
        self._wake_charge = None

    def _wake_change(self, ctrl, row, ack, now, wall):
        """Separate AC receipts after verified STOP from those after zero ACK."""
        wake = getattr(ctrl, "_wake", None)
        if self._wake_charge is not None and (row["write_attempted"] or row["outcome"] == "failed"):
            self._wake_charge = None
        if (wake is not None and row["outcome"] == "released" and row["previous_w"] == 0
                and row.get("post_active") is False and ack is not None):
            self._wake_windows.append(dict(released_at=_stamp(wall-(now-ack)),
                                           zero_ack_at=None, power_ack_at=None, power_w=None,
                                           released_peak=None, zero_peak=None, online_at=None,
                                           charge_discharge_peak=None, first_nonpositive_at=None))
            self._wake_phase = (ack, wake.deadline)
        elif self._wake_phase is not None:
            start, deadline = self._wake_phase
            window = self._wake_windows[-1]
            if row["outcome"] == "accepted" and ack is not None and start <= ack < deadline:
                if row["post_w"] == 0:
                    if window["zero_ack_at"] is None:
                        window["zero_ack_at"] = _stamp(wall-(now-ack))
                        self._wake_phase = (ack, deadline)
                    return
                window.update(power_ack_at=_stamp(wall-(now-ack)), power_w=row["post_w"])
                if row["post_w"] > 0:
                    # A charge ACK can precede the last positive AC receipt.
                    # Stop on the next write, a gap, or the first nonpositive
                    # sample. Do not attribute later household use to waking.
                    self._wake_charge = (ack, ack + row["requested_duration_s"], wall-(now-ack))
            elif not row["write_attempted"] and row["outcome"] != "failed" and now < deadline:
                return
            self._wake_phase = None

    def finish(self, result):
        if self._watch is not None:
            self._changes[-1]["result"] = result
            self._watch = None

    def _power_change(self, ctrl, row, now, wall, wait, ack, duration, check):
        """Observe a matched FC16/FC03 exchange. No HA queue or device clock inferred."""
        if row["outcome"] != "accepted":
            if row["outcome"] in ("released", "already_inactive"):
                self.finish("released")
            elif row["write_attempted"] or row["outcome"] == "failed":
                self.finish("unconfirmed")
            return
        if not row.get("pre_active"):
            self.finish("inactive")
        elif row["previous_w"] == row["requested_w"]:
            return  # A renewal is neither a new response nor a new baseline.
        prior_watch = self._watch
        self.finish("superseded")
        if not (_number(ack) is not None and _number(wait) is not None and 0 < wait <= ack <= now
                and row.get("post_active") and row["requested_w"] == row.get("post_w")):
            return
        entry = {key: row[key] for key in (
            "previous_w", "requested_w", "pre_active", "pre_at", "bus_wait_ms",
            "pre_read_ms", "checks_ms", "write_ms", "readback_ms")}
        entry.update(request_source=None, request_at=None, controller_wait_ms=None,
                     before_bus_ms=None, request_to_ack_ms=None, ack_at=_stamp(wall-(now-ack)),
                     first_ac=None, reaction=None, target=None, result="observing")
        # A second cut can precede any visible effect of the first. Mark the
        # overlap without linking entire records or attributing AC to a command.
        timing_ac = entry["ac_timing"] = dict(receipts=0, max_interval_ms=None,
            before_reaction=None, reaction_to_target_ms=None, unfinished_change=None)
        if prior_watch is not None and prior_watch[0] <= ack < prior_watch[1]:
            prior = self._changes[-1]
            if prior["requested_w"] == row["previous_w"] == row.get("pre_w"):
                timing_ac["unfinished_change"] = dict(
                    ack_at=prior["ack_at"], requested_w=prior["requested_w"],
                    ack_to_ack_ms=round(1000*(ack-prior_watch[0]), 1),
                    reaction_seen=prior["reaction"] is not None)
        timing = getattr(ctrl, "_trace_request", None)
        if timing is not None:
            source, start, entered = timing
            if (source in ("select", "number") and _number(start) is not None
                    and _number(entered) is not None and 0 < start <= entered <= wait):
                entry.update(request_source=source, request_at=_stamp(wall-(now-start)),
                             controller_wait_ms=round(1000*(entered-start), 1),
                             before_bus_ms=round(1000*(wait-entered), 1),
                             request_to_ack_ms=round(1000*(ack-start), 1))
        # Snapshot taken at the second safety check, just after the pre-read.
        check = check or {}
        for key in ("grid_power_age_ms", "voltage_age_ms", "grid_current_age_ms"):
            age = _number(check.get(key))
            entry[key] = age if age is not None and 0 <= age <= 5000 else None
        entry["grid_power"] = (_number(check.get("grid_power"))
                               if entry["grid_power_age_ms"] is not None else None)
        # AC and command use opposite sign conventions. Use only a receipt
        # before ACK as the baseline, never an old coordinator cache.
        stamp, ac = self._last_ac or (None, None)
        age = ack-stamp if stamp is not None and 0 <= ack-stamp <= 2.5 else None
        entry["before_ac_age_ms"] = round(1000*age, 1) if age is not None else None
        entry["before_ac_w"] = ac if age is not None else None
        self._changes.append(entry)
        self._watch = (ack, ack+duration, wall-(now-ack))

    def observe_ac(self, stamp, watts, *, online=False, failed=False):
        """Follow distinct inverter receipts, including unchanged W. Never time the source."""
        now = monotonic()
        reason = None
        if stamp is None:
            reason = "read_failed" if failed else "missing_stamp"
        elif _number(stamp) is None or stamp <= 0:
            reason = "invalid_stamp"
        elif stamp > now:
            reason = "future_stamp"
        elif now-stamp > 2.5:
            reason = "receipt_too_old"
        elif _number(watts) is None or abs(watts) > 4500:
            reason = "invalid_watts"
        if reason is not None:
            self._last_ac = None
            self._wake_charge = None
            if self._watch is not None:
                self._changes[-1]["invalid_ac_reason"] = reason
            self.finish("invalid_ac")
            return
        previous = self._last_ac
        if previous is not None and stamp <= previous[0]:
            return
        self._last_ac = (stamp, watts)
        if self._wake_phase is not None:
            start, deadline = self._wake_phase
            if stamp >= deadline:
                self._wake_phase = None
            elif stamp > start:
                window = self._wake_windows[-1]
                if online and window["online_at"] is None:
                    window["online_at"] = _stamp(time()-(now-stamp))
                key = "released_peak" if window["zero_ack_at"] is None else "zero_peak"
                if window[key] is None or abs(watts) > abs(window[key]["ac_w"]):
                    window[key] = dict(at=_stamp(time()-(now-stamp)), ac_w=watts)
        if self._wake_charge is not None:
            start, end, wall = self._wake_charge
            window = self._wake_windows[-1]
            if stamp >= end or stamp - max(start, previous[0] if previous else start) > 3:
                self._wake_charge = None
            elif stamp > start:
                received = _stamp(wall+(stamp-start))
                peak = window["charge_discharge_peak"]
                if watts <= 0:
                    window["first_nonpositive_at"] = received
                    self._wake_charge = None
                elif peak is None or watts > peak["ac_w"]:
                    window["charge_discharge_peak"] = dict(at=received, ac_w=watts,
                                                            after_ack_ms=round((stamp-start)*1000, 1))
        if self._watch is None:
            return
        ack, deadline, ack_wall = self._watch
        if stamp <= ack:
            return
        if stamp >= deadline:
            self.finish("observation_ended")
            return
        if stamp-max(ack, previous[0] if previous else ack) > 3:
            self.finish("measurement_gap")
            return
        row = self._changes[-1]
        sample = dict(at=_stamp(ack_wall+(stamp-ack)), after_ack_ms=round(1000*(stamp-ack), 1), ac_w=watts)
        timing_ac = row["ac_timing"]
        timing_ac["receipts"] += 1
        # Only actual intervals between distinct post-ACK receipts. The ACK
        # itself is not a power measurement. first_ac gives the initial delay.
        if previous and previous[0] > ack:
            timing_ac["max_interval_ms"] = max(timing_ac["max_interval_ms"] or 0,
                                               round(1000*(stamp-previous[0]), 1))
        if row["first_ac"] is None:
            row["first_ac"] = sample
        base, goal = row["before_ac_w"], -row["requested_w"]
        # Movement toward the requested AC power is evidence, not proof of causality.
        already = base is not None and abs(base-goal) <= 45
        if (base is not None and not already and row["reaction"] is None and abs(watts-base) >= 45
                and (watts-base)*(goal-base) > 0):
            row["reaction"] = sample
            if previous and previous[0] > ack:
                timing_ac["before_reaction"] = dict(
                    after_ack_ms=round(1000*(previous[0]-ack), 1), ac_w=previous[1])
        if abs(watts-goal) <= 45:
            row["target"] = sample
            if row["reaction"] is not None:
                timing_ac["reaction_to_target_ms"] = round(
                    sample["after_ack_ms"]-row["reaction"]["after_ack_ms"], 1)
            self.finish("in_band_before_ack" if already else "target_seen")

    def _step(self, row, trigger=False):
        now = monotonic()
        if self._window_at is not None and 0 <= now - self._window_at <= 30:
            window = self._incidents[-1]
            after = window["after"]
            if len(after) >= 16:
                # Retain the release and the latest resolution of a long burst.
                del after[8]
                window["omitted"] += 1
            after.append(row)
        elif trigger:
            self._incidents.append(dict(before=list(self._steps), event=row, after=[], omitted=0))
            self._window_at = now
        self._steps.append(row)

    def decision(self, event):
        """Only controller-defined codes, never operation IDs or exception text."""
        try:
            if event["event"] == "failure":
                self._wake_phase = None
                self._wake_charge = None
            self._step(event, event["event"] == "failure"
                       or (event["event"] == "idle_zero" and event["kind"] == "inactive")
                       or (event["event"] == "wake" and event["kind"] == "released"))
        except Exception:
            self.counters["observer_errors"] += 1

    def check(self, ctrl, stage, watts):
        """Snapshot what the check can see, even if it fails before any I/O."""
        try:
            dev, states = ctrl.device, ctrl.hass.states
            now, wall = monotonic(), time()
            selector = getattr(states.get("input_select.vp_mode"), "state", None)
            inv, b = dev.inverter, dev.battery
            verified = getattr(getattr(ctrl.readings, "firmware", None), "verified", None)
            row = dict(at=_stamp(wall), event="check", stage=stage, requested_w=watts,
                       firmware_verified=verified if type(verified) is bool else None,
                       selector=selector if selector in ("Automatisch", "Stand-by", "Ontladen",
                             "Laden", "Verkopen", "NOM") else None,
                       work_mode=_number(inv.work_mode), measured_ac_w=_number(inv.ac_power),
                       soc_pct=_number(b.soc), bms_charge_w=_number(b.max_charge_power),
                       bms_discharge_w=_number(b.max_discharge_power),
                       battery_warning=_number(b.warning), battery_fault=_number(b.fault),
                       inverter_fault=_number(inv.fault), system_fault=_number(dev.system.fault),
                       previous_w=dev.modbus_unit.last_ack_power,
                       owned=dev.modbus_unit.owned is not None, pending=dev.modbus_unit.pending is not None)
            for key in ("inverter", "battery", "system", "dispatch"):
                receipt = _number(ctrl.readings.data.captured_s.get(key))
                row[key + "_age_ms"] = None if receipt is None else round((now - receipt) * 1000, 1)
            for key in ("grid_power", "voltage", "grid_current"):
                item = states.get("sensor.vp_" + key)
                for suffix, raw in (("", item.state if item else None),
                                    ("_age_ms", item.attributes.get("source_reported_ts") if item else None)):
                    try:
                        number = _number(float(raw)) if type(raw) in (int, float, str) else None
                    except (TypeError, ValueError, OverflowError):
                        number = None
                    if suffix and number is not None:
                        number = _number(round(1000 * (wall - number), 1))
                    row[key + suffix] = number
            self._step(row)
            return row
        except Exception:
            self.counters["observer_errors"] += 1

    def diagnostics(self):
        return {"recent": [r.copy() for r in self.recent],
                "power_changes": deepcopy(list(self._changes)),
                "wake_windows": deepcopy(list(self._wake_windows)),
                "anomalies": [r.copy() for r in self.anomalies],
                "incident_windows": deepcopy(list(self._incidents)),
                "charge_dip_windows": [self._window_summary(w) for w in self._dip_windows],
                "counters": dict(self.counters)}

    @staticmethod
    def _window_summary(window):
        # Use the final AC boundaries. An end can arrive one panel tick after
        # the pre-read. A read at either side is not evidence inside the dip.
        report = {k: v for k, v in window.items() if k != "_reads"}
        report["samples"] = samples = []
        for ts, row in window["_reads"]:
            phase = ("before" if ts < window["started_ts"] else
                     "after" if window["end_ts"] is not None and ts >= window["end_ts"]
                     else "during" if window["end_ts"] is not None else "open")
            samples.append(dict(phase=phase, **{k: row[k] for k in (
                "pre_at", "pre_active", "pre_w", "pre_target_pct", "since_ack_ms",
                "previous_duration_s", "requested_w", "post_active", "post_w",
                "post_target_pct", "post_duration_s", "at", "outcome", "soc_pct",
                "measured_ac_w", "bms_charge_w", "battery_age_ms", "ac_age_ms") if k in row}))
            if phase == "after":
                break
        return report

    def _observe_dips(self, ctrl, now):
        """Join existing AC observations and pre-reads, with no extra I/O."""
        panel = panel_state(ctrl.hass, ctrl.entry)
        if not panel or panel.attributes.get("restored"):
            return
        dips = panel.attributes.get("charge_dips")
        if not isinstance(dips, Mapping):
            return
        for key in ("last", "active"):
            dip = dips.get(key)
            if not isinstance(dip, Mapping):
                continue
            start = _number(dip.get("started_ts"))
            end = _number(dip.get("end_ts")) if key == "last" else None
            if (start is None or not 0 < start <= now or
                    (key == "last" and (end is None or not start <= end <= now))):
                continue
            window = next((w for w in self._dip_windows if w["started_ts"] == start), None)
            if window is None:
                # Do not import a stale last event from a previous session.
                confirmed = _number(dip.get("confirmed_w"))
                if now - start > 15 or confirmed is None or not 45 < confirmed <= 3680:
                    continue
                window = dict(started_ts=start, end_ts=None, result=None, confirmed_w=confirmed,
                              target_pct=_number(dip.get("target_pct")),
                              soc_pct=_number(dip.get("soc_pct")), omitted=0, _reads=[])
                self._dip_windows.append(window)
                self.counters["dip_windows"] += 1
            reads = window["_reads"]
            if window["end_ts"] is not None and (end is None or now - end > 15
                                                  or (reads and reads[-1][0] >= end)):
                continue
            if end is not None:
                result = dip.get("result")
                window["end_ts"] = end
                window["result"] = result if type(result) is str and result in (
                    "resumed", "command_ended", "not_charging", "measurement_gap",
                    "direction_changed", "request_changed", "confirmation_lost",
                    "control_or_measurement_lost", "p1_invalid", "observation_error") else "other"
            for ts, row in self._pre_reads:
                if ts < start-15 or (reads and ts <= reads[-1][0]):
                    continue
                if ts < start:
                    reads[:] = [(ts, row)]  # Just the closest preceding read.
                    continue
                if end is not None and ts > end+15:
                    break
                reads.append((ts, row))
                if len(reads) > 6:
                    # Preserve both edges of a long pause and disclose truncation.
                    del reads[3]
                    window["omitted"] += 1
                if end is not None and ts >= end:
                    break

    def capture(self, ctrl, previous, command, start, before, pre_at, pre_clock,
                after, wrote, outcome, stage, *, wait_started=None, write_started=None,
                readback_started=None, readback_done=None, permit_sample=None,
                late_ack_ms=None):
        """A lost grant is observed only at pre-read. Its end time and cause are unknown."""
        now = monotonic()
        elapsed = pre_clock - self._ack_at if pre_clock is not None and self._ack_at is not None else None
        if outcome != "deferred_zero":
            self._ack_at = now if outcome == "accepted" else None
        dev = ctrl.device
        battery = getattr(dev, "battery", None)
        soc = _number(getattr(battery, "soc", None))
        ac = _number(getattr(getattr(dev, "inverter", None), "ac_power", None))
        captured = getattr(getattr(ctrl.readings, "data", None), "captured_s", {})

        def age(group):
            stamp = _number(captured.get(group))
            return round(1000 * (now - stamp), 1) if stamp is not None and stamp <= now else None

        def phase_ms(begin, end):
            # Interrupted phases run until capture. Skipped phases have no duration.
            if begin is None:
                return None
            return round(1000 * ((now if end is None else end) - begin), 1)

        valid = type(command) is DispatchCommand
        same = (valid and previous is not None and previous.power == command.power
                and previous.soc_raw == command.soc_raw)
        inactive = before is not None and not before[0] and previous is not None
        ended = inactive and previous.power < 0
        wall = time()
        row = {
            "pre_at": _stamp(pre_at) if pre_at is not None else None,
            "at": _stamp(wall), "stage": stage, "outcome": outcome,
            "elapsed_ms": round(1000 * (now-start), 1), "write_attempted": wrote,
            # elapsed_ms still starts after acquiring the bus.
            "bus_wait_ms": phase_ms(wait_started, start),
            "pre_read_ms": phase_ms(start, pre_clock),
            "checks_ms": phase_ms(pre_clock, write_started),
            "write_ms": phase_ms(write_started, readback_started),
            "readback_ms": phase_ms(readback_started, readback_done),
            "previous_w": -previous.power if previous is not None else None,
            "target_pct": previous.target_soc if previous is not None else None,
            "previous_duration_s": previous.duration if previous is not None else None,
            "since_ack_ms": round(1000 * elapsed, 1) if elapsed is not None else None,
            "requested_w": -command.power if valid else None,
            "requested_target_pct": command.target_soc if valid else None,
            "requested_duration_s": command.duration if valid else None,
            "same_power_target": same, "inactive_after_ack": inactive,
            "soc_pct": soc, "measured_ac_w": ac, "bms_charge_w": _number(
                getattr(battery, "max_charge_power", None)),
            "battery_age_ms": age("battery"), "ac_age_ms": age("inverter"),
        }
        if late_ack_ms is not None:
            row["late_ack_ms"] = late_ack_ms
            self.counters["late_ack_" + outcome] += 1
        _snapshot(row, "pre", before)
        _snapshot(row, "post", after)
        # No power decision here. An inactive register alone cannot distinguish
        # expiry, an internal stop, or another controller releasing the unit.
        advice = "different_request"
        if same and command.power < 0 and before is not None:
            if outcome == "soc_stop":
                advice = "do_not_renew_target"
            elif outcome != "accepted":
                advice = "unconfirmed"
            elif not inactive:
                advice = "active"
            elif elapsed is None or elapsed >= previous.duration:
                advice = "expiry_possible"
            elif soc is None or row["battery_age_ms"] is None or row["battery_age_ms"] > 8000:
                advice = "insufficient_data"
            elif 0 < previous.target_soc - soc <= 0.400001:
                advice = "check_target_stop"
            else:
                advice = "check_inactive"
        row["renewal_shadow"] = advice
        self.recent.append(row)
        try:
            self._power_change(ctrl, row, now, wall, wait_started, readback_done,
                               command.duration if valid else None, permit_sample)
            self._wake_change(ctrl, row, readback_done, now, wall)
        except Exception:
            self.finish("observer_error")
            self.counters["observer_errors"] += 1
        self._step(dict(event="transport", **row), inactive or outcome == "released")
        self.counters["observed"] += 1
        if outcome == "deferred_zero":
            self.counters["deferred_zero"] += 1
        if same:
            self.counters["same_power_target"] += 1
        if inactive or outcome in ("failed", "soc_stop"):
            self.anomalies.append(row)
        if ended:
            self.counters["charge_inactive"] += 1
            self.last_charge_end = {k: row[k] for k in (
                "pre_at", "previous_w", "target_pct", "soc_pct", "measured_ac_w",
                "requested_w", "outcome", "renewal_shadow", "since_ack_ms",
                "previous_duration_s", "battery_age_ms", "ac_age_ms")}
        if advice == "check_target_stop":
            self.counters["check_target_stop"] += 1
        if pre_at is not None:
            self._pre_reads.append((pre_at, row))
        self._observe_dips(ctrl, wall)


class ManagedBus(ReadOnlyBus):
    def __init__(self,unit):
        super().__init__(unit)
        self.extra_registers = ExtraRegisters()
        self._writer=unit
        self.controller=None
        self.owned=None
        self.pending=None
        self.last_seen=None
        self.dispatch_reads = 0
        self.dispatch_writes = 0
        self.accepted=0
        self.released=0
        self.rejected=0
        self.last_ack_ms=None
        self.last_ack_handover=False
        self.last_ack_nom_limited=False
        self.house_grant = None
        self.power_since=None
        self.nom_mode_since=None
        self.nom_return_at=None
        self.nom_match_at=self.nom_last_ac=None
        self.last_ack_power=None
        self.last_ack_command=None
        self.shortened_dispatches=0
        self.submit_step=None
        self.dispatch_trace = DispatchTrace()

    def house_dispatch(self):
        """Publish only a live, owned, acknowledged house discharge, never a request."""
        grant = self.house_grant
        if (not grant or self._closed or self.pending is not None or self.owned is None
                or self.last_ack_command is None or self.last_seen is None or self.last_ack_power is None
                or self.last_ack_power > -50 or self.controller.mode != "on"
                or self.controller._release_pending or self.controller._stopping
                or self.controller.device.dispatch_command != self.last_ack_command
                or not 0 <= monotonic() - self.last_seen[0] < self.last_ack_command.duration):
            return None
        return dict(mode=grant.mode, since=grant.since, watts=self.last_ack_power)

    def _confirmed_house(self, mode, house, command, current, reply, pre_at, done):
        """A late, identical ACK can preserve the old evidence, never grant Auto."""
        selected = self.controller.hass.states.get("input_select.vp_mode")
        if selected is mode:
            return house
        # A renewal can already be on the wire when the selector changes.
        # Require the old, still unexpired command at BOTH register reads.
        if (house is None or house.mode != "Ontladen" or house != self.house_grant
                or not selected or selected.state != "Automatisch" or selected.attributes.get("restored")
                or command != self.last_ack_command or self.last_ack_power != -command.power
                or current != reply or current[0] != 1 or self.last_seen is None
                or not 0 <= done - self.last_seen[0] < command.duration):
            return None
        changed = selected.last_changed.timestamp()
        if not (house.since < changed and pre_at <= changed and 0 <= time()-changed < 1.5):
            return None
        panel = panel_state(self.controller.hass, self.controller.entry)
        edge = panel.attributes.get("house_transition") if panel else None
        if (isinstance(edge, Mapping) and edge.get("from_mode") == house.mode
                and edge.get("from_ts") == house.since and edge.get("to_mode") == selected.state
                and edge.get("to_ts") == changed):
            return self.house_grant
        return None

    def report(self, report, previous, identity_at):
        """Follow every AC poll during NOM, including ramps, without extra reads."""
        snapshot = super().report(report, previous, identity_at)
        try:
            if "inverter" in snapshot.failed:
                self.dispatch_trace.observe_ac(None, None, failed=True)
            elif self.controller is not None and "inverter" in snapshot.updated:
                inverter = self.controller.device.inverter
                self.dispatch_trace.observe_ac(snapshot.captured_s.get("inverter"), inverter.ac_power,
                                               online=type(inverter.work_mode) is int and inverter.work_mode == 1)
        except Exception:
            self.dispatch_trace.finish("observer_error")
            self.dispatch_trace.counters["observer_errors"] += 1
        if self.nom_mode_since is not None and self.nom_return_at is None:
            if "inverter" in snapshot.failed:
                self.nom_match_at = self.nom_last_ac = None
            elif "inverter" in snapshot.updated:
                observe_nom_match(self, snapshot.captured_s.get("inverter"),
                                  self.controller.device.inverter.ac_power)
        return snapshot

    async def read_holding_registers(self, address, count):
        words = await super().read_holding_registers(address, count)
        if self.extra_registers.enabled and address in (0x0100, 0x0400):
            self.extra_registers.observe(address, words, self._received[address][1])
        return words

    async def _poll_extra(self, address, deadline):
        """Yield the existing unit's quiet time to higher-priority traffic."""
        ctrl = self.controller
        if (self._closed or self._io.locked() or ctrl is None or ctrl.busy
                or getattr(ctrl, "_wake", None) is not None):
            return
        previous = self.sequence, self.dispatch_reads, self.failures
        await asyncio.sleep(0.12)
        extra = self.extra_registers
        if (self._io.locked() or self._closed or ctrl is not self.controller
                or ctrl.busy or getattr(ctrl, "_wake", None) is not None
                or ctrl.hass.is_stopping or not ctrl._started or ctrl._stopping
                or ctrl._release_pending or self.pending is not None
                or previous != (self.sequence, self.dispatch_reads, self.failures)
                or (ctrl._expires and ctrl._expires <= deadline)
                or deadline - monotonic() < TIMEOUT_S + 0.15):
            return
        state = ctrl.hass.states.get(ENABLE_ENTITY)
        if state is None or state.state != "on" or state.attributes.get("restored"):
            extra.configure(False)
            return
        if (address != extra.candidate(ctrl.device.battery.module_count)
                or not ctrl.readings.firmware.verified or ctrl.readings.firmware.checking):
            return
        async with self.bus_timing.track(self._io, "optional", address) as use:
            if (self._closed or ctrl.busy or deadline - monotonic() < TIMEOUT_S + 0.15
                    or previous != (self.sequence, self.dispatch_reads, self.failures)):
                return
            quiet = getattr(ctrl, "_last_online_zero", None)
            if (address == 0x044B and quiet and quiet[0] is self.last_seen and self.last_ack_power == 0
                    and self.last_seen is not None and 0 <= monotonic() - self.last_seen[0] <= 3.0
                    and self.last_ack_command is not None and self.last_ack_command.duration >= 14
                    and ctrl._expires > deadline + 3 and ctrl._wake is None and ctrl._quiet_online()
                    and self.owned is not None and not ctrl.setpoint and ctrl.mode == "on"):
                await extra._read_one(self._writer, address, timing=use, spare_until=deadline)
            else:
                await extra._read_one(self._writer, address, timing=use)
        if self._closed or ctrl.hass.states.get(ENABLE_ENTITY) is not state:
            extra.configure(False)

    def close(self):
        self.dispatch_trace.finish("closed")
        self.extra_registers.configure(False)
        super().close()

    def fresh_ack(self,key):
        if self.last_seen is None or self._closed:
            return None
        stamp,row=self.last_seen
        if not 0<=monotonic()-stamp<=6 or stamp<=self._received.get(DISPATCH_ADDRESS,(0,0))[1]:
            return None
        return row.get(key)

    def publish(self,reply):
        if self._closed or len(reply)!=9 or reply[0] not in (0,1):
            return
        raw=(reply[1]<<16)+reply[2]
        self.last_seen=(monotonic(),dict(dispatch_active=bool(reply[0]),
            dispatch_power=raw-32000 if raw else None,
            dispatch_duration=(reply[7]<<16)+reply[8],
            dispatch_soc_target=round(reply[6]*0.4,1)))
        for report in tuple(self.listeners):
            self.controller.hass.loop.call_soon(report)

    async def _readback(self):
        self.dispatch_reads += 1
        words=await self._writer.read_holding_registers(DISPATCH_ADDRESS,9)
        if not isinstance(words,(list,tuple)) or len(words)!=9 or words[0] not in (0, 1) or any(
                type(w) is not int or not 0<=w<=65535 for w in words):
            raise ModbusError('Invalid dispatch reply')
        return tuple(words)

    def _check_late_ack(self, ctrl, command, context):
        """Verify the original command again. Never renegotiate after FC16."""
        power = -command.power
        self.submit_step = "late_permit"
        self.dispatch_trace.check(ctrl, self.submit_step, power)
        require(context == ctrl._request_context() and
                (not power or ctrl._grant_context == context), "request superseded")
        try:
            target = permit(ctrl, power)
        except (CeasePower, IdleTransition, WakeRequired, WakeObservation, KeepZero) as error:
            # A transition before FC16 can select another command. A pending
            # write must instead follow the verified release path.
            raise HomeAssistantError("VitaPower: late confirmation refused") from error
        require((power == 0 and target is None) or target == command.target_soc,
                "request superseded")
        ctrl._check_io_time()

    def _forget_inactive(self):
        """Only after a validated physical read with the active bit clear."""
        self.owned = self.pending = self.house_grant = None
        self.last_ack_power = self.last_ack_command = self.power_since = None
        self.nom_mode_since = self.nom_return_at = None
        self.nom_match_at = self.nom_last_ac = None

    def _idle_ack(self, ctrl):
        """A known transfer or pending write takes the original release path immediately."""
        require(ctrl.mode == "on" and ctrl.setpoint == 0 and ctrl._holding_owned is None
                and self.pending is None, "request superseded")
        ack = ctrl.device.dispatch_command
        if self.owned is None and self.last_ack_command is None and self.last_ack_power is None:
            # An inactive pre-read can precede a transition at the second permit.
            require(ack is None or (type(ack) is DispatchCommand and ack.power == 0),
                    "missing zero proof")
            return None
        require(type(ack) is DispatchCommand and ack.power == 0
                and (1 <= ack.duration <= 21 or (ctrl.zero_handoff is not None
                     and ctrl.zero_handoff.matches(ctrl, ack)))
                and self.owned == tuple(ack.registers()[:9]) and self.last_ack_command == ack
                and self.last_ack_power == 0 and self.last_seen is not None, "missing zero proof")
        return ack

    def check_wake_zero(self, ctrl):
        """Require the previous live ACK, not just a zero number entity."""
        ack = ctrl.device.dispatch_command
        require(type(ack) is DispatchCommand and ack.power == 0
                and (1 <= ack.duration <= 21 or (ctrl.zero_handoff is not None
                     and ctrl.zero_handoff.matches(ctrl, ack)))
                and ack is self.last_ack_command and self.last_ack_power == 0
                and self.pending is None and self.owned == tuple(ack.registers()[:9])
                and self.last_seen is not None and 0 <= monotonic() - self.last_seen[0] < ack.duration,
                "missing zero proof")

    async def observe_idle_zero(self, *, wake=None):
        """Recheck under the bus lock without dispatching, stopping or renewing."""
        async with self.bus_timing.track(self._io, "idle", DISPATCH_ADDRESS) as use:
            ctrl = self.controller
            require(not self._closed and ctrl is not None, "link closed")
            ack = self._idle_ack(ctrl)
            if wake is not None:
                require(ack is None and ctrl._wake is wake and wake.released and wake.ack is None
                        and not wake.job and ctrl.device.dispatch_command is None, "wake revoked")
            use.mark("read")
            current = await self._readback()
            use.mark("local")
            require(not self._closed and ctrl is self.controller, "link closed")
            # Recheck alarms, identity, metering and grant after the await.
            # Even a return to online here needs a *new* request to write.
            try:
                self.dispatch_trace.check(ctrl, "wake_observe" if wake else "idle_check", 0)
                permit(ctrl, 0)
            except WakeObservation:
                if wake is None:
                    raise
            except IdleTransition:
                if wake is not None:
                    raise
            if wake is not None:
                require(ctrl._wake is wake and wake.context == ctrl._request_context()
                        and not current[0] and self._idle_ack(ctrl) is None
                        and ctrl.device.dispatch_command is None, "ownership change")
                self.publish(current)
                return None
            mode = ctrl.hass.states.get("input_select.vp_mode")
            require(self._idle_ack(ctrl) == ack and mode and mode.state in ("Automatisch", "Stand-by", "Laden")
                    and abs(ctrl.device.inverter.ac_power) <= 45, "idle AC outside range")
            if not current[0]:
                self.dispatch_trace.finish("inactive")
                self._forget_inactive()
                ctrl.device.dispatch_command = None
                self.publish(current)
                return None
            require(ack is not None and current == self.owned, "ownership change")
            # Do not publish a new ACK or move the original hardware deadline.
            expires = self.last_seen[0] + ack.duration
            require(self.last_seen[0] <= monotonic() < expires, "grant expired")
            return expires

    async def submit(self,command):
        """Only dispatch and releasing our own grant may reach FC16."""
        self.submit_step = "bus_wait"
        wait_started = monotonic()
        action = "release" if command is None else "dispatch"
        async with self.bus_timing.track(self._io, action, DISPATCH_ADDRESS) as use:
            require(not self._closed and self.controller is not None, 'link closed')
            ctrl=self.controller
            start=monotonic()
            previous = self.last_ack_command
            current = reply = pre_at = pre_clock = None
            permit_sample = late_ack_ms = None
            write_started = readback_started = readback_done = None
            writes = self.dispatch_writes
            outcome = "failed"
            try:
                self.submit_step = "pre_read"
                use.mark("pre_read", start)
                current=await self._readback()
                pre_clock = monotonic()
                use.mark("local", pre_clock)
                pre_at = time()
                self.submit_step = "ownership"
                require(not self._closed, 'link closed')
                if current[0]!=0 and current!=self.owned and current!=self.pending:
                    self.owned=self.pending=None
                    self.house_grant = None
                    self.nom_mode_since = self.nom_return_at = None
                    self.nom_match_at = self.nom_last_ac = None
                    raise HomeAssistantError('VitaPower: another dispatch is active')
                if command is None:
                    if ctrl._wake is not None and not ctrl._wake.released:
                        self.submit_step = "wake_check"
                        self.check_wake_zero(ctrl)
                        require(current == self.owned and ctrl._wake.context == ctrl._request_context()
                                and not ctrl._release_pending and ctrl.mode == "on", "wake revoked")
                        try:
                            self.dispatch_trace.check(ctrl, "wake_check", ctrl.setpoint)
                            permit(ctrl, ctrl.setpoint)
                        except WakeRequired as demand:
                            if demand.peak == ():
                                ctrl._idle_peak = None
                                raise KeepZero("peak_ended") from None
                            if demand.defer:
                                raise KeepZero(demand.defer) from None
                            if demand.peak is not None and not ctrl._peak_persists(demand.peak):
                                raise KeepZero("observe_peak") from None
                        else:
                            # It came online without STOP. Do not convert the
                            # deferred request into power on this read.
                            raise KeepZero("online")
                    self.house_grant = None
                    if current[0]!=0:
                        self.dispatch_writes += 1
                        self.submit_step = "release_write"
                        write_started = monotonic()
                        use.mark("write", write_started)
                        await self._writer.write_registers(DISPATCH_ADDRESS,list(STOP_REGISTERS))
                        self.submit_step = "release_readback"
                        readback_started = monotonic()
                        use.mark("readback", readback_started)
                        reply=await self._readback()
                        readback_done = monotonic()
                        use.mark("local", readback_done)
                        if reply[0]!=0:
                            raise ModbusError('Release unconfirmed')
                    self._forget_inactive()
                    self.publish(current if reply is None else reply)
                    self.released+=1
                    outcome = "released" if reply is not None else "already_inactive"
                    return
                self.submit_step = "request_check"
                require(type(command) is DispatchCommand and 1<=command.duration<=21,
                        'invalid command')
                require(self.pending is None and (current[0]==0 or current==self.owned),
                        'ownership change')
                require(ctrl.mode in ('on','off') and
                        -command.power==(ctrl.setpoint if ctrl.mode=='on' else 0),
                        'request superseded')
                if ctrl._holding_owned is not None:
                    require(command.power==0 and current[0]==1 and
                            current==self.owned==ctrl._holding_owned,
                            'normal stop lost ownership')
                if current[0] == 0 and self.pending is None:
                    # A previously accepted grant may have ended while waiting
                    # on the bus. It is no longer proof of an ongoing transfer.
                    self._forget_inactive()
                self.submit_step = "second_permit"
                # The hardware stop encoded before waiting for the bus must
                # still match the current policy and the live BMS cutoffs.
                refresh = ctrl._idle_refresh
                idle_mode = None
                deferred = None
                if refresh is not None and refresh.deferred_w:
                    # Do not hide a newly invalid request behind a 0 W write.
                    # Recheck the original demand as well as the idle permit.
                    self.check_wake_zero(ctrl)
                    require(current == self.owned and ctrl._request_context() == ctrl._grant_context,
                            "request superseded")
                    try:
                        permit(ctrl, refresh.deferred_w, rechecking_peak=refresh.deferred_w < 0)
                    except WakeRequired as demand:
                        if demand.peak:
                            # A rise between checks needs a new series.
                            ctrl._peak_persists(demand.peak)
                            raise KeepZero("observe_peak") from None
                        if demand.peak == () and not demand.defer:
                            # The original watts no longer fit. No renewal.
                            raise KeepZero("peak_ended") from None
                        require(bool(demand.defer), "request superseded")
                        deferred = demand.defer
                    else:
                        # Back online: the next request must decide the watts.
                        raise KeepZero("online")
                try:
                    permit_sample = self.dispatch_trace.check(ctrl, "second_permit", -command.power)
                    target = permit(ctrl,-command.power)
                except WakeObservation as observation:
                    # The mode changed during this very FC03. Reuse its
                    # locked result without polling again or issuing FC16.
                    require(not current[0] and self._idle_ack(ctrl) is None, "ownership change")
                    self.publish(current)
                    observation.verified_inactive = True
                    raise
                except IdleTransition:
                    if refresh is None or not current[0]:
                        raise
                    # The prior zero must still be active and identical after
                    # the locked pre-read. No restart of an expired grant.
                    ack = self._idle_ack(ctrl)
                    mode = ctrl.hass.states.get("input_select.vp_mode")
                    if (mode and mode.state == "Laden"
                            and refresh.selector[0] in ("Automatisch", "Stand-by")):
                        # An already valid zero crossed a charge selector edge.
                        # Discard this renewal and recheck the old hold only.
                        raise
                    if refresh.charge_context is not None:
                        require(refresh.charge_context == ctrl._request_context(), "request superseded")
                    require(command is refresh.command and command.power == 0
                            and ack is not None and ack is refresh.previous
                            and self.last_seen is refresh.seen and current == self.owned
                            and mode and (mode.state, mode.last_changed) == refresh.selector,
                            "ownership change")
                    require(0 <= monotonic() - self.last_seen[0] < ack.duration, "grant expired")
                    # A deferred request differs from the held 0 W on every
                    # regulator tick. Stick to the usual five-second refresh.
                    if deferred and monotonic() - self.last_seen[0] < min(5, ack.duration / 2):
                        raise KeepZero(deferred)
                    idle_mode = ctrl.device.inverter.work_mode
                    # Both permits saw sleep. The locked read matched all nine
                    # words. Do not begin an optional write with little time
                    # left when the existing hold still has ample time.
                    if idle_mode == 0 and ctrl._defer_sleeping_zero(refresh):
                        self.submit_step = "pre_read"
                        raise DeferSleepingZero("deferred_zero")
                    target = None
                else:
                    if refresh is not None and refresh.first_idle:
                        # Returning online needs a fresh request, just as in b3.
                        raise IdleTransition("VitaPower: idle transition")
                handover = isinstance(target, (ChargeHandover, SaleHandover))
                nom_limited = isinstance(target, NomLimit)
                if nom_limited:
                    require(target.narrows(-command.power), 'request superseded')
                    command = replace(command, power=-target.watts)
                    target = target.target
                elif isinstance(target, SaleHandover):
                    # A new row can only tighten an existing manual sale.
                    # Do not relax the stop from the first permit or restore
                    # higher wattage during a second replan under the lock.
                    if not (-command.power <= target.watts < 0 and target.target >= command.target_soc):
                        raise CeasePower("plan")
                    command = replace(command, power=-target.watts, target_soc=target.target)
                    target = target.target
                elif handover:
                    # Both permits passed. The second checked all live limits
                    # on this smaller (or equal) value while holding the lock.
                    # Neither the hardware target nor the lease may increase.
                    require(0 < target.watts <= -command.power, 'request superseded')
                    command = replace(command, power=-target.watts)
                    target = target.target
                require(target is None or target == command.target_soc, 'request superseded')
                # Optional renewal on an online inverter. Both permits and a
                # locked read of all nine words precede this one-shot branch.
                if (refresh and command is refresh.command and not command.power
                        and current == self.owned and current[0] == 1
                        and self.last_seen is refresh.seen and self.last_ack_command is refresh.previous
                        and ctrl._defer_online_zero(refresh)):
                    self.check_wake_zero(ctrl)
                    self.submit_step = "pre_read"
                    raise DeferSleepingZero("deferred_zero")
                self.submit_step = "remaining_time"
                # A slow pre-read can consume whole seconds. Narrow only the
                # duration, after BOTH checks, without resetting either clock.
                # Never rescue a nearly expired request or retry a write.
                remaining = ctrl._duration()
                shortened = command.duration > remaining
                if shortened:
                    require(remaining > 2, 'request expired')
                    command = replace(command, duration=remaining)
                words=command.registers()
                # Bind the zero to the selected mode *before* yielding to I/O.
                # A mode change while the write is in flight needs a new zero.
                mode = ctrl.hass.states.get("input_select.vp_mode")
                house = ctrl._house_candidate if command.power >= 50 else None
                nom_mode = mode.last_changed if mode and mode.state == "NOM" else None
                returning = ctrl._nom_return_at if not command.power and mode and mode.state == "Automatisch" else None
                if returning is not None:
                    nom_mode = self.nom_mode_since
                epoch, owner = ctrl._epoch, self.owned
                requested = ctrl.mode, ctrl.setpoint
                context = ctrl._grant_context if command.power else ctrl._request_context()
                ctrl._check_io_time()
                self.pending = expected = tuple(words[:9])
                self.dispatch_writes += 1
                self.submit_step = "write"
                write_started = monotonic()
                use.mark("write", write_started)
                await self._writer.write_registers(DISPATCH_ADDRESS,list(words))
                use.mark("local")
                # A concurrent explicit release invalidates the grant before
                # waiting for this lock. Do not reserve time for a revoked ACK.
                ctrl._check_ready(epoch)
                write_by = ctrl._begin_confirmation(command.duration)
                self.submit_step = "readback"
                readback_started = monotonic()
                use.mark("readback", readback_started)
                reply=await self._readback()
                readback_done = monotonic()
                use.mark("local", readback_done)
                completed = ctrl._check_io_time()
                if completed >= write_by:
                    late_ack_ms = round(1000 * (completed - write_by), 1)
                self.submit_step = "match_ack"
                if reply != expected or self.pending != expected:
                    raise ModbusError('Dispatch readback mismatch')
                require(not self._closed and self.controller is ctrl and self.owned == owner,
                        "ownership change")
                ctrl._check_ready(epoch)
                if late_ack_ms is not None:
                    require(requested == (ctrl.mode, ctrl.setpoint), "request superseded")
                    self._check_late_ack(ctrl, command, context)
                # Solar-only jobs can start online and become idle much
                # later. Prove overlap of two real, identical zero holds,
                # including the time spent waiting for the new readback.
                if refresh and refresh.charge_context:
                    refresh.continuous_zero = (
                        current[0] == 1 and current == self.owned
                        and self.last_ack_command is refresh.previous
                        and ctrl.device.dispatch_command is refresh.previous
                        and self.last_seen is refresh.seen and refresh.previous.power == 0
                        and command.power == 0 and 0 <= readback_done - refresh.seen[0] < refresh.previous.duration)
                self.owned,self.pending=reply,None
                self.submit_step = "publish_ack"
                house = self._confirmed_house(mode, house, command, current, reply, pre_at, readback_done)
                if (self.last_ack_power != -command.power or nom_mode != self.nom_mode_since
                        or self.last_seen is None or self.last_ack_command is None
                        or readback_done - self.last_seen[0] >= self.last_ack_command.duration):
                    self.power_since = readback_done
                    self.nom_match_at = self.nom_last_ac = None
                self.nom_mode_since = nom_mode
                self.nom_return_at = returning
                if returning is not None:
                    self.nom_match_at = self.nom_last_ac = None
                self.publish(reply)
                self.accepted+=1
                self.shortened_dispatches += int(shortened)
                self.last_ack_command = command
                self.house_grant = house
                self.last_ack_ms=round((monotonic()-start)*1000,1)
                self.last_ack_power=-command.power
                self.last_ack_handover = handover
                self.last_ack_nom_limited = nom_limited
                if idle_mode is not None:
                    refresh.renewed_mode = idle_mode
                outcome = "accepted"
            except BaseException as error:
                use.mark("local")
                self.house_grant = None
                if isinstance(error, DeferSleepingZero):
                    outcome = "deferred_zero"
                elif isinstance(error, KeepZero):
                    outcome = "wake_online" if str(error) == "online" else str(error)
                elif isinstance(error, WakeRequired):
                    outcome = "wake_required"
                elif isinstance(error, WakeObservation):
                    outcome = "wake_observe"
                elif isinstance(error, IdleTransition):
                    outcome = "idle_transition"
                elif isinstance(error, CeasePower):
                    outcome = {"soc": "soc_stop", "ev": "ev_stop", "nom": "nom_stop"}.get(str(error), "plan_stop")
                else:
                    self.rejected+=1
                raise
            finally:
                try:
                    self.dispatch_trace.capture(ctrl, previous, command, start, current,
                                                pre_at, pre_clock, reply,
                                                self.dispatch_writes != writes,
                                                outcome, self.submit_step,
                                                permit_sample=permit_sample, late_ack_ms=late_ack_ms,
                                                wait_started=wait_started, write_started=write_started,
                                                readback_started=readback_started, readback_done=readback_done)
                except Exception:
                    # Never replace a transport result or cancel a valid release.
                    self.dispatch_trace.counters["observer_errors"] += 1
