"""Exercise the Marketplace install on a fresh, offline, disposable HA Core."""
import asyncio
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import aiohttp
from homeassistant import bootstrap
from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.config_entries import ConfigEntryState, SOURCE_USER
from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.entity import entity_sources
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.template import Template
from homeassistant.runner import RuntimeConfig, create_event_loop

CONFIG = Path("/config")
MARKER = CONFIG / ".vp-marketplace-smoke"
DOMAIN = "vitapower_setup"
DASHBOARD = "vitapower-accu"
CARD_URL = "/local/vitapower-plan-card.js"
HTTP = "http://127.0.0.1:8123"
LIMITS = ("main_limit_a", "branch_limit_a", "charge_limit_w", "discharge_limit_w")


async def install(hass, route):
    assert not hass.config_entries.async_entries(DOMAIN)
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    for step, answer in (
        ("user", {"route": route, "show_beta_releases": "yes" if route == "monitor" else "no"}),
        ("install", {"confirm": True}),
        ("installed", {"next": "finish"}),
    ):
        assert flow["type"] == FlowResultType.FORM and flow["step_id"] == step, (step, flow)
        assert not flow.get("errors"), (step, flow["errors"])
        flow = await hass.config_entries.flow.async_configure(flow["flow_id"], answer)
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
        ("sensor.renamed_battery_meter", "alphaess_modbus_vitapower", "654",
         {"friendly_name": "Renamed battery meter", "device_class": "power", "unit_of_measurement": "W"}),
        ("sensor.battery_note", "alphaess_modbus_vitapower", "test-status", {}),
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
    assert len(rows) == 14, [(row.entity_id, row.unique_id) for row in rows]
    switch = registry.async_get_entity_id("switch", DOMAIN, f"{entry.entry_id}_automatic_updates")
    assert switch and hass.states.is_state(switch, "on")
    visibility = registry.async_get_entity_id("switch", DOMAIN, f"{entry.entry_id}_show_beta_releases")
    assert visibility and hass.states.is_state(
        visibility, "on" if entry.data["installation_mode"] == "monitor" else "off")
    assert registry.async_get_entity_id("update", DOMAIN, f"{entry.entry_id}_beta_release")
    assert registry.async_get_entity_id("update", DOMAIN, f"{entry.entry_id}_complete_release")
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


def check_profile_lookup_with_update_entities(hass, entry):
    """The genuine registry also contains the standalone switch/update entities."""
    entity = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_installation_status")
    status = hass.states.get(entity)
    template = Template("{% from 'vitapower_control.jinja' import profile_confirmed %}"
                        "{{ (profile_confirmed|as_function)('fixed_8',as_timestamp(now())) }}",hass)
    try:
        hass.states.async_set(entity,"proefbedrijf",{**status.attributes,"confirmed_profile":"fixed_8"})
        assert template.async_render() is True, "Standalone update entities blocked the profile"
        hass.states.async_set(entity,"wachten",{**status.attributes,"confirmed_profile":None})
        assert template.async_render() is False, "Pending profile change must still block dispatch"
    finally:
        hass.states.async_set(entity,status.state,status.attributes)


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


async def check_ev_priority_form(hass, entry):
    """Use the real reconfigure flow and selectors without a battery or an EV connection."""
    from custom_components.vitapower_setup.setup_files import apply_settings

    assert "ev_priority" not in entry.data
    await hass.async_add_executor_job(apply_settings, CONFIG, {"installation_profile": "fixed_8"})
    session = "binary_sensor.smoke_ev_session"
    power = "sensor.smoke_ev_on_battery_phase"
    hass.states.async_set(session, "on")
    hass.states.async_set(power, "2.75", {"unit_of_measurement": "kW"})
    for enabled in (True, False):
        flow = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id})
        flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {"route": "ev_priority"})
        assert flow["step_id"] == "ev_priority" and not flow.get("errors"), flow
        inputs = {"enabled": enabled, "session": session, "power": power,
                  "max_a": 16.0, "margin_a": 3.0, "confirm": False}
        if enabled:
            flow = await hass.config_entries.flow.async_configure(flow["flow_id"], inputs)
            assert flow["errors"].get("confirm") == "ev_confirm", flow
            inputs["confirm"] = True
        flow = await hass.config_entries.flow.async_configure(flow["flow_id"], inputs)
        assert flow["type"] == FlowResultType.ABORT and not flow.get("errors"), flow
        await hass.async_block_till_done()
        config = entry.data["ev_priority"]
        assert config["enabled"] is enabled and config["power"] == power
        assert type(config["max_a"]) is int and type(config["margin_a"]) is int
        panel = hass.states.get("sensor.vp_bediening")
        assert panel is not None and panel.attributes.get("ev_enabled", False) is enabled
        assert hass.states.is_state("input_boolean.vp_control_enabled", "off")


