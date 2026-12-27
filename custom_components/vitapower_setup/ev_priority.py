"""Opt-in EV priority. Read-only constraints for the single battery writer."""
from collections import deque
from collections.abc import Mapping
from math import isfinite, sqrt
import re


def _number(value):
    if isinstance(value, bool):
        raise ValueError
    n = float(value)
    if not isfinite(n):
        raise ValueError
    return n


def enabled(config):
    return not (isinstance(config, Mapping) and config.get("enabled") is False)


def phase_cap(grid_w, ac_w, volts, amps, main_a, fuse_a, max_a, margin_a, credit_w):
    """Reserve only the EV demand not already measured on this phase.

    Grid import and battery discharge are positive. Nonactive current stays
    charged to the phase. This ceiling can only tighten the live HA limits.
    """
    values = (grid_w, ac_w, volts, amps, main_a, fuse_a, max_a, margin_a, credit_w)
    if not all(type(n) in (int, float) and isfinite(n) for n in values):
        return 0
    if not (207 <= volts <= 253 and 0 <= amps <= 100 and abs(ac_w) <= 4500
            and abs(grid_w) <= (amps+1)*volts and 0.5 < main_a <= 63
            and fuse_a in (16, 20, 25, 32, 35, 40, 50, 63)
            and 0 <= margin_a <= 20 and margin_a < fuse_a
            and 1 <= max_a <= 63 and 0 <= credit_w <= max_a*volts):
        return 0
    limit = min(min(main_a, fuse_a) - 0.5, fuse_a - margin_a)
    nonactive_sq = max(0, (amps*volts)**2 - grid_w**2)
    room_sq = (limit * volts)**2 - nonactive_sq
    if room_sq <= 0:
        return 0
    reserve = max_a*volts - credit_w
    remaining = sqrt(room_sq) - (grid_w + ac_w) - reserve
    return int(min(3680, max(0, remaining)) // 10) * 10


class Priority:
    """A session survives charger pauses. Only a confirmed end releases it.

    The panel samples once per second. Bus rechecks read the same live
    sources, but can never create an idle permission or increase the credit.
    """
    def __init__(self, states, config, started):
        self.states = states
        self.config = config
        self.started = started
        self.off_since = None
        self.last_tick = None
        self.samples = deque(maxlen=32)
        self.credit = 0

    def _read(self, key, domain, now):
        name = self.config[key]
        if not isinstance(name, str) or not re.fullmatch(domain + r"\.[a-z0-9_]+", name):
            raise ValueError
        s = self.states.get(name)
        if s is None or s.attributes.get("restored"):
            raise ValueError
        at = _number(s.last_reported.timestamp())
        if not (self.started <= at <= now and now-at <= 60):
            raise ValueError
        return s, at

    def _signals(self, now):
        c = self.config
        if not isinstance(c, Mapping) or c.get("enabled") is not True:
            raise ValueError
        if not (type(c["max_a"]) is int and 1 <= c["max_a"] <= 63
                and type(c["margin_a"]) is int and 0 <= c["margin_a"] <= 20):
            raise ValueError
        flag, _ = self._read("session", "binary_sensor", now)
        power, at = self._read("power", "sensor", now)
        scale = {"W": 1, "kW": 1000}[power.attributes.get("unit_of_measurement")]
        watts = _number(power.state)*scale
        if flag.state not in ("on", "off") or not 0 <= watts <= c["max_a"]*253:
            raise ValueError
        if flag.state == "off" and watts > 10:
            raise ValueError
        return flag.state == "on", watts, at

    def _clear_credit(self):
        self.samples.clear()
        self.credit = 0

    def _measure(self, now, observe, grid_w, ac_w, volts, amps, main_a, fuse_a, p1_at):
        active, watts, at = self._signals(now)
        if self.last_tick is None or not 0 <= now-self.last_tick <= 3:
            self.off_since = None
            self._clear_credit()
        if observe:
            self.last_tick = now
        if not active:
            self._clear_credit()
            if observe and self.off_since is None:
                self.off_since = now
            if self.off_since is not None and now-self.off_since >= 30:
                return None, "Vrij"
            return 0, "Wacht op 30 s zonder laadsessie"
        self.off_since = None
        if (not 0 <= now-at <= 5 or not 0 <= now-_number(p1_at) <= 5
                or abs(at-p1_at) > 2):
            self._clear_credit()
            return 0, "Wacht op gelijktijdige metingen van laadpaal en P1"
        if watts > self.config["max_a"]*volts:
            self._clear_credit()
            return 0, "Laadvermogen boven de ingestelde fasestroom"
        # A falling P1 value can arrive before the EV reports a pause.
        # Hold the tightest full phase bound as well as the lowest EV
        # credit over a window longer than the permitted two-second skew.
        # A bus check can always reduce permission, never learn a new limit.
        def ceiling(credit):
            return phase_cap(grid_w, ac_w, volts, amps, main_a, fuse_a,
                             self.config["max_a"], self.config["margin_a"], credit)

        if observe:
            if self.samples and (at < self.samples[-1][1] or p1_at < self.samples[-1][2]):
                self._clear_credit()
                return 0, "Tijd van de meting is teruggelopen"
            self.samples.append((now, at, p1_at, watts, ceiling(watts)))
            while len(self.samples) > 1 and self.samples[1][0] <= now-3:
                self.samples.popleft()
            start, first_ev, first_p1, _, _ = self.samples[0]
            self.credit = (min(item[3] for item in self.samples)
                           if now-start >= 3 and at > first_ev and p1_at > first_p1 else 0)
        current = ceiling(min(watts, self.credit))
        cap = min(current, min((item[4] for item in self.samples), default=0))
        return cap, "Laadsessie actief" if cap else "Geen laadruimte voor de thuisaccu"

    def _safe(self, **kwargs):
        try:
            return self._measure(**kwargs)
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            self.off_since = None
            self._clear_credit()
            return 0, "Controleer de laadsessie en het vermogen op de accufase"

    def guard(self, **live):
        """Final limit under the driver's lock, also on session changes."""
        return self._safe(observe=False, **live)[0]

    def observe(self, **live):
        return self._safe(observe=True, **live)
