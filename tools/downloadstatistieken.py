"""Maak openbare downloadstatistieken van de installatie-ZIP op GitHub."""

import argparse
import csv
from datetime import datetime, timezone
from html import escape
import json
import os
from pathlib import Path
import re
from typing import NamedTuple
from urllib.request import Request, urlopen


REPOSITORY = "JA16122000/vitapower-emhass-nl"
ASSET = "vitapower_setup.zip"
PAGE_SIZE = 100
UNKNOWN = "onbekend"


class Release(NamedTuple):
    tag: str
    published: datetime
    beta: bool
    downloads: int | None


def version_key(tag):
    """Use the VitaPower version, independent of upload or backfill order."""
    match = re.fullmatch(r"v?([0-9]+)\.([0-9]+)\.([0-9]+)(?:(b|rc)([1-9][0-9]*)|-beta)?", tag)
    if not match:
        return ()
    first, second, third, kind, sequence = match.groups()
    if int(first) >= 1000 and (len(first) != 4 or int(first) < 2027
                              or not 1 <= int(second) <= 12 or second.startswith("0")):
        return ()
    stage = 0 if kind == "b" or tag.endswith("-beta") else 1 if kind == "rc" else 2
    return int(first), int(second), int(third), stage, int(sequence or 0)


def releases():
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "VitaPower-statistieken"}
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = "Bearer " + token
    page = 1
    seen = set()
    while True:
        url = f"https://api.github.com/repos/{REPOSITORY}/releases?per_page={PAGE_SIZE}&page={page}"
        with urlopen(Request(url, headers=headers), timeout=35) as response:
            batch = json.load(response)
        if not isinstance(batch, list):
            raise ValueError("Onverwacht antwoord van GitHub bij het ophalen van releases.")
        for item in batch:
            if item["id"] in seen:
                raise ValueError("Dubbele release tijdens het ophalen. Probeer het opnieuw.")
            seen.add(item["id"])
            if not item["draft"]:
                yield parse_release(item)
        # Reken ook concepten mee bij de paginagrens.
        if len(batch) < PAGE_SIZE:
            return
        page += 1


def parse_release(item):
    tag = item["tag_name"]
    # Gebruik alleen veilige versienamen voor links, badge-tekst en CSV-cellen.
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._+-]{0,63}", tag):
        raise ValueError("Ongeldige versienaam.")
    published = datetime.fromisoformat(item["published_at"].replace("Z", "+00:00"))
    if published.tzinfo is None:
        raise ValueError("Publicatietijd zonder tijdzone.")
    matches = [asset for asset in item["assets"] if asset["name"] == ASSET]
    downloads = None
    if matches:
        if len(matches) != 1 or matches[0]["state"] != "uploaded":
            raise ValueError(f"Onvolledige of dubbele installatie-ZIP voor {tag}.")
        downloads = matches[0]["download_count"]
        if type(downloads) is not int or downloads < 0:
            raise ValueError(f"Ongeldige downloadteller voor {tag}.")
    key = version_key(tag)
    # Either the GitHub flag or a test suffix is enough to exclude a beta.
    beta = item["prerelease"] is not False or bool(key and key[3] < 2)
    return Release(tag, published.astimezone(timezone.utc), beta, downloads)


def number(count):
    return UNKNOWN if count is None else f"{count:,}".replace(",", ".")


def badge(label, value):
    """Zelfstandig SVG-bestand, ook leesbaar voor schermlezers."""
    left = 16 + 7 * len(label)
    right = 16 + 7 * len(value)
    width = left + right
    title = escape(f"{label} {value}")
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="22" role="img" aria-label="{title}">
  <title>{title}</title>
  <clipPath id="pill"><rect width="{width}" height="22" rx="4"/></clipPath>
  <g clip-path="url(#pill)">
    <rect width="{width}" height="22" fill="#334155"/>
    <rect x="{left}" width="{right}" height="22" fill="#087f73"/>
  </g>
  <g fill="white" font-family="Verdana, sans-serif" font-size="11" text-anchor="middle">
    <text x="{left / 2}" y="15">{escape(label)}</text>
    <text x="{left + right / 2}" y="15">{escape(value)}</text>
  </g>
