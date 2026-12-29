"""Daily energy from a single cumulative meter, without transport or wall-clock reads.

Count integral 0.1 kWh ticks. Keep a bounded checkpoint instead of retaining
all frames. Each entity owns one counter. Never infer PV from different counters.
"""
from dataclasses import dataclass
from datetime import date, datetime, time, timezone

_MAX_TICKS = (1 << 32) - 1
_LEGACY = {"day", "start", "last_total"}
_FIELDS = _LEGACY | {
    "schema", "sampled_at", "source", "known_ticks", "uncertain_ticks", "quality", "reset"
}
_SOURCES = {"sampled", "received"}
_ISSUES = {"late", "boundary", "reset", "clock_change"}
# Generous glitch check from the Dev33 simulation, not a physical control limit.
_MAX_WATTS, _BATCH_LAG_S = 10_000, 900


def _ticks(value: object) -> int | None:
    """Reject non-numeric types, impossible readings and fractional ticks."""
    if type(value) not in (int, float) or not 0 <= value <= _MAX_TICKS / 10:
        return None
    scaled = value * 10
    # Allow the last few float bits lost by multiplying a uint32 reading by 0.1.
    nearest = round(scaled)
    return nearest if abs(scaled - nearest) <= 0.000001 else None


def _valid_time(value: object) -> bool:
    return (
        isinstance(value, datetime)
        and 2000 <= value.year < 2100
        and value.utcoffset() is not None
    )


def _plausible(ticks: int, seconds: float) -> bool:
    # One step is 0.1 kWh, or 360,000 W⋅s. Allow one rounding step.
    return (ticks - 1) * 360_000 <= _MAX_WATTS * (seconds + _BATCH_LAG_S)


def _day_plausible(ticks: int, stamp: datetime) -> bool:
    """Do not allow the batching allowance to accumulate once per poll."""
    local_start = datetime.combine(stamp.date(), time.min, stamp.tzinfo)
    return _plausible(ticks, stamp.timestamp() - local_start.timestamp())


def restore_fields(data: object) -> dict | None:
    """Accept either the three original fields or a complete checked checkpoint."""
    if type(data) is not dict or data.keys() not in (_LEGACY, _FIELDS):
        return None
    day = data["day"]
    try:
        if type(day) is not str or date.fromisoformat(day).isoformat() != day:
            return None
    except ValueError:
        return None
    if not 2000 <= int(day[:4]) < 2100:
        return None
    first, last = _ticks(data["start"]), _ticks(data["last_total"])
    if first is None and data["start"] is not None:
        return None
    if last is None and data["last_total"] is not None:
        return None
    if first is not None and (last is None or first > last or not _plausible(last - first, 25 * 3600)):
        return None
    if data.keys() == _LEGACY:
        return data.copy() if (first is None) == (last is None) else None

    if type(data["schema"]) is not int or data["schema"] != 2 or last is None:
        return None
    if type(data["source"]) is not str or data["source"] not in _SOURCES:
        return None
    if type(data["sampled_at"]) is not str or type(data["reset"]) is not bool:
        return None
    try:
        stamp = datetime.fromisoformat(data["sampled_at"])
    except ValueError:
        return None
    if not _valid_time(stamp) or stamp.date().isoformat() != day:
        return None
    known, shared, issue = data["known_ticks"], data["uncertain_ticks"], data["quality"]
    if any(type(n) is not int or not 0 <= n <= _MAX_TICKS for n in (known, shared)):
        return None
    if issue is None:
        if first is None or last - first != known:
            return None
    elif first is not None or type(issue) is not str or issue not in _ISSUES:
        return None
    if shared and issue not in {"boundary", "reset", "clock_change"}:
        return None
    if issue == "boundary" and not shared:
        return None
    if stamp.time() == time.min and (issue is not None or known):
        return None
    if issue not in {"reset", "clock_change"} and known + shared > last:
        return None
    if not _plausible(known, 25 * 3600):
        return None
    return data.copy()


