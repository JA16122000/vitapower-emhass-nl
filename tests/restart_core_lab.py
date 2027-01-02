"""VitaPower restart lab only. Use uid 65534, --network none, empty tmpfs /config, /qa:ro.

Run /qa/tests/restart_core_lab.py [basic|faults|expire]. The outer process moves
only the *simulated inverter's* register values, expiry and guard between boots.
Only the isolated bridge scenarios replace the adapter's missing guard.
Stock and sleep use the shipped adapter. Run sleep at minute 0–3 of a quarter.
HA storage, Core shutdown, control permits and service handling are real.
"""
import asyncio
from contextlib import ExitStack, asynccontextmanager
from datetime import datetime, timezone
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from unittest.mock import patch

from homeassistant import bootstrap
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, RESTART_EXIT_CODE
from homeassistant.helpers import entity_registry as er
from homeassistant.runner import RuntimeConfig, create_event_loop
import homeassistant.const as ha_const

CONFIG = Path("/config")
MARKER = CONFIG / ".vp-restart-lab"
ENTRY = CONFIG / ".storage" / "core.config_entries"
DOMAIN = "vitapower_setup"
PROFILE = "fixed_8@single-25"
ROOT = CONFIG / "custom_components" / DOMAIN
ADDR = 0x0880
STOP = (0, 0, 32000, 0, 32000, 0, 0, 0, 90, 255)
if not __debug__ or os.geteuid() != 65534 or {i.name for i in Path("/sys/class/net").iterdir()} - {"lo"}:
    raise SystemExit("Require isolated uid 65534 with no network and assertions enabled")
sys.path.insert(0, "/qa/tests")
from public_driver_core_smoke import MemoryUnit, install_monitor, SERIAL

GROUPS = {
    # (expected boot condition, simulated grant and shutdown)
    "sleep": [("new", "stock_sleep"), ("sleep", "stock_resume")],
    "stock": [("new", "stock_zero"), ("neutral", "stock_charge"),
              ("neutral", "stock_halt"), ("neutral", "stock_idle")],
    "basic": [("new", "ordinary"), ("neutral", "zero"), ("zero", "charge"), ("charge", "idle")],
    "faults": [("new", "unguarded"), ("neutral", "charge"), ("replaced", "zero"),
               ("copied", "refused"), ("unknown", "halt"), ("neutral", "idle")],
    "expire": [("new", "expire"), ("expired", "idle")],
}


def report(*args):
    print("VPTEST", *args, flush=True)


class IndependentGuard:
    """Synthetic device-side limit and proof of origin, absent on real hardware."""
    def __init__(self, unit, proof):
        self.unit = unit
        self.proof = proof
        self.checks = []

    def authorize(self, token, words, until):
        words = tuple(words)
        if not (token and len(words) == 9 and words[0] == 1
                and 0 <= 32000 - words[2] <= 3200 and 21 < words[8] <= 300
                and time.time() < until <= time.time() + 301):
            return False
        self.proof = [token, list(words), until]
        return True

    def owns(self, token, words):
        ok = bool(self.proof and self.proof[0] == token
                  and self.proof[1] == list(words) == list(self.unit.current()[:9])
                  and time.time() < self.proof[2])
        self.checks.append(ok)
        return ok