async def frontend(hass, guided):
    """Use the same dashboard and HTTP requests as a signed-in HA frontend."""
    user = await hass.auth.async_create_user("Marketplace test", group_ids=[GROUP_ID_ADMIN])
    refresh = await hass.auth.async_create_refresh_token(user, client_id=HTTP + "/")
    token = hass.auth.async_create_access_token(refresh)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as client:
        async with client.ws_connect(HTTP + "/api/websocket") as socket:
            assert (await socket.receive_json())["type"] == "auth_required"
            await socket.send_json({"type": "auth", "access_token": token})
            assert (await socket.receive_json())["type"] == "auth_ok"
            await socket.send_json({"id": 1, "type": "get_panels"})
            panels = await socket.receive_json()
            assert panels["success"] and DASHBOARD in panels["result"], panels
            await socket.send_json({"id": 2, "type": "lovelace/config", "url_path": DASHBOARD})
            dashboard = await socket.receive_json()
            assert dashboard["success"], dashboard
            content = json.dumps(dashboard["result"]["views"])
            if guided:
                assert "sensor.vp_installatiestatus" in content and "custom:vitapower-plan-card" in content
            else:
                assert "integration_entities('vitapower_setup')" in content
                assert "custom:" not in content and "perform-action" not in content
                check_monitor_templates(hass, dashboard["result"]["views"])

        # Verify Core registered the module and its HTTP handler can actually serve it.
        from homeassistant.components.frontend import DATA_EXTRA_MODULE_URL

        modules = [url for url in hass.data[DATA_EXTRA_MODULE_URL].urls if url.split("?")[0] == CARD_URL]
        if guided:
            revision = sha256((CONFIG / "www/vitapower-plan-card.js").read_bytes()).hexdigest()[:16]
            assert modules == [f"{CARD_URL}?vp_rev={revision}"]
            entry, = hass.config_entries.async_entries(DOMAIN)
            update_id = er.async_get(hass).async_get_entity_id("update",DOMAIN,f"{entry.entry_id}_complete_release")
            assert hass.states.get(update_id).attributes["vitapower_graph_revision"] == revision
            async with client.get(HTTP + modules[0]) as response:
                assert response.status == 200 and "javascript" in response.content_type, response
                served = await response.read()
                assert sha256(served).hexdigest()[:16] == revision, "HTTP served a different graph version"
                assert b'customElements.define("vitapower-plan-card"' in served
                assert b'requestGraphReload' in served
                assert b'packageVersion' in served and b'driverVersion' in served
            # Replay a stale card registration on the same running, disposable
            # Core. The index and the live update entity must both follow it.
            from homeassistant.components import frontend as ha_frontend
            from custom_components.vitapower_setup.release_files import CARD_PATH
            from custom_components.vitapower_setup.marketplace_config import CONFIG as CONFIG_FILE

            manager = entry.runtime_data["release_updater"]
            previous = "0123456789abcdef"
            old_url = CARD_URL + "?vp_rev=" + previous
            original = hass.data[DATA_EXTRA_MODULE_URL].urls
            ha_frontend.remove_extra_js_url(hass, modules[0])
            ha_frontend.add_extra_js_url(hass, old_url)
            entry.runtime_data["frontend_revision"] = previous
            manager.save()
            assert hass.states.get(update_id).attributes["vitapower_graph_revision"] == previous
            # The CI config has no interactive onboarding session.
            with patch.object(ha_frontend.onboarding, "async_is_onboarded", return_value=True):
                async with client.get(HTTP + "/") as response:
                    assert response.status == 200 and old_url in await response.text()
                assert manager.activate_static_files({
                    "changed": [CONFIG_FILE, CARD_PATH, "www/vitapower-hulp/index.html"],
                    "module_change": (old_url, modules[0], previous, revision)})
                manager.save()
                assert hass.data[DATA_EXTRA_MODULE_URL].urls == original
                assert hass.states.get(update_id).attributes["vitapower_graph_revision"] == revision
                async with client.get(HTTP + "/") as response:
                    index = await response.text()
                    assert response.status == 200 and modules[0] in index and old_url not in index
                async with client.get(HTTP + modules[0]) as response:
                    assert response.status == 200 and await response.read() == served
        else:
            assert not modules


