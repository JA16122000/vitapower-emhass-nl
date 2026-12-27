#!/usr/bin/env python3
"""Plaats de VitaPower-bestanden in een HA-configuratiemap of een tussenmap."""
import argparse
import errno
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PRIOR_HASHES = tuple(sorted(path.name for path in (ROOT / "tools").glob("distributie-*.json")))
COMPONENT = Path("custom_components/vitapower_setup")
DRIVER = Path("driver/alphaess_modbus_vitapower")
DRIVER_NL = Path("driver_nl") / DRIVER.name


def driver_files(root, driver=DRIVER):
    """Lever de bekende bewaakte driver mee, buiten de actieve integratiemap."""
    if driver not in (DRIVER, DRIVER_NL):
        raise ValueError("Onbekend driverpad.")
    hashes_path = root / driver.parent / "vingerafdrukken.json"
    expected = json.loads(hashes_path.read_text(encoding="utf-8"))["guarded"]
    paths = [driver.parent / name for name in ("vingerafdrukken.json", "beheer.py")]
    if any((root / p).resolve(strict=True) != root.resolve() / p for p in paths):
        raise ValueError("Omgeleid bestand in het driverbeheer.")
    for name, sha256 in sorted(expected.items()):
        path = driver / name
        source = root / path
        if (not path.is_relative_to(driver) or ".." in path.parts
                or source.resolve() != root.resolve() / path or digest(source) != sha256):
            raise ValueError(f"Ongeldig bestand in de meegeleverde driver: {name}")
        paths.append(path)
    return paths


def files(root, tibber=False, nordpool=False):
    """Publieke distributiebestanden met hun pad ten opzichte van /config."""
    assets = {
        "packages": ("vitapower_control.yaml", "vitapower_meters.yaml", "vitapower_planner.yaml", "vitapower_prices.yaml"),
        "custom_templates": ("vitapower_control.jinja", "vp_market.jinja", "vp_meter.jinja", "vp_prices.jinja"),
        "vitapower": ("hardware.yaml", "leveranciers.yaml", "marktcontract.yaml", "meters.yaml", "prijsbronnen.yaml", "tibber.yaml"),
        "planner": ("emhass_plan.py", "appliance_forecast.py", "apparaten.example.json", "config.example.json"),
        "blueprints/automation/vitapower": ("cyclusstart.yaml",),
        COMPONENT: ("__init__.py", "config_flow.py", "const.py", "diagnose.py", "emhass_app.py", "statistics_resource.py", "sensor.py", "setup_files.py",
                    "bediening.py", "ev_priority.py", "reserve.py", "services.yaml", "cycle.py", "cycle_entity.py", "observations.py", "observation_entities.py", "phase_meter.py", "release_files.py", "release_update.py", "switch.py", "update.py",
                    "marketplace_bundle.py", "marketplace_config.py", "bundle.zip", "brand/icon.png",
                    "manifest.json", "strings.json", "translations/en.json", "translations/nl.json"),
    }
    relative = [Path(folder) / name for folder, names in assets.items() for name in names]
    relative.extend(driver_files(root))
    copies = [(root / path, path) for path in relative]
    # Both trees are staged outside the active integration domain. The wizard
    # or the reviewed update transaction performs the single, reversible swap.
    copies.extend((root / path, Path("driver/nl") / path.relative_to(DRIVER_NL.parent))
                  for path in driver_files(root, DRIVER_NL))
    copies.extend([
        (root / "LICENSE", Path("vitapower-LICENSE.txt")),
        (root / "dashboard/vitapower-monitor.yaml", Path("vitapower-monitor.yaml")),
        (root / "dashboard/vitapower-dashboard.yaml", Path("vitapower-dashboard.yaml")),
        (root / "dashboard/vitapower-plan-card.js", Path("www/vitapower-plan-card.js")),
        (root / "handleiding/index.html", Path("www/vitapower-hulp/index.html")),
        (root / "handleiding/LEES-MIJ-EERST.txt", Path("LEES-MIJ-EERST-VITAPOWER.txt")),
    ])
    for name in ("bediening", "dagtellers", "installatiestatus", "meters", "planning", "prijs-en-status"):
        card = name + ".yaml"
        copies.append((root / "dashboard/kaarten" / card, Path("www/vitapower-hulp/kaarten") / card))
    if tibber:
        copies.append((root / "optional/vitapower_tibber.yaml", Path("packages/vitapower_tibber.yaml")))
    if nordpool:
        copies.append((root / "optional/vitapower_nordpool.yaml", Path("packages/vitapower_nordpool.yaml")))
    return copies


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def user_editable(path):
    return (path.parent == Path("vitapower") or
            path.as_posix() in {"vitapower-dashboard.yaml", "packages/vitapower_tibber.yaml",
                                "packages/vitapower_nordpool.yaml"})


