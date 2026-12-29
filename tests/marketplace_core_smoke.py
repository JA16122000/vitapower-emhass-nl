"""Exercise the HACS ZIP and two separate Core processes with no network or battery."""
import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import aiohttp
import yaml
from homeassistant import bootstrap
from homeassistant.components import modbus
from homeassistant.components.frontend import DATA_EXTRA_MODULE_URL
from homeassistant.config_entries import ConfigEntryState, SOURCE_USER
from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import entity_sources
from homeassistant.helpers.template import Template
from homeassistant.runner import RuntimeConfig, create_event_loop
from public_driver_core_smoke import MemoryUnit

CONFIG = Path("/config")
MARKER = CONFIG / ".vp-marketplace-smoke"
DOMAIN = "vitapower_setup"
COMPONENT = CONFIG / "custom_components" / DOMAIN
BASE_URL = "/vitapower_setup/static"
CARD_URL = BASE_URL + "/vitapower-plan-card.js"
HTTP = "http://127.0.0.1:8123"
RENAMED = "sensor.smoke_renamed_panel"
EXAMPLES = {"planner/config.example.json": b"{}\n", "vitapower/leveranciers.yaml": b"- Test\n",
            **{f"vitapower/{key}.yaml": b"{}\n" for key in
               ("hardware", "meters", "prijsbronnen", "marktcontract", "tibber")}}


def check_owner_files(guided):
    """The smoke fixture is the only party that may place the user's own examples."""
    for path in ("packages", "www/vitapower-plan-card.js", "www/vitapower-hulp", "custom_templates",
                 "vitapower-dashboard.yaml", "vitapower-monitor.yaml", "planner/config.json",
                 "custom_components/alphaess_modbus_vitapower"):
        assert not (CONFIG / path).exists(), path
    assert not (COMPONENT / "bundle.zip").exists()
    assert not (COMPONENT / "driver/manifest.json").exists()
    if not guided:
        assert not (CONFIG / "vitapower").exists() and not (CONFIG / "planner").exists()
    else:
        actual = {str(path.relative_to(CONFIG)): path.read_bytes() for d in ("vitapower", "planner")
                  for path in (CONFIG / d).rglob("*") if path.is_file()}
        assert actual == EXAMPLES, actual.keys()


def supply_examples():
    """Simulate the owner supplying small input files, with no YAML installation or credentials."""
    check_owner_files(False)
    for name, data in EXAMPLES.items():
        path = CONFIG / name
        path.parent.mkdir(exist_ok=True)
        with path.open("xb") as stream:
            stream.write(data)


async def install(hass, route):
    assert not hass.config_entries.async_entries(DOMAIN)
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert flow["type"] == FlowResultType.FORM and flow["step_id"] == "user", flow
    configure = hass.config_entries.flow.async_configure
    flow = await configure(flow["flow_id"], {"route": route})
    assert flow["type"] == FlowResultType.FORM and flow["step_id"] == "install", flow
    instructions = flow["description_placeholders"]["yaml"]
    assert "vitapower-accu" in instructions and "extra_module_url" not in instructions
    assert ("!include" in instructions) == (route == "guided")
    flow = await configure(flow["flow_id"], {"confirm": True})
    if route == "guided":
        assert flow["step_id"] == "install" and flow["errors"]["base"] == "manual_files", flow
        await hass.async_add_executor_job(supply_examples)
        flow = await configure(flow["flow_id"], {"confirm": True})
        assert flow["step_id"] == "driver" and not flow.get("errors"), flow
        flow = await configure(flow["flow_id"], {"host": "192.168.50.250", "confirm": True})
    assert flow["type"] == FlowResultType.CREATE_ENTRY, flow
    await hass.async_block_till_done()


