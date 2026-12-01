"""Bouw en controleer de zelfstandige payload voor de Home Assistant Marktplaats."""
import argparse
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from installeren import COMPONENT, ROOT, files, prior_hashes


TARGET = COMPONENT / "bundle.zip"


def build(root=ROOT):
    root = Path(root).resolve(strict=True)
    copies = files(root, tibber=True, nordpool=True)
    public = {target.as_posix(): source for source, target in copies if not target.is_relative_to(COMPONENT)}
    public["vitapower-monitor.yaml"] = root / "dashboard/vitapower-monitor.yaml"
    members = {"payload/" + name: path for name, path in public.items()}
    members["internal/installeren.py"] = root / "tools/installeren.py"
    previous = {k: sorted(v) for k, v in prior_hashes(root).items() if k in public}
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        for name in sorted([*members, "internal/previous.json"]):
            if name == "internal/previous.json":
                content = (json.dumps(previous, sort_keys=True, indent=2) + "\n").encode()
            else:
                path = members[name]
                if path.resolve(strict=True) != path or not path.is_file():
                    raise ValueError(f"Omgeleid of ontbrekend bronbestand: {name}")
                content = path.read_bytes()
            info = ZipInfo(name, date_time=(2026, 12, 1, 0, 0, 0))
            # Published bytes stay identical across Python/zlib versions.
            info.compress_type = ZIP_STORED
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, content)
    return stream.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Controleer de ingecheckte bundel zonder deze te wijzigen")
    args = parser.parse_args()
    content = build()
    path = ROOT / TARGET
    if args.check:
        if not path.is_file() or path.read_bytes() != content:
            parser.exit(1, "De publieke bundel wijkt af. Voer tools/maak_marktplaatspakket.py uit.\n")
    else:
        path.write_bytes(content)


if __name__ == "__main__":
    main()
