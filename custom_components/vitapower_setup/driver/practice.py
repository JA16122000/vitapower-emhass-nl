"""Local observations only. No Modbus calls, control decisions or identifiers."""

from collections import deque
from copy import deepcopy
from datetime import datetime, timezone
from math import isfinite
from time import monotonic


def _number(value):
    return value if type(value) in (float, int) and isfinite(value) else None


def _stamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _fields(group, *names):
    return {key: _number(getattr(group, key, None)) for key in names}


class Practice:
    """Correlate distinct, fresh AC receipts with slower snapshots in memory."""

    def __init__(self):
        self.events = deque(maxlen=16)
        self.full = {}
        self._at_full = False
        self._battery = self._last_ac = None
        self._shadow = None
        self.errors = 0
        self._quiet_window = self._last_quiet_window = self._last_candidate = None
        self._capacity_window = self._last_capacity_window = None
        self._previous_soc = None
        self.reset()

    def reset(self):
        self._direction = self._quiet = self._flow = None
        self._reported = False

    def _finish_quiet(self, reason):
        if self._quiet_window is not None:
            row = self._quiet_summary(self._quiet_window)
            row["end_reason"] = reason
            self._last_quiet_window = row
            if row["rest_candidate"]:
                self._last_candidate = row
            self._quiet_window = None

    @staticmethod
    def _quiet_summary(window):
        if window is None:
            return None
        return {k: v for k, v in window.items() if not k.startswith("_")} | {
            "duration_s": round(window["_last"] - window["_start"], 2),
            "rest_candidate": window["_last"] - window["_start"] >= 1800,
            "sleep_confirmed": False, "wake_confirmed": False,
        }

    def _observe_quiet(self, stamp, ac, watts, dispatch, bus):
        # A low AC reading is not the load or internal mode reported by the app.
        # Distinguish active owned zero from an inactive dispatch; never infer
        # sleep from power, absent data or the expiry of a grant.
        if getattr(bus, "pending", None) is not None:
            mode = None
        elif dispatch.active is False:
            mode = "dispatch_inactive"
        elif watts == 0:
            mode = "owned_zero"
        else:
            mode = None
        if mode is None or abs(ac) > 45:
            self._finish_quiet("power_or_dispatch_changed")
            return
        count = getattr(bus, "accepted", None)
        count = count if type(count) is int and count >= 0 and mode == "owned_zero" else None
        row = self._quiet_window
        if row is not None and (row["dispatch"] != mode or not 0 < stamp - row["_last"] <= 3):
            self._finish_quiet("dispatch_changed_or_gap")
            row = None
        if row is None:
            self._quiet_window = dict(dispatch=mode, start_at=_stamp(), last_at=_stamp(),
                                      _start=stamp, _last=stamp, _ack_count=count,
                                      ac_min_w=ac, ac_max_w=ac, samples=1,
                                      observed_zero_ack_steps=0, max_gap_s=0.0)
            return
        gap = stamp - row["_last"]
        # Count only a sampled counter step of exactly one. A larger jump
        # may contain different commands; never fill in missed renewals.
        if count is not None and row["_ack_count"] is not None and count == row["_ack_count"] + 1:
            row["observed_zero_ack_steps"] += 1
        row.update(_last=stamp, _ack_count=count, last_at=_stamp(),
                   ac_min_w=min(ac, row["ac_min_w"]), ac_max_w=max(ac, row["ac_max_w"]),
                   samples=row["samples"] + 1, max_gap_s=round(max(gap, row["max_gap_s"]), 3))

    def _finish_capacity(self, reason):
        if self._capacity_window is not None:
            self._last_capacity_window = self._capacity_summary(self._capacity_window) | {"end_reason": reason}
            self._capacity_window = None
        self._previous_soc = None

    @staticmethod
    def _capacity_summary(window):
        if window is None:
            return None
        return {k: (round(v, 5) if type(v) is float else v)
                for k, v in window.items() if not k.startswith("_")} | {
                    "usable_extra_capacity_proven": False, "basis": "ac_receipts_at_reported_100_pct"}

    def _observe_capacity(self, stamp, soc_at, soc, ac):
        # Only integrate intervals with adjacent sampled AC readings and a
        # fresh 100% report on both sides. A gap or lower SOC ends the window.
        if soc is None or not 0 <= soc <= 100:
            self._finish_capacity("invalid_soc")
            return
        if soc != 100:
            self._finish_capacity("soc_below_full")
            self._previous_soc = (soc_at, soc)
            return
        row = self._capacity_window
        if row is None:
            earlier = self._previous_soc
            transition = bool(earlier and earlier[0] < soc_at <= stamp + 7 and
                              0 < soc_at - earlier[0] <= 7 and earlier[1] < 100)
            # If the SOC receipt is after the AC receipt, do not integrate
            # any earlier AC interval as though the battery was already full.
            self._capacity_window = dict(start_at=_stamp(), last_at=_stamp(),
                                         observed_transition_to_100=transition,
                                         _start=max(stamp, soc_at), _last=stamp, _ac=ac,
                                         ac_input_wh=0.0, ac_output_wh=0.0,
                                         covered_s=0.0, samples=1)
            return
        gap = stamp - row["_last"]
        if not 0 < gap <= 3:
            self._finish_capacity("measurement_gap")
            return
        duration = gap if row["_last"] >= row["_start"] else 0
        if duration > 0:
            # Time-weight the previous receipt only if both endpoints show the
            # same energy direction. No backfill on a direction change or gap.
            previous_ac = row["_ac"]
            if previous_ac < -45 and ac < -45:
                row["ac_input_wh"] += -previous_ac * duration / 3600
                row["covered_s"] += duration
            elif previous_ac > 45 and ac > 45:
                row["ac_output_wh"] += previous_ac * duration / 3600
                row["covered_s"] += duration
        row.update(_last=stamp, _ac=ac, last_at=_stamp(), samples=row["samples"] + 1)

    def _interrupt_evidence(self, reason):
        self._finish_quiet(reason)
        self._finish_capacity(reason)

    def observe(self, device, report, extra, *, verified):
        try:
            self._observe(device, report, extra, verified)
        except Exception:
            # An unknown device shape must never interrupt regulation.
            self.errors += 1
            self._interrupt_evidence("observer_error")
            self.reset()

    def _observe(self, dev, report, extra, verified):
        now = monotonic()
        times = report.captured_s
        ac = _number(dev.inverter.ac_power)
        if (not verified or report.failed or ac is None or
                not all(k in times and 0 <= now - times[k] <= age for k, age in
                        (("inverter", 2.5), ("battery", 7), ("dispatch", 7), ("system", 7)))):
            self._interrupt_evidence("invalid_or_stale_measurement")
            self.reset()
            return
        stamp = times["inverter"]
        if self._last_ac is not None:
            if stamp <= self._last_ac:
                return
            if stamp - self._last_ac > 3:
                self._interrupt_evidence("measurement_gap")
                self.reset()
        self._last_ac = stamp
        b, d, bus = dev.battery, dev.dispatch, dev.modbus_unit
        watts = _number(getattr(bus, "last_ack_power", None))
        command = getattr(bus, "last_ack_command", None)
        if (watts is None or not getattr(bus, "owned", None) or getattr(bus, "pending", None)
                or getattr(dev, "dispatch_overridden", False) or command is None or not command.runs_on(d)
                or d.active is not True or d.mode != 2 or d.power != -watts):
            watts = None
        self._observe_quiet(stamp, ac, watts, d, bus)
        self._observe_capacity(stamp, times["battery"], _number(b.soc), ac)
        cal = _number(extra.value("soc_calibration")) if extra else None

        def snapshot():
            row = dict(at=_stamp(), ac_w=ac, confirmed_w=watts, calibration_raw=cal,
                       age_s={k: round(now-times[k], 2) for k in
                              ("battery", "inverter", "dispatch", "system")},
                       battery=_fields(b, "soc", "dc_power", "max_charge_power",
                                       "max_discharge_power", "status", "relay_status",
                                       "min_cell_voltage", "max_cell_voltage", "warning", "fault"),
                       inverter=_fields(dev.inverter, "work_mode", "fault"),
                       system=_fields(dev.system, "fault"),
                       dispatch=_fields(d, "power", "mode", "soc_target"))
            if extra:
                row["extra"] = {
                    k: {"value": value, "age_s": round(extra.age(k), 2)}
                    for k in ("soc_calibration", "inverter_warning_1", "inverter_warning_2",
                              "inverter_fault_2", "inverter_extended_fault_1", "inverter_extended_fault_2")
                    if (value := _number(extra.value(k))) is not None}
            return row

        if cal != self._shadow:
            if cal is not None and (cal != 0 or self._shadow is not None):
                self.events.append(dict(event="calibration_signal", **snapshot()))
            self._shadow = cal
        if times["battery"] != self._battery:
            self._battery = times["battery"]
            soc = _number(b.soc)
            if soc == 100:
                if not self._at_full:
                    self.full = {"first_100": snapshot()}
                    self._at_full = True
                # Separate observations. None of these proves a calibration.
                for key, seen in (("still_charging", ac < -45),
                                  ("bms_limit_zero", _number(b.max_charge_power) == 0),
                                  ("ha_zero", watts == 0),
                                  ("ac_quiet", abs(ac) <= 45)):
                    if seen and key not in self.full:
                        self.full[key] = snapshot()
            elif soc is not None and 0 <= soc < 100:
                self._at_full = False

        if watts is None or abs(watts) < 150:
            self.reset()
            return
        direction = 1 if watts > 0 else -1
        if direction != self._direction:
            self.reset()
            self._direction = direction
        if abs(ac) > 45:
            self._quiet = None
            self._reported = False
            self._flow = snapshot() if ac * direction < 0 else None
            return
        if self._quiet is None:
            self._quiet = stamp
        elapsed = stamp - self._quiet
        if not self._reported and elapsed >= (6 if self._flow else 20):
            self.events.append(dict(event="stopped" if self._flow else "no_output",
                                    quiet_s=round(elapsed, 2), before=self._flow, **snapshot()))
            self._reported = True

    def summary(self):
        return deepcopy({"events": list(self.events), "full": self.full, "errors": self.errors,
                         "standby_evidence": {"active": self._quiet_summary(self._quiet_window),
                                              "last": self._last_quiet_window,
                                              "last_candidate": self._last_candidate},
                         "capacity_tail": {"active": self._capacity_summary(self._capacity_window),
                                           "last": self._last_capacity_window}})
