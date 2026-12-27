"""Register only VitaPower's HA packages and sidebar dashboard, retaining source YAML."""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import stat
import tempfile
from zipfile import ZipFile

import yaml
from yaml.nodes import MappingNode, ScalarNode, SequenceNode

CONFIG = "configuration.yaml"
SLUG = "vitapower-accu"
DASHBOARD = {"guided": "vitapower-dashboard.yaml", "monitor": "vitapower-monitor.yaml"}
MODULE = "/local/vitapower-plan-card.js"
PACKAGES = tuple("vitapower_" + item for item in ("control", "meters", "nordpool", "planner", "prices", "tibber"))
YAML = "tag:yaml.org,2002:"


class ConfigConflict(ValueError):
    """Owner intervention required; error messages must never expose a YAML value."""


def _regular(root, relative):
    path = root / relative
    if not relative or Path(relative).is_absolute() or ".." in Path(relative).parts:
        raise ConfigConflict("Het pakketpad moet binnen de Home Assistant-configuratiemap liggen.")
    for part in (path, *path.parents):
        if part == root:
            break
        if part.is_symlink():
            raise ConfigConflict("Een configuratiepad is een symbolische koppeling. Controleer de configuratie handmatig.")
    return path


def _read(root, name):
    path = _regular(root, name)
    if not path.exists():
        return None
    if not path.is_file():
        raise ConfigConflict("Een configuratiebestand heeft een onverwacht bestandstype.")
    return path.read_bytes()


def _mapping(node, label):
    if not isinstance(node, MappingNode) or node.tag != YAML + "map":
        raise ConfigConflict(f"{label} gebruikt een aparte include of complexe YAML-indeling. Controleer dit onderdeel handmatig.")
    result = {}
    for key, value in node.value:
        if not isinstance(key, ScalarNode) or key.tag != YAML + "str" or key.value in result:
            raise ConfigConflict(f"{label} bevat dubbele, samengevoegde of complexe sleutels.")
        result[key.value] = (key, value)
    return result


def _tree(text):
    try:
        for token in yaml.scan(text, Loader=yaml.SafeLoader):
            if isinstance(token, (yaml.tokens.AnchorToken, yaml.tokens.AliasToken, yaml.tokens.DocumentEndToken)):
                raise ConfigConflict("De YAML gebruikt ankers, aliassen of een documentafsluiting. Voeg de VitaPower-instellingen handmatig samen.")
        return yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError:
        raise ConfigConflict("De YAML kan niet veilig worden gelezen. Controleer de indeling.") from None


def _lookup(text, path):
    tree = _tree(text)
    parent_key = None
    for depth, name in enumerate(path):
        if tree is None or tree.tag == YAML + "null":
            return None, None
        item = _mapping(tree, ".".join(path[:depth]) or CONFIG).get(name)
        if item is None:
            return None, None
        parent_key, tree = item
    return parent_key, tree


def _insert(text, key, node, contents, sequence=False):
    """Insert a YAML block without serializing unrelated YAML, comments or HA tags."""
    newline = "\r\n" if "\r\n" in text else "\n"
    if key is None:  # The root is empty or a plain block mapping.
        if node is not None and node.tag == YAML + "null":
            text = text[:node.start_mark.index] + text[node.end_mark.index:]
        elif node is not None and node.flow_style:
            if node.value:
                raise ConfigConflict("De hoofdconfiguratie gebruikt een inline-indeling. Voeg de instellingen handmatig samen.")
            text = text[:node.start_mark.index] + text[node.end_mark.index:]
        return text + (newline if text and not text.endswith("\n") else "") + contents.replace("\n", newline) + newline
    if node.tag == YAML + "null" or (node.flow_style and not node.value):
        # Empty values such as 'frontend: {}  # note' can become a block.
        if node.start_mark.line != key.start_mark.line and node.start_mark.index != node.end_mark.index:
            raise ConfigConflict("Deze lege YAML-waarde heeft een afwijkende inspringing.")
        start, end = node.start_mark.index, node.end_mark.index
        text = text[:start] + text[end:]
        indent = key.start_mark.column + 2
    elif node.flow_style:
        raise ConfigConflict("Deze bestaande inline YAML-collectie moet handmatig worden aangevuld.")
    else:
        if sequence:
            # A sequence may use '- item' aligned with the property, or indented.
            indent = node.start_mark.column
        else:
            indent = node.value[0][0].start_mark.column
    index = text.find("\n", key.start_mark.index)
    if index < 0:
        text += newline
        index = len(text)
    else:
        index += 1
    addition = "".join(" " * indent + line + newline for line in contents.splitlines())
    return text[:index] + addition + text[index:]


