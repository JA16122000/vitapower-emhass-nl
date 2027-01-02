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
    "dc_poll_budget.py",
    "current_lead.py", "dispatch_latency.py", "optional_read_window.py", "cycle_evidence.py",
    "downloadstatistieken.py", "maak_release_zip.py", "integratiebestanden.json",
    "installeren.py", "maak_installatiemap.py", "maak_handleiding.py", "maak_marktplaatspakket.py", "maak_uitgave.py",
    "check_emhass_upstream.py", "sync_driver_upstream.py", "upstream_releases.py", "upstream.json",
    "prepare_dependency_update.py", "prepare_upstream_release.py", "upstream_ci.py", "upstream_candidate.py", "upstream_followup.py",
    *PRIOR_HASHES,
)
TESTS = (
    "test_cycle_reports.py", "test_mask_slack.py", "test_p1_edge.py",
    "test_pair.py", "test_proof.py", "test_reconfirm.py", "test_tail.py",
    "test_wake_first.py", "test_wake_gap.py", "track.json", "replay1127.py",
    "test_sleep_choice.py", "test_restart_demand.py", "test_slow_zero.py",
    "test_zero_restart.py",
    "test_b5_ac.py", "test_b5_bus.py", "test_b5_readiness.py", "test_b5_shadow.py",
    "test_b4_confirmation.py", "test_b4_peak_idle.py",
    "test_b3_ramp.py", "test_b3_rolling.py", "test_b3_transition_gate.py",
    "test_b2_ac_timing.py", "test_b2_peak_transition.py",
    "test_b1_idle_wake.py", "test_b1_online.py", "test_b1_dc.py",
    "test_b10_floor.py",
    "test_b10_intervals.py",
    "test_b10_optional.py",
    "test_b10_wake.py",
    "test_b9_peak.py",
    "test_b8_limits.py",
    "test_b7_peak.py",
    "test_b6_diagnostics.py", "test_b6_peak.py", "test_b6_timing.py",
    "test_wake_driver.py", "test_wake_request.py", "test_b5_load_steps.py",
    "test_idle_transition.py", "restart_core_lab.py", "restart_intent_core.py", "restart_watchdog_core.py",
    "test_restart_bridge.py", "test_restart_watchdog.py", "test_nom_praktijk.py",
    "test_pulse_profile.py", "test_signal_watch.py",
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
    "test_prices.py", "test_setup_checks.py", "test_setup_files.py", "test_setup_flow.py", "test_observations.py", "test_cycle.py", "test_cycle_evidence.py",
    "marketplace_core_smoke.py", "test_marketplace_bundle.py", "test_marketplace_config.py", "test_dependency_onboarding.py", "test_emhass_app.py",
    "test_upstream_driver.py", "test_upstream_release.py", "test_upstream_releases.py", "test_upstream_candidate.py", "test_upstream_followup.py",
)


