"""Short-lived intents for the existing single writer. No direct battery calls."""
import asyncio
from datetime import timedelta
from math import ceil, floor, isfinite
import re
from time import monotonic, time
from uuid import uuid4

from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .const import DOMAIN, DRIVER
from .ev_priority import Priority, enabled as ev_enabled
from .reserve import PeakTiming, SignalWatch, ChargeEndCheck, ChargeWatch, DischargeWatch, Meter, PeakWindow, Recovery, SaleTail, StoppedNearTarget, numeric, sale_info, settings, stamp, start

MODE = "input_select.vp_mode"
SERVICE = "opdracht"
WAIT_LIMIT = "reserve_wait_limit_ts"
CONTROL_BLOCK = "Controleer de hoofdschakelaar, meetgegevens en regelstatus."
EV_BLOCK = "Laadpaalvoorrang actief. Wacht tot de laadsessie is afgelopen en de metingen geldig zijn."
NO_CHARGE_NEAR_TARGET = "Geen lading gemeten binnen één meetstap van het doel"
REMOTE_INACTIVE = "Externe sturing niet actief"
NORMAL_STOPS = {"Gestopt door laadpaalvoorrang", "Laaddoel overschreden", "Doel kort gemeten, accustand teruggezakt",
                NO_CHARGE_NEAR_TARGET, "Gestopt", "Eindtijd bereikt", "Laaddoel bereikt", "Verkoopgrens bereikt",
                "Energiehoeveelheid bereikt", "Laden gestopt binnen één meetstap van het doel"}


def number(value):
    try:
        result = float(value)
        return result if isfinite(result) and type(value) is not bool else None
    except (TypeError, ValueError, OverflowError):
        return None