def _add(text, path, contents):
    # Insert at the first missing parent, generating only the necessary new subtree.
    for i in range(len(path) + 1):
        parent_path = path[:i]
        key, node = _lookup(text, parent_path)
        if node is None and i:
            raise ConfigConflict("De bovenliggende YAML-structuur kon niet worden gevonden.")
        children = {} if node is None or node.tag == YAML + "null" else _mapping(node, ".".join(parent_path) or CONFIG)
        if i == len(path) or path[i] not in children:
            for name in reversed(path[i:]):
                contents = name + ":\n" + "\n".join("  " + line for line in contents.splitlines())
            return _insert(text, key, node, contents)
    raise AssertionError("unreachable")


def _register_dashboard(text, mode):
    _, node = _lookup(text, ("lovelace", "dashboards", SLUG))
    if node is None:
        return _add(text, ("lovelace", "dashboards"), (
            f"{SLUG}:\n  mode: yaml\n  title: VitaPower\n  icon: mdi:home-battery\n"
            f"  show_in_sidebar: true\n  filename: {DASHBOARD[mode]}"
        ))
    existing = _mapping(node, SLUG)
    kind = existing.get("mode", (None, None))[1]
    filename = existing.get("filename", (None, None))[1]
    if (kind is None or kind.tag != YAML + "str" or kind.value != "yaml" or
            filename is None or filename.tag != YAML + "str" or filename.value not in DASHBOARD.values()):
        raise ConfigConflict("Een ander dashboard gebruikt al het pad vitapower-accu. Kies eerst een ander pad voor dat dashboard.")
    if mode == "guided" and filename.value == DASHBOARD["monitor"]:
        return text[:filename.start_mark.index] + DASHBOARD[mode] + text[filename.end_mark.index:]
    return text


def _module_revision():
    # Preview the bytes the wizard will install, even when an older copy is still live.
    with ZipFile(Path(__file__).with_name("bundle.zip")) as archive:
        return sha256(archive.read("payload/www/vitapower-plan-card.js")).hexdigest()[:16]


def _versioned_module(url, revision):
    base, fragment_mark, fragment = url.partition("#")
    path, _, query = base.partition("?")
    if path != MODULE:
        return None
    params = [p for p in query.split("&") if p and p.partition("=")[0] != "vp_rev"]
    params.append("vp_rev=" + revision)
    return path + "?" + "&".join(params) + fragment_mark + fragment


def _register_module(text, revision=None):
    key, node = _lookup(text, ("frontend", "extra_module_url"))
    if revision is None:
        revision = _module_revision()
    url = _versioned_module(MODULE, revision)
    if node is None:
        return _add(text, ("frontend",), "extra_module_url:\n  - " + url)
    scalar = isinstance(node, ScalarNode) and node.tag == YAML + "str" and node.start_mark.line == node.end_mark.line
    if not scalar and node.tag != YAML + "null" and not (isinstance(node, SequenceNode) and node.tag == YAML + "seq"):
        raise ConfigConflict("frontend.extra_module_url gebruikt een andere indeling. Voeg de VitaPower-module toe aan de bestaande lijst.")
    found = False
    items = node.value if isinstance(node, SequenceNode) else [node]
    for item in reversed(items):
        if not isinstance(item, ScalarNode) or item.tag != YAML + "str":
            continue
        updated = _versioned_module(item.value, revision)
        if updated is None:
            continue
        found = True
        if updated != item.value:
            if item.start_mark.line != item.end_mark.line:
                raise ConfigConflict("De VitaPower-module in frontend.extra_module_url moet op één regel staan.")
            # Quote only this scalar; leave other modules, YAML comments and line endings intact.
            quoted = json.dumps(updated, ensure_ascii=False)
            text = text[:item.start_mark.index] + quoted + text[item.end_mark.index:]
    if found:
        return text
    if scalar:
        modules = json.dumps([node.value, url], ensure_ascii=False)
        return text[:node.start_mark.index] + modules + text[node.end_mark.index:]
    return _insert(text, key, node, "- " + url, sequence=True)


