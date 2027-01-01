"""Bouw een volgende VitaPower-bèta uit de geteste upstreamkandidaten in deze checkout."""
import argparse
from datetime import date, datetime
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
from zoneinfo import ZoneInfo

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


CALENDAR_START = date(2027, 1, 1)


def release_date():
    # GitHub Actions runs in UTC. Switch months at Dutch midnight.
    return datetime.now(ZoneInfo("Europe/Amsterdam")).date()


def parts(version):
    match = re.fullmatch(r"(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:b([1-9][0-9]*))?", version)
    if not match:
        raise ValueError(f"Onbekend VitaPower-versienummer: {version}")
    first, second, patch, beta = (int(value or 0) for value in match.groups())
    if first >= 1000 and (first < CALENDAR_START.year or not 1 <= second <= 12):
        raise ValueError(f"Ongeldige kalendermaand voor VitaPower {version}.")
    return first, second, patch, beta


def validate_publication(version, today):
    """Reject a premature, expired or malformed version before gh release create."""
    first, second, _, _ = parts(version)
    # Close the December preview series on the switchover date only.
    # next_beta() still selects YYYY.M.0b1 for any pre-calendar input.
    if today == CALENDAR_START and version == "0.7.0b10":
        return
    if today < CALENDAR_START:
        if first >= 1000:
            raise ValueError("VitaPower gebruikt pas vanaf 1 januari 2027 kalendernummers.")
    elif (first, second) != (today.year, today.month):
        raise ValueError(f"Gebruik deze maand een VitaPower-versie met {today.year}.{today.month}.")


def next_beta(version, today):
    first, second, patch, beta = parts(version)
    if today >= CALENDAR_START and (first, second) < (today.year, today.month):
        return f"{today.year}.{today.month}.0b1"
    validate_publication(version, today)
    return f"{first}.{second}.{patch}b{beta + 1}" if beta else f"{first}.{second}.{patch + 1}b1"


def installed_hashes(archive, version):
    """Hash exact deployed paths from the previous published installation archive."""
    with ZipFile(archive) as old:
        marker = "vitapower-pakket.json" if "vitapower-pakket.json" in old.namelist() else MANIFEST.as_posix()
        if json.loads(old.read(marker))["version"] != version:
            raise ValueError("Het vorige installatiearchief en het integratiemanifest hebben verschillende versies.")
        return {name: hashlib.sha256(old.read(name)).hexdigest() for name in sorted(old.namelist())
                if not name.endswith("/")}


def detect_changes(baseline, candidate, changes):
    if candidate.keys() != baseline.keys():
        raise ValueError("Andere set upstreambronnen.")
    if baseline["driver"] != candidate["driver"]:
        raise ValueError("Wijzigingen van onsmam vereisen afzonderlijke beoordeling voor VitaPower NL.")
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
    def package_line(tag):
        line = f"De huidige pakketversie is **{tag}**."
        if parts(tag)[3]:
            line += f" [Bèta voor handmatige installatie](docs/releases/{tag}.md)"
        return line

    # Keep the stable announcement, the permanent introduction and badges.
    update_text(root / "README.md", [(package_line(previous), package_line(version))])
    for row in changes:
        key = row["component"]
        old, new = (row[k].removeprefix("v") for k in ("old_tag", "new_tag"))
        if key == "emhass":
            update_text(root / "docs/planner.md", [(f"**EMHASS {old}**", f"**EMHASS {new}**")])
            update_text(root / "docs/vereisten.md", [(f"API is die van **{old}**", f"API is die van **{new}**")])


def release_tag(version):
    """The HACS migration introduced v-prefixed Git tags, not prefixed filenames."""
    return f"v{version}" if parts(version)[:3] >= (0, 6, 24) else version


