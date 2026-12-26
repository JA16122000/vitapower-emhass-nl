"""Stage approved, package-owned assets for the Home Assistant setup flow.

All public functions perform blocking file I/O and belong in an executor.
"""
from contextlib import contextmanager
from functools import cache
from hashlib import sha256
from io import BytesIO
import json
import logging
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import runpy
import shutil
import stat
import tempfile
from zipfile import BadZipFile, ZipFile


ARCHIVE = Path(__file__).with_name("bundle.zip")
MONITOR = "vitapower-monitor.yaml"
WORK = ".vitapower-marktplaats"
DRIVER = "alphaess_modbus_vitapower"
INTERNAL = {"internal/installeren.py", "internal/previous.json"}
SCRIPTS = ("internal/installeren.py", "payload/driver/beheer.py", "payload/driver/nl/beheer.py")
START_BLUEPRINT = "blueprints/automation/vitapower/cyclusstart.yaml"
TOP_LEVEL = {MONITOR, "vitapower-dashboard.yaml", "vitapower-LICENSE.txt", "LEES-MIJ-EERST-VITAPOWER.txt"}
FOLDERS = {"packages", "custom_templates", "vitapower", "driver", "planner", "www"}
DEVICE_NAME = re.compile(r"^(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", re.I)


def _relative(name):
    p = PurePosixPath(name)
    if (not name or p.is_absolute() or p.as_posix() != name or ".." in p.parts
            or "\\" in name or ":" in name or PureWindowsPath(name).drive
            or any(part.endswith((" ", ".")) or DEVICE_NAME.match(part) for part in p.parts)):
        raise ValueError("Ongeldig pad in het Marktplaatspakket.")
    return p


def _payload_name(name):
    parts = _relative(name).parts
    if name in TOP_LEVEL or name == START_BLUEPRINT or (len(parts) > 1 and parts[0] in FOLDERS):
        return name
    raise ValueError("Onverwachte bestemming in het Marktplaatspakket.")


def _link(path):
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _path(root, name):
    p = root
    for part in _relative(name).parts:
        p = p / part
        if _link(p):
            raise ValueError(f"Omgeleid pad: {name}")
        if p.exists() and p != root / name and not p.is_dir():
            raise ValueError(f"Geen map voor {name}.")
    return p


def _file(root, name):
    path = _path(root, name)
    if path.exists() and not path.is_file():
        raise ValueError(f"Verwacht een gewoon bestand: {name}.")
    return path


def _hash(path):
    return sha256(path.read_bytes()).hexdigest() if path.exists() else None


def _root(config_dir):
    root = Path(config_dir).absolute()
    if root.resolve(strict=True) != root or not _file(root, "configuration.yaml").is_file():
        raise ValueError("Kies de Home Assistant-configuratiemap.")
    return root


def _script_sources(data):
    """Read only the bounded installer sources, without importing the release."""
    try:
        with ZipFile(BytesIO(data)) as archive:
            if any(archive.getinfo(name).file_size > 1024 * 1024 for name in SCRIPTS):
                raise ValueError("Een installatiescript is te groot.")
            return {name: archive.read(name) for name in SCRIPTS}
    except (BadZipFile, KeyError, RuntimeError) as exc:
        raise ValueError("De installatiescripts ontbreken of zijn beschadigd.") from exc


@cache
def running_installer():
    """Snapshot the running installer once, before Marketplace replaces its files."""
    data = ARCHIVE.read_bytes()
    return data, _script_sources(data), _installer_modules()


def _installer_modules():
    return tuple(sha256(Path(__file__).with_name(name).read_bytes()).digest() for name in (
        "release_update.py", "release_files.py", "marketplace_bundle.py", "marketplace_config.py"))


def compatible_installer():
    """Only data and the inactive driver may change during a combined upgrade."""
    _, scripts, modules = running_installer()
    return modules == _installer_modules() and scripts == _script_sources(ARCHIVE.read_bytes())


