"""Discover stable releases and summarize the immutable commit ranges between them."""
import argparse
import html
import json
import os
from pathlib import Path
import re
import unicodedata
from urllib.request import Request, urlopen


REPOSITORIES = {
    "driver": "onsmam/HA-Alphaess-vitapower",
    "emhass": "davidusb-geek/emhass",
    "emhass_app": "davidusb-geek/emhass-add-on",
}


def github_json(repository, endpoint):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "vitapower-upstream"}
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = "Bearer " + token
    request = Request(f"https://api.github.com/repos/{repository}/{endpoint}", headers=headers)
    with urlopen(request, timeout=35) as response:
        return json.load(response)


def version(tag):
    if not isinstance(tag, str) or not re.fullmatch(r"v?(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", tag):
        raise ValueError(f"Onbekende stabiele versietag: {tag!r}")
    return tuple(map(int, tag.removeprefix("v").split(".")))


def commit_sha(value):
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{40}", value):
        raise ValueError("GitHub gaf geen volledig commit-ID terug.")
    return value


def tag_commit(fetch, repository, tag):
    version(tag)
    ref = fetch(repository, f"git/ref/tags/{tag}")
    if ref["ref"] != "refs/tags/" + tag:
        raise ValueError(f"GitHub gaf een andere referentie terug voor {repository} {tag}.")
    target = ref["object"]
    seen = set()
    while target["type"] == "tag":
        sha = commit_sha(target["sha"])
        if sha in seen:
            raise ValueError(f"Cirkel in de tagverwijzing van {repository} {tag}.")
        seen.add(sha)
        target = fetch(repository, "git/tags/" + sha)["object"]
    if target["type"] != "commit":
        raise ValueError(f"Tag {repository} {tag} verwijst niet naar broncode.")
    return commit_sha(target["sha"])


def subject_for_markdown(message):
    """Display commit subjects as plain text, including subjects supplied by contributors."""
    first = next((line.strip() for line in message.splitlines() if line.strip()), "")
    first = "".join(c for c in first if not unicodedata.category(c).startswith("C"))
    first = re.sub(r"(?:[a-z][a-z0-9+.-]*://|www\.)\S+", "(link)", first, flags=re.I)
    first = " ".join(first.split()).replace("@", "＠")
    if len(first) > 320:
        first = first[:319] + "…"
    safe = html.escape(first, quote=False)
    return re.sub(r"([\\*_\x60~\[\]()|#!])", r"\\\1", safe)


def commit_summaries(fetch, repository, old, new):
    if old == new:
        return ["De nieuwe versietag verwijst naar dezelfde broncode."]
    page = 1
    seen = set()
    subjects = []
    while True:
        comparison = fetch(repository, f"compare/{old}...{new}?per_page=100&page={page}")
        if comparison["status"] != "ahead":
            raise ValueError(f"{repository}: nieuwe versie bouwt niet voort op de vastgelegde commit.")
        batch = comparison["commits"]
        for entry in batch:
            sha = commit_sha(entry["sha"])
            if sha in seen:
                raise ValueError(f"{repository}: dubbele commit bij het uitlezen van wijzigingen.")
            seen.add(sha)
            summary = subject_for_markdown(entry["commit"]["message"])
            subjects.append(summary or f"Wijziging {sha[:12]} zonder titel.")
        if len(seen) == comparison["total_commits"] and new in seen:
            return list(dict.fromkeys(subjects))
        if not batch or len(seen) >= comparison["total_commits"]:
            raise ValueError(f"{repository}: GitHub gaf een onvolledig wijzigingsoverzicht.")
        page += 1


def discover(baseline, fetch=github_json):
    """Only return a candidate when all three repositories could be verified."""
    if baseline.keys() != REPOSITORIES.keys():
        raise ValueError("De bronlijst moet driver, emhass en emhass_app bevatten.")
    candidate, changes = {}, []
    for component, repository in REPOSITORIES.items():
        old = baseline[component]
        if old["repository"] != repository:
            raise ValueError(f"Onverwachte bron voor {component}.")
        old_tag = old["tag"]
        old_version = version(old_tag)
        old_sha = commit_sha(old["sha"])
        if tag_commit(fetch, repository, old_tag) != old_sha:
            raise ValueError(f"{repository}: bestaande tag {old_tag} is verplaatst.")
        latest = fetch(repository, "releases/latest")
        tag = latest["tag_name"]
        current = version(tag)
        if latest["draft"] is not False or latest["prerelease"] is not False:
            raise ValueError(f"{repository}: GitHub gaf geen gepubliceerde stabiele release terug.")
        if current < old_version or (current == old_version and tag != old_tag):
            raise ValueError(f"{repository}: laatste release {tag} vervangt {old_tag} niet automatisch.")
        if tag == old_tag:
            candidate[component] = old.copy()
            continue
        sha = tag_commit(fetch, repository, tag)
        candidate[component] = {"repository": repository, "tag": tag, "sha": sha}
        changes.append({
            "component": component, "old_tag": old_tag, "new_tag": tag,
            "old_sha": old_sha, "new_sha": sha,
            "url": f"https://github.com/{repository}/releases/tag/{tag}",
            "compare_url": f"https://github.com/{repository}/compare/{old_sha}...{sha}",
            "summary": commit_summaries(fetch, repository, old_sha, sha),
        })
    return candidate, changes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, default=Path(__file__).with_name("upstream.json"))
    parser.add_argument("--candidate", required=True, type=Path)
    parser.add_argument("--changes", required=True, type=Path)
    args = parser.parse_args()
    if len({p.resolve() for p in (args.baseline, args.candidate, args.changes)}) != 3:
        parser.error("Gebruik aparte bestanden voor de bronlijst, kandidaat en wijzigingen.")
    candidate, changes = discover(json.loads(args.baseline.read_text(encoding="utf-8")))
    for path, data in ((args.candidate, candidate), (args.changes, changes)):
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{len(changes)} bron(nen) met een nieuwere stabiele release.")


if __name__ == "__main__":
    main()
