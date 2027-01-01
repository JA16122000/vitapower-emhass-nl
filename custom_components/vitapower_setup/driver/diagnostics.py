# Embedded under vitapower_setup, December 2026. See WIJZIGINGEN.txt.
# Modified for VitaPower EMHASS offline integration, 2026-12-18. See WIJZIGINGEN.txt.
"""Cached diagnostic summary. Never return raw registers, user settings or IDs."""

from copy import deepcopy
from time import monotonic
from .const import CONF_READ_ONLY, DRIVER_VERSION
from .coordinator import VitaPowerConfigEntry


async def async_get_config_entry_diagnostics(hass, entry: VitaPowerConfigEntry) -> dict:
    runtime = (getattr(entry, "runtime_data", None) or {}).get("driver")
    output = {"read_only": (entry.data.get("driver") or {}).get(CONF_READ_ONLY, True),
              "control": runtime is not None and runtime.controller is not None,
              "loaded": runtime is not None}
    panel = (getattr(entry, "runtime_data", None) or {}).get("restart_panel")
    signals = getattr(panel, "signal_watch", None)
    if signals is not None:
        output["signal_watch"] = signals.summary()
    if runtime is None:
        return output
    now = monotonic()
    groups = {"battery", "inverter", "dispatch", "system", "identity", "settings"}
    for name in ("readings", "settings"):
        coordinator = getattr(runtime, name)
        report = coordinator.data
        ok = coordinator.last_update_success is True and report is not None
        output[name] = {
            "ok": ok,
            "updated": sorted(groups.intersection(report.updated)) if ok else [],
            "failed": sorted(groups.intersection(report.failed)) if ok else [],
            "response_age_ms": {
                k: round(1000 * (now - report.captured_s[k]), 1)
                for k in sorted(groups.intersection(report.updated, report.captured_s))
                if k not in report.failed and k != "identity"
            } if ok else {},
            "source_timestamps": sorted(groups.intersection(report.sampled_s)) if ok else [],
        }
    bus = runtime.readings.device.modbus_unit
    for key in ("extra_registers", "practice"):
        observer = getattr(runtime.readings, key, None)
        if observer is not None:
            output[key] = observer.summary()
    output["failed_requests"] = bus.failures
    timing = getattr(bus, "bus_timing", None)
    if timing is not None:
        output["bus_timing"] = timing.summary()
    # Logical calls started, not TCP packets or lower-layer retries.
    output["driver_version"] = DRIVER_VERSION
    if entry.runtime_data.get("zero_restart_status"):
        output["zero_restart"] = dict(entry.runtime_data["zero_restart_status"])
    if runtime.controller is not None:
        output.update(accepted=bus.accepted, released=bus.released, rejected=bus.rejected,
                      last_ack_ms=bus.last_ack_ms, last_ack_power=bus.last_ack_power,
                      limit_source="local_ha", app_limits=None)
        output["zero_transitions"] = runtime.controller.zero_transitions.copy()
        output["last_failure_kind"] = runtime.controller.last_failure_kind
        output["identity_waits"] = runtime.controller.identity_waits
        output["dispatch_failures"] = runtime.controller.dispatch_failures
        output["last_failure_stage"] = runtime.controller.last_failure_stage
        output["last_failure_substage"] = runtime.controller.last_failure_substage
        output["recent_dispatch_events"] = [
            deepcopy(row) for row in runtime.controller.recent_dispatch_events
        ]
        output["dispatch_trace"] = bus.dispatch_trace.diagnostics()
        output["shortened_dispatches"] = bus.shortened_dispatches
        output["last_ack_duration_s"] = (
            bus.last_ack_command.duration if bus.last_ack_command is not None else None
        )
    dispatch_reads = bus.dispatch_reads if runtime.controller is not None else 0
    dispatch_writes = bus.dispatch_writes if runtime.controller is not None else 0
    # Optional FC03 reads take the managed lock but bypass bus.sequence.
    optional_reads = output.get("extra_registers", {}).get("reads", 0)
    output["modbus_calls"] = {
        "optional_reads": optional_reads,
        "poll_reads": bus.sequence,
        "dispatch_reads": dispatch_reads,
        "dispatch_writes": dispatch_writes,
        "total": bus.sequence + optional_reads + dispatch_reads + dispatch_writes,
    }
    stamps = list(bus.ac_receipts)
    output["ac_poll"] = {
        "target_ms": round(runtime.readings._period * 1000),
        "receipt_age_ms": round((now - stamps[-1]) * 1000, 1) if stamps else None,
        "intervals_ms": [round((b - a) * 1000, 2) for a,b in zip(stamps, stamps[1:])],
        "gaps_over_3s": runtime.readings.ac_gaps_over_3s,
        "last_gap_at": runtime.readings.ac_last_gap_at,
        "max_interval_ms": runtime.readings.ac_max_interval_ms,
        "interleaved_polls": runtime.readings.ac_interleaved_polls,
        "recent_gaps": [
            {"received_at": received.isoformat(timespec="milliseconds"),
             "interval_ms": gap, "before_read_ms": before, "read_ms": read}
            for received, gap, before, read in getattr(bus, "ac_gaps", ())
        ],
        "source_time": "unknown",
    }
    # Only complete battery replies count. Neither interval nor relative
    # arrival time is evidence of simultaneous sampling inside the inverter.
    dc = list(bus.dc_receipts)
    output["dc_poll"] = {
        "receipt_age_ms": round(1000 * (now - dc[-1][0]), 1) if dc else None,
        "intervals_ms": [round(1000 * (b[0] - a[0]), 2) for a, b in zip(dc, dc[1:])],
        "since_previous_ac_ms": [
            round(1000 * (end - ac), 2) if ac is not None else None for end, ac in dc
        ],
        "source_time": "unknown",
    }
    output["recent_reads"] = [
        {"sequence": seq, "start_register": addr, "words": count,
         "elapsed_ms": round((end-start)*1000, 3), "ok": ok}
        for seq, addr, count, start, end, ok in bus.timings
    ]
    return output