def module_revision_change(before, after, previous, revision):
    """Prove the complete config diff is an existing card's cache key only."""
    if not before or not after or before == after or not previous or previous == revision:
        return None
    text = before.decode("utf-8-sig")
    _, node = _lookup(text, ("frontend", "extra_module_url"))
    items = node.value if isinstance(node, SequenceNode) else [node]
    urls = [item.value for item in items if isinstance(item, ScalarNode) and item.tag == YAML + "str"
            and _versioned_module(item.value, revision) is not None]
    if len(urls) != 1:
        return None
    old = urls[0]
    if parse_qs(urlsplit(old).query, keep_blank_values=True).get("vp_rev") != [previous]:
        return None
    # Registration can quote the original scalar. Preserve all other bytes,
    # including custom URL options, surrounding comments and any UTF-8 BOM.
    prefix = b"\xef\xbb\xbf" if before.startswith(b"\xef\xbb\xbf") else b""
    if prefix + _register_module(text, revision).encode() != after:
        return None
    return old, _versioned_module(old, revision), previous, revision


def _relative_include(source, parent):
    # JSON quoted scalars are also valid YAML double-quoted scalars.
    relative = Path(os.path.relpath(source, parent)).as_posix()
    return "!include " + json.dumps(relative, ensure_ascii=False)


def _includes(node, target, parent):
    return (isinstance(node, ScalarNode) and node.tag == "!include" and
            (parent / node.value).resolve() == target.resolve())


def _external_packages(root, directory_node):
    folder = _regular(root, directory_node.value)
    if folder == root or not folder.is_dir():
        raise ConfigConflict("De bestaande pakketmap moet een afzonderlijke, bestaande map binnen de configuratiemap zijn.")
    named = directory_node.tag == "!include_dir_named"
    sources = root / "packages"
    if not named and (sources == folder or sources.is_relative_to(folder)):
        raise ConfigConflict("!include_dir_merge_named omvat de VitaPower-bronmap packages. Deze structuur vereist handmatige pakketregistratie.")
    planned = {}
    # For merge_named each file contains explicitly named top-level packages.
    # For dir_named HA uses the basename even for nested files.
    available = {}
    source_names = {(sources / (pkg + ".yaml")).resolve(): pkg for pkg in PACKAGES}
    for base, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        if any((Path(base) / d).is_symlink() for d in dirs):
            raise ConfigConflict("De pakketmap bevat een symbolische koppeling. Controleer de registratie handmatig.")
        for name in files:
            if name.startswith(".") or not name.endswith(".yaml"):
                continue
            path = Path(base) / name
            relative = path.relative_to(root).as_posix()
            if named:
                # A pre-existing manual registration can use a different filename.
                # Only a top-level !include can itself be an alias for our source.
                source = _read(root, relative).decode("utf-8-sig")
                first = next((line.strip() for line in source.splitlines() if line.strip()
                              and not line.lstrip().startswith(("#", "---", "%"))), "")
                node = _tree(source) if first.startswith("!include") else None
                entries = [(path.stem, node)]
            else:
                tree = _tree(_read(root, relative).decode("utf-8-sig"))
                mapping = _mapping(tree, "De bestaande pakketmap") if tree is not None else {}
                entries = [(key, value) for key, (_, value) in mapping.items()]
            for pkg, node in entries:
                if pkg in PACKAGES:
                    available.setdefault(pkg, []).append((path, node))
                if isinstance(node, ScalarNode) and node.tag == "!include":
                    alias = source_names.get((path.parent / node.value).resolve())
                    if alias and alias != pkg:
                        available.setdefault(alias, []).append((path, node))
    missing = []
    for pkg in PACKAGES:
        src = sources / (pkg + ".yaml")
        existing = available.get(pkg, [])
        if len(existing) > 1:
            raise ConfigConflict("Een VitaPower-pakketnaam bestaat meerdere keren in de bestaande pakketmap.")
        if existing:
            path, node = existing[0]
            if named and path == src:
                _regular(root, path.relative_to(root).as_posix())
                continue
            if not _includes(node, src, path.parent):
                raise ConfigConflict("Een eigen pakket gebruikt al een VitaPower-pakketnaam. De installatie heeft dit bestand behouden.")
            if named and src.is_relative_to(folder):
                raise ConfigConflict("De pakketmap zou hetzelfde VitaPower-bestand tweemaal laden. Controleer de bestaande verwijzing.")
        elif named and src.is_relative_to(folder):
            continue  # The bundle will install this file directly in HA's include tree.
        else:
            missing.append(pkg)
    if named:
        for pkg in missing:
            name = (folder / f"{pkg}.yaml").relative_to(root).as_posix()
            planned[name] = (_relative_include(sources / f"{pkg}.yaml", folder) + "\n").encode()
    elif missing:
        name = (folder / "vitapower_marketplace.yaml").relative_to(root).as_posix()
        if _read(root, name) is not None:
            raise ConfigConflict("Het bestaande VitaPower-verwijsbestand is onvolledig. Controleer het eerst.")
        rows = [f"{pkg}: {_relative_include(sources / (pkg + '.yaml'), folder)}" for pkg in missing]
        planned[name] = ("\n".join(rows) + "\n").encode()
    return planned


