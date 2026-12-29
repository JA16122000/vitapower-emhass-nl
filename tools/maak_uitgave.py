"""Maak de twee distributie-ZIP's uit de geteste bronnen, zonder lokale instellingen."""
import argparse
import json
from io import BytesIO
from pathlib import Path
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from installeren import PRIOR_HASHES, ROOT, files, driver_files, DRIVER_NL
from maak_marktplaatspakket import assets, component_files
from maak_handleiding import CHAPTERS
from maak_installatiemap import build

VERSION = json.loads((ROOT / "custom_components/vitapower_setup/manifest.json").read_text(encoding="utf-8"))["version"]
INSTALL_NAME = "Home-Assistant-installatie.zip"
SOURCE_NAME = f"AlphaESS-VitaPower-EMHASS-NL-{VERSION}-GitHub.zip"
PREFIX = "vitapower-emhass-nl/"
TOOLS = (
    "current_lead.py", "dispatch_latency.py", "optional_read_window.py",
    "downloadstatistieken.py", "maak_release_zip.py", "integratiebestanden.json",
    "installeren.py", "maak_installatiemap.py", "maak_handleiding.py", "maak_marktplaatspakket.py", "maak_uitgave.py",
    "check_emhass_upstream.py", "sync_driver_upstream.py", "upstream_releases.py", "upstream.json",
    "prepare_dependency_update.py", "prepare_upstream_release.py", "upstream_ci.py", "upstream_candidate.py", "upstream_followup.py",
    *PRIOR_HASHES,
)
TESTS = (
    "test_direct_modes.py", "test_house_transition.py",
    "test_current_lead.py", "test_dispatch_latency.py", "test_optional_read_window.py",
    "test_response_wake.py", "test_faster_response.py", "inflight_shadow.jinja",
    "test_inflight_shadow.py", "test_inflight_reversal.py", "run_inflight_shadow.py",
    "test_load_steps.py", "test_panel_frontend.py", "test_embedded_driver.py", "test_resume_shadow.py", "test_queue_shadow.py", "test_plan_shadow.py",
    "test_register_entities.py", "test_register_reads.py", "test_practice.py",
    "test_downloadstatistieken.py", "test_release_zip.py", "test_ev_priority.py",
    "test_bediening.py", "test_b3_sales.py", "test_b4_bediening.py", "test_operation_limits.py", "test_p1_recovery.py",
    "test_driver_nl_install.py", "test_driver_read_only.py", "test_public_limits.py", "test_public_transport.py", "public_driver_core_smoke.py",
    "test_peak_evidence.py", "test_coffee_loop.py", "test_idle_import.py",
    "test_feedback_continuity.py", "test_continuity_diagnostics.py",
    "test_appliance_cycles.py", "test_release_update.py", "test_legacy_driver_update.py", "test_plan_reason.py",
    "core_smoke.py", "dashboard.mjs", "test_cards.py", "test_control.py", "test_driver_control.py", "test_driver_install.py", "test_driver_timing.py",
    "test_handleiding.py", "test_install.py", "test_market.py", "test_meters.py", "test_planner.py", "test_history_transition.py",
    "test_prices.py", "test_setup_checks.py", "test_setup_files.py", "test_setup_flow.py", "test_observations.py", "test_cycle.py",
    "marketplace_core_smoke.py", "test_marketplace_bundle.py", "test_marketplace_config.py", "test_dependency_onboarding.py", "test_emhass_app.py",
    "test_upstream_driver.py", "test_upstream_release.py", "test_upstream_releases.py", "test_upstream_candidate.py", "test_upstream_followup.py",
)


def source_files(root):
    """Gebruik voor de bron-ZIP dezelfde publieke runtimebestanden als de installatie."""
    source = {path for path, _ in files(root, tibber=True, nordpool=True)}
    source.update(path for path, _ in component_files(root))
    source.update(path for path, _ in assets(root))
    # Comparative driver sources remain available for regression tests only.
    source.update(root / path for path in [*driver_files(root), *driver_files(root, DRIVER_NL)])
    source.update(root / name for name in ("README.md", "LICENSE", "hacs.json", ".github/FUNDING.yml", ".gitignore", ".gitattributes",
                                           ".github/BRONBEWAKING.md", ".github/workflows/controle.yml", ".github/workflows/upstream.yml",
                                           ".github/workflows/downloads.yml"))
    source.update(root / "docs" / f"{chapter}.md" for chapter in CHAPTERS)
    source.add(root / "docs" / "releases" / (VERSION + ".md"))
    source.update(root / "tools" / name for name in TOOLS)
    source.update(root / "tests" / name for name in TESTS)
    return sorted(source)


def add(archive, name, data):
    info = ZipInfo(name, (2026, 12, 1, 0, 0, 0))
    info.compress_type = ZIP_DEFLATED
    info.create_system = 3
    info.external_attr = 0o100644 << 16
    archive.writestr(info, data)


def distribution(output):
    output = Path(output).expanduser().resolve()
    if output.is_relative_to(ROOT) or (output.exists() and (not output.is_dir() or any(output.iterdir()))):
        raise ValueError("Kies een lege of nieuwe map buiten de projectmap.")
    install_zip = BytesIO()
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp) / "config"
        build(stage)
        with ZipFile(install_zip, "w") as archive:
            for file in sorted(stage.rglob("*")):
                if file.is_file():
                    add(archive, file.relative_to(stage).as_posix(), file.read_bytes())
    installer = install_zip.getvalue()
    source_zip = BytesIO()
    with ZipFile(source_zip, "w") as archive:
        for file in source_files(ROOT):
            if file.resolve() != file or not file.is_file():
                raise ValueError(f"Ontbrekend of omgeleid bronbestand: {file}")
            add(archive, PREFIX + file.relative_to(ROOT).as_posix(), file.read_bytes())
        add(archive, PREFIX + INSTALL_NAME, installer)
    # Publiceer pas als alle bronbestanden zijn gecontroleerd en beide ZIP's compleet zijn.
    output.mkdir(parents=True, exist_ok=True)
    created = []
    try:
        for name, content in ((INSTALL_NAME, installer), (SOURCE_NAME, source_zip.getvalue())):
            path = output / name
            with path.open("xb") as handle:
                created.append(path)
                handle.write(content)
    except OSError:
        for path in created:
            path.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bestemming", type=Path, help="Lege of nieuwe uitvoermap buiten de projectmap")
    dest = parser.parse_args().bestemming.expanduser().resolve()
    try:
        distribution(dest)
    except (ValueError, OSError) as err:
        parser.exit(1, f"Uitgave kon niet worden opgebouwd. {err}\n")