class Panel:
    def __init__(self, hass, entry, report):
        self._report = report
        self.hass, self.entry = hass, entry
        self.hw = entry.runtime_data.get("hardware", {})
        self.model = entry.runtime_data.get("planner", {}).get("model", {})
        self.cfg = settings(entry.data.get("reserve", {}))
        ev = entry.data.get("ev_priority", {"enabled": False})
        self.ev = Priority(hass.states, ev, time()) if ev_enabled(ev) else None
        self.job = None
        self._wake_confirmed_id = None
        self.lock = asyncio.Lock()
        self.peak = PeakWindow()
        self.charge_watch = ChargeWatch()
        self.signal_watch = SignalWatch()
        self.peak_timing = PeakTiming()
        self.discharge_watch = DischargeWatch()
        self.recovery = Recovery(startup_at=time() if hass.is_running is False else None,
                                 wait_limit=entry.data.get(WAIT_LIMIT))
        self.stopped = StoppedNearTarget()
        self.min_at = 0
        self.last_minimum = None
        self.notice = ""
        self.final = {}
        self.sale_attempts = dict(count=0, accepted=0, rejected=0, last=None, last_rejected=None)
        self.end_check = None
        self.last_meters = None
        self.sale_tail = None
        self.sale_confirmed_at = None
        self.return_to_auto_ts = None
        self.nom_return_from_ts = None
        self._house_edge = None
        self._house_seen = 0
        self._probe_edge = self._probe_sample = None
        self.closed = False
        self.job_user = None
        self.resume_checked = self.resume_cancelled = False

    def entity(self, name):
        s = self.hass.states.get(name) if name else None
        return s if s and not s.attributes.get("restored") else None

    def value(self, name):
        e = self.entity(name)
        return e.state if e else None

    def sample(self, name, now, age, unit):
        e = self.entity("sensor.vp_"+name)
        if not e or e.attributes.get("unit_of_measurement") != unit:
            return None, 0
        ts = number(e.attributes.get("source_reported_ts")) or 0
        if not (0 <= now-ts <= age and 0 <= now-e.last_reported.timestamp() <= age):
            return None, 0
        return number(e.state), ts

    def rows(self, now):
        plan, prices = self.entity("sensor.vp_plan"), self.entity("sensor.vp_prices")
        if not plan or plan.state != "ready" or not prices:
            return []
        a = plan.attributes
        rows = a.get("slots")
        session = self.value("input_text.vp_plan_session")
        source = self.value("input_select.vp_price_source")
        q = now//900*900
        began = stamp(a.get("solve_started_at"))
        if (a.get("valid") is not True or not isinstance(rows, (list, tuple)) or not rows
                or not isinstance(rows[0], dict) or stamp(rows[0].get("start")) != q
                or stamp(rows[0].get("end")) != q+900 or stamp(a.get("valid_until")) != q+900
                or not q <= began <= stamp(a.get("generated_at")) <= now
                or a.get("session_id") != session or not 0 < stamp(session) <= began
                or a.get("installation_profile") != self.hw.get("installation_profile")
                or not source or a.get("price_source") != source or prices.attributes.get("source") != source
                or not 0 < stamp(a.get("prices_updated_at")) == prices.last_updated.timestamp() <= began
                or prices.attributes.get("status") != "ok" or a.get("candidate_status") not in (None, "accepted")
                or bool(rows[0].get("lookahead")) != (self.value("input_select.vp_strategy") == "Vooruit plannen")):
            return []
        return rows

    def sale_allowed(self, now, source, rows, *, carry=False):
        policy = self.value("input_select.vp_netverkoop")
        if policy not in ("Alleen met knop","Automatisch na koken"):
            return "Zet Netverkoop eerst op Alleen met knop of Automatisch na koken."
        # Only a running job may wait for the next quarter.
        if not carry:
            if not rows:
                return "Wacht op een actueel verkoopplan."
            if source != "solar" and rows[0].get("lookahead") is not True:
                return "Kies Vooruit plannen voor accuverkoop."
        cooker = self.value("input_text.vp_kookstatus")
        if cooker == "":
            return ""
        if cooker == "unknown":
            if policy == "Alleen met knop":
                return "Kies een kooksensor of bevestig ‘Geen kooksensor gebruiken’."
            return "Kies een kooksensor of zet Netverkoop op Alleen met knop om ‘Geen kooksensor gebruiken’ te bevestigen."
        if cooker in (None, "unavailable"):
            return "De kooksensorinstelling is niet beschikbaar."
        if not isinstance(cooker, str) or not re.fullmatch(r"binary_sensor\.[a-z0-9_]+", cooker):
            return "Controleer de ingestelde kooksensor. Kies een geldige binary_sensor."
        sensor = self.entity(cooker)
        if not sensor or sensor.state not in ("on", "off"):
            return "De gekoppelde kooksensor is niet beschikbaar."
        if sensor.state != "off" or not 0 < sensor.last_changed.timestamp() <= now-300:
            return "Wacht tot de kooksensor vijf minuten uit is."
        return ""

    def record_sale(self, source, accepted, reason):
        """Publish on the next regular heartbeat. A refusal must not refresh control."""
        counts = self.sale_attempts
        attempt = dict(at_ts=time(), accepted=accepted, reason=reason,
                       source=source if source in ("surplus", "fixed", "max", "solar") else None)
        # Never mutate attributes already published to HA. Acceptance means a
        # confirmed mode change, not measured export or inverter acknowledgement.
        self.sale_attempts = dict(count=counts["count"]+1, accepted=counts["accepted"]+int(accepted),
                                  rejected=counts["rejected"]+int(not accepted), last=attempt,
                                  last_rejected=counts["last_rejected"] if accepted else attempt)

    def snapshot(self, now):
        soc, ts = self.sample("soc", now, 20, "%")
        if soc is not None and not 0 <= soc <= 100:
            soc = None
        ac, ta = self.sample("battery_power", now, 16, "W")
        grid, tg = self.sample("grid_power", now, 5, "W")
        ack, tc = self.sample("confirmed_setpoint", now, 16, "W")
        if self.value("binary_sensor.vp_dispatch_confirmed") != "on":
            ack = None
        confirmed = self.entity("sensor.vp_confirmed_setpoint")
        ack_target = number(confirmed.attributes.get("dispatch_target_pct")) if confirmed else None
        low = number(self.value(self.hw.get("soc_min")))
        high = number(self.value(self.hw.get("soc_max")))
        model_floor = number(self.model.get("soc_min")) or 0
        guard = max(10, low or 0)
        minimum = max(guard, model_floor, self.cfg["minimum_pct"])
        status_id = er.async_get(self.hass).async_get_entity_id(
            "sensor", DOMAIN, f"{self.entry.entry_id}_installation_status") or "sensor.vp_installatiestatus"
        # Use the same checks for authorisation and the displayed stop reason.
        checks = (
            (grid is not None, "P1-vermogen ontbreekt of is te oud"),
            (ac is not None, "AC-vermogen ontbreekt of is te oud"),
            (soc is not None, "Acculading ontbreekt of is ongeldig"),
            (low is not None and high is not None and 0 <= low <= minimum < high <= 100,
             "Accugrenzen ontbreken of zijn ongeldig"),
            (self.value("input_boolean.vp_control_enabled") == "on", "Hoofdschakelaar niet actief"),
            (self.value("input_boolean.vp_control_paused") == "off", "Accusturing gepauzeerd of niet beschikbaar"),
            (all(self.value(self.hw.get(k)) == "off" for k in
                 ("battery_fault", "battery_warning", "inverter_fault", "system_fault")),
             "Waarschuwing, storing of ontbrekende storingsmeting"),
            (self.value(status_id) == "gereed", "Installatie niet gereed"),
            # Keep this last. A wake-up can explain only an inactive dispatch.
            (self.value("input_boolean.vp_remote_owned") == "on"
             and self.value(self.hw.get("remote_active")) == "on", REMOTE_INACTIVE),
        )
        problem = next((reason for ok, reason in checks if not ok), "")
        healthy = not problem
        if minimum != self.last_minimum:
            self.last_minimum, self.min_at = minimum, now
        rows = self.rows(now)
        row = rows[0] if rows else {}
        floor, available = sale_info(row, minimum, soc)
        # Verifieer ook fysiek rustvermogen. Een bevestigd nulpunt alleen
        # sluit zelfstandig ontladen tijdens de herstart niet uit.
        boot = self.recovery.startup_at
        idle = (boot is not None and healthy and ack == 0 and abs(ac) <= 45
                and min(ts, ta, tg, tc) >= boot and self.value("sensor.vp_p1_status") == "ok")
        return dict(soc=soc, minimum=minimum, high=high, guard=guard, healthy=healthy, problem=problem, grid=grid,
                    ac=ac, ta=ta, tg=tg, ts=ts, tc=tc, ack=ack, ack_target=ack_target, idle=idle, rows=rows, sale_floor=floor, available=available,
                    buy=number(row.get("price")), sell=number(row.get("export_price")))

    def interruption(self, now, v):
        """Use only a recent failure from this writer and this command's direction."""
        problem = v.get("problem") or "Bediening of meting onderbroken"
        if problem != REMOTE_INACTIVE:
            return problem
        try:
            writer = self.hw.get("writer_number")
            link = er.async_get(self.hass).async_get(writer) if writer else None
            if not link or link.platform != DRIVER or link.disabled_by or not link.config_entry_id:
                return problem
            entry = self.hass.config_entries.async_get_entry(link.config_entry_id)
            if not entry or entry.domain != DRIVER:
                return problem
            events = entry.runtime_data["driver"].controller.recent_dispatch_events
            event = events[-1] if events else {}
            at, watts = stamp(event.get("at")), event.get("requested_w")
            if (event.get("event") != "failure" or not self.job["started_ts"] <= at <= now
                    or now-at > 5 or not numeric(watts) or not watts
                    or (watts > 0) != (self.job["kind"] == "charge")):
                return problem
            label = {
                "power request superseded": "Opdracht gewijzigd tijdens controle",
                "plan superseded": "Plan vervangen tijdens controle",
                "plan expired": "Plan verlopen",
                "stale P1 sample": "P1-meting te oud",
                "inconsistent P1 sample": "P1-metingen spreken elkaar tegen",
                "hardware alarm": "Alarm of waarschuwing van de accu of omvormer",
                "battery configuration": "Accu wijkt af van het installatieprofiel",
                "unknown work mode": "Onbekende bedrijfstoestand van de omvormer",
                "inverter not online": "Omvormer nog niet online",
                "idle AC outside range": "AC-vermogen buiten de rustgrens",
                "missing zero proof": "Eigen nulopdracht niet bevestigd",
                "wake release unconfirmed": "Vrijgave tijdens ontwaken niet bevestigd",
                "wake expired": "Wachttijd voor de omvormer verstreken",
                "wake revoked": "Opdracht tijdens ontwaken ingetrokken",
                "charge restricted": "Laadvermogen begrensd",
                "discharge restricted": "Ontlaadvermogen begrensd",
                "export restricted": "Terugleververmogen begrensd",
                "sale unavailable": "Onvoldoende verkoopruimte",
                "sale not requested": "Verkoop niet meer vrijgegeven",
                "cooker active": "Kooksensor actief",
                "cooker unknown": "Kooksensor niet beschikbaar",
                "invalid operation": "Handmatige opdracht niet meer geldig",
                "TimeoutError": "Time-out bij de omvormer",
                "ModbusError": "Modbus-fout bij de omvormer",
            }.get(event.get("kind"), "Driver kon de opdracht niet bevestigen")
            return label + (" · tweede controle" if event.get("substage") == "second_permit" else "")
        except Exception:
            # Diagnostics must never delay stopping an untrusted command.
            return problem

    def ev_status(self, now, v):
        if not self.ev:
            return None, ""
        volts, _ = self.sample("voltage", now, 5, "V")
        amps, _ = self.sample("grid_current", now, 5, "A")
        profile = self.hw.get("installation_profile")
        fuse = number(profile.split("-")[-1]) if isinstance(profile, str) and "@" in profile else 25
        return self.ev.observe(now=now, grid_w=v.get("grid"), ac_w=v.get("ac"),
                               volts=volts, amps=amps, p1_at=v.get("tg"),
                               main_a=number(self.value("input_number.vp_main_limit_a")), fuse_a=fuse)

    def _driver_sensor(self, now, key, unit):
        """Resolve a current sensor on this inverter, including renamed entities."""
        registry = er.async_get(self.hass)
        eid = self.hw.get("remote_active")
        source = registry.async_get(eid) if eid else None
        if (not source or source.platform != DRIVER or source.disabled_by or not source.config_entry_id
                or not source.device_id or not isinstance(source.unique_id, str)
                or not source.unique_id.endswith("_dispatch_active")):
            return None
        serial = source.unique_id.removesuffix("_dispatch_active")
        name = registry.async_get_entity_id("sensor", DRIVER, f"{serial}_{key}")
        row = registry.async_get(name) if name else None
        if (not row or row.disabled_by or row.config_entry_id != source.config_entry_id
                or row.device_id != source.device_id):
            return None
        sensor = self.entity(name)
        if (not sensor or sensor.attributes.get("unit_of_measurement") != unit
                or not 0 <= now-sensor.last_reported.timestamp() <= 10):
            return None
        return sensor

    def dispatch_target(self, now):
        sensor = self._driver_sensor(now, "dispatch_soc_target", "%")
        return number(sensor.state) if sensor else None

    def _floor_dc(self, now):
        """Optional corroboration from the battery group. Never poll the inverter."""
        # Driver battery_power is DC. The normalized vp_battery_power is AC.
        try:
            sensor = self._driver_sensor(now, "battery_power", "W")
            if sensor:
                return number(sensor.state), sensor.last_reported.timestamp()
        except (AttributeError, TypeError, ValueError, OSError, OverflowError):
            # An incomplete optional reading cannot block the normal brake.
            return None
        return None

    def observe_charge(self, now, v, mode, recovery_w):
        """Read-only diagnostic path. No extra polling, writes or control calls."""
        watch = self.charge_watch
        # This interval is local to diagnostics. An early exit or exception
        # invalidates it without touching the manual or reserve stop timers.
        previous = getattr(self, "_observation_ack", None)
        self._observation_ack = None
        ta, tc = v.get("ta"), v.get("tc")
        j = self.job
        if j:
            if j["kind"] != "charge" or mode != "Laden" or not now < j["until_ts"]:
                return watch.reset("command_ended")
            if not numeric(tc) or tc < j["started_ts"]:
                return watch.reset("request_changed")
            context, command = "manual", j["id"]
        elif mode == "Automatisch":
            if not numeric(tc) or tc < self.final.get("finished_ts", 0):
                return watch.reset("command_ended")
            row = v["rows"][0] if v["rows"] else {}
            scheduled = ((number(row.get("power_w")) or 0) > 0
                         and (row.get("lookahead") or row.get("band") == "low"))
            context = "planned" if scheduled else "recovery" if recovery_w else "automatic"
            # Plan revision or tariff changes alone are not new dispatches.
            command = "automatic"
        else:
            return watch.reset("command_ended")
        if self.value("sensor.vp_p1_status") != "ok":
            return watch.reset("p1_invalid")
        if not v["healthy"]:
            return watch.reset("control_or_measurement_lost")
        ack = v.get("ack")
        if not numeric(ack) or not 0 <= now-tc <= 10:
            return watch.reset("confirmation_lost")
        if ack <= 45:
            return watch.reset("not_charging")
        if number(self.value(self.hw.get("writer_number"))) != ack:
            return watch.reset("request_changed")
        # Use the target from the same readback as the watts. The registered
        # target is an independent check, never a substitute during a change.
        target = v.get("ack_target")
        registered = self.dispatch_target(now)
        if (not numeric(target) or not 0 < target <= 100 or not numeric(registered)
                or abs(target-registered) > 1e-8):
            _, dips = watch.reset("request_changed")
            return watch.shadow(context, None, None, ack), dips
        if j and self.manual_stop.ack_since is None:
            return watch.reset("request_changed")
        # AC and ACK reports arrive independently. Only the first matching
        # confirmation sets the lower bound, not every unchanged renewal.
        key = command, ack, target
        since = tc
        if previous is not None and previous[0] == key:
            if not 0 <= tc-previous[2] <= 10:
                return watch.reset("confirmation_lost")
            since = previous[1]
        if j:
            since = max(since, self.manual_stop.ack_since)
        self._observation_ack = key, since, tc
        if not numeric(ta) or ta < since:
            return watch.reset("request_changed")
        soc = v["soc"] if 0 <= now-v["ts"] <= 8 else None
        return watch.observe(now, ta, v["ac"], soc, ack, target, context, command)

    def price_source(self):
        source = self.value("input_select.vp_price_source")
        return None if source in (None, "", "unknown", "unavailable") else source

    @staticmethod
    def totals(meter, session):
        return dict(progress_kwh=round(meter.energy, 5),
                    amount_eur=round(meter.money, 5) if meter.money is not None else None,
                    session_kwh=round(session.energy, 5),
                    session_eur=round(session.money, 5) if session.money is not None else None)

    def account(self, now, v):
        """Keep command limits local, but meter consecutive edits as one session."""
        j = self.job
        if j["kind"] == "charge":
            watts = -v["ac"] if v["ac"] < -45 else 0
            billed = min(watts, max(0, v["grid"]))
            at, price, gap = v["ta"], v["buy"], 16
        else:
            billed = watts = max(0, -v["grid"])
            at, price, gap = v["tg"], v["sell"], 5
            ack, tc = v.get("ack"), v.get("tc")
            if (numeric(ack) and ack < -45 and numeric(tc)
                    and j["started_ts"] <= tc <= min(now, j["until_ts"])):
                self.sale_confirmed_at = tc
        source = self.price_source()
        for meter, start_at in ((self.session_meter, j["session_started_ts"]), (self.meter, j["started_ts"])):
            if start_at <= at <= j["until_ts"]:
                meter.add(at, watts, price, gap, billed=billed, now=now, source=source)
        # A late sample from a superseded command can still belong to
        # the continuous session. Never attribute it to the new command.
        current = j["started_ts"] <= at <= min(now, j["until_ts"])
        j.update(self.totals(self.meter, self.session_meter), actual_w=watts if current else None)
        return watts if current else 0

    def _charge_wake(self, now, v):
        """Keep one accepted intent across a controlled release, never a grant.

        The embedded controller owns the proof. Do not infer it from a UI
        label, an error log, or the absence of alarms. A pending readback can
        overlap this tick. Only the normal writer can validate the next request.
        """
        job = self.job
        key = job.get("id")
        runtime = self.entry.runtime_data
        ctrl = getattr(runtime.get("driver"), "controller", None)
        if not key or ctrl is None or getattr(ctrl, "entry", None) is not self.entry:
            if job.get("wake_phase"):
                raise ValueError("Koppeling met de omvormer verloren tijdens ontwaken")
            return None
        if getattr(ctrl, "charging_wake_failed_id", None) == key:
            if self._wake_confirmed_id == key:
                # A later disconnect is unrelated to the completed handoff.
                raise ValueError(self.interruption(now, v))
            raise ValueError("Laden afgebroken tijdens ontwaken van de omvormer")
        if self._wake_confirmed_id == key:
            return None
        if getattr(ctrl, "charging_wake_ack_id", None) == key:
            if v["healthy"]:
                # Once the remote indication has caught up, a second loss
                # must stop the job even inside the readback grace period.
                self._wake_confirmed_id = key
                return None
            phase = "confirming"
            since = getattr(ctrl, "charging_wake_ack_since", None)
            limit = 3
        elif key in (getattr(ctrl, "charging_wake_pending_id", None),
                     getattr(ctrl, "charging_wake_id", None)):
            phase = "releasing" if key == getattr(ctrl, "charging_wake_pending_id", None) else "waiting"
            since = getattr(ctrl, "charging_wake_since", None)
            limit = 20
        elif job.get("wake_phase"):
            raise ValueError("Ontwaken onderbroken vóór bevestiging van de laadopdracht")
        else:
            return None
        if (not numeric(since) or not 0 <= monotonic() - since < limit
                or not job["started_ts"] <= now < job["until_ts"]):
            raise ValueError("Wachttijd voor ontwaken van de omvormer verstreken")
        if (runtime.get("restart_panel") is not self
                or self.value(MODE) != "Laden"
                or self.value("input_boolean.vp_remote_owned") != "on"
                or self.value(self.hw.get("remote_active")) not in ("on", "off")
                or self.value("input_boolean.vp_calibration_hold") != "off"
                or self.value("sensor.vp_p1_status") != "ok"
                or self.value("automation.vp_regulate") != "on"
                or self.value("automation.vp_control_watchdog") != "on"):
            raise ValueError("Regelvoorwaarden gewijzigd tijdens ontwaken")
        # The locked pre-read can still find the inverter online and keep
        # the original zero. Do not latch a release before the inactive bit
        # is visible or the driver has confirmed the handoff.
        if phase == "releasing" and v["healthy"] and not job.get("wake_phase"):
            return None
        return phase

    def measure(self, now, v):
        j = self.job
        charge = j["kind"] == "charge"
        if now >= j["until_ts"]:
            return "Eindtijd bereikt"
        if not v["healthy"] and (not charge or v.get("problem") != REMOTE_INACTIVE):
            return self.interruption(now, v)
        if charge:
            phase = self._charge_wake(now, v)
            if phase:
                j["wake_phase"] = phase
            elif not v["healthy"]:
                return self.interruption(now, v)
            else:
                j.pop("wake_phase", None)
        soc = v["soc"]
        if charge:
            # The driver may have witnessed the target between two panel
            # samples, before SOC fell back. Only this exact command can end.
            runtime = getattr(getattr(self, "entry", None), "runtime_data", None)
            completed = runtime.get("vp_charge_completed_id") if isinstance(runtime, dict) else None
            goal = j.get("stop_pct", j["target_pct"])
            if "stop_pct" in j and (v["high"] < j["target_pct"]
                    or (isinstance(runtime, dict) and runtime.get("vp_charge_limit_changed_id") == j["id"])):
                return "Laadgrens tijdens de opdracht verlaagd"
            if (soc >= min(v["high"], goal)
                    or (isinstance(completed, str) and completed and completed == j.get("id"))):
                if "stop_pct" in j:
                    if soc > goal:
                        return "Laaddoel overschreden"
                    if soc < goal:
                        return "Doel kort gemeten, accustand teruggezakt"
                return "Laaddoel bereikt"
            ack = v.get("ack")
            # The observed setpoint alone cannot distinguish two edits at
            # the same power. Never use the previous goal's readback.
            physical_goal = floor(min(v["high"], j["target_pct"])*2.5)/2.5
            if v.get("ack_target") != physical_goal or (
                    j["source"] != "grid" and numeric(ack) and ack > j["power_w"]):
                ack = None
            current = self.manual_stop.confirmed_sample(now, j["started_ts"], v.get("tc"), ack, v["ta"])
            if current and v["ac"] < -45:
                self.charged_after_ack = True
            if self.manual_stop.observed(soc, goal, v["ac"], v["ta"],
                                         ack if current else None):
                if not self.charged_after_ack:
                    return NO_CHARGE_NEAR_TARGET
                return "Laden gestopt binnen één meetstap van het doel"
        else:
            q = now//900 * 900
            plan = self.entity("sensor.vp_plan")
            carry = (not v["rows"] and now-q < 60 and j["started_ts"] < q
                     and plan is not None and plan.state == "ready"
                     and stamp(plan.attributes.get("valid_until")) == q
                     and plan.attributes.get("valid") is True)
            j["sale_hold"] = carry
            reason = self.sale_allowed(now, j["source"], v["rows"], carry=carry)
            if reason:
                return reason
            if j["source"] != "solar" and not carry:
                if not j["override"]:
                    if v["sale_floor"] is None:
                        return "Geen rendabele verkoopruimte"
                    j["target_pct"] = max(j["target_pct"], v["sale_floor"])
                if soc <= max(j["target_pct"], v["minimum"]):
                    return "Verkoopgrens bereikt"
        watts = self.account(now, v)
        if j["energy_kwh"] and self.meter.energy >= j["energy_kwh"]:
            return "Energiehoeveelheid bereikt"
        estimates = [(j["until_ts"]-now)/60]
        if watts > 45:
            if j["energy_kwh"]:
                estimates.append((j["energy_kwh"]-self.meter.energy)*60000/watts)
            cap = number(self.model.get("capacity_wh"))
            if cap and charge:
                eff = number(self.model.get("charge_efficiency")) or 1
                estimates.append(max(0,goal-soc)*cap*0.6/(watts*eff))
            if cap and not charge and j["source"] != "solar" and v["ac"] > 45:
                eff = number(self.model.get("discharge_efficiency")) or 1
                estimates.append(max(0,soc-j["target_pct"])*cap*0.6*eff/v["ac"])
        j["eta_min"] = round(min(estimates), 1)
        if watts > 45:
            self.last_progress = v["ta"] if charge else v["tg"]
        elif now-self.last_progress > 180 and j["source"] not in ("solar","surplus"):
            return "Drie minuten zonder meetbare voortgang"
        return ""

    def end_reading(self, now, v, auto):
        """Monitor a completed charge separately from authorizing the next one."""
        check = self.end_check
        if check is None:
            return
        try:
            result = check.observe(now, eligible=auto and v["healthy"] and self.value("sensor.vp_p1_status") == "ok",
                                   ac=v["ac"], ta=v["ta"], soc=v["soc"], ts=v.get("ts"),
                                   ack=v.get("ack"), tc=v.get("tc"))
        except Exception:
            result = "unknown"
        if result == "pending":
            return
        def percent(level):
            return format(level,"g").replace(".",",") + "%"
        goal = percent(check.goal)
        if result in ("over","under","exact"):
            verdict = "Eindstand " + percent(check.level) + " · doel " + goal
            if result == "over":
                verdict += " · boven doel gemeten " + percent(check.peak)
            elif result == "under":
                verdict += " · doel niet gehaald"
            else:
                verdict += " · doel bevestigd"
        else:
            verdict = "Eindstand niet bevestigd · " + ("nieuwe vermogensopdracht of activiteit"
                                                      if result == "changed" else "onvoldoende metingen in rust")
        if self.notice == self.final.get("verdict"):
            self.notice = verdict
        self.final = dict(self.final, outcome=result, verdict=verdict, verified_ts=now,
                          stable_pct=check.level if result in ("over","under","exact") else None,
                          max_seen_pct=check.peak)
        self.end_check = None

    def settle_result(self, now, v, auto):
        """Price late samples and observe a sale winding down without rearming it."""
        if not self.last_meters:
            return
        source = self.price_source()
        price = v["buy"] if self.final["kind"] == "charge" else v["sell"]
        for meter in self.last_meters:
            meter.settle(now, source, price)
        tail = self.sale_tail
        if tail:
            try:
                tail.meter.settle(now, source, price)
                writer = number(self.value(self.hw.get("writer_number")))
                # An old ACK can remain visible until the first neutral
                # dispatch. A new request or sale takes precedence immediately.
                ack = v.get("ack")
                tc = v.get("tc")
                neutral = writer == 0 and (ack in (None, 0) or (
                    numeric(ack) and ack < 0 and numeric(tc) and tc <= tail.end))
                residual = (writer is not None and writer < 0 and writer == tail.old_request
                            and now-tail.end <= 2 and (ack is None or ack == writer))
                eligible = (auto and self.value("sensor.vp_p1_status") == "ok"
                            and self.value("input_select.vp_netverkoop") == "Alleen met knop"
                            and self.value("binary_sensor.vp_netverkoop_vrijgegeven") == "off"
                            and (neutral or residual))
                tail.observe(now, v, source, eligible)
            except Exception:
                tail.status = "incomplete"
            totals = tail.totals(*self.last_meters)
        else:
            totals = self.totals(*self.last_meters)
        self.final = {**self.final, **totals}
        if (not any(meter.pending for meter in self.last_meters)
                and not (tail and (tail.status == "pending" or tail.meter.pending))):
            self.last_meters = self.sale_tail = None

    def _observe_edge(self, event):
        """Capture only the real selector edge, including one inside finish()."""
        old, new = event.data.get("old_state"), event.data.get("new_state")
        if old and new and old.state == new.state:
            return
        self._probe_edge = self._probe_sample = None
        if (not old or not new or new.state != "Automatisch" or old.attributes.get("restored")
                or old.state not in ("Laden", "Ontladen", "Stand-by", "NOM", "Verkopen")
                or self.entity(MODE) is not new):
            return
        session = self.value("input_text.vp_plan_session")
        began, changed = old.last_changed.timestamp(), new.last_changed.timestamp()
        if 0 < stamp(session) <= began < changed and 0 <= time()-changed < 5:
            self._probe_edge = (session, old.state, began, changed)

    def _probe_limits(self, now, v, session, edge):
        """Conservative, read-only limits for comparing a candidate, never a permit."""
        def fresh(e, age):
            return e and session <= e.last_reported.timestamp() <= now <= e.last_reported.timestamp()+age

        def hardware(key, unit, age, lo, hi):
            entity = self.entity(self.hw.get(key))
            value = number(entity.state) if entity else None
            if (not fresh(entity, age) or entity.attributes.get("unit_of_measurement") != unit
                    or value is None or not lo <= value <= hi):
                raise ValueError(key)
            return value, entity.last_reported.timestamp()

        def limit(key, low, high):
            value = number(self.value("input_number.vp_"+key))
            if value is None or not low <= value <= high:
                raise ValueError(key)
            return value

        profile = self.hw.get("installation_profile")
        match = re.fullmatch(r"(plug|fixed)_(4|8|12|16)(?:@(single|L[123])-(16|20|25|32|35|40|50|63))?", profile or "")
        status_id = er.async_get(self.hass).async_get_entity_id(
            "sensor", DOMAIN, f"{self.entry.entry_id}_installation_status") or "sensor.vp_installatiestatus"
        status = self.entity(status_id)
        if (not match or not fresh(status, 35) or status.state != "gereed"
                or status.attributes.get("confirmed_profile") != profile
                or self.value("sensor.vp_p1_status") != "ok"
                or self.value("input_boolean.vp_calibration_hold") != "off"
                or self.value("automation.vp_regulate") != "on"):
            raise ValueError("profile")
        if match[3] and match[3].startswith("L"):
            sources = status.attributes["phase_sources"]
            for key, sensor in (("grid", "grid_power"), ("voltage", "voltage"), ("current", "grid_current")):
                attrs = self.entity("sensor.vp_"+sensor).attributes
                if (not sources.get(key) or attrs.get("source_entity") != sources[key]
                        or number(attrs.get("source_polarity")) != 1):
                    raise ValueError("phase")
        volts, tv = self.sample("voltage", now, 2.5, "V")
        amps, ti = self.sample("grid_current", now, 2.5, "A")
        grid, ac = v["grid"], v["ac"]
        stamps = (tv, ti, v["tg"])
        if any(ts is None or ts < edge for ts in (*stamps, v["ta"])):
            raise ValueError("waiting_for_meters")
        if (volts is None or amps is None or not 207 <= volts <= 253 or not 0 <= amps <= 100
                or max(stamps)-min(stamps) > .6 or abs(grid) > (amps+1)*volts
                or now-min(*stamps, v["ta"]) > 2.5
                or max(*stamps, v["ta"])-min(*stamps, v["ta"]) > 2
                or not session <= v["ts"] <= now <= v["ts"]+20 or abs(ac) > 4500):
            raise ValueError("meters")
        writer = self.entity(self.hw.get("writer_number"))
        selector = self.entity(self.hw.get("writer_select"))
        remote = self.hw.get("remote_option")
        release = self.hw.get("release_option")
        if (not writer or not selector or not (remote and release and remote != release)
                or selector.state != remote or not {remote, release}.issubset(selector.attributes.get("options", ()))
                or not str(writer.attributes.get("driver", "")).startswith("VitaPower NL ")
                or writer.attributes.get("unit_of_measurement") != "W"
                or number(writer.attributes.get("step")) not in (1, 10)
                or not numeric(writer.attributes.get("opstartbeveiliging")) or writer.attributes["opstartbeveiliging"] != 1
                or not -3680 <= number(writer.state) <= 3680 or not numeric(v["ack"])
                or not session <= v["tc"] <= now <= v["tc"]+16 or abs(v["ack"]) > 3680):
            raise ValueError("writer")
        low, _ = hardware("soc_min", "%", 360, 0, 100)
        high, _ = hardware("soc_max", "%", 360, 0, 100)
        if not low <= v["minimum"] < high == v["high"]:
            raise ValueError("soc")
        inverter, at = hardware("inverter_voltage", "V", 16, 207, 253)
        branch = limit("branch_limit_a", .1, 16)
        main = min(limit("main_limit_a", .6, 63), int(match[4] or 25))
        maximum = 800 if match[1] == "plug" else (2000 if match[2] == "4" else 3680)
        line = min(maximum, branch * min(volts, inverter))
        available = ((main-.5)*volts)**2 - max(0, (amps*volts)**2-grid**2)
        if available <= 0:
            raise ValueError("headroom")
        limits = {}
        for name, sign, attr in (("charge", 1, "max"), ("discharge", -1, "min")):
            watts = sign * number(writer.attributes.get(attr))
            bms, tb = hardware(name+"_limit", "W", 16, 0, 50000)
            # The AC limit is optional in hardware.yaml. A linked sensor
            # must be fresh. The BMS and all other limits always apply.
            ac_key = name+"_ac_limit"
            if self.hw.get(ac_key) in (None, ""):
                cap, tc = maximum, tb
            else:
                cap, tc = hardware(ac_key, "W", 16, 0, 50000)
            if watts <= 0:
                raise ValueError("limits")
            app = limit("app_"+name+"_limit_w", 0, 3680)
            room = available**.5 - sign*(grid+ac)
            ceiling = min(room, watts, bms, cap, line, app or 3680, limit(name+"_limit_w", 1, 3680))
            limits[name+"_limit_w"] = max(0, floor(ceiling/10)*10)
            at = min(at, tb, tc)
        if not any(limits.values()):
            raise ValueError("limits")
        return dict(limits, profile=profile, limits_at=at, minimum_pct=v["minimum"], maximum_pct=high,
                    grid_w=grid, grid_at=min(stamps), ac_w=ac, ac_at=v["ta"], soc_pct=v["soc"], soc_at=v["ts"])

    def _plan_probe(self, now, v, ev_hold):
        """Annotate the existing heartbeat. Nothing here can wake or steer a writer."""
        request = None
        status = self.entity("sensor.vp_regelstatus")
        info = status.attributes.get("last_plan_request") if status else None
        if (isinstance(info, dict) and info.get("reason") in (
                "periodiek", "inhalen", "automatisch", "volgend_kwartier", "einde_huispiek",
                "gewijzigde_vraag", "reserve", "prijzen", "prijsbron", "sessie_of_instelling",
                "sturing_ingeschakeld", "handmatig") and 0 < stamp(info.get("requested_at")) <= now):
            request = dict(reason=info["reason"], requested_at=info["requested_at"])
            if 0 < stamp(info.get("triggered_at")) <= stamp(request["requested_at"]):
                request["triggered_at"] = info["triggered_at"]
        if self._probe_edge:
            session, previous, began, changed = self._probe_edge
            mode = self.entity(MODE)
            if (not mode or mode.state != "Automatisch" or mode.last_changed.timestamp() != changed
                    or self.value("input_text.vp_plan_session") != session or changed > now):
                self._probe_edge = self._probe_sample = None
            elif now-changed < 5 and not (self._probe_sample and self._probe_sample["live"]["healthy"]):
                start = stamp(session)
                def flag(key, expected, age):
                    s = self.entity(self.hw.get(key))
                    return bool(s and s.state == expected and
                                start <= s.last_reported.timestamp() <= now <= s.last_reported.timestamp()+age)
                live = dict(previous_mode=previous, previous_changed=began, healthy=False,
                            paused=self.value("input_boolean.vp_control_paused") != "off",
                            warning=not all(flag(k, "off", 20) for k in
                                            ("battery_fault", "battery_warning", "inverter_fault", "system_fault")),
                            remote=flag("remote_active", "on", 16),
                            owned=self.value("input_boolean.vp_remote_owned") == "on",
                            job_active=self.job is not None, ev_hold=ev_hold,
                            override=bool(self.job and self.job.get("override")),
                            sale_active=self.value("binary_sensor.vp_netverkoop_vrijgegeven") != "off")
                if (v["healthy"] and self.job is None and self.value("input_text.vp_release_session") == session
                        and self.value("input_boolean.vp_control_enabled") == "on"
                        and live["remote"] and live["owned"] and not any(live[key] for key in
                            ("warning", "paused", "ev_hold", "sale_active"))):
                    try:
                        live.update(self._probe_limits(now, v, start, changed))
                        live["healthy"] = True
                    except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
                        if str(exc) == "waiting_for_meters":
                            live["waiting_for_meters"] = True
                self._probe_sample = dict(changed=changed, sampled_at=now, live=live)
        return dict(request=request, transition=self._probe_sample)

    def _house_transition(self, now, v, attrs, writer):
        """A short-lived selector observation, never a power request or permission."""
        if self._house_edge is None:
            return None
        session, edge = self._house_edge
        selector = self.entity(MODE)
        release = self.entity("input_text.vp_release_session")
        ack = v.get("ack")
        # A selector can predate Core startup. The ACK and the actual transfer
        # must belong to this session even if Automatic was already selected.
        started = stamp(session)
        # A manual discharge returning to Automatic only needs the brief
        # window for the first new plan. It never grants a NOM transition.
        lifetime = 1.5 if edge["from_mode"] == "Ontladen" and edge["to_mode"] == "Automatisch" else 5
        if (not 0 <= now-edge["to_ts"] < lifetime or not 0 < started <= edge["to_ts"]
                or selector is None or selector.state != edge["to_mode"]
                or selector.last_changed.timestamp() != edge["to_ts"]
                or self.value("input_text.vp_plan_session") != session
                or release is None or release.state != session
                or not started <= release.last_changed.timestamp() <= edge["to_ts"]
                or not v["healthy"] or self.job is not None or attrs["nom_block"]
                or attrs["recovery_w"] or v["soc"] <= v["minimum"]
                or self.value("input_boolean.vp_control_enabled") != "on"
                or self.value("input_boolean.vp_control_paused") != "off"
                or self.value("input_boolean.vp_calibration_hold") != "off"
                or self.value("input_boolean.vp_remote_owned") != "on"
                or self.value(self.hw.get("remote_active")) != "on"
                or not self.hw.get("remote_option")
                or self.value(self.hw.get("writer_select")) != self.hw["remote_option"]
                or self.value("binary_sensor.vp_netverkoop_vrijgegeven") != "off"
                or not numeric(ack) or not -3680 <= ack <= -50
                or writer is None or number(writer.state) != ack
                or not all(numeric(v.get(k)) for k in ("tc", "ta", "tg", "ac"))
                or not release.last_changed.timestamp() <= v["tc"] <= now <= v["tc"]+8
                or not started <= min(v["ta"], v["tg"]) <= max(v["ta"], v["tg"]) <= now
                or now-min(v["ta"], v["tg"]) > 2.5 or abs(v["ta"]-v["tg"]) > 2
                or abs(v["ac"]+ack) > 45):
            self._house_edge = None
            return None
        return edge.copy()

    @callback
    def on_restart_guard(self, event):
        """A real disarm/calibration edge supersedes any saved choice.

        A newly created helper can be off during Core startup. Do not treat
        initialization, restored states or attribute refreshes as a user edge.
        """
        old = event.data.get("old_state")
        new = event.data.get("new_state")
        if (self.closed or self.resume_checked or old is None or new is None
                or old.attributes.get("restored") or new.attributes.get("restored")):
            return
        if (new.entity_id, old.state, new.state) in (
                ("input_boolean.vp_control_enabled", "on", "off"),
                ("input_boolean.vp_calibration_hold", "off", "on")):
            self.resume_cancelled = True

    @callback
    def on_mode_change(self, event):
        """Report direct house transitions in the event loop before the next clock tick."""
        if not self.closed:
            try:
                self._observe_edge(event)
            except Exception:
                self._probe_edge = self._probe_sample = None
        old = event.data.get("old_state")
        new = event.data.get("new_state")
        if (new is not None and old is not None and new.state == old.state
                and not old.attributes.get("restored") and not new.attributes.get("restored")):
            return  # Attribute updates cannot renew the handover.
        if old is not None and not old.attributes.get("restored"):
            self.resume_cancelled = True
        refresh = self._house_edge is not None
        self._house_edge = None
        if self.closed:
            return
        if self.job or self.lock.locked():
            # An edge observed while another operation owned the panel cannot
            # be replayed as a new transfer after that operation ends.
            if new is not None and self.entity(MODE) is new:
                self._house_seen = max(self._house_seen, new.last_changed.timestamp())
            return
        now = time()
        if self.nom_return_from_ts is not None:
            self.nom_return_from_ts = self.return_to_auto_ts = None
            refresh = True
        if (old is not None and new is not None and not old.attributes.get("restored")
                and ((old.state in ("Automatisch", "Ontladen") and new.state == "NOM")
                     or (old.state in ("NOM", "Ontladen") and new.state == "Automatisch"))
                and self.entity(MODE) is new):
            began = old.last_changed.timestamp()
            changed = new.last_changed.timestamp()
            if 0 < began < changed and 0 <= now-changed < 5:
                # The existing return markers are for neutralising an owned
                # dispatch. They do not depend on the optional house edge.
                candidate = True
                if old.state == "NOM":
                    self.nom_return_from_ts, self.return_to_auto_ts = began, changed
                elif new.state == "Automatisch":
                    # Preserve the normal diagnostic heartbeat for an idle
                    # return. A later write cannot turn it into a transfer.
                    refresh = refresh or self.return_to_auto_ts is not None
                    self.return_to_auto_ts = None
                    writer = self.entity(self.hw.get("writer_number"))
                    candidate = writer is not None and (number(writer.state) or 0) <= -50
                if changed > self._house_seen:
                    self._house_seen = changed
                    if candidate and self.recovery.started is None:
                        self._house_edge = (self.value("input_text.vp_plan_session"),
                                            dict(from_mode=old.state, from_ts=began,
                                                 to_mode=new.state, to_ts=changed))
                refresh = refresh or candidate
        if refresh:
            self.publish(now, self.snapshot(now))

    def publish(self, now, v):
        if self.closed:
            return
        mode = self.value(MODE)
        auto = mode == "Automatisch" and not self.job
        ev_limit, ev_reason = self.ev_status(now, v)
        ev_hold = ev_limit is not None
        if self.return_to_auto_ts is not None and (
                not 0 <= now-self.return_to_auto_ts < 5 or not v["healthy"]
                or mode not in ("Automatisch", self.wanted_mode if self.job else "Automatisch")):
            self.nom_return_from_ts = self.return_to_auto_ts = None
        self.end_reading(now, v, auto)
        self.settle_result(now, v, auto)
        plan = v["rows"]
        last = self.entity("sensor.vp_plan")
        attrs = getattr(last, "attributes", {})
        q = now//900*900
        if self.min_at > stamp(attrs.get("solve_started_at")):
            plan = []
        elif (not plan and last and last.state == "ready" and attrs.get("valid") is True
              and stamp(attrs.get("valid_until")) == q and q-900 <= stamp(attrs.get("solve_started_at")) < q
              and attrs.get("session_id") == self.value("input_text.vp_plan_session")
              and attrs.get("price_source") == self.value("input_select.vp_price_source") and now-q < 60):
            plan = None
        # Planned charging and reserve recovery share the same writer. A
        # different dispatch must never complete a reserve top-up.
        row = plan[0] if plan else {}
        scheduled = ((number(row.get("power_w")) or 0) > 0
                     and (row.get("lookahead") or row.get("band") == "low"))
        ack = v.get("ack")
        recovery_goal = min(ceil(v["minimum"]*2.5)/2.5, floor(v["high"]*2.5)/2.5) if v["healthy"] else None
        if not (auto and v["healthy"] and self.cfg["enabled"] and not scheduled and plan
                and v.get("ack_target") == recovery_goal and numeric(ack)
                and 0 < ack <= self.cfg["recovery_limit_w"] and self.value("sensor.vp_p1_status") == "ok"):
            ack = None
        current = self.stopped.confirmed_sample(now, self.recovery.started, v.get("tc"), ack, v["ta"])
        stopped = self.stopped.observed(v["soc"], v["minimum"], v["ac"], v["ta"],
                                        ack if current else None)
        watts = self.recovery.update(now, v["soc"], self.cfg, v["minimum"], v["guard"], plan,
                                     auto and v["healthy"] and not ev_hold, stopped=stopped, idle=v.get("idle", False))
        status = self.recovery.reason
        if self.job:
            status = "Laden" if self.job["kind"] == "charge" else "Verkopen"
            if "stop_pct" in self.job:
                status = "Laden tot " + format(self.job["stop_pct"],"g").replace(".",",") + "%"
            if self.job.get("sale_hold"):
                status = "Wacht op nieuw verkoopkwartier"
            if self.job.get("wake_phase"):
                status = "Wachten op omvormer"
        elif mode == "NOM":
            status = "Nul op de meter"
        elif self.notice and not watts:
            status = self.notice
            # A historic interruption must not look like a live loss of
            # dispatch once the independent feedback is healthy again.
            if (v["healthy"] and self.notice == REMOTE_INACTIVE
                    and self.final.get("reason") == REMOTE_INACTIVE):
                status = "Vorige opdracht gestopt · externe sturing hersteld"
        peak_floor = self.cfg["peak_floor_pct"]
        allowed, reason = self.peak.update(now, v["soc"], peak_floor, v["minimum"])
        capacity = number(self.model.get("capacity_wh"))
        high = v.get("high")
        maximum = high if numeric(high) and v["minimum"] < high <= 100 else None
        block = CONTROL_BLOCK if not v["healthy"] else EV_BLOCK if ev_hold else ""
        a = dict(self.cfg, minimum_pct=v["minimum"], maximum_pct=maximum, minimum_changed_ts=self.min_at,
                 capacity_kwh=capacity/1000 if capacity and capacity > 0 else None,
                 peak_resume_pct=peak_floor+1, peak_allowed=allowed, peak_reason=reason,
                 configured_pct=self.cfg["minimum_pct"], recovery_w=watts, active=bool(self.job),
                 status_text=status, reason=self.recovery.reason, wait_until_ts=self.recovery.deadline,
                 predicted_pct=self.recovery.predicted, soc_pct=v["soc"], sale_ok=v["available"] > 0,
                 sale_block=block or self.sale_allowed(now, "surplus", v["rows"]),
                 sale_solar_block=block or self.sale_allowed(now, "solar", v["rows"]),
                 sale_attempts=self.sale_attempts,
                 sale_floor_pct=v["sale_floor"], sale_available_kwh=round(v["available"],3), sale_price=v["sell"], buy_price=v["buy"],
                 last_result=self.final)
        a.update(self.job or {})
        # Report only the driver of the configured writer. Never infer its
        # version from the installation helper or from another battery.
        writer = self.hw.get("writer_number")
        device = self.entity(writer) if isinstance(writer, str) and writer.startswith("number.") else None
        a["nom_supported"] = False
        if device and device.state not in ("unavailable", "unknown"):
            label = device.attributes.get("driver")
            if isinstance(label, str) and re.fullmatch(r"VitaPower NL [0-9]{1,4}\.[0-9]{1,6}\.[0-9]{1,6}(?:(?:b|rc)[0-9]{1,6})?", label):
                a["driver"] = label
                a["nom_supported"] = device.attributes.get("nom_supported") is True and number(device.state) is not None
        # Explain why a new selection is unavailable. This is not dispatch
        # permission. The writer checks live limits again, independent of EMHASS.
        a["nom_block"] = block or ""
        if not a["nom_supported"]:
            a["nom_block"] = "De gekoppelde driver ondersteunt NOM niet of is niet beschikbaar."
        elif self.job:
            a["nom_block"] = "Stop eerst de actieve opdracht."
        elif not v["healthy"]:
            a["nom_block"] = v.get("problem") or CONTROL_BLOCK
        elif self.value("sensor.vp_p1_status") != "ok":
            a["nom_block"] = "Wacht op actuele P1-metingen."
        if self.nom_return_from_ts is not None:
            selector = self.entity(MODE)
            if (not auto or a["nom_block"]
                    or selector is None or selector.last_changed.timestamp() != self.return_to_auto_ts
                    or self.value("input_boolean.vp_remote_owned") != "on"
                    or self.value(self.hw.get("remote_active")) != "on"
                    or not self.hw.get("remote_option")
                    or self.value(self.hw.get("writer_select")) != self.hw["remote_option"]):
                self.nom_return_from_ts = self.return_to_auto_ts = None
        a.update(return_to_auto_ts=self.return_to_auto_ts, nom_return_from_ts=self.nom_return_from_ts)
        a["house_transition"] = self._house_transition(now, v, a, device)
        # The normal panel heartbeat already samples this installation. Do not
        # poll the inverter or add an automation to decide between equal plans.
        if (auto and not ev_hold and not watts and self.value("sensor.vp_p1_status") == "ok"
                and self.value("binary_sensor.vp_huispiek") == "off"
                and self.value("input_boolean.vp_calibration_hold") == "off"):
            try:
                from .driver.zero_restart import sleeping_reference
                reference = sleeping_reference(self.entry.runtime_data["driver"].controller)
                if reference:
                    a["sleeping_reference"] = reference
            except Exception:
                # No optional hint while data or a live permit is missing.
                pass
        if self.ev:
            a.update(ev_enabled=True, ev_limit_w=ev_limit, ev_reason=ev_reason)
            if ev_hold:
                status = "Laadpaal heeft voorrang"
                if ev_limit == 0 or mode == "NOM":
                    status = "Thuisaccu wacht"
                a.update(status_text=status, peak_allowed=False, peak_reason="Piekopvang geblokkeerd door laadpaalvoorrang.",
                         sale_ok=False, sale_available_kwh=0, recovery_w=0)
                watts = 0
        try:
            a["charge_shadow"], a["charge_dips"] = self.observe_charge(now, v, mode, watts)
        except Exception:
            # An unavailable diagnostic must never interrupt the control heartbeat.
            a["charge_shadow"] = {"status": "unavailable"}
            _, a["charge_dips"] = self.charge_watch.reset("observation_error")
        # Observe every acknowledged discharge, but only restrict automatic
        # house support. Never revive an expired plan, sale or peak request.
        target = v.get("ack_target")
        floor_pct = ceil(v["minimum"]*2.5)/2.5
        valid = v["healthy"] and self.value("sensor.vp_p1_status") == "ok"
        policy = self.value("input_select.vp_netverkoop")
        house = (auto and not ev_hold and not watts and numeric(row.get("power_w"))
                 and row["power_w"] < 0 and (row.get("lookahead") is True or row.get("band") == "high"))
        matched = numeric(target) and target == floor_pct
        # A manual sale option does not imply a sale. Only extend the stop at
        # the confirmed house floor, never permission to retry a discharge.
        button_floor = (policy == "Alleen met knop" and house and matched
                        and self.value("binary_sensor.vp_netverkoop_vrijgegeven") == "off"
                        and numeric(v.get("grid")) and v["grid"] >= 0)
        allowed = (policy == "Uit" and house and valid and v["soc"] > floor_pct+.400001
                   and (v.get("ack") == 0 or matched))
        house_floor = (valid and house and matched and (policy == "Uit" or button_floor)
                       and numeric(v.get("ack")) and v["ack"] <= -100 and v["soc"] <= floor_pct+.800001
                       and number(self.value(self.hw.get("writer_number"))) == v["ack"])
        dc = self._floor_dc(now) if house_floor and abs(v["ac"]) <= 45 else None
        a["discharge_watch"] = self.discharge_watch.observe(
            now, v, auto=auto, allowed=allowed, valid=valid, house_floor=house_floor, floor_dc=dc,
            guard_floor=(auto and policy == "Uit") or button_floor,
            reset=mode in ("Stand-by", "Laden") or (auto and scheduled and v.get("ack", None) == 0
                                                   and self.discharge_watch.status not in ("blocked", "near_floor")))
        try:
            a["plan_probe"] = self._plan_probe(now, v, ev_hold)
        except Exception:
            # The shadow observation cannot prevent the existing heartbeat.
            pass
        self._report(status, a)

    async def mode(self, value, context=None):
        # Open the transient option only after the request has passed validation.
        # Selecting an unsupported mode directly in HA must not suspend the plan.
        if value == "Verkopen":
            selector = self.entity(MODE)
            options = selector.attributes.get("options") if selector is not None else None
            if options and value not in options:
                before = selector.state
                # During an update HA can still have the previous YAML loaded.
                base = ["Automatisch", "Laden", "Ontladen", "Stand-by"]
                if before not in options or list(options) not in (base, [*base, "NOM"]):
                    raise HomeAssistantError("Controleer de standen van de accubediening.")
                await self.hass.services.async_call(
                    "input_select", "set_options", {"entity_id": MODE, "options": [*options, value]},
                    blocking=True, context=context)
                if self.value(MODE) != before:
                    raise HomeAssistantError("De accustand is intussen gewijzigd.")
        await self.hass.services.async_call("input_select", "select_option",
                                           {"entity_id": MODE, "option": value}, blocking=True, context=context)
        if self.value(MODE) != value:
            raise HomeAssistantError("Accubediening kon de gekozen stand niet bevestigen.")

    async def finish(self, reason, context=None):
        if not self.job:
            return
        j = self.job
        now = time()
        v = self.snapshot(now)
        if j["until_ts"] and self.value(MODE) == self.wanted_mode and v["healthy"]:
            try:
                self.account(now, v)
            except ValueError:
                reason = "Meetonderbreking tijdens opdracht."
            if reason in NORMAL_STOPS:
                self.return_to_auto_ts = now
        # Observe measured export only after stopping an existing battery sale.
        # Do not carry over a PV-only sale, failed start or superseded command.
        tail = None
        last = self.meter.previous
        if (j["kind"] == "sell" and j["source"] != "solar" and j["until_ts"]
                and last and last[1] > 45 and self.value(MODE) == self.wanted_mode):
            confirmed = self.sale_confirmed_at is not None and 0 <= now-self.sale_confirmed_at <= 16
            tail = SaleTail(min(now, j["until_ts"]), last, j["power_w"],
                            v.get("ac") if confirmed else None,
                            number(self.value(self.hw.get("writer_number"))))
        j["until_ts"] = 0
        self.publish(now, v)
        # A simultaneous user mode change has precedence. Do not turn control on.
        if self.value(MODE) == self.wanted_mode:
            await self.mode("Automatisch", context)
        self.final = {k:j.get(k) for k in ("kind", "session_count", "session_started_ts")}
        self.final.update(self.totals(self.meter, self.session_meter))
        self.sale_tail = tail
        if tail or self.meter.pending or self.session_meter.pending:
            self.last_meters = self.meter, self.session_meter
        else:
            self.last_meters = None
        if j["kind"] == "charge":
            self.final.update(goal_pct=self.requested_goal, limit_pct=j["target_pct"],
                              measured_pct=v["soc"], measured_ts=v.get("ts"))
        verify_end = j["kind"] == "charge" and reason in (
            "Laaddoel bereikt", "Laaddoel overschreden", "Doel kort gemeten, accustand teruggezakt",
            "Laden gestopt binnen één meetstap van het doel")
        if "stop_pct" in j and numeric(v["soc"]):
            reason += (" · gemeten " + format(v["soc"], "g").replace(".", ",")
                       + "% · doel " + format(j["stop_pct"], "g").replace(".", ",") + "%")
        self.final.update(reason=reason, finished_ts=time())
        self.notice = reason
        if verify_end:
            goal = self.final["goal_pct"]
            self.end_check = ChargeEndCheck(self.final["finished_ts"], goal, v["soc"], v.get("ack"))
            # A higher driver sample may already have disappeared from the panel.
            # Carry it forward only for this command, never for its successor.
            runtime = self.entry.runtime_data
            if runtime.get("vp_charge_completed_id") == j["id"]:
                peak = runtime.get("vp_charge_completed_soc")
                if numeric(peak) and goal <= peak <= 100:
                    self.end_check.peak = max(peak, v["soc"])
                if v["soc"] < goal:
                    self.end_check.fell_back = True
            self.notice = "Laden gestopt · eindstand wordt gecontroleerd · doel " + format(goal,"g").replace(".",",") + "%"
            self.final.update(outcome="pending", verdict=self.notice)
        self.job = None
        self.publish(time(), self.snapshot(time()))

    async def on_charge_sample(self, event):
        """Wake the existing, serialized controller on a fresh goal report."""
        j = self.job
        if (self.closed or not j or j["kind"] != "charge" or self.lock.locked()
                or self.value(MODE) != "Laden"):
            return
        sample = event.data.get("new_state")
        if (sample is None or sample.attributes.get("restored")
                or sample.attributes.get("unit_of_measurement") != "%"):
            return
        at = number(sample.attributes.get("source_reported_ts"))
        level = number(sample.state)
        now = time()
        if (not numeric(at) or not j["started_ts"] <= at <= now < j["until_ts"]
                or now-at > 5 or not numeric(level)
                or not j.get("stop_pct",j["target_pct"]) <= level <= 100):
            return
        # No separate writer or stored permission. Re-read all guards and
        # the current SOC inside tick. The ordinary heartbeat remains active.
        await self.tick(None)

    async def tick(self, _):
        if self.closed or self.lock.locked():
            return
        async with self.lock:
            now = time()
            v = self.snapshot(now)
            try:
                self.signal_watch.observe(now, v, self.value("sensor.vp_p1_status"))
            except Exception:
                # A diagnostic failure cannot inhibit the controller.
                self.signal_watch = SignalWatch()
            if (not self.resume_checked and not self.resume_cancelled and not self.job
                    and self.entry.runtime_data.get("restart_verified") is True
                    and self.hass.is_running is True):
                from .restart_intent import try_resume
                try:
                    await try_resume(self, now, v)
                except Exception:
                    # An invalid checkpoint can never suppress the normal heartbeat.
                    self.resume_checked = True
                    self.notice = "Opdracht niet hervat. Controleer de oorspronkelijke keuze."
                now = time()
                v = self.snapshot(now)
            if self.job:
                if self.ev and self.ev_status(now, v)[0] is not None:
                    await self.finish("Gestopt door laadpaalvoorrang")
                    return
                try:
                    reason = (self.measure(now, v) if self.value(MODE) == self.wanted_mode
                              else "Andere stand gekozen")
                except ValueError as exc:
                    reason = str(exc)
                if reason:
                    # Include the primary sample that ended an observed rest.
                    # finish() expires the job before publishing, so that
                    # sample would otherwise be lost. Never extend a rest on
                    # the panel clock or let diagnostics delay a stop.
                    if self.charge_watch.active is not None:
                        try:
                            self.observe_charge(now, v, self.value(MODE), 0)
                        except Exception:
                            self.charge_watch.reset("observation_error")
                    await self.finish(reason)
                    return
            self.publish(now, v)
            # Alleen een bovengrens bewaren, nooit toestemming of een opdracht.
            # Eerste publicatie tijdens setup en handmatige acties schrijven dit niet.
            limit = self.recovery.wait_limit
            if (not self.closed and self.hass.is_running is True
                    and self.entry.data.get(WAIT_LIMIT) != limit
                    and self.hass.config_entries.async_get_entry(self.entry.entry_id) is self.entry):
                data = dict(self.entry.data)
                if limit is None:
                    data.pop(WAIT_LIMIT, None)
                else:
                    data[WAIT_LIMIT] = limit
                self.hass.config_entries.async_update_entry(self.entry, data=data)

    async def handle(self, call):
        if call.context.user_id:
            user = await self.hass.auth.async_get_user(call.context.user_id)
            if (not user or not user.is_active or not user.permissions.check_entity(MODE, POLICY_CONTROL)
                    or (call.data.get("action") == "settings" and not user.is_admin)):
                raise Unauthorized(context=call.context, entity_id=MODE, permission=POLICY_CONTROL)
        # A permitted user action supersedes a saved choice even while tick()
        # owns the lock and is awaiting the checkpoint or a permission lookup.
        self.resume_cancelled = True
        async with self.lock:
            if self.closed:
                raise HomeAssistantError("Bediening wordt opnieuw geladen.")
            data = dict(call.data)
            action = data.pop("action", None)
            sale = action == "start" and data.get("kind") == "sell"
            # A delayed edit or cancellation cannot affect a replacement. The ID
            # is a precondition only. Every new job gets its own fresh ID.
            conditional = action in ("start", "stop") and "command_id" in data
            if conditional:
                expected = data.pop("command_id")
                if (not self.job or not isinstance(expected, str) or expected != self.job["id"]
                        or (action == "start" and (time() >= self.job["until_ts"]
                                                   or self.value(MODE) != self.wanted_mode))):
                    reason = "De actieve opdracht is gewijzigd."
                    if sale:
                        self.record_sale(data.get("source"), False, reason)
                    raise HomeAssistantError(reason)
            if action == "stop":
                await self.finish("Gestopt", call.context)
                return
            now = time()
            v = self.snapshot(now)
            try:
                if action == "settings":
                    if self.job:
                        raise ValueError("Stop de actieve opdracht voordat je de reserve aanpast.")
                    cfg = settings({**self.cfg, **data})
                    if not v["high"] or cfg["minimum_pct"] >= v["high"]:
                        raise ValueError("Kies een reserve onder de laadgrens.")
                    self.hass.config_entries.async_update_entry(self.entry, data={**self.entry.data,"reserve":cfg})
                    if any(cfg[k] != self.cfg[k] for k in cfg if k != "peak_floor_pct"):
                        self.recovery.reset()
                    self.cfg = cfg
                    self.notice = ""
                    self.publish(now, self.snapshot(now))
                    return
                if action != "start" or not v["healthy"]:
                    raise ValueError(CONTROL_BLOCK)
                if self.ev and self.ev_status(now, v)[0] is not None:
                    raise ValueError(EV_BLOCK)
                if conditional and self.job["kind"] == "charge":
                    j = self.job
                    runtime = self.entry.runtime_data
                    if (v["soc"] >= min(v["high"], j.get("stop_pct", j["target_pct"]))
                            or ("stop_pct" in j and v["high"] < j["target_pct"])
                            or j["id"] in (runtime.get("vp_charge_completed_id"), runtime.get("vp_charge_limit_changed_id"))):
                        raise ValueError("De laadopdracht is beëindigd. Open de bediening opnieuw.")
                if data.get("kind") == "sell":
                    reason = self.sale_allowed(now, data.get("source"), v["rows"])
                    if reason:
                        raise ValueError(reason)
                job = start(data, dt_util.now(), v["soc"], v["minimum"], v["high"], v["sale_floor"])
            except ValueError as exc:
                if sale:
                    self.record_sale(data.get("source"), False, str(exc))
                raise HomeAssistantError(str(exc)) from None
            if self.end_check is not None:
                self.end_reading(now, v, False)
            previous = self.job
            if (previous and previous["kind"] == job["kind"] and now < previous["until_ts"]
                    and self.value(MODE) == self.wanted_mode):
                job.update(session_started_ts=previous["session_started_ts"], session_count=previous["session_count"]+1)
            else:
                job.update(session_started_ts=job["started_ts"], session_count=1)
                self.session_meter = Meter()
            self.nom_return_from_ts = self.return_to_auto_ts = None
            self.sale_confirmed_at = None
            self.job_user = call.context.user_id
            self.job = dict(job, id=uuid4().hex, actual_w=0, eta_min=None)
            self.last_progress = now
            self.meter = Meter()
            self.job.update(self.totals(self.meter, self.session_meter))
            self.requested_goal = job.get("stop_pct", data.get("target_pct", job["target_pct"]))
            self.manual_stop = StoppedNearTarget()
            self.charged_after_ack = False
            self.notice = ""
            self.wanted_mode = "Laden" if job["kind"] == "charge" else "Verkopen"
            self.publish(time(), v)
            try:
                await self.mode(self.wanted_mode, call.context)
            except BaseException:
                if sale:
                    self.record_sale(job["source"], False, "Stand Verkopen niet bevestigd.")
                self.job["until_ts"] = 0
                self.publish(time(), self.snapshot(time()))
                raise
            if sale:
                self.record_sale(job["source"], True, "Stand Verkopen bevestigd.")

    @callback
    def close(self):
        if self.closed:
            return
        self.closed = True
        self.entry.runtime_data.pop("restart_panel", None)
        self.entry.runtime_data.pop("vp_bediening", None)
        self.entry.runtime_data.pop("ev_guard", None)
        self.hass.services.async_remove(DOMAIN, SERVICE)

    @callback
    def attach(self, on_remove):
        """Subscribe only while the registered sensor is loaded."""
        from homeassistant.helpers.event import async_track_state_change_event

        hass = self.hass
        if hass.services.has_service(DOMAIN, SERVICE):
            raise HomeAssistantError("De bediening voor deze installatie is al actief.")
        hass.services.async_register(DOMAIN, SERVICE, self.handle)
        on_remove(self.close)
        self.entry.runtime_data["vp_bediening"] = True
        self.entry.runtime_data["restart_panel"] = self
        if self.ev:
            self.entry.runtime_data["ev_guard"] = self.ev.guard
            # Respond to an EV session between ticks. Do not operate the charger.
            config = self.ev.config
            session = config.get("session") if hasattr(config, "get") else None
            if isinstance(session, str) and session.startswith("binary_sensor."):
                on_remove(async_track_state_change_event(hass, [session], self.tick))
        @callback
        def observe_timing(event):
            self.peak_timing.changed(hass.states, event.data)

        on_remove(async_track_state_change_event(hass, list(PeakTiming.WATCH), observe_timing))
        on_remove(async_track_state_change_event(hass, ["sensor.vp_soc"], self.on_charge_sample))
        on_remove(async_track_state_change_event(hass, [MODE], self.on_mode_change))
        on_remove(async_track_state_change_event(hass, [
            "input_boolean.vp_control_enabled", "input_boolean.vp_calibration_hold"
        ], self.on_restart_guard))
        on_remove(async_track_time_interval(hass, self.tick, timedelta(seconds=1)))
        now = time()
        self.publish(now, self.snapshot(now))