def _register_packages(root, text):
    path = ("homeassistant", "packages")
    _, node = _lookup(text, path)
    if isinstance(node, ScalarNode) and node.tag in ("!include_dir_named", "!include_dir_merge_named"):
        # The standard path can be absent before the bundle has been installed.
        if node.tag == "!include_dir_named" and _regular(root, node.value) == root/"packages" and not (root/"packages").exists():
            return text, {}
        return text, _external_packages(root, node)
    packages = _mapping(node, "homeassistant.packages") if node and node.tag != YAML + "null" else {}
    missing = []
    for name in PACKAGES:
        target = root / "packages" / (name + ".yaml")
        registered = sum(_includes(other, target, root) for _, other in packages.values())
        if registered > 1:
            raise ConfigConflict("De bestaande configuratie laadt hetzelfde VitaPower-pakket meerdere keren.")
        if name in packages:
            if not _includes(packages[name][1], target, root):
                raise ConfigConflict("Een bestaand pakket gebruikt al een VitaPower-pakketnaam.")
        else:
            if registered:
                continue  # A previous manual install registered this file under a different name.
            missing.append(name + ": " + _relative_include(target, root))
    return (_add(text, path, "\n".join(missing)) if missing else text), {}


def _storage_dashboard(root):
    raw = _read(root, ".storage/lovelace_dashboards")
    if raw is None:
        return
    try:
        entries = json.loads(raw)["data"]["items"]
        if not isinstance(entries, list) or not all(isinstance(row, dict) for row in entries):
            raise ValueError
        if any(row.get("url_path") == SLUG for row in entries):
            raise ConfigConflict("Een bestaand dashboard uit de gebruikersinterface gebruikt al het pad vitapower-accu.")
    except (KeyError, TypeError, ValueError) as err:
        if isinstance(err, ConfigConflict):
            raise
        raise ConfigConflict("De bestaande dashboardregistratie kan niet veilig worden gecontroleerd.") from None


def _digest(raw):
    return sha256(raw).hexdigest() if raw is not None else None