async def check_complete_release_entity(hass, entry):
    """Install an identical monitor payload through HA's genuine update service."""
    manager = entry.runtime_data["release_updater"]
    async with manager.lock:
        pass
    if "b" in manager.running_version:
        # Never present a running beta as a stable release, even in offline CI.
        await check_beta_confirmation(hass, entry)
        return
    async def local_release():
        manager.latest = {"tag_name": manager.running_version, "prerelease": False, "draft": False,
                          "published_at": "2027-01-01T00:00:00Z"}
    manager.fetch_latest = local_release
    await local_release()
    from custom_components.vitapower_setup.update import CompleteRelease, UpdateEntityFeature
    dialog = CompleteRelease(manager)
    assert UpdateEntityFeature.RELEASE_NOTES in dialog.supported_features
    assert await dialog.async_release_notes() is None
    manager.latest["body"] = "## VitaPower NL\n\nVolledige tekst bij deze versie."
    assert await dialog.async_release_notes() == manager.latest["body"]
    manager.save()
    entity = er.async_get(hass).async_get_entity_id("update", DOMAIN, f"{entry.entry_id}_complete_release")
    assert hass.states.is_state(entity, "on"), hass.states.get(entity)
    await hass.services.async_call("update", "install", {"entity_id": entity}, blocking=True)
    assert not manager.error and not manager.pending, manager.error
    assert entry.data["release_update_applied"] == manager.running_version
    assert hass.states.is_state(entity, "off"), hass.states.get(entity)
    await check_beta_confirmation(hass, entry)


async def check_beta_confirmation(hass, entry):
    """A visible beta needs a version-specific confirmation, even with automatic updates on."""
    from custom_components.vitapower_setup.update import UpdateEntityFeature
    manager = entry.runtime_data["release_updater"]
    before = entry.data.get("release_update_applied")
    year = max(2027, int(manager.running_version.split(".")[0]) + 1)
    version = f"{year}.1.0b1"
    beta_id = er.async_get(hass).async_get_entity_id("update", DOMAIN, f"{entry.entry_id}_beta_release")
    manager.beta = {"tag_name": version, "prerelease": True, "body": "Simulated beta",
                    "draft": False, "published_at": f"{year}-01-01T00:00:00Z"}
    manager.save()
    beta = hass.states.get(beta_id)
    assert beta and beta.attributes["latest_version"] == version, beta
    assert not beta.attributes["supported_features"] & UpdateEntityFeature.INSTALL
    assert beta.attributes["supported_features"] & UpdateEntityFeature.RELEASE_NOTES
    entity = er.async_get(hass).async_get_entity_id("update", DOMAIN, f"{entry.entry_id}_complete_release")
    assert hass.states.get(entity).attributes.get("latest_version") != version
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id})
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {"route": "install_beta"})
    assert flow["step_id"] == "install_beta", flow
    assert flow["description_placeholders"]["version"] == version
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {"confirm": False})
    assert flow["type"] == FlowResultType.ABORT and flow["reason"] == "beta_cancelled", flow
    assert not manager.pending and entry.data.get("release_update_applied") == before


