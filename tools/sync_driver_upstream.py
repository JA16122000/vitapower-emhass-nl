"""Merge an onsmam release into the bundled VitaPower driver in a disposable checkout."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile


DOMAIN = "alphaess_modbus_vitapower"
UPSTREAM = "https://github.com/onsmam/HA-Alphaess-vitapower"
LICENSE = "LICENTIE-UPSTREAM.txt"
CHANGES = "WIJZIGINGEN.txt"
GUARD_FILES = ("__init__.py", "control.py", "number.py")
GUARD_NOTICE = b"# Modified for VitaPower EMHASS:"


def regular(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Gewoon bestand verwacht: {path}")
    return path.read_bytes()


def tree(directory):
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError(f"Gewone map verwacht: {directory}")
    files = {}
    for path in sorted(directory.rglob("*")):
        if path.is_symlink() or not path.is_dir():
            files[path.relative_to(directory).as_posix()] = regular(path)
    return files


def upstream_tree(root, sha):
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError(f"Ongeldige commit: {sha}")
    if (root / ".git").exists():
        head = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
        if head != sha:
            raise ValueError(f"Uitgecheckte commit {head} wijkt af van {sha}")
    if (root / "custom_components").is_symlink() or (root / "library").is_symlink():
        raise ValueError("Onverwachte symbolische koppeling in de upstream-bron")
    files = tree(root / "custom_components" / DOMAIN)
    license_text = regular(root / "LICENSE")
    if regular(root / "library" / "LICENSE") != license_text:
        raise ValueError("De licenties van de driver en Modbus-bibliotheek verschillen; controleer beide.")
    if f"vendor/{DOMAIN}/__init__.py" not in files:
        raise ValueError("De indeling van de meegeleverde Modbus-bibliotheek is gewijzigd.")
    if any(k in files for k in (CHANGES, LICENSE)):
        raise ValueError("Een upstream-bestand heeft dezelfde naam als een projectvermelding.")
    files[LICENSE] = license_text
    for source, origin in ((root, "UPSTREAM"), (root / "library", "MODBUS")):
        for path in sorted(source.iterdir()):
            if path.name.upper() in {"NOTICE", "NOTICE.TXT", "NOTICE.MD"}:
                key = f"NOTICE-{origin}-{path.name}"
                if key in files:
                    raise ValueError(f"Dubbele naam voor licentievermelding: {key}")
                files[key] = regular(path)
    return files


def merge_bytes(name, previous, local, incoming, scratch):
    if local == previous or local == incoming:
        return incoming
    if incoming == previous:
        return local
    if any(data is None or b"\0" in data for data in (previous, local, incoming)):
        raise ValueError(f"Handmatige samenvoeging nodig voor {name} (toevoeging, verwijdering of binair bestand).")
    paths = [scratch / part for part in ("local", "previous", "incoming")]
    for path, data in zip(paths, (local, previous, incoming)):
        path.write_bytes(data)
    result = subprocess.run(["git", "merge-file", "-p", *paths], capture_output=True)
    if result.returncode:
        raise ValueError(f"Handmatige samenvoeging nodig voor {name}.")
    return result.stdout


def version_of(files):
    manifest = json.loads(files["manifest.json"])
    version = manifest["version"]
    if manifest["domain"] != DOMAIN or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){2}", version):
        raise ValueError("Onbekend domein of versienummer in het drivermanifest.")
    return version


def provenance(notes, old_version, new_version, old_sha, new_sha):
    old_url = f"Vaste versie: {UPSTREAM}/tree/{old_sha}"
    heading = f"AlphaESS VitaPower (Modbus) {old_version} met lokale opstartbeveiliging"
    description = f"Lokale wijzigingen ten opzichte van de oorspronkelijke {old_version}:"
    text = notes.decode("utf-8")
    for old, new in (
        (old_url, f"Vaste versie: {UPSTREAM}/tree/{new_sha}"),
        (heading, heading.replace(old_version, new_version)),
        (description, description.replace(old_version, new_version)),
    ):
        if text.count(old) != 1:
            raise ValueError(f"Bronvermelding in {CHANGES} wijkt af: {old}")
        text = text.replace(old, new)
    return text.encode("utf-8")


def sync(project, old_source, new_source, old_sha, new_sha, version):
    if (project / "driver").is_symlink():
        raise ValueError("Onverwachte symbolische koppeling in de projectmap driver.")
    destination = project / "driver" / DOMAIN
    local = tree(destination)
    old = upstream_tree(old_source, old_sha)
    new = upstream_tree(new_source, new_sha)
    old_version = version_of(old)
    if version_of(local) != old_version or version_of(new) != version:
        raise ValueError("De oorspronkelijke of nieuwe driverrelease wijkt af van het bijbehorende manifest.")
    if old[LICENSE] != new[LICENSE] or local.get(LICENSE) != old[LICENSE]:
        raise ValueError("De driverlicentie is gewijzigd; controleer de distributievoorwaarden.")
    notes = provenance(local[CHANGES], old_version, version, old_sha, new_sha)

    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        scratch = Path(tmp)
        merged = {}
        for name in sorted(old.keys() | new.keys() | local.keys()):
            content = merge_bytes(name, old.get(name), local.get(name), new.get(name), scratch)
            if content is not None:
                merged[name] = content
        merged[CHANGES] = notes
        for name in GUARD_FILES:
            if not merged.get(name, b"").startswith(GUARD_NOTICE):
                raise ValueError(f"Controleer de opstartbeveiliging en wijzigingsmelding in {name}.")
        if merged == local:
            return
        staged = scratch / "driver"
        for name, content in merged.items():
            path = staged / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(content)
        original = scratch / "original"
        destination.rename(original)
        try:
            staged.rename(destination)
        except OSError:
            original.rename(destination)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--old-source", type=Path, required=True)
    parser.add_argument("--new-source", type=Path, required=True)
    parser.add_argument("--old-sha", required=True)
    parser.add_argument("--new-sha", required=True)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    try:
        sync(args.project_root, args.old_source, args.new_source, args.old_sha, args.new_sha, args.version)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Driversynchronisatie gestopt: {exc}\n")


if __name__ == "__main__":
    main()
