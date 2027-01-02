# Embedded under vitapower_setup, December 2026. See WIJZIGINGEN.txt.
# Modified for VitaPower EMHASS: guarded startup and expiring dispatch. See WIJZIGINGEN.txt.
"""Local VitaPower control. A fresh HA setpoint authorizes a short dispatch."""

import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
from math import floor,ceil
from time import monotonic, time

from modbus_connection import ModbusError

from homeassistant.core import HassJob, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_time_interval

from .const import CONTROL_MODES, MAX_CHARGE_W, MODE_AUTO, MODE_OFF, MODE_ON
from .panel import panel_state
from .coordinator import VitaPowerConfigEntry, VitaPowerDataUpdateCoordinator
from .limits import (ChargeRestriction, DeferSleepingZero, IdleTransition,
                     WakeObservation, WakeRequired, KeepZero, require)
from .vendor.protocol import DispatchCommand, VitaPower
from .vendor.protocol.dispatch import DISPATCH_ADDRESS

_LOGGER = logging.getLogger(__name__)

# The HA regulator reaffirms unchanged requests at least every ten seconds.
LEASE_SECONDS = 25
WRITE_TIMEOUT = 3
# One final FC03 can use the remaining second of the 25 s grant after
# reserving 3 s for FC16 and 21 s for the command. Never used for writes.
ACK_WINDOW = 1
# Budget for an optional renewal only. No change to either I/O deadline.
ZERO_WRITE_MARGIN = .5
# Keep at least ten seconds even allowing for a previous delayed confirmation.
ZERO_HOLD_RESERVE = 10 + WRITE_TIMEOUT + ACK_WINDOW


@dataclass
class _IdleRefresh:
    """Proof bound to one fresh number request narrowed to zero. Never a timer."""
    command: DispatchCommand
    previous: DispatchCommand
    seen: tuple
    selector: tuple
    first_idle: bool
    sleeping_context: tuple | None = None
    online_context: tuple | None = None
    renewed_mode: int | None = None
    charge_context: tuple | None = None
    continuous_zero: bool = False
    deferred_w: int = 0


@dataclass
class _Wake:
    """One transition, never a grant. The context stays in private memory."""
    context: tuple
    since: float
    released: bool = False
    ack: float | None = None
    online_seen: bool = False

    @property
    def deadline(self):
        return self.since + 20

    @property
    def job(self):
        intent = self.context[3][2]
        return intent[1] if intent and intent[0] is True else None


