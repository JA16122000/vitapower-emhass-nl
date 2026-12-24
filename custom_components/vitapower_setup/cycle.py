"""AC round-trip measurements. No communication with the inverter or planner."""

# The native driver reports every five seconds. Allow jitter, never bridge a
# missed polling interval. Timestamps refer to reception, not a device clock.
MAX_GAP_S = 8
MAX_W = 4500  # Reject corrupt readings outside a single 3600 AC inverter's range.
KWH = 3_600_000


def number(value):
    return type(value) in (float, int) and -1e15 < value < 1e15


def restored_result(value, now):
    """Only accept internally consistent completed results of the current format."""
    fields = {"in_kwh", "out_kwh", "min_soc", "duration_s", "efficiency_pct", "ended_at"}
    if not isinstance(value, dict) or set(value) != fields or not all(map(number, value.values())):
        return None
    incoming, outgoing = value["in_kwh"], value["out_kwh"]
    seconds, pct = value["duration_s"], value["efficiency_pct"]
    if (0 < seconds <= value["ended_at"] <= now and 0 <= value["min_soc"] <= 80
            and 1 <= outgoing < incoming and 0 < pct < 100
            and (incoming + outgoing) * KWH <= (seconds + 1) * MAX_W
            and abs(100 * outgoing / incoming - pct) < 0.01):
        return dict(value)
    return None


class CycleMeter:
    """From the first discharge after full to a confirmed, recharged full."""

    def __init__(self):
        self.last = None
        self.gap()

    def gap(self):
        self._prev = None
        self._reset(False)

    def _reset(self, armed):
        self.status = "ready" if armed else "waiting_full"
        self._start = self._full_since = self._low = None
        self._charged_near_full = False
        self._in_ws = self._out_ws = 0.0

    def feed(self, t, ac, soc, *, fresh_soc=True):
        """Use actual elapsed seconds and the last reported AC power, positive out."""
        if (not all(map(number, (t, ac, soc))) or not 0 <= soc <= 100
                or abs(ac) > MAX_W):
            self.gap()
            return
        if self._prev and not 0 < t - self._prev[0] <= MAX_GAP_S:
            self.gap()
        if self._start is not None:
            then, watts = self._prev
            # Split signs before summing. Include standby and all intermediate charges.
            self._out_ws += max(0, watts) * (t - then)
            self._in_ws += max(0, -watts) * (t - then)
            self._low = min(self._low, soc)
            if soc < 95:
                self._charged_near_full = False
            elif watts < -50:
                self._charged_near_full = True
            if soc < 100:
                self._full_since = None
                self.status = "measuring"
            elif self._low == 100:
                if ac <= 0:
                    self._reset(True)  # Pulse at full, before SOC changed.
            elif ac > 0:
                self._reset(False)  # Discharge already resumed. No reliable endpoint.
            elif ac < -50:
                self._full_since = None  # Charging despite the displayed 100%.
                self.status = "confirming_full"
            elif self._full_since is None:
                self._full_since = t
                self.status = "confirming_full"
            elif fresh_soc and t - self._full_since >= 4:
                self._finish(t)
                self._reset(True)
        if self._start is None:
            if soc == 100 and ac <= 0:
                self.status = "ready"
            elif soc < 99:
                self.status = "waiting_full"
            if self.status == "ready" and ac > 0:
                self._start, self._low = t, soc
                self.status = "measuring"
        self._prev = (t, ac)

    def _finish(self, t):
        if (self._low <= 80 and self._charged_near_full
                and KWH <= self._out_ws < self._in_ws):
            result = {"in_kwh": round(self._in_ws / KWH, 6),
                      "out_kwh": round(self._out_ws / KWH, 6),
                      "duration_s": round(t - self._start, 1),
                      "min_soc": self._low, "ended_at": t,
                      "efficiency_pct": round(100 * self._out_ws / self._in_ws, 2)}
            if restored_result(result, t) is not None:
                self.last = result
