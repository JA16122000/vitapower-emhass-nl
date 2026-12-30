"""Offline Core integration test. Only use in a fresh container without networking."""
import asyncio
from datetime import UTC, datetime
import os
from pathlib import Path
import subprocess
import sys
from time import time
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from homeassistant import bootstrap
from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.core import callback
from homeassistant.runner import RuntimeConfig, create_event_loop

CONFIG = Path("/config")
LAB = CONFIG / ".vp-restart-intent-test"
MODE = "input_select.vp_mode"
CASES = ("charge", "timed", "NOM", "Stand-by", "Ontladen", "Verkopen", "expired",
         "unknown", "reset", "goal", "overridden", "unverified", "stale", "user", "price",
         "complete", "disabled", "corrupt", "no_meter", "ev", "disarmed_again", "calibration_again",
         "disarm_during_load", "calibration_during_load", "stop_during_load")
OPTIONS = ["Automatisch", "Laden", "Ontladen", "Stand-by", "NOM", "Verkopen"]


def iso(t):
    return datetime.fromtimestamp(t, UTC).isoformat()


def input_data(hass, restart, case, session):
    set_state = hass.states.async_set
    hw = dict(installation_profile="fixed_8@single-25", writer_number="number.vp_test")
    for key, state in dict(battery_fault="off", battery_warning="off", inverter_fault="off",
                           system_fault="off", remote_active="on", soc_min=10, soc_max=100).items():
        hw[key] = "sensor.test_" + key
        set_state(hw[key], str(state))
    set_state(hw["writer_number"], "0", {"nom_supported": True})
    for key, value in {
        "input_boolean.vp_control_enabled": "on",
        "input_boolean.vp_control_paused": "off",
        "input_boolean.vp_calibration_hold": "off",
        "input_boolean.vp_remote_owned": "on",
        "sensor.vp_installatiestatus": "gereed",
        "sensor.vp_p1_status": "ok",
        "binary_sensor.vp_netverkoop_vrijgegeven": "off",
        "binary_sensor.vp_dispatch_confirmed": "on",
        "input_text.vp_plan_session": session, "input_text.vp_release_session": session,
        "input_select.vp_strategy": "Vooruit plannen",
    }.items():
        set_state(key, value)
    ts = time()
    for key, value, unit in (("soc", 45, "%"), ("battery_power", 0, "W"),
                             ("grid_power", 350, "W"), ("confirmed_setpoint", 0, "W")):
        if restart and key == "soc" and case == "goal":
            value = 80
        set_state("sensor.vp_"+key, str(value), dict(unit_of_measurement=unit, source_reported_ts=ts))
    provider = "New" if restart and case == "price" else "Fixture"
    set_state("input_select.vp_price_source", provider)
    set_state("sensor.vp_prices", "ready", dict(source=provider, status="ok", sample=ts))
    prices_at = hass.states.get("sensor.vp_prices").last_updated.timestamp()
    now = time()
    q = now//900*900
    slot = dict(start=iso(q), end=iso(q+900), power_w=0, lookahead=True, price=.20)
    set_state("sensor.vp_plan", "ready", dict(valid=True, session_id=session, price_source=provider,
              valid_until=slot["end"], installation_profile=hw["installation_profile"], slots=[slot],
              solve_started_at=iso(now), generated_at=iso(now), prices_updated_at=iso(prices_at)))
    if restart and case == "stale":
        set_state("sensor.vp_p1_status", "unknown")
    if restart and case == "disabled":
        set_state("input_boolean.vp_control_enabled", "off")
    return hw, ts


