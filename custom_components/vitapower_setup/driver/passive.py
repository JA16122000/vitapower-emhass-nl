# Embedded under vitapower_setup, December 2026. See WIJZIGINGEN.txt.
"""Passive transport for the VitaPower coordinator. No command interface."""
from __future__ import annotations
import asyncio
from collections import deque
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from time import monotonic, monotonic_ns
from homeassistant.util import dt as dt_util
from modbus_connection import ModbusError
from .vendor.protocol.model import READABLE_RANGES

# A live DC reading ends at 0x0126. The charge and discharge limits at
# 0x012C/0x012D must belong to the same transaction as the SOC and DC data.
_BATTERY_BLOCK = range(0x0100, 0x012E)
_SLOW_S = 0.5


def _bus_clock():
    return monotonic_ns() / 1e9


def _ms(seconds):
    return round(seconds * 1000, 2)


@dataclass(slots=True)
class _BusUse:
    """Local lock and call boundaries only. Never retain arguments or replies."""

    action: str
    address: int
    requested: float = 0.0
    acquired: float | None = None
    ended: float | None = None
    gap: tuple | None = None
    phases: list = field(default_factory=list)
    clock_error: bool = False

    def now(self):
        # A diagnostic clock failure must never prevent STOP or mask cancellation.
        try:
            return _bus_clock()
        except Exception:
            self.clock_error = True
            return 0.0

    def mark(self, phase, stamp=None):
        self.phases.append((self.now() if stamp is None else stamp, phase))

    def overlap(self, begin, end):
        """Only count each phase's intersection with the requested window."""
        phases = {}
        until = end
        for stamp, name in reversed(self.phases):
            elapsed = until - max(stamp, begin)
            if elapsed > 0:
                phases[name] = phases.get(name, 0) + elapsed
            until = min(until, stamp)
            if until <= begin:
                break
        return {key: _ms(value) for key, value in phases.items() if _ms(value)}


class _BusTiming:
    """Bounded evidence of serialized activity on this driver's lock."""

    def __init__(self):
        self._active = None
        self._history = deque(maxlen=32)
        self._slow = deque(maxlen=24)
        self._gaps = deque(maxlen=24)
        self.errors = self.slow_count = self.gap_count = 0

    @asynccontextmanager
    async def track(self, lock, action, address):
        use = _BusUse(action, address)
        use.requested = use.now()
        result = "interrupted"
        try:
            async with lock:
                use.acquired = use.now()
                self._active = use
                use.mark("local", use.acquired)
                yield use
                result = "completed"
        except asyncio.CancelledError:
            result = "cancelled"
            raise
        finally:
            # Lock already released. A cancelled waiter must leave the
            # actual holder intact and must never appear as a holder itself.
            if self._active is use:
                self._active = None
            try:
                use.ended = use.now()
                if use.clock_error:
                    self.errors += 1
                else:
                    self._record(use, result)
            except Exception:
                self.errors += 1

    def _holders(self, begin, end):
        matches = []
        for use in (*self._history, self._active):
            if use is None or use.clock_error:
                continue
            left = max(begin, use.acquired)
            right = min(end, use.ended) if use.ended is not None else end
            if right > left:
                matches.append((right - left, use, left, right))
        # Bound details even after a very long pause. Time outside the
        # retained evidence cannot be attributed to the bus or scheduler.
        matches.sort(key=lambda item: item[0], reverse=True)
        return {
            "holders": [
                dict(action=use.action, start_register=use.address,
                     overlap_ms=_ms(duration), phases_ms=use.overlap(left, right))
                for duration, use, left, right in matches[:6]
            ],
            "other_held_ms": _ms(sum(item[0] for item in matches[6:])),
            "unattributed_ms": _ms(max(0, end - begin - sum(item[0] for item in matches))),
        }

    def _window(self, use, request, end):
        start = use.acquired if use.acquired is not None else end
        return dict(bus_wait_ms=_ms(start - request),
                    wait=self._holders(request, start),
                    held_ms=_ms(end - start) if use.acquired is not None else None,
                    phases_ms=use.overlap(start, end))

    def _record(self, use, result):
        if use.ended - use.requested >= _SLOW_S or use.gap is not None:
            row = dict(at=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                       action=use.action, start_register=use.address, result=result)
            if use.ended - use.requested >= _SLOW_S:
                self.slow_count += 1
                self._slow.append(dict(row, **self._window(use, use.requested, use.ended)))
            if use.gap is not None:
                # A queued AC poll can predate the last receipt. Its own
                # post-receipt work belongs to the next interval.
                previous, receipt, received_at = use.gap
                request = max(previous, use.requested)
                self.gap_count += 1
                self._gaps.append(dict(
                    row, received_at=received_at.isoformat(timespec="milliseconds"),
                    interval_ms=_ms(receipt - previous),
                    before_request_ms=_ms(request - previous),
                    before_request=self._holders(previous, request),
                    **self._window(use, request, receipt),
                ))
        if use.acquired is not None:
            self._history.append(use)

    def summary(self):
        return dict(slow_ms=_ms(_SLOW_S), slow_count=self.slow_count,
                    slow=deepcopy(list(self._slow)), gap_count=self.gap_count,
                    ac_gaps=deepcopy(list(self._gaps)), observer_errors=self.errors)


