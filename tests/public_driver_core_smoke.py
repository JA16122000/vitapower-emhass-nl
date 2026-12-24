"""Load the actual VitaPower NL integration twice in an isolated Home Assistant Core."""
import asyncio
from contextlib import asynccontextmanager
import importlib
from pathlib import Path
import shutil
from unittest.mock import patch

from homeassistant import bootstrap
from homeassistant.config_entries import ConfigEntryState, SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.runner import RuntimeConfig, create_event_loop

CONFIG = Path("/config")
DOMAIN = "alphaess_modbus_vitapower"
SERIAL = "VPTEST"
SOURCE = Path(__file__).resolve().parents[1] / "driver_nl" / DOMAIN


class MemoryUnit:
    """Synthetic register data, no TCP client. Every attempted write is a failure."""

    connected = True

    def __init__(self):
        self.reads = []
        self.writes = []
        self.words = {
            0x074B: 1, 0x074C: 2, 0x074D: 3,
            0x0100: 512, 0x0102: 500, 0x0115: 105, 0x0118: 4, 0x0119: 160,
            0x011B: 980, 0x012C: 3680, 0x012D: 3680,
            0x0400: 2300, 0x041C: 5000, 0x0440: 1,
            0x0850: 10, 0x0855: 100, 0x0882: 32000,
        }
        for address, data in ((0x0743, SERIAL), (0x0640, "V1.02.003"), (0x0645, "V2.03.004")):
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
    finally:
        await hass.async_stop(force=True)
    assert not unit.writes, unit.writes
    print("NL driver Core onboarding, sensor cadence, profile guard and reload passed.")


if __name__ == "__main__":
    if not (CONFIG / ".vp-nl-smoke").is_file() or (CONFIG / "configuration.yaml").exists():
        raise SystemExit("Only run in a new disposable /config marked .vp-nl-smoke")
    shutil.copytree(SOURCE, CONFIG / "custom_components" / DOMAIN)
    (CONFIG / "configuration.yaml").write_text("homeassistant:\n  time_zone: Europe/Amsterdam\n", encoding="utf8")
    with asyncio.Runner(loop_factory=create_event_loop) as runner:
        runner.run(exercise())
