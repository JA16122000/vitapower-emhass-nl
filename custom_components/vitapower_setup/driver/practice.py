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
        self.reset()

    def reset(self):
        self._direction = self._quiet = self._flow = None
        self._reported = False

    def observe(self, device, report, extra, *, verified):
        try:
            self._observe(device, report, extra, verified)
        except Exception:
            # An unknown device shape must never interrupt regulation.
            self.errors += 1
            self.reset()

    def _observe(self, dev, report, extra, verified):
        now = monotonic()
        times = report.captured_s
        ac = _number(dev.inverter.ac_power)
        if (not verified or report.failed or ac is None or
                not all(k in times and 0 <= now - times[k] <= age for k, age in
                        (("inverter", 2.5), ("battery", 7), ("dispatch", 7), ("system", 7)))):
            self.reset()
            return
        stamp = times["inverter"]
        if self._last_ac is not None:
            if stamp <= self._last_ac:
                return
            if stamp - self._last_ac > 3:
                self.reset()
        self._last_ac = stamp
        b, d, bus = dev.battery, dev.dispatch, dev.modbus_unit
        watts = _number(getattr(bus, "last_ack_power", None))
        command = getattr(bus, "last_ack_command", None)
        if (watts is None or not getattr(bus, "owned", None) or getattr(bus, "pending", None)
                or getattr(dev, "dispatch_overridden", False) or command is None or not command.runs_on(d)
                or d.active is not True or d.mode != 2 or d.power != -watts):
            watts = None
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
        return deepcopy({"events": list(self.events), "full": self.full, "errors": self.errors})
