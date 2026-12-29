#!/usr/bin/env python3
"""Bouw de inhoud van de installatie-ZIP uit dezelfde bronnen als de CLI."""
import argparse
from pathlib import Path

from installeren import ROOT, files, install


def build(destination):
    destination = destination.expanduser().resolve()
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise ValueError(f"Kies voor de distributie een lege of nieuwe map: {destination}")
    copies = files(ROOT, tibber=True, nordpool=True)
    required = {
        "packages/vitapower_prices.yaml", "packages/vitapower_planner.yaml", "packages/vitapower_control.yaml",
        "packages/vitapower_meters.yaml", "vitapower/hardware.yaml", "vitapower/meters.yaml",
        "planner/config.example.json", "planner/appliance_forecast.py", "planner/resume_shadow.py",
        "planner/queue_shadow.py", "planner/plan_shadow.py", "planner/apparaten.example.json",
        "vitapower-pakket.json", "LEES-MIJ-EERST-VITAPOWER.txt", "vitapower-dashboard.yaml",
    }
    if any(path.parts[0] in ("www", "custom_components", "driver", "driver_nl") for _, path in copies):
        raise ValueError("De optionele installatie bevat een integratie of een frontendbestand.")
    missing = required - {path.as_posix() for _, path in copies}
    if missing:
        raise ValueError(f"Onvolledige distributie: {', '.join(sorted(missing))}")
    install(destination, copies)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bestemming", type=Path)
    try:
        build(parser.parse_args().bestemming)
    except (OSError, ValueError) as err:
        parser.exit(1, f"Installatiemap kon niet worden opgebouwd. {err}\n")
