"""Last stable AC/DC conversion window, derived from existing readings."""
from collections import deque
from dataclasses import dataclass
from math import isfinite
from time import monotonic
from homeassistant.components.sensor import SensorEntity, SensorEntityDescription
from homeassistant.const import PERCENTAGE
from homeassistant.core import callback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.util import dt as dt_util

from .entity import VitaPowerEntity, VitaPowerEntityDescription, source_available

@dataclass(frozen=True, kw_only=True)
class MeterDescription(VitaPowerEntityDescription, SensorEntityDescription):
    """Last validated result. It is not a continuous power measurement."""

def build_meter(runtime):
    key = "stable_efficiency"
    return EfficiencySensor(runtime, MeterDescription(
        key=key, translation_key=key, component="inverter",
        native_unit_of_measurement=PERCENTAGE, icon="mdi:battery-sync-outline",
        suggested_display_precision=2))


def valid(x,lo,hi):
    return type(x) in (float,int) and lo<=x<=hi and isfinite(x)

class Stable:
    """Integrate AC and DC separately over the same stable 30 second window."""
    def __init__(self):
        self.ac=deque(maxlen=80)
        self.dc=deque(maxlen=20)
        self.last=None
        self.end=None

    def gap(self):
        self.ac.clear()
        self.dc.clear()

    @staticmethod
    def integral(seq,start,end):
        rows=[(max(t,start),abs(v)) for t,v in seq if t<=end]
        if not rows or rows[0][0]>start:
            return None
        return sum((b[0]-a[0])*a[1] for a,b in zip(rows,rows[1:]+[(end,0)]))

    def feed(self,t,watts,td,dc):
        if (not valid(watts,-4500,4500) or not valid(dc,-6000,6000)
                or abs(watts)<100 or abs(dc)<60 or dc*watts<=0
                or not valid(td-t,-5,1)):
            self.gap()
            return
        if self.ac and (not 0<t-self.ac[-1][0]<=3 or not 0<=td-self.dc[-1][0]<=6
                or abs(self.ac[0][1]-watts)>max(12,abs(watts)*.04)
                or abs(self.dc[0][1]-dc)>max(16,abs(dc)*.05)
                or (td==self.dc[-1][0] and dc!=self.dc[-1][1])):
            self.gap()
        self.ac.append((t,watts))
        if self.dc and td==self.dc[-1][0]:
            return
        self.dc.append((td,dc))
        end=min(t,td)
        if (abs(t-td)>1 or len(self.dc)<6 or len(self.ac)<16 or
                (self.end is not None and end-self.end<30)):
            return
        a=self.integral(self.ac,end-30,end)
        d=self.integral(self.dc,end-30,end)
        if not a or not d:
            return
        ratio=a/d if watts>0 else d/a
        if not 0<ratio<=1:
            return
        self.end=end
        self.last=dict(efficiency_pct=round(100*ratio,2),direction="ontladen" if watts>0 else "laden",
                       duration_s=30,ac_w=round(a/30,1),dc_w=round(d/30,1))

def restore_result(attrs):
    if not isinstance(attrs,dict) or attrs.get('meetversie')!=1:
        return None
    r=attrs.get('laatste_meting')
    if not isinstance(r,dict) or not valid(r.get('efficiency_pct'),0,100):
        return None
    dt=r.get('meettijd')
    if not isinstance(dt,str) or len(dt)>40:
        return None
    try:
        stamp=dt_util.parse_datetime(dt)
        if not stamp or not stamp.tzinfo or stamp>dt_util.utcnow():
            return None
    except (ValueError,TypeError,OverflowError):
        return None
    if (r.get("direction") not in ("laden", "ontladen") or r.get("duration_s") != 30
            or not valid(r.get("ac_w"), 100, 4500) or not valid(r.get("dc_w"), 60, 6000)):
        return None
    ratio = r["ac_w"]/r["dc_w"] if r["direction"] == "ontladen" else r["dc_w"]/r["ac_w"]
    keys = ("efficiency_pct", "ac_w", "dc_w", "direction", "duration_s", "meettijd")
    if ratio <= 1 and abs(r["efficiency_pct"] - 100*ratio) < 0.2:
        return {key: r[key] for key in keys}
    return None


class EfficiencySensor(VitaPowerEntity,SensorEntity,RestoreEntity):
    def __init__(self,runtime,description):
        super().__init__(runtime,description)
        self.meter = Stable()
        self.prev_stamp=None
        self.ok=False

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        previous=await self.async_get_last_state()
        if previous is not None and self.meter.last is None:
            self.meter.last=restore_result(dict(previous.attributes))
        self._handle_coordinator_update()

    @callback
    def _handle_coordinator_update(self):
        co=self.coordinator
        ok=(source_available(co,'inverter') and source_available(co,'battery')
            and not co.data.failed and co.firmware.verified)
        old=self.meter.last
        if ok:
            t=co.data.captured_s['inverter']
            tb=co.data.captured_s['battery']
            ok=abs(t-tb)<=5 and monotonic()-t<=5
        if ok and self.prev_stamp==t:
            return
        if ok:
            self.prev_stamp=t
            device=co.device
            self.meter.feed(t, device.inverter.ac_power, tb, device.battery.dc_power)
        else:
            self.prev_stamp=None
            self.meter.gap()
        new=self.meter.last is not None and self.meter.last is not old
        if new:
            self.meter.last['meettijd']=dt_util.now().isoformat(timespec='seconds')
        if new or self.ok != ok:
            self.ok = ok
            self.async_write_ha_state()

    @property
    def available(self):
        return self.ok and super().available

    @property
    def native_value(self):
        return self.meter.last['efficiency_pct'] if self.meter.last else None

    @property
    def extra_state_attributes(self):
        return {
            "meetversie": 1,
            "laatste_meting": self.meter.last,
            "tijdbron": "ontvangst driver",
            "onafhankelijke_meter": False,
            "methode": "30 s stabiel, laden DC / AC, ontladen AC / DC",
            "minimum_ac_w": 100,
            "minimum_dc_w": 60,
            "status": "Laatste meetvak" if self.meter.last else "Wacht op een stabiel meetvak",
        }
