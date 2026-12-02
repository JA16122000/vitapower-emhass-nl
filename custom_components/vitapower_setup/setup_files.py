"""Read, preview and commit the wizard's local configuration. Run in an executor."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
from urllib.parse import urlsplit

import yaml

METERS = "vitapower/meters.yaml"
HARDWARE = "vitapower/hardware.yaml"
PROFILES = "vitapower/prijsbronnen.yaml"
MARKET = "vitapower/marktcontract.yaml"
TIBBER = "vitapower/tibber.yaml"
TIBBER_ADAPTER = "packages/vitapower_tibber.yaml"
SUPPLIERS = "vitapower/leveranciers.yaml"
EXAMPLE = "planner/config.example.json"
PLANNER = "planner/config.json"
PENDING = ".vitapower-setup-pending"
PROFILE_HOLD = ".vitapower-profile-change"
WRITABLE = frozenset((METERS, HARDWARE, PROFILES, MARKET, TIBBER, PLANNER))

# Rated single-inverter profiles. The plug cap is a software limit in both directions.
INSTALLATION_PROFILES = {
    f"{connection}_{kwh}": (kwh * 1000, 800 if connection == "plug" else 2000 if kwh == 4 else 3680)
    for connection in ("plug", "fixed") for kwh in (4, 8, 12, 16)
}

FUSE_RATINGS = (16, 20, 25, 32, 35, 40, 50, 63)
INSTALLATION_PROFILES.update({
    f"{base}@{phase}-{amps}": spec
    for base, spec in INSTALLATION_PROFILES.items()
    for phase in ("single", "L1", "L2", "L3") for amps in FUSE_RATINGS
})



class ConfigConflict(ValueError):
    """A local change or unsupported file needs the owner's attention."""


def _path(root, name):
    dest = root / name
    if dest.is_symlink() or dest.parent.is_symlink() or (dest.exists() and not dest.is_file()):
        raise ConfigConflict(f"Gebruik een gewoon configuratiebestand voor {name}.")
    return dest


def _bytes(root, name):
    path = _path(root, name)
    try:
        return path.read_bytes() if path.exists() else None
    except OSError:
        raise ConfigConflict(f"Kan {name} niet lezen.") from None


class _Loader(yaml.SafeLoader):
    """Reject duplicate keys so old settings cannot disappear on a round trip."""


def _unique_mapping(loader, node):
    pairs = loader.construct_pairs(node, deep=True)
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


_Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping)


def _parse(raw, name):
    if raw is None:
        raise ConfigConflict(f"Bestand ontbreekt: {name}. Plaats eerst de pakketbestanden.")
    try:
        value = json.loads(raw) if name.endswith(".json") else yaml.load(raw, Loader=_Loader)
        if not isinstance(value, list if name == SUPPLIERS else dict):
            raise ValueError("unexpected structure")
        return value
    except (ValueError, TypeError, yaml.YAMLError):
        # Parser exceptions can contain the input line, including a token.
        raise ConfigConflict(f"Controleer de indeling van {name}. Het bestand is niet aangepast.") from None


def _tibber_reader(data):
    """Older manually configured packages can use an inline account unrelated to the wizard."""
    if data is None:
        return False
    try:
        doc = yaml.compose(data)
        blocks = next(node.value for key, node in doc.value if key.value == "template")
        return any(key.value == "variables" and value.tag == "!include" and
                   value.value == "../vitapower/tibber.yaml" for block in blocks for key, value in block.value)
    except (AttributeError, TypeError, ValueError, StopIteration, yaml.YAMLError):
        return False


def _merge(old, changes):
    merged = deepcopy(old)
    for key, val in changes.items():
        if isinstance(val, dict) and isinstance(old.get(key), dict):
            merged[key] = _merge(old[key], val)
        else:
            merged[key] = deepcopy(val)
    return merged


def _version(data):
    return sha256(data).hexdigest() if data is not None else None


def _dump_yaml(value):
    return yaml.safe_dump(value, sort_keys=False, allow_unicode=True, width=150)