def check_monitor_templates(hass, views):
    """Render the delivered cards using HA's real Jinja environment and stock entity metadata."""
    cards = {card["title"]: card["content"] for card in views[0]["cards"]}
    diagnostics = Template(cards["Installatie"], hass).async_render(parse_result=False)
    status = hass.states.get("sensor.vp_installatiestatus")
    assert status.state.capitalize() in diagnostics, diagnostics

    measurements = Template(cards["Metingen"], hass)
    assert "Hier verschijnen metingen" in measurements.async_render(parse_result=False)
    # Only the incoming telemetry is synthetic. Model a renamed stock power sensor
    # alongside the driver's text/status sensors and a sensor belonging to another integration.
    fixtures = (
        ("sensor.renamed_battery_meter", DOMAIN, "654",
         {"friendly_name": "Renamed battery meter", "device_class": "power", "unit_of_measurement": "W"}),
        ("sensor.battery_note", DOMAIN, "test-status", {}),
        ("sensor.other_meter", "unrelated", "987", {"device_class": "power", "unit_of_measurement": "W"}),
    )
    sources = entity_sources(hass)
    try:
        for entity_id, domain, value, attrs in fixtures:
            sources[entity_id] = {"domain": domain}
            hass.states.async_set(entity_id, value, attrs)
        report = measurements.async_render(parse_result=False)
        assert "Renamed battery meter" in report and "654 W" in report, report
        assert "test-status" not in report and "987" not in report and "Hier verschijnen metingen" not in report
    finally:
        for entity_id, *_ in fixtures:
            sources.pop(entity_id, None)
            hass.states.async_remove(entity_id)


def check_observation_entities(hass, entry):
    registry = er.async_get(hass)
    rows = er.async_entries_for_config_entry(registry, entry.entry_id)
    assert not any(row.domain in ("switch", "update") for row in rows), rows
    assert "release_updater" not in entry.runtime_data
    keys = {"ac_power_w", "soc_pct", "soh_pct", "charge_room_w", "discharge_room_w",
            "app_charge_w", "reason", "planned_w", "estimated_price_band"}
    device_ids = set()
    for key in keys:
        entity = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_observation_{key}")
        row = registry.async_get(entity) if entity else None
        assert row is not None and row.platform == DOMAIN and row.config_entry_id == entry.entry_id, key
        assert row.translation_key == key and row.device_id, row
        device_ids.add(row.device_id)
        state = hass.states.get(entity)
        expected = "missing_or_stale_measurement" if key == "reason" else "unavailable"
        assert state is not None and state.state == expected, (key, state)
    assert len(device_ids) == 1, device_ids
    status = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_installation_status")
    assert registry.async_get(status).device_id is None


async def compare_configured_observations(hass, entry):
    """Run the user-facing observations form against synthetic meters in offline Core."""
    values = {"grid": (0, "W"), "current": (2, "A"), "voltage": (230, "V"),
              "battery": (-100, "W"), "soc": (52, "%"), "soh": (96, "%"), "plan": (300, "W")}
    sources = {key: "sensor.smoke_source_" + key for key in (*values, "prices")}
    for key, (value, unit) in values.items():
        hass.states.async_set(sources[key], str(value), {"unit_of_measurement": unit})
    quarter = int(datetime.now(UTC).timestamp()) // 900 * 900
    def stamp(seconds):
        return datetime.fromtimestamp(seconds, UTC).isoformat()
    prices = [{"start": stamp(t), "end": stamp(t + 900), "price": -0.01}
              for t in (quarter, quarter + 900)]
    hass.states.async_set(sources["prices"], "ok", {"slots": prices})
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id})
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {"route": "observations"})
    assert flow["step_id"] == "observations", flow
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {
        **sources, "limit_a": 20, "charge_w": 2000, "discharge_w": 2100,
        "max_age_s": 120, "low_pct": 30, "high_pct": 30,
        "reverse_grid": False, "reverse_plan": False, "reverse_battery": False})
    assert flow["type"] == FlowResultType.ABORT and not flow.get("errors"), flow
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    expected = {"ac_power_w": -100, "soc_pct": 52, "soh_pct": 96, "charge_room_w": 2000,
                "discharge_room_w": 2100, "app_charge_w": 100, "planned_w": 300,
                "reason": "within_limits", "estimated_price_band": "negative"}
    for key, value in expected.items():
        eid = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_observation_{key}")
        state = hass.states.get(eid)
        assert state is not None, key
        actual = float(state.state) if isinstance(value, int) else state.state
        assert actual == value, (key, state.state, value)