class Inverter(MemoryUnit):
    def __init__(self, previous, boot):
        super().__init__()
        self.closed = self.refuse = False
        self.feedback = []
        self.vp_restart_guard = IndependentGuard(self, previous.get("proof"))
        # Two modules at 50%, no hardware faults, AC at 230 V.
        self.words.update({0x0118: 2, 0x0119: 80})
        self.seed(previous.get("words", STOP), previous.get("expires", 0))
        if boot == "sleep":
            self.words[0x0440] = 0
        if boot == "replaced":
            assert self.current()[0]
            self.seed((1, 0, 33500, 0, 32000, 2, 50, 0, 180, 255), time.time() + 180)
            self.vp_restart_guard.proof = None
        elif boot == "copied":
            # A different owner issued the same power, SOC and duration.
            assert self.current()[0] and self.vp_restart_guard.proof
            self.vp_restart_guard.proof[0] = "unrelated-owner"
        elif boot == "unknown":
            # A refused STOP leaves a short original grant. On a slow reboot
            # it may already have expired. Simulate a fresh third-party grant
            # without proof in that case, never extend the original ourselves.
            if not self.current()[0]:
                assert previous["expires"] < time.time()
                self.seed((1, 0, 28800, 0, 32000, 2, 240, 0, 180, 255), time.time()+180)
                report("refused grant expired; injected new unsigned external grant")
            self.vp_restart_guard.proof = None
        elif boot == "expired":
            assert previous["expires"] < time.time() and self.current() == STOP

    def seed(self, words, expires):
        self.expires = expires
        self.words.update({ADDR + i: word for i, word in enumerate(words)})

    def current(self):
        if self.words[ADDR] and time.time() >= self.expires:
            self.seed(STOP, 0)
        return tuple(self.words[ADDR + i] for i in range(10))

    async def read_holding_registers(self, address, count):
        assert not self.closed
        if address <= ADDR < address + count:
            self.feedback.append(self.current()[0])
        return await super().read_holding_registers(address, count)

    async def write_registers(self, address, words):
        words = tuple(words)
        self.writes.append(words)
        assert not self.closed and address == ADDR and len(words) == 10
        assert words == STOP or (words[0] == 1 and words[7] == 0 and (1 <= words[8] <= 300 or (words[8] == 600 and words[1:3] == (0, 32000))))
        if not self.refuse:
            self.seed(words, time.time() + words[8] if words[0] else 0)

    async def close(self, event):
        self.closed = True


def set_inputs(hass, entry, power):
    """Populate only synthetic installation, meter, plan and panel inputs."""
    from custom_components.vitapower_setup.driver.limits import HARDWARE, BATTERY
    registry = er.async_get(hass)
    def entity(domain, key, prefix=SERIAL):
        eid = registry.async_get_entity_id(domain, DOMAIN, f"{prefix}_{key}")
        assert eid, (domain, key)
        return eid
    def put(eid, value, **attrs):
        hass.states.async_set(eid, str(value), attrs)
    profile = PROFILE
    now = time.time()
    session = datetime.fromtimestamp(now - 10, timezone.utc).isoformat()
    hw = {key: entity(dom, uid) for key, (dom, uid) in HARDWARE.items()}
    hw.update(installation_profile=profile, remote_option="on", release_option="auto")
    meters = {key: dict(entity=entity("sensor", uid), polarity=sign)
              for key, (uid, sign) in BATTERY.items()}
    for key, eid, unit, val in (("grid", "sensor.vp_grid_power", "W", 230),
                                ("current", "sensor.vp_grid_current", "A", 1),
                                ("voltage", "sensor.vp_voltage", "V", 230)):
        source = f"sensor.lab_{key}"
        meters[key] = dict(entity=source, polarity=1)
        put(source, val, unit_of_measurement=unit)
        put(eid, val, unit_of_measurement=unit, source_entity=source,
            source_reported_ts=now, source_polarity=1)
    assert entry.runtime_data.get("confirmed_profile") == profile
    entry.runtime_data.update(meters=meters, hardware=hw)
    mode = "Laden" if power else "Stand-by"
    for eid, value in {
        "input_boolean.vp_calibration_hold": "off", "input_boolean.vp_control_enabled": "on",
        "input_boolean.vp_control_paused": "off", "input_boolean.vp_remote_owned": "on",
        "automation.vp_control_watchdog": "on", "automation.vp_regulate": "on",
        "input_text.vp_plan_session": session, "input_text.vp_release_session": session,
        "input_select.vp_mode": mode, "input_select.vp_strategy": "Vooruit plannen",
        "input_number.vp_charge_limit_w": 3200, "input_number.vp_discharge_limit_w": 3680,
        "input_number.vp_main_limit_a": 25, "input_number.vp_branch_limit_a": 16,
    }.items():
        put(eid, value)
    put(entity("sensor", "installation_status", entry.entry_id), "gereed", confirmed_profile=profile,
        checks=[dict(id="installation_profile", status="ok")])
    op = dict(active=bool(power), minimum_pct=15, recovery_w=0, vitapower_panel=True)
    if power:
        op.update(id="lab-charge", kind="charge", started_ts=now-1, until_ts=now+600,
                  source="mixed", power_w=power, target_pct=96, override=False)
    put(entity("sensor", "bediening", entry.entry_id), mode, **op)


