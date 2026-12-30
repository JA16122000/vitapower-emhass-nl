"""Bouw de meegeleverde offline handleiding; alleen nodig bij documentatiewijzigingen."""
import html
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
CHAPTERS = {
    "start": "Net een accu gekocht", "installatie": "Installatie", "onderdelen": "Onderdelen koppelen", "vereisten": "Wat heb je nodig?", "dashboard": "Dashboardkaarten",
    "bijwerken": "Bijwerken", "prijzen": "Stroomprijzen", "leveranciers": "Leveranciers",
    "marktcontract": "Eigen tariefblad", "planner": "EMHASS", "driver": "Modbus-driver", "hardware": "Accu in bedrijf nemen",
    "compatibiliteit": "Geschikte hardware", "tibber-pulse": "Tibber Pulse",
    "energiezuinige-modus": "Energiezuinige modus", "nom-praktijk": "Nul op de meter",
    "meetonderbrekingen": "Meetonderbrekingen", "testen": "Testresultaten",
}
DESTINATIONS = {
    "optional/vitapower_nordpool.yaml": "marktcontract", "optional/vitapower_tibber.yaml": "prijzen",
    "vitapower/leveranciers.yaml": "leveranciers", "vitapower/prijsbronnen.yaml": "prijzen",
    "README.md": "installatie", "Home-Assistant-installatie.zip": "installatie",
    "driver/beheer.py": "driver", "vitapower/hardware.yaml": "hardware", "vitapower/meters.yaml": "hardware",
    "planner/config.example.json": "planner", "tools/installeren.py": "bijwerken",
}
STYLE = """
:root{color-scheme:light dark;--bg:#f7f7f3;--paper:#fff;--ink:#1a282c;--line:#c9d2d1;--link:#006254;--code:#eef2f1}
@media(prefers-color-scheme:dark){:root{--bg:#132025;--paper:#1b2a2f;--ink:#e9f2f1;--line:#45575b;--link:#84dfc7;--code:#132025}}
*{box-sizing:border-box}html{scroll-behavior:auto}body{background:var(--bg);color:var(--ink);font:1rem/1.55 'Atkinson Hyperlegible Next','Segoe UI',sans-serif;margin:0}
header{padding:1rem max(1.2rem,calc((100vw - 1160px)/2));background:#163d38;color:white;font-weight:650;font-size:1.18rem}
.layout{max-width:1200px;margin:auto;display:grid;grid-template-columns:minmax(165px,205px) minmax(0,1fr);gap:2rem;padding:1.5rem}
nav{position:sticky;top:1rem;align-self:start}nav a{display:block;padding:.3rem .55rem;border-radius:4px}nav a:hover,nav a:focus{background:var(--code)}
a{color:var(--link);text-underline-offset:2px}main{min-width:0}section{background:var(--paper);border:1px solid var(--line);padding:clamp(1rem,2.6vw,2.25rem);border-radius:8px;margin-bottom:1.5rem;overflow-wrap:anywhere}
h1,h2,h3{line-height:1.23}h1{font-size:1.8rem;margin:0 0 1rem}h2{margin-top:1.9rem;font-size:1.28rem}h3{font-size:1.12rem}
table{border-collapse:collapse;display:block;overflow-x:auto}td,th{border-bottom:1px solid var(--line);padding:.5rem;text-align:left;vertical-align:top}
code,pre{font-family:'IBM Plex Mono',ui-monospace,monospace}code{font-size:.89em}pre{background:var(--code);overflow:auto;padding:.85rem;margin:.25rem 0 1rem;line-height:1.45;border-radius:4px}
.clip{background:var(--paper);color:var(--link);border:1px solid var(--line);border-radius:4px;padding:.28rem .6rem;cursor:pointer;font:inherit;font-size:.85rem}
@media(max-width:720px){.layout{display:block;padding:.8rem}nav{position:static;margin-bottom:1rem}nav a{display:inline-block}}
@media print{header,nav,.clip{display:none}.layout{display:block;padding:0}section{border:0}table{display:table}pre{white-space:pre-wrap}}
"""
SCRIPT = """
for (const block of document.querySelectorAll('pre')) {
  const btn = document.createElement('button'); btn.type = 'button'; btn.className = 'clip';
  btn.textContent = 'Kopiëren';
  btn.onclick = async () => {
    try {
      await navigator.clipboard.writeText(block.textContent);
      btn.textContent = 'Gekopieerd';
    } catch {
      const range = document.createRange(); range.selectNodeContents(block);
      const sel = window.getSelection(); sel.removeAllRanges(); sel.addRange(range);
      btn.textContent = 'Geselecteerd · gebruik Kopiëren';
    }
  };
  block.before(btn);
}
"""


def rewrite_links(tokens):
    for token in tokens:
        if token.type == "link_open":
            url = token.attrGet("href")
            if url and not urlsplit(url).scheme and not url.startswith(("#", "//")):
                path = urlsplit(url).path
                name = Path(path).stem
                ref = name if name in CHAPTERS else DESTINATIONS.get(path.lstrip("./"))
                if ref is None and "dashboard/" in path:
                    ref = "dashboard"
                if ref is None:
                    raise ValueError("Ontbrekende offline link voor " + url)
                token.attrSet("href", "#" + ref)
        if token.children:
            rewrite_links(token.children)


def render():
    from markdown_it import MarkdownIt

    md = MarkdownIt("commonmark", {"html": False}).enable("table")
    nav, sections = [], []
    for key, title in CHAPTERS.items():
        src = (ROOT / "docs" / (key + ".md")).read_text(encoding="utf-8")
        tokens = md.parse(src)
        rewrite_links(tokens)
        # Behoud de interne links van de kaartentabel en de bijwerkinstructies.
        if key in {"dashboard", "bijwerken"}:
            for index, token in enumerate(tokens[:-1]):
                if token.type == "heading_open" and token.tag != "h1":
                    token.attrSet("id", "-".join(tokens[index + 1].content.lower().split()))
        body = md.renderer.render(tokens, md.options, {})
        nav.append(f'<a href="#{key}">{html.escape(title)}</a>')
        sections.append(f'<section id="{key}">{body}</section>')
    return ('<!doctype html><html lang="nl"><meta charset="utf-8"><meta name="viewport" '
            'content="width=device-width,initial-scale=1"><title>VitaPower · Installatie en dashboard</title>'
            f'<style>{STYLE}</style><header>VitaPower met Home Assistant en EMHASS</header>'
            f'<div class="layout"><nav aria-label="Inhoud">{"".join(nav)}</nav>'
            f'<main>{"".join(sections)}</main></div><script>{SCRIPT}</script></html>')


if __name__ == "__main__":
    (ROOT / "handleiding/index.html").write_text(render(), encoding="utf-8", newline="\n")
