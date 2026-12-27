"""Exercise both control-capable and read-only VitaPower NL entries in isolated Core."""
import asyncio
from contextlib import asynccontextmanager
import importlib
from pathlib import Path
import shutil
import subprocess
import sys
from unittest.mock import patch

from homeassistant import bootstrap
from homeassistant.config_entries import ConfigEntryState, SOURCE_IMPORT, SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.runner import RuntimeConfig, create_event_loop

CONFIG = Path("/config")
DOMAIN = "alphaess_modbus_vitapower"
SERIAL = "VPTEST"
SOURCE = Path(__file__).resolve().parents[1] / "driver_nl" / DOMAIN
INSTALLER = "vitapower_setup"
WIZARD_CONFIG = CONFIG / "reader-smoke"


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


async def exercise_wizard(restart):
    """Install from the Marketplace folder alone, then let Core pair at startup."""
    from homeassistant.components import modbus

    host = "192.168.50.250"
    unit = MemoryUnit()

    @asynccontextmanager
    async def temporary(*args, **kwargs):
        yield unit

    # Patch the module *before* Core discovers either integration. Both the
    # identification probe and the permanent reader must use the in-memory bus.
    with patch.object(modbus, "async_get_temporary_unit", temporary), \
            patch.object(modbus, "async_get_unit", return_value=unit):
        hass = await bootstrap.async_setup_hass(RuntimeConfig(config_dir=str(WIZARD_CONFIG), skip_pip=True))
        assert hass is not None and not hass.config.recovery_mode
        try:
            await hass.async_start()
            await hass.async_block_till_done()
            if not restart:
                flow = await hass.config_entries.flow.async_init(INSTALLER, context={"source": SOURCE_USER})
                for step, answer in (("user", {"route": "read_only", "show_beta_releases": "yes",
                                               "auto_update_enabled": False}),
                                     ("read_only", {"host": host, "confirm": True})):
                    assert flow["type"] == FlowResultType.FORM and flow["step_id"] == step, flow
                    assert not flow.get("errors"), flow
                    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], answer)
                assert flow["type"] == FlowResultType.CREATE_ENTRY, flow
                await hass.async_block_till_done()
            setup, = hass.config_entries.async_entries(INSTALLER)
            assert setup.state == ConfigEntryState.LOADED, setup.state
            assert setup.data["read_only"] is True and setup.data["installation_mode"] == "monitor"
            assert setup.data["auto_update_enabled"] is False and setup.data["show_beta_releases"] is True
            assert (WIZARD_CONFIG / "vitapower-monitor.yaml").is_file()
            assert (WIZARD_CONFIG / "custom_components" / DOMAIN / "manifest.json").is_file()
            assert not any((WIZARD_CONFIG / name).exists() for name in ("planner", "packages", "vitapower"))
            if restart:
                # Background tasks are not covered by async_block_till_done().
                async with asyncio.timeout(45):
                    while setup.data.get("read_only_pending"):
                        await asyncio.sleep(0.1)
                await hass.async_block_till_done()
                assert not setup.data.get("read_only_error"), setup.data.get("read_only_error")
                reader, = hass.config_entries.async_entries(DOMAIN)
                assert reader.state == ConfigEntryState.LOADED and reader.source == SOURCE_IMPORT
                assert reader.data["read_only"] is True and reader.data["host"] == host
                assert reader.runtime_data.controller is None and unit.reads
                soc = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{SERIAL}_state_of_charge")
                assert soc and float(hass.states.get(soc).state) == 50
            else:
                assert setup.data["read_only_pending"] == host
                assert not hass.config_entries.async_entries(DOMAIN) and not unit.reads
        finally:
            await hass.async_stop(force=True)
    assert not unit.writes, unit.writes


async def exercise_monitor(hass, driver, module):
    """Follow the wizard import while a simulated external dispatch remains active."""
    serial = "VPMON1"
    unit = MemoryUnit(serial)
    unit.words[0x0880] = 1
    data = {"host": "reader.invalid", "port": 502, "unit_id": 85, "read_only": True}
    registry = er.async_get(hass)
    diagnostics = importlib.import_module(f"custom_components.{DOMAIN}.diagnostics")

    @asynccontextmanager
    async def temporary(*args, **kwargs):
        yield unit

    with patch.object(module, "async_get_temporary_unit", temporary), \
            patch.object(driver, "async_get_unit", return_value=unit):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_IMPORT}, data=data)
        assert result["type"] == FlowResultType.CREATE_ENTRY, result
        await hass.async_block_till_done()
        entry, = (e for e in hass.config_entries.async_entries(DOMAIN) if e.unique_id == serial)
        for soc in (50, 51):
            if soc == 51:
                unit.words[0x0102] = 510
                await hass.config_entries.async_reload(entry.entry_id)
                await hass.async_block_till_done()
            assert entry.state == ConfigEntryState.LOADED, entry.state
            assert entry.data["read_only"] is True and entry.runtime_data.controller is None
            rows = er.async_entries_for_config_entry(registry, entry.entry_id)
            assert {row.domain for row in rows} == {"sensor", "binary_sensor"}
            by_id = {row.unique_id: row.entity_id for row in rows}
            assert float(hass.states.get(by_id[f"{serial}_state_of_charge"]).state) == soc
            assert float(hass.states.get(by_id[f"{serial}_ac_power"]).state) == 0
            assert hass.states.is_state(by_id[f"{serial}_dispatch_active"], "on")
            report = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
            assert report["read_only"] is True and report["control"] is False
            assert report["modbus_calls"]["dispatch_writes"] == 0
            assert unit.reads and not unit.writes
        readings = entry.runtime_data.readings
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert readings._clock_task is None
        assert not unit.writes, unit.writes