def idle_inputs(hass, entry):
    set_inputs(hass, entry, 0)
    put = hass.states.async_set
    put("input_select.vp_mode", "Automatisch")
    put("sensor.vp_control_advice", "0")
    put("sensor.vp_p1_status", "ok")
    put("input_select.vp_price_source", "Test")
    put("sensor.vp_prices", "96", {"source": "Test"})
    now = time.time()
    edge = int(now // 900) * 900
    def iso(t):
        return datetime.fromtimestamp(t, timezone.utc).isoformat()
    put("sensor.vp_plan", "ready", dict(valid=True, installation_profile=PROFILE, plan_revision="ab"*8,
        session_id=hass.states.get("input_text.vp_plan_session").state, price_source="Test",
        prices_updated_at=hass.states.get("sensor.vp_prices").last_updated.isoformat(),
        solve_started_at=iso(now), generated_at=iso(now), valid_until=iso(edge+900),
        slots=[dict(start=iso(edge), end=iso(edge+900), power_w=0, band="middle", lookahead=True)]))


def prove_choice(ctrl, expected):
    from custom_components.vitapower_setup.driver.zero_restart import sleeping_reference
    from test_sleep_choice import proposal, plan
    ref = sleeping_reference(ctrl)
    assert ref and ref["origin"] == expected and ref["revision"] == "ab"*8, ref
    now = time.time()
    args = proposal(now, PROFILE, seconds=900-now%900)
    result = plan.rest_choice(**args, reference=ref)
    assert result and result[0]["power_w"] == 0 and result[0]["solver_power_w"] == -65
    args["rows"][2]["price"] = .29
    assert plan.rest_choice(**args, reference=ref) is None
    report("rest", expected, "proposed_W", -65, "chosen_W", 0,
           "shift_Wh", result[0]["moved_wh"], "cheaper-later retains demand")


async def exercise(boot, action, previous):
    from homeassistant.components import modbus
    unit = Inverter(previous, boot)
    active_before = unit.current()

    @asynccontextmanager
    async def temporary(*args, **kwargs):
        yield unit

    stock = action.startswith("stock_")
    with ExitStack() as stack:
        def make_unit(*args, **kwargs):
            if not stock:
                from custom_components.vitapower_setup.driver.guard import CheckedUnit

                def lab_guard(link):
                    link._check()
                    assert link._unit is unit
                    return unit.vp_restart_guard

                stack.enter_context(patch.object(CheckedUnit, "restart_guard", property(lab_guard)))
            return unit

        stack.enter_context(patch.object(modbus, "async_get_temporary_unit", temporary))
        stack.enter_context(patch.object(modbus, "async_get_unit", side_effect=make_unit))
        hass = await bootstrap.async_setup_hass(
            RuntimeConfig(config_dir=str(CONFIG), skip_pip=True))
        assert hass is not None and not hass.config.recovery_mode
        stopping = False
        try:
            hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, unit.close)
            await hass.async_start()
            await hass.async_block_till_done()
            if boot == "new":
                await install_monitor(hass)
            entry, = hass.config_entries.async_entries(DOMAIN)
            eid = entry.entry_id
            api = hass.config_entries
            integration = importlib.import_module("custom_components." + DOMAIN)
            assert Path(integration.__file__).resolve().parent == ROOT
            if boot == "new":
                assert entry.state == ConfigEntryState.LOADED, entry.state
                assert await api.async_unload(eid)
                data = dict(entry.data, installation_mode="guided", read_only=False, confirmed_profile=PROFILE,
                            driver=dict(entry.data["driver"], read_only=False))
                api.async_update_entry(entry, data=data)
                unit.feedback.clear()
                await api.async_setup(eid)
            elif boot in ("replaced", "copied", "unknown"):
                # HA may already be retrying startup in a background task.
                # Observe a finished attempt, never cancel setup to force RETRY.
                async with asyncio.timeout(15):
                    while entry.state == ConfigEntryState.SETUP_IN_PROGRESS:
                        assert not unit.writes
                        await asyncio.sleep(.05)
                assert entry.state == ConfigEntryState.SETUP_RETRY, entry.state
                assert unit.feedback and all(unit.feedback) and not unit.writes
                assert unit.current() == active_before
                report("boot", boot, "SETUP_RETRY no writes; simulation now ends foreign grant")
                unit.seed(STOP, 0)
                unit.feedback.clear()
                await api.async_reload(eid)
            await hass.async_block_till_done()
            assert entry.state == ConfigEntryState.LOADED, entry.state
            ctrl = entry.runtime_data["driver"].controller
            # A loaded entry can still be waiting for its first fresh poll
            # after a slow Core startup. Do not write or bypass any interlock.
            start_wait = time.monotonic()
            while not ctrl.readings.firmware.verified:
                assert unit.writes == ([STOP] if boot in ("charge", "zero") else [])
                assert time.monotonic()-start_wait < 35, ctrl.readings.firmware.status
                await asyncio.sleep(.2)
            if time.monotonic()-start_wait >= .2:
                report("waited for verified firmware", round(time.monotonic()-start_wait, 2))
            assert ctrl.readings.firmware.verified, ctrl.readings.firmware.status
            assert ctrl.setpoint == 0 and ctrl.mode == ("on" if boot == "sleep" else "auto")
            verified = entry.runtime_data.get("restart_verified") is True
            if stock:
                # The fake unit deliberately advertises a guard. The unmodified
                # public transport must ignore it even for a 0 W grant.
                assert not hass.services.has_service(DOMAIN, "prepare_restart")
                assert not verified and unit.vp_restart_guard is not None
                assert ctrl.device.modbus_unit._writer.restart_guard is None
            if boot == "sleep":
                assert not unit.writes and unit.feedback[:3] == [1, 1, 1], unit.feedback
                assert ctrl.zero_handoff and ctrl.zero_handoff.valid()
            elif boot in ("zero", "charge"):
                assert active_before[0] and 21 < active_before[8] <= 120
                assert 32000 - active_before[2] == (3200 if boot == "charge" else 0)
                assert unit.writes == [STOP] and verified, (unit.writes, verified)
                assert unit.feedback[0] == 1 and unit.feedback.count(0) >= 2, unit.feedback
                assert unit.vp_restart_guard.checks and all(unit.vp_restart_guard.checks)
            else:
                assert unit.feedback[:2] == [0, 0] and not unit.writes, unit.feedback
                if boot == "expired":
                    assert not verified
            report("boot", boot, "firmware_verified", True, "guard_handoff", verified,
                   "zero_handoff", ctrl.zero_handoff is not None, "startup_writes", len(unit.writes),
                   "feedback", unit.feedback[:7], "elapsed_since_shutdown_s",
                   round(time.time()-previous["saved"], 2) if previous else 0)
            start = len(unit.writes)
            power = 0 if action in ("zero", "expire", "stock_zero", "stock_halt") else 3200
            if action in ("stock_sleep", "stock_resume"):
                assert hass.services.has_service(DOMAIN, "prepare_zero_restart")
                idle_inputs(hass, entry)
                if action == "stock_resume":
                    prove_choice(ctrl, "restart")
                await ctrl.async_set_setpoint(0)
                if action == "stock_sleep":
                    await ctrl.async_set_mode("on")
                    unit.words[0x0440] = 0
                    async with asyncio.timeout(7):
                        while ctrl.device.inverter.work_mode != 0:
                            await asyncio.sleep(.1)
                    idle_inputs(hass, entry)
                    await ctrl.async_set_setpoint(0)
                    await hass.services.async_call(DOMAIN, "prepare_zero_restart", {"entry_id": eid}, blocking=True)
                    assert unit.current()[8] == 600
                    await ctrl.async_set_setpoint(0)
                else:
                    assert len(unit.writes) == 1 and 0 < unit.current()[8] <= 21
                    prove_choice(ctrl, "regular")
                assert all(x[0] == 1 and x[2] == 32000 for x in unit.writes)
                report(action, "confirmed without STOP", [x[8] for x in unit.writes])
                start = len(unit.writes)
            elif action not in ("idle", "stock_idle"):
                set_inputs(hass, entry, power)
                await ctrl.async_set_setpoint(power)
                await ctrl.async_set_mode("on")
                assert len(unit.writes) == start + 1 and unit.current()[0], unit.writes
                first = unit.current()
                assert first[2] == 32000 - power and 1 <= first[8] <= 21, first
                start += 1
                report("grant after normal permits", power, "W", first[8], "s before", action)
                if stock:
                    # Even a left-over, unexpired arming window must result in STOP.
                    entry.runtime_data.update(
                        restart_armed_until=time.time() + 25, restart_clock=time.monotonic() + 25,
                        restart_epoch=ctrl._epoch, restart_context=ctrl._request_context(),
                        restart_power=power, restart_seconds=300)
                elif action not in ("ordinary", "refused"):
                    await hass.services.async_call(DOMAIN, "prepare_restart",
                        {"entry_id": eid, "seconds": 30 if action == "expire" else 120}, blocking=True)
                    assert len(unit.writes) == start, "Preparation wrote a command too early"
                    if action == "unguarded":
                        unit.vp_restart_guard = None  # lost between arming and actual shutdown
                    if action == "halt":
                        # The exit code is not available during HA shutdown jobs.
                        # Test an expired arm separately from a normal unarmed stop.
                        entry.runtime_data["restart_armed_until"] = time.time() - 1
                unit.refuse = action == "refused"
            stopping = True
            await hass.async_stop(exit_code=0 if action in ("halt", "stock_halt") else RESTART_EXIT_CODE, force=True)
        finally:
            if not stopping:
                await hass.async_stop(force=True)
    assert unit.closed
    final = unit.current()
    writes = unit.writes[start:]
    if action == "stock_sleep":
        assert not writes and final[0] == 1 and final[8] == 600
    elif action in ("zero", "charge", "expire"):
        assert len(writes) == 1 and writes[0] == final and final[0], writes
        assert final[:8] == first[:8] and 21 < final[8] <= (30 if action == "expire" else 120)
        assert unit.vp_restart_guard.proof
    elif action in ("idle", "stock_idle"):
        assert not writes and final == STOP
    elif action == "refused":
        assert writes == [STOP] and final == first and ctrl._release_pending
    else:
        assert writes == [STOP] and final == STOP, (action, writes, final)
    report("shutdown", action, "active", final[0], "watts", 32000 - final[2],
           "duration_s", final[8] if final[0] else 0, "shutdown_writes", len(writes))
    return dict(words=final, expires=unit.expires, saved=time.time(),
                proof=unit.vp_restart_guard.proof if unit.vp_restart_guard else None)


