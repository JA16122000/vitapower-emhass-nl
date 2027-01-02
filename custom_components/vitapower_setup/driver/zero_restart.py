"""One deliberate 600-second hold of an already sleeping, owned zero.

Only the live controller may prepare a handoff. The next boot can observe the
same command once. No facility for restoring a power request or manual intent.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from math import isfinite
from time import monotonic, time

from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN
from .limits import IdleTransition, permit, require, state, timestamp
from .restart import _identity
from .vendor.protocol.dispatch import DISPATCH_ADDRESS, DispatchCommand

SECONDS = 600
WINDOW = 30
SERVICE = "prepare_zero_restart"


def _store(hass, entry):
    from homeassistant.helpers.storage import Store
    return Store(hass, 1, f"{DOMAIN}.sleeping_zero.{entry.entry_id}", private=True)


def _identity_for(entry):
    data = entry.data
    profile = entry.runtime_data.get("confirmed_profile")
    require(profile and profile == entry.runtime_data["hardware"]["installation_profile"]
            and not data.get("profile_change_pending") and not data.get("release_update_pending")
            and data.get("installation_mode") == "guided" and not data.get("read_only")
            and data["driver"].get("read_only") is False, "profile")
    return [*_identity(entry), profile]


def _zero(device):
    inv, bat = device.inverter, device.battery
    return all(type(x) in (float, int) and x == 0 for x in
               (inv.work_mode, inv.ac_power, bat.dc_power, bat.warning, bat.fault,
                inv.fault, device.system.fault))


@dataclass(frozen=True)
class Handoff:
    command: DispatchCommand
    issued: float
    tick: float
    outgoing: bool
    rest: tuple | None = None

    def valid(self):
        elapsed, ticks = time() - self.issued, monotonic() - self.tick
        return (0 <= elapsed < SECONDS and 0 <= ticks < SECONDS
                and abs(elapsed - ticks) < 2)

    def matches(self, ctrl, ack):
        return (self.valid() and ack is self.command and ack.power == 0
                and ack is ctrl.device.modbus_unit.last_ack_command
                and ctrl.device.modbus_unit.owned == tuple(ack.registers()[:9]))

    def preparing(self):
        return self.outgoing and self.valid() and monotonic() - self.tick < WINDOW


def _check(ctrl, epoch, context, previous):
    h, dev = ctrl.hass, ctrl.device
    bus = dev.modbus_unit
    require(h.is_running and not h.is_stopping and not ctrl._stopping
            and not ctrl._release_pending and ctrl._epoch == epoch
            and ctrl._request_context() == context and ctrl.zero_handoff is None
            and ctrl._wake is None and ctrl._holding_owned is None and ctrl._idle_peak is None
            and ctrl.mode == "on" and ctrl.setpoint == 0 and not ctrl._operation_end
            and not ctrl.readings.firmware.checking and _zero(dev)
            and not bus._closed and bus.controller is ctrl and bus.pending is None
            and bus.last_ack_command is previous and previous is not None
            and 1 <= previous.duration <= 21 and bus.last_ack_power == 0
            and bus.last_seen is not None and 0 <= monotonic() - bus.last_seen[0] < previous.duration - 3
            and state(h, "input_select.vp_mode").state == "Automatisch"
            and state(h, "sensor.vp_control_advice").state in ("0", "0.0")
            and state(h, "sensor.vp_p1_status").state == "ok", "not idle")
    bus.check_wake_zero(ctrl)
    panel = ctrl.entry.runtime_data.get("restart_panel")
    require(panel is not None and not panel.closed and not panel.job, "manual operation")
    try:
        permit(ctrl, 0)
    except IdleTransition:
        pass
    else:
        raise HomeAssistantError("VitaPower is niet in rust")
    plan = state(h, "sensor.vp_plan").attributes
    end = timestamp(plan["valid_until"])
    rows = [r for r in plan["slots"] if timestamp(r["end"]) == end]
    require(end - time() > SECONDS + WINDOW and len(rows) == 1
            and rows[0].get("power_w") == 0 and rows[0].get("lookahead") is True,
            "no full idle window")
    return _identity_for(ctrl.entry)


def _reference(plan):
    """Immutable context only. No watts, setpoint or restorable authorisation."""
    revision = plan.get("plan_revision")
    if (isinstance(revision, str) and len(revision) == 16
            and all(c in "0123456789abcdef" for c in revision)):
        return revision, timestamp(plan["valid_until"]), plan["price_source"]
    return None


def sleeping_reference(ctrl):
    """Optional hint for a fresh solve. Never send a command or extend ownership."""
    if (ctrl is None or ctrl._stopping or ctrl._release_pending or ctrl._wake is not None
            or ctrl.mode != "on" or ctrl.setpoint != 0 or ctrl._operation_end
            or ctrl._holding_owned is not None or ctrl._idle_peak is not None
            or not _zero(ctrl.device) or ctrl.readings.firmware.checking):
        return None
    bus = ctrl.device.modbus_unit
    if bus._closed or bus.controller is not ctrl:
        return None
    bus.check_wake_zero(ctrl)
    now = time()
    profile = _identity_for(ctrl.entry)[-1]
    hold = ctrl.zero_handoff
    if hold is not None:
        if hold.outgoing or not hold.matches(ctrl, bus.last_ack_command) or not hold.rest:
            return None
        revision, end, source = hold.rest
        until = hold.issued + SECONDS
    else:
        plan = state(ctrl.hass, "sensor.vp_plan").attributes
        row = plan["slots"][0]
        ref = _reference(plan)
        if (not ref or plan.get("valid") is not True or plan.get("installation_profile") != profile
                or plan.get("session_id") != state(ctrl.hass, "input_text.vp_plan_session").state
                or row.get("lookahead") is not True or row.get("power_w") != 0
                or "sale" in row or timestamp(row["end"]) != ref[1]):
            return None
        revision, end, source = ref
        until = now + bus.last_ack_command.duration - (monotonic() - bus.last_seen[0])
    if not end - 900 <= now < min(until, end):
        return None
    return dict(revision=revision, end=end, profile=profile, source=source, seen=now,
                until=min(until, end), origin="restart" if hold else "regular")


def _install(ctrl, handoff):
    bus = ctrl.device.modbus_unit
    command = handoff.command
    bus.owned = tuple(command.registers()[:9])
    bus.pending = None
    bus.last_ack_command = ctrl.device.dispatch_command = command
    bus.last_ack_power = 0
    bus.house_grant = None
    ctrl.zero_handoff = handoff
    bus.publish(bus.owned)
    # A read on the next boot does not restart the inverter's timer.
    bus.last_seen = (handoff.tick, bus.last_seen[1])
    ctrl.entry.runtime_data["zero_restart_status"] = {
        "stage": "prepared" if handoff.outgoing else "observed",
        "issued": handoff.issued, "confirmed": time(), "duration_s": SECONDS,
        "work_mode": "waiting", "ac_w": 0, "dc_w": 0,
    }


async def prepare(ctrl):
    """Return successfully only after an exact echo AND durable confirmation."""
    async with asyncio.timeout(4), ctrl._lock:
        bus = ctrl.device.modbus_unit
        epoch, context, previous = ctrl._epoch, ctrl._request_context(), bus.last_ack_command
        identity = _check(ctrl, epoch, context, previous)
        store = _store(ctrl.hass, ctrl.entry)
        command = replace(previous, duration=SECONDS)
        words = command.registers()
        async with bus._io:
            current = await bus._readback()
            require(current == bus.owned and _check(ctrl, epoch, context, previous) == identity,
                    "changed zero")
            ref = _reference(state(ctrl.hass, "sensor.vp_plan").attributes)
            hold = Handoff(command, time(), monotonic(), True, ref)
            bus.pending = tuple(words[:9])
            bus.dispatch_writes += 1
            await bus._writer.write_registers(DISPATCH_ADDRESS, list(words))
            reply = await bus._readback()
            require(reply == bus.pending and not bus._closed, "unconfirmed zero")
            _install(ctrl, hold)
            bus.accepted += 1
            try:
                require(_zero(ctrl.device) and ctrl._epoch == epoch and not ctrl._release_pending,
                        "cancelled")
                await store.async_save(dict(identity=identity, issued=hold.issued, words=list(reply), rest=ref))
                confirmed = await bus._readback()
                require(confirmed == reply and hold.preparing() and ctrl._epoch == epoch
                        and not ctrl._release_pending and not bus._closed
                        and _zero(ctrl.device) and ctrl._request_context() == context
                        and _identity_for(ctrl.entry) == identity, "cancelled")
            except BaseException:
                # The confirmed physical zero is still known. Allow the next
                # normal request to shorten it immediately. Never arm on error.
                ctrl.zero_handoff = replace(hold, outgoing=False)
                ctrl.entry.runtime_data["zero_restart_status"]["stage"] = "cancelled"
                await store.async_remove()
                raise
            ctrl._notify()


async def forget(ctrl, handoff):
    """A cancelled restart cannot donate its receipt to a later boot."""
    if handoff is not None and handoff.outgoing:
        try:
            async with asyncio.timeout(1):
                await _store(ctrl.hass, ctrl.entry).async_remove()
        except Exception:
            ctrl.entry.runtime_data["zero_restart_status"]["cleanup_failed"] = True


async def consume(hass, entry, bus, device):
    """One-use private receipt plus live readbacks. No writes on boot."""
    try:
        async with asyncio.timeout(3):
            store = _store(hass, entry)
            proof = await store.async_load()
            if proof is None:
                return None
            await store.async_remove()
            if device.dispatch.active is not True:
                return None
            issued, words = proof["issued"], proof["words"]
            require(proof["identity"] == _identity_for(entry)
                    and type(issued) in (float, int) and isfinite(issued)
                    and 0 <= time() - issued < SECONDS - 5
                    and isinstance(words, list) and len(words) == 9
                    and all(type(w) is int and 0 <= w <= 65535 for w in words)
                    and _zero(device), "invalid zero receipt")
            command = DispatchCommand(power=0, target_soc=round(words[6] * 0.4, 1), duration=SECONDS)
            require(list(command.registers()[:9]) == words and command.runs_on(device.dispatch),
                    "different command")
            ref = proof.get("rest")
            if not (isinstance(ref, (list, tuple)) and len(ref) == 3
                    and isinstance(ref[0], str) and len(ref[0]) == 16
                    and all(c in "0123456789abcdef" for c in ref[0])
                    and type(ref[1]) in (int, float) and ref[1] % 900 == 0
                    and ref[1] - 900 <= issued < ref[1] and isinstance(ref[2], str)):
                ref = None
            hold = Handoff(command, issued, monotonic() - (time() - issued), False,
                           tuple(ref) if ref else None)
            async with bus._io:
                if await bus._readback() == tuple(words) and hold.valid():
                    return hold
    except Exception:
        entry.runtime_data["zero_restart_status"] = {"stage": "unverified"}
    return None


def accept(ctrl, hold, dispatch):
    """The settings read and a second dispatch read separate the two checks."""
    require(not hold.outgoing and hold.valid() and hold.issued + SECONDS - time() > 5
            and _zero(ctrl.device) and tuple(dispatch) == tuple(hold.command.registers()[:9]),
            "changed during startup")
    _install(ctrl, hold)
    ctrl._release_pending = False


def register(hass, entry):
    import voluptuous as vol
    from homeassistant.helpers.service import async_register_admin_service

    controller = entry.runtime_data["driver"].controller

    async def handler(call):
        if call.data["entry_id"] != entry.entry_id or entry.runtime_data["driver"].controller is not controller:
            raise HomeAssistantError("Verkeerde VitaPower-installatie")
        try:
            await prepare(controller)
        except Exception as exc:
            raise HomeAssistantError("Geen bevestigde 0 W-overbrugging. Stel de herstart uit.") from exc

    schema = vol.Schema({vol.Required("entry_id"): str})
    async_register_admin_service(hass, DOMAIN, SERVICE, handler, schema=schema)
    entry.async_on_unload(lambda: hass.services.async_remove(DOMAIN, SERVICE))
