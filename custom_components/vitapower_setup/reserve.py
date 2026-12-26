"""Beslisregels zonder apparaatverkeer. Een oude tijdgrens kan alleen uitstel beperken."""
from collections import deque
from datetime import datetime, timedelta
from math import ceil, isfinite
import re

DEFAULTS = dict(minimum_pct=10, peak_floor_pct=20, enabled=False, margin_pct=1.0, recovery_limit_w=800,
                delay_s=30, wait_min=60)
RANGES = dict(minimum_pct=(10, 95, 1), peak_floor_pct=(10, 95, 1),
              margin_pct=(0.4, 5, 0.1), recovery_limit_w=(100, 3680, 10),
              delay_s=(0, 300, 1), wait_min=(0, 120, 1))


def numeric(value):
    return (type(value) is int and abs(value) <= 10**15) or (type(value) is float and isfinite(value))


def validated(value, lo, hi, step=0):
    if not numeric(value) or not lo <= value <= hi or (step and abs(round(value/step)-value/step) > 1e-6):
        raise ValueError(f"Kies een geldige waarde tussen {lo:g} en {hi:g}.")
    return int(value) if step >= 1 else value


def settings(values):
    if values.keys() - DEFAULTS.keys() or type(values.get("enabled", False)) is not bool:
        raise ValueError("Ongeldige instellingen voor de reserve.")
    cfg = {**DEFAULTS, **values}
    for key, limits in RANGES.items():
        cfg[key] = validated(cfg[key], *limits)
    return cfg


def stamp(t):
    try:
        dt = datetime.fromisoformat(t)
        return dt.timestamp() if dt.tzinfo else 0
    except (TypeError, ValueError, OverflowError, OSError):
        return 0


