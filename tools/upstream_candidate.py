"""Verpak een bronupdate en plaats uitsluitend het geteste bestandsbereik op een werkbranch."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess


LOCK = "tools/upstream.json"
MANIFEST = "custom_components/vitapower_setup/manifest.json"
VERSION = r"[0-9]+\.[0-9]+\.[0-9]+(?:b[0-9]+)?"
FIXED = {
    LOCK, MANIFEST, "README.md", "Home-Assistant-installatie.zip",
    "custom_components/vitapower_setup/bundle.zip", "handleiding/index.html",
    "docs/vereisten.md", "docs/planner.md",
}


def allowed(path):
    if path in FIXED or re.fullmatch(r"docs/releases/" + VERSION + r"\.md", path):
        return True
    return bool(re.fullmatch(r"tools/distributie-" + VERSION + r"\.json", path))


def git(*args, **kwargs):
    return subprocess.check_output(["git", *args], **kwargs)


def validate_index():
    changes = git("diff", "--cached", "--no-renames", "--raw", "-z").split(b"\0")
    changed = set()
    for meta, raw_path in zip(changes[0:-1:2], changes[1::2], strict=True):
        old, new, _, _, status = meta.lstrip(b":").split()
        path = raw_path.decode()
        if not allowed(path) or status not in {b"A", b"M"}:
            raise ValueError(f"Onverwachte wijziging in het automatische voorstel: {path!r}")
        if not {old, new} <= {b"000000", b"100644", b"100755"}:
            raise ValueError(f"Onverwacht bestandstype: {path!r}")
        changed.add(path)
    if LOCK not in changed or MANIFEST not in changed:
        raise ValueError("De kandidaat moet bronversies en een nieuwe pakketversie vastleggen.")
    before = json.loads(git("show", "HEAD:" + LOCK))
    after = json.loads(git("show", ":" + LOCK))
    updates = {key for key in before if before[key] != after.get(key)}
    if before.keys() != after.keys() or not updates or not updates <= {"emhass", "emhass_app"}:
        raise ValueError("Een automatisch voorstel mag alleen EMHASS-bronnen bijwerken.")
    package = json.loads(git("show", ":" + MANIFEST))["version"]
    if not re.fullmatch(VERSION, package) or f"docs/releases/{package}.md" not in changed:
        raise ValueError("De nieuwe pakketversie moet eigen versienotities hebben.")
    return package


def prepare(artifact):
    git("add", "--all")
    package = validate_index()
    artifact.mkdir(exist_ok=True)
    patch = git("diff", "--cached", "--no-renames", "--no-ext-diff", "--binary", "--full-index")
    (artifact / "candidate.patch").write_bytes(patch)
    print(f"Voorstel voor {package} bevat {len(patch)} bytes aan wijzigingen.")


def remote_ref(name):
    line = git("ls-remote", "--refs", "origin", name).decode().strip()
    return line.split()[0] if line else None


def fetch_branch(ref):
    git("fetch", "-q", "--no-tags", "origin", ref)
    return git("rev-parse", "FETCH_HEAD").decode().strip()


def create_branch(ref, commit):
    # The empty expected value is a create-only condition; existing branches
    # cannot be replaced or fast-forwarded, even if another writer won the race.
    return subprocess.run(["git", "push", "--force-with-lease=" + ref + ":", "origin", f"{commit}:{ref}"])


def matches_branch(ref, base, tree, package):
    if not remote_ref(ref):
        return False
    tip = fetch_branch(ref)
    chain = git("rev-list", "--first-parent", "--reverse", base + ".." + tip).decode().splitlines()
    notes = f"docs/releases/{package}.md"
    previous = base
    for index, sha in enumerate(chain):
        if git("show", "-s", "--format=%P", sha).decode().strip() != previous:
            break
        if index == 0:
            if git("rev-parse", sha + "^{tree}").decode().strip() != tree:
                break
        else:
            changed = git("diff", "--no-renames", "--name-only", "-z", previous, sha).split(b"\0")
            if changed != [notes.encode(), b""] or not git("ls-tree", sha, "--", notes).startswith(b"100644 blob "):
                break
        previous = sha
    if not chain or previous != tip:
        raise ValueError(f"De bestaande werkbranch {ref} bevat andere wijzigingen dan de kandidaat en zijn versienotities.")
    return True


def publish(artifact):
    base = git("rev-parse", "HEAD").decode().strip()
    if remote_ref("refs/heads/main") != base:
        print("Een nieuwere main is beschikbaar. De volgende controle gebruikt die als basis.")
        return
    if git("status", "--porcelain", "--untracked-files=no").strip():
        raise ValueError("Publiceren vereist een schone checkout.")
    # Index only: files from the artifact are never checked out or run in the write job.
    git("apply", "--cached", "--binary", "--whitespace=nowarn", str(artifact / "candidate.patch"))
    package = validate_index()
    lock = json.loads(git("show", ":" + LOCK))
    # A pending proposal may get a new calendar version next month without
    # changes to the base commit or dependency pins. Keep both branches intact.
    digest = hashlib.sha256(base.encode() + b"\n" + package.encode() + b"\n"
                            + json.dumps(lock, sort_keys=True).encode()).hexdigest()
    branch = "onderhoud/upstream-" + digest
    ref = "refs/heads/" + branch
    tree = git("write-tree").decode().strip()

    if not matches_branch(ref, base, tree, package):
        commit = git("-c", "user.name=github-actions[bot]", "-c",
                     "user.email=41898282+github-actions[bot]@users.noreply.github.com",
                     "commit-tree", tree, "-p", base, "-m",
                     f"Bereid VitaPower {package} voor met bijgewerkte afhankelijkheden").decode().strip()
        push = create_branch(ref, commit)
        if push.returncode and not matches_branch(ref, base, tree, package):
            push.check_returncode()
    print(f"VitaPower {package} staat klaar op {branch}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "publish"))
    parser.add_argument("artifact", type=Path)
    args = parser.parse_args()
    (prepare if args.action == "prepare" else publish)(args.artifact)
