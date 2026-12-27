"""Boot and restart genuine Core in the CI container's disposable /config."""
import asyncio
import importlib
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

from homeassistant import bootstrap
from homeassistant.config_entries import ConfigEntryState, SOURCE_USER
from homeassistant.const import EVENT_CALL_SERVICE, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.runner import RuntimeConfig, create_event_loop

CONFIG = Path('/config')
MARKER = CONFIG / '.vp-core-smoke'
WIZARD = 'vitapower_setup'
DRIVER = 'alphaess_modbus_vitapower'


class ShutdownProbe:
    """No network IO: a battery whose transport closes at Core's STOP event."""

    def __init__(self):
        self.modbus_unit = self
        self.dispatch_command = None
        self.active = True
        self.closed = False
        self.actions = []

    async def async_stop_dispatch(self):
        assert not self.closed, 'release was attempted after Modbus closed'
        self.actions.append('release')
        self.active = False

    async def read_holding_registers(self, address, count):
        assert not self.closed and (address, count) == (0x0880, 1)
        self.actions.append('readback')
        return [int(self.active)]

    async def async_close(self, event):
        self.closed = True
        self.actions.append('close')


async def prepare_shutdown_probe(hass):
    """Exercise the distributed driver under genuine Core shutdown ordering."""
    control = importlib.import_module(f'custom_components.{DRIVER}.control')
    device = ShutdownProbe()
    # Modbus registers this before returning a unit to the integration.
    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, device.async_close)
    controller = control.VitaPowerController(hass, SimpleNamespace(async_on_unload=lambda _: None),
                                           SimpleNamespace(device=device))
    controller.async_start()
    await controller.async_apply()
    device.active = True
    device.actions.clear()
    return controller, device


async def exercise(restart):
    previous_session = MARKER.read_text().strip()
    hass = await bootstrap.async_setup_hass(RuntimeConfig(config_dir=str(CONFIG), skip_pip=True))
    assert hass is not None and not hass.config.recovery_mode, 'Core started in recovery mode'
    writes = []

    @callback
    def capture(event):
        service = event.data['domain'], event.data['service']
        if service in {('number', 'set_value'), ('select', 'select_option')}:
            writes.append(service)

    hass.bus.async_listen(EVENT_CALL_SERVICE, capture)
    try:
        await hass.async_start()
        await hass.async_block_till_done()
        assert hass.states.is_state('input_boolean.vp_control_enabled', 'on' if restart else 'off')
        assert hass.states.is_state('input_boolean.vp_control_paused', 'on')
        assert hass.states.is_state('input_select.vp_mode', 'Automatisch')
        assert hass.states.is_state('sensor.vp_plan', 'invalid')
        for limit in ('main_limit_a', 'branch_limit_a', 'charge_limit_w', 'discharge_limit_w'):
            state = hass.states.get('input_number.vp_' + limit)
            assert state is not None and float(state.state) == 0, limit
        for entity_id in ('automation.vp_regulate', 'sensor.vp_control_advice'):
            assert hass.states.get(entity_id) is not None, entity_id
        session = hass.states.get('input_text.vp_plan_session').state
        assert session not in {'pending', 'unknown', 'unavailable', previous_session}, session

        if not restart:
            assert not hass.config_entries.async_entries(WIZARD)
            flow = await hass.config_entries.flow.async_init(WIZARD, context={'source': SOURCE_USER})
            assert flow['type'] == FlowResultType.FORM and flow['step_id'] == 'user'
            created = await hass.config_entries.flow.async_configure(
                flow['flow_id'], {'route': 'status', 'show_beta_releases': 'no'})
            assert created['type'] == FlowResultType.CREATE_ENTRY
            await hass.async_block_till_done()

        entry, = hass.config_entries.async_entries(WIZARD)
        assert entry.data["auto_update_enabled"] is True and entry.data["show_beta_releases"] is False
        assert entry.state == ConfigEntryState.LOADED, entry.state
        # On a restart the diagnostic sensor may load before the YAML helpers.
        # Wait for its normal 15-second poll to observe the completed start.
        async with asyncio.timeout(35):
            while True:
                status = hass.states.get('sensor.vp_installatiestatus')
                checks = {item['id']: item for item in status.attributes['checks']} if status else {}
                if checks.get('packages', {}).get('status') == 'ok':
                    break
                await asyncio.sleep(1)
        assert status.state == 'ontbreekt', status
        for required in ('emhass', 'p1', 'driver', 'limits'):
            assert checks[required]['status'] == 'ontbreekt' and checks[required]['action'], required

        if not restart:
            flow = await hass.config_entries.flow.async_init(DRIVER, context={'source': SOURCE_USER})
            assert flow['type'] == FlowResultType.FORM and flow['step_id'] == 'user'
            hass.config_entries.flow.async_abort(flow['flow_id'])
            await hass.services.async_call('input_select', 'select_option',
                                           {'entity_id': 'input_select.vp_mode', 'option': 'Laden'}, blocking=True)
            assert hass.states.is_state('input_select.vp_mode', 'Laden')
            # Allow multiple of the controller's two-second cycles to run.
            await asyncio.sleep(5)
            assert hass.states.is_state('input_boolean.vp_control_enabled', 'off')
            # Retain user intent across a real shutdown/restart, with zero physical
            # permission: unconfigured limits, no driver and no valid measurements.
            await hass.services.async_call('input_boolean','turn_on',
                {'entity_id':'input_boolean.vp_control_enabled'},blocking=True)
            assert hass.states.is_state('input_boolean.vp_control_paused','on')
        controller, probe = await prepare_shutdown_probe(hass)
    finally:
        await hass.async_stop(force=True)
    assert probe.actions == ['release', 'readback', 'close'], probe.actions
    assert not probe.active and not controller._release_pending
    # An entry unload after STOP must not try to use the closed transport.
    await controller.async_shutdown()
    assert probe.actions == ['release', 'readback', 'close'], probe.actions
    assert not writes, writes
    if not restart:
        MARKER.write_text(session, encoding='utf-8')


if __name__ == '__main__':
    if not MARKER.is_file():
        sys.exit('This test requires a disposable /config marked .vp-core-smoke by CI.')
    if len(sys.argv) == 1:
        for stage in ('first', 'restart'):
            subprocess.run([sys.executable, __file__, stage], check=True)
        print('Core boot, onboarding, guarded driver and restart passed.')
    elif sys.argv[1:] in (['first'], ['restart']):
        with asyncio.Runner(loop_factory=create_event_loop) as runner:
            runner.run(exercise(sys.argv[1] == 'restart'))
    else:
        sys.exit('Unexpected arguments.')
