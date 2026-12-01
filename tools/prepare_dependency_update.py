"""Prepare a VitaPower release in a disposable maintenance checkout."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from sync_driver_upstream import sync
from prepare_upstream_release import detect_changes
from upstream_releases import REPOSITORIES, commit_sha, version


ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def validate_transition(previous, candidate, changes):
    """Only accept complete release transitions between known repositories."""
    if previous.keys() != REPOSITORIES.keys() or candidate.keys() != REPOSITORIES.keys():
        raise ValueError("De bronnen komen niet overeen met de gevolgde projecten.")
    detect_changes(previous, candidate, changes)
    for key, repository in REPOSITORIES.items():
        for record in (previous[key], candidate[key]):
            if record["repository"] != repository:
                raise ValueError(f"Onverwachte bron voor {key}.")
            commit_sha(record["sha"])
            version(record["tag"])
        if previous[key] != candidate[key] and version(candidate[key]["tag"]) <= version(previous[key]["tag"]):
            raise ValueError(f"Uitgave van {key} heeft geen hoger versienummer.")
    return {change["component"] for change in changes}


def checkout_driver(directory, sha):
    """Fetch a verified commit into an empty directory without running vendor code."""
    subprocess.run(["git", "init", "--quiet", str(directory)], check=True)
    git = ["git", "-c", "core.autocrlf=false", "-C", str(directory)]
    url = "https://github.com/" + REPOSITORIES["driver"] + ".git"
    subprocess.run([*git, "fetch", "--quiet", "--no-tags", "--depth=1", url, sha], check=True)
    subprocess.run([*git, "checkout", "--quiet", "--detach", "FETCH_HEAD"], check=True)
    actual = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    if actual != sha:
        raise ValueError("De opgehaalde driver heeft een andere commit.")


def prepare(candidate_path, changes_path):
    previous = read(ROOT / "tools/upstream.json")
    candidate = read(candidate_path)
    changed = validate_transition(previous, candidate, read(changes_path))
    if not changed:
        print("Alle gevolgde uitgaven zijn al verwerkt.")
        return
    with tempfile.TemporaryDirectory() as temp:
        cmd = [sys.executable, str(ROOT / "tools/prepare_upstream_release.py"),
               "--candidate", str(candidate_path), "--changes", str(changes_path)]
        if "driver" in changed:
            old_src, new_src = Path(temp) / "old", Path(temp) / "new"
            old, new = previous["driver"], candidate["driver"]
            checkout_driver(old_src, old["sha"])
            checkout_driver(new_src, new["sha"])
            sync(ROOT, old_src, new_src, old["sha"], new["sha"], new["tag"].removeprefix("v"))
            cmd.extend(["--upstream-driver", str(new_src)])
        subprocess.run(cmd, cwd=ROOT, check=True)
    if read(ROOT / "tools/upstream.json") != candidate:
        raise ValueError("De gebouwde uitgave bevat een andere bronversie.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--changes", type=Path, required=True)
    args = parser.parse_args()
    try:
        prepare(args.candidate.resolve(), args.changes.resolve())
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Voorbereiding van de uitgave gestopt. {error}\n")