def prior_hashes(root=ROOT):
    allowed = {}
    for name in PRIOR_HASHES:
        hashes = json.loads((root / "tools" / name).read_text(encoding="utf-8"))
        for path, sha256 in hashes.items():
            allowed.setdefault(path, set()).add(sha256)
    return allowed


def operation(target, incoming, rel, old, update):
    if not target.exists():
        return "toevoegen"
    if not target.is_file():
        raise ValueError(f"Bestemming is geen bestand: {target}")
    current = digest(target)
    if current == incoming:
        return "aanwezig"
    if update:
        if current in old.get(rel.as_posix(), set()):
            return "bijwerken"
        if user_editable(rel):
            return "eigen instellingen bewaren"
    raise ValueError(f"Afwijkend bestand: {target}. Plaats de uitgave in een lege tussenmap en vergelijk beide versies.")


def publish(src, dst, op):
    """Stage het hele bestand op het doelvolume voordat de uiteindelijke naam verschijnt."""
    with tempfile.TemporaryDirectory(dir=dst.parent, prefix=".vp-install-") as temp:
        staged = Path(temp) / "payload"
        with src.open("rb") as input_file, staged.open("xb") as output:
            shutil.copyfileobj(input_file, output)
        if op == "bijwerken":
            shutil.copymode(dst, staged)
            os.replace(staged, dst)
        elif os.name == "nt":
            # Windows rename weigert bestaande doelbestanden.
            os.rename(staged, dst)
        else:
            try:
                os.link(staged, dst)
            except OSError as exc:
                if exc.errno not in {errno.ENOTSUP, errno.EOPNOTSUPP, errno.EPERM}:
                    raise
                # Sommige netwerkshares hebben geen hardlinks. Maak ook hier
                # exclusief aan, ruim een foutieve overdracht op.
                with dst.open("xb") as output:
                    try:
                        with staged.open("rb") as input_file:
                            shutil.copyfileobj(input_file, output)
                        output.flush()
                    except BaseException:
                        output.close()
                        dst.unlink(missing_ok=True)
                        raise


def install(destination, copies, preview=False, update=False, old=None):
    """Controleer eerst alle paden. Schrijf alleen nieuwe of herkend ongewijzigde bestanden."""
    destination = Path(destination).resolve()
    if old is None:
        old = prior_hashes() if update else {}
    plan = []
    for src, target in copies:
        if not src.is_file():
            raise ValueError(f"Bestand ontbreekt in deze uitgave: {src.name}")
        dst = destination / target
        if dst.resolve() != dst or target.is_absolute() or ".." in target.parts:
            raise ValueError(f"Controleer het omgeleide pad: {dst}")
        for parent in dst.parents:
            if parent.exists():
                if not parent.is_dir():
                    raise ValueError(f"Verwacht een map: {parent}")
                break
        incoming = digest(src)
        op = operation(dst, incoming, target, old, update)
        plan.append((src, target, incoming, op))
    for src, target, incoming, op in plan:
        dst = destination / target
        print(f"{op}: {dst}")
        if not preview and op in {"toevoegen", "bijwerken"}:
            dst.parent.mkdir(parents=True, exist_ok=True)
            # Controleer nogmaals vlak voor schrijven. Een andere installatie kan
            # dit bestand sinds de eerste vergelijking hebben geplaatst.
            current_op = operation(dst, incoming, target, old, update)
            if current_op in {"toevoegen", "bijwerken"}:
                publish(src, dst, current_op)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bestemming", type=Path, help="De configuratiemap van HA of een lege tussenmap")
    parser.add_argument("--tibber", action="store_true", help="Neem de optionele Tibber-adapter mee")
    parser.add_argument("--nordpool", action="store_true", help="Neem de optionele NL-contracttariefberekening mee")
    parser.add_argument("--proef", action="store_true", help="Laat de acties vooraf zien zonder te schrijven")
    parser.add_argument("--bijwerken", action="store_true", help="Werk herkenbare originele distributiebestanden bij")
    args = parser.parse_args()
    try:
        install(args.bestemming.expanduser(), files(ROOT, args.tibber, args.nordpool),
                preview=args.proef, update=args.bijwerken)
    except (OSError, ValueError) as err:
        parser.exit(1, f"Installatie onderbroken. {err}\n")


if __name__ == "__main__":
    main()
