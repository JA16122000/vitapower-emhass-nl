# Embedded under vitapower_setup, December 2026. See WIJZIGINGEN.txt.
"""Installation checks for one wizard, one measured phase and one local writer.

The app's limits have no independently verified readback. Local limits only
restrict the command. They are never evidence that the app authorizes it.
"""
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from math import ceil, floor, isfinite, sqrt
import re
from time import monotonic, time

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import DOMAIN, MAX_CHARGE_W
from .entity import source_available
from .panel import panel_state

SETUP = DOMAIN
PROFILE = re.compile(r"(plug|fixed)_(4|8|12|16)(?:@(single|L[123])-(16|20|25|32|35|40|50|63))?")
MAX_DISCHARGE_W = 3680
P1 = {
    "grid": ("sensor.vp_grid_power", "power", "W", 30000),
    "voltage": ("sensor.vp_voltage", "voltage", "V", 253),
    "current": ("sensor.vp_grid_current", "current", "A", 100),
}
HARDWARE = {
    "writer_number": ("number", "power_setpoint"),
    "writer_select": ("select", "control_mode"),
    "remote_active": ("binary_sensor", "dispatch_active"),
    "inverter_voltage": ("sensor", "grid_voltage"),
    "charge_limit": ("sensor", "max_charge_power"),
    "discharge_limit": ("sensor", "max_discharge_power"),
    "soc_min": ("sensor", "discharge_cutoff_soc"),
    "soc_max": ("sensor", "charge_cutoff_soc"),
    **{key: ("binary_sensor", key) for key in
       ("battery_fault", "battery_warning", "inverter_fault", "system_fault")},
}
BATTERY = {"battery": ("ac_power", 1), "soc": ("state_of_charge", 1),
           "confirmed": ("dispatch_power", -1)}


class IdleTransition(HomeAssistantError):
    """Require proof of a still active, owned zero before any idle renewal."""


class DeferSleepingZero(HomeAssistantError):
    """The locked pre-read verified the previous zero. No new write or ACK."""


class WakeObservation(HomeAssistantError):
    """Observe an already released automatic wake. Never a zero permit."""
    verified_inactive = False


class WakeRequired(HomeAssistantError):
    """Power is forbidden. A qualified demand may end our own idle hold."""
    peak = None
    defer = None


class KeepZero(HomeAssistantError):
    """No release needed after checking the original hold under the lock."""


class CeasePower(HomeAssistantError):
    """Normal end of an existing own transfer. Never authorizes another load."""


@dataclass(frozen=True)
class ChargeHandover:
    """A validated, possibly narrower command within the original lease."""

    watts: int
    target: float


@dataclass(frozen=True)
class SaleHandover:
    """A continuing sale in HA sign convention, never an increased grant."""

    watts: int
    target: float


@dataclass(frozen=True)
class NomLimit:
    """Live load or surplus fell before dispatch. Only trim this direction."""

    watts: int
    target: float

    def narrows(self, requested):
        return 0 < self.watts <= requested or requested <= self.watts < 0


class ChargeRestriction(HomeAssistantError):
    """Report only fixed limit names and whole watts from the rejecting check."""

    def __init__(self, reason="charge restricted", **ceilings):
        super().__init__("VitaPower: " + reason)
        # Determine the actual limiting factor before rounding. A negative
        # import margin allows zero charge, never a discharge instruction.
        self.limiter = min(ceilings, key=ceilings.get)
        self.limits_w = {name: max(0, floor(w)) for name, w in ceilings.items()}


def require(ok, reason):
    if not ok:
        raise HomeAssistantError("VitaPower: " + reason)


def mapping(item):
    require(isinstance(item, Mapping), "incomplete configuration")
    return item


def finite(n):
    return type(n) in (int, float) and -1e15 < n < 1e15


def timestamp(raw):
    try:
        dt = datetime.fromisoformat(raw) if isinstance(raw, str) else raw
        if isinstance(dt, datetime) and dt.tzinfo:
            return dt.timestamp()
    except (ValueError, OverflowError, OSError):
        pass
    raise HomeAssistantError("VitaPower: invalid timestamp")


def state(hass, name):
    require(isinstance(name, str) and "." in name, "missing entity")
    s = hass.states.get(name)
    require(s is not None and not s.attributes.get("restored")
            and s.state not in ("unknown", "unavailable", "", None), name)
    return s


def value(hass, name, maximum, age=None, unit=None):
    s = state(hass, name)
    try:
        n = float(s.state)
    except (ValueError, TypeError, OverflowError):
        raise HomeAssistantError("VitaPower: invalid " + name) from None
    require(not isinstance(s.state, bool) and isfinite(n) and abs(n) <= maximum, name)
    if age is not None:
        require(0 <= time() - timestamp(s.last_reported) <= age, "stale " + name)
    if unit:
        require(s.attributes.get("unit_of_measurement") == unit, "wrong unit " + name)
    return n


@dataclass(frozen=True)
class Caps:
    charge_w: int
    discharge_w: int


@dataclass(frozen=True)
class Profile:
    name: str
    kwh: int
    phase: str
    fuse_a: int
    ceiling_w: int


def parse_profile(name):
    match = PROFILE.fullmatch(name) if isinstance(name, str) else None
    require(match, "unsupported profile")
    wiring, size, phase, fuse = match.groups()
    kwh = int(size)
    ceiling = 800 if wiring == "plug" else 2000 if kwh == 4 else 3680
    # The wizard omits the suffix only for its original single-phase 25 A setup.
    return Profile(name, kwh, phase or "single", int(fuse or 25), ceiling)


def sole_entry(hass, domain):
    entries = [e for e in hass.config_entries.async_entries(domain)
               if not e.disabled_by and e.source != "ignore"]
    require(len(entries) == 1 and entries[0].state.value == "loaded", "ambiguous installation")
    return entries[0]


def installation(hass):
    """Use the registered status, even if renamed. Never infer a profile from defaults."""
    wizard = sole_entry(hass, SETUP)
    config = mapping(getattr(wizard, "runtime_data", None))
    data = wizard.data
    require(data.get("installation_mode") in (None, "guided")
            and not (data.get("profile_change_pending") or data.get("release_update_pending")
                     or data.get("pending_helpers") or config.get("profile_change_pending"))
            and config.get("read_profile_revision") == data.get("profile_revision"), "profile pending")
    profile = parse_profile(config.get("confirmed_profile"))
    hw = mapping(config.get("hardware"))
    model = mapping(mapping(config.get("planner")).get("model"))
    require(profile.name == hw.get("installation_profile") == model.get("installation_profile")
            and model.get("capacity_wh") == profile.kwh * 1000, "configuration mismatch")
    registry = er.async_get(hass)
    eid = registry.async_get_entity_id("sensor", SETUP, f"{wizard.entry_id}_installation_status")
    row = registry.async_get(eid) if eid else None
    require(row and row.config_entry_id == wizard.entry_id and not row.disabled_by
            and not row.device_id and row.platform == SETUP, "missing wizard status")
    status = state(hass, eid)
    checks = status.attributes.get("checks")
    session = timestamp(state(hass, "input_text.vp_plan_session").state)
    at = timestamp(status.last_reported)
    require(0 < session <= at and 0 <= time() - at <= 35
            and status.attributes.get("confirmed_profile") == profile.name
            and isinstance(checks, (list, tuple))
            and [mapping(c).get("status") for c in checks if mapping(c).get("id") == "installation_profile"]
            == ["ok"], "unconfirmed profile")
    return wizard, profile, hw, mapping(config.get("meters")), status