def next_charge(now, rows, horizon):
    """Only a contiguous plan with a real, cheaper charging slot earns a delay."""
    if not rows or not horizon or not isinstance(rows[0], dict):
        return None
    price = rows[0].get("price")
    if not numeric(price):
        return None
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            return None
        start = stamp(row.get("start"))
        watts = row.get("power_w")
        if (start != (now//900+i)*900 or stamp(row.get("end")) != start+900
                or not numeric(watts) or watts < 0 or start-now > horizon*60):
            return None
        if watts > 0:
            if (i and 100 <= watts <= 3680 and numeric(row.get("price")) and row["price"] < price
                    and (row.get("lookahead") is True or row.get("band") == "low")):
                return start
            return None
    return None


class StoppedNearTarget:
    """An ACK is the requested power, not proof of continued physical charging."""
    def __init__(self):
        self.first = self.last = self.level = None

    def observed(self, soc, target, ac_w, at, confirmed_w):
        # Reports use 0.4-point steps. Require primary sample time to advance,
        # rather than counting repeats of one idle reading on the UI clock.
        if (not all(numeric(v) for v in (soc, target, ac_w, at, confirmed_w))
                or not 0 < target-soc <= .400001 or abs(ac_w) > 45 or confirmed_w <= 45):
            self.first = self.last = self.level = None
            return False
        if self.level != (soc,target) or self.last is None or not 0 <= at-self.last <= 5:
            self.first = at
            self.level = soc,target
        self.last = at
        return at-self.first >= 10


class PeakWindow:
    """SoC permission for unexpected peaks only. Never restore an open window."""
    def __init__(self):
        self.floor = self.last = None
        self.open = False

    def update(self, now, soc, floor, minimum):
        resume = floor + 1
        # A new threshold or an expired panel heartbeat needs a new crossing.
        if floor != self.floor or self.last is None or not 0 <= now-self.last <= 5:
            self.open = False
        self.floor, self.last = floor, now
        if not numeric(soc) or not 0 <= soc <= 100:
            self.open = False
            return False, "Piekopvang wacht op een actuele accustand."
        if soc <= floor:
            self.open = False
        elif soc >= resume:
            self.open = True
        if not self.open:
            return False, f"Piekopvang geblokkeerd bij {floor}% of lager. Weer mogelijk vanaf {resume}%."
        # An independent, stricter reserve is rounded up to an inverter step.
        cutoff = ceil(max(minimum, floor) * 2.5) / 2.5
        if soc <= cutoff:
            limit = f"{cutoff:g}".replace(".", ",")
            return False, f"Piekopvang wacht tot de accustand boven de ontlaadgrens van {limit}% ligt."
        return True, f"Accustand laat piekopvang toe. De piekgrens is {floor}%."


class Recovery:
    """Gebruik uitsluitend nieuwe metingen. Een begonnen herstel blijft actief."""
    def __init__(self, startup_at=None, wait_limit=None):
        self.history = deque(maxlen=750)
        self.startup_at = startup_at
        self.idle_since = self.last_tick = None
        self.wait_limit = wait_limit if wait_limit is None or numeric(wait_limit) else 0
        self.since = self.deadline = self.started = None
        self.reason = ""
        self.predicted = None
        self.floor = None
        self.finished_at = None

    def reset(self):
        self.finished_at = None
        self.since = self.deadline = self.started = None
        self.predicted = None

    def observe(self, now, soc):
        h = self.history
        if h and not 0 <= now - h[-1][0] <= 30:
            h.clear()
            self.reset()
        if not h or now-h[-1][0] >= 5 or h[-1][1] != soc:
            h.append((now, soc))
        while h and h[0][0] < now - 3600:
            h.popleft()

    def observe_startup(self, now, soc, minimum, eligible, idle):
        # Eenmalig bij het opstarten. Een meetgat mag geen nieuwe kans geven.
        if self.startup_at is None:
            return
        begin = self.history[0][0] if self.history else self.startup_at
        if (not 0 <= now-begin < 300 or
                (self.last_tick is not None and (not eligible or not 0 <= now-self.last_tick <= 5
                 or minimum != self.floor or soc < self.history[-1][1]))):
            self.startup_at = self.idle_since = None
            return
        if eligible:
            self.last_tick = now
            if not idle:
                self.idle_since = None
            elif self.idle_since is None:
                self.idle_since = now

    def safe_to_wait(self, now, soc, guard, deadline):
        # Use the steepest decline over several windows, plus a full percentage
        # point of headroom and two minutes of dispatch/measurement allowance.
        h = self.history
        if not h or now-h[0][0] < 300:
            if self.idle_since is None or now-self.idle_since < 30:
                return False
            # Tot er vijf minuten historie is, dubbel rustverbruik rekenen
            # en een extra meetstap van 0,4 procentpunt vrijhouden.
            self.predicted = round(soc-2*(deadline-now+120)/3600, 3)
            return self.predicted > guard + 1.4
        rate = 1.0  # percentage points/hour, even on an apparently flat plateau
        for seconds in (60, 300, 900, 3600):
            peak = max((v for t, v in h if now-t <= seconds), default=soc)
            # Do not extrapolate one 0.4-point reporting step as a sustained
            # drop of 24 points/hour. It is covered by the one-point buffer.
            step = .4 if seconds == 60 else 0
            rate = max(rate, (peak-soc-step)*3600/min(seconds, now-h[0][0]))
        self.predicted = round(soc-rate*(deadline-now+120)/3600, 3)
        return self.predicted > guard + 1

    def update(self, now, soc, cfg, minimum, guard, rows, eligible, stopped=False, idle=False):
        self.predicted = None
        eligible = eligible and cfg["enabled"] and numeric(soc) and 0 <= soc <= 100
        self.observe_startup(now, soc, minimum, eligible, idle)
        if not eligible:
            self.reset()
            self.history.clear()
            self.reason = "Herstel uit" if not cfg["enabled"] else "Herstel niet actief"
            return 0
        self.observe(now, soc)
        if self.floor != minimum:
            self.reset()
            self.floor = minimum
        if soc >= minimum:
            self.reset()
            self.wait_limit = None
            self.reason = "Reserve op peil"
            return 0
        urgent = soc <= guard
        # Accept one idle measurement step on the safe side of the hard
        # cutoff. A new drop or changed settings releases this latch.
        if not urgent and 0 < minimum-soc <= .400001 and (
                self.finished_at == soc or (self.started is not None and stopped)):
            self.reset()
            self.finished_at = soc
            self.wait_limit = None
            self.reason = "Binnen herstelmarge"
            return 0
        self.finished_at = None
        if self.started is None and not urgent:
            if soc > minimum-cfg["margin_pct"]:
                self.reset()
                self.reason = "Binnen herstelmarge"
                return 0
            if self.since is None:
                self.since = now
            if now-self.since < cfg["delay_s"] and (self.wait_limit is None or now < self.wait_limit):
                self.reason = "Daling bevestigen"
                return 0
            # Only an already granted delay may bridge a legitimate handover.
            planned = self.deadline if rows is None else next_charge(now, rows, cfg["wait_min"])
            if (planned is not None and now < planned <= now+cfg["wait_min"]*60
                    and (self.wait_limit is None or planned <= self.wait_limit)
                    and self.safe_to_wait(now, soc, guard, planned)):
                self.deadline = self.wait_limit = planned
                self.reason = ("Wacht op goedkopere laadbeurt na herstart" if now-self.history[0][0] < 300
                               else "Wacht op goedkopere laadbeurt")
                return 0
        if self.started is None:
            self.started = now
        self.deadline = None
        self.reason = "Reserve direct aanvullen" if urgent else "Reserve aanvullen"
        return cfg["recovery_limit_w"]


def deadline(data, local):
    """All limits apply simultaneously. Use elapsed seconds for durations and DST-safe wall times."""
    now = local.timestamp()
    limits = [now+86400]
    if "minutes" in data:
        limits.append(now+60*validated(data["minutes"], 1, 1440, 1))
    if data.get("quarter_end") is True:
        limits.append((now//900+1)*900)
    if "end_time" in data:
        clock = data["end_time"]
        if not isinstance(clock, str) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", clock):
            raise ValueError("Gebruik een eindtijd in uu:mm.")
        hour, minute = map(int, clock.split(":"))
        end = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if end.timestamp() <= now:
            end += timedelta(days=1)
        real = datetime.fromtimestamp(end.timestamp(), local.tzinfo)
        if (real.hour, real.minute) != (hour, minute):
            raise ValueError("Deze eindtijd bestaat niet door de klokwissel.")
        limits.append(end.timestamp())
    if len(limits) == 1 and not ({"target_pct", "energy_kwh"} & data.keys()):
        raise ValueError("Kies een eindtijd, tijdsduur, energiehoeveelheid of doelpercentage.")
    return min(limits)


def sale_info(row, minimum, soc):
    sale = row.get("sale")
    if (soc is None or not isinstance(sale, dict) or row.get("lookahead") is not True
            or not numeric(row.get("power_w")) or row["power_w"] > 0
            or not all(numeric(sale.get(k)) for k in ("floor_pct","house_reserve_pct","ac_wh_per_pct"))
            or not 0 < sale["ac_wh_per_pct"] <= 160 or not 0 <= sale["house_reserve_pct"] <= 100
            or not 0 <= sale["floor_pct"] < 100):
        return None, 0.0
    floor = max(sale["floor_pct"], minimum+sale["house_reserve_pct"])
    return floor, max(0, soc-floor)*sale["ac_wh_per_pct"]/1000


def start(data, local, soc, minimum, high, sale_floor):
    if data.keys() - {"action","kind","source","power_w","minutes","end_time","quarter_end",
                      "target_pct","energy_kwh","override"}:
        raise ValueError("Onbekende opdrachtinstelling.")
    kind, source = data.get("kind"), data.get("source")
    if (kind, source) not in (("charge","grid"), ("charge","mixed"), ("charge","solar"),
                              ("sell","solar"), ("sell","surplus"), ("sell","fixed"), ("sell","max")):
        raise ValueError("Kies een geldige laadbron of verkoopwijze.")
    manual = data.get("override", False)
    if type(manual) is not bool or type(data.get("quarter_end", False)) is not bool:
        raise ValueError("Ongeldige bevestiging.")
    if manual and not (kind == "sell" and source in ("fixed","max")):
        raise ValueError("Deze keuze staat geen uitzondering toe.")
    watts = validated(data.get("power_w", 0), 0, 3680, 10)
    if kind == "sell" and source == "fixed" and not watts:
        raise ValueError("Kies een vast terugleververmogen.")
    energy = validated(data["energy_kwh"], 0.01, 100) if "energy_kwh" in data else None
    stop = validated(data.get("target_pct", high if kind == "charge" else minimum), 0, 100)
    if kind == "charge":
        if not (10 <= stop <= high and soc < stop):
            raise ValueError("Kies een hoger doel binnen de laadgrens.")
        stop = min(high, ceil(stop*2.5-1e-8)/2.5)
    elif source == "solar":
        if "target_pct" in data and not ({"minutes","end_time","energy_kwh"} & data.keys()
                                         or data.get("quarter_end")):
            raise ValueError("Zonneoverschot vraagt een tijdslimiet of hoeveelheid.")
        stop = minimum
    else:
        if not manual:
            if sale_floor is None or soc <= sale_floor:
                raise ValueError("Geen rendabele verkoopruimte. Kies zo nodig expliciet vast of maximaal.")
            stop = max(stop, sale_floor)
        if not minimum <= stop < soc:
            raise ValueError("Kies een verkoopgrens boven de reserve en onder de huidige lading.")
        stop = ceil(stop*2.5-1e-8)/2.5
        if stop >= soc:
            raise ValueError("Onvoldoende verkoopruimte na afronding van de accugrens.")
    return dict(kind=kind, source=source, power_w=watts or 3680, target_pct=stop,
                energy_kwh=energy, override=manual, started_ts=local.timestamp(),
                until_ts=deadline(data, local), progress_kwh=0.0, amount_eur=0.0,
                **{k:data[k] for k in ("minutes","end_time","quarter_end") if k in data})


class Meter:
    """Integrate energy separately from the part bought or sold on the grid."""
    def __init__(self):
        self.previous = None
        self.energy = self._amount = 0.0
        self.pending = None

    @property
    def money(self):
        return self._amount if self.pending is None else None

    def settle(self, now, source, price):
        """Only a validated quote for the same supplier and quarter can fill a gap."""
        if self.pending is None:
            return
        q, provider, energy = self.pending
        if not 0 <= now-q < 60 or source != provider:
            self._amount = None
        elif not numeric(price):
            return
        else:
            self._amount += energy*price
        self.pending = None

    def _bill(self, energy, quarter, rate, source, now):
        if not energy or self._amount is None:
            return
        if numeric(rate):
            self._amount += energy*rate
        elif source and 0 <= now-quarter < 60:
            missing = self.pending[2] if self.pending else 0.0
            self.pending = (quarter, source, missing+energy)
        else:
            self._amount = None
            self.pending = None

    def add(self, at, watts, price, gap, *, billed=None, now=None, source=None):
        if not numeric(at) or not numeric(watts) or watts < 0:
            raise ValueError("Meting ontbreekt.")
        if billed is None:
            billed = watts
        if not numeric(billed) or not 0 <= billed <= watts:
            raise ValueError("Netmeting ontbreekt.")
        now = at if now is None else now
        self.settle(now, source, price)
        # Quotes refer to the current wall quarter. Measurements can still
        # originate from the previous one during a plan change.
        quarter = at//900*900
        rate = price if quarter == now//900*900 else None
        if self.previous is not None:
            t, w, grid, old_source, old_rate = self.previous
            if at == t:
                return
            if not 0 < at-t <= gap:
                raise ValueError("Meetonderbreking tijdens opdracht.")
            self.energy += (at-t)*(w+watts)/7200000
            if source != old_source and (grid or billed):
                # The actual switching instant between samples is unknown.
                self._amount = self.pending = None
            if t < quarter:
                # Split the trapezoid at the exact boundary, including a
                # proportionate share of a ramp in measured power.
                middle = grid+(billed-grid)*(quarter-t)/(at-t)
                self._bill((quarter-t)*(grid+middle)/7200000, quarter-900, old_rate, old_source, now)
                t, grid, old_rate = quarter, middle, rate
            elif quarter < now//900*900 and source == old_source:
                rate = old_rate
            if not numeric(old_rate) and source:
                old_rate = rate
            self._bill((at-t)*(grid+billed)/7200000, quarter, old_rate, source, now)
        self.previous = at, watts, billed, source, rate
