"""Short-lived intents for the existing single writer. No direct battery calls."""
import asyncio
from datetime import timedelta
from math import isfinite
from time import time
from uuid import uuid4

from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .reserve import Meter, PeakWindow, Recovery, StoppedNearTarget, numeric, sale_info, settings, stamp, start

ENTITY = "sensor.vp_bediening"
MODE = "input_select.vp_mode"
SERVICE = "opdracht"
WAIT_LIMIT = "reserve_wait_limit_ts"
NORMAL_STOPS = {"Gestopt", "Eindtijd bereikt", "Laaddoel bereikt", "Verkoopgrens bereikt",
                "Energiehoeveelheid bereikt", "Laden gestopt binnen één meetstap van het doel"}


def number(value):
    try:
        result = float(value)
        return result if isfinite(result) and type(value) is not bool else None
    except (TypeError, ValueError, OverflowError):
        return None


class Panel:
    def __init__(self, hass, entry):
        self.hass, self.entry = hass, entry
        self.hw = entry.runtime_data.get("hardware", {})
        self.model = entry.runtime_data.get("planner", {}).get("model", {})
        self.cfg = settings(entry.data.get("reserve", {}))
        self.job = None
        self.lock = asyncio.Lock()
        self.peak = PeakWindow()
        self.recovery = Recovery(startup_at=time() if hass.is_running is False else None,
                                 wait_limit=entry.data.get(WAIT_LIMIT))
        self.stopped = StoppedNearTarget()
        self.min_at = 0
        self.last_minimum = None
        self.notice = ""
        self.final = {}
        self.last_meters = None
        self.return_to_auto_ts = None
        self.closed = False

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

    def sale_allowed(self, now, source, rows):
        if self.value("input_select.vp_netverkoop") not in ("Alleen met knop","Automatisch na koken"):
            return "Zet Netverkoop eerst op Alleen met knop of Automatisch na koken."
        if (rows is not None and (not rows or (source != "solar" and not rows[0].get("lookahead")))):
            return "Voor verkoop is een actueel plan nodig. Kies Vooruit plannen voor accuverkoop."
        cooker = self.value("input_text.vp_kookstatus")
        if cooker == "unknown":
            return "Sla de optionele kooksensor leeg op of kies een werkende sensor."
        if cooker != "":
            e = self.entity(cooker) if cooker and cooker.startswith("binary_sensor.") else None
            if not e or e.state != "off" or now-e.last_changed.timestamp() < 300:
                return "Wacht tot de kooksensor vijf minuten uit is."
        return ""

    def snapshot(self, now):
        soc, ts = self.sample("soc", now, 20, "%")
        if soc is not None and not 0 <= soc <= 100:
            soc = None
        ac, ta = self.sample("battery_power", now, 16, "W")
        grid, tg = self.sample("grid_power", now, 5, "W")
        ack, tc = self.sample("confirmed_setpoint", now, 16, "W")
        if self.value("binary_sensor.vp_dispatch_confirmed") != "on":
            ack = None
        low = number(self.value(self.hw.get("soc_min")))
        high = number(self.value(self.hw.get("soc_max")))
        model_floor = number(self.model.get("soc_min")) or 0
        guard = max(10, low or 0)
        minimum = max(guard, model_floor, self.cfg["minimum_pct"])
        status_id = er.async_get(self.hass).async_get_entity_id(
            "sensor", DOMAIN, f"{self.entry.entry_id}_installation_status") or "sensor.vp_installatiestatus"
        healthy = (low is not None and high is not None and 0 <= low <= minimum < high <= 100
                   and soc is not None and ac is not None and grid is not None
                   and self.value("input_boolean.vp_control_enabled") == "on"
                   and self.value("input_boolean.vp_control_paused") == "off"
                   and self.value("input_boolean.vp_remote_owned") == "on"
                   and self.value(status_id) == "gereed"
                   and self.value(self.hw.get("remote_active")) == "on"
                   and all(self.value(self.hw.get(k)) == "off" for k in
                           ("battery_fault", "battery_warning", "inverter_fault", "system_fault")))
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
        return dict(soc=soc, minimum=minimum, high=high, guard=guard, healthy=healthy, grid=grid,
                    ac=ac, ta=ta, tg=tg, ack=ack, idle=idle, rows=rows, sale_floor=floor, available=available,
                    buy=number(row.get("price")), sell=number(row.get("export_price")))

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
        source = self.price_source()
        for meter, start_at in ((self.session_meter, j["session_started_ts"]), (self.meter, j["started_ts"])):
            if start_at <= at <= j["until_ts"]:
                meter.add(at, watts, price, gap, billed=billed, now=now, source=source)
        j.update(self.totals(self.meter, self.session_meter), actual_w=watts)
        return watts

    def measure(self, now, v):
        j = self.job
        charge = j["kind"] == "charge"
        if now >= j["until_ts"]:
            return "Eindtijd bereikt"
        if not v["healthy"]:
            return "Bediening of meting onderbroken"
        soc = v["soc"]
        if charge:
            if soc >= min(v["high"], j["target_pct"]):
                return "Laaddoel bereikt"
            if self.manual_stop.observed(soc, j["target_pct"], v["ac"], v["ta"], v.get("ack")):
                return "Laden gestopt binnen één meetstap van het doel"
        else:
            q = now//900 * 900
            plan = self.entity("sensor.vp_plan")
            carry = (not v["rows"] and now-q < 60 and j["started_ts"] < q
                     and plan is not None and plan.state == "ready"
                     and stamp(plan.attributes.get("valid_until")) == q
                     and plan.attributes.get("valid") is True)
            j["sale_hold"] = carry
            reason = self.sale_allowed(now, j["source"], None if carry else v["rows"])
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
                estimates.append(max(0,j["target_pct"]-soc)*cap*0.6/(watts*eff))
            if cap and not charge and j["source"] != "solar" and v["ac"] > 45:
                eff = number(self.model.get("discharge_efficiency")) or 1
                estimates.append(max(0,soc-j["target_pct"])*cap*0.6*eff/v["ac"])
        j["eta_min"] = round(min(estimates), 1)
        if watts > 45:
            self.last_progress = now
        elif now-self.last_progress > 180 and j["source"] not in ("solar","surplus"):
            return "Drie minuten zonder meetbare voortgang"
        return ""

    def publish(self, now, v):
        if self.closed:
            return
        mode = self.value(MODE)
        auto = mode == "Automatisch" and not self.job
        if self.return_to_auto_ts is not None and (
                not 0 <= now-self.return_to_auto_ts < 5 or not v["healthy"]
                or mode not in ("Automatisch", self.wanted_mode if self.job else "Automatisch")):
            self.return_to_auto_ts = None
        if self.last_meters:
            price = v["buy"] if self.final["kind"] == "charge" else v["sell"]
            for meter in self.last_meters:
                meter.settle(now, self.price_source(), price)
            self.final = {**self.final, **self.totals(*self.last_meters)}
            if not any(meter.pending for meter in self.last_meters):
                self.last_meters = None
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
        stopped = self.stopped.observed(v["soc"], v["minimum"], v["ac"], v["ta"],
                                        v.get("ack") if auto and v["healthy"] and self.cfg["enabled"] else None)
        watts = self.recovery.update(now, v["soc"], self.cfg, v["minimum"], v["guard"], plan,
                                     auto and v["healthy"], stopped=stopped, idle=v.get("idle", False))
        status = self.recovery.reason
        if self.job:
            status = "Laden" if self.job["kind"] == "charge" else "Verkopen"
            if self.job.get("sale_hold"):
                status = "Wacht op nieuw verkoopkwartier"
        elif self.notice and not watts:
            status = self.notice
        floor = self.cfg["peak_floor_pct"]
        allowed, reason = self.peak.update(now, v["soc"], floor, v["minimum"])
        capacity = number(self.model.get("capacity_wh"))
        a = dict(self.cfg, minimum_pct=v["minimum"], minimum_changed_ts=self.min_at,
                 capacity_kwh=capacity/1000 if capacity and capacity > 0 else None,
                 return_to_auto_ts=self.return_to_auto_ts,
                 peak_resume_pct=floor+1, peak_allowed=allowed, peak_reason=reason,
                 configured_pct=self.cfg["minimum_pct"], recovery_w=watts, active=bool(self.job),
                 status_text=status, reason=self.recovery.reason, wait_until_ts=self.recovery.deadline,
                 predicted_pct=self.recovery.predicted, soc_pct=v["soc"], sale_ok=v["available"] > 0,
                 sale_floor_pct=v["sale_floor"], sale_available_kwh=round(v["available"],3), sale_price=v["sell"], buy_price=v["buy"],
                 friendly_name="VP bediening", last_result=self.final)
        a.update(self.job or {})
        self.hass.states.async_set(ENTITY, status, a)

    async def mode(self, value, context=None):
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
        j["until_ts"] = 0
        self.publish(now, v)
        # A simultaneous user mode change has precedence. Do not turn control on.
        if self.value(MODE) == self.wanted_mode:
            await self.mode("Automatisch", context)
        self.final = {k:j.get(k) for k in ("kind", "session_count", "session_started_ts")}
        self.final.update(self.totals(self.meter, self.session_meter))
        if self.meter.pending or self.session_meter.pending:
            self.last_meters = self.meter, self.session_meter
        else:
            self.last_meters = None
        self.final.update(reason=reason, finished_ts=time())
        self.notice = reason
        self.job = None
        self.publish(time(), self.snapshot(time()))

    async def tick(self, _):
        if self.closed or self.lock.locked():
            return
        async with self.lock:
            now = time()
            v = self.snapshot(now)
            if self.job:
                try:
                    reason = (self.measure(now, v) if self.value(MODE) == self.wanted_mode
                              else "Andere stand gekozen")
                except ValueError as exc:
                    reason = str(exc)
                if reason:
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
        async with self.lock:
            if self.closed:
                raise HomeAssistantError("Bediening wordt opnieuw geladen.")
            data = dict(call.data)
            action = data.pop("action", None)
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
                    raise ValueError("Controleer de hoofdschakelaar, meetgegevens en regelstatus.")
                if data.get("kind") == "sell":
                    reason = self.sale_allowed(now, data.get("source"), v["rows"])
                    if reason:
                        raise ValueError(reason)
                job = start(data, dt_util.now(), v["soc"], v["minimum"], v["high"], v["sale_floor"])
            except ValueError as exc:
                raise HomeAssistantError(str(exc)) from None
            previous = self.job
            if (previous and previous["kind"] == job["kind"] and now < previous["until_ts"]
                    and self.value(MODE) == self.wanted_mode):
                job.update(session_started_ts=previous["session_started_ts"], session_count=previous["session_count"]+1)
            else:
                job.update(session_started_ts=job["started_ts"], session_count=1)
                self.session_meter = Meter()
            self.return_to_auto_ts = None
            self.job = dict(job, id=uuid4().hex, actual_w=0, eta_min=None)
            self.last_progress = now
            self.meter = Meter()
            self.job.update(self.totals(self.meter, self.session_meter))
            self.manual_stop = StoppedNearTarget()
            self.notice = ""
            self.wanted_mode = "Laden" if job["kind"] == "charge" else "Verkopen"
            self.publish(time(), v)
            try:
                await self.mode(self.wanted_mode, call.context)
            except BaseException:
                self.job["until_ts"] = 0
                self.publish(time(), self.snapshot(time()))
                raise

    @callback
    def close(self):
        self.closed = True
        self.hass.services.async_remove(DOMAIN, SERVICE)
        self.hass.states.async_remove(ENTITY)


def setup_panel(hass, entry):
    panel = Panel(hass, entry)
    if hass.services.has_service(DOMAIN, SERVICE) or hass.states.get(ENTITY):
        raise HomeAssistantError("De naam voor VP bediening is al bezet.")
    entry.runtime_data["vp_bediening"] = True
    hass.services.async_register(DOMAIN, SERVICE, panel.handle)
    entry.async_on_unload(panel.close)
    entry.async_on_unload(async_track_time_interval(hass, panel.tick, timedelta(seconds=1)))
    panel.publish(time(), panel.snapshot(time()))