async def exercise():
    unit = MemoryUnit()

    @asynccontextmanager
    async def temporary(*args, **kwargs):
        yield unit

    hass = await bootstrap.async_setup_hass(RuntimeConfig(config_dir=str(CONFIG), skip_pip=True))
    assert hass is not None and not hass.config.recovery_mode
    try:
        await hass.async_start()
        await hass.async_block_till_done()
        flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        assert flow["type"] == FlowResultType.FORM and flow["step_id"] == "user", flow
        driver = importlib.import_module(f"custom_components.{DOMAIN}")
        module = importlib.import_module(f"custom_components.{DOMAIN}.config_flow")
        assert Path(driver.__file__).resolve().parent == CONFIG / "custom_components" / DOMAIN
        registry = er.async_get(hass)

        def read(platform, key):
            eid = registry.async_get_entity_id(platform, DOMAIN, f"{SERIAL}_{key}")
            assert eid and hass.states.get(eid), key
            return hass.states.get(eid)

        with patch.object(module, "async_get_temporary_unit", temporary), \
                patch.object(driver, "async_get_unit", return_value=unit):
            result = await hass.config_entries.flow.async_configure(
                flow["flow_id"], {"host": "battery.invalid", "port": 502, "unit_id": 85})
            assert result["type"] == FlowResultType.CREATE_ENTRY, result
            await hass.async_block_till_done()
            entry, = hass.config_entries.async_entries(DOMAIN)
            assert entry.unique_id == SERIAL
            ids = None
            for attempt in range(2):
                if attempt:
                    await hass.config_entries.async_reload(entry.entry_id)
                    await hass.async_block_till_done()
                assert entry.state == ConfigEntryState.LOADED, entry.state
                runtime = entry.runtime_data
                assert runtime.readings.firmware.verified
                assert runtime.controller.mode == "auto" and runtime.controller.setpoint == 0
                assert read("select", "control_mode").state == "auto"
                number = read("number", "power_setpoint")
                assert float(number.state) == 0 and number.attributes["opstartbeveiliging"] == 1
                assert number.attributes["max"] == 3680
                ac = read("sensor", "ac_power")
                assert float(ac.state) == 0 and ac.attributes["vitapower_cadence"] == "ac900_soc4500"
                assert float(read("sensor", "state_of_charge").state) == 50
                assert read("binary_sensor", "dispatch_active").state == "off"
                read("sensor", "stable_efficiency")
                assert registry.async_get_entity_id("sensor", DOMAIN, f"{SERIAL}_cycle_efficiency") is None
                rows = er.async_entries_for_config_entry(registry, entry.entry_id)
                current = {r.unique_id: r.entity_id for r in rows}
                assert ids is None or current == ids, "entity IDs changed during entry reload"
                ids = current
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
        await exercise_monitor(hass, driver, module)
    finally:
        await hass.async_stop(force=True)
    assert not unit.writes, unit.writes
    print("NL driver Core onboarding, sensor cadence, profile guard, read-only import and reload passed.")


if __name__ == "__main__":
    if not (CONFIG / ".vp-nl-smoke").is_file() or (CONFIG / "configuration.yaml").exists():
        raise SystemExit("Only run in a new disposable /config marked .vp-nl-smoke")
    if sys.argv[1:] in (["install"], ["restart"]):
        with asyncio.Runner(loop_factory=create_event_loop) as runner:
            runner.run(exercise_wizard(sys.argv[1] == "restart"))
        sys.exit(0)
    WIZARD_CONFIG.mkdir()
    shutil.copytree(SOURCE.parents[1] / "custom_components" / INSTALLER,
                    WIZARD_CONFIG / "custom_components" / INSTALLER)
    (WIZARD_CONFIG / "configuration.yaml").write_text(
        "default_config:\nhomeassistant:\n  time_zone: Europe/Amsterdam\n", encoding="utf8")
    for stage in ("install", "restart"):
        subprocess.run([sys.executable, __file__, stage], check=True)
    print("Read-only wizard installation and automatic pairing after Core restart passed.")
    shutil.copytree(SOURCE, CONFIG / "custom_components" / DOMAIN)
    (CONFIG / "configuration.yaml").write_text("homeassistant:\n  time_zone: Europe/Amsterdam\n", encoding="utf8")
    with asyncio.Runner(loop_factory=create_event_loop) as runner:
        runner.run(exercise())