def _yaml_change(raw, old, new, name):
    # Replace only changed top-level blocks. Unrelated supplier profiles, examples
    # and their comments keep their original spelling. Validate the final document.
    source = raw.decode("utf-8")
    tree = yaml.compose(source)
    if tree.flow_style or any(isinstance(t, (yaml.tokens.AnchorToken, yaml.tokens.AliasToken))
                              for t in yaml.scan(source)):
        raise ConfigConflict(f"Het bestand {name} heeft eigen inline-indeling of YAML-ankers. Bewerk dit bestand handmatig.")

    def value_end(node):
        if isinstance(node, yaml.nodes.MappingNode) and node.value and not node.flow_style:
            return value_end(node.value[-1][1])
        if isinstance(node, yaml.nodes.SequenceNode) and node.value and not node.flow_style:
            return value_end(node.value[-1])
        return node.end_mark.index

    # A block value can extend until the next key. Use the *last value* rather
    # than the block end to keep following comments and documentation intact.
    for key_node, val_node in reversed(tree.value):
        key = key_node.value
        if key not in new or new[key] != old[key]:
            start, end = key_node.start_mark.index, value_end(val_node)
            fragment = _dump_yaml({key: new[key]}).rstrip("\n") if key in new else ""
            source = source[:start] + fragment + source[end:]
    added = {key: val for key, val in new.items() if key not in old}
    if added:
        source = source.rstrip("\n") + "\n\n" + _dump_yaml(added)
    if not new:
        source = source.rstrip("\n") + "\n{}\n"
    encoded = source.encode()
    if _parse(encoded, name) != new:
        raise ConfigConflict(f"Controleer de eigen YAML-indeling van {name}.")
    return encoded


def _sync_dir(path):
    desc = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(desc)
    finally:
        os.close(desc)


def _write_private(path, data, mode=0o600):
    # Stage in the destination directory so replace stays atomic across mounts.
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".vp-change-", delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
        _sync_dir(path.parent)
    finally:
        temp.unlink(missing_ok=True)


def _discard(root, pending):
    # Rename the completed journal out of the recovery path before deleting it.
    with tempfile.TemporaryDirectory(prefix=".vp-done-", dir=root) as temp:
        os.replace(pending, Path(temp) / "journal")
        _sync_dir(root)


def _recover(root):
    pending = root / PENDING
    if not pending.exists() and not pending.is_symlink():
        return
    if pending.is_symlink() or not pending.is_dir():
        raise ConfigConflict("Controleer de map voor configuratieherstel.")
    try:
        entries = json.loads((pending / "manifest.json").read_bytes())
        conflicts = []
        for i, entry in reversed(list(enumerate(entries))):
            name = entry["file"]
            if name not in WRITABLE:
                raise ValueError("invalid journal")
            current = _version(_bytes(root, name))
            if current == entry["before"]:
                continue
            if current != entry["after"]:
                conflicts.append(name)
                continue  # Never roll back an edit from a different writer.
            dest = _path(root, name)
            if entry["before"] is None:
                dest.unlink()
                _sync_dir(dest.parent)
            else:
                old = (pending / str(i)).read_bytes()
                if _version(old) != entry["before"]:
                    raise ValueError("invalid backup")
                _write_private(dest, old, entry["mode"])
        if conflicts:
            review = Path(tempfile.mkdtemp(prefix=".vp-review-", dir=root))
            os.replace(pending, review / "journal")
            _sync_dir(root)
            raise ConfigConflict("Externe wijziging behouden in " + ", ".join(conflicts)
                                 + f". Eerdere bestanden staan privé in {review.name}.")
        _discard(root, pending)
    except (OSError, KeyError, TypeError, ValueError) as err:
        if isinstance(err, ConfigConflict):
            raise
        raise ConfigConflict(f"Controleer het configuratieherstel in {PENDING}.") from None


@contextmanager
def _locked(config_dir):
    root = Path(config_dir).resolve(strict=True)
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        _recover(root)
        yield root
    finally:
        os.close(descriptor)


def _safe_url(value):
    try:
        u = urlsplit(value)
        return u.scheme in ("http", "https") and bool(u.hostname) and u.username is None and not u.query and not u.fragment
    except (TypeError, ValueError, AttributeError):
        return False


