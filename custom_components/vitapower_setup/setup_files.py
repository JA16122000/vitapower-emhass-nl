"""Inspect manually managed planner files and produce a safe, read-only setup checklist."""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import json
from pathlib import Path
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
    return _unique_pairs(loader.construct_pairs(node, deep=True))


_Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping)


def _unique_pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def _parse(raw, name):
    if raw is None:
        raise ConfigConflict(f"Bestand ontbreekt: {name}. Plaats eerst de pakketbestanden.")
    try:
        value = json.loads(raw, object_pairs_hook=_unique_pairs) if name.endswith(".json") else yaml.load(raw, Loader=_Loader)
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


def _safe_url(value):
    try:
        u = urlsplit(value)
        return u.scheme in ("http", "https") and bool(u.hostname) and u.username is None and not u.query and not u.fragment
    except (TypeError, ValueError, AttributeError):
        return False


def _has_credential(value):
    return isinstance(value, str) and bool(value.strip()) and not value.startswith("VUL_")


def read_settings(config_dir, entry_data=None):
    """Read settings for the HA form; bearer credentials are represented by flags."""
    root = Path(config_dir)
    if (root / PENDING).exists():
        raise ConfigConflict("Er staat nog een oude, onvoltooide wijziging. Controleer eerst je back-up.")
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
    if entry_data is not None:
        driver = entry_data.get("driver")
        if (not isinstance(driver, Mapping) or driver.get("read_only") is not False
                or entry_data.get("read_only") or entry_data.get("installation_mode") != "guided"
                or entry_data.get("confirmed_profile") != confirmed_profile
                or entry_data.get("profile_change_pending") or entry_data.get("release_update_pending")
                or entry_data.get("release_update_resume")):
            confirmed_profile = None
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
        # Never let a planning-only review select a physical profile.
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

    # Both manual files must agree before the choice can be confirmed.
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

    patches, same = {}, []
    if TIBBER in changes:
        adapter = _bytes(root, TIBBER_ADAPTER)
        if adapter is not None and not _tibber_reader(adapter):
            raise ConfigConflict("De bestaande Tibber-adapter leest eigen instellingen. Neem de woningsleutel en sensor "
                                 "over in vitapower/tibber.yaml en vergelijk de nieuwe adapter vóór de overstap.")
    for name, patch in changes.items():
        current = _bytes(root, name)
        if name == PLANNER and current is None:
            example = _bytes(root, EXAMPLE)
            old = _parse(example, EXAMPLE)
        else:
            old = _parse(current, name)
        if name == PLANNER:
            if any(k.endswith("_token") for k in patch):
                raise ConfigConflict("Vul toegangssleutels uitsluitend zelf in planner/config.json in.")
            for prefix in ("ha", "emhass"):
                url, token = prefix + "_url", prefix + "_token"
                if url not in patch:
                    continue
                if not _safe_url(patch[url]):
                    raise ConfigConflict(f"Controleer {url}. Gebruik een HTTP(S)-adres zonder inloggegevens of query.")
                if (_has_credential(old.get(token)) and patch[url].rstrip("/") != str(old.get(url)).rstrip("/")
                        and not _has_credential(patch.get(token))):
                    raise ConfigConflict(f"Pas {url} en de bijbehorende sleutel zelf aan in planner/config.json en open de hulp opnieuw.")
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
        # Output is built from explicit selections, never the existing document.
        if name == PLANNER and profile in INSTALLATION_PROFILES:
            patch["model"] = {**patch["model"], **{k: new["model"][k] for k in
                                               ("capacity_wh", "charge_w", "discharge_w")}}
        patches[name] = patch
    return patches, same


def preview_settings(config_dir, settings):
    """List only the manual edits still needed. Never display credentials."""
    root = Path(config_dir)
    if (root / PENDING).exists() or (root / PROFILE_HOLD).exists():
        raise ConfigConflict("Een eerdere wijziging is nog niet afgerond. Controleer eerst de bestanden.")
    try:
        patches, same = _prepare(root, settings)
        snippets = []
        for name, values in patches.items():
            if name == PLANNER:
                text = json.dumps(values, ensure_ascii=False, indent=2, allow_nan=False)
                language = "json"
            else:
                text = yaml.safe_dump(values, allow_unicode=True, sort_keys=False)
                language = "yaml"
            if "```" in text:
                raise ConfigConflict("Ongeldige invoer voor het instellingenoverzicht.")
            snippets.append(f"**{name}**\n\n```{language}\n{text.rstrip()}\n```")
        return {"changed": list(patches), "skipped": same, "instructions": "\n\n".join(snippets)}
    except (KeyError, AttributeError, TypeError, OverflowError):
        raise ConfigConflict("Controleer de opbouw van de handmatige bestanden.") from None
