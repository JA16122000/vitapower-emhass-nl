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
        "custom_components/vitapower_setup/manifest.json",
        "custom_components/vitapower_setup/config_flow.py",
        "custom_components/vitapower_setup/__init__.py",
        "custom_components/vitapower_setup/translations/nl.json",
        "packages/vitapower_prices.yaml",
        "packages/vitapower_planner.yaml",
        "packages/vitapower_control.yaml",
        "packages/vitapower_meters.yaml",
        "www/vitapower-plan-card.js",
        "planner/config.example.json",
        "planner/appliance_forecast.py",
        "planner/apparaten.example.json",
        "driver/beheer.py",
        "driver/vingerafdrukken.json",
        "driver/alphaess_modbus_vitapower/control.py",
        "driver/alphaess_modbus_vitapower/manifest.json",
        "driver/alphaess_modbus_vitapower/LICENTIE-UPSTREAM.txt",
        "driver/alphaess_modbus_vitapower/WIJZIGINGEN.txt",
        "driver/nl/beheer.py",
        "driver/nl/vingerafdrukken.json",
        "driver/nl/alphaess_modbus_vitapower/control.py",
        "driver/nl/alphaess_modbus_vitapower/managed.py",
        "driver/nl/alphaess_modbus_vitapower/limits.py",
        "driver/nl/alphaess_modbus_vitapower/extra_registers.py",
        "driver/nl/alphaess_modbus_vitapower/register_codes.py",
        "driver/nl/alphaess_modbus_vitapower/register_entities.py",
        "driver/nl/alphaess_modbus_vitapower/practice.py",
        "driver/nl/alphaess_modbus_vitapower/manifest.json",
        "driver/nl/alphaess_modbus_vitapower/LICENTIE-UPSTREAM.txt",
        "driver/nl/alphaess_modbus_vitapower/WIJZIGINGEN.txt",
        "www/vitapower-hulp/index.html",
        "www/vitapower-hulp/kaarten/dagtellers.yaml",
        "LEES-MIJ-EERST-VITAPOWER.txt",
    }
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