async def exercise(route, restart):
    guided = route == "guided"
    if not restart:
        assert {p.name for p in (CONFIG / "custom_components").iterdir()} == {DOMAIN}
        for name in ("packages", "planner", "vitapower", "www", "vitapower-dashboard.yaml"):
            assert not (CONFIG / name).exists(), name

    hass = await bootstrap.async_setup_hass(RuntimeConfig(config_dir=str(CONFIG), skip_pip=True))
    assert hass is not None and not hass.config.recovery_mode, "Core entered recovery mode"
    writes = []

    @callback
    def capture(event):
        service = event.data["domain"], event.data["service"]
        if service in {("number", "set_value"), ("select", "select_option")}:
            writes.append(service)

    hass.bus.async_listen(EVENT_CALL_SERVICE, capture)
    try:
        await hass.async_start()
        await hass.async_block_till_done()
        assert hass.config.location_name == "Marketplace testhuis"
        if not restart:
            await install(hass, route)
        entry, = hass.config_entries.async_entries(DOMAIN)
        assert entry.state == ConfigEntryState.LOADED, entry.state
        assert entry.data.get("installation_mode") == route, entry.data.keys()
        check_observation_entities(hass, entry)
        assert hass.services.has_service(DOMAIN, "opdracht") == guided
        panel = hass.states.get("sensor.vp_bediening")
        if guided:
            from homeassistant.exceptions import HomeAssistantError
            assert panel is not None and panel.attributes["active"] is False
            assert panel.attributes["enabled"] is False and panel.attributes["recovery_w"] == 0
            assert panel.attributes["configured_pct"] == 10
            assert panel.attributes["peak_floor_pct"] == 20
            assert panel.attributes["peak_resume_pct"] == 21
            assert panel.attributes["peak_allowed"] is False  # no usable SoC on this installation
            assert panel.attributes["peak_reason"]
            try:
                await hass.services.async_call(DOMAIN, "opdracht", {
                    "action":"start", "kind":"charge", "source":"mixed", "power_w":800, "minutes":2
                }, blocking=True)
            except HomeAssistantError:
                pass
            else:
                raise AssertionError("A disarmed installation accepted a temporary operation")
            assert not hass.states.get("sensor.vp_bediening").attributes["active"]
        else:
            assert panel is None
        # Rename a registered observation and reserve its previous ID for unrelated
        # content. Both the original install and the restarted Core must find the
        # observation by platform, entry and unique ID, independently of its name.
        registry = er.async_get(hass)
        health_id = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_observation_soh_pct")
        renamed = "sensor.smoke_renamed_health"
        if not restart:
            registry.async_update_entity(health_id, new_entity_id=renamed)
            await hass.async_block_till_done()
            other = registry.async_get_or_create("sensor", "unrelated", "health",
                                                  suggested_object_id=health_id.split(".", 1)[1])
            assert other.entity_id == health_id, other
        assert registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_observation_soh_pct") == renamed
        status = hass.states.get("sensor.vp_installatiestatus")
        assert status is not None and status.attributes["checks"], status
        expected = CONFIG / ("vitapower-dashboard.yaml" if guided else "vitapower-monitor.yaml")
        assert expected.is_file(), expected
        if restart:
            assert entry.entry_id == MARKER.read_text(encoding="utf-8").strip()
            await frontend(hass, guided)
            await compare_configured_observations(hass, entry)
            if guided:
                check_profile_lookup_with_update_entities(hass,entry)
                assert hass.states.is_state("input_boolean.vp_control_enabled", "off")
                assert hass.states.is_state("input_boolean.vp_remote_owned", "off")
                assert hass.states.is_state("input_select.vp_mode", "Automatisch")
                assert hass.states.is_state("sensor.vp_plan", "invalid")
                for limit in LIMITS:
                    state = hass.states.get("input_number.vp_" + limit)
                    assert state is not None and float(state.state) == 0, (limit, state)
                await check_ev_priority_form(hass, entry)
            else:
                assert not hass.states.get("input_boolean.vp_control_enabled")
                assert not hass.states.get("automation.vp_regulate")
                await check_complete_release_entity(hass, entry)
        else:
            MARKER.write_text(entry.entry_id, encoding="utf-8")
    finally:
        await hass.async_stop(force=True)
    assert not writes, writes


if __name__ == "__main__":
    if not MARKER.is_file() or sys.argv[1:2] not in (["guided"], ["monitor"]):
        sys.exit("Requires the CI disposable /config and the guided or monitor route.")
    if len(sys.argv) == 2:
        for stage in ("install", "restart"):
            subprocess.run([sys.executable, __file__, sys.argv[1], stage], check=True)
        print(f"Marketplace {sys.argv[1]} installation and Core restart passed.")
    elif sys.argv[2:] in (["install"], ["restart"]):
        with asyncio.Runner(loop_factory=create_event_loop) as runner:
            runner.run(exercise(sys.argv[1], sys.argv[2] == "restart"))
    else:
        sys.exit("Unexpected arguments.")
