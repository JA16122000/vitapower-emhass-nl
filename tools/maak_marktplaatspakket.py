"""Synchronise public assets at build time and audit the single HACS domain."""
import argparse
import json
from pathlib import Path

from installeren import COMPONENT, ROOT

INDEX = "tools/integratiebestanden.json"
CARDS = ("bediening", "dagtellers", "installatiestatus", "meters", "planning", "prijs-en-status")


def assets(root):
    root = Path(root).resolve(strict=True)
    targets = {"vitapower-plan-card.js": "dashboard/vitapower-plan-card.js",
               "vitapower-hulp/index.html": "handleiding/index.html"}
    for name in CARDS:
        targets[f"vitapower-hulp/kaarten/{name}.yaml"] = f"dashboard/kaarten/{name}.yaml"
    for name in ("vitapower-monitor.yaml", "vitapower-dashboard.yaml"):
        targets["vitapower-hulp/" + name] = "dashboard/" + name
    for dest, src in targets.items():
        source = root / src
        target = root / COMPONENT / "www" / dest
        if source.resolve(strict=True) != source or target.resolve() != target:
            raise ValueError("Omgeleid dashboardbestand")
        yield source, target


def component_files(root=ROOT):
    """Use only explicit, reviewed paths. No bundle, cache or hidden files."""
    root = Path(root).resolve(strict=True)
    index = root / INDEX
    if index.resolve(strict=True) != index:
        raise ValueError("Omgeleide bestandslijst")
    names = json.loads(index.read_bytes())
    mandatory = {"manifest.json", "__init__.py", "driver/__init__.py", "driver/LICENTIE-UPSTREAM.txt",
                 "sensor.py", "frontend.py", "config_flow.py", "translations/nl.json", "translations/en.json",
                 "bediening.py", "number.py", "select.py", "binary_sensor.py"}
    if names != sorted(set(names)) or not mandatory.issubset(names):
        raise ValueError("Onvolledige of dubbele bestandslijst")
    for source, target in assets(root):
        if (target.relative_to(root / COMPONENT).as_posix() not in names
                or not target.is_file() or target.read_bytes() != source.read_bytes()):
            raise ValueError(f"Verouderde kaart of handleiding: {source.name}")
    result = []
    for name in names:
        relative = Path(name)
        target = COMPONENT / relative
        path = root / target
        if (not target.is_relative_to(COMPONENT) or relative.as_posix() != name or "\\" in name
                or any(part.startswith(".") or ":" in part or part == "__pycache__" for part in relative.parts)
                or relative.suffix in {".zip", ".pyc"} or relative.name in {"secrets.yaml", "configuration.yaml"}
                or (relative.name == "manifest.json" and name != "manifest.json")
                or path.resolve(strict=True) != path or not path.is_file()):
            raise ValueError(f"Ongeldig bestand: {name}")
        result.append((path, target))
    return result


def sync(root=ROOT, check=False):
    if not check:
        for source, target in assets(root):
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists() or source.read_bytes() != target.read_bytes():
                target.write_bytes(source.read_bytes())
    component_files(root)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    sync(check=parser.parse_args().check)
