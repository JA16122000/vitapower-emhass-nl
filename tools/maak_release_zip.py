"""Maak de Marktplaats-bijlage uit de geteste installatiehulp."""
import argparse
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile, ZipInfo

from installeren import COMPONENT, ROOT, files
from maak_marktplaatspakket import build as bundle

ASSET = "vitapower_setup.zip"


def build(root=ROOT):
    root = Path(root).resolve(strict=True)
    config = json.loads((root / "hacs.json").read_bytes())
    if config.get("zip_release") is not True or config.get("filename") != ASSET:
        raise ValueError("De bestandsnaam in hacs.json hoort bij de Marktplaats-ZIP.")
    entries = {}
    for path, target in files(root, tibber=True, nordpool=True):
        if not target.is_relative_to(COMPONENT):
            continue
        name = target.relative_to(COMPONENT)
        if (".." in name.parts or path != root / target or path.resolve(strict=True) != path
                or not path.is_file() or name.as_posix() in entries):
            raise ValueError(f"Ongeldig installatiebestand {name}")
        entries[name.as_posix()] = path.read_bytes()
    if json.loads(entries["manifest.json"])["domain"] != COMPONENT.name:
        raise ValueError("Onjuist domein in de installatiehulp.")
    if entries["bundle.zip"] != bundle(root):
        raise ValueError("De bundel wijkt af van de geteste bronnen.")
    # Ongecomprimeerd zodat de controlesom ook bij een andere zlib-versie gelijk blijft.
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        for name, content in sorted(entries.items()):
            info = ZipInfo(name, (2026, 12, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, content)
    return data.getvalue()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    content = build()
    with (args.destination / ASSET).open("xb") as output:
        output.write(content)
