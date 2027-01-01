# Embedded under vitapower_setup, December 2026. See WIJZIGINGEN.txt.
"""Passive transport for the VitaPower coordinator. No command interface."""
from __future__ import annotations
import asyncio
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from time import monotonic
from homeassistant.util import dt as dt_util
from modbus_connection import ModbusError
from .vendor.protocol.model import READABLE_RANGES

# A live DC reading ends at 0x0126. The charge and discharge limits at
# 0x012C/0x012D must belong to the same transaction as the SOC and DC data.
_BATTERY_BLOCK = range(0x0100, 0x012E)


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
        async with self._io:
            if self._closed:
                raise ModbusError("Reader stopped")
            self._serial += 1
            seq = self._serial
            for addr in range(address, address + count):
                self._received.pop(addr, None)
            start = monotonic()
            ok = False
            try:
                block = await self.__unit.read_holding_registers(address, count)
                end = monotonic()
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
