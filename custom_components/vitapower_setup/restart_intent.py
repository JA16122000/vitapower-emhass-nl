"""One-use panel choices for an explicitly prepared and verified Core restart.

Only the driver can confirm a handoff. The panel never restores dispatch grants,
measured power or writer state. It submits a choice to the existing regulator.
"""
import re
from time import time
from uuid import uuid4

from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .reserve import Meter, StoppedNearTarget, numeric, stamp, start

MODE = "input_select.vp_mode"
MODES = ("NOM", "Stand-by", "Ontladen", "Laden")
TTL = 360


def _store(panel):
    return Store(panel.hass, 1, f"{DOMAIN}.restart_intent.{panel.entry.entry_id}", private=True)


def _identity(panel):
    entry = panel.entry
    serial = entry.data.get("driver", {}).get("serial")
    profile = panel.hw.get("installation_profile")
    if (not serial or not profile or entry.data.get("read_only") or entry.data.get("driver", {}).get("read_only")
            or entry.data.get("profile_change_pending") or entry.data.get("release_update_pending")):
        raise ValueError("identity")
    return [entry.entry_id, serial, profile, entry.data.get("profile_revision")]


def _counter(panel, v):
    # A provider must count actual AC input, not grid import, DC input, elapsed
    # time or requested power. The coarse 0.1 kWh registers are not suitable.
    value = panel.entry.runtime_data.get("restart_ac_wh")
    if (isinstance(value, tuple) and len(value) == 2 and numeric(value[0])
            and 0 <= value[0] < 1e12 and numeric(value[1]) and value[1] == v["ta"]):
        return list(value)
    return None


def _usable(panel, now, v):
    session = panel.value("input_text.vp_plan_session")
    first = stamp(session)
    return (v["healthy"] and v["rows"] and 0 < first <= now
            and panel.value("input_text.vp_release_session") == session
            and panel.value("input_boolean.vp_control_enabled") == "on"
            and panel.value("input_boolean.vp_control_paused") == "off"
            and panel.value("input_boolean.vp_calibration_hold") == "off"
            and panel.value("sensor.vp_p1_status") == "ok"
            and panel.value("binary_sensor.vp_netverkoop_vrijgegeven") == "off"
            and numeric(v["ack"]) and all(numeric(v[k]) and first <= v[k] <= now
                and now-v[k] <= limit for k, limit in (("ta", 5), ("tg", 5), ("tc", 8), ("ts", 15)))
            and (not panel.ev or panel.ev_status(now, v)[0] is None))


def _capture(panel, now):
    runtime = panel.entry.runtime_data
    selector = panel.entity(MODE)
    mode = panel.value(MODE)
    token = runtime.get("restart_token")
    if (panel.closed or mode not in MODES or selector is None or not isinstance(token, str)
            or not re.fullmatch("[a-f0-9]{32}", token)):
        return None
    v = panel.snapshot(now)
    if not _usable(panel, now, v):
        return None
    data = dict(mode=mode, saved=now, token=token, identity=_identity(panel),
                user=selector.context.user_id, price_source=panel.price_source())
    if mode != "Laden":
        return data if panel.job is None else None
    job = panel.job
    if (not job or job["kind"] != "charge" or job.get("override") is not False
            or panel.wanted_mode != mode or job["id"] in (
                runtime.get("vp_charge_completed_id"), runtime.get("vp_charge_limit_changed_id"))
            or not job["started_ts"] <= v["ta"] <= now < job["until_ts"]
            or v["soc"] >= job.get("stop_pct", job["target_pct"])
            or job["target_pct"] > v["high"] or v["ack"] < 0):
        return None
    panel.account(now, v)
    counter = _counter(panel, v)
    if job["energy_kwh"] and (counter is None or panel.meter.energy >= job["energy_kwh"]):
        return None
    fields = ("kind", "source", "power_w", "target_pct", "energy_kwh", "stop_pct")
    data.update(command={k: job[k] for k in fields if job.get(k) is not None},
                until=job["until_ts"], started=job["started_ts"], progress=panel.meter.energy,
                counter=counter, user=panel.job_user)
    return data


async def save_intent(entry):
    """Call only from the verified owner at the planned shutdown boundary."""
    panel = entry.runtime_data.get("restart_panel")
    if panel is None or panel.closed or panel.lock.locked():
        return False
    async with panel.lock:
        data = _capture(panel, time())
        if data is None:
            return False
        await _store(panel).async_save(data)
        return True