def profile_context(hass):
    """Pin the profile revision across queued requests and identity waits."""
    try:
        wizard, profile, *_ = installation(hass)
    except HomeAssistantError:
        return None
    return wizard.entry_id, wizard.data.get("profile_revision"), profile.name


def verify_tower(ctrl, hw, meters):
    entry = sole_entry(ctrl.hass, DOMAIN)
    require(entry is ctrl.entry and hw.get("remote_option") == "on"
            and hw.get("release_option") == "auto", "different writer")
    registry = er.async_get(ctrl.hass)
    owners = set()

    def check(eid, domain, key):
        require(isinstance(eid, str) and eid.startswith(domain + "."), "missing driver channel")
        row = registry.async_get(eid)
        require(row and row.platform == DOMAIN and not row.disabled_by and row.device_id
                and row.config_entry_id == entry.entry_id
                and row.unique_id == f"{entry.data['driver']['serial']}_{key}", "different driver channel")
        owners.add(row.device_id)

    for key, (domain, suffix) in HARDWARE.items():
        check(hw.get(key), domain, suffix)
    for key, (suffix, sign) in BATTERY.items():
        meter = mapping(meters.get(key))
        require(finite(meter.get("polarity")) and meter["polarity"] == sign, "battery polarity")
        check(meter.get("entity"), "sensor", suffix)
    require(len(owners) == 1, "different battery devices")


def p1(hass, profile, meters, status, session_start):
    """Enforce the wizard mapping, channel identities and one coherent P1 sample."""
    phase = profile.phase.lower()
    expected = status.attributes.get("phase_sources")
    registry = er.async_get(hass)
    stamps, readings, owners, sources = [], [], set(), set()
    for key, (eid, channel, unit, maximum) in P1.items():
        saved = mapping(meters.get(key))
        src, sign = saved.get("entity"), saved.get("polarity")
        attrs = state(hass, eid).attributes
        require(isinstance(src, str) and src.startswith("sensor.")
                and finite(sign) and sign in (-1, 1)
                and attrs.get("source_entity") == src and not isinstance(attrs.get("source_polarity"), bool)
                and attrs.get("source_polarity") in (sign, str(int(sign))), "meter mapping")
        # A normalization update can trail a reported outage. Only veto
        # with the live source. It is never a fallback or a grant.
        live = hass.states.get(src)
        if live is not None:
            require(live.state not in ("unavailable", "unknown", "", None)
                    and not live.attributes.get("restored"), "P1 source lost")
        sources.add(src)
        if phase != "single":
            row = registry.async_get(src)
            require(mapping(expected).get(key) == src and sign == 1 and row
                    and row.platform == "homewizard" and not row.disabled_by
                    and row.device_id and row.config_entry_id and isinstance(row.unique_id, str)
                    and row.unique_id.endswith(f"_active_{channel}_{phase}_{unit.lower()}"), "P1 channel")
            owners.add((row.config_entry_id, row.device_id))
        raw = attrs.get("source_reported_ts")
        # Home Assistant can render the template attribute natively or as text.
        try:
            t = float(raw)
        except (TypeError, ValueError, OverflowError):
            raise HomeAssistantError("VitaPower: invalid P1 timestamp") from None
        require(not isinstance(raw, bool) and finite(t) and session_start <= t
                and 0 <= time() - t <= 5, "stale P1 sample")
        stamps.append(t)
        readings.append(value(hass, eid, maximum, 5, unit))
    if phase != "single":
        require(len(owners) == 1, "mixed P1 meters")
        entry_id, device_id = owners.pop()
        dev = dr.async_get(hass).async_get(device_id)
        require(dev and dev.model_id == "HWE-P1" and entry_id in dev.config_entries, "P1 device")
    watts, volts, amps = readings
    require(len(sources) == 3 and max(stamps) - min(stamps) <= 0.6 and volts >= 207
            and amps >= 0 and abs(watts) <= (amps + 1) * volts, "inconsistent P1 sample")
    return watts, volts, amps


class LocalLimits:
    revision = 2

    def __init__(self, hass):
        self.hass = hass

    def current(self, firmware):
        if not firmware or not firmware.verified or firmware.wrong_device:
            return None
        try:
            _, profile, *_ = installation(self.hass)
            charge = value(self.hass, "input_number.vp_charge_limit_w", 3680)
            discharge = value(self.hass, "input_number.vp_discharge_limit_w", 3680)
        except HomeAssistantError:
            return None
        if min(charge, discharge) < 0:
            return None
        return Caps(min(int(charge), MAX_CHARGE_W, profile.ceiling_w),
                    min(int(discharge), MAX_DISCHARGE_W, profile.ceiling_w))

    def status(self, firmware):
        if not firmware or not firmware.verified or firmware.wrong_device:
            return "firmware_unknown"
        return "local_only" if self.current(firmware) else "invalid"


def _returning_zero(ctrl, session, changed, now):
    """A completed local job or NOM can only neutralise its own live dispatch."""
    bus = ctrl.device.modbus_unit
    panel = panel_state(ctrl.hass, ctrl.entry)
    require(panel is not None, "no registered operation panel")
    at = timestamp(panel.last_reported)
    op = panel.attributes
    stop = op.get("return_to_auto_ts")
    last = op.get("last_result")
    nom_from = op.get("nom_return_from_ts")
    require(finite(stop) and timestamp(session) <= stop <= changed <= now
            and stop <= at <= now and now - stop < 5, "no recent operation end")
    origin = getattr(bus, "nom_mode_since", None)
    if nom_from is not None or origin is not None:
        # A timed job's last_result cannot substitute for an invalid NOM
        # transition. Repeated zeros must retain the original return instant.
        require(op.get("active") is False and finite(nom_from) and origin is not None
                and timestamp(session) <= nom_from == timestamp(origin) < stop == changed
                and getattr(bus, "nom_return_at", None) in (None, changed),
                "no recent NOM end")
    else:
        require((op.get("active") is True and op.get("kind") in ("charge", "sell")
                 and finite(op.get("started_ts")) and timestamp(session) <= op["started_ts"] <= stop
                 and finite(op.get("until_ts")) and op["until_ts"] == 0)
                or (op.get("active") is False and isinstance(last, Mapping)
                    and last.get("kind") in ("charge", "sell") and finite(last.get("finished_ts"))
                    and changed <= last["finished_ts"] <= now), "no recent operation end")
    require(ctrl.mode == "on" and bus.owned is not None and bus.pending is None
            and ctrl.device.dispatch_command is not None
            and ctrl.device.dispatch_command == bus.last_ack_command, "no owned dispatch")
    # Keep the exact pre-read mandatory even if a fresh plan arrives while
    # the command waits on the bus. _dispatch clears the pin on every exit.
    ctrl._holding_owned = bus.owned
    ctrl._nom_return_at = changed if nom_from is not None else None


