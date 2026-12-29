"""Controleer de vastgelegde bronversies in de vereiste pakketcontrole."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import yaml

from upstream_releases import REPOSITORIES, commit_sha, version


ROOT = Path(__file__).resolve().parents[1]
LOCK = "tools/upstream.json"
DRIVER_DIR = Path("driver", "alphaess_modbus_vitapower")


def git(*args, cwd=ROOT):
    return subprocess.check_output(["git", *args], cwd=cwd)


def upstream_checkout(root, component, entry):
    """Check out only a validated release tag and verify its immutable commit."""
    if entry["repository"] != REPOSITORIES[component]:
        raise ValueError(f"Onverwachte bron voor {component}")
    version(entry["tag"])
    sha = commit_sha(entry["sha"])
    root.mkdir()
    git("init", "-q", cwd=root)
    git("fetch", "-q", "--no-tags", "--depth=1",
        "https://github.com/" + REPOSITORIES[component] + ".git",
        "refs/tags/" + entry["tag"], cwd=root)
    measured = git("rev-parse", "FETCH_HEAD^{commit}", cwd=root).decode().strip()
    if measured != sha:
        raise ValueError(f"De publicatietag van {component} wijst naar {measured} terwijl {sha} is vastgelegd.")
    git("checkout", "-q", "--detach", sha, cwd=root)
    return root


def tree_contents(path):
    result = {}
    for item in path.rglob("*"):
        if item.is_symlink():
            raise ValueError(f"Symbolische koppeling in de driver: {item}")
        if item.is_file():
            result[item.relative_to(path).as_posix()] = item.read_bytes()
    return result


def verify_driver(temp, base, previous, current):
    new_source = upstream_checkout(temp / "driver-nieuw", "driver", current)
    if previous == current:
        old_source = new_source
        project = ROOT
    else:
        old_source = upstream_checkout(temp / "driver-oud", "driver", previous)
        project = temp / "vorig-pakket"
        git("worktree", "add", "--quiet", "--detach", str(project), base)
    try:
        subprocess.run([sys.executable, str(ROOT / "tools/sync_driver_upstream.py"),
                        "--project-root", str(project), "--old-source", str(old_source),
                        "--new-source", str(new_source), "--old-sha", previous["sha"],
                        "--new-sha", current["sha"], "--version", current["tag"].removeprefix("v")],
                       check=True)
        if project != ROOT and tree_contents(project / DRIVER_DIR) != tree_contents(ROOT / DRIVER_DIR):
            raise ValueError("De gepubliceerde driver wijkt af van de herhaalde samenvoeging van de vrijgegeven bronnen.")
        if project == ROOT and git("status", "--porcelain", "--", DRIVER_DIR.as_posix()):
            raise ValueError("De drivercontrole veranderde bestanden bij een ongewijzigde bronversie.")
    finally:
        if project != ROOT:
            git("worktree", "remove", "--force", str(project))


def verify_emhass(temp, lock):
    upstream_checkout(temp / "emhass", "emhass", lock["emhass"])
    app = upstream_checkout(temp / "app", "emhass_app", lock["emhass_app"])
    config = yaml.safe_load((app / "emhass/config.yml").read_text(encoding="utf-8"))
    if config.get("image") != "ghcr.io/davidusb-geek/emhass":
        raise ValueError("De EMHASS-app verwijst naar een andere container. Controleer de nieuwe publicatiemethode.")
    app_version = str(config["version"])
    version(app_version)
    versions = {app_version.removeprefix("v"), lock["emhass"]["tag"].removeprefix("v")}
    for tested in sorted(versions):
        subprocess.run([sys.executable, str(ROOT / "tools/check_emhass_upstream.py"), tested], check=True)


def verify(base):
    if not base or base == "0" * 40:
        base = git("merge-base", "HEAD", "origin/main").decode().strip()
    commit_sha(base)
    lock = json.loads((ROOT / LOCK).read_bytes())
    has_old = bool(git("ls-tree", "--name-only", base, "--", LOCK).strip())
    old = json.loads(git("show", base + ":" + LOCK)) if has_old else lock
    if lock.keys() != REPOSITORIES.keys() or old.keys() != REPOSITORIES.keys():
        raise ValueError("Onvolledige lijst met geteste bronprojecten.")
    paths = {p.decode() for p in git("diff", "--name-only", "-z", base, "HEAD").split(b"\0") if p}
    common = {".github/workflows/controle.yml", ".github/workflows/upstream.yml",
              "tools/upstream_ci.py", "tools/upstream_releases.py", "tools/prepare_dependency_update.py"}
    full = not has_old or bool(paths & common)
    # A planner-only release does not need the optional onsmam repository online.
    driver_changed = (full or old["driver"] != lock["driver"] or "tools/sync_driver_upstream.py" in paths
                      or any(p.startswith("driver/") for p in paths))
    planner_changed = full or LOCK in paths or bool(paths & {
        "tools/check_emhass_upstream.py", "planner/emhass_plan.py", "planner/appliance_forecast.py",
        "planner/plan_shadow.py", "planner/resume_shadow.py", "planner/queue_shadow.py",
    })
    if not (driver_changed or planner_changed):
        print("De geteste bronversies, driver en planner zijn ongewijzigd.")
        return
    with TemporaryDirectory(prefix="vp-upstream-controle-") as directory:
        temp = Path(directory)
        if driver_changed:
            verify_driver(temp, base, old["driver"], lock["driver"])
        if planner_changed:
            verify_emhass(temp, lock)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="")
    verify(parser.parse_args().base)
