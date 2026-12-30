"""Offline vergelijking van afzonderlijke AC- en DC-energietotalen.

No device I/O; no control decisions. A caller must establish the provenance,
direction, interval coverage and endpoint evidence from the original reports.
"""
from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class EnergyWindow:
    source: str
    side: str  # "ac" or "dc"; do not combine separate unverified counters
    start_s: float
    end_s: float
    incoming_kwh: float
    outgoing_kwh: float
    continuous: bool  # same meter and interval; no reset, gap or invalid reading
    approximate: bool = True

    def valid(self):
        values = (self.start_s, self.end_s, self.incoming_kwh, self.outgoing_kwh)
        return (
            isinstance(self.source, str) and bool(self.source.strip())
            and self.side in ("ac", "dc") and self.continuous is True
            and type(self.approximate) is bool
            and all(type(value) in (int, float) and abs(value) < 1e15
                    and isfinite(value) for value in values)
            and self.end_s > self.start_s
            and self.incoming_kwh >= 0 and self.outgoing_kwh >= 0
        )


def ratio(numerator, denominator):
    return 100 * numerator / denominator if denominator > 0 else None


def compare(ac, dc=None, *, endpoints_matched=False, complete_cycle=False):
    """Return descriptive interval ratios, not a standby-corrected efficiency.

    "cycle_ac_ac_pct" is only populated for a documented complete cycle with
    matching stored-state endpoints. The other ratios do not by themselves
    prove converter efficiency or extra usable capacity.
    """
    result = {
        "ac_source": None, "dc_source": None, "ac_interval_ratio_pct": None,
        "cycle_ac_ac_pct": None, "dc_in_over_ac_in_pct": None,
        "ac_out_over_dc_out_pct": None, "approximate": None,
        "same_window": False,
    }
    if not isinstance(ac, EnergyWindow) or not ac.valid() or ac.side != "ac":
        return result
    result.update(ac_source=ac.source, approximate=ac.approximate,
                  ac_interval_ratio_pct=ratio(ac.outgoing_kwh, ac.incoming_kwh))
    if (endpoints_matched is True and complete_cycle is True
            and 0 < ac.outgoing_kwh <= ac.incoming_kwh):
        result["cycle_ac_ac_pct"] = result["ac_interval_ratio_pct"]
    if (not isinstance(dc, EnergyWindow) or not dc.valid() or dc.side != "dc"
            or (dc.start_s, dc.end_s) != (ac.start_s, ac.end_s)):
        return result
    result.update(dc_source=dc.source, same_window=True,
                  approximate=ac.approximate or dc.approximate,
                  dc_in_over_ac_in_pct=ratio(dc.incoming_kwh, ac.incoming_kwh),
                  ac_out_over_dc_out_pct=ratio(ac.outgoing_kwh, dc.outgoing_kwh))
    return result