def _has_credential(value):
    return isinstance(value, str) and bool(value.strip()) and not value.startswith("VUL_")


def read_settings(config_dir):
    """Read settings for the HA form; bearer credentials are represented by flags."""
    with _locked(config_dir) as root:
        missing, warnings = [], []
        def read(name, fallback=None):
            try:
                data = _bytes(root, name)
                if data is None:
                    if name != PLANNER:
                        missing.append(name)
                    return fallback
                return _parse(data, name)
            except ConfigConflict:
                warnings.append(f"Controleer de indeling van {name}.")
                return fallback

        sample = read(EXAMPLE, {})
        planner = read(PLANNER, {})
        flags = {"has_" + k: _has_credential(planner.get(k)) for k in ("ha_token", "emhass_token")}
        # Only known schema keys enter the flow. Never echo private credentials,
        # even when a previous installation put them in a URL or in extra keys.
        data = _merge(sample, planner)
        safe_planner = {k: data[k] for k in ("ha_url", "emhass_url", "additional_load_entities") if k in data}
        for section, keys in (
            ("model", ("installation_profile", "capacity_wh", "charge_w", "discharge_w", "grid_w", "soc_min", "soc_max",
                       "charge_efficiency", "discharge_efficiency", "use_control_limits")),
            ("load", ("mode", "history_entity", "entity", "hourly_w", "cooking_hours", "history_method")),
            ("pv", ("mode", "entity", "config_entry", "entities")),
            ("export_price", ("mode", "entity", "eur_kwh", "attribute", "start_field", "end_field", "price_field",
                              "scale_to_eur_kwh", "daylight_positive_fraction", "add_eur_kwh_by_year")),
        ):
            group = data.get(section, {})
            if isinstance(group, dict):
                safe_planner[section] = {k: group[k] for k in keys if k in group}
        for k in ("ha_url", "emhass_url"):
            if k in safe_planner and not _safe_url(safe_planner[k]):
                safe_planner[k] = ""
        def rows(value, keys, name):
            # An incomplete hand-edited profile should still allow the status-only flow.
            if not isinstance(value, dict) or any(not isinstance(row, dict) for row in value.values()):
                warnings.append(f"Controleer de profielen in {name}.")
                return {}
            return {label: {k: row[k] for k in keys if k in row} for label, row in value.items()}

        market = read(MARKET, {})
        market_fields = ("confirmed", "resolution_minutes", "valid_from", "valid_through", "vat_percent",
                         "purchase_fee_ex_vat_eur_kwh", "energy_tax_ex_vat_eur_kwh")
        price_fields = ("entity", "attribute", "start", "end", "price", "unit", "extra", "interval_minutes")
        hardware_fields = ("installation_profile", "writer_number", "writer_select", "remote_option", "release_option", "remote_active",
                           "inverter_voltage", "charge_limit", "discharge_limit", "charge_ac_limit", "discharge_ac_limit",
                           "soc_min", "soc_max", "battery_fault", "battery_warning", "inverter_fault", "system_fault")
        hw = read(HARDWARE, {})
        # Only explicitly saved values in both files can authorize a physical profile.
        # Fields inherited from config.example.json remain suitable for simulations.
        stored_model = planner.get("model")
        # The example can suggest planning values. Only a saved choice selects an installation route.
        if not isinstance(stored_model, dict) or "installation_profile" not in stored_model:
            safe_planner.get("model", {}).pop("installation_profile", None)
        profile = hw.get("installation_profile")
        profile_pending = _path(root, PROFILE_HOLD).exists()
        confirmed_profile = (profile if not profile_pending and isinstance(profile, str)
                             and profile in INSTALLATION_PROFILES and isinstance(stored_model, dict)
                             and stored_model.get("installation_profile") == profile else None)
        tibber = read(TIBBER, {})
        try:
            adapter = _bytes(root, TIBBER_ADAPTER)
            if adapter is not None and not _tibber_reader(adapter):
                warnings.append("De bestaande Tibber-adapter gebruikt een eigen woningconfiguratie. "
                                "Vergelijk packages/vitapower_tibber.yaml met de meegeleverde adapter.")
        except ConfigConflict:
            warnings.append(f"Controleer {TIBBER_ADAPTER}.")
        return {
            "confirmed_profile": confirmed_profile, "profile_change_pending": profile_pending,
            "meters": rows(read(METERS, {}), ("entity", "polarity"), METERS),
            "hardware": {key: hw[key] for key in hardware_fields if key in hw},
            "price_profiles": rows(read(PROFILES, {}), price_fields, PROFILES),
            "tibber": {key: tibber[key] for key in ("home_name", "price_sensor") if key in tibber},
            "market_contracts": rows(market.get("contracts", {}), market_fields, MARKET),
            "market_config_entry": market.get("config_entry", ""),
            "suppliers": [label for label in read(SUPPLIERS, []) if isinstance(label, str) and label.strip()],
            "planner": safe_planner, **flags,
            "missing_files": missing, "warnings": warnings,
        }


