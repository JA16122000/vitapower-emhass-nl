"""One-shot restart handoff. No periodic renewal, no new command on startup.

The current Modbus interface does not identify a writer or enforce local mains
headroom independently. Only the isolated device simulator supplies a guard.
No guard means normal release on shutdown, including standby at zero watts.
An active command without proof is never stopped on boot.
"""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime
import logging
from math import floor, isfinite
from time import monotonic, time
from uuid import uuid4

from .const import DOMAIN
from .vendor.protocol.dispatch import DISPATCH_ADDRESS, STOP_REGISTERS

_LOGGER = logging.getLogger(__name__)
SERVICE = "prepare_restart"
WINDOW = 30
MAX_SECONDS = 300


def register_prepare(hass, entry):
    """Expose the lab service only when independent protection is available."""
    controller = entry.runtime_data["driver"].controller
    guard = controller.device.modbus_unit._writer.restart_guard
    if guard is None:
        return

    import voluptuous as vol
    from homeassistant.exceptions import HomeAssistantError
    from homeassistant.helpers.service import async_register_admin_service

    schema = vol.Schema({
        vol.Required("entry_id"): str,
        vol.Optional("seconds", default=120): vol.All(
            int, vol.Range(min=30, max=MAX_SECONDS)),
    })

    async def prepare(call):
        runtime = entry.runtime_data
        ctrl = runtime["driver"].controller
        if (ctrl is not controller or ctrl.device.modbus_unit._writer.restart_guard is not guard
                or call.data["entry_id"] != entry.entry_id or type(call.data["seconds"]) is not int
                or not hass.is_running or not ctrl._started or ctrl._stopping
                or ctrl._release_pending or entry.data.get("profile_change_pending")
                or entry.data.get("release_update_pending")):
            raise HomeAssistantError("VitaPower is niet gereed voor de herstartproef")
        runtime["restart_seconds"] = call.data["seconds"]
        runtime["restart_armed_until"] = time() + WINDOW
        runtime["restart_clock"] = monotonic() + WINDOW
        runtime["restart_context"] = ctrl._request_context()
        runtime["restart_epoch"] = ctrl._epoch
        runtime["restart_power"] = ctrl.device.modbus_unit.last_ack_power

    async_register_admin_service(hass, DOMAIN, SERVICE, prepare, schema=schema)
    entry.async_on_unload(lambda: hass.services.async_remove(DOMAIN, SERVICE))


def _store(hass, entry):
    from homeassistant.helpers.storage import Store
    return Store(hass, 1, f"{DOMAIN}.restart.{entry.entry_id}", private=True)


def _identity(entry):
    data = entry.data
    device = data["driver"]
    return [entry.entry_id, device["serial"], device["host"], device["port"],
            device["unit_id"], data.get("profile_revision")]