def release_notes(version, changes):
    tag = release_tag(version)
    docs = f"{REPO}/blob/{tag}/docs"
    paragraphs = [f"## VitaPower {version}", ""]
    if parts(version)[3] and tag.startswith("v"):
        paragraphs += ["**Bètaversie.** Lees eerst de versienotities en kies deze testversie bewust in HACS.", ""]
    elif parts(version)[3]:
        paragraphs += [
            "**Bètaversie.** Gebruik eerst de stabiele 0.6.15 of hoger. "
            "Kies of je bèta’s wilt zien en bevestig elke testversie afzonderlijk. "
            "Oudere installaties met automatische bèta-updates kunnen deze uitgave zelfstandig ophalen.", ""]
    paragraphs += ["### Wat verandert er voor gebruikers?", ""]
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
                   f"[Volledige update-instructies]({docs}/bijwerken.md).", ""]
    if tag.startswith("v"):
        paragraphs += [f"Werk de integratie en de [ingebouwde driver]({docs}/driver.md) samen bij via HACS. "
                       "Gebruik je de losse planner- of dashboardbestanden? Vergelijk die met "
                       "**Home-Assistant-installatie.zip** van dezelfde versie voordat je wijzigingen overneemt.", ""]
    else:
        paragraphs += ["Werk de installatiehulp en de pakketbestanden bij. Volg bij een driverupdate ook de "
                       f"afzonderlijke [driverprocedure]({docs}/driver.md).", ""]
    return with_migration_notice("\n".join(paragraphs), version)


def with_migration_notice(content, version):
    """Use the same temporary upgrade warning on GitHub and in HACS."""
    if parts(version)[:3] < (0, 6, 26):
        return content

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    start, end = "<!-- vp-migration:start -->", "<!-- vp-migration:end -->"
    if start not in readme and end not in readme:
        return content  # Remove the entire marked block when the transition is over.
    if readme.count(start) != 1 or readme.count(end) != 1 or readme.index(start) > readme.index(end):
        raise ValueError("Controleer de markeringen van de overstapmelding in README.md.")
    notice = readme.split(start, 1)[1].split(end, 1)[0].strip()
    if not notice.startswith("> [!WARNING]\n") or "](docs/bijwerken.md)" not in notice:
        raise ValueError("De overstapmelding mist de waarschuwing of de link naar het stappenplan.")
    link = f"]({REPO}/blob/{release_tag(version)}/docs/bijwerken.md)"
    notice = notice.replace("](docs/bijwerken.md)", link)
    if notice in content:
        return content

    # Leave the release title and any beta warning first, even in long release notes.
    title, _, rest = content.partition("\n")
    if not title.startswith("#"):
        return f"{notice}\n\n{content}"
    rest = rest.lstrip("\n")
    if rest.startswith("**Bètaversie.**"):
        beta, _, rest = rest.partition("\n\n")
        title += f"\n\n{beta}"
    return f"{title}\n\n{notice}\n\n{rest}"


def github_notes(path):
    """Keep the release body readable for large upgrades and link its complete versioned source."""
    content = with_migration_notice(path.read_text(encoding="utf-8"), path.stem)
    if len(content.encode()) <= 100_000:
        return content
    short = re.sub(r"(?ms)^<details>\n<summary>Overige \d+ wijzigingen</summary>.*?^</details>$", "", content)
    if len(short.encode()) > 95_000:
        short = short.encode()[:94_000].decode("utf-8", "ignore").rsplit("\n", 1)[0]
    version = path.stem
    url = f"{REPO}/blob/{release_tag(version)}/docs/releases/{version}.md"
    return short.rstrip() + f"\n\n[Alle wijzigingen in deze uitgave]({url})\n"


def prepare(root, changes, candidate=None, upstream_driver=None):
    if upstream_driver is not None:
        raise ValueError("onsmam is alleen een referentie voor afzonderlijke beoordeling.")
    lock = root / "tools/upstream.json"
    if candidate is not None:
        detect_changes(read_json(lock), candidate, changes)
        if not changes:
            raise ValueError("Er zijn geen nieuwe upstreamversies.")
    elif changes:
        raise ValueError("De vastgezette kandidaatrevisies ontbreken.")
    manifest = read_json(root / MANIFEST)
    previous = manifest["version"]
    version = next_beta(previous, release_date())
    notes = root / "docs/releases" / (version + ".md")
    if notes.exists():
        raise ValueError(f"Versienotities voor {version} bestaan al.")
    hashes = installed_hashes(root / INSTALLER, previous)
    prior = root / "tools" / f"distributie-{previous}.json"
    if prior.exists() and read_json(prior) != hashes:
        raise ValueError("De bestaande distributiecontrole wijkt af van het vorige installatiearchief.")
    save_json(prior, hashes)
    update_docs(root, previous, version, changes)
    manifest["version"] = version
    save_json(root / MANIFEST, manifest)
    flow = root / MANIFEST.parent / "config_flow.py"
    if flow.exists():
        update_text(flow, [(f"/releases/download/v{previous}/Home-Assistant-installatie.zip",
                            f"/releases/download/v{version}/Home-Assistant-installatie.zip")])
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
        validate_publication(options.github_notes.stem, release_date())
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
