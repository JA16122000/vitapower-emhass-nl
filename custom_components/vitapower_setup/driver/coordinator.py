# Embedded under vitapower_setup, December 2026. See WIJZIGINGEN.txt.
# Modified for Dev54 firmware observation, 2026-12-23. See WIJZIGINGEN.txt.
# Modified for VitaPower Dev49 offline, 2026-12-22. See WIJZIGINGEN.txt.
# Modified for VitaPower EMHASS offline integration, 2026-12-18. See WIJZIGINGEN.txt.
"""Data update coordinator for AlphaESS VitaPower batteries."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
import asyncio
from time import monotonic
from datetime import datetime, timedelta, timezone
import logging
from typing import TYPE_CHECKING, override

from modbus_connection import ModbusError

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed


from .firmware import FirmwareMonitor
from .practice import Practice

from .passive import ReadingReport
from .const import ATTR_MANUFACTURER, DEFAULT_NAME, DOMAIN, MODEL
from .vendor.protocol import Identity, UpdateReport, VitaPower

_LOGGER = logging.getLogger(__name__)


class VitaPowerDataUpdateCoordinator(DataUpdateCoordinator[ReadingReport]):
    """Poll one half of a VitaPower: its readings or its settings."""

    config_entry: VitaPowerConfigEntry
    device: VitaPower

    def __init__(
        self,
        hass: HomeAssistant,
        entry: VitaPowerConfigEntry,
        name: str,
        device: VitaPower,
        poll: Callable[[], Awaitable[UpdateReport]],
        interval: timedelta,
        *,
        readings: bool = False,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=name,
            update_interval=None if readings else interval,
        )
        self.device = device
        self._poll = poll
        self._failing: set[str] = set()
        self._is_readings = readings
        self.practice = Practice() if readings else None
        self._clock_task = None
        self._period = interval.total_seconds()
        self._next_full = 0.0
        self._ac_started = 0.0
        self._last_ac_receipt = None
        self.ac_gaps_over_3s = 0
        self.ac_last_gap_at = None
        self.ac_max_interval_ms = None
        self.ac_interleaved_polls = 0
        self.ac_listeners = set()
        self.ac_only = False
        self.extra_registers = getattr(device.modbus_unit, "extra_registers", None) if readings else None
        if readings:
            registered = self._registered_device()
            device.firmware = FirmwareMonitor(
                device, previous_ems=registered.sw_version if registered else None
            )
            self._link_errors = self._error_count()
            from .limits import LocalLimits
            self.ac_limits = LocalLimits(hass)
        self.firmware = device.firmware

    def start_polling(self) -> None:
        """One HA-managed clock. No queued timer callbacks or second unit."""
        if self.config_entry.pref_disable_polling or self._clock_task is not None:
            return
        self._clock_task = self.config_entry.async_create_background_task(
            self.hass, self._run_clock(), "VitaPower AC", eager_start=False
        )

    async def stop_polling(self) -> None:
        task = self._clock_task
        self._clock_task = None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _run_clock(self) -> None:
        deadline = monotonic() + self._period
        while not self.hass.is_stopping:
            await asyncio.sleep(max(0, deadline - monotonic()))
            if self.hass.is_stopping or self.config_entry.pref_disable_polling:
                return
            started = monotonic()
            try:
                await self.async_refresh()
                healthy = self.last_update_success and not self.data.failed
            except Exception:
                _LOGGER.exception("VitaPower refresh failed")
                healthy = False
            if healthy:
                controller = getattr(self.device.modbus_unit, "controller", None)
                if controller is not None and getattr(controller, "_wake", None) is not None:
                    try:
                        await controller.async_online_observed()
                    except Exception:
                        # Optional, one-shot signal. Its failure is not a
                        # Modbus error and must never slow the AC clock.
                        _LOGGER.exception("VitaPower online evaluation unavailable")
            # Start-to-start cadence. Never queue catch-up reads after a slow reply.
            now = monotonic()
            if healthy:
                # An AC read taken during a slow poll already used the next tick.
                deadline = max(max(started, self._ac_started) + self._period, now + 0.12)
            else:
                self._next_full = 0.0
                deadline = now + 5.0
            if self.extra_registers is not None:
                await self.extra_registers.after_poll(self, healthy, deadline)

    def _record_ac_timing(self, bus):
        """Count consecutive real AC replies even when a later group fails."""
        # Each call can receive one normal and one interleaved inverter reply.
        for stamp in list(bus.ac_receipts)[-2:]:
            previous = self._last_ac_receipt
            if previous is not None:
                if stamp <= previous:
                    continue
                gap = stamp - previous
                self.ac_max_interval_ms = max(self.ac_max_interval_ms or 0, round(gap * 1000, 2))
                if gap > 3:
                    self.ac_gaps_over_3s += 1
                    received = datetime.now(timezone.utc) - timedelta(seconds=monotonic() - stamp)
                    self.ac_last_gap_at = received.isoformat(timespec="milliseconds")
            self._last_ac_receipt = stamp

    def _publish_ac(self, stamp):
        for notify in tuple(self.ac_listeners):
            try:
                notify(stamp)
            except Exception:
                _LOGGER.exception('VitaPower AC publication failed')

    def _online_first(self, bus, before, stamp):
        """Use one normal AC-only publication for the rising online edge.

        No commands here. Keep the old group stamps and the full poll due.
        Only with valid recent slow reports from AFTER our own release.
        """
        ctrl = getattr(bus, "controller", None)
        wake = getattr(ctrl, "_wake", None)
        now = monotonic()
        if (not wake or not wake.released or wake.online_seen or wake.ack is not None
                or ctrl.busy or ctrl._stopping or ctrl._release_pending
                or bus.owned is not None or bus.pending is not None or bus._closed
                or self.firmware.checking or self.firmware.wrong_device
                or type(self.device.inverter.work_mode) is not int or self.device.inverter.work_mode != 1
                or not wake.since < stamp <= now < wake.deadline or now - stamp > .5
                or self._period > .91 or self._period <= 0 or self._next_full <= 0
                or now-self._next_full > .5 or self.device.dispatch_command is not None):
            return False
        return all(wake.since < before.captured_s[name] <= stamp and
                   now - before.captured_s[name] + self._period <= 5.75
                   for name in ("battery", "dispatch", "system"))

    async def _paced_read(self, bus, previous):
        """Refresh AC first. Every fifth tick also refreshes all other groups."""
        before = getattr(self, 'data', None)
        start = monotonic()
        self._ac_started = start
        old_ok = (self.last_update_success and before is not None and
                  not before.failed and self.firmware.verified and
                  self._link_errors == bus.failures and
                  all(0 <= start - before.captured_s.get(name, -100) < 6
                      for name in ("inverter", "battery", "dispatch", "system")))
        if not old_ok or self._clock_task is None:
            self._next_full = start + 5 * self._period - 0.03
            return await self._poll(), None
        report = await self.device.async_poll(("inverter",))
        ac = bus.report(report, previous, None)
        stamp = ac.captured_s.get("inverter")
        if (stamp is None or report.failed or not self.firmware.verified
                or self._link_errors != bus.failures):
            self._next_full = 0.0
        elif ((monotonic() < self._next_full and start < self._next_full)
              or self._online_first(bus, before, stamp)):
            # Preserve the receipt times of all slower groups. No new battery
            # sample, dispatch ACK, or firmware evidence is inferred from AC.
            self.ac_only = True
            return report, replace(before, captured_s={**before.captured_s, "inverter": stamp})
        else:
            # Report AC without waiting for three more transactions. Only the
            # AC sensor opts in. Safety decisions still require a complete poll.
            self._publish_ac(stamp)
        self._next_full = start + 5 * self._period - 0.03
        # Keep a single combined report and the same three slower reads. If
        # one of them takes too long, spend at most ONE already due AC tick
        # between groups. Never bypass the shared bus, delay a pending writer,
        # or announce old battery, system or dispatch data as a fresh sample.
        for group in ("battery", "dispatch", "system"):
            report = await self.device.async_poll((group,), report)
            now = monotonic()
            if (group == "system" or self._ac_started != start or now - start < self._period
                    or stamp is None or report.failed or self._link_errors != bus.failures
                    or not self.firmware.verified or self._clock_task is None):
                continue
            controller = getattr(bus, "controller", None)
            version = self.firmware.version
            if (version is None or self.device.battery.bms_version != version.bms_raw
                    or (controller is not None and controller.busy)):
                continue
            self._ac_started = now
            self.ac_interleaved_polls += 1
            before_ac = bus.sequence
            report = await self.device.async_poll(("inverter",), report)
            refreshed = bus.report(report, before_ac, None).captured_s.get("inverter")
            if (refreshed is not None and not report.failed
                    and self._link_errors == bus.failures and self.firmware.verified):
                self._publish_ac(refreshed)
        return report, None

    def _registered_device(self):
        return dr.async_get(self.hass).async_get_device_by_identifier(
            (DOMAIN, self.device.serial_number), self.config_entry.entry_id
        )

    def _error_count(self) -> int:
        return self.device.modbus_unit.failures

    async def _fetch_identity(self):
        candidate = Identity(self.device.modbus_unit)
        try:
            await candidate.async_update(notify=False)
        except (ModbusError, TimeoutError, ValueError):
            _LOGGER.warning("Firmware read incomplete, deferring verification")
            return None
        if self._link_errors != self._error_count():
            return None
        return candidate

    async def _observe_firmware(self, report: ReadingReport) -> None:
        failures = self._error_count()
        if self._link_errors != failures:
            self._link_errors = failures
            self.firmware.lost()
        previous = self.firmware.revision
        stamp = self.firmware.checked_at
        controller = getattr(self.device.modbus_unit, "controller", None)
        # observe() invalidates changed BMS or lost identity even when busy.
        # Only the optional identity fetch can be deferred during a command.
        try:
            await self.firmware.observe(
                report.captured_s.get("battery"), self._fetch_identity,
                busy=bool(controller and controller.busy),
            )
        finally:
            if controller is not None:
                controller.identity_finished()
        version = self.firmware.version
        if version is not None and self.firmware.checked_at != stamp:
            registered = self._registered_device()
            if registered is not None and version.ems != registered.sw_version:
                dr.async_get(self.hass).async_update_device(
                    registered.id, sw_version=version.ems
                )
            if self.firmware.revision != previous:
                _LOGGER.warning("VitaPower firmware changed. Revalidate the AC limits")

    @property
    def device_info(self) -> dr.DeviceInfo:
        """Return device information."""
        version = self.firmware.version
        info = dr.DeviceInfo(
            identifiers={(DOMAIN, self.device.serial_number)},
            manufacturer=ATTR_MANUFACTURER,
            model=MODEL,
            name=DEFAULT_NAME,
            serial_number=self.device.serial_number,
            sw_version=version.ems if version is not None else None,
        )
        return info

    @override
    async def _async_update_data(self) -> ReadingReport:
        bus = self.device.modbus_unit
        previous = bus.sequence
        self.ac_only = False
        try:
            if self._is_readings:
                report, partial = await self._paced_read(bus, previous)
                if partial is not None:
                    self.practice.observe(self.device, partial, self.extra_registers,
                                          verified=self.firmware.verified)
                    return partial
            else:
                report = await self._poll()
        except ModbusError as err:
            self.firmware.lost()
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="modbus_error",
            ) from err
        finally:
            if self._is_readings:
                self._record_ac_timing(bus)
        snapshot = bus.report(report, previous, None)
        if report.failed or not report.updated:
            self.firmware.lost()
        elif self._is_readings:
            await self._observe_firmware(snapshot)
        # The address can be handed to another battery after setup.
        serial = self.device.identity.serial_number
        if self.firmware.wrong_device or not serial or serial != self.device.serial_number:
            self.firmware.lost()
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="wrong_device",
            )
        if not report.updated:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="no_component_answered",
            ) from ExceptionGroup(
                "all components failed to refresh", list(report.failed.values())
            )
        self._log_component_changes(report)
        checked = self.firmware.checked_at
        if checked is not None:
            snapshot.captured_s["identity"] = checked
        if self._is_readings:
            self.practice.observe(self.device, snapshot, self.extra_registers,
                                  verified=self.firmware.verified)
        return snapshot

    def _log_component_changes(self, report: UpdateReport) -> None:
        """Log a component's first failure and its recovery, once each."""
        for name, cause in report.failed.items():
            if name not in self._failing:
                self._failing.add(name)
                _LOGGER.warning(
                    "%s: %s failed to refresh, its entities are unavailable: %s",
                    self.name,
                    name,
                    cause,
                )
        for name in report.updated & self._failing:
            self._failing.discard(name)
            _LOGGER.info("%s: %s is available again", self.name, name)


@dataclass
class VitaPowerRuntimeData:
    """Class to hold runtime data."""

    readings: VitaPowerDataUpdateCoordinator
    settings: VitaPowerDataUpdateCoordinator
    controller: object | None = None
    estimate_limits: tuple[float, float] | None = None

    def coordinator_for(self, component: str) -> VitaPowerDataUpdateCoordinator:
        """Which coordinator owns a given component's data."""
        if component == "identity" or component in self.readings.device.readings_components:
            return self.readings
        return self.settings


type VitaPowerConfigEntry = ConfigEntry[dict[str, object]]