def _prepare(root, mode):
    if mode not in DASHBOARD:
        raise ValueError("Onbekende installatiemodus.")
    _storage_dashboard(root)
    original = _read(root, CONFIG)
    data = original or b""
    try:
        text = data.decode("utf-8-sig")
        text = _register_dashboard(text, mode)
        files = {}
        if mode == "guided":
            text, files = _register_packages(root, text)
            text = _register_module(text)
        _tree(text)  # reject any unexpected structural result before writing
    except UnicodeError:
        raise ConfigConflict("De configuratie bevat een bestand zonder UTF-8-codering.") from None
    files[CONFIG] = (b"\xef\xbb\xbf" if data.startswith(b"\xef\xbb\xbf") else b"") + text.encode()
    before = {name: _read(root, name) for name in files}
    plan = {"mode": mode, "changed": [n for n in files if before[n] != files[n]],
            "versions": {n: _digest(v) for n, v in before.items()},
            "desired": {n: _digest(v) for n, v in files.items()}}
    return plan, files


def prepare_config(config_dir: Path, *, mode="guided"):
    """Preview registration. Returned data contains only relative names and hashes."""
    return _prepare(Path(config_dir).resolve(strict=True), mode)[0]


def _sync_directory(directory):
    if os.name == "nt":
        return
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def _locked(root):
    path = _regular(root, ".vitapower-marketplace-config.lock")
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _stage(directory, raw, mode=0o600):
    fd, name = tempfile.mkstemp(dir=directory, prefix=".vitapower-")
    path = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            if os.name != "nt":
                os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        return path
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def apply_config(config_dir: Path, plan):
    """Recheck preview and atomically replace the main file after any include stubs."""
    root = Path(config_dir).resolve(strict=True)
    with _locked(root):
        current, files = _prepare(root, plan["mode"])
        if not current["changed"]:
            if all(_digest(_read(root, n)) == wanted for n, wanted in plan["desired"].items()):
                return {"changed": [], "backups": []}
            raise ConfigConflict("De configuratie is sinds het overzicht gewijzigd. Open het overzicht opnieuw.")
        if current != plan:
            raise ConfigConflict("De configuratie is sinds het overzicht gewijzigd. Open het overzicht opnieuw.")
        backups = []
        created = []
        committed = False
        try:
            for name in current["changed"]:
                dest = _regular(root, name)
                raw = _read(root, name)
                if _digest(raw) != plan["versions"][name]:
                    raise ConfigConflict("De configuratie is tijdens het opslaan gewijzigd. Controleer het overzicht opnieuw.")
                if raw is not None and name != CONFIG:
                    raise ConfigConflict("Een verwijsbestand bestaat inmiddels. Controleer het overzicht opnieuw.")
                mode = stat.S_IMODE(dest.stat().st_mode) if raw is not None else 0o600
                temp = _stage(dest.parent, files[name], mode)
                try:
                    if raw is None:
                        # Windows rename refuses an existing target. POSIX rename
                        # replaces one, so publish our complete inode with link.
                        if os.name == "nt":
                            os.rename(temp, dest)
                        else:
                            os.link(temp, dest)
                        created.append(name)
                    else:
                        backupdir = _regular(root, ".vitapower-config-backups")
                        backupdir.mkdir(mode=0o700, exist_ok=True)
                        backup = _stage(backupdir, raw)
                        backups.append(backup.relative_to(root).as_posix())
                        _sync_directory(backupdir)
                        if _read(root, name) != raw:
                            raise ConfigConflict("De configuratie is tijdens het opslaan gewijzigd.")
                        os.replace(temp, dest)
                    if name == CONFIG:
                        committed = True
                    _sync_directory(dest.parent)
                finally:
                    temp.unlink(missing_ok=True)
        except BaseException as err:
            if committed:
                if not isinstance(err, OSError):
                    raise
                # The live document now references the bundle. Rolling its
                # assets back would break HA even though registration succeeded.
                return {"changed": current["changed"], "backups": backups,
                        "warnings": ["De configuratie is geplaatst. Controleer de opslag en de configuratie vóór de Core-herstart."]}
            for name in reversed(created):
                if _read(root, name) == files[name]:
                    (root/name).unlink()
                    _sync_directory((root/name).parent)
            raise
        return {"changed": current["changed"], "backups": backups}