# The source archive includes linked public guides, screenshots and history.
# Explicit paths prevent publishing private screenshots from a working copy.
PUBLIC_DOCS = (
    "docs/dashboard-in-beeld.md",
    "docs/sensoren-in-beeld.md",
    "docs/afbeeldingen/0.6.26/bediening.gif",
    "docs/afbeeldingen/0.6.26/bediening/01-automatisch.png",
    "docs/afbeeldingen/0.6.26/bediening/02-nom.png",
    "docs/afbeeldingen/0.6.26/bediening/03-terug-naar-automatisch.png",
    "docs/afbeeldingen/0.6.26/bediening/04-kwartierplan.png",
    "docs/afbeeldingen/0.6.26/bediening/05-laden.png",
    "docs/afbeeldingen/0.6.26/bediening/06-ontladen.png",
    "docs/afbeeldingen/0.6.26/bediening/07-rust.png",
    "docs/afbeeldingen/0.6.26/bediening/08-verkopen.png",
    "docs/afbeeldingen/0.6.26/bediening/09-reserve.png",
    "docs/afbeeldingen/0.6.26/bediening/10-praktijkproef.png",
    "docs/afbeeldingen/0.6.26/nom.gif",
    "docs/afbeeldingen/0.6.26/nom/01-nul-op-de-meter.png",
    "docs/afbeeldingen/0.6.26/nom/02-waterkoker-aan.png",
    "docs/afbeeldingen/0.6.26/nom/03-accu-springt-bij.png",
    "docs/afbeeldingen/0.6.26/nom/04-waterkoker-uit.png",
    "docs/afbeeldingen/0.6.26/nom/05-terugregelen.png",
    "docs/afbeeldingen/0.6.26/nom/06-zonneoverschot.png",
    "docs/afbeeldingen/0.6.26/sensoren.gif",
    "docs/afbeeldingen/0.6.26/sensoren/scherm01.png",
    "docs/afbeeldingen/0.6.26/sensoren/scherm02.png",
    "docs/afbeeldingen/0.6.26/sensoren/scherm03.png",
    "docs/afbeeldingen/0.6.26/sensoren/scherm04.png",
    "docs/afbeeldingen/0.6.26/sensoren/scherm05.png",
    "docs/afbeeldingen/0.6.26/sensoren/scherm06.png",
    "docs/afbeeldingen/0.6.26/sensoren/scherm07.png",
    "docs/afbeeldingen/0.6.26/sensoren/scherm08.png",
    "docs/afbeeldingen/0.6.26/sensoren/scherm09.png",
    "docs/afbeeldingen/0.6.26/sensoren/scherm10.png",
    "docs/afbeeldingen/0.6.26/sensoren/scherm11.png",
    "docs/afbeeldingen/0.6.26/sensoren/scherm12.png",
    "docs/afbeeldingen/0.6.26/sensoren/scherm13.png",
    "docs/afbeeldingen/0.6.26/sensoren/scherm14.png",
    "docs/afbeeldingen/0.6.26/sensoren/scherm15.png",
    "docs/afbeeldingen/accuplan.gif",
    "docs/afbeeldingen/accuplan.png",
    "docs/afbeeldingen/bediening.gif",
    "docs/afbeeldingen/bediening.png",
    "docs/afbeeldingen/energy-life.png",
    "docs/afbeeldingen/sensoren.gif",
    "docs/afbeeldingen/sensoren.png",
    "docs/afbeeldingen/thuisaccu.png",
    "docs/afbeeldingen/verkopen.gif",
    "docs/afbeeldingen/verkopen.png",
    "docs/afbeeldingen/vitapower-in-actie.gif",
    "docs/releases/0.4.0b1.md",
    "docs/releases/0.5.0b1.md",
    "docs/releases/0.5.0b10.md",
    "docs/releases/0.5.0b11.md",
    "docs/releases/0.5.0b12.md",
    "docs/releases/0.5.0b13.md",
    "docs/releases/0.5.0b14.md",
    "docs/releases/0.5.0b15.md",
    "docs/releases/0.5.0b16.md",
    "docs/releases/0.5.0b17.md",
    "docs/releases/0.5.0b18.md",
    "docs/releases/0.5.0b19.md",
    "docs/releases/0.5.0b2.md",
    "docs/releases/0.5.0b20.md",
    "docs/releases/0.5.0b21.md",
    "docs/releases/0.5.0b22.md",
    "docs/releases/0.5.0b23.md",
    "docs/releases/0.5.0b24.md",
    "docs/releases/0.5.0b25.md",
    "docs/releases/0.5.0b26.md",
    "docs/releases/0.5.0b27.md",
    "docs/releases/0.5.0b28.md",
    "docs/releases/0.5.0b29.md",
    "docs/releases/0.5.0b3.md",
    "docs/releases/0.5.0b30.md",
    "docs/releases/0.5.0b31.md",
    "docs/releases/0.5.0b32.md",
    "docs/releases/0.5.0b33.md",
    "docs/releases/0.5.0b34.md",
    "docs/releases/0.5.0b35.md",
    "docs/releases/0.5.0b36.md",
    "docs/releases/0.5.0b37.md",
    "docs/releases/0.5.0b38.md",
    "docs/releases/0.5.0b4.md",
    "docs/releases/0.5.0b5.md",
    "docs/releases/0.5.0b6.md",
    "docs/releases/0.5.0b7.md",
    "docs/releases/0.5.0b8.md",
    "docs/releases/0.5.0b9.md",
    "docs/releases/0.6.0.md",
    "docs/releases/0.6.1.md",
    "docs/releases/0.6.10.md",
    "docs/releases/0.6.11.md",
    "docs/releases/0.6.12.md",
    "docs/releases/0.6.13.md",
    "docs/releases/0.6.14.md",
    "docs/releases/0.6.15.md",
    "docs/releases/0.6.16.md",
    "docs/releases/0.6.17.md",
    "docs/releases/0.6.18.md",
    "docs/releases/0.6.19.md",
    "docs/releases/0.6.19b1.md",
    "docs/releases/0.6.19b2.md",
    "docs/releases/0.6.19b3.md",
    "docs/releases/0.6.19b4.md",
    "docs/releases/0.6.2.md",
    "docs/releases/0.6.20.md",
    "docs/releases/0.6.24.md",
    "docs/releases/0.6.25.md",
    "docs/releases/0.6.26.md",
    "docs/releases/0.6.27.md",
    "docs/releases/0.6.3.md",
    "docs/releases/0.6.4.md",
    "docs/releases/0.6.5.md",
    "docs/releases/0.6.6.md",
    "docs/releases/0.6.7.md",
    "docs/releases/0.6.8.md",
    "docs/releases/0.6.9.md",
    "docs/releases/0.7.0b1.md",
    "docs/releases/0.7.0b2.md",
    "docs/releases/0.7.0b3.md",
    "docs/releases/0.7.0b4.md",
    "docs/releases/0.7.0b5.md",
    "docs/releases/0.7.0b6.md",
    "docs/releases/0.7.0b7.md",
    "docs/releases/0.7.0b8.md",
    "docs/releases/0.7.0b9.md",
    "docs/releases/0.7.0b10.md",
    "docs/releases/2027.1.0b1.md",
    "docs/releases/2027.1.0b2.md",
    "docs/releases/2027.1.0b3.md",
    "docs/releases/2027.1.0b4.md",
    "docs/releases/2027.1.0b5.md",
    "docs/releases/2027.1.0b6.md",
    "docs/releases/2027.1.0b7.md",
    "docs/releases/2027.1.0b8.md",
    "docs/releases/2027.1.0b9.md",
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
    source.update(root / name for name in PUBLIC_DOCS)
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