def _failure_kind(error: BaseException) -> str:
    """Expose only fixed codes. Exception text can contain HA IDs or addresses."""
    if isinstance(error, HomeAssistantError):
        reason = str(error).removeprefix("VitaPower: ")
        if reason in {
            "power request superseded", "charge restricted", "discharge restricted",
            "incomplete or old readings", "another dispatch is active", "plan",
            "soc", "plan expired", "ownership change", "normal stop lost ownership",
            "regulator not available", "hardware or alarm", "AC limits unavailable",
            "grant expired", "request expired", "request superseded", "link closed",
            "stale P1 sample", "inconsistent P1 sample", "invalid P1 timestamp",
            "profile changed", "price source changed", "plan superseded", "no release",
            "no grid headroom", "invalid AC limits", "AC supply", "identity mismatch",
            "hardware alarm", "unknown work mode", "inverter not online",
            "battery configuration", "idle AC outside range", "missing zero proof",
            "wake expired", "wake revoked", "wake release unconfirmed",
            "inactive grant", "calibration hold", "charge not requested",
            "unconfirmed profile", "invalid battery data", "invalid command", "ev",
            "sale not requested", "sale unavailable", "export restricted",
            "cooker active", "cooker unknown", "invalid operation", "nom", "unconfirmed NOM command",
        }:
            return reason
        return "HomeAssistantError"
    if isinstance(error, ModbusError):
        return "ModbusError"
    if isinstance(error, TimeoutError):
        return "TimeoutError"
    if isinstance(error, asyncio.CancelledError):
        return "CancelledError"
    if isinstance(error, ValueError):
        return "ValueError"
    return "unexpected"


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
        self._write_timer: asyncio.Timeout | None = None
        self._trace_request = None
        self._grant_context = None
        self._identity_wait = None
        self.identity_waits = 0
        self.dispatch_failures = 0
        self.last_failure_stage = None
        self.last_failure_substage = None
        self.last_failure_kind = None
        self.recent_dispatch_events = deque(maxlen=32)
        self.zero_transitions = {"soc": 0, "plan": 0, "ev": 0, "nom": 0}
        self._holding_owned = None
        self._nom_return_at = None
        self._charge_owned = None
        self._sale_owned = None
        self._sale_ack = None
        self._started = False
        self._stopping = False
        self.zero_handoff = None
        self._release_pending = True
        self._idle_followup = None
        self._last_online_zero = None
        self._idle_refresh = None
        self._charge_hold = None
        self._idle_peak = None
        self._wake = None
        self.charging_wake_failed_id = None
        self._epoch = 0
        self._expires = 0.0
        self._operation_end = None
        self._issued_wall = 0.0
        self._listeners: list[Callable[[], None]] = []

    @callback
    def async_start(self) -> None:
        """Discard values independently restored by HA's number and select."""
        self._clear()
        self._started = True
        if self.zero_handoff is not None:
            # Only a verified, already active zero. No restored request or
            # software lease. Wait for HA's normal guarded recovery.
            self.mode = MODE_ON
            self._notify()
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
    def _clear(self, *, keep_wake=False) -> None:
        """Invalidate queued service calls as well as the last power request."""
        self._charge_hold = None
        self._idle_peak = None
        if not keep_wake:
            self._cancel_wake()
        self._epoch += 1
        self._idle_followup = None
        self._last_online_zero = None
        self._idle_refresh = None
        self._grant_context = None
        self._sale_ack = None
        self.identity_finished()
        self._expires = 0.0
        self._operation_end = None
        self._issued_wall = 0.0
        self.mode = MODE_AUTO
        self.setpoint = 0
        self._notify()

    @property
    def busy(self) -> bool:
        return self._lock.locked()

    def identity_finished(self) -> None:
        # A wake-up is never permission. The caller rechecks its epoch and
        # validates the whole grant, including firmware, after every wait.
        if self._identity_wait is not None:
            self._identity_wait.set()

    def _request_context(self):
        """Freeze only the operative intent, never a speculative future slot.

        The live HA writer selects the row that ends at valid_until, including
        its bounded handover. Plan revisions with the same intent can continue.
        """
        from collections.abc import Mapping
        from homeassistant.util.dt import parse_datetime
        from .limits import profile_context

        def marker(key):
            item = self.hass.states.get(key)
            return (getattr(item, "state", None), getattr(item, "last_changed", None))

        mode = marker("input_select.vp_mode")
        # Freeze only the authorization. Progress counters, prices shown in
        # the card and the one-second heartbeat are not new requests.
        operation = panel_state(self.hass, self.entry)
        intent = None if operation is None else tuple(operation.attributes.get(k) for k in (
            "active", "id", "started_ts", "until_ts", "kind", "source", "power_w",
            "target_pct", "override", "minimum_pct", "recovery_w", "stop_pct"))
        base = (mode, marker("input_text.vp_plan_session"),
                marker("input_text.vp_release_session"),
                (marker("input_select.vp_strategy"), profile_context(self.hass), intent))
        if mode[0] not in ("Automatisch", "Verkopen"):
            return base
        if mode[0] == "Verkopen":
            # A changed forecast is not a changed user request. Pin the
            # authorisation, including the separate legacy quarter button.
            button = None if intent and intent[0] is True else marker("input_button.vp_netexport_kwartier")
            sale = (marker("input_select.vp_netverkoop"), marker("input_text.vp_kookstatus"), button,
                    operation.attributes.get("energy_kwh") if operation else None)
            base = base[:3] + (base[3] + (sale,),)
        plan = self.hass.states.get("sensor.vp_plan")
        attrs = getattr(plan, "attributes", {})
        # No copying of price series or full plans. An unusual plan shape can
        # only match the same plan instance, never an unverified replacement.
        fallback = base + (id(plan), attrs.get("plan_revision"),
                           attrs.get("solve_started_at"), attrs.get("valid_until"))
        def stamp(value):
            if not isinstance(value, str):
                return None
            try:
                dt = parse_datetime(value)
                return dt.timestamp() if dt is not None and dt.tzinfo else None
            except (TypeError, ValueError, OverflowError, OSError):
                return None
        until = stamp(attrs.get("valid_until"))
        slots = attrs.get("slots")
        if until is None or not isinstance(slots, (list, tuple)):
            return fallback
        end = attrs.get("valid_until")
        rows = [s for s in slots if isinstance(s, Mapping) and s.get("end") == end]
        if len(rows) != 1 or stamp(rows[0].get("start")) != until - 900:
            return fallback
        row = rows[0]
        economic = row.get("lookahead") is True
        watts = row.get("power_w")
        context = base + (attrs.get("session_id"), attrs.get("installation_profile"),
                       attrs.get("price_source"), economic, watts,
                       None if economic else row.get("band"),
                       row.get("solar_charge_soc_limit") if watts == 0 else None,
                       row.get("solver_min_soc_pct"), row.get("peak_min_soc_pct"))
        if mode[0] == "Verkopen":
            # A changed reserve is significant even at identical plan watts.
            offer = row.get("sale")
            keys = ("floor_pct", "house_reserve_pct", "ac_wh_per_pct")
            terms = tuple(offer.get(k) for k in keys) if isinstance(offer, Mapping) else None
            return context + ((end, terms),)
        return context

    def _duration(self) -> int:
        wall = time()
        # Plan validity is checked by the sole HA writer before every refresh.
        # A calendar boundary must not interrupt an otherwise healthy request.
        # Both clocks bound the original grant; timers can never renew it.
        age = wall - self._issued_wall
        if not 0 <= age < LEASE_SECONDS:
            return 0
        remaining = min(self._expires - monotonic(), LEASE_SECONDS - age)
        if self._operation_end is not None:
            remaining = min(remaining, self._operation_end - wall)
        return floor(remaining - WRITE_TIMEOUT)

    @property
    def charging_wake_pending_id(self):
        return self._wake.job if self._wake and not self._wake.released else None

    @property
    def charging_wake_id(self):
        w = self._wake
        return w.job if w and w.released and w.ack is None else None

    @property
    def charging_wake_since(self):
        return self._wake.since if self._wake else None

    @property
    def charging_wake_ack_id(self):
        return self._wake.job if self._wake and self._wake.ack is not None else None

    @property
    def charging_wake_ack_since(self):
        return self._wake.ack if self._wake else None

    def _cancel_wake(self):
        if self._wake and self._wake.job:
            self.charging_wake_failed_id = self._wake.job
        self._wake = None

    def _check_wake(self):
        """Bind a pending charge to its original selector, job, session and deadline."""
        w = self._wake
        if w and w.ack is None:
            if w.job:
                require(w.context == self._request_context(), "wake revoked")
            require(w.since <= monotonic() < w.deadline, "wake expired")

    def _peak_persists(self, sample):
        """Only locked observations of the same live zero can justify a release."""
        end, forecast, p1, ac = sample
        key = (self._grant_context, end, forecast, self.device.modbus_unit.last_seen[0])
        now = monotonic()
        old = self._idle_peak
        if (old is None or old[0] != key or not 0 <= now - old[4] <= 2.5
                or not 0 <= p1 - old[5] <= 2.5 or not 0 <= ac - old[6] <= 2.5):
            self._idle_peak = (key, now, p1, ac, now, p1, ac)
            return False
        if p1 == old[5] or ac == old[6]:
            return False
        self._idle_peak = (*old[:4], now, p1, ac)
        return min(now - old[1], p1 - old[2], ac - old[3]) >= 2.5

    async def async_online_observed(self):
        """Give the existing HA regulator one fresh evaluation on return to online.

        Called after coordinator publication. Never queue watts, take ownership
        here, send another STOP or extend the wake deadline. If HA is already
        evaluating or the intent is no longer current, leave the regular tick
        in charge. A skipped edge cannot turn into a delayed retry.
        """
        wake = self._wake
        if (not wake or not wake.released or wake.ack is not None or wake.online_seen
                or type(self.device.inverter.work_mode) is not int or self.device.inverter.work_mode != 1):
            return
        wake.online_seen = True
        bus = self.device.modbus_unit
        now = monotonic()
        captured = self.readings.data.captured_s.get("inverter")
        if (self.busy or not self._started or self._stopping or self.hass.is_stopping
                or self._release_pending or self.mode != MODE_AUTO or self.setpoint
                or self.device.dispatch_command is not None or bus.pending is not None
                or bus.owned is not None or bus._closed or bus.controller is not self
                or not self.readings.last_update_success or self.readings.data.failed
                or not self.readings.firmware.verified or self.readings.firmware.checking
                or type(captured) not in (int, float)
                or not wake.since < captured <= now < wake.deadline or now-captured > 2.5
                or wake.context != self._request_context()):
            return
        for entity, expected in (
            ("input_boolean.vp_control_enabled", "on"), ("input_boolean.vp_control_paused", "off"),
            ("input_boolean.vp_calibration_hold", "off"), ("input_boolean.vp_remote_owned", "on"),
            ("sensor.vp_p1_status", "ok"), ("automation.vp_control_watchdog", "on"),
            ("automation.vp_regulate", "on"), ("script.vp_apply_control", "off"),
        ):
            item = self.hass.states.get(entity)
            if (not item or item.state != expected or item.attributes.get("restored")
                    or (entity == "automation.vp_regulate" and item.attributes.get("current", 0) != 0)):
                return
        # Same queued automation as the normal tick. Its conditions, the
        # script's checks and both driver permits still run on current data.
        await self.hass.services.async_call(
            "automation", "trigger", {"entity_id": "automation.vp_regulate", "skip_condition": False},
            blocking=False)
        bus.dispatch_trace.counters["wake_online_requests"] += 1

    def _keep_zero(self, decision, requested, started, epoch):
        """Discard the request. Keep only the remaining time of the live ACK."""
        self._check_ready(epoch)
        bus = self.device.modbus_unit
        bus.check_wake_zero(self)
        self._wake = None
        self.setpoint = 0
        self._grant_context = None
        self._expires = min(self._expires, bus.last_seen[0] +
                            bus.last_ack_command.duration + WRITE_TIMEOUT + 1)
        self._record_event("wake", "wake", "wake_check", str(decision), requested, started)

    async def _await_online(self, requested, started, epoch):
        """A verified end of a zero hold is not an ACK of the requested power.

        Let the existing writer recalculate from fresh readings. Never replay
        this command, run a retry timer, or stop a second time while waiting.
        """
        from .limits import permit
        bus = self.device.modbus_unit
        require(self.mode == "on" and requested and self._holding_owned is None
                and self._grant_context == self._request_context(), "wake revoked")
        if self._wake is not None:
            self._check_wake()
            require(self._wake.released and self._wake.ack is None
                    and self._wake.context == self._grant_context
                    and self.device.dispatch_command is None
                    and bus.pending is bus.owned is None, "wake revoked")
            kind = "waiting"
        else:
            wake = _Wake(self._grant_context, started)
            if wake.job:
                # Solar-only demand can start late. Require uninterrupted,
                # acknowledged holds from this exact job in that case.
                continuous = (self._charge_hold and self._charge_hold[0] == wake.context
                              and self._charge_hold[1] is bus.last_seen)
                require(wake.job != self.charging_wake_failed_id and
                        (0 <= time() - wake.context[3][2][2] <= 15 or continuous), "wake revoked")
            bus.check_wake_zero(self)
            self._wake = wake
            try:
                await self._release(for_wake=True)
            except KeepZero as decision:
                self._keep_zero(decision, requested, started, epoch)
                return
            self._check_ready(epoch)
            require(self._wake is wake and wake.context == self._request_context()
                    and self.device.dispatch_command is None and bus.owned is bus.pending is None,
                    "wake release unconfirmed")
            # Check alarms and inputs again after the release and its readbacks.
            # If online already, still discard the original request.
            wake.released = True
            try:
                bus.dispatch_trace.check(self, "wake_readback", requested)
                permit(self, requested)
            except WakeRequired:
                pass
            kind = "released"
        self._clear(keep_wake=True)
        self._record_event("wake", "wake", "release", kind, requested, started)

    async def _release(self, *, for_wake=False) -> None:
        """Only release an owned or in-flight command, never an unknown one."""
        # For a planned handoff the controller lock remains held and the bus
        # must revalidate the demand under its lock before writing STOP.
        handoff = self.zero_handoff
        # A wake rechecks the same live zero under the bus lock. Dropping
        # its proof here would reject a valid incoming 600 s command.
        if not for_wake or (handoff is not None and handoff.outgoing):
            self.zero_handoff = None
        self._release_pending = not for_wake
        bus=self.device.modbus_unit
        if bus.owned is None and bus.pending is None and self.device.dispatch_command is None:
            self.zero_handoff = None
            self._release_pending=False
            return
        keep_zero = False
        try:
            async with asyncio.timeout(WRITE_TIMEOUT * 2):
                await self.device.async_stop_dispatch()
                active = await self.device.modbus_unit.read_holding_registers(
                    DISPATCH_ADDRESS, 1
                )
            if list(active) != [0]:
                raise HomeAssistantError("VitaPower has not confirmed release")
        except KeepZero:
            # No write. _keep_zero checks identity and the original deadline
            # again. Do not refresh the hold or replay the power request.
            keep_zero = True
            raise
        except (ModbusError, TimeoutError) as err:
            raise HomeAssistantError("VitaPower release could not be verified") from err
        finally:
            if not keep_zero:
                self.zero_handoff = None
        self._release_pending = False
        if handoff is not None:
            status = self.entry.runtime_data.get("zero_restart_status")
            if for_wake and status and status.get("stage") == "observed":
                # A verified wake release is not an ACK of nonzero power.
                status.update(stage="wake_released", released=time())
            from .zero_restart import forget
            await forget(self, handoff)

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
        if type(setpoint) is not int or not -3680 <= setpoint <= MAX_CHARGE_W:
            raise HomeAssistantError("VitaPower: setpoint outside local limits")
        epoch = self._epoch
        context = self._request_context() if setpoint else None
        issued = time()
        # A timed operation may narrow, never extend, a single short lease.
        # Capture both clocks before any wait for the controller or the bus.
        intent = context[3][2] if context else None
        deadline = intent[3] if intent and intent[0] is True else None
        if deadline is not None and (type(deadline) not in (int, float) or not 0 < deadline < 1e15):
            raise HomeAssistantError("VitaPower: invalid operation deadline")
        if deadline is not None and intent[4] == "sell":
            # The next quarter must independently reauthorize net export.
            deadline = min(deadline, (issued // 900 + 1) * 900)
        elif context and context[0][0] == "Verkopen":
            deadline = (issued // 900 + 1) * 900
        expires = monotonic() + (min(LEASE_SECONDS, deadline - issued) if deadline else LEASE_SECONDS)
        waiting = monotonic()
        async with self._lock:
            entered = monotonic()
            self._check_ready(epoch)
            if not setpoint and self.zero_handoff and self.zero_handoff.preparing():
                # Do not let a queued five-second refresh shorten the hold
                # between its verified echo and the planned Core shutdown.
                return
            w = self._wake
            if w and (w.ack is not None or not w.job) and w.context != self._request_context():
                self._wake = None
            if intent and intent[0] is True and intent[1] == self.charging_wake_failed_id and setpoint:
                raise HomeAssistantError("VitaPower: wake revoked")
            self._idle_followup = None
            if setpoint and (context[3][1] is None or context[3] != self._request_context()[3]):
                # A missing or changed profile invalidates the existing grant too.
                self._clear()
                await self._release()
                raise HomeAssistantError("VitaPower: installation profile unavailable or changed")
            self._expires = expires
            self._operation_end = deadline
            self._issued_wall = issued
            self._grant_context = context
            self.setpoint = setpoint
            if self.mode != MODE_AUTO:
                await self._dispatch(renewing=True, timing=("number", waiting, entered))
            self._notify()

    async def async_set_mode(self, mode: str) -> None:
        if mode not in CONTROL_MODES:
            raise HomeAssistantError("VitaPower: unsupported mode")
        if mode == MODE_AUTO:
            if (self.zero_handoff and self.hass.is_stopping
                    and self.zero_handoff.preparing() and (self.mode == MODE_ON or self._stopping)
                    and self.zero_handoff.matches(self, self.device.dispatch_command)):
                return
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
        waiting = monotonic()
        async with self._lock:
            entered = monotonic()
            self._check_ready(epoch)
            # The HA script can see the transition to auto between number
            # and select in one pass. Consume that select once, without
            # re-arming a cleared grant or reporting an active command.
            observed, self._idle_followup = self._idle_followup, None
            if (observed is not None and 0 <= monotonic() - observed < 5
                    and mode == "on" and self.mode == MODE_AUTO and self.setpoint == 0
                    and not self._expires and self.device.dispatch_command is None
                    and self.device.modbus_unit.owned is None
                    and self.device.modbus_unit.pending is None):
                return
            self.mode = mode
            await self._dispatch(timing=("select", waiting, entered))
            self._notify()

    async def _submit(self, command: DispatchCommand) -> None:
        """Keep the vendor cache consistent with the actual, verified duration."""
        await self.device.async_dispatch(command)
        # The vendor API caches the input immediately after submit returns.
        # There is no intervening await between a matching ACK and this update.
        self.device.dispatch_command = self.device.modbus_unit.last_ack_command
        if self.zero_handoff is not None:
            handoff, self.zero_handoff = self.zero_handoff, None
            self.entry.runtime_data["zero_restart_status"].update(
                stage="resumed", resumed=time(), first_w=-command.power,
                first_duration_s=self.device.dispatch_command.duration)
            if handoff.outgoing:
                from .zero_restart import forget
                await forget(self, handoff)

    def _check_io_time(self) -> float:
        """Also enforce the deadline when synchronous work delays cancellation."""
        timer = self._write_timer
        now = asyncio.get_running_loop().time()
        if timer is None or timer.expired() or now >= timer.when():
            raise TimeoutError
        return now

    def _defer_sleeping_zero(self, refresh):
        """Skip the write only for the same, healthy, automatic sleeping zero."""
        now = self._check_io_time()
        if (self._write_timer.when() - now >= ACK_WINDOW + ZERO_WRITE_MARGIN
                or self.zero_handoff is not None or self._operation_end is not None
                or self._wake is not None or self._idle_peak is not None
                or not refresh.first_idle or refresh.deferred_w or self.setpoint
                or refresh.selector[0] != "Automatisch" or refresh.charge_context
                or self.device.inverter.ac_power != 0 or getattr(self.device.battery, "dc_power", None) != 0
                or not 1 <= refresh.previous.duration <= 21
                or refresh.previous.soc_raw != refresh.command.soc_raw
                or refresh.seen[0] + refresh.previous.duration - monotonic() < ZERO_HOLD_RESERVE):
            return False
        ctx = self._request_context()
        return (ctx == refresh.sleeping_context and len(ctx) == 13 and ctx[3][0][0] == "Vooruit plannen"
                and ctx[3][2] is not None and ctx[3][2][0] is False
                and ctx[7] is True and ctx[8] == 0)

    def _quiet_online(self):
        # Consumption of the inverter itself can be visible as a few W.
        inverter = self.device.inverter
        dc = getattr(self.device.battery, "dc_power", None)
        return (inverter.work_mode == 1 and type(dc) in (int, float) and abs(dc) <= 45
                and type(inverter.ac_power) in (int, float) and abs(inverter.ac_power) <= 45)

    def _defer_online_zero(self, refresh):
        """One optional renewal, before any write. Neither deadline moves."""
        now = self._check_io_time()
        old = self._last_online_zero
        # A fresh 21 s zero does not need to occupy the bus in the final
        # 750 ms of the fast AC interval. The original 3 s limit stands.
        sample = self.readings.data.captured_s.get("inverter")
        ac_due = (type(sample) in (int, float) and 2.25 <= monotonic() - sample < 3)
        ctx = refresh.online_context
        if (ctx is None or not old or old[0] is not refresh.seen or old[1] != ctx
                or self._request_context() != ctx or not self._quiet_online()
                or (self._write_timer.when() - now >= 2.25 and not ac_due)
                or self.zero_handoff is not None or self._operation_end is not None
                or self._wake is not None or self._idle_peak is not None or self.setpoint
                or refresh.first_idle or refresh.deferred_w or refresh.charge_context
                or refresh.selector[0] != "Automatisch" or not 1 <= refresh.previous.duration <= 21
                or refresh.previous.soc_raw != refresh.command.soc_raw
                or refresh.seen[0] + refresh.previous.duration - monotonic() < ZERO_HOLD_RESERVE):
            return False
        return (len(ctx) == 13 and ctx[3][0][0] == "Vooruit plannen" and ctx[3][2] is not None
                and ctx[3][2][0] is False and ctx[7] is True and ctx[8] == 0)

    def _begin_confirmation(self, duration: int) -> float:
        """Only after a completed write, protect its one in-flight readback."""
        now = self._check_io_time()
        timer = self._write_timer
        write_by = timer.when()
        # Don't start a second clock for short-lived grants. Their hardware
        # deadline could already be too close. Neither lease clock is moved.
        if duration > WRITE_TIMEOUT + ACK_WINDOW and write_by - now < ACK_WINDOW:
            timer.reschedule(now + ACK_WINDOW)
        return write_by

    def _record_event(self, event, stage, substage, kind, watts, started):
        row = {
            "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "event": event, "stage": stage, "substage": substage,
            "kind": kind, "requested_w": watts,
            "elapsed_ms": round((monotonic() - started) * 1000, 1),
        }
        self.recent_dispatch_events.append(row)
        self.device.modbus_unit.dispatch_trace.decision(row)
        return row

    async def _dispatch(self, *, renewing=False, timing=None) -> None:
        """Only a live, validated HA grant may cross the common bus lock."""
        epoch = self._epoch
        started = monotonic()
        requested = 0 if self.mode == MODE_OFF else self.setpoint
        if requested >= 0:
            self._idle_peak = None
        bus = self.device.modbus_unit
        stage = "identity"
        substage = "identity_wait"
        # Only the holder of the controller lock can set these observer clocks.
        self._trace_request = timing
        try:
            # One deadline through the completed write, including all waits.
            # Only the subsequent read can reserve its own completion window.
            async with asyncio.timeout(WRITE_TIMEOUT) as timer:
                self._write_timer = timer
                if self.readings.firmware.checking:
                    self.identity_waits += 1
                    self._identity_wait = asyncio.Event()
                    try:
                        await self._identity_wait.wait()
                    finally:
                        self._identity_wait = None
                stage = "validation"
                substage = "grant"
                self._check_ready(epoch)
                duration=min(21,self._duration())
                power=0 if self.mode==MODE_OFF else self.setpoint
                if duration<1:
                    raise HomeAssistantError('VitaPower: grant expired')
                from .limits import permit, CeasePower, ChargeHandover, NomLimit, SaleHandover
                try:
                    substage = "first_permit"
                    first_idle = False
                    deferred_w = 0
                    try:
                        bus.dispatch_trace.check(self, "first_permit", power)
                        target = permit(self,power)
                    except WakeRequired as demand:
                        if not (demand.defer and renewing and self._wake is None
                                and self.mode == "on" and self._holding_owned is None):
                            raise
                        # Only a fresh number action can reaffirm an existing
                        # zero. Recheck the original demand under the bus lock.
                        bus.check_wake_zero(self)
                        self._idle_peak = None
                        deferred_w = power
                        self.setpoint = power = 0
                        first_idle = True
                        target = None
                    except IdleTransition:
                        # Only a fresh number action may renew an existing zero.
                        # With no owned ACK keep the inactive/select handling below.
                        if not renewing or requested or bus._idle_ack(self) is None:
                            raise
                        first_idle = True
                        target = None
                    handover = isinstance(target, (ChargeHandover, SaleHandover))
                    nom_limited = isinstance(target, NomLimit)
                    if nom_limited:
                        if not target.narrows(power):
                            raise CeasePower("nom")
                        self.setpoint = power = target.watts
                        target = target.target
                    elif handover:
                        if not (0 < target.watts <= power if isinstance(target, ChargeHandover)
                                else power <= target.watts < 0):
                            raise CeasePower("plan")
                        self.setpoint = power = target.watts
                        target = target.target
                    substage = "build_command"
                    if target is None:
                        if power > 0:
                            target = floor(self.device.settings.charge_cutoff_soc*2.5)/2.5
                        elif power < 0:
                            target = ceil(max(10,self.device.settings.discharge_cutoff_soc)*2.5)/2.5
                        else:
                            target = self.device.battery.soc
                    command=DispatchCommand(power=-power,target_soc=target,duration=duration)
                    stage = "submission"
                    # A second replan during the pre-read can restore the old
                    # watts. Still require the same live transfer at the lock.
                    self._charge_owned = bus.owned if handover and power > 0 else None
                    self._sale_owned = (bus.owned, target) if handover and power < 0 else None
                    refresh = None
                    if (renewing and power == 0 and (not requested or deferred_w) and self.mode == "on"
                            and bus.last_ack_command is not None and bus.last_ack_power == 0
                            and bus.last_seen is not None):
                        # Pin the prior ACK even when only the second check sees sleep.
                        mode = self.hass.states.get("input_select.vp_mode")
                        if mode and mode.state in ("Stand-by", "Automatisch", "Laden"):
                            refresh = _IdleRefresh(command, bus.last_ack_command, bus.last_seen,
                                                   (mode.state, mode.last_changed), first_idle,
                                                   deferred_w=deferred_w)
                            if (first_idle and not deferred_w and mode.state == "Automatisch"
                                    and self.device.inverter.work_mode == 0
                                    and self.device.inverter.ac_power == 0
                                    and getattr(self.device.battery, "dc_power", None) == 0):
                                refresh.sleeping_context = self._request_context()
                            if not first_idle and mode.state == "Automatisch" and self._quiet_online():
                                refresh.online_context = self._request_context()
                            if mode.state == "Laden":
                                context = self._request_context()
                                intent = context[3][2]
                                if (intent and intent[0] is True and intent[4] == "charge"
                                        and type(intent[2]) in (float, int)):
                                    refresh.charge_context = context
                    if first_idle and refresh is None:
                        raise IdleTransition("VitaPower: idle transition")
                    self._idle_refresh = refresh
                    try:
                        await self._submit(command)
                    except DeferSleepingZero:
                        self._check_ready(epoch)
                        self._check_io_time()
                        bus.check_wake_zero(self)
                        require(refresh is not None and refresh.previous is bus.last_ack_command
                                and refresh.seen is bus.last_seen and requested == 0
                                and self.zero_handoff is None, "missing zero proof")
                        # The old hardware clock is the upper bound. A new HA
                        # request, never a timer, must authorize a later write.
                        self._expires = min(self._expires, refresh.seen[0] + refresh.previous.duration)
                        event = self._record_event("idle_zero", stage, "pre_read",
                                                   "deferred_zero", 0, started)
                        self._last_online_zero = None
                        event.update(work_mode=self.device.inverter.work_mode, write_attempted=False)
                        return
                    except KeepZero as decision:
                        require(bool(deferred_w), "request superseded")
                        self._keep_zero(decision, requested, started, epoch)
                        return
                    finally:
                        self._idle_refresh = None
                        self._charge_owned = None
                        self._sale_owned = None
                    self._last_online_zero = None
                    if (refresh and refresh.online_context and epoch == self._epoch
                            and self._quiet_online() and bus.last_ack_power == 0
                            and refresh.online_context == self._request_context()):
                        self._last_online_zero = (bus.last_seen, refresh.online_context)
                    previous_hold, self._charge_hold = self._charge_hold, None
                    if (refresh and refresh.charge_context and refresh.continuous_zero
                            and epoch == self._epoch and refresh.charge_context == self._request_context()):
                        context = refresh.charge_context
                        if (0 <= time() - context[3][2][2] <= 15
                                or (previous_hold and previous_hold[0] == context and previous_hold[1] is refresh.seen)):
                            self._charge_hold = (context, bus.last_seen)
                    if self._wake and self._wake.ack is None:
                        self._check_wake()
                        if power:
                            require(self._wake.context == self._grant_context, "wake revoked")
                            self._wake.ack = monotonic()
                            self._record_event("wake", stage, "readback", "ack", power, started)
                            if self._wake.job is None:
                                # Automatic demand has no panel waiting for an
                                # ACK. Its next peak needs an independent run.
                                self._wake = None
                        else:
                            self._cancel_wake()
                    if refresh is not None and refresh.renewed_mode is not None:
                        origin = "first_permit" if first_idle else "second_permit"
                        event = self._record_event("idle_zero", stage, origin, "renewed", 0, started)
                        event.update(work_mode=refresh.renewed_mode, write_attempted=True,
                                     duration_s=bus.last_ack_command.duration)
                        if deferred_w:
                            event["deferred_w"] = deferred_w
                    grant = self._grant_context
                    self._sale_ack = (grant[:8] if epoch == self._epoch and power < 0 and grant
                                      and len(grant) == 14 and grant[0][0] == "Verkopen" else None)
                    if handover or bus.last_ack_handover or nom_limited or bus.last_ack_nom_limited:
                        # Shutdown or a concurrent release can revoke this
                        # request while the hardware write is in flight.
                        if epoch == self._epoch:
                            self.setpoint = bus.last_ack_power
                        nom = nom_limited or bus.last_ack_nom_limited
                        event = self._record_event(
                            "nom_limit" if nom else "charge_handover" if power > 0 else "sale_handover",
                            stage, "first_permit" if handover or nom_limited else "second_permit",
                            "nom" if nom else "plan", requested, started)
                        event["confirmed_w"] = bus.last_ack_power
                except WakeRequired as demand:
                    if demand.peak == ():
                        # A new rise under the lock starts a fresh series.
                        self._idle_peak = None
                    stage, substage = "wake", "release"
                    await self._await_online(requested, started, epoch)
                except WakeObservation as observation:
                    # The regulator may ask for zero while our prior STOP is
                    # still waking the inverter. Keep only the original clock
                    # and context, never a grant or a queued power request.
                    stage, substage = "wake", "observe"
                    require(not requested and self._wake is not None, "wake revoked")
                    if not observation.verified_inactive:
                        await bus.observe_idle_zero(wake=self._wake)
                    self._check_ready(epoch)
                    self._clear(keep_wake=True)
                    if renewing:
                        self._idle_followup = monotonic()
                    event = self._record_event("wake", stage, substage, "waiting", 0, started)
                    event.update(work_mode=self.device.inverter.work_mode, write_attempted=False,
                                 measured_ac_w=self.device.inverter.ac_power)
                except IdleTransition:
                    # Either permit can see the transition. A safety stop or
                    # a requested transfer must never become a quiet refresh.
                    if requested or self.mode != "on" or self.setpoint or self._holding_owned is not None:
                        raise
                    origin = bus.submit_step if stage == "submission" else substage
                    stage, substage = "idle_check", "readback"
                    expires = await bus.observe_idle_zero()
                    if expires is None:
                        self._clear()
                        if renewing:
                            self._idle_followup = monotonic()
                    else:
                        # _duration reserves WRITE_TIMEOUT for a real write.
                        # The watchdog still checks expiry if HA stops asking.
                        self._expires = min(self._expires, expires + WRITE_TIMEOUT + 1)
                    event = self._record_event("idle_zero", stage, origin,
                                               "inactive" if expires is None else "waiting",
                                               requested, started)
                    event.update(work_mode=self.device.inverter.work_mode, write_attempted=False)
                except CeasePower as end:
                    # Only neutralise OUR active transfer. EV priority and NOM may
                    # also keep an owned zero neutral instead of releasing
                    # it to self-consumption. Both permits and the exact
                    # ownership pre-read still apply. Never retry power.
                    reason=str(end)
                    if (reason not in self.zero_transitions or self.mode!='on' or
                            not power or bus.owned is None or bus.pending is not None or
                            bus.last_ack_power is None or (bus.last_ack_power == 0 and reason not in ("ev", "nom")) or
                            self.device.dispatch_command is None):
                        raise
                    trigger_stage = stage
                    trigger_step = bus.submit_step if stage == "submission" else substage
                    stage="zero_check"
                    substage="grant"
                    self._check_ready(epoch)
                    self._holding_owned=bus.owned
                    self.setpoint=0
                    self._grant_context=None
                    try:
                        substage="first_permit"
                        bus.dispatch_trace.check(self, "zero_check", 0)
                        permit(self,0)
                        substage="build_command"
                        zero=DispatchCommand(power=0,target_soc=self.device.battery.soc,
                                             duration=min(duration,self._duration()))
                        stage="zero_submit"
                        await self._submit(zero)
                        self._sale_ack = None
                        self.zero_transitions[reason]+=1
                        self._record_event("zero_confirmed", trigger_stage, trigger_step,
                                           reason, requested, started)
                    finally:
                        self._holding_owned=None
        except BaseException as err:
            self.dispatch_failures += 1
            self.last_failure_stage = stage
            if stage in ("submission", "zero_submit"):
                substage = bus.submit_step
            self.last_failure_substage = substage
            self.last_failure_kind = _failure_kind(err)
            row = self._record_event("failure", stage, substage, self.last_failure_kind,
                                     requested, started)
            if isinstance(err, ChargeRestriction):
                row.update(charge_limiter=err.limiter, charge_limit_w=err.limits_w[err.limiter],
                           charge_limits_w=err.limits_w.copy())
            needs_release = (bus.owned is not None or bus.pending is not None
                             or self.device.dispatch_command is not None)
            row["release"] = "pending" if needs_release else "not_required"
            self._release_pending=True
            self._clear()
            if isinstance(err,Exception):
                try:
                    await self._release()
                    if needs_release:
                        row["release"] = "confirmed"
                except (HomeAssistantError, ModbusError, TimeoutError):
                    _LOGGER.warning('VitaPower: release still pending')
                raise HomeAssistantError('VitaPower: dispatch refused or unconfirmed') from err
            raise
        finally:
            self._write_timer = None
            self._trace_request = None
            self._holding_owned = None
            self._nom_return_at = None

    async def _watchdog(self, now: datetime) -> None:
        """Release only. A timer can never generate or extend a power request."""
        async with self._lock:
            if self._stopping and not self._release_pending:
                return
            if self._wake and self._wake.ack is None and not self._wake.since <= monotonic() < self._wake.deadline:
                # Invalidate a number action already queued for select, too.
                self._clear()
            if (self.zero_handoff and self.zero_handoff.matches(self, self.device.dispatch_command)
                    and not self._release_pending and self.mode == MODE_ON and self.setpoint == 0
                    and (self.zero_handoff.preparing() or not self.zero_handoff.outgoing)):
                # The hardware timer is already running. A watchdog never
                # sends a renewal. A manual release remains available.
                return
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
            if self.zero_handoff is not None:
                async with self._lock:
                    if (self.zero_handoff and self.zero_handoff.preparing()
                            and self.zero_handoff.matches(self, self.device.dispatch_command)
                            and not self._release_pending and self.mode == MODE_ON and self.setpoint == 0
                            and self.device.modbus_unit.pending is None):
                        self._stopping = True
                        self._clear()
                        return
            if (getattr(self.entry, "runtime_data", None) or {}).get("restart_armed_until") and not self._stopping:
                from .restart import try_bridge
                async with self._lock:
                    if not self._stopping and await try_bridge(self):
                        self._stopping = True
                        self._release_pending = False
                        self._clear()
                        return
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
