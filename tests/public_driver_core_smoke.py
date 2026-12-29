"""Validate the shipped single-entry package in disposable, network-isolated HA Core."""
import asyncio
from contextlib import asynccontextmanager
import importlib
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from homeassistant import bootstrap
from homeassistant.config_entries import ConfigEntryState, SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.runner import RuntimeConfig, create_event_loop

CONFIG = Path("/config")
DOMAIN = "vitapower_setup"
SERIAL = "VPTEST"
COMPONENT = CONFIG / "custom_components" / DOMAIN
LEGACY = "alphaess_modbus_vitapower"
HOST = "192.168.50.250"


class MemoryUnit:
    """Synthetic register data, no TCP client. Every attempted write is a failure."""

    connected = True

    def __init__(self, serial=SERIAL):
        self.reads = []
        self.writes = []
        self.words = {
            0x074B: 1, 0x074C: 2, 0x074D: 3,
            0x0100: 512, 0x0102: 500, 0x0115: 105, 0x0118: 4, 0x0119: 160,
            0x011B: 980, 0x012C: 3680, 0x012D: 3680,
            0x0400: 2300, 0x041C: 5000, 0x0440: 1,
            0x0850: 10, 0x0855: 100, 0x0882: 32000,
        }
        for address, data in ((0x0743, serial), (0x0640, "V1.02.003"), (0x0645, "V2.03.004")):
            raw = data.encode("ascii") + b"\0"
            for i in range(0, len(raw)-1, 2):
                self.words[address + i // 2] = int.from_bytes(raw[i:i+2], "big")

    def require_connect_delay(self, seconds):
        assert seconds >= 1

    def set_message_spacing(self, seconds):
        assert seconds >= .120

    async def read_holding_registers(self, address, count):
        self.reads.append((address, count))
        return [self.words.get(i, 0) for i in range(address, address + count)]

    async def write_registers(self, address, words):
        self.writes.append((address, words))
        raise AssertionError("Unconfigured Core may never write")


async def install_monitor(hass):
    """Manual onboarding exercises the real wizard while external dispatch is active."""
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    for step, answer in (("user", {"route": "read_only"}),
                         ("read_only", {"host": HOST, "confirm": True})):
        assert flow["type"] == FlowResultType.FORM and flow["step_id"] == step, flow
        assert not flow.get("errors"), flow
        flow = await hass.config_entries.flow.async_configure(flow["flow_id"], answer)
    assert flow["type"] == FlowResultType.CREATE_ENTRY, flow
    await hass.async_block_till_done()


async def exercise(restart):
    from homeassistant.components import modbus

    unit = MemoryUnit()
    unit.words[0x0880] = 1
    probes = []

    @asynccontextmanager
    async def temporary(*args, **kwargs):
        probes.append(True)
        yield unit

    # Install both mocks before Core can discover or import the integration.
    with patch.object(modbus, "async_get_temporary_unit", temporary), \
            patch.object(modbus, "async_get_unit", return_value=unit):
        hass = await bootstrap.async_setup_hass(RuntimeConfig(config_dir=str(CONFIG), skip_pip=True))
        assert hass is not None and not hass.config.recovery_mode
        try:
            await hass.async_start()
            await hass.async_block_till_done()
            if not restart:
                await install_monitor(hass)
            entry, = hass.config_entries.async_entries(DOMAIN)
            assert not hass.config_entries.async_entries(LEGACY)
            assert entry.unique_id == DOMAIN
            assert entry.data["driver"] == dict(
                host=HOST, port=502, unit_id=85, serial=SERIAL, read_only=True)
            assert entry.data["read_only"] and entry.data["installation_mode"] == "monitor"
            assert not {"auto_update_enabled", "show_beta_releases"}.intersection(entry.data)
            assert probes == ([] if restart else [True])
            registry = er.async_get(hass)
            integration = importlib.import_module(f"custom_components.{DOMAIN}")
            assert Path(integration.__file__).resolve().parent == COMPONENT
            diagnostics = importlib.import_module(f"custom_components.{DOMAIN}.diagnostics")

            def read(domain, key):
                eid = registry.async_get_entity_id(domain, DOMAIN, f"{SERIAL}_{key}")
                assert eid and hass.states.get(eid), key
                return hass.states.get(eid)

            previous = None
            for soc in (50, 51):
                if soc == 51:
                    unit.words[0x0102] = 510
                    await hass.config_entries.async_reload(entry.entry_id)
                    await hass.async_block_till_done()
                assert entry.state == ConfigEntryState.LOADED, entry.state
                runtime = entry.runtime_data["driver"]
                assert runtime.controller is None
                assert not hasattr(runtime.readings.device.modbus_unit, "submit")
                rows = er.async_entries_for_config_entry(registry, entry.entry_id)
                assert {row.domain for row in rows} == {"sensor", "binary_sensor"}
                current = {row.unique_id: row.entity_id for row in rows}
                assert previous is None or current == previous
                previous = current
                assert float(read("sensor", "state_of_charge").state) == soc
                assert float(read("sensor", "ac_power").state) == 0
                assert read("binary_sensor", "dispatch_active").state == "on"
                report = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
                assert report["read_only"] and not report["control"]
                assert report["modbus_calls"]["dispatch_writes"] == 0
                assert unit.reads and not unit.writes

            if restart:
                # Deliberately inject a writable test fixture after unloading the
                # monitor. No real setup is reconfigured and no profile confirmed.
                assert await hass.config_entries.async_unload(entry.entry_id)
                assert runtime.readings._clock_task is None
                unit.words[0x0880] = 0
                data = {**entry.data, "installation_mode":"guided", "read_only":False,
                        "driver":dict(entry.data["driver"], read_only=False)}
                hass.config_entries.async_update_entry(entry, data=data)
                await hass.config_entries.async_setup(entry.entry_id)
                await hass.async_block_till_done()
                for attempt in range(2):
                    if attempt:
                        await hass.config_entries.async_reload(entry.entry_id)
                        await hass.async_block_till_done()
                    assert entry.state == ConfigEntryState.LOADED, entry.state
                    runtime = entry.runtime_data["driver"]
                    assert runtime.readings.firmware.verified
                    assert runtime.controller.mode == "auto" and runtime.controller.setpoint == 0
                    assert read("select", "control_mode").state == "auto"
                    number = read("number", "power_setpoint")
                    assert float(number.state) == 0 and number.attributes["opstartbeveiliging"] == 1
                    assert number.attributes["max"] == 3680
                    ac = read("sensor", "ac_power")
                    assert float(ac.state) == 0 and ac.attributes["vitapower_cadence"] == "ac900_soc4500"
                    assert read("binary_sensor", "dispatch_active").state == "off"
                    read("sensor", "stable_efficiency")
                    rows = er.async_entries_for_config_entry(registry, entry.entry_id)
                    assert all(r.platform == DOMAIN and r.domain != "update" for r in rows)
                    current = {r.unique_id:r.entity_id for r in rows}
                    assert all(current.get(k) == v for k, v in previous.items())
                    previous = current
                    panel = current[f"{entry.entry_id}_bediening"]
                    assert hass.states.get(panel).attributes["vitapower_panel"] is True
                    try:
                        await runtime.controller.async_set_setpoint(10)
                    except HomeAssistantError:
                        pass
                    else:
                        raise AssertionError("A power grant was accepted without a confirmed profile")
                    assert not unit.writes
                    start = len(unit.reads)
                    await asyncio.sleep(2.4)
                    assert any(addr == 0x0400 for addr, _ in unit.reads[start:]), unit.reads[start:]
                assert await hass.config_entries.async_unload(entry.entry_id)
                assert runtime.readings._clock_task is None
                assert f"{DOMAIN}_modbus_owner" not in hass.data
        finally:
            await hass.async_stop(force=True)
    assert not unit.writes, unit.writes


if __name__ == "__main__":
    if (not (CONFIG / ".vp-nl-smoke").is_file() or not (COMPONENT / "manifest.json").is_file()
            or not (CONFIG / "configuration.yaml").is_file()
            or (COMPONENT / "driver" / "manifest.json").exists()):
        raise SystemExit("Only run against the packaged release in a disposable marked /config")
    before = (CONFIG / "configuration.yaml").read_bytes()
    if sys.argv[1:] in (["install"], ["restart"]):
        with asyncio.Runner(loop_factory=create_event_loop) as runner:
            runner.run(exercise(sys.argv[1] == "restart"))
    else:
        if (CONFIG / ".storage" / "core.config_entries").exists():
            raise SystemExit("Expected a new empty smoke-test installation")
        for stage in ("install", "restart"):
            subprocess.run([sys.executable, __file__, stage], check=True)
        print("Embedded NL driver, read-only wizard, Core restart and guarded startup passed.")
    assert before == (CONFIG / "configuration.yaml").read_bytes()
    for extra in ("packages", "planner", "vitapower", "vitapower-monitor.yaml",
                  "www/vitapower-plan-card.js", "www/vitapower-hulp", f"custom_components/{LEGACY}"):
        assert not (CONFIG / extra).exists(), extra