async def run(restart):
    hass = await bootstrap.async_setup_hass(RuntimeConfig(config_dir=str(CONFIG), skip_pip=True))
    assert hass is not None and not hass.config.recovery_mode
    try:
        await hass.async_start()
        await hass.async_block_till_done()
        from custom_components.vitapower_setup.bediening import Panel
        from custom_components.vitapower_setup.restart_intent import save_intent, _store
        service_calls = []

        @callback
        def monitor(event):
            service_calls.append((event.data["domain"], event.data["service"]))

        hass.bus.async_listen(EVENT_CALL_SERVICE, monitor)
        session = iso(time())
        for i, case in enumerate(CASES):
            async def select(value):
                await hass.services.async_call("input_select", "select_option",
                    dict(entity_id=MODE, option=value), blocking=True)

            await select("Automatisch")
            await hass.async_block_till_done()
            token = f"{i+1:032x}"
            hw, when = input_data(hass, restart, case, session)
            state = dict(hardware=hw, restart_token=token, restart_verified=restart,
                         restart_ac_wh=(51500 if restart else 51499, when))
            entry = SimpleNamespace(entry_id=f"case{i}", runtime_data=state,
                                    data=dict(driver=dict(serial="VPTEST", read_only=False)))
            reports, remove = [], []
            panel = Panel(hass, entry, lambda status, attrs: reports.append((status, attrs)))
            panel.attach(remove.append)
            target = case if case in OPTIONS else "Laden"
            if not restart:
                if target == "Laden":
                    args = dict(action="start", kind="charge", source="grid", minutes=30,
                                power_w=1200, target_pct=80)
                    if case != "timed":
                        args["energy_kwh"] = 2
                    await hass.services.async_call("vitapower_setup", "opdracht", args, blocking=True)
                    # Source timestamp must belong to this operation.
                    hw, when = input_data(hass, restart, case, session)
                    state["restart_ac_wh"] = (51499, when)
                    panel.meter.energy = panel.session_meter.energy = 1.999 if case == "complete" else 1.299
                    if case in ("no_meter", "timed"):
                        state.pop("restart_ac_wh")
                else:
                    await select(case)
                saved = await save_intent(entry)
                assert saved == (case not in ("Verkopen", "no_meter")), (case, saved, panel.snapshot(time()))
                if case in ("expired", "corrupt"):
                    record = await _store(panel).async_load()
                    record["until"] = record["saved"] if case == "expired" else "invalid"
                    await _store(panel).async_save(record)
            else:
                if case == "overridden":
                    state["restart_token"] = uuid4().hex
                if case == "unverified":
                    state["restart_verified"] = False
                if case in ("unknown", "timed"):
                    state.pop("restart_ac_wh")
                if case == "reset":
                    state["restart_ac_wh"] = (1000, when)
                if case == "ev":
                    panel.ev = True
                    panel.ev_status = lambda *args: (0, "fixture")
                if case in ("disarmed_again", "calibration_again"):
                    key, first, last = (("input_boolean.vp_control_enabled", "off", "on")
                                        if case == "disarmed_again" else
                                        ("input_boolean.vp_calibration_hold", "on", "off"))
                    hass.states.async_set(key, first)
                    hass.states.async_set(key, last)
                    await hass.async_block_till_done()
                    assert panel.resume_cancelled
                if case == "user":
                    await select("Stand-by")
                    await select("Automatisch")
                    await hass.async_block_till_done()
                record = await _store(panel).async_load()
                if case.endswith("_during_load"):
                    # Suspend a real Store lookup and intervene while tick holds the lock.
                    store = _store(panel)
                    entered, proceed = asyncio.Event(), asyncio.Event()
                    load = store.async_load

                    async def delayed():
                        entered.set()
                        await proceed.wait()
                        return await load()

                    proxy = SimpleNamespace(async_load=delayed, async_remove=store.async_remove)
                    with patch("custom_components.vitapower_setup.restart_intent._store", return_value=proxy):
                        worker = asyncio.create_task(panel.tick(None))
                        await asyncio.wait_for(entered.wait(), 5)
                        stop = None
                        try:
                            assert not panel.resume_checked
                            if case == "stop_during_load":
                                stop = asyncio.create_task(panel.handle(SimpleNamespace(
                                    context=SimpleNamespace(user_id=None), data={"action": "stop"})))
                            else:
                                key, first, last = (("input_boolean.vp_control_enabled", "off", "on")
                                                    if case == "disarm_during_load" else
                                                    ("input_boolean.vp_calibration_hold", "on", "off"))
                                hass.states.async_set(key, first)
                                hass.states.async_set(key, last)
                            await asyncio.sleep(0)
                            await asyncio.sleep(0)
                            assert panel.resume_cancelled
                        finally:
                            proceed.set()
                            await worker
                            if stop is not None:
                                await stop
                    assert panel.resume_checked
                else:
                    await panel.tick(None)
                expected = target if case in CASES[:5] else "Automatisch"
                assert panel.value(MODE) == expected, (case, panel.value(MODE), panel.notice,
                                                       panel.resume_checked, panel.resume_cancelled)
                if expected == "Laden":
                    assert panel.job and panel.job["until_ts"] == record["until"]
                    assert panel.job["started_ts"] > record["saved"]
                    if case == "charge":
                        left = round(1000*(panel.job["energy_kwh"] - panel.meter.energy))
                        assert left == 700, left
                        print("VPTEST 2000 Wh - (1299 + 1) Wh =", left, "Wh; same deadline", flush=True)
                    else:
                        assert panel.job["restart_gap"] and panel.job["energy_kwh"] is None
                else:
                    assert not panel.job
                if case in CASES[:5]:
                    assert await _store(panel).async_load() is None
                print("VPTEST", case, expected, flush=True)
            for undo in reversed(remove):
                undo()
            await hass.async_block_till_done()
        assert set(service_calls) <= {("input_select", "select_option"), ("vitapower_setup", "opdracht")}, service_calls
        print("VPTEST intent", "restore" if restart else "save", "PASS", len(CASES), "physical calls 0", flush=True)
    finally:
        await hass.async_stop(force=True)


if __name__ == "__main__":
    assert __debug__ and os.geteuid() == 65534
    assert {p.name for p in Path("/sys/class/net").iterdir()} <= {"lo"}
    sys.path.insert(0, str(CONFIG))
    if len(sys.argv) == 1:
        assert {p.name for p in CONFIG.iterdir()} == {"custom_components"}
        LAB.touch(exist_ok=False)
        (CONFIG/"configuration.yaml").write_text(
            "homeassistant:\n  time_zone: Europe/Amsterdam\ninput_select:\n  vp_mode:\n"
            f"    options: {OPTIONS!r}\n    initial: Automatisch\n")
        for stage in ("save", "load"):
            subprocess.run([sys.executable, __file__, stage], check=True)
    else:
        assert LAB.is_file() and sys.argv[1:] in (["save"], ["load"])
        with asyncio.Runner(loop_factory=create_event_loop) as loop:
            loop.run(run(sys.argv[1] == "load"))