@dataclass(frozen=True, slots=True)
class ReadingReport:
    updated: frozenset[str]
    failed: dict
    captured_s: dict[str, float]
    sampled_s: dict[str, float]
    battery_received_at: datetime | None
    battery_sampled_at: datetime | None = None
    ac_record: tuple | None = None


class ReadOnlyBus:
    """Expose FC03 through an HA-managed unit. HA owns the connection."""
    def __init__(self, unit):
        self.__unit = unit
        self._io = asyncio.Lock()
        self.bus_timing = _BusTiming()
        self._received = {}
        self._serial = 0
        self._closed = False
        self.failures = 0
        self.timings = deque(maxlen=128)
        self.ac_receipts = deque(maxlen=181)
        self.dc_receipts = deque(maxlen=61)
        self.ac_gaps = deque(maxlen=64)
        self.ac_median_ms = None
        self.listeners = set()

    def fresh_ack(self, key):
        """A passive sensor only has the polled value, never a command reply."""
        return None

    @property
    def connected(self):
        return not self._closed and self.__unit.connected

    def require_connect_delay(self, seconds):
        self.__unit.require_connect_delay(seconds)

    def set_message_spacing(self, seconds):
        self.__unit.set_message_spacing(seconds)

    @property
    def sequence(self):
        return self._serial

    async def read_holding_registers(self, address, count):
        if (type(address) is not int or type(count) is not int or not 1 <= count <= 100
                or not any(lo <= address <= address + count - 1 <= hi
                           for lo, hi in READABLE_RANGES)):
            raise ModbusError("Invalid VitaPower read range")
        async with self.bus_timing.track(self._io, "poll", address) as use:
            if self._closed:
                raise ModbusError("Reader stopped")
            self._serial += 1
            seq = self._serial
            for addr in range(address, address + count):
                self._received.pop(addr, None)
            start = monotonic()
            ok = False
            try:
                use.mark("read", start)
                block = await self.__unit.read_holding_registers(address, count)
                end = monotonic()
                use.mark("local", end)
                if (self._closed or not isinstance(block, (list, tuple))
                        or len(block) != count
                        or any(type(w) is not int or not 0 <= w <= 65535 for w in block)):
                    raise ModbusError("Missing or invalid register block")
                stamp = (seq, end, dt_util.now())
                if address == _BATTERY_BLOCK.start and count >= len(_BATTERY_BLOCK):
                    # Receipt clocks only. No assumption of simultaneous AC/DC
                    # sampling and no further transaction on the shared unit.
                    self.dc_receipts.append((end, self.ac_receipts[-1] if self.ac_receipts else None))
                if address == 0x0400 and count >= 14:
                    # Distinguish time before this FC03 (other work, scheduling,
                    # waiting for the lock) from time inside the read. Neither
                    # is an inverter sampling timestamp. Keep no register data.
                    if self.ac_receipts and end - self.ac_receipts[-1] > 3:
                        previous = self.ac_receipts[-1]
                        use.gap = previous, end, stamp[2]
                        self.ac_gaps.append((
                            stamp[2], round(1000 * (end - previous), 2),
                            round(1000 * (start - previous), 2),
                            round(1000 * (end - start), 2),
                        ))
                    self.ac_receipts.append(end)
                    if len(self.ac_receipts) >= 2:
                        from statistics import median
                        ticks = list(self.ac_receipts)[-61:]
                        self.ac_median_ms = round(1000 * median(
                            b - a for a, b in zip(ticks, ticks[1:])
                        ))
                for addr in range(address, address + count):
                    self._received[addr] = stamp
                ok = True
                return list(block)
            finally:
                if not ok:
                    self.failures += 1
                self.timings.append((seq, address, count, start, monotonic(), ok))

    def close(self):
        self._closed = True
        self._received.clear()

    def report(self, report, previous, identity_at):
        captured = {}
        wall = None
        failed = dict(report.failed)
        updated = frozenset(report.updated)
        for key, address in (("battery", 0x0102), ("inverter", 0x040C),
                             ("dispatch", 0x0880), ("system", 0x08D4),
                             ("settings", 0x0850)):
            receipt = self._received.get(address)
            if (key in updated and key not in failed and receipt is not None
                    and receipt[0] > previous and not self._closed):
                if key == "battery":
                    if any(self._received.get(addr) is not receipt for addr in _BATTERY_BLOCK):
                        continue
                    wall = receipt[2]
                captured[key] = receipt[1]
        return ReadingReport(updated, failed, captured, {}, wall)
