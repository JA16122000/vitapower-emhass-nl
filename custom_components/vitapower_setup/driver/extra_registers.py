"""Experimental NL telemetry. No control, identity or firmware decisions.

Map compared with onsmam 0.6.0 (ed02cdc). Meanings may vary with firmware.
Untrusted optional values never enter a ReadingReport or the vendor model.
"""

from __future__ import annotations

import asyncio
import re
from collections import Counter, deque
from datetime import datetime, timezone
from math import remainder
from time import monotonic

ENABLE_ENTITY = "input_boolean.vp_extra_diagnostiek"
TIMEOUT_S = 0.30
_MIN_SPACING = 4
_BACKOFF = 300
_EVIDENCE = 8
_MODULES = tuple(0x02E0 + 16 * i for i in range(12))
# Only these exact FC03 requests are eligible. Never bridge 012E, 0448 or 0449.
# (word count, minimum interval, field names)
_BLOCKS = {
    0x012F: (1, 15, ("soc_calibration",)),
    0x044B: (4, 30, ("inverter_extended_fault_1", "inverter_extended_fault_2")),
    0x0445: (3, 30, ("reactive_power", "apparent_power")),
    0x0654: (5, 21600, ("arm_firmware",)),
    0x074F: (4, 21600, ("ems_suffix",)),
    0x064A: (10, 21600, ("inverter_serial",)),
    0x0753: (6, 21600, ("wifi_serial",)),
    **{addr: (16, 21600, (f"module_{i}_serial",)) for i, addr in enumerate(_MODULES, 1)},
}
_TTL = {key: 3 * interval for _, interval, keys in _BLOCKS.values() for key in keys}
_READ_ERRORS = ("timeout", "transport", "invalid_response")


def _timeout_period(misses):
    """Require a common phase across different blocks, without a device-specific period."""
    if len(misses) < _EVIDENCE or len({address for _, address in misses}) < 2:
        return None
    offsets = [start - misses[0][0] for start, _ in misses]
    span = offsets[-1]
    if not 0 < span <= 4 * 3600:
        return None
    # Try the longest recurrence first. At most 1,800 integer cycle counts,
    # only after a timeout, outside the IO lock. Discard short aliases.
    for cycles in range(1, int(span / (2 * _MIN_SPACING)) + 1):
        period = span / cycles
        if abs(remainder(offsets[1], period)) <= TIMEOUT_S and all(
                abs(remainder(t, period)) <= TIMEOUT_S for t in offsets[2:-1]):
            return period
    return None


def _signed(n: int, bits: int) -> int:
    return n - (1 << bits) if n & (1 << (bits - 1)) else n


def _pair(words, i):
    return words[i] << 16 | words[i + 1]


def _identity(words, *, serial: bool) -> str | None:
    """Reject binary data. Never retain a complete serial, even in this cache."""
    raw = b"".join(w.to_bytes(2, "big") for w in words).rstrip(b"\x00\xff ")
    if serial:
        if not re.fullmatch(rb"[A-Za-z0-9._-]{2,}[A-Za-z0-9]{4}", raw):
            return None
        return "****" + raw[-4:].decode("ascii")
    if (re.fullmatch(rb"[vV]?[0-9]{1,3}(?:\.[0-9]{1,4}){1,3}", raw)
            and any(49 <= b <= 57 for b in raw)):
        return raw.decode("ascii")
    return None


def _decode(address, words):
    if address == 0x012F:
        return (None if words[0] == 0xFFFF else words[0],)
    if address == 0x044B:
        return _pair(words, 0), _pair(words, 2)
    if address == 0x0445:
        return _signed(words[0], 16), _signed(_pair(words, 1), 32)
    if address == 0x074F:
        raw = b"".join(w.to_bytes(2, "big") for w in words).rstrip(b"\x00\xff ")
        return (raw.decode("ascii") if re.fullmatch(rb"[A-Za-z0-9]{1,8}", raw) else None,)
    return (_identity(words, serial=address != 0x0654),)