def validate_plan(hass, session, mode, profile, *, zero_ctrl=None):
    """A regular plan or its original row during the bounded quarter handover."""
    plan = state(hass, "sensor.vp_plan")
    attrs = plan.attributes
    require(plan.state == "ready" and attrs.get("valid") is True
            and attrs.get("session_id") == session
            and attrs.get("installation_profile") == profile.name, "plan")
    now = time()
    start, generated, end = (timestamp(attrs.get(k)) for k in
                             ("solve_started_at", "generated_at", "valid_until"))
    q = int(now // 900) * 900
    require(timestamp(session) <= start <= generated <= now
            and end - 900 <= start <= generated < end
            and (end == q + 900 or (end == q and now < q + 60)), "plan expired")
    source = state(hass, "input_select.vp_price_source")
    prices = state(hass, "sensor.vp_prices")
    require(prices.attributes.get("source") == source.state == attrs.get("price_source")
            and timestamp(prices.last_updated) == timestamp(attrs.get("prices_updated_at")) <= start
            and value(hass, "sensor.vp_prices", 100000) > 0, "price source changed")
    for key in ("input_text.vp_release_session", "input_boolean.vp_control_enabled",
                "input_select.vp_strategy", "input_select.vp_price_source",
                "input_number.vp_main_limit_a", "input_number.vp_branch_limit_a",
                "input_number.vp_charge_limit_w", "input_number.vp_discharge_limit_w"):
        require(timestamp(state(hass, key).last_changed) <= start, "plan superseded")
    buffer = hass.states.get("input_number.vp_avondbuffer_kwh")
    if buffer:
        require(timestamp(buffer.last_changed) <= start, "plan superseded")
    strategy = state(hass, "input_select.vp_strategy").state
    slots = attrs.get("slots")
    require(strategy in ("Vooruit plannen", "Prijsbanden") and isinstance(slots, (list, tuple)), "plan")
    # Only examine the operative row and, for a handover, its successor.
    operative = None
    for edge in {end - 900, q}:
        matches = [s for s in slots if isinstance(s, Mapping) and timestamp(s.get("start")) == edge]
        require(len(matches) == 1 and timestamp(matches[0].get("end")) == edge + 900
                and matches[0].get("band") in ("low", "middle", "high", "unknown")
                and finite(matches[0].get("power_w"))
                and matches[0].get("lookahead", False) is (strategy == "Vooruit plannen"), "plan")
        if edge == end - 900:
            operative = matches[0]
    if mode == "Automatisch":
        changed = timestamp(state(hass, "input_select.vp_mode").last_changed)
        if changed > start:
            # Never use the previous row for power. Only the switch back
            # to Automatic may be newer than this otherwise valid plan.
            require(zero_ctrl is not None and now < end, "plan superseded")
            _returning_zero(zero_ctrl, session, changed, now)
            return None
    return operative


def _operation(hass, wizard, session, mode):
    """Read a live, non-restored authorization from the local control service."""
    item = panel_state(hass, wizard)
    require(item is not None, "no registered operation panel")
    op = item.attributes
    now = time()
    at = timestamp(item.last_reported)
    require(session <= at and 0 <= now-at <= 5 and type(op.get("active")) is bool
            and finite(op.get("minimum_pct")) and 10 <= op["minimum_pct"] <= 99
            and finite(op.get("recovery_w")) and 0 <= op["recovery_w"] <= 3680,
            "invalid operation")
    if op["active"]:
        require(isinstance(op.get("id"), str) and op["id"]
                and finite(op.get("started_ts")) and session <= op["started_ts"] <= now
                and finite(op.get("until_ts")) and now < op["until_ts"]
                and finite(op.get("power_w")) and 10 <= op["power_w"] <= 3680
                and finite(op.get("target_pct")) and 10 <= op["target_pct"] <= 100
                and type(op.get("override")) is bool
                and ((mode == "Laden" and op.get("kind") == "charge"
                      and op.get("source") in ("mixed", "grid", "solar"))
                     or (mode == "Verkopen" and op.get("kind") == "sell"
                         and op.get("source") in ("fixed", "max", "surplus", "solar"))),
                "invalid operation")
        if "stop_pct" in op:
            goal, limit = op["stop_pct"], op["target_pct"]
            require(mode == "Laden" and not op["override"]
                    and op["until_ts"] <= op["started_ts"] + 86400
                    and finite(goal) and 10 <= goal < limit <= 100
                    and goal == round(goal*2.5)/2.5 and limit == round(limit*2.5)/2.5
                    and round(goal*2.5)+1 == round(limit*2.5), "invalid charge stop")
    else:
        require(mode != "Laden" and "stop_pct" not in op, "charge not requested")
    return op


def _sale_limits(hass, op, row, low, soc):
    """Return maximum net export and protected SOC. Solar never needs battery power."""
    policy = state(hass, "input_select.vp_netverkoop")
    now = time()
    require(op.get("sale_hold", False) is False and policy.state in ("Alleen met knop", "Automatisch na koken")
            and timestamp(policy.last_changed) <= op["started_ts"]
            and row.get("lookahead") is True and timestamp(row["end"]) > now
            and op["source"] != "solar", "sale not requested")
    cooker = hass.states.get("input_text.vp_kookstatus")
    require(cooker and not cooker.attributes.get("restored") and isinstance(cooker.state, str),
            "cooker unknown")
    name = cooker.state
    if name:
        require(re.fullmatch(r"binary_sensor\.[a-z0-9_]+", name), "cooker unknown")
        off = state(hass, name)
        require(off.state == "off" and timestamp(off.last_changed) <= min(op["started_ts"], now-300),
                "cooker active")
    end = max(low, op["target_pct"])
    if op["override"] and op["source"] in ("fixed", "max"):
        return op["power_w"], end
    sale = mapping(row.get("sale"))
    require(row["power_w"] <= 0 and finite(sale.get("floor_pct")) and 0 <= sale["floor_pct"] < 100
            and finite(sale.get("house_reserve_pct")) and sale["house_reserve_pct"] >= 0
            and finite(sale.get("ac_wh_per_pct")) and sale["ac_wh_per_pct"] > 0, "sale unavailable")
    reserve = max(sale["floor_pct"], low + sale["house_reserve_pct"])
    return min(op["power_w"], (soc-reserve) * sale["ac_wh_per_pct"] * 4), max(end, reserve)


def _legacy_sale(hass, op, session):
    """Apply the same live surplus, policy and cooker checks to the old button."""
    pressed = timestamp(state(hass, "input_button.vp_netexport_kwartier").state)
    now = time()
    require(max(timestamp(session), timestamp(state(hass, "input_select.vp_mode").last_changed),
                timestamp(state(hass, "input_boolean.vp_control_enabled").last_changed)) <= pressed <= now
            and pressed // 900 == now // 900, "sale not requested")
    return {**op, "active": True, "kind": "sell", "source": "surplus", "override": False,
            "started_ts": pressed, "minimum_pct": op.get("minimum_pct", 10),
            "target_pct": 10, "power_w": MAX_DISCHARGE_W}


def _automatic_sale(hass, row, low, soc):
    """Distinguish an authorized evening sale from a peak in an idle slot."""
    offer = row.get("sale")
    if (row["power_w"] != 0 or not isinstance(offer, Mapping)
            or offer.get("automatic") is not True
            or not finite(offer.get("floor_pct")) or not 0 <= offer["floor_pct"] < 100
            or not finite(offer.get("house_reserve_pct")) or offer["house_reserve_pct"] < 0
            or not finite(offer.get("ac_wh_per_pct")) or offer["ac_wh_per_pct"] <= 0):
        return False
    floor_pct = max(offer["floor_pct"], low + offer["house_reserve_pct"])
    now = time()
    if (soc-floor_pct)*offer["ac_wh_per_pct"]*4 < 10 or timestamp(row["end"]) <= now:
        return False
    try:
        policy = state(hass, "input_select.vp_netverkoop")
        if policy.state != "Automatisch na koken":
            return False
        since = timestamp(state(hass, "input_text.vp_plan_session").state)
        cooked = timestamp(state(hass, "input_button.vp_koken_klaar").state)
        cooker = hass.states.get("input_text.vp_kookstatus")
        if (not cooker or cooker.attributes.get("restored") or not isinstance(cooker.state, str)
                or not 0 < since <= cooked <= now):
            return False
        name = cooker.state.strip()
        if name:
            off = state(hass, name)
            if (not name.startswith("binary_sensor.") or off.state != "off"
                    or timestamp(off.last_changed) > min(cooked, now-300)):
                return False
        from homeassistant.util import dt as dt_util
        def local_day(t):
            return dt_util.as_local(datetime.fromtimestamp(t, timezone.utc)).date()
        return local_day(cooked) == local_day(now)
    except HomeAssistantError:
        return False


def _operation_limits(hass, op, row, mode, low, high, soc, power, base):
    """Further restrict the power permission using both the plan and live data."""
    peak_candidate = (mode == "Automatisch" and power < 0 and row.get("lookahead") is True
                      and row["power_w"] >= 0)
    if not op:
        if peak_candidate and not _automatic_sale(hass, row, low, soc):
            raise CeasePower("soc")
        return low, high
    low = max(low, op["minimum_pct"])
    if op["active"]:
        if op["kind"] == "sell":
            export, low = _sale_limits(hass, op, row, low, soc)
            require(power < 0 and export >= 10 and -power <= base + export, "export restricted")
        else:
            # "grid" limits the grid contribution, "mixed" the AC total.
            # Solar uses the same 25 W margin as the HA controller.
            solar = max(0, -base-25)
            cap = op["power_w"]
            if op["source"] == "solar":
                cap = min(cap, solar)
            elif op["source"] == "grid":
                cap += solar
            if not 0 < power <= cap:
                if power <= 0:
                    raise ChargeRestriction(direction=0)
                if op["source"] == "solar":
                    raise ChargeRestriction(operation=op["power_w"], solar=solar)
                if op["source"] == "grid":
                    raise ChargeRestriction(operation_grid_plus_solar=cap)
                raise ChargeRestriction(operation=cap)
            high = min(high, ceil(op["target_pct"]*2.5)/2.5)
    elif peak_candidate and not _automatic_sale(hass, row, low, soc):
        # An unscheduled peak can carry across a transition to a charging
        # quarter. Check the latest permission at both physical permit checks.
        cutoff = op.get("peak_floor_pct")
        resume = op.get("peak_resume_pct")
        planned = row.get("peak_min_soc_pct", 10)
        if (op.get("peak_allowed") is not True or type(cutoff) is not int or not 10 <= cutoff <= 95
                or type(resume) is not int or resume != cutoff+1
                or not finite(planned) or not 0 <= planned < 100):
            raise CeasePower("soc")
        low = max(low, cutoff, planned)
    elif mode == "Automatisch" and power > 0 and op["recovery_w"] > 0:
        scheduled = row["power_w"] > 0 and (row.get("lookahead") or row["band"] == "low")
        if not scheduled:
            if power > op["recovery_w"]:
                raise ChargeRestriction(recovery=op["recovery_w"])
            high = min(high, ceil(low*2.5)/2.5)
    return ceil(low*2.5)/2.5, floor(high*2.5)/2.5


def _ev_permission(wizard, op, row, mode, power, *, grid_w, ac_w, volts, amps, main_a, fuse_a, p1_at):
    """Only narrow an existing grant, including after the Modbus pre-read.

    The panel is a heartbeat, not a reusable licence to charge. The live
    guard reads the session and phase power again against this permit's
    own P1 and inverter values. Neither check can relax the other.
    """
    config = wizard.data.get("ev_priority", {"enabled": False})
    enabled = config.get("enabled") if isinstance(config, Mapping) else None
    if enabled is False and op.get("ev_enabled", False) is False:
        return
    guard = wizard.runtime_data.get("ev_guard")
    if (enabled is not True or op.get("ev_enabled") is not True
            or "ev_limit_w" not in op or not callable(guard)):
        raise CeasePower("ev")
    now = time()
    try:
        live = guard(now=now, grid_w=grid_w, ac_w=ac_w, volts=volts, amps=amps,
                     main_a=main_a, fuse_a=fuse_a, p1_at=p1_at)
    except Exception:
        # A failed sensor read can never be interpreted as an idle charger.
        raise CeasePower("ev") from None
    for limit in (op["ev_limit_w"], live):
        if limit is None:
            continue  # Definite idle as seen by this check only.
        if not (type(limit) is int and 0 < power <= limit <= MAX_CHARGE_W
                and mode == "Automatisch" and op["active"] is False
                and row and (row.get("lookahead") is True or row["band"] == "low")
                and power <= row["power_w"] and now < timestamp(row["end"])):
            raise CeasePower("ev")


def _continues_house_load(ctrl, grant, current, power):
    """Only the forecast changed. A house discharge follows actual load, not forecast W.

    Never promote a rejected request or skip the second permit under the I/O
    lock. Reject a start, reversal, sale, policy change or change of floor.
    The original expiry remains authoritative. Actual demand is checked below.
    """
    bus = ctrl.device.modbus_unit
    if not (grant[7] is True and grant[9:] == current[9:]
            and all(-MAX_DISCHARGE_W <= ctx[8] < 0 for ctx in (grant, current))
            and all(finite(v) and 0 <= v < 100 for v in current[11:13])
            and power < 0 and ctrl.mode == "on"
            and bus.owned is not None and bus.pending is None
            and finite(bus.last_ack_power) and bus.last_ack_power < 0
            and ctrl.device.dispatch_command is not None):
        return False
    policy = ctrl.hass.states.get("input_select.vp_netverkoop")
    if not (policy and policy.state == "Uit" and not policy.attributes.get("restored")
            and timestamp(policy.last_changed) <= ctrl._issued_wall <= time()):
        return False
    # An early AC callback can precede the end of a slow group poll.
    # Require the actual inverter receipt, not the coordinator publication time.
    received = ctrl.readings.data.captured_s.get("inverter")
    return finite(received) and 0 <= monotonic() - received <= 2.5


def _continued_charge(ctrl, grant, current, power, row, op):
    """Reconcile only an established scheduled charge. Never start or raise it."""
    bus = ctrl.device.modbus_unit
    if not (grant[7] is True and grant[9:] == current[9:]
            and all(10 <= ctx[8] <= MAX_CHARGE_W for ctx in (grant, current))
            and getattr(ctrl, "_charge_owned", None) in (None, bus.owned)
            and all(finite(v) and 0 <= v < 100 for v in current[11:13])
            and row["power_w"] == current[8] and time() < timestamp(row["end"])
            and not op.get("active") and not op.get("recovery_w")
            and ctrl.mode == "on" and bus.owned is not None and bus.pending is None
            and type(bus.last_ack_power) is int and 0 < power <= bus.last_ack_power <= MAX_CHARGE_W
            and power <= grant[8] and ctrl.device.dispatch_command is not None):
        raise CeasePower("plan")
    policy = ctrl.hass.states.get("input_select.vp_netverkoop")
    received = ctrl.readings.data.captured_s.get("inverter")
    if not (policy and policy.state == "Uit" and not policy.attributes.get("restored")
            and timestamp(policy.last_changed) <= ctrl._issued_wall <= time()
            and finite(received) and 0 <= monotonic() - received <= 2.5):
        raise CeasePower("plan")
    watts = floor(min(power, current[8]) / 10) * 10
    if watts < 10:
        raise CeasePower("plan")
    for name in ("vp_charge_limit_w", "vp_branch_limit_a", "vp_main_limit_a",
                 "vp_app_charge_limit_w", "vp_avondbuffer_kwh"):
        setting = ctrl.hass.states.get("input_number." + name)
        if setting and timestamp(setting.last_changed) > ctrl._issued_wall:
            raise CeasePower("plan")
    app = "input_number.vp_app_charge_limit_w"
    if ctrl.hass.states.get(app) is not None:
        limit = value(ctrl.hass, app, MAX_CHARGE_W)
        if limit != 0 and watts > limit:
            raise CeasePower("plan")
    return watts


def _continued_sale(ctrl, grant, current, power, row, op, low, soc, base):
    """Re-evaluate a running manual sale. No stale authority or fresh start.

    The plan is advisory only for requested watts. The new row is binding
    for eligibility, available surplus and the protected household reserve.
    Both permits retain the live ownership and original lease checks.
    """
    bus = ctrl.device.modbus_unit
    previous = bus.last_ack_command
    pin = ctrl._sale_owned
    if not (power < 0 and ctrl.mode == "on" and op.get("kind") == "sell"
            and op.get("active") and grant[7] is True and current[8] == row["power_w"]
            and all(finite(ctx[8]) and abs(ctx[8]) <= MAX_DISCHARGE_W for ctx in (grant, current))
            and ctrl._sale_ack == grant[:8] and (pin is None or pin[0] == bus.owned)
            and bus.owned is not None and bus.pending is None
            and previous is not None and ctrl.device.dispatch_command == previous
            and type(bus.last_ack_power) is int and -MAX_DISCHARGE_W <= bus.last_ack_power < 0
            and previous.power == -bus.last_ack_power):
        raise CeasePower("plan")
    h = ctrl.hass
    received = ctrl.readings.data.captured_s.get("inverter")
    measured = [float(state(h, eid).attributes["source_reported_ts"]) for eid, *_ in P1.values()]
    if not (all(0 <= time() - at <= 2.5 for at in measured)
            and finite(received) and 0 <= monotonic() - received <= 2.5):
        raise CeasePower("plan")
    for name in ("vp_discharge_limit_w", "vp_branch_limit_a", "vp_main_limit_a",
                 "vp_app_discharge_limit_w", "vp_avondbuffer_kwh"):
        setting = h.states.get("input_number." + name)
        if setting and timestamp(setting.last_changed) > ctrl._issued_wall:
            raise CeasePower("plan")
    override = op["override"] and op["source"] in ("fixed", "max")
    if not override and (row["power_w"] > 0 or row.get("sale") is None):
        raise CeasePower("plan")
    export, floor_pct = _sale_limits(h, op, row, max(low, op["minimum_pct"]), soc)
    target = max(previous.target_soc, ceil(floor_pct*2.5)/2.5, pin[1] if pin else 0)
    cap = min(-power, previous.power, base + export)
    if h.states.get("input_number.vp_app_discharge_limit_w") is not None:
        app = value(h, "input_number.vp_app_discharge_limit_w", MAX_DISCHARGE_W)
        if app:
            cap = min(cap, app)
    watts = floor(cap/10)*10
    if watts < 10 or export < 10:
        raise CeasePower("plan")
    return -watts, target


@dataclass(frozen=True)
class HouseGrant:
    """Provenance of one ACK. Only mode, since and watts leave the driver."""

    mode: str
    since: float
    context: tuple
    policy: tuple


def _house_candidate(ctrl, mode, row, op, current):
    """Optional evidence for a later edge. Missing data disables only the shortcut."""
    if (mode not in ("Automatisch", "Ontladen", "NOM") or not current or len(current) < 4
            or op.get("active") is not False or op.get("recovery_w") != 0
            or op.get("sale_hold") or op.get("kind") == "sell" or op.get("ev_limit_w") is not None):
        return None
    if mode == "Automatisch" and (not row or row.get("lookahead") is not True or row["power_w"] >= 0):
        return None
    watch = op.get("discharge_watch")
    if watch is not None and (not isinstance(watch, Mapping) or watch.get("status") not in ("ok","idle")
                              or watch.get("held_floor_pct") is not None or watch.get("fault")):
        return None
    policy = ctrl.hass.states.get("input_select.vp_netverkoop")
    if not policy or policy.state not in ("Uit","Alleen met knop") or policy.attributes.get("restored"):
        return None
    try:
        selected = state(ctrl.hass, "input_select.vp_mode")
        since = timestamp(selected.last_changed)
        if not 0 < since <= time() or selected.state != mode:
            return None
        return HouseGrant(mode, since, current[1:4], (policy.state, timestamp(policy.last_changed)))
    except HomeAssistantError:
        return None


def _house_entry(ctrl, edge, power, target, grid, captured, oldest, now, wall):
    """A first NOM discharge may only continue the exact live, settled house grant."""
    bus = ctrl.device.modbus_unit
    prior = getattr(bus, "house_grant", None)
    new = getattr(ctrl, "_house_candidate", None)
    if not (isinstance(edge, Mapping) and prior and new
            and prior.mode in ("Automatisch", "Ontladen") and new.mode == "NOM"
            and prior.context == new.context and prior.policy == new.policy
            and edge.get("from_mode") == prior.mode and edge.get("from_ts") == prior.since
            and edge.get("to_mode") == new.mode and edge.get("to_ts") == new.since
            and 0 < prior.since < new.since and 0 <= wall - new.since < 5
            and power <= -50 and bus.last_ack_power <= -50 and grid >= 0
            and bus.last_ack_command.target_soc == target
            and abs(ctrl.device.inverter.ac_power + bus.last_ack_power) <= 45
            and min(captured, oldest, now-(wall-new.since)) >= bus.power_since + 3.2):
        return False
    return True


def observe_nom_match(bus, captured, ac):
    """Anchor a continuous run of physical AC matching this exact NOM grant."""
    if (type(bus.last_ack_power) is not int or bus.nom_mode_since is None
            or not finite(bus.power_since) or not finite(captured) or captured <= bus.power_since
            or not finite(ac) or abs(ac + bus.last_ack_power) > 45):
        bus.nom_match_at = bus.nom_last_ac = None
        return
    if bus.nom_last_ac is None or not 0 <= captured - bus.nom_last_ac <= 2.5:
        bus.nom_match_at = captured
    bus.nom_last_ac = captured


def _nom_limit(ctrl, power, base, target, ceiling, edge=None):
    """Rebuild the net balance at both permits, independent of any plan or sale."""
    dev = ctrl.device
    bus = dev.modbus_unit
    previous = bus.last_ack_power
    now, wall = monotonic(), time()
    captured = ctrl.readings.data.captured_s["inverter"]
    p1_ages = [wall - float(state(ctrl.hass, eid).attributes["source_reported_ts"])
               for eid, *_ in P1.values()]
    ac = dev.inverter.ac_power
    # A cached command is no longer proof after its lease or an inactive
    # pre-read. The bus also matches the exact owned registers before writing.
    require(ctrl.mode == "on" and bus.owned is not None and bus.pending is None
            and type(previous) is int and bus.last_ack_command is not None
            and bus.last_ack_command == dev.dispatch_command
            and previous == -bus.last_ack_command.power
            and bus.last_seen is not None
            and 0 <= now - bus.last_seen[0] < bus.last_ack_command.duration,
            "unconfirmed NOM command")
    if not (finite(bus.power_since) and 0 <= bus.power_since <= now
            and finite(captured) and 0 <= now - captured <= 2.5
            and all(0 <= age <= 2.5 and abs(now - captured - age) <= 2 for age in p1_ages)):
        raise CeasePower("nom")
    oldest_p1 = now - max(p1_ages)
    entering = (bus.nom_mode_since is None
                or bus.nom_mode_since != state(ctrl.hass, "input_select.vp_mode").last_changed)
    if entering:
        if not _house_entry(ctrl, edge, power, target, base-ac, captured, oldest_p1, now, wall):
            raise CeasePower("nom")
        # Both permits must independently verify the old ACK. Re-reading
        # inactive or different registers invalidates it under the I/O lock.
        ceiling = min(ceiling, -previous)
    pair_at = min(captured, oldest_p1)
    # A full poll can publish new AC before the coordinator snapshot has
    # its timestamp. Never move the physical anchor backwards in that gap.
    aligned = bus.nom_last_ac is None or captured >= bus.nom_last_ac
    if aligned:
        observe_nom_match(bus, captured, ac)
    settled = aligned and bus.nom_match_at is not None and oldest_p1 > bus.nom_match_at
    grid = base - ac
    grid_room = -grid - 25 if power > 0 else grid
    if previous == 0:
        # P1 from the end of the ramp can still include the full previous
        # transfer. Demand and surplus are trustworthy only AFTER physical
        # idle, even if an earlier P1 reading already followed the zero ACK.
        if not settled or pair_at <= bus.power_since:
            raise CeasePower("nom")
        ceiling = min(ceiling, grid_room)
    elif previous * power < 0 or (ac > 45 if power > 0 else ac < -45):
        raise CeasePower("nom")
    elif abs(power) > abs(previous):
        # Never integrate a previous request into the net balance. Increase
        # only to the extent that fresh, settled physical readings support it.
        increase = grid_room if settled and pair_at >= bus.power_since + 3.2 and grid_room >= 10 else 0
        ceiling = min(ceiling, abs(previous) + increase)
    direction = "charge" if power > 0 else "discharge"
    app = f"input_number.vp_app_{direction}_limit_w"
    if ctrl.hass.states.get(app) is not None:
        limit = value(ctrl.hass, app, 3680)
        require(limit >= 0, "invalid AC limits")
        if limit:
            ceiling = min(ceiling, limit)
    room = -base - 25 if power > 0 else base
    watts = floor(min(abs(power), room, ceiling) / 10) * 10
    if watts < (50 if entering or previous == 0 else 10):
        raise CeasePower("nom")
    if watts < abs(power):
        return NomLimit(watts if power > 0 else -watts, target)
    return target


_DISPATCH_GROUPS = ("battery", "inverter", "system", "dispatch")


def _complete_readings(rd, cfg, bus):
    """Same cache conditions for the two live permits and the idle readiness hint."""
    return (all(source_available(rd, k) for k in _DISPATCH_GROUPS)
            and source_available(cfg, "settings") and not rd.data.failed and not cfg.data.failed
            and 0 <= monotonic() - cfg.data.captured_s["settings"] <= 360
            and rd._link_errors == bus.failures)


def start_readings_until(ctrl):
    """Veto an idle start on expired cache data. Never grant a dispatch here."""
    data = ctrl.entry.runtime_data
    runtime = data.get("driver") if isinstance(data, Mapping) else None
    rd = ctrl.readings
    if runtime is None or runtime.controller is not ctrl or runtime.readings is not rd:
        return 0
    cfg = runtime.settings
    if not _complete_readings(rd, cfg, ctrl.device.modbus_unit) or not rd.firmware.verified:
        return 0
    # The number follows full reports. AC-only and unchanged HA publications
    # cannot give battery, system or dispatch another ten seconds.
    until = min(min(rd.data.captured_s[k] for k in _DISPATCH_GROUPS) + 10,
                cfg.data.captured_s["settings"] + 360)
    wall = time()
    left = until - monotonic()
    return round(wall + left, 3) if 0 < left <= 10 else 0


def permit(ctrl, power, *, rechecking_peak=False):
    ctrl._house_candidate = None
    if getattr(ctrl, "_wake", None) is not None:
        ctrl._check_wake()
    h, rd, dev = ctrl.hass, ctrl.readings, ctrl.device
    runtime = mapping(ctrl.entry.runtime_data).get("driver")
    link = mapping(ctrl.entry.data.get("driver"))
    require(runtime is not None and runtime.controller is ctrl and runtime.readings is rd
            and link.get("read_only") is False and not ctrl.entry.data.get("read_only")
            and ctrl.entry.data.get("installation_mode") == "guided", "driver not attached")
    serial = link.get("serial")
    cfg = runtime.settings
    # Also applies to 0 W, at both checks. Releasing our own lease remains possible.
    require(state(h, "input_boolean.vp_calibration_hold").state == "off", "calibration hold")
    require(type(power) is int and not ctrl._stopping and ctrl._started and
            not ctrl._release_pending and ctrl._duration() >= 1, "inactive grant")
    require(_complete_readings(rd, cfg, dev.modbus_unit), "incomplete or old readings")
    require(serial and dev.identity.serial_number == serial
            and dev.serial_number == serial, "identity mismatch")
    wizard, profile, hw, meters, status = installation(h)
    verify_tower(ctrl, hw, meters)
    caps = rd.ac_limits.current(rd.firmware)
    if power > 0 and caps and caps.charge_w == 0:
        raise ChargeRestriction("AC limits unavailable", local_ac=0)
    require(caps and min(caps.charge_w, caps.discharge_w) > 0, "AC limits unavailable")
    require(all(state(h, k).state == v for k, v in (
        ("input_boolean.vp_control_enabled", "on"), ("input_boolean.vp_control_paused", "off"),
        ("input_boolean.vp_remote_owned", "on"), ("automation.vp_control_watchdog", "on"),
        ("automation.vp_regulate", "on"))), "regulator not available")
    session = state(h, "input_text.vp_plan_session").state
    release = state(h, "input_text.vp_release_session")
    require(release.state == session and timestamp(session) <= timestamp(release.last_changed) <= time(),
            "no release")
    mode = state(h, "input_select.vp_mode").state
    require(mode in ("Automatisch", "Laden", "Ontladen", "Stand-by", "Verkopen", "NOM"), "mode")
    ctrl._nom_return_at = None
    row = (validate_plan(h, session, mode, profile, zero_ctrl=ctrl if power == 0 else None)
           if mode in ("Automatisch", "Verkopen") else None)
    op = _operation(h, wizard, timestamp(session), mode) if power else {}
    if mode == "Laden" and power:
        require(op["id"] != getattr(ctrl, "charging_wake_failed_id", None), "wake revoked")
    if mode == "NOM" and power:
        require(op and op["active"] is False, "invalid operation")
    if mode == "Verkopen" and power and not op.get("active"):
        op = _legacy_sale(h, op, session)
    # Revalidate after the firmware wait and again after the bus readback.
    # Zero-power and release paths remain independent of a prior power grant.
    recheck_house = recheck_charge = recheck_sale = False
    if power:
        grant, current = ctrl._grant_context, ctrl._request_context()
        require(current[3][1] == (wizard.entry_id, wizard.data.get("profile_revision"), profile.name),
                "profile changed")
        if (mode == "Automatisch" and grant and len(grant) == len(current) == 13
                and grant[:8] == current[:8]
                and (grant != current or getattr(ctrl, "_charge_owned", None) is not None)
                and all(finite(ctx[8]) for ctx in (grant, current))):
            if power > 0:
                power = _continued_charge(ctrl, grant, current, power, row, op)
                recheck_charge = True
            elif _continues_house_load(ctrl, grant, current, power):
                recheck_house = True
            else:
                raise CeasePower("plan")
        elif (mode == "Verkopen" and grant and len(grant) == len(current) == 14
              and grant[:8] == current[:8] and (grant != current or ctrl._sale_owned is not None)):
            recheck_sale = True
        else:
            require(grant is not None and grant == current, "power request superseded")
    b, inv = dev.battery, dev.inverter
    # Keep work mode, pack identity and actual fault registers separate.
    require(type(b.module_count) is int and b.module_count * 4 == profile.kwh
            and b.capacity == profile.kwh, "battery configuration")
    require(all(type(bit) is int and bit == 0 for bit in
                (b.warning, b.fault, inv.fault, dev.system.fault)), "hardware alarm")
    require(type(inv.work_mode) is int and inv.work_mode in (0, 1, 5, 7), "unknown work mode")
    dormant = inv.work_mode != 1
    # A previous zero can still be in flight when the selector changes.
    # A valid timed charge also needs a hold while waiting for solar power.
    if dormant and not power and mode == "Laden":
        _operation(h, wizard, timestamp(session), mode)
    idle_transition = dormant and not power and mode in ("Stand-by", "Automatisch", "Laden")
    peak = (dormant and power < 0 and mode == "Automatisch" and not op.get("active")
            and row and row.get("lookahead") is True and row["power_w"] == 0
            and finite(row.get("forecast_net_w")) and op.get("peak_allowed") is True
            and not recheck_house)
    wake_demand = dormant and power and (
        peak or (mode == "Laden" and power > 0 and op.get("active"))
        or (mode == "Automatisch" and not op.get("active") and row
            and row.get("lookahead") is True and row["power_w"] * power > 0
            and not recheck_charge and not recheck_house))
    require(not dormant or idle_transition or wake_demand, "inverter not online")
    require(all(finite(v) for v in (b.soc, dev.settings.discharge_cutoff_soc,
                                    dev.settings.charge_cutoff_soc, inv.ac_power, inv.grid_voltage,
                                    b.max_charge_power, b.max_discharge_power))
            and abs(inv.ac_power) <= 4500 and min(b.max_charge_power, b.max_discharge_power) >= 0,
            "invalid battery data")
    low = max(10, dev.settings.discharge_cutoff_soc)
    high = dev.settings.charge_cutoff_soc
    require(0 <= dev.settings.discharge_cutoff_soc <= low < high <= 100 and 0 <= b.soc <= 100, "SOC")
    grid, volts, amps = p1(h, profile, meters, status, timestamp(session))
    main = min(profile.fuse_a, value(h, "input_number.vp_main_limit_a", 63))
    branch = min(16, value(h, "input_number.vp_branch_limit_a", 16))
    require(207 <= inv.grid_voltage <= 253 and main > 0.5 and branch > 0, "AC supply")
    wake = getattr(ctrl, "_wake", None)
    if idle_transition and mode == "Automatisch" and wake and wake.released and wake.ack is None:
        # Once our zero is released the inverter can move during checking.
        # This branch cannot renew a hold, claim dispatch or apply any watts.
        require(not wake.job and wake.context == ctrl._request_context()
                and ctrl.mode == "on" and ctrl.setpoint == 0 and ctrl._holding_owned is None
                and dev.dispatch_command is None and dev.modbus_unit.owned is dev.modbus_unit.pending is None,
                "wake revoked")
        raise WakeObservation("VitaPower: observe released wake")
    if dormant and (not wake_demand or not getattr(wake, "released", False)):
        require(abs(inv.ac_power) <= 45, "idle AC outside range")
    if idle_transition:
        raise IdleTransition("VitaPower: idle transition")
    if power == 0:
        return
    _ev_permission(wizard, op, row, mode, power, grid_w=grid, ac_w=inv.ac_power, volts=volts,
                   amps=amps, main_a=main, fuse_a=profile.fuse_a,
                   p1_at=float(state(h, "sensor.vp_grid_power").attributes["source_reported_ts"]))
    reactive = max(0, (amps * volts) ** 2 - grid ** 2)
    budget_sq = ((main - 0.5) * volts) ** 2 - reactive
    if mode == "NOM" and budget_sq <= 0:
        raise CeasePower("nom")
    if power > 0 and budget_sq <= 0:
        raise ChargeRestriction("no grid headroom", grid=0)
    require(budget_sq > 0, "no grid headroom")
    budget = sqrt(budget_sq)
    base = grid + inv.ac_power
    line = branch * min(volts, inv.grid_voltage)
    if power > 0 and mode == "Laden" and op.get("active") and op["kind"] == "charge":
        # A lower physical ceiling invalidates this pair of percentages. A
        # subsequent setting change cannot restore the same authorization.
        if "stop_pct" in op and (high < op["target_pct"]
                or wizard.runtime_data.get("vp_charge_limit_changed_id") == op["id"]):
            wizard.runtime_data["vp_charge_limit_changed_id"] = op["id"]
            raise CeasePower("soc")
        # Both permit checks see fresh readings. If one sees the requested
        # target, the same live job cannot start again on a lower SOC report
        # before the panel's next tick. A shorter hardware cutoff, one step
        # below target, or an inactive register alone is not proof of completion.
        # The optional lower stop never increases the physical grant.
        if b.soc >= op.get("stop_pct", op["target_pct"]):
            previous = wizard.runtime_data.get("vp_charge_completed_soc")
            same = wizard.runtime_data.get("vp_charge_completed_id") == op["id"]
            wizard.runtime_data["vp_charge_completed_soc"] = max(previous, b.soc) if same and finite(previous) else b.soc
            wizard.runtime_data["vp_charge_completed_id"] = op["id"]
            raise CeasePower("soc")
        if wizard.runtime_data.get("vp_charge_completed_id") == op["id"]:
            raise CeasePower("soc")
    if recheck_sale:
        power, low = _continued_sale(ctrl, grant, current, power, row, op, low, b.soc, base)
    else:
        low, high = _operation_limits(h, op, row, mode, low, high, b.soc, power, base)
    if (power > 0 and b.soc >= high and mode in ("Automatisch", "Laden", "NOM")) or (
            power < 0 and b.soc <= low and mode in ("Automatisch", "Ontladen", "Verkopen", "NOM")):
        if mode == "NOM":
            raise CeasePower("nom")
        raise CeasePower("soc")
    # Additional AC ceilings are optional, but a configured sensor is mandatory.
    def optional(key):
        return value(h, hw[key], 50000, 16, "W") if hw.get(key) else profile.ceiling_w
    extra_in, extra_out = optional("charge_ac_limit"), optional("discharge_ac_limit")
    require(min(extra_in, extra_out) >= 0, "invalid AC limits")
    if power <= -50:
        ctrl._house_candidate = _house_candidate(ctrl, mode, row, op, current)
    if mode == "NOM":
        ceiling = (min(caps.charge_w, extra_in, b.max_charge_power, line, budget - base)
                   if power > 0 else
                   min(caps.discharge_w, extra_out, b.max_discharge_power, line, budget + base))
        return _nom_limit(ctrl, power, base, high if power > 0 else low, ceiling, op.get("house_transition"))
    if recheck_charge:
        # P1 identity and consistency were checked above. A stale or still
        # ramping AC sample must not inflate the calculated grid headroom.
        measured = [float(state(h, eid).attributes["source_reported_ts"]) for eid, *_ in P1.values()]
        if not (all(0 <= time() - at <= 2.5 for at in measured)
                and inv.ac_power < 0 and abs(inv.ac_power + dev.modbus_unit.last_ack_power) <= 45
                and dev.dispatch_command.target_soc == floor(high*2.5)/2.5):
            raise CeasePower("plan")
    if recheck_house:
        # p1() has already verified the identity, units and timestamps.
        # No implied export: never ask for more than fresh measured demand.
        measured = [float(state(h, eid).attributes["source_reported_ts"]) for eid, *_ in P1.values()]
        if not (all(0 <= time() - at <= 2.5 for at in measured)
                and b.soc > max(low, *current[11:13]) and grid >= 0
                and inv.ac_power > 0 and abs(inv.ac_power + dev.modbus_unit.last_ack_power) <= 45
                and -power <= base):
            raise CeasePower("plan")
    if power > 0:
        if mode not in ("Automatisch", "Laden"):
            raise ChargeRestriction(mode=0)
        if not b.soc < high:
            raise ChargeRestriction(soc=0)
        ceilings = dict(local_ac=caps.charge_w, extra_ac=extra_in, bms=b.max_charge_power,
                        branch=line, grid=budget - base)
        if not power <= min(ceilings.values()):
            raise ChargeRestriction(**ceilings)
        if recheck_charge:
            return ChargeHandover(power, floor(high*2.5)/2.5)
    else:
        require(b.soc > low and mode in ("Automatisch", "Ontladen", "Verkopen")
                and -power <= min(caps.discharge_w, extra_out, b.max_discharge_power, line, budget + base),
                "discharge restricted")
        if recheck_sale:
            return SaleHandover(power, low)
    if wake_demand:
        # This branch never returns permission, even at the second check.
        demand = WakeRequired("VitaPower: inverter not online")
        if peak:
            forecast = row["forecast_net_w"]
            require(not _automatic_sale(h, row, low, b.soc), "inverter not online")
            at = float(state(h, "sensor.vp_grid_power").attributes["source_reported_ts"])
            ac_at = rd.data.captured_s["inverter"]
            meter_age, ac_age = time() - at, monotonic() - ac_at
            fits = -power <= min(base, base - forecast)
            if not (0 <= meter_age <= 2.5 and 0 <= ac_age <= 2.5):
                # Losing the stricter *wake* window is not a reason to
                # start native discharge. Drop this request, clear the
                # observation and require a new sustained peak. The bus
                # rechecks all nine words under lock. No zero renewal.
                bus = dev.modbus_unit
                old = bus.last_ack_command
                dc = getattr(b, "dc_power", None)
                require(0 <= meter_age <= 5 and 0 <= ac_age <= 5
                        and abs(meter_age-ac_age) <= 2.5 and fits
                        and finite(dc) and abs(dc) <= 45 and abs(inv.ac_power) <= 45
                        and ctrl.mode == "on" and not ctrl.zero_handoff
                        and not getattr(wake, "released", False)
                        and old is not None and old.power == 0 and 1 <= old.duration <= 21
                        and bus.last_seen is not None
                        and 0 <= monotonic()-bus.last_seen[0] <= old.duration-14,
                        "incomplete or old readings")
                demand.peak = ()
                demand.defer = None
                raise demand
            if base - forecast >= 500 and fits:
                demand.peak = (row["end"], forecast, at, ac_at)
            else:
                # A tapering request can still fit the current excess but no
                # longer justify waking. Verify the owned zero under the lock
                # just as for a peak that disappears during the pre-read.
                # An oversized first request still fails the normal checks.
                require(fits or wake is not None or rechecking_peak, "inverter not online")
                demand.peak = ()
                if fits and base - forecast > 100:
                    # HA may keep tracking the residual above the 100 W
                    # end threshold indefinitely. It cannot start a wake.
                    demand.defer = "peak_ended"
        elif (mode == "Automatisch" and 0 < power <= row["power_w"] < 50
              and op["recovery_w"] == 0 and b.soc > max(10, dev.settings.discharge_cutoff_soc)
              and not getattr(wake, "released", False)):
            # Below the first 10 W step outside the 45 W idle band. Only a
            # tiny *plan* qualifies, never manual, recovery or capped charging.
            demand.defer = "small_charge"
        raise demand
    return floor(high*2.5)/2.5 if power > 0 else ceil(low*2.5)/2.5