@contextmanager
def _package(*, running=False):
    """Only materialize relative, regular, uniquely named distribution files."""
    with tempfile.TemporaryDirectory(prefix="vp-package-") as raw:
        stage = Path(raw)
        names = set()
        try:
            original, scripts, _ = running_installer()
            required = set(scripts)
            data = original if running else ARCHIVE.read_bytes()
            with ZipFile(BytesIO(data)) as archive:
                seen = set()
                entries = archive.infolist()
                if len(entries) > 300 or sum(item.file_size for item in entries) > 16 * 1024 * 1024:
                    raise ValueError("Het Marktplaatspakket is te groot.")
                for item in entries:
                    name = item.filename
                    _relative(name)
                    if name.casefold() in seen or not stat.S_ISREG(item.external_attr >> 16):
                        raise ValueError("Dubbel of ongeldig bestand in het Marktplaatspakket.")
                    seen.add(name.casefold())
                    if name.startswith("payload/"):
                        names.add(_payload_name(name.removeprefix("payload/")))
                    elif name not in INTERNAL:
                        raise ValueError("Onverwacht intern bestand in het Marktplaatspakket.")
                    path = stage / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    if name in scripts:
                        # Even after a successful preview, only stage executable
                        # helpers from the boot snapshot, never from a download.
                        if archive.read(item) != scripts[name]:
                            raise ValueError("De gewijzigde installatiescripts vereisen een herstart.")
                        with path.open("xb") as output:
                            output.write(scripts[name])
                        required.remove(name)
                        continue
                    with archive.open(item) as source, path.open("xb") as output:
                        shutil.copyfileobj(source, output)
            if required or not INTERNAL.issubset(seen) or MONITOR not in names:
                raise ValueError("Het Marktplaatspakket is onvolledig.")
            previous = json.loads((stage / "internal/previous.json").read_bytes())
            installer = runpy.run_path(str(stage / "internal/installeren.py"))
        except BadZipFile as exc:
            raise ValueError("Het Marktplaatspakket is beschadigd.") from exc
        yield stage / "payload", names, previous, installer, sha256(data).hexdigest()


def _inspect(root, package, mode):
    payload, names, old, installer, fingerprint = package
    if mode not in ("monitor", "guided"):
        raise ValueError("Onbekende installatiemodus.")
    selected = [MONITOR] if mode == "monitor" else sorted(names)
    changed, preserved, conflicts, versions = [], [], [], {}
    versions["$bundle"] = fingerprint
    for name in selected:
        try:
            source = payload / name
            target = _file(root, name)
            versions[name] = _hash(target)
            operation = installer["operation"](target, installer["digest"](source), Path(name), old, True)
            if operation in ("toevoegen", "bijwerken"):
                changed.append(name)
            elif operation == "eigen instellingen bewaren":
                preserved.append(name)
        except (ValueError, OSError):
            conflicts.append(name)
    return dict(changed=changed, preserved=preserved, conflicts=conflicts, versions=versions)


def preview_bundle(config_dir, *, mode="monitor"):
    """List paths and comparison hashes. Do not write to the HA configuration."""
    root = _root(config_dir)
    with _package() as package:
        return _inspect(root, package, mode)


def _sync_directory(path):
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _durable(path, data):
    with path.open("xb") as output:
        output.write(data)
        output.flush()
        os.fsync(output.fileno())


def _discard(pending):
    # A crash during deletion must not leave a partially deleted live journal.
    with tempfile.TemporaryDirectory(dir=pending.parent, prefix="done-") as raw:
        os.replace(pending, Path(raw) / "finished")
        _sync_directory(pending.parent)


def _restore(root, pending, names, installer):
    if not pending.exists():
        return
    if _link(pending) or not pending.is_dir():
        raise ValueError("Ongeldige herstelmap voor het Marktplaatspakket.")
    # At that point every asset existed before configuration registration began.
    if not _file(pending, "complete").exists():
        entries = json.loads(_file(pending, "files.json").read_bytes())
        conflicts = []
        for index, (name, before, after) in reversed(list(enumerate(entries))):
            if name not in names:
                raise ValueError("Onbekend pad in het hersteloverzicht.")
            try:
                target = _file(root, name)
                current = _hash(target)
            except (ValueError, OSError):
                conflicts.append(name)
                continue
            if current == before:
                continue
            if current != after:
                conflicts.append(name)
                continue
            if before is None:
                target.unlink()
            else:
                source = _file(pending, str(index))
                if _hash(source) != before:
                    raise ValueError(f"Herstelkopie voor {name} is onvolledig.")
                installer["publish"](source, target, "bijwerken")
            _sync_directory(target.parent)
        if conflicts:
            review = Path(tempfile.mkdtemp(dir=pending.parent, prefix="controle-"))
            os.rename(pending, review / "journal")
            _sync_directory(review.parent)
            raise ValueError("Externe wijzigingen behouden in " + ", ".join(conflicts)
                             + f". Herstelkopie: {WORK}/{review.name}.")
    _discard(pending)


