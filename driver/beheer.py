#!/usr/bin/env python3
"""Controleer en plaats de meegeleverde VitaPower-driver vanaf een HA-configuratiemap."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from uuid import uuid4


ROOT = Path(__file__).resolve().parent
DOMAIN = "alphaess_modbus_vitapower"
ABSENT = "afwezig"
GUARDED = "0.4.0 met opstartbeveiliging 1"
NOTICES = {"LICENTIE-UPSTREAM.txt", "WIJZIGINGEN.txt"}


def fingerprints():
    data = json.loads((ROOT / "vingerafdrukken.json").read_text(encoding="utf-8"))
    guarded = data["guarded"]
    stock = {k: v for k, v in guarded.items() if k not in NOTICES}
    stock.update(data["stock_04"])
    old = {**stock, **data["stock_03"]}
    return {
        GUARDED: guarded,
        "0.4.0 standaard": stock,
        "0.3.0 standaard": old,
        "0.4.0 referentie met beveiliging 1": {**stock, **data["reference_guard"]},
        "0.3.0 referentie met beveiliging 1": {**old, **data["reference_guard"]},
    }


def safe(path):
    if path.is_symlink():
        raise ValueError(f"Symbolische koppeling overgeslagen. Controleer {path}")
    return path


def contents(folder):
    safe(folder)
    if not folder.is_dir():
        raise ValueError(f"Geen drivermap: {folder}")
    found = {}
    for path in sorted(folder.rglob("*")):
        safe(path)
        if path.is_dir():
            continue
        if not path.is_file():
            raise ValueError(f"Onbekend bestandstype: {path}")
        if path.parent.name == "__pycache__" and path.suffix == ".pyc":
            continue
        found[path.relative_to(folder).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def identify(folder, known):
    if not safe(folder).exists():
        return ABSENT
    actual = contents(folder)
    for name, expected in known.items():
        if actual == expected:
            return name
    raise ValueError(f"Onbekende of lokaal gewijzigde driver in {folder}. Controleer versie en eigen wijzigingen.")


def checked_config(config):
    config = config.expanduser().resolve(strict=True)
    if not safe(config / "configuration.yaml").is_file():
        raise ValueError("Kies de bestaande HA-configuratiemap die configuration.yaml bevat.")
    safe(config / "custom_components")
    return config


@contextmanager
def lock(work):
    # A process exit releases an advisory lock. Keep the inode for other waiters.
    work.mkdir(mode=0o700, exist_ok=True)
    with safe(work / "lock").open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("Een andere driverbewerking is actief of de gedeelde map ondersteunt geen bestandsvergrendeling.") from exc
        yield


def backup_dir(work, token):
    if not isinstance(token, str) or not re.fullmatch("[0-9a-f]{32}", token):
        raise ValueError("Gebruik het volledige herstelnummer dat de installatie heeft getoond.")
    return safe(work / token)


def record(directory, known):
    data = json.loads(safe(directory / "herstel.json").read_text(encoding="utf-8"))
    if any(data[key] not in (ABSENT, *known) for key in ("voor", "na")):
        raise ValueError(f"Onbekende versie in herstelgegevens in {directory}")
    return data


def finish(work, target, token, known):
    directory = backup_dir(work, token)
    data = record(directory, known)
    old, new = data["voor"], data["na"]
    active = identify(target, known)
    previous = directory / "vorige"
    incoming = directory / "gereed"
    pending = work / "lopend"
    if active == new and identify(previous, known) == old:
        pending.unlink()
        return
    if active == old and old != ABSENT and identify(previous, known) == ABSENT:
        if identify(incoming, known) != new:
            raise ValueError(f"De klaargezette driver is gewijzigd. Controleer {directory}.")
        target.rename(previous)
    elif active != ABSENT or identify(previous, known) != old:
        raise ValueError(f"De drivermap is intussen gewijzigd. Controleer {directory}.")
    try:
        if identify(previous, known) != old:
            raise ValueError("De eerdere driver is tijdens het plaatsen gewijzigd.")
        if new != ABSENT:
            if identify(incoming, known) != new:
                raise ValueError("De klaargezette driver is gewijzigd.")
            incoming.rename(target)
        if identify(target, known) != new:
            raise ValueError("De geplaatste driver komt niet overeen met de verwachte bestanden.")
    except (OSError, ValueError):
        if not safe(target).exists() and safe(previous).is_dir():
            previous.rename(target)
        raise
    pending.unlink()


def interrupted_state(work, token, known):
    data = record(backup_dir(work, token), known)
    return f"Onderbroken bewerking naar {data['na']} (herstelnummer {token})"


def apply(config, action, token=None, *, expected=None, preview_recovery=False):
    """Return (observed installation, backup identifier, optional recovered transaction)."""
    config = checked_config(config)
    known = fingerprints()
    packaged = ROOT / DOMAIN
    if identify(packaged, known) != GUARDED:
        raise ValueError("De meegeleverde driver is onvolledig of gewijzigd. Pak de uitgave opnieuw uit.")
    target = config / "custom_components" / DOMAIN
    work = safe(config / ".vitapower-driver")
    pending = safe(work / "lopend")
    if action == "check":
        if pending.exists():
            if preview_recovery:
                interrupted = pending.read_text(encoding="ascii")
                return interrupted_state(work, interrupted, known), None, None
            raise ValueError("Een plaatsing is onderbroken. Herhaal de vorige opdracht om deze af te ronden.")
        return identify(target, known), None, None
    if action not in ("install", "restore") or (action == "restore") != bool(token):
        raise ValueError("Gebruik install zonder herstelnummer, of restore met herstelnummer.")
    target.parent.mkdir(exist_ok=True)
    with lock(work):
        recovered = None
        if pending.exists():
            recovered = pending.read_text(encoding="ascii")
            if expected is not None and expected != interrupted_state(work, recovered, known):
                raise ValueError("De driverbewerking is sinds de controle gewijzigd. Bekijk het nieuwe overzicht.")
            finish(work, target, recovered, known)
            if expected is not None:
                # One wizard confirmation completes only the reviewed transaction.
                return identify(target, known), recovered, recovered
        current = identify(target, known)
        if expected is not None and current != expected:
            raise ValueError("De geïnstalleerde driver is sinds de controle gewijzigd. Controleer de versie opnieuw.")
        desired, source = GUARDED, packaged
        if action == "restore":
            stored = backup_dir(work, token)
            data = record(stored, known)
            desired, source = data["voor"], stored / "vorige"
            if identify(source, known) != desired:
                raise ValueError("De eerdere inhoud in deze reservekopie is gewijzigd.")
            if current not in (desired, data["na"]):
                raise ValueError("Deze herstelkopie hoort bij een andere huidige installatie.")
        if current == desired:
            return current, None, recovered
        txn = uuid4().hex
        directory = backup_dir(work, txn)
        directory.mkdir(mode=0o700)
        if desired != ABSENT:
            shutil.copytree(source, directory / "gereed", ignore=shutil.ignore_patterns("__pycache__"))
            if identify(directory / "gereed", known) != desired:
                raise ValueError("De gekopieerde bestanden komen niet overeen met de gecontroleerde bron.")
        (directory / "herstel.json").write_text(json.dumps({"voor": current, "na": desired}), encoding="utf-8")
        # Commit the recovery record before the first rename of the active driver.
        with tempfile.NamedTemporaryFile(dir=work, prefix="lopend-", delete=False) as handle:
            handle.write(txn.encode("ascii"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(handle.name, pending)
        finish(work, target, txn, known)
        return desired, txn, recovered


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("actie", choices=["check", "install", "restore"])
    parser.add_argument("config", type=Path, help="HA-configuratiemap, bijvoorbeeld /config")
    parser.add_argument("herstelnummer", nargs="?", help="Het nummer van de te herstellen kopie")
    args = parser.parse_args()
    try:
        state, backup, recovered = apply(args.config, args.actie, args.herstelnummer)
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"Driverbeheer gestopt. {exc}\n")
    if recovered:
        print(f"Onderbroken bewerking hersteld. Herstelnummer {recovered}")
    print(f"VitaPower-driver op schijf: {state}.")
    if backup:
        print(f"Herstelnummer: {backup}. Bewaar dit nummer. Herstart Home Assistant Core om de wijziging te laden.")


if __name__ == "__main__":
    main()
