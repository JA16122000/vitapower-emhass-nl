"""One link per installation. Do not manage, import or modify other entries."""
from dataclasses import dataclass

from homeassistant.exceptions import HomeAssistantError
from modbus_connection import ModbusError

from .const import DOMAIN

LEGACY = "alphaess_modbus_vitapower"
_OWNER = f"{DOMAIN}_modbus_owner"


def _conflict():
    raise HomeAssistantError("driver_conflict")


def _check_entries(hass, entry):
    """A disabled entry can still be unloading. Wait for both conditions."""
    for other in hass.config_entries.async_entries(LEGACY):
        if other.source == "ignore":
            continue
        if (not other.disabled_by or getattr(other.state, "value", None) != "not_loaded"
                or getattr(other, "runtime_data", None) is not None):
            _conflict()
    for other in hass.config_entries.async_entries(DOMAIN):
        if other is entry or other.source == "ignore":
            continue
        if other.data.get("driver") is not None:
            _conflict()


def check_available(hass, entry=None):
    """Reject a conflicting config entry, simultaneous probe or second runtime."""
    _check_entries(hass, entry)
    owner = hass.data.get(_OWNER)
    if owner is not None and (entry is None or owner.entry is not entry
                              or owner.temporary or owner.blocked):
        _conflict()


@dataclass(slots=True)
class Link:
    hass: object
    entry: object
    temporary: bool
    blocked: bool = False

    @classmethod
    def acquire(cls, hass, entry, *, temporary=False):
        check_available(hass, entry)
        if _OWNER in hass.data:
            _conflict()
        owner = cls(hass, entry, temporary)
        hass.data[_OWNER] = owner
        return owner

    def check(self):
        if self.blocked or self.hass.data.get(_OWNER) is not self:
            _conflict()
        try:
            _check_entries(self.hass, self.entry)
        except HomeAssistantError:
            # Never resume a previously active session after a conflict.
            self.blocked = True
            raise

    def release(self):
        self.blocked = True
        if self.hass.data.get(_OWNER) is self:
            del self.hass.data[_OWNER]


class CheckedUnit:
    """Check ownership at the IO boundary, including after an awaited pre-read."""

    def __init__(self, unit, owner):
        self._unit = unit
        self._owner = owner

    def _check(self):
        try:
            self._owner.check()
        except HomeAssistantError:
            raise ModbusError("VitaPower link no longer exclusive") from None

    @property
    def restart_guard(self):
        """The supported Modbus transport has no independent restart protection.

        Never trust an attribute on a transport as proof of hardware protection.
        Only the network-isolated test harness supplies a simulated guard.
        """
        self._check()
        return None

    def require_connect_delay(self, seconds):
        self._unit.require_connect_delay(seconds)

    def set_message_spacing(self, seconds):
        self._unit.set_message_spacing(seconds)

    @property
    def connected(self):
        return self._unit.connected and not self._owner.blocked

    async def read_holding_registers(self, address, count):
        self._check()
        result = await self._unit.read_holding_registers(address, count)
        self._check()
        return result

    async def write_registers(self, address, words):
        self._check()
        entry = self._owner.entry
        if (self._owner.temporary or not entry or entry.data.get("read_only")
                or entry.data.get("installation_mode") != "guided"
                or (entry.data.get("driver") or {}).get("read_only") is not False):
            raise ModbusError("VitaPower write unavailable")
        return await self._unit.write_registers(address, words)