async def check_frontend(hass, entry, guided):
    """Confirm only bundled assets are served, even without a user dashboard."""
    card = COMPONENT / "www/vitapower-plan-card.js"
    revision = sha256(await hass.async_add_executor_job(card.read_bytes)).hexdigest()[:16]
    modules = hass.data[DATA_EXTRA_MODULE_URL].urls
    url = f"{CARD_URL}?vp_rev={revision}"
    assert [u for u in modules if u.startswith(CARD_URL)] == [url], modules
    assert not any("/local/vitapower" in u for u in modules)
    assert entry.runtime_data["frontend_revision"] == revision
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as client:
        async with client.get(HTTP + url) as response:
            assert response.status == 200 and "javascript" in response.content_type, response
            js = await response.read()
            assert sha256(js).hexdigest()[:16] == revision
            assert b'marketplace/repository' not in js and b'customElements.define("vitapower-plan-card"' in js
            assert b'customElements.define("vitapower-bediening"' in js
        async with client.get(HTTP + BASE_URL + "/vitapower-hulp/index.html") as response:
            assert response.status == 200 and "VitaPower" in await response.text()
        example = "vitapower-dashboard.yaml" if guided else "vitapower-monitor.yaml"
        async with client.get(HTTP + BASE_URL + "/vitapower-hulp/" + example) as response:
            assert response.status == 200
            dashboard = yaml.safe_load(await response.read())
            content = json.dumps(dashboard["views"])
            if guided:
                assert "sensor.vp_installatiestatus" in content and "custom:vitapower-plan-card" in content
            else:
                assert "custom:" not in content and "perform-action" not in content
                check_monitor_templates(hass, dashboard["views"])


async def check_panel(hass, entry, guided, restart):
    registry = er.async_get(hass)
    panel_key = f"{entry.entry_id}_bediening"
    panel = registry.async_get_entity_id("sensor", DOMAIN, panel_key)
    assert hass.services.has_service(DOMAIN, "opdracht") == guided
    if not guided:
        assert panel is None and not hass.states.get("sensor.vp_bediening")
        return
    if not restart:
        assert panel == "sensor.vp_bediening", panel
        registry.async_update_entity(panel, new_entity_id=RENAMED)
        await hass.async_block_till_done()
    assert registry.async_get_entity_id("sensor", DOMAIN, panel_key) == RENAMED
    row = registry.async_get(RENAMED)
    assert row.config_entry_id == entry.entry_id and row.platform == DOMAIN and not row.disabled_by
    state = hass.states.get(RENAMED)
    assert state is not None and state.attributes["vitapower_panel"] is True, state
    data = state.attributes
    assert data["package_version"] == entry.runtime_data["package_version"]
    assert data["vitapower_graph_revision"] == entry.runtime_data["frontend_revision"]
    assert data["active"] is False and data["enabled"] is False and data["recovery_w"] == 0
    assert data["configured_pct"] == 10
    assert (data["peak_floor_pct"], data["peak_resume_pct"]) == (20, 21)
    try:
        await hass.services.async_call(DOMAIN, "opdracht", {
            "action":"start", "kind":"charge", "source":"mixed", "power_w":800, "minutes":2
        }, blocking=True)
    except HomeAssistantError:
        pass
    else:
        raise AssertionError("A disarmed installation accepted a temporary operation")
    await asyncio.sleep(1.2)
    assert not hass.states.get(RENAMED).attributes["active"]
    assert not hass.states.get("sensor.vp_bediening"), "The panel recreated an old entity ID"