def _delta(saved, current):
    if saved is None or current is None:
        return None
    before, at = saved
    after, measured = current
    if (not all(numeric(n) for n in (before, at, after, measured)) or before < 0
            or not 0 < measured-at <= TTL+5 or not 0 <= after-before <= (measured-at)*3.68/3.6+1):
        raise ValueError("counter")
    return (after-before)/1000


def _charge(panel, data, now, v):
    # New session ID and fresh start timestamp for the writer. There is no
    # second duration or fresh energy budget after an interruption.
    fields = data["command"]
    until, started = data["until"], data["started"]
    if (fields.get("kind") != "charge" or not all(numeric(n) for n in (started, until))
            or not 0 < started <= data["saved"] <= now < until <= started + 86400
            or not numeric(data["progress"]) or not 0 <= data["progress"] <= 100
            or not numeric(fields.get("power_w")) or fields["power_w"] <= 0):
        raise ValueError("deadline")
    job = start(fields, dt_util.now(), v["soc"], v["minimum"], v["high"], None)
    if job["started_ts"] >= until:
        raise ValueError("expired")
    delta = _delta(data["counter"], _counter(panel, v))
    if delta is not None and not data["saved"]-5 <= data["counter"][1] <= data["saved"]:
        raise ValueError("meter time")
    progress = data["progress"] + (delta or 0)
    if job["energy_kwh"] and (delta is None or progress >= job["energy_kwh"] - 1e-8):
        raise ValueError("energy")
    job.update(id=uuid4().hex, until_ts=until, session_started_ts=started, session_count=1,
               actual_w=0, eta_min=None, restart_gap=delta is None)
    panel.meter, panel.session_meter = Meter(), Meter()
    for meter in (panel.meter, panel.session_meter):
        meter.energy = progress
        # The net share during Core downtime and its price are unknown.
        meter._amount = None
    job.update(panel.totals(panel.meter, panel.session_meter))
    panel.job, panel.job_user = job, data["user"]
    panel.wanted_mode, panel.last_progress = "Laden", now
    panel.requested_goal = job.get("stop_pct", job["target_pct"])
    panel.manual_stop = StoppedNearTarget()
    panel.charged_after_ack = False


async def try_resume(panel, now, v):
    """Called under the panel lock. Do not retry an uncertain or spent intent."""
    runtime = panel.entry.runtime_data
    if not _usable(panel, now, v):
        return
    # Keep cancellation listeners armed during all storage and auth awaits.
    # The panel lock already excludes concurrent resume attempts.
    store = _store(panel)
    data = await store.async_load()
    if data is None:
        panel.resume_checked = True
        return
    await store.async_remove()
    mode = data["mode"]
    if (mode not in MODES or data["identity"] != _identity(panel)
            or not numeric(data["saved"]) or not 0 <= now-data["saved"] <= TTL
            or not isinstance(data["token"], str) or not re.fullmatch("[a-f0-9]{32}", data["token"])):
        raise ValueError("intent")
    uid = data["user"]
    if uid is not None:
        user = await panel.hass.auth.async_get_user(uid)
        if not user or not user.is_active or not user.permissions.check_entity(MODE, POLICY_CONTROL):
            raise ValueError("permission")
    panel.resume_checked = True
    now = time()
    v = panel.snapshot(now)
    selector = panel.entity(MODE)
    if (panel.closed or panel.resume_cancelled or panel.job or not panel.hass.is_running
            or runtime.get("restart_verified") is not True or runtime.get("restart_token") != data["token"]
            or not 0 <= now-data["saved"] <= TTL or data["identity"] != _identity(panel)
            or not _usable(panel, now, v) or not data["price_source"] or data["price_source"] != panel.price_source()
            or selector is None or selector.state != "Automatisch" or selector.context.user_id
            or mode not in selector.attributes.get("options", ())
            or stamp(panel.value("input_text.vp_plan_session")) <= data["saved"]):
        raise ValueError("resume")
    if mode == "Laden":
        _charge(panel, data, now, v)
    elif "command" in data or (mode == "Ontladen" and v["soc"] <= v["minimum"]):
        raise ValueError("mode")
    elif mode == "NOM":
        writer = panel.entity(panel.hw.get("writer_number"))
        if writer is None or writer.attributes.get("nom_supported") is not True:
            raise ValueError("NOM")
    try:
        # Publish timed limits before changing the selector. The existing
        # YAML writer and driver still perform their own fresh authorization.
        panel.publish(now, v)
        await panel.mode(mode)
    except BaseException:
        panel.job = None
        raise
    panel.notice = "Keuze na geplande herstart hersteld"
    panel.publish(time(), panel.snapshot(time()))