def _commit(root, work, package, plan, after_install):
    payload, names, _, installer, _ = package
    pending = _path(work, "pending")
    entries = []
    with tempfile.TemporaryDirectory(dir=work, prefix="stage-") as raw:
        stage = Path(raw) / "pending"
        stage.mkdir(mode=0o700)
        for i, name in enumerate(plan["changed"]):
            target = _file(root, name)
            before = plan["versions"][name]
            if before is not None:
                _durable(stage / str(i), target.read_bytes())
                if _hash(stage / str(i)) != before:
                    raise ValueError(f"{name} is intussen gewijzigd.")
            entries.append((name, before, _hash(payload / name)))
        _durable(stage / "files.json", json.dumps(entries).encode())
        _sync_directory(stage)
        os.rename(stage, pending)
        _sync_directory(work)
    try:
        for name, before, after in entries:
            target = _file(root, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            if _hash(_file(root, name)) != before:
                raise ValueError(f"{name} is intussen gewijzigd.")
            installer["publish"](payload / name, target, "bijwerken" if before is not None else "toevoegen")
            if _hash(_file(root, name)) != after:
                raise ValueError(f"{name} kon niet volledig worden geplaatst.")
            _sync_directory(target.parent)
        _durable(pending / "complete", b"")
        _sync_directory(pending)
        if after_install is not None:
            after_install()
    except BaseException:
        (pending / "complete").unlink(missing_ok=True)
        _sync_directory(pending)
        _restore(root, pending, names, installer)
        raise
    try:
        _discard(pending)
    except OSError:
        # Both the asset and configuration commits succeeded. The complete
        # marker lets a later installation retry housekeeping without rollback.
        logging.getLogger(__name__).warning("Opruimen van het voltooide installatieoverzicht wordt opnieuw geprobeerd.")


def install_bundle(config_dir, *, mode="monitor", expected=None, after_install=None):
    """Install the reviewed mode; run optional config registration only after every asset exists."""
    root = _root(config_dir)
    work = _path(root, WORK)
    with _package() as package:
        manager = runpy.run_path(str(package[0] / "driver/beheer.py"))
        with manager["lock"](work):
            _restore(root, _path(work, "pending"), package[1], package[3])
            plan = _inspect(root, package, mode)
            if plan["conflicts"]:
                raise ValueError("Controleer de afwijkende bestanden: " + ", ".join(plan["conflicts"]))
            if expected is not None and expected != plan["versions"]:
                raise ValueError("De bestanden zijn gewijzigd sinds de controle. Bekijk het nieuwe overzicht.")
            if plan["changed"]:
                _commit(root, work, package, plan, after_install)
            elif after_install is not None:
                after_install()
            return plan


def driver_manager(package, *, nl=False):
    """Load a fixed, bundled manager. Never import files from the active driver."""
    folder = "driver/nl" if nl else "driver"
    return runpy.run_path(str(package[0] / folder / "beheer.py"))


def check_guarded_driver(config_dir, *, running=False):
    """Identify a supported installed driver. Any unrecognized tree is left untouched."""
    root = _root(config_dir)
    with _package(running=running) as package:
        # The NL catalogue includes all supported predecessors, with exact tree hashes.
        manager = driver_manager(package, nl=True)
        _path(root, f"custom_components/{DRIVER}")
        return manager["apply"](root, "check", preview_recovery=True)[0]


def install_guarded_driver(config_dir, *, expected=None, restore_token=None, nl=True):
    """Explicit driver action, independent of monitoring and package registration."""
    root = _root(config_dir)
    work = _path(root, WORK)
    with _package() as package:
        if nl and expected is None:
            raise ValueError("Controleer de huidige driver voordat je overstapt.")
        manager = driver_manager(package, nl=nl or bool(restore_token))
        with manager["lock"](work):
            _path(root, f"custom_components/{DRIVER}")
            return manager["apply"](root, "restore" if restore_token else "install",
                                    restore_token, expected=expected)