class ExtraRegisters:
    """A single optional read at most every four seconds, no background worker."""

    def __init__(self):
        self.enabled = False
        self._revision = None
        self._data = {}
        self._due = {}
        # Independent of the value cache. A missing primary poll, a temporary
        # disable or a missing module count must not allow an early retry.
        self._retry_after = {}
        self._next = 0.0
        self.reads = self.errors = 0
        self.last_error = None
        self._last_error_at = None
        self._errors_by_kind = Counter()
        self._blocks = {}
        self._events = deque(maxlen=16)
        # Keep timeout evidence apart from recoveries, including its response
        # length for comparison with FC03 warnings. No register values or IDs.
        self._timeouts = deque(maxlen=64)
        self._misses = deque(maxlen=_EVIDENCE)
        self._period = None
        self._deferred = None
        self._deferrals = 0
        self._events_dropped = 0
        self._unresolved = {}

    def configure(self, enabled, revision=None):
        if not enabled or self.enabled != enabled or self._revision != revision:
            # A session change also revokes a single missed sample's
            # eligibility for the next regular slot. Keep the long cooldown.
            for address, (failed, _) in self._unresolved.items():
                self._retry_after[address] = max(self._retry_after.get(address, 0), failed + _BACKOFF)
            self._data.clear()
            self._due.clear()
            self._unresolved.clear()
            self._misses.clear()
            self._period = None
            self._deferred = None
            self.enabled = enabled
            self._revision = revision

    def age(self, key):
        sample = self._data.get(key)
        return None if sample is None else monotonic() - sample[0]

    def value(self, key):
        age = self.age(key)
        if not self.enabled or age is None or not 0 <= age < _TTL.get(key, 10):
            return None
        return self._data[key][1]

    def summary(self):
        """Fixed codes and ages only. No values, messages or serial fields."""
        return {
            "enabled": self.enabled,
            "reads": self.reads,
            "errors": self.errors,
            "read_errors": sum(self._errors_by_kind[k] for k in _READ_ERRORS),
            "unusable_values": self._errors_by_kind["unknown_value"],
            "internal_errors": self._errors_by_kind["decode"] + self._errors_by_kind["observer"],
            "blocks": {f"0x{address:04X}": dict(row) for address, row in self._blocks.items()},
            "events": [dict(event) for event in self._events],
            "events_dropped": self._events_dropped,
            "timeouts": [row.copy() for row in self._timeouts],
            "timeouts_dropped": max(0, self._errors_by_kind["timeout"] - len(self._timeouts)),
            "phase_deferrals": self._deferrals,
            "timeout_period_s": (round(self._period, 6) if self._period is not None
                                 and 0 <= monotonic() - self._misses[-1][0] <= 3600 else None),
            "last_error": self.last_error,
            "last_error_age_s": (None if self._last_error_at is None else
                                 round(monotonic() - self._last_error_at, 1)),
            "fields": {
                key: {"available": self.value(key) is not None, "age_s": round(self.age(key), 1)}
                for key in self._data if not key.endswith("_serial")
            },
        }

    def _event(self, address, kind, started, now, backoff_s=0, **details):
        # Fixed labels only. Never include a reply, exception string or decoded text.
        if len(self._events) == self._events.maxlen:
            self._events_dropped += 1
        self._events.append(dict(
            at=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            register=f"0x{address:04X}" if address is not None else None,
            kind=kind, elapsed_ms=round((now - started) * 1000, 3) if started is not None else None,
            backoff_s=backoff_s, **details,
        ))

    def _error(self, kind, address=None, started=None, backoff_s=0, **details):
        self.errors += 1
        self.last_error = kind
        self._last_error_at = monotonic()
        self._errors_by_kind[kind] += 1
        if address in self._blocks:
            self._blocks[address][kind] += 1
            self._unresolved[address] = self._last_error_at, kind
        self._event(address, kind, started, self._last_error_at, backoff_s, **details)
        if kind == "timeout" and address in _BLOCKS:
            event = self._events[-1]
            self._timeouts.append(dict(at=event["at"], register=event["register"],
                                       words=_BLOCKS[address][0], elapsed_ms=event["elapsed_ms"]))

    def observe(self, address, words, stamp):
        """Reuse validated words already present in the normal FC03 replies."""
        if not self.enabled or type(stamp) not in (int, float) or not 0 <= monotonic() - stamp < 10:
            return
        try:
            if address == 0x0100 and len(words) >= 0x18:
                for i, key in ((0x16, "lmu_version"), (0x17, "iso_version")):
                    self._data[key] = stamp, words[i] if words[i] not in (0, 0xFFFF) else None
            elif address == 0x0400 and len(words) >= 0x3E:
                v = words[0x0E]
                self._data["backup_voltage"] = stamp, None if v == 0xFFFF else v / 10
                self._data["backup_current"] = stamp, _signed(words[0x11], 16) / 10
                p = _pair(words, 0x1A)
                self._data["backup_power"] = stamp, None if p == 0xFFFFFFFF else p
                self._data["inverter_warning_1"] = stamp, _pair(words, 0x36)
                self._data["inverter_warning_2"] = stamp, _pair(words, 0x38)
                self._data["inverter_fault_2"] = stamp, _pair(words, 0x3C)
        except Exception:
            # Optional decoding must never turn a primary read into a failure.
            self._error("decode", address)

    def candidate(self, module_count):
        now = monotonic()
        if not self.enabled:
            return None
        n = module_count if type(module_count) is int and 1 <= module_count <= 12 else 0
        for address in _MODULES[n:]:
            self._data.pop(_BLOCKS[address][2][0], None)
            self._due.pop(address, None)
            self._unresolved.pop(address, None)
        if now >= self._next:
            # Preserve the next eligible optional slot even if another
            # diagnostic block becomes due during the one-slot deferral.
            order = _BLOCKS if self._deferred is None else (self._deferred, *_BLOCKS)
            for address in order:
                if address in _MODULES[n:]:
                    continue
                if now >= max(self._due.get(address, 0.0), self._retry_after.get(address, 0.0)):
                    return address
        return None

    async def _read_one(self, unit, address, *, timing=None, spare_until=None):
        """Caller owns the managed bus lock. No retries or shared failure stamps."""
        count, interval, keys = _BLOCKS[address]
        started = monotonic()
        # Evaluate at actual dispatch, after all priority and quiet-time
        # checks. Yield at most one eligible slot. The next opportunity
        # goes through all checks again, with no queued work or extra IO.
        if interval < _BACKOFF and self._period is not None and self._deferred is None:
            age = started - self._misses[-1][0]
            if 0 <= age <= 3600 and abs(remainder(age, self._period)) <= TIMEOUT_S:
                self._deferred = address
                self._deferrals += 1
                return
        if self._deferred == address:
            self._deferred = None
        self._next = started + _MIN_SPACING
        self.reads += 1
        if address not in self._blocks:
            self._blocks[address] = Counter(reads=0, ok=0, timeout=0, transport=0,
                                            invalid_response=0, unknown_value=0, decode=0, recovered=0)
        block = self._blocks[address]
        block["reads"] += 1
        details = {}
        try:
            # A single in-flight read of both extended fault masks, only in
            # verified quiet time. No retry, no cached "off" on a timeout.
            budget = TIMEOUT_S
            if (address == 0x044B and spare_until is not None
                    and all(self.value(key) is not None for key in keys)):
                budget = max(budget, min(.42, spare_until - monotonic() - .18))
            async with asyncio.timeout(budget):
                if timing is not None:
                    timing.mark("read")
                try:
                    words = await unit.read_holding_registers(address, count)
                    if address == 0x044B and monotonic() - started >= budget:
                        raise TimeoutError
                finally:
                    if timing is not None:
                        timing.mark("local")
        except TimeoutError:
            kind = "timeout"
        except Exception:
            kind = "transport"
        else:
            if (not isinstance(words, (tuple, list)) or len(words) != count or
                    any(type(w) is not int or not 0 <= w <= 0xFFFF for w in words)):
                kind = "invalid_response"
            else:
                try:
                    values = _decode(address, words)
                except Exception:
                    kind = "decode"
                else:
                    kind = "unknown_value" if None in values else None
                if kind is None:
                    stamp = monotonic()
                    for key, value in zip(keys, values, strict=True):
                        self._data[key] = stamp, value
                    self._retry_after.pop(address, None)
                    self._due[address] = stamp + interval
                    block["ok"] += 1
                    pending = self._unresolved.pop(address, None)
                    if pending is not None:
                        block["recovered"] += 1
                        self._event(address, "recovered", started, stamp,
                                    previous_kind=pending[1], recovered_after_s=round(stamp-pending[0], 3))
                    return
                if kind == "unknown_value":
                    if address == 0x012F:
                        details["detail"] = "sentinel"
                    elif all(w in (0, 0xFFFF, 0x2020) for w in words):
                        details["detail"] = "blank"
                    else:
                        details["detail"] = "unexpected_format"
        backoff = max(_BACKOFF, interval)
        if kind == "timeout" and interval < _BACKOFF:
            if self.enabled and monotonic() - started >= TIMEOUT_S:
                self._misses.append((started, address))
            # A recently validated block may miss ONE sample and still
            # use its ordinary cadence. Eviction below makes a second
            # miss, a stale block or an unsupported address back off.
            if all(self.value(key) is not None for key in keys):
                backoff = interval
        self._error(kind, address, started, backoff, **details)
        for key in keys:
            self._data.pop(key, None)
        self._retry_after[address] = monotonic() + backoff

    async def after_poll(self, coordinator, healthy, deadline):
        """Spend only spare time after a healthy, AC-only refresh."""
        try:
            state = coordinator.hass.states.get(ENABLE_ENTITY)
            firmware = coordinator.firmware
            enabled = bool(healthy and firmware.verified and state is not None
                           and state.state == "on" and not state.attributes.get("restored"))
            self.configure(enabled, firmware.revision)
            if not enabled or not coordinator.ac_only or firmware.checking:
                return
            bus = coordinator.device.modbus_unit
            receipt = coordinator.data.captured_s.get("inverter")
            if (not bus.ac_receipts or receipt != bus.ac_receipts[-1]
                    or not 0 <= monotonic() - receipt < coordinator._period):
                return
            address = self.candidate(coordinator.device.battery.module_count)
            if address is not None and deadline - monotonic() >= TIMEOUT_S + 0.30:
                previous = self._misses[-1] if self._misses else None
                await bus._poll_extra(address, deadline)
                if self._misses and self._misses[-1] != previous:
                    self._period = _timeout_period(self._misses)
        except Exception:
            self._error("observer")
            self.configure(False)