</svg>
"""


TIKKIE_BADGE = """<svg xmlns="http://www.w3.org/2000/svg" width="128" height="22" role="img" aria-label="Steun via Tikkie">
  <title>Steun via Tikkie</title>
  <rect width="128" height="22" rx="4" fill="#007f76"/>
  <path d="M14 17 8.6 11.6C5 8 10 3 14 7.5C18 3 23 8 19.4 11.6Z"
        fill="none" stroke="white" stroke-width="1.5" stroke-linejoin="round"/>
  <text x="74" y="15" fill="white" font-family="Verdana, sans-serif" font-size="11" text-anchor="middle">Steun via Tikkie</text>
</svg>
"""


def generate(output, require_version=None):
    # Valideer de volledige reeks voor we de vorige statistieken vervangen.
    rows = sorted(releases(), key=lambda row: (version_key(row.tag), row.published, row.tag), reverse=True)
    if not rows or len({row.tag for row in rows}) != len(rows):
        raise ValueError("Geen gepubliceerde releases of dubbele versienamen.")
    counted = [row for row in rows if row.downloads is not None]
    if require_version and not any(row.tag == require_version for row in counted):
        raise ValueError(f"Geen gepubliceerde {ASSET} voor {require_version}.")
    total = number(sum(row.downloads for row in counted) if counted else None)
    latest = next((row for row in rows if not row.beta and version_key(row.tag)), None)
    label = f"downloads {latest.tag.removeprefix('v')}" if latest else "downloads stabiel"
    body = [
        "# Downloads van VitaPower met EMHASS",
        "",
        f"**Downloadtotaal** {total}",
        "",
        f"Voor **{len(counted)} van de {len(rows)}** versies is een teller beschikbaar.",
        "",
        "[Download de tabel als CSV](downloads.csv)",
        "",
        f"GitHub telt elke download van `{ASSET}`, ook bij updates en herhaalde downloads. "
        "Het aantal gebruikers of actieve installaties is hieruit niet af te leiden. "
        "VitaPower verzamelt hiervoor geen gegevens uit Home Assistant.",
        "",
        "**Onbekend** betekent dat de versie geen afzonderlijke installatie-ZIP heeft. "
        "Die versies tellen niet mee in het totaal. Een gemeten nul staat als **0** in de tabel.",
        "",
        "| Versie | Kanaal | Publicatie (UTC) | Downloads |",
        "| :--- | :--- | :--- | ---: |",
    ]
    output.mkdir(parents=True, exist_ok=True)
    with (output / "downloads.csv").open("w", encoding="utf-8", newline="") as file:
        csv_rows = csv.writer(file)
        csv_rows.writerow(["versie", "kanaal", "publicatie_utc", "downloads"])
        for row in rows:
            channel = "bèta" if row.beta else "stabiel"
            count = row.downloads if row.downloads is not None else UNKNOWN
            csv_rows.writerow([row.tag, channel, row.published.strftime("%Y-%m-%dT%H:%M:%SZ"), count])
            link = f"[{row.tag}](https://github.com/{REPOSITORY}/releases/tag/{row.tag})"
            body.append(f"| {link} | {channel} | {row.published:%Y-%m-%d %H:%M} | {number(row.downloads)} |")
    (output / "README.md").write_text("\n".join(body) + "\n", encoding="utf-8")
    (output / "totaal.svg").write_text(badge("downloads", total), encoding="utf-8")
    (output / "stabiel.svg").write_text(
        badge("stabiel", f"v{latest.tag.removeprefix('v')}" if latest else UNKNOWN), encoding="utf-8"
    )
    (output / "tikkie.svg").write_text(TIKKIE_BADGE, encoding="utf-8")
    (output / "laatste.svg").write_text(
        badge(label, number(latest.downloads if latest else None)), encoding="utf-8"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="Doelmap voor overzicht, CSV en badges")
    parser.add_argument("--require-version", help="Vereis een gepubliceerde installatie-ZIP voor deze tag")
    args = parser.parse_args()
    generate(args.output, args.require_version)


if __name__ == "__main__":
    main()