def _prepare(root, settings):
    if settings.get("planning_only"):
        # Recheck under the transaction lock, including after a concurrent physical setup.
        hardware = _parse(_bytes(root, HARDWARE), HARDWARE)
        current = _bytes(root, PLANNER)
        model = _parse(current, PLANNER).get("model", {}) if current is not None else {}
        model_patch = settings.get("planner", {}).get("model", {})
        if (hardware.get("installation_profile") != "monitor_only" or _path(root, PROFILE_HOLD).exists()
                or model.get("installation_profile") not in (None, "monitor_only")
                or "hardware" in settings or "installation_profile" in settings or "installation_profile" in model_patch):
            raise ConfigConflict("Proefplanning vereist het meekijkprofiel; open de installatiehulp opnieuw.")
    changes = {}
    for key, file in (("meters", METERS), ("hardware", HARDWARE), ("tibber", TIBBER), ("planner", PLANNER)):
        if settings.get(key):
            changes[file] = dict(settings[key])

    # One confirmed choice updates both files in the same reviewed transaction.
    profile = settings.get("installation_profile")
    if profile is not None:
        if profile != "monitor_only" and profile not in INSTALLATION_PROFILES:
            raise ConfigConflict("Onbekend VitaPower-installatieprofiel.")
        changes.setdefault(HARDWARE, {})["installation_profile"] = profile
        planner = changes.setdefault(PLANNER, {})
        planner["model"] = dict(planner.get("model", {}), installation_profile=profile)

    market = {}
    if "market_config_entry" in settings:
        market["config_entry"] = settings["market_config_entry"]
    if "price_profile" in settings or "market_contract" in settings:
        supplier = settings.get("supplier")
        if supplier not in _parse(_bytes(root, SUPPLIERS), SUPPLIERS):
            raise ConfigConflict("Kies een leverancier uit de keuzelijst.")
        if "price_profile" in settings:
            changes[PROFILES] = {supplier: settings["price_profile"]}
        if "market_contract" in settings:
            market["contracts"] = {supplier: settings["market_contract"]}
    if market:
        changes[MARKET] = market

    patches, versions, same = {}, {}, []
    if TIBBER in changes:
        adapter = _bytes(root, TIBBER_ADAPTER)
        versions[TIBBER_ADAPTER] = _version(adapter)
        if adapter is not None and not _tibber_reader(adapter):
            raise ConfigConflict("De bestaande Tibber-adapter leest eigen instellingen. Neem de woningsleutel en sensor "
                                 "over in vitapower/tibber.yaml en vergelijk de nieuwe adapter vóór de overstap.")
    for name, patch in changes.items():
        current = _bytes(root, name)
        versions[name] = _version(current)
        if name == PLANNER and current is None:
            example = _bytes(root, EXAMPLE)
            versions[EXAMPLE] = _version(example)
            old = _parse(example, EXAMPLE)
        else:
            old = _parse(current, name)
        if name == PLANNER:
            for k in ("ha_token", "emhass_token"):
                if k in patch and not _has_credential(patch[k]):
                    patch.pop(k)
            for prefix in ("ha", "emhass"):
                url, token = prefix + "_url", prefix + "_token"
                if url not in patch:
                    continue
                if not _safe_url(patch[url]):
                    raise ConfigConflict(f"Controleer {url}. Gebruik een HTTP(S)-adres zonder inloggegevens of query.")
                if (_has_credential(old.get(token)) and patch[url].rstrip("/") != str(old.get(url)).rstrip("/")
                        and not _has_credential(patch.get(token))):
                    raise ConfigConflict(f"Voer bij een nieuw adres voor {url} ook een nieuw token in.")
        new = _merge(old, patch)
        if name == PLANNER and "mode" in patch.get("export_price", {}):
            # The form supplies the complete rate, including deliberately removed years.
            new["export_price"] = deepcopy(patch["export_price"])
        if name == PLANNER and profile in INSTALLATION_PROFILES:
            capacity, ceiling = INSTALLATION_PROFILES[profile]
            model = new["model"]
            model["capacity_wh"] = capacity
            for key in ("charge_w", "discharge_w"):
                value = model.get(key)
                if isinstance(value, bool) or not isinstance(value, (float, int)) or not 0 <= value < float("inf"):
                    raise ConfigConflict(f"Controleer het plannervermogen {key}.")
                model[key] = min(value, ceiling)
        if name == PROFILES:
            # The selected profile is a complete adapter description. When its
            # type changes, fields from the former adapter cannot carry over.
            for supplier, profile in patch.items():
                if profile is None:
                    new.pop(supplier, None)
                else:
                    new[supplier] = profile
        if current is not None and old == new:
            same.append(name)
            continue
        if name == PLANNER:
            encoded = (json.dumps(new, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
        else:
            encoded = _yaml_change(current, old, new, name)
        patches[name] = (current, encoded)
    return patches, versions, same


def preview_settings(config_dir, settings):
    """Return path names and opaque content versions; no credentials or file bodies."""
    with _locked(config_dir) as root:
        patches, versions, same = _prepare(root, settings)
        return {"changed": list(patches), "skipped": same, "versions": versions}


def apply_settings(config_dir, settings, *, expected=None, confirm_profile_change=False):
    """Commit the confirmed group of changes. Recover pending commits on next access."""
    with _locked(config_dir) as root:
        hold = _path(root, PROFILE_HOLD)
        if confirm_profile_change:
            choice = settings.get("installation_profile")
            if not isinstance(choice, str) or (choice != "monitor_only" and choice not in INSTALLATION_PROFILES):
                raise ConfigConflict("Bevestig eerst een geldig installatieprofiel.")
            # This latch survives failed writes, conflict recovery and restarts.
            _write_private(hold, b"pending\n")
        patches, versions, same = _prepare(root, settings)
        if expected is not None and expected != versions:
            raise ConfigConflict("Configuratie gewijzigd sinds het voorbeeld. Open een nieuw voorbeeld.")
        if not patches:
            if confirm_profile_change:
                hold.unlink()
                _sync_dir(root)
            return {"changed": [], "skipped": same}
        pending = root / PENDING
        temp = Path(tempfile.mkdtemp(prefix=".vp-prep-", dir=root))
        entries = []
        try:
            for i, (name, (old, new)) in enumerate(patches.items()):
                dest = _path(root, name)
                mode = stat.S_IMODE(dest.stat().st_mode) & 0o777 if old is not None else 0o600
                entries.append({"file": name, "before": _version(old), "after": _version(new), "mode": mode})
                if old is not None:
                    _write_private(temp / str(i), old)
            _write_private(temp / "manifest.json", json.dumps(entries).encode())
            os.replace(temp, pending)
            _sync_dir(root)
            for entry in entries:
                name = entry["file"]
                if _version(_bytes(root, name)) != entry["before"]:
                    raise ConfigConflict(f"{name} is intussen gewijzigd. Controleer de huidige instellingen.")
                _write_private(_path(root, name), patches[name][1], 0o600 if name == PLANNER else entry["mode"])
            _discard(root, pending)
        except (OSError, ValueError):
            _recover(root)
            raise ConfigConflict("Opslaan is onderbroken. Controleer de bestanden en probeer opnieuw.") from None
        finally:
            if temp.exists():
                shutil.rmtree(temp)
        if confirm_profile_change:
            hold.unlink()
            _sync_dir(root)
        return {"changed": list(patches), "skipped": same}
