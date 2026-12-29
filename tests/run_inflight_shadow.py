"""Replay validated house-load frames, one JSON input and one JSON result per line.

Run from the checkout with python -B tests/run_inflight_shadow.py.
The caller supplies actual readings and a verified limit for each frame.
This runner has no Home Assistant connection, writer or persistent state.
"""

import json
import sys

from pathlib import Path

from test_control import as_function, control_environment


def shadow_advice():
    path = Path(__file__).with_name("inflight_shadow.jinja")
    return as_function(control_environment().from_string(path.read_text(encoding="utf-8")).module.inflight_shadow)


FIELDS = {"band", "normal_w", "ceiling_w", "grid_w", "ac_w", "fb", "prior"}


def replay(lines, output):
    observe = shadow_advice()
    for line in lines:
        result = None
        try:
            frame = json.loads(line)
            if isinstance(frame, dict) and frame.keys() == FIELDS:
                result = observe(**frame)
        except (ValueError, OverflowError):
            # Invalid JSON, nonfinite or excessively large values cannot
            # justify an increase. Preserve the correspondence with input.
            pass
        print(json.dumps(result, allow_nan=False, separators=(",", ":")), file=output, flush=True)


if __name__ == "__main__":
    replay(sys.stdin, sys.stdout)
