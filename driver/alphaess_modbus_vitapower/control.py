# Modified for VitaPower EMHASS: guarded startup and expiring dispatch. See WIJZIGINGEN.txt.
"""Local VitaPower control. A fresh HA setpoint authorizes a short dispatch."""

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
import logging
from math import floor
from time import monotonic, time

from modbus_connection import ModbusError

from homeassistant.core import HassJob, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_time_interval

from .const import DEFAULT_CHARGE_CUTOFF, DEFAULT_DISCHARGE_CUTOFF, MODE_AUTO, MODE_OFF
from .coordinator import VitaPowerConfigEntry, VitaPowerDataUpdateCoordinator
from .vendor.alphaess_modbus_vitapower import DispatchCommand, VitaPower
from .vendor.alphaess_modbus_vitapower.dispatch import DISPATCH_ADDRESS

_LOGGER = logging.getLogger(__name__)

# The HA regulator reaffirms unchanged requests at least every ten seconds.
LEASE_SECONDS = 25
WRITE_TIMEOUT = 3


class VitaPowerController:
    """Apply short explicit grants independently of planner quarter boundaries."""

    boot_guard_version = 1
    shutdown_guard_version = 1

    def __init__(
        self,
        hass: HomeAssistant,
        entry: VitaPowerConfigEntry,
        readings: VitaPowerDataUpdateCoordinator,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.readings = readings
        self.device: VitaPower = readings.device
        self.mode = MODE_AUTO
        self.setpoint = 0
        self._lock = asyncio.Lock()
        self._started = False
        self._stopping = False
        self._release_pending = True
        self._epoch = 0
        self._expires = 0.0
        self._issued_wall = 0.0
        self._listeners: list[Callable[[], None]] = []

    @callback
    def async_start(self) -> None:
        """Discard values independently restored by HA's number and select."""
        self._clear()
        self._started = True
        self.entry.async_on_unload(
            async_track_time_interval(self.hass, self._watchdog, timedelta(seconds=5))
        )
        self.entry.async_on_unload(
            self.hass.async_add_shutdown_job(HassJob(self._shutdown))
        )

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def _clear(self) -> None:
        """Invalidate queued service calls as well as the last power request."""
        self._epoch += 1
        self._expires = 0.0
        self._issued_wall = 0.0
        self.mode = MODE_AUTO
        self.setpoint = 0
        self._notify()

    def _duration(self) -> int:
        wall = time()
        # Plan validity is checked by the sole HA writer before every refresh.
        # A calendar boundary must not interrupt an otherwise healthy request.
        # Both clocks bound the original grant; timers can never renew it.
        age = wall - self._issued_wall
        if not 0 <= age < LEASE_SECONDS:
            return 0
        return floor(min(self._expires - monotonic(), LEASE_SECONDS - age) - WRITE_TIMEOUT)

    async def _release(self) -> None:
        """A new process can inherit an active command it has never written."""
        self._release_pending = True
        try:
            async with asyncio.timeout(WRITE_TIMEOUT * 2):
                await self.device.async_stop_dispatch()
                active = await self.device.modbus_unit.read_holding_registers(
                    DISPATCH_ADDRESS, 1
                )
            if list(active) != [0]:
                raise HomeAssistantError("VitaPower has not confirmed release")
        except (ModbusError, TimeoutError) as err:
            raise HomeAssistantError("VitaPower release could not be verified") from err
        self._release_pending = False

    async def async_apply(self) -> None:
        """Integration setup performs only a release, even after an unclean stop."""
        async with self._lock:
            if self._release_pending:
                await self._release()

    def _check_ready(self, epoch: int) -> None:
        if not self._started or self._stopping or self._release_pending or epoch != self._epoch:
            raise HomeAssistantError("VitaPower is waiting for a confirmed release")

    async def async_set_setpoint(self, setpoint: int) -> None:
        """Only a fresh number action can grant power for at most 25 seconds."""
        epoch = self._epoch
        issued = time()
        expires = monotonic() + LEASE_SECONDS
        async with self._lock:
            self._check_ready(epoch)
            self._expires = expires
            self._issued_wall = issued
            self.setpoint = setpoint
            if self.mode != MODE_AUTO:
                await self._dispatch()
            self._notify()

    async def async_set_mode(self, mode: str) -> None:
        if mode == MODE_AUTO:
            # Synchronously revoke grants already waiting on the I/O lock.
            needs_stop = self._release_pending or self.mode != MODE_AUTO or self.device.dispatch_command is not None
            self._clear()
            if needs_stop:
                self._release_pending = True
                async with self._lock:
                    if self._release_pending:
                        await self._release()
            return

        epoch = self._epoch
        async with self._lock:
            self._check_ready(epoch)
            self.mode = mode
            await self._dispatch()
            self._notify()

    async def _dispatch(self) -> None:
        """Send a bounded grant under the controller lock; never renew it implicitly."""
        duration = self._duration()
        if duration < 1:
            had_command = self.device.dispatch_command is not None
            self._clear()
            if had_command:
                await self._release()
            return
        power = 0 if self.mode == MODE_OFF else self.setpoint
        if power > 0:
            target = self.device.settings.charge_cutoff_soc
            fallback = DEFAULT_CHARGE_CUTOFF
        elif power < 0:
            target = self.device.settings.discharge_cutoff_soc
            fallback = DEFAULT_DISCHARGE_CUTOFF
        else:
            target = self.device.battery.soc
            fallback = DEFAULT_DISCHARGE_CUTOFF
        command = DispatchCommand(
            power=-power, target_soc=fallback if target is None else target, duration=duration
        )
        try:
            async with asyncio.timeout(WRITE_TIMEOUT):
                await self.device.async_dispatch(command)
        except (ModbusError, TimeoutError) as err:
            self._release_pending = True
            self._clear()
            raise HomeAssistantError("VitaPower did not confirm the command") from err

    async def _watchdog(self, now: datetime) -> None:
        """Release only. A timer can never generate or extend a power request."""
        async with self._lock:
            if self.mode != MODE_AUTO and self._duration() < 1:
                self._release_pending = True
                self._clear()
            if self._release_pending:
                try:
                    await self._release()
                except HomeAssistantError as err:
                    _LOGGER.warning("VitaPower release pending: %s", err)

    async def _shutdown(self) -> None:
        """Confirm release before Core's STOP listeners close shared Modbus IO."""
        try:
            await self.async_shutdown()
        except HomeAssistantError as err:
            _LOGGER.warning("VitaPower release could not be confirmed during shutdown: %s", err)

    async def async_shutdown(self) -> None:
        """Fence out queued commands on shutdown and on config entry unload."""
        if not self._stopping:
            self._stopping = True
            self._clear()
            self._release_pending = True
        async with self._lock:
            if self._release_pending:
                await self._release()

    @callback
    def _notify(self) -> None:
        for listener in self._listeners:
            listener()