async def exercise(route, restart):
    guided = route == "guided"
    unit = MemoryUnit()

    @asynccontextmanager
    async def temporary(*args, **kwargs):
        yield unit

    calls = []

    @callback
    def capture(event):
        service = event.data["domain"], event.data["service"]
        if service in {("number", "set_value"), ("select", "select_option"), ("update", "install"),
                       ("homeassistant", "restart"), ("homeassistant", "stop")}:
            calls.append(service)

    with patch.object(modbus, "async_get_temporary_unit", temporary), \
            patch.object(modbus, "async_get_unit", return_value=unit):
        hass = await bootstrap.async_setup_hass(RuntimeConfig(config_dir=str(CONFIG), skip_pip=True))
        assert hass is not None and not hass.config.recovery_mode, "Core entered recovery mode"
        hass.bus.async_listen(EVENT_CALL_SERVICE, capture)
        try:
            await hass.async_start()
            await hass.async_block_till_done()
            assert hass.config.location_name == "Marketplace testhuis"
            if not restart:
                await install(hass, route)
            entry, = hass.config_entries.async_entries(DOMAIN)
            assert entry.state == ConfigEntryState.LOADED, entry.state
            assert entry.data["installation_mode"] == route, entry.data.keys()
            assert bool(unit.reads) == guided and not unit.writes
            assert not hass.config_entries.async_entries("alphaess_modbus_vitapower")
            check_observation_entities(hass, entry)
            assert not hass.states.get("input_boolean.vp_control_enabled")
            assert not hass.states.get("automation.vp_regulate")
            assert hass.states.get("sensor.vp_installatiestatus").attributes["checks"]
            await check_panel(hass, entry, guided, restart)
            await check_frontend(hass, entry, guided)
            if restart:
                assert entry.entry_id == (await hass.async_add_executor_job(MARKER.read_text)).strip()
                await compare_configured_observations(hass, entry)
                assert entry.state == ConfigEntryState.LOADED
                assert hass.services.has_service(DOMAIN, "opdracht") == guided
                assert bool(hass.states.get(RENAMED)) == guided
                assert await hass.config_entries.async_unload(entry.entry_id)
                assert not hass.services.has_service(DOMAIN, "opdracht")
                assert not any(url.startswith(CARD_URL) for url in hass.data[DATA_EXTRA_MODULE_URL].urls)
            else:
                await hass.async_add_executor_job(MARKER.write_text, entry.entry_id)
        finally:
            await hass.async_stop(force=True)
    assert not calls and not unit.writes, (calls, unit.writes)


if __name__ == "__main__":
    if (not MARKER.is_file() or not (COMPONENT / "manifest.json").is_file()
            or sys.argv[1:2] not in (["guided"], ["monitor"])):
        sys.exit("Requires the CI disposable /config and the guided or monitor route.")
    config = CONFIG / "configuration.yaml"
    before = config.read_bytes()
    if len(sys.argv) == 2:
        assert not (CONFIG / ".storage/core.config_entries").exists() and not MARKER.read_bytes()
        assert {p.name for p in (CONFIG / "custom_components").iterdir()} == {DOMAIN}
        check_owner_files(False)
        for stage in ("install", "restart"):
            subprocess.run([sys.executable, __file__, sys.argv[1], stage], check=True)
        print(f"HACS {sys.argv[1]} installation and Core restart passed.")
    elif sys.argv[2:] in (["install"], ["restart"]):
        with asyncio.Runner(loop_factory=create_event_loop) as runner:
            runner.run(exercise(sys.argv[1], sys.argv[2] == "restart"))
    else:
        sys.exit("Unexpected arguments.")
    assert before == config.read_bytes(), "configuration.yaml was modified"
    check_owner_files(sys.argv[1] == "guided")
