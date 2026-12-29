"""Fresh firmware evidence, using the existing offline bus only.

Version fields are diagnostics, never an AC power setting. The BMS register
is an opaque word. In particular it is not a decimal version string.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from time import monotonic

CHECK_S = 300
RETRY_S = 30
MAX_ID_AGE_S = 600
MAX_BATTERY_AGE_S = 10
_EMS = re.compile(r"([0-9]{1,5})\.([0-9]{1,5})\.([0-9]{1,5})(?:-[A-Za-z0-9]{1,4})?")
_MODULE = re.compile(r"[vV]?[0-9]{1,3}(?:\.[0-9]{1,4}){1,3}")


def _ems(value):
    match = _EMS.fullmatch(value) if type(value) is str else None
    if match:
        parts = tuple(map(int, match.groups()))
        if any(parts) and max(parts) < 65535:
            return value
    return None


def _module(value):
    return (type(value) is str and _MODULE.fullmatch(value) is not None
            and any(c in "123456789" for c in value))


def _recent(now, stamp, maximum):
    return type(stamp) in (float, int) and 0 <= stamp <= now and now - stamp <= maximum


@dataclass(frozen=True, slots=True)
class FirmwareVersion:
    ems: str
    inverter: str
    arm: str
    bms_raw: int

    @classmethod
    def from_identity(cls, identity, bms):
        ems = _ems(identity.ems_version)
        inverter, arm = identity.firmware_inverter, identity.firmware_arm
        if (ems and _module(inverter) and _module(arm)
                and type(bms) is int and 0 < bms < 65535):
            return cls(ems, inverter, arm, bms)
        return None


class FirmwareMonitor:
    """One per connection. No timer, separate client, reads of AC limits or writes."""

    def __init__(self, device, *, previous_ems=None, clock=monotonic):
        self._device = device
        self._clock = clock
        self._prior_ems = _ems(previous_ems)
        self._last: FirmwareVersion | None = None
        self._battery_at = None
        self._startup = True
        self._retry_at = 0
        self._epoch = 0
        self._checking = False
        self.wrong_device = False
        self.revision = 0

    @property
    def version(self) -> FirmwareVersion | None:
        now = self._clock()
        if (not self.wrong_device
                and _recent(now, self._battery_at, MAX_BATTERY_AGE_S)
                and _recent(now, self._device.identity_read_at, MAX_ID_AGE_S)):
            return self._last
        return None

    @property
    def checked_at(self):
        return self._device.identity_read_at if self.verified else None

    @property
    def verified(self):
        return self.version is not None

    @property
    def changed(self):
        return self.revision > 0

    @property
    def status(self):
        if not self.verified:
            return "unknown"
        return "changed" if self.changed else "verified"

    @property
    def checking(self):
        """True only while the normal identity read is in flight."""
        return self._checking

    def lost(self):
        """Discard freshness immediately, keep only a baseline for comparison."""
        self._epoch += 1
        self._startup = False
        self._battery_at = None
        self._device.identity_read_at = None

    async def observe(self, battery_at, fetch, *, busy=False):
        """Accept only complete, matching snapshots, integrated in normal readings.

        The first complete reading pairs the setup identity with the BMS word.
        A failed poll, a BMS change or a long silence requires a fresh identity.
        Never delay a time-critical control sample to obtain optional metadata.
        """
        device = self._device
        now = self._clock()
        bms = device.battery.bms_version
        if (not _recent(now, battery_at, MAX_BATTERY_AGE_S)
                or type(bms) is not int or not 0 < bms < 65535):
            self.lost()
            return
        if self._checking:
            return
        if self._startup and _recent(now, device.identity_read_at, CHECK_S):
            candidate = device.identity
            stamp = device.identity_read_at
            self._startup = False
        else:
            if (self._last is None or bms != self._last.bms_raw
                    or not _recent(now, self._battery_at, MAX_BATTERY_AGE_S)):
                self.lost()
            self._battery_at = battery_at
            if self.verified and now - device.identity_read_at < CHECK_S:
                return
            if busy or now < self._retry_at:
                return
            # Do not mutate the old identity on a partial reply. Interleaved
            # stream failures during the new read invalidate its result.
            self.lost()
            epoch = self._epoch
            self._checking = True
            self._retry_at = now + RETRY_S
            stamp = now
            try:
                candidate = await fetch()
            finally:
                self._checking = False
            if epoch != self._epoch or candidate is None:
                return
        if not candidate.serial_number or candidate.serial_number != device.serial_number:
            self.wrong_device = True
            self.lost()
            return
        version = FirmwareVersion.from_identity(candidate, bms)
        if (version is None or bms != device.battery.bms_version
                or not _recent(self._clock(), battery_at, MAX_BATTERY_AGE_S)):
            self.lost()
            self._retry_at = self._clock() + RETRY_S
            return
        if (self._last is not None and self._last != version) or (
                self._last is None and self._prior_ems and self._prior_ems != version.ems):
            self.revision += 1
        self.wrong_device = False
        self._last = version
        self._battery_at = battery_at
        self._retry_at = 0
        device.identity = candidate
        device.identity_read_at = stamp
