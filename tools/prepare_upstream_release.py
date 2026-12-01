"""Bouw een volgende VitaPower-bèta uit de geteste upstreamkandidaten in deze checkout."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = Path("custom_components/vitapower_setup/manifest.json")
INSTALLER = "Home-Assistant-installatie.zip"
CATALOGUE = "driver/vingerafdrukken.json"
DOMAIN = "alphaess_modbus_vitapower"
REPO = "https://github.com/JA16122000/vitapower-emhass-nl"
NAMES = {"driver": "VitaPower Modbus-driver van onsmam", "emhass": "EMHASS-rekenkern",
         "emhass_app": "EMHASS-app voor Home Assistant OS"}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def next_beta(version):
    match = re.fullmatch(r"(\d+\.\d+\.)(\d+)(?:b([1-9]\d*))?", version)
    if not match:
        raise ValueError(f"Onbekend VitaPower-versienummer: {version}")
    prefix, patch, beta = match.groups()
    return f"{prefix}{patch}b{int(beta) + 1}" if beta else f"{prefix}{int(patch) + 1}b1"


def installed_hashes(archive, version):
    """Hash exact deployed paths from the previous published installation archive."""
    with ZipFile(archive) as old:
        if json.loads(old.read(MANIFEST.as_posix()))["version"] != version:
            raise ValueError("Het vorige installatiearchief en het integratiemanifest hebben verschillende versies.")
        return {name: hashlib.sha256(old.read(name)).hexdigest() for name in sorted(old.namelist())
                if not name.endswith("/")}


def detect_changes(baseline, candidate, changes):
    if candidate.keys() != baseline.keys():
        raise ValueError("Andere set upstreambronnen.")
    changed = {key for key in baseline if baseline[key] != candidate[key]}
    if not isinstance(changes, list) or len(changes) != len(changed) or {x["component"] for x in changes} != changed:
        raise ValueError("De kandidaten en de changelog komen niet overeen.")
    for row in changes:
        key = row["component"]
        for prefix, record in (("old", baseline[key]), ("new", candidate[key])):
            if (row[prefix + "_tag"], row[prefix + "_sha"]) != (record["tag"], record["sha"]):
                raise ValueError("De releasegegevens wijken af van de vastgezette revisies.")


def update_driver_catalogue(root, stock_root, old, new):
    """Keep whole known trees, so an added, changed or missing file still causes a conflict."""
    manager = runpy.run_path(str(root / "driver/beheer.py"))
    catalogue = root / CATALOGUE
    history = manager["known_versions"](read_json(catalogue))
    label = f"{new['tag'].removeprefix('v')} met opstartbeveiliging 1"
    stock_label = f"{new['tag'].removeprefix('v')} standaard"
    if label in history or stock_label in history:
        raise ValueError("Deze driverversie staat al in de herstelcatalogus.")
    if f"{old['tag'].removeprefix('v')} met opstartbeveiliging 1" not in history:
        raise ValueError("De huidige beveiligde driver ontbreekt in de herstelcatalogus.")
    source = stock_root / "custom_components" / DOMAIN
    guarded = root / "driver" / DOMAIN
    for path in (source, guarded):
        manifest = read_json(path / "manifest.json")
        if manifest["domain"] != DOMAIN or manifest["version"] != new["tag"].removeprefix("v"):
            raise ValueError("De driverversie komt niet overeen met de manifesten van de kandidaat.")
    history[stock_label] = manager["contents"](source)
    save_json(catalogue, {"guarded": manager["contents"](guarded), "current_guarded": label, "known": history})


def update_text(path, replacements):
    before = path.read_text(encoding="utf-8")
    after = before
    for old, new in replacements:
        if old not in after:
            raise ValueError(f"Verwachte tekst ontbreekt in {path.name}: {old}")
        after = after.replace(old, new)
    if before != after:
        path.write_text(after, encoding="utf-8", newline="\n")


def update_docs(root, previous, version, changes):
    update_text(root / "README.md", [(f"**{previous}**", f"**{version}**")])
    for row in changes:
        key = row["component"]
        old, new = (row[k].removeprefix("v") for k in ("old_tag", "new_tag"))
        if key == "emhass":
            update_text(root / "docs/planner.md", [(f"**EMHASS {old}**", f"**EMHASS {new}**")])
            update_text(root / "docs/vereisten.md", [(f"API is die van **{old}**", f"API is die van **{new}**")])
        if key == "driver":
            update_text(root / "docs/driver.md", [
                (f"**onsmam {old}**", f"**onsmam {new}**"),
                (f"versienummer `{old}`", f"versienummer `{new}`"),
                (f"bronversie {old}]", f"bronversie {new}]"), ("/tree/" + row["old_sha"], "/tree/" + row["new_sha"])])
            update_text(root / "docs/compatibiliteit.md", [
                (f"**onsmam/HA-Alphaess-vitapower {old}**", f"**onsmam/HA-Alphaess-vitapower {new}**"),
                (f"entiteiten, versie {old}]", f"entiteiten, versie {new}]"),
                ("/blob/" + row["old_tag"] + "/", "/blob/" + row["new_tag"] + "/")])
            update_text(root / "docs/vereisten.md", [(f"basis van onsmam {old}", f"basis van onsmam {new}")])
            update_text(root / "docs/dashboard.md", [(f"driver op basis van {old}", f"driver op basis van {new}")])


def release_notes(version, changes):
    paragraphs = [f"## VitaPower {version}", "", "### Wat verandert er voor gebruikers?", ""]
    if not changes:
        paragraphs += [
            "GitHub controleert de releases van de onsmam-driver, EMHASS en de EMHASS-app. "
            "Nieuwe versies worden met de VitaPower-beveiligingen en een lokale proefberekening gecontroleerd. "
            "Bij een conflict of mislukte test blijft de laatst gepubliceerde versie beschikbaar.", "",
            "Deze onderhoudsupdate voegt herkenning van eerdere volledige driverinstallaties toe voor volgende upgrades. "
            "Je bestaande instellingen en de ingestelde vermogensgrenzen blijven van toepassing.", ""]
    for row in changes:
        key = row["component"]
        paragraphs += [f"### {NAMES[key]} van {row['old_tag']} naar {row['new_tag']}", ""]
        if key == "driver":
            paragraphs.append("De gewijzigde lokale driver zit in deze uitgave. De opstartbeveiliging, "
                              "controle op vrijgave en tijdslimiet voor accucommando’s zijn meegenomen.")
        else:
            paragraphs.append("De VitaPower-planner is met de nieuwe combinatie gecontroleerd. "
                              "EMHASS blijft een aparte dienst. De Home Assistant-app heeft een eigen update.")
        paragraphs.append("")
        # The discovery step provides safe plain-text commit subjects. Refer to the complete
        # upstream range even when intermediate releases or an unusually long changelog exist.
        subjects = row["summary"]
        if not isinstance(subjects, list) or not all(isinstance(s, str) for s in subjects):
            raise ValueError("Ongeldige wijzigingssamenvatting.")
        for subject in subjects[:8]:
            paragraphs.append(f"- {subject}")
        if len(subjects) > 8:
            paragraphs += ["", "<details>", f"<summary>Overige {len(subjects) - 8} wijzigingen</summary>", ""]
            paragraphs.extend(f"- {subject}" for subject in subjects[8:])
            paragraphs += ["", "</details>"]
        paragraphs += ["", f"[Release bij de maker]({row['url']}) · "
                       f"[Alle wijzigingen sinds {row['old_tag']}]({row['compare_url']})", ""]
    paragraphs += ["### Bijwerken", "", "Geef de accu vrij vóór het bijwerken van een actieve regeling. "
                   "Werk de installatiehulp en de pakketbestanden bij. Volg bij een driverupdate ook de afzonderlijke "
                   f"[driverprocedure]({REPO}/blob/{version}/docs/driver.md). "
                   f"[Volledige update-instructies]({REPO}/blob/{version}/docs/bijwerken.md).", ""]
    return "\n".join(paragraphs)


def github_notes(path):
    """Keep the release body readable for large upgrades and link its complete versioned source."""
    content = path.read_text(encoding="utf-8")
    if len(content.encode()) <= 100_000:
        return content
    short = re.sub(r"(?ms)^<details>\n<summary>Overige \d+ wijzigingen</summary>.*?^</details>$", "", content)
    if len(short.encode()) > 95_000:
        short = short.encode()[:94_000].decode("utf-8", "ignore").rsplit("\n", 1)[0]
    version = path.stem
    return short.rstrip() + f"\n\n[Alle wijzigingen in deze uitgave]({REPO}/blob/{version}/docs/releases/{version}.md)\n"


def prepare(root, changes, candidate=None, upstream_driver=None):
    manifest = read_json(root / MANIFEST)
    previous = manifest["version"]
    version = next_beta(previous)
    notes = root / "docs/releases" / (version + ".md")
    if notes.exists():
        raise ValueError(f"Versienotities voor {version} bestaan al.")
    hashes = installed_hashes(root / INSTALLER, previous)
    prior = root / "tools" / f"distributie-{previous}.json"
    if prior.exists() and read_json(prior) != hashes:
        raise ValueError("De bestaande distributiecontrole wijkt af van het vorige installatiearchief.")
    lock = root / "tools/upstream.json"
    if candidate is not None:
        baseline = read_json(lock)
        detect_changes(baseline, candidate, changes)
        if not changes:
            raise ValueError("Er zijn geen nieuwe upstreamversies.")
        for row in changes:
            if row["component"] == "driver":
                if upstream_driver is None:
                    raise ValueError("De bronmap van de nieuwe onsmam-driver ontbreekt.")
                update_driver_catalogue(root, upstream_driver, baseline["driver"], candidate["driver"])
    elif changes:
        raise ValueError("De vastgezette kandidaatrevisies ontbreken.")
    save_json(prior, hashes)
    update_docs(root, previous, version, changes)
    manifest["version"] = version
    save_json(root / MANIFEST, manifest)
    notes.write_text(release_notes(version, changes), encoding="utf-8", newline="\n")
    if candidate is not None:
        save_json(lock, candidate)
    for tool in ("maak_handleiding.py", "maak_marktplaatspakket.py"):
        subprocess.run([sys.executable, str(root / "tools" / tool)], check=True, cwd=root)
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run([sys.executable, str(root / "tools/maak_uitgave.py"), tmp], check=True, cwd=root)
        shutil.copyfile(Path(tmp) / INSTALLER, root / INSTALLER)
    return version


def main():
    args = argparse.ArgumentParser(description=__doc__)
    mode = args.add_mutually_exclusive_group(required=True)
    mode.add_argument("--bootstrap", action="store_true", help="Eenmalige onderhoudsbèta met versie-opvolging")
    mode.add_argument("--candidate", type=Path)
    mode.add_argument("--github-notes", type=Path)
    args.add_argument("--output", type=Path)
    args.add_argument("--changes", type=Path)
    args.add_argument("--upstream-driver", type=Path)
    options = args.parse_args()
    if options.github_notes:
        if options.changes or options.upstream_driver or not options.output:
            args.error("Gebruik --github-notes met uitsluitend --output.")
        options.output.write_text(github_notes(options.github_notes), encoding="utf-8", newline="\n")
        return
    if options.output:
        args.error("--output hoort bij --github-notes.")
    if bool(options.candidate) != bool(options.changes) or (options.bootstrap and options.upstream_driver):
        args.error("Gebruik --candidate en --changes samen, of alleen --bootstrap.")
    if options.bootstrap and read_json(ROOT / MANIFEST)["version"] != "0.5.0b1":
        args.error("De eenmalige startuitgave verwacht versie 0.5.0b1.")
    print(prepare(ROOT, read_json(options.changes) if options.changes else [],
                  read_json(options.candidate) if options.candidate else None, options.upstream_driver))


if __name__ == "__main__":
    main()
