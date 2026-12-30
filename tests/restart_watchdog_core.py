"""Isolated test of the actual HA recovery automation, with synthetic states only."""
from pathlib import Path
import asyncio, json, os, sys, shutil, time
from datetime import datetime, timezone
from homeassistant import bootstrap
from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.core import callback
from homeassistant.runner import RuntimeConfig, create_event_loop
from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.template import Template
from types import SimpleNamespace

sys.path.insert(0,'/qa/tests')
import test_control
root=Path('/config')
assert (root/'.vp-reboot-lab').is_file() and __debug__ and os.geteuid()==65534
assert not ({p.name for p in Path('/sys/class/net').iterdir()}-{'lo'}) and not (root/'.storage').exists()
src=Path('/qa')
fixture=test_control.CommissioningTest()
fixture.setUp()
fixture.prepare_recovery()
fixture.add('input_boolean.vp_calibration_hold','off')
fixture.add('counter.vp_control_recovery_attempts','0')
shutil.copytree(src/'custom_templates',root/'custom_templates')
(root/'packages').mkdir()
(root/'vitapower').mkdir()
(root/'vitapower/hardware.yaml').write_text(json.dumps(fixture.hw))
base=(src/'packages/vitapower_control.yaml').read_text()
watchdog=base[base.index('  - id: vp_bundle_control_watchdog'):base.index('  - id: vp_bundle_calibration_hold')]
(root/'packages/watchdog.yaml').write_text('automation:\n'+watchdog)
(root/'configuration.yaml').write_text('''homeassistant:
  name: VP reset test
  time_zone: Europe/Amsterdam
  packages: !include_dir_named packages
input_boolean:
  vp_control_enabled:
    initial: false
  vp_control_paused:
    initial: true
input_datetime:
  vp_control_recovery_after:
    has_date: true
    has_time: true
logbook:
''')
def log(*a):print('VPTEST',*a,flush=True)
async def run():
    hass=await bootstrap.async_setup_hass(RuntimeConfig(config_dir=str(root),skip_pip=True))
    assert hass and not hass.config.recovery_mode
    events=[]
    @callback
    def capture(event):
        k=event.data['domain']+'.'+event.data['service']
        if k in ('number.set_value','select.select_option'):events.append(k)
    hass.bus.async_listen(EVENT_CALL_SERVICE,capture)
    get=lambda k:hass.states.get(k).state if hass.states.get(k) else 'missing'
    master='input_boolean.vp_control_enabled'
    pause='input_boolean.vp_control_paused'
    marker='binary_sensor.vp_control_recovery_ready'
    domain='vitapower_setup'
    try:
        await hass.async_start()
        await hass.async_block_till_done()
        flow=await hass.config_entries.flow.async_init(domain,context={'source':SOURCE_USER})
        created=await hass.config_entries.flow.async_configure(flow['flow_id'],{'route':'status'})
        assert created['type']==FlowResultType.CREATE_ENTRY,created['type']
        await hass.async_block_till_done()
        entry,=hass.config_entries.async_entries(domain)
        st='sensor.vp_installatiestatus'
        assert hass.states.get(st) and get('automation.vp_control_watchdog')=='on'
        assert get(pause)=='on' and get(master)=='off'
        assert not entry.data.get('driver')
        if time.time()%900>825: await asyncio.sleep(901-time.time()%900)
        session=datetime.now(timezone.utc).isoformat()
        await hass.services.async_call('input_datetime','set_datetime',{'entity_id':'input_datetime.vp_control_recovery_after','timestamp':time.time()-1},blocking=True)
        await hass.services.async_call('input_boolean','turn_on',{'entity_id':master},blocking=True)
        assert get(master)=='on'
        def render(code):
            return Template("{% from 'vitapower_control.jinja' import neutral, released, current, recovery_healthy, recovery_allowed, profile_confirmed %}{% set t=as_timestamp(now()) %}{{ "+code+" }}",hass)
        gate=render("[(profile_confirmed|as_function)(hw.installation_profile,t),(neutral|as_function)(hw,t),(released|as_function)(hw,t),(current|as_function)(hw,t,physical=true),(recovery_healthy|as_function)(hw,t)]")
        allowed=render("(recovery_allowed|as_function)(hw,t)")
        def feed(fault):
            for eid,v in fixture.states.items():
                if eid in (pause,master,marker,'input_datetime.vp_control_recovery_after'): continue
                attrs=dict(v.attributes)
                if 'source_reported_ts' in attrs:
                    src_id='sensor.test_source_'+eid.split('.')[1]
                    hass.states.async_set(src_id, v.state, {})
                    attrs['source_entity']=src_id
                    attrs['source_reported_ts']=hass.states.get(src_id).last_reported.timestamp()
                if eid in ('input_text.vp_release_session','input_text.vp_plan_session'): val=session
                else: val=v.state
                if eid=='sensor.vp_grid_power' and fault: val='unavailable'
                if eid==fixture.status_id: eid=st
                hass.states.async_set(eid,val,attrs)
            return gate.async_render({'hw':fixture.hw})
        from custom_components.vitapower_setup.startup import async_watch_clean_start
        # The driver handoff has separate Core tests. Exercise its verified
        # callback with a synthetic profile and the actual automatic fallback.
        await asyncio.sleep(.2)
        assert feed(False)[-1] is True,feed(False)
        for test in ('clean', 'gap', 'ordinary'):
            hass.states.async_set(marker,'off')
            await hass.services.async_call('input_boolean','turn_on',{'entity_id':pause},blocking=True)
            data={'restart_verified': True,'hardware':fixture.hw, 'confirmed_profile':fixture.hw['installation_profile']}
            fake=SimpleNamespace(runtime_data=data,async_on_unload=entry.async_on_unload)
            if test!='ordinary':
                async_watch_clean_start(hass,fake)
            t0=time.monotonic()
            since=None
            while time.monotonic()-t0<44:
                elapsed=time.monotonic()-t0
                fault=test=='gap' and 5<=elapsed<8
                if get(pause)=='off':
                    duration=hass.states.get(pause).last_changed.timestamp()-since
                    verdict=data.get('startup_watch','normal')
                    log(test,'valid_s',round(duration,2),'total_s',round(elapsed,2),verdict)
                    if test=='clean':
                        assert 9<=duration<20 and verdict=='resumed'
                    else:
                        assert 20<=duration<35 and verdict not in ('resumed','waiting')
                    break
                state=feed(fault)
                healthy=state[-1]
                assert healthy is (not fault),state
                hass.states.async_set(marker,'on' if healthy else 'off')
                since=hass.states.get(marker).last_changed.timestamp()
                if fault or time.time()-since<19.7:
                    assert allowed.async_render({'hw':fixture.hw}) is False
                await asyncio.sleep(.9)
            else:
                raise AssertionError(('never resumed',get('automation.vp_control_watchdog'),get(pause),get(master),get(marker),data))
            assert get(master)=='on' and not events
    finally:
        await hass.async_stop(force=True)
    assert not events
    log('watchdog PASS: clean + P1 outage + ordinary, physical calls=0')
with asyncio.Runner(loop_factory=create_event_loop) as loop:
    loop.run(run())