def _seconds(ctrl, power, seconds, now):
    """Never cross a live deadline. No fixed nonzero NOM or surplus dispatch."""
    mode = ctrl.hass.states.get("input_select.vp_mode").state
    if mode not in ("Stand-by", "Laden", "Ontladen", "Automatisch", "NOM", "Verkopen"):
        return 0
    if power and (mode in ("NOM", "Stand-by") or (power > 0 and mode == "Ontladen")
                  or (power < 0 and mode == "Laden")):
        return 0
    if type(seconds) is not int or not 30 <= seconds <= MAX_SECONDS:
        return 0
    deadline = ctrl._operation_end
    if mode in ("Automatisch", "Verkopen"):
        plan = ctrl.hass.states.get("sensor.vp_plan")
        until = datetime.fromisoformat(plan.attributes["valid_until"])
        if not until.tzinfo:
            return 0
        seconds = min(seconds, floor(min(until.timestamp(), (now // 900 + 1) * 900) - now - 3))
    if deadline is not None:
        if type(deadline) not in (int, float) or not isfinite(deadline):
            return 0
        seconds = min(seconds, floor(deadline - now - 3))
    # A time-limited manual charge cannot become a fresh energy allowance.
    if power and mode in ("Laden", "Verkopen") and deadline is None:
        return 0
    return seconds if seconds > 21 else 0


def _can_hold_power(ctrl, bus, power):
    """Extra vetoes for a fixed setpoint while the normal loop is offline.

    Called after permit() validates the live P1 mapping on both sides of
    the pre-read. Independent protection remains mandatory for nonzero W.
    """
    from .limits import P1, value
    from .panel import panel_state

    if not power:
        return True
    panel = panel_state(ctrl.hass, ctrl.entry)
    if panel is None:
        return False
    op = panel.attributes
    # Counting energy on return cannot enforce a kWh stop during downtime.
    # A solar-only job and an early HA stop also require the live regulator.
    if (op.get("energy_kwh") is not None or op.get("stop_pct") is not None
            or op.get("source") in ("solar", "surplus")):
        return False
    if power > 0:
        return True
    # Only an established house discharge can continue. A sale requires
    # separate supervision and must not be inferred from discharge power.
    if bus.house_grant is None or ctrl._house_candidate != bus.house_grant:
        return False
    now = time()
    stamps = [float(ctrl.hass.states.get(eid).attributes["source_reported_ts"])
              for eid, *_ in P1.values()]
    ac = ctrl.device.inverter.ac_power
    grid = value(ctrl.hass, "sensor.vp_grid_power", 30000, 2.5, "W")
    return (all(0 <= now - t <= 2.5 for t in stamps)
            and 0 <= monotonic() - ctrl.readings.data.captured_s["inverter"] <= 2.5
            and grid >= 0 and ac > 0 and abs(ac + power) <= 45 and grid + ac >= -power)


def _check(ctrl, bus, arm, current, previous):
    from .managed import permit
    now = time()
    runtime = ctrl.entry.runtime_data
    power = -previous.power
    if (not 0 < arm - now <= WINDOW or not 0 < runtime["restart_clock"] - monotonic() <= WINDOW
            or ctrl._stopping or ctrl._release_pending or not ctrl._started or ctrl._duration() < 1
            or ctrl.mode not in ("on", "off") or ctrl.readings.firmware.checking
            or ctrl._epoch != runtime["restart_epoch"] or runtime["restart_power"] != power
            or ctrl._request_context() != runtime["restart_context"]
            or ctrl.entry.data.get("profile_change_pending") or ctrl.entry.data.get("release_update_pending")
            or (ctrl.setpoint if ctrl.mode == "on" else 0) != power
            or bus.pending is not None or not current or current[0] != 1
            or bus.owned != current or tuple(previous.registers()[:9]) != current
            or bus.last_ack_command != previous or bus.last_ack_power != power
            or ctrl.device.dispatch_command != previous or bus.last_seen is None
            or not 0 <= monotonic() - bus.last_seen[0] < previous.duration):
        return 0
    target = permit(ctrl, power)
    if target is not None and target != previous.target_soc:
        return 0
    if bus._writer.restart_guard is None:
        return 0
    if not _can_hold_power(ctrl, bus, power):
        return 0
    return _seconds(ctrl, power, runtime["restart_seconds"], now)


async def try_bridge(ctrl):
    """Called under the controller lock only from the actual shutdown job."""
    runtime = ctrl.entry.runtime_data
    arm = runtime.pop("restart_armed_until", 0)
    bus = ctrl.device.modbus_unit
    previous = bus.last_ack_command
    if previous is None or not arm or bus.owned is None:
        return False
    try:
        # Keep the regular verified STOP fallback inside the shutdown budget.
        async with asyncio.timeout(3):
            guard = bus._writer.restart_guard
            if guard is None:
                return False
            count = _check(ctrl, bus, arm, bus.owned, previous)
            if not count:
                return False
            token = uuid4().hex
            runtime["restart_token"] = token
            command = replace(previous, duration=count)
            words = command.registers()
            receipt = tuple(words[:9])
            issued = time()
            from ..restart_intent import save_intent
            panel = runtime.get("restart_panel")
            had_job = panel is not None and panel.job is not None
            saved = await save_intent(ctrl.entry)
            if had_job and not saved:
                return False
            await _store(ctrl.hass, ctrl.entry).async_save({
                "token": token, "identity": _identity(ctrl.entry), "words": list(receipt),
                "issued": issued, "until": issued + count,
            })
            async with bus._io:
                if bus._closed or bus.controller is not ctrl or bus._writer.restart_guard is not guard:
                    return False
                current = await bus._readback()
                if _check(ctrl, bus, arm, current, previous) < count:
                    return False
                if (bus._writer.restart_guard is not guard
                        or guard.authorize(token, receipt, issued + count) is not True):
                    return False
                bus.pending = receipt
                bus.dispatch_writes += 1
                await bus._writer.write_registers(DISPATCH_ADDRESS, list(words))
                reply = await bus._readback()
                if reply != receipt:
                    return False
                bus.owned, bus.pending = reply, None
                bus.last_ack_command = ctrl.device.dispatch_command = command
                bus.accepted += 1
                bus.publish(reply)
                if (ctrl._release_pending or ctrl._stopping or ctrl._epoch != runtime["restart_epoch"]
                        or ctrl._request_context() != runtime["restart_context"]
                        or bus._writer.restart_guard is not guard or guard.owns(token, reply) is not True):
                    return False
                _LOGGER.info("VitaPower: eenmalige herstartopdracht bevestigd voor %s s", count)
                return True
    except Exception as err:
        _LOGGER.warning("VitaPower: overbrugging geweigerd (%s), controleer vrijgave",
                        type(err).__name__)
        return False


async def finish_bridge(hass, entry, bus):
    """Do not infer ownership from a setpoint, cached packet or restored mode."""
    guard = bus._writer.restart_guard
    if guard is None:
        return False
    try:
        async with asyncio.timeout(4):
            store = _store(hass, entry)
            proof = await store.async_load()
            if not isinstance(proof, dict):
                return False
            # One try only, including after a changed command or failed STOP.
            await store.async_remove()
            token, issued, until = proof["token"], proof["issued"], proof["until"]
            words = tuple(proof["words"])
            if (not isinstance(token, str) or len(token) != 32
                    or any(char not in "0123456789abcdef" for char in token)
                    or proof["identity"] != _identity(entry) or entry.data.get("profile_change_pending")
                    or entry.data.get("release_update_pending")
                    or any(type(t) not in (int, float) or not isfinite(t) for t in (issued, until))
                    or not issued <= time() < until or len(words) != 9
                    or any(type(n) is not int or not 0 <= n <= 65535 for n in words)
                    or words[0] != 1 or words[7] or not 21 < words[8] <= MAX_SECONDS
                    or until - issued != words[8]):
                return False
            async with bus._io:
                for _ in range(2):
                    current = await bus._readback()
                    if (current != words or not issued <= time() < until
                            or bus._writer.restart_guard is not guard
                            or guard.owns(token, current) is not True):
                        return False
                bus.dispatch_writes += 1
                await bus._writer.write_registers(DISPATCH_ADDRESS, list(STOP_REGISTERS))
                if (await bus._readback())[0] != 0:
                    return False
                bus.released += 1
                entry.runtime_data.update(restart_verified=True, restart_token=token)
                return True
    except Exception as err:
        _LOGGER.warning("VitaPower: geen bevestigde overdracht (%s)", type(err).__name__)
        return False