def run(group):
    assert not list(CONFIG.iterdir()), "Expected an empty tmpfs"
    MARKER.touch()
    shutil.copytree(Path("/qa/custom_components") / DOMAIN, ROOT)
    (CONFIG / "vitapower").mkdir()
    (CONFIG / "planner").mkdir()
    (CONFIG / "vitapower/hardware.yaml").write_text(json.dumps({"installation_profile": PROFILE}))
    (CONFIG / "planner/config.json").write_text(json.dumps({"model": dict(
        installation_profile=PROFILE, capacity_wh=8000, charge_w=3200, discharge_w=3680)}))
    (CONFIG / "configuration.yaml").write_text("homeassistant:\n  time_zone: Europe/Amsterdam\nfrontend:\n")
    version = json.loads((ROOT / "manifest.json").read_text())["version"]
    assert version.startswith(("0.7.0", "2027.")), version
    report("Core", getattr(ha_const, "__version__", "unknown"), "integration", version,
           "network=none synthetic Modbus, guard and HA inputs;", group)
    prev = {}
    for boot, action in GROUPS[group]:
        if boot == "expired":
            wait = prev["expires"] - time.time() + .3
            assert 0 < wait <= 31
            report("real-time simulated device expiry wait_s", round(wait, 2))
            time.sleep(wait)
        # Inverter state is handed between lab subprocesses, never read by the integration.
        sub = subprocess.run([sys.executable, __file__, "boot", boot, action],
                             text=True, input=json.dumps(prev), stdout=subprocess.PIPE)
        prev = {}
        for line in sub.stdout.splitlines():
            if line.startswith("SIM_STATE "):
                prev = json.loads(line[len("SIM_STATE "):])
            elif line.startswith("VPTEST "):
                print(line, flush=True)
        sub.check_returncode()
        assert prev and ENTRY.exists()
    report("restart", group, "PASS", len(GROUPS[group]), "separate HA Core processes")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "boot":
        assert MARKER.is_file() and tuple(sys.argv[2:]) in sum(GROUPS.values(), [])
        assert ENTRY.exists() == (sys.argv[2] != "new")
        with asyncio.Runner(loop_factory=create_event_loop) as loop:
            result = loop.run(exercise(*sys.argv[2:], json.load(sys.stdin)))
        print("SIM_STATE", json.dumps(result), flush=True)
    elif len(sys.argv) == 2 and sys.argv[1] in GROUPS:
        run(sys.argv[1])
    else:
        raise SystemExit("Expected one of: stock, basic, faults, expire")
