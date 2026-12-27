"""Transactional application of one release, using the running installer.

Blocking file work belongs in an executor. Never imports or reloads downloaded
Python into a running Home Assistant process.
"""
from hashlib import sha256
import os
from pathlib import Path

from .marketplace_bundle import (
    _package, _path, DRIVER, check_guarded_driver, compatible_installer,
    driver_manager, install_bundle, preview_bundle,
)
from .marketplace_config import CONFIG, _read, _regular, _stage, _sync_directory, apply_config, module_revision_change, prepare_config

CARD_PATH = "www/vitapower-plan-card.js"
STATIC_DOCS = frozenset({"www/vitapower-hulp/index.html", "vitapower-LICENSE.txt", "LEES-MIJ-EERST-VITAPOWER.txt"})


def preview_release(root, mode):
    assets = preview_bundle(root, mode=mode)
    if assets["conflicts"]:
        raise ValueError("Afwijkende pakketbestanden: " + ", ".join(assets["conflicts"]))
    registration = prepare_config(root, mode=mode)
    driver = release_driver(root, mode)
    return assets, registration, driver


def release_driver(root, mode, running=False):
    """Both initial preflight and final activation require an identified managed driver."""
    driver = check_guarded_driver(root, running=running) if mode == "guided" else None
    # A pending install or restore describes its target, not the active driver.
    # Only the wizard may finish that separately reviewed transaction.
    if driver is not None and driver.startswith("Onderbroken bewerking"):
        raise ValueError("Rond de onderbroken driverbewerking eerst af via de installatiehulp.")
    # Opting into release updates does not authorize replacing an unguarded
    # third-party integration or adding physical control to a monitor install.
    if driver is not None and not any(marker in driver for marker in (
            "met opstartbeveiliging", "referentie met beveiliging")):
        raise ValueError("Werk de bewaakte driver eerst bij via de installatiehulp.")
    return driver


def _restore_registration(root, before, desired):
    for name, raw in reversed(list(before.items())):
        now = _read(root, name)
        if now == raw:
            continue
        if (sha256(now).hexdigest() if now is not None else None) != desired[name]:
            raise ValueError("De configuratie is buiten de update gewijzigd; de reservekopie is bewaard.")
        dest = _regular(root, name)
        if raw is None:
            dest.unlink()
        else:
            staged = _stage(dest.parent, raw, dest.stat().st_mode & 0o777)
            try:
                os.replace(staged, dest)
            finally:
                staged.unlink(missing_ok=True)
        _sync_directory(dest.parent)


def prepare_release(root, mode):
    """Preview compatible data while the old installation is still in control."""
    return preview_release(root, mode) if compatible_installer() else None


def apply_release(root, mode, validate, reviewed=None):
    """Keep private values; roll back owned assets, registration and driver on failure."""
    root = Path(root)
    if reviewed is None:
        reviewed = preview_release(root, mode)
    elif not compatible_installer():
        raise ValueError("De installatiehulp is gewijzigd sinds de voorcontrole.")
    return _apply_preview(root, mode, validate, reviewed)


def read_only_driver(root):
    """Accept only a clean install or the identical bundled NL driver, never a migration."""
    with _package() as package:
        manager = driver_manager(package, nl=True)
        _path(root, f"custom_components/{DRIVER}")
        current = manager["apply"](root, "check")[0]
        if current not in (manager["ABSENT"], manager["GUARDED"]):
            raise ValueError("Deze driver wordt niet automatisch vervangen.")
        return current


def preview_read_only(root):
    """The existing monitor route deliberately leaves all drivers alone."""
    if any(_path(root, name).exists() for name in (
            "vitapower/hardware.yaml", "vitapower/leveranciers.yaml", "planner/config.json",
            "packages/vitapower_control.yaml", "vitapower-dashboard.yaml")):
        raise ValueError("Er is al een volledig pakket aanwezig.")
    assets, registration, _ = preview_release(root, "monitor")
    return assets, registration, read_only_driver(root)


def install_read_only(root, expected):
    reviewed = preview_read_only(root)
    if reviewed != expected:
        raise ValueError("De installatie is gewijzigd. Controleer de nieuwe situatie.")
    return _apply_preview(root, "monitor", lambda: None, reviewed)


def _apply_preview(root, mode, validate, reviewed):
    assets, registration, driver = reviewed
    before = {name: _read(root, name) for name in registration["versions"]}
    result = {"changed": [], "backups": [], "driver_backup": None}
    with _package() as package:
        if package[4] != assets["versions"]["$bundle"]:
            raise ValueError("Het pakket is gewijzigd sinds de voorcontrole.")
        manager = driver_manager(package, nl=True)

        def finish():
            if prepare_config(root, mode=mode) != registration:
                raise ValueError("De configuratie is sinds de updatecontrole gewijzigd.")
            token = None
            try:
                saved = apply_config(root, registration)
                if saved.get("warnings"):
                    raise ValueError("Controleer de opslag voordat de update wordt hervat.")
                result["changed"].extend(saved["changed"])
                result["backups"].extend(saved["backups"])
                if driver is not None:
                    # The outer bundle transaction already owns the Marketplace
                    # lock. The driver manager takes only its separate driver lock.
                    state, token, _ = manager["apply"](root, "install", expected=driver)
                    result["driver_backup"] = token
                    if state != driver:
                        result["changed"].append("custom_components/alphaess_modbus_vitapower")
                validate()
            except BaseException:
                try:
                    if token:
                        manager["apply"](root, "restore", token)
                finally:
                    _restore_registration(root, before, registration["desired"])
                raise

        installed = install_bundle(root, mode=mode, expected=assets["versions"], after_install=finish)
        result["changed"].extend(installed["changed"])
        if (mode == "guided" and set(result["changed"]) - STATIC_DOCS == {CONFIG, CARD_PATH}
                and assets["versions"].get(CARD_PATH)):
            # Fail closed to the usual restart if even one other byte changed.
            try:
                content = _read(root, CARD_PATH)
                if content and content == (package[0] / CARD_PATH).read_bytes():
                    result["module_change"] = module_revision_change(
                        before[CONFIG], _read(root, CONFIG), assets["versions"][CARD_PATH][:16],
                        sha256(content).hexdigest()[:16])
            except (KeyError, ValueError, OSError):
                result["module_change"] = None
    return result


def verify_release(root, mode):
    assets, registration, driver = preview_release(root, mode)
    if assets["changed"] or registration["changed"]:
        raise ValueError("Nog niet alle bestanden van de uitgave zijn geplaatst.")
    if driver is not None:
        with _package() as package:
            manager = driver_manager(package, nl=True)
            if driver != manager["GUARDED"]:
                raise ValueError("De driver komt nog niet overeen met de uitgave.")