@dataclass(slots=True)
class DailyCounter:
    """Accumulate from the last accepted meter value, never from a rejected low."""

    day: date | None = None
    at: datetime | None = None
    source: str | None = None
    anchor: int | None = None
    known: int = 0
    shared: int = 0
    quality: str | None = None
    pending: str | None = "missing"
    reset: bool = False

    @classmethod
    def restore(cls, saved: object, now: datetime) -> "DailyCounter":
        fields = restore_fields(saved)
        if not fields or not _valid_time(now) or fields["last_total"] is None:
            return cls()
        day = date.fromisoformat(fields["day"])
        if day > now.date():
            return cls()
        total = _ticks(fields["last_total"])
        if fields.get("schema") != 2:
            # Legacy values retain their observed start. No old timestamp is invented.
            return cls(day=day, anchor=total, known=total - _ticks(fields["start"]))
        at = datetime.fromisoformat(fields["sampled_at"])
        local = at.astimezone(now.tzinfo)
        if (at.timestamp() > now.timestamp() or local.date() != day
                or not _day_plausible(fields["known_ticks"], local)):
            return cls()
        return cls(day, at, fields["source"], total, fields["known_ticks"],
                   fields["uncertain_ticks"], fields["quality"], reset=fields["reset"])

    def checkpoint(self, today: date) -> dict:
        """Old keys stay readable. Unknown starts never pretend to be midnight."""
        data = dict(day=(self.day or today).isoformat(), start=None, last_total=None)
        if self.anchor is not None:
            data["last_total"] = self.anchor / 10
            if self.quality is None:
                data["start"] = (self.anchor - self.known) / 10
        if self.at is not None:
            data.update(schema=2, sampled_at=self.at.isoformat(), source=self.source,
                        known_ticks=self.known, uncertain_ticks=self.shared,
                        quality=self.quality, reset=self.reset)
        return data

    def observe(self, now: datetime, at: datetime, reading: object, *,
                source: str, reset: bool = False) -> None:
        """Advance on ordered readings, ignoring duplicates and keeping suspect gaps open."""
        ticks = _ticks(reading)
        if (ticks is None or type(reset) is not bool or type(source) is not str
                or source not in _SOURCES or not _valid_time(now) or not _valid_time(at)):
            self.pending = "missing"
            return
        stamp = at.astimezone(now.tzinfo)
        utc = at.astimezone(timezone.utc)
        if utc > now.astimezone(timezone.utc):
            self.pending = "future"
            return
        day = stamp.date()
        exact = stamp.time() == time.min
        if self.day is not None and day < self.day:
            self.pending = "out_of_order"
            return
        if self.at is not None:
            elapsed = (utc - self.at.astimezone(timezone.utc)).total_seconds()
            if elapsed < 0:
                self.pending = "out_of_order"
                return
            if not elapsed:
                same = (ticks, source, reset) == (self.anchor, self.source, self.reset)
                self.pending = None if same else "conflict"
                return
        else:
            # Only legacy checkpoints lack a timestamp. Bound their age conservatively.
            elapsed = ((day - self.day).days + 1) * 25 * 3600 if self.day else 0
        if self.anchor is None:
            self.quality = None if exact else "late"
        elif reset or (self.source is not None and self.source != source):
            if self.day != day:
                self.known = self.shared = 0
            self.quality = None if exact else ("reset" if reset else "clock_change")
        else:
            delta = ticks - self.anchor
            if delta < 0 or not _plausible(delta, elapsed):
                self.pending = "lower" if delta < 0 else "spike"
                return
            if self.day == day and (not _day_plausible(self.known + delta, stamp)
                                    or (exact and self.known + delta)):
                self.pending = "spike"
                return
            if self.day != day:
                # A timer alone never produces a reading. A change spanning an
                # unobserved boundary is shared, not credited to either day.
                self.known = 0
                self.shared = 0 if exact else delta
                self.quality = "boundary" if self.shared else None
            else:
                self.known += delta
        self.day, self.at, self.source = day, stamp, source
        self.anchor, self.reset, self.pending = ticks, reset, None

    def recover_day(self, day, records) -> bool:
        """Recover late activation from a recorded start, never a partial delta."""
        if (self.day != day or self.quality != "late" or self.pending or
                self.at is None or self.source != "received" or self.reset or
                not records or self.anchor is None or self.shared):
            return False
        ticks = []
        for index, value in enumerate(records):
            if index and value in ("unknown", "unavailable"):
                continue
            try:
                item = _ticks(float(value))
            except (TypeError, ValueError, OverflowError):
                return False
            if item is None or (ticks and item < ticks[-1]):
                return False
            ticks.append(item)
        if not ticks or ticks[-1] > self.anchor or ticks[0] > self.anchor - self.known:
            return False
        if not _day_plausible(self.anchor - ticks[0], self.at):
            return False
        self.known = self.anchor - ticks[0]
        self.quality = None
        return True

    def issue(self, today: date) -> str | None:
        if self.day != today:
            return "missing"
        return self.pending or self.quality

    def value(self, today: date) -> float | None:
        return None if self.issue(today) else self.known / 10

    def attributes(self, today: date) -> dict:
        """Known part and unassigned change are separate, never additive day totals."""
        current = self.day == today and self.anchor is not None
        return {
            "daily_quality": self.issue(today) or "ok",
            "daily_time_source": self.source,
            "daily_known_kwh": self.known / 10 if current else None,
            "daily_unassigned_kwh": self.shared / 10 if current and self.shared else None,
        }
