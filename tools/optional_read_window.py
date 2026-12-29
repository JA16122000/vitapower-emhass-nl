"""Causal replay for optional reads only. Never postpone telemetry or a write.

The candidate period is a test parameter. Calibration is local to one trace.
Use only previous AC receipt gaps, including the AC sample before an optional
request. Don't infer power from timeouts. Omitted attempts are a retrospective
count, not a prediction of how the device would react to a different workload.
"""
import json
import math
import sys
from statistics import median


def finite(x):
    return type(x) in (float, int) and math.isfinite(x) and x >= 0


def defer_optional(sent, history, period):
    """Is there a coherent cluster of at least four recent delayed AC polls?"""
    if not finite(sent) or not finite(period) or period < 5:
        return False
    residuals = []
    for t in history:
        if not finite(t) or not 0 <= sent - t <= 12 * period:
            continue
        # Signed time to the nearest repetition, not an absolute clock phase.
        residuals.append(math.remainder(t - sent, period))
    if len(residuals) < 4:
        return False
    centre = median(residuals)
    close = [x for x in residuals if abs(x - centre) <= .65]
    return (len(close) >= 4 and len(close) >= .7 * len(residuals)
            and .15 <= median(close) <= 1.85)


def replay(rows, period, start=0):
    gaps = []
    last = None
    result = dict(attempts=0, deferred=0, timeouts=0, timeout_overlap=0)
    for ac_at, sent, missed in rows:
        if not finite(ac_at) or (last is not None and ac_at <= last):
            raise ValueError("AC-brontijden moeten strikt oplopen.")
        if last is not None:
            if ac_at - last > 3:
                gaps.clear()
            elif ac_at - last >= 1.55:
                gaps.append(ac_at)
        last = ac_at
        if sent is None:
            continue
        if not finite(sent) or not 0 <= sent - ac_at <= .9 or type(missed) is not bool:
            raise ValueError("Ongeldige extra uitlezing.")
        if sent < start:
            continue
        skip = defer_optional(sent, gaps, period)
        result["attempts"] += 1
        result["deferred"] += int(skip)
        result["timeouts"] += int(missed)
        result["timeout_overlap"] += int(skip and missed)
    return result


if __name__ == "__main__":
    print(json.dumps(replay(**json.load(sys.stdin))))
