"""Stable releases and individually confirmed betas, with a physical release and restart boundaries."""
import asyncio
from datetime import timedelta
from hashlib import sha256
import json
import logging
from pathlib import Path
import re
from uuid import uuid4
from urllib.parse import parse_qs, urlsplit

from aiohttp import ClientError, ClientResponseError, ClientTimeout
from homeassistant.config import async_check_ha_config_file
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.template import Template

from .const import DOMAIN, DRIVER
from .marketplace_bundle import running_installer
from .marketplace_config import CONFIG, MODULE
from .release_files import CARD_PATH, STATIC_DOCS, apply_release, prepare_release, release_driver, verify_release

REPOSITORY = "JA16122000/vitapower-emhass-nl"
REPOSITORY_ID = "1479289632"
LEGACY_REPOSITORY = "onsmam/HA-Alphaess-vitapower"
LEGACY_REPOSITORY_ID = "1456417087"
INTERVAL = timedelta(minutes=5)
CHECK_WARNING_THRESHOLD = 3
_LOGGER = logging.getLogger(__name__)


def version_key(value):
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"([0-9]{1,4})\.([0-9]{1,6})\.([0-9]{1,6})(?:(b|rc)([1-9][0-9]{0,5}))?", value)
    if not match:
        return None
    major, minor, patch, kind, number = match.groups()
    if int(major) >= 1000 and (int(major) < 2027 or not 1 <= int(minor) <= 12
                               or minor.startswith("0") or str(int(patch)) != patch):
        return None
    return int(major), int(minor), int(patch), {"b": 0, "rc": 1, None: 2}[kind], int(number or 0)


def _published(row):
    return (isinstance(row, dict) and row.get("draft") is False and row.get("published_at")
            and version_key(row.get("tag_name")))


def _stable(row):
    key = _published(row)
    return bool(key and key[3] == 2 and row.get("prerelease") is False)


def _beta(row):
    key = _published(row)
    return bool(key and key[3] == 0 and row.get("prerelease") is True)


def newest_release(rows, include_prereleases=False):
    choices = [row for row in rows if _stable(row) or (include_prereleases and _beta(row))]
    return max(choices, key=lambda row: version_key(row["tag_name"]), default=None)


def disk_version():
    # Called in the setup executor before enabling any automatic checks.
    running_installer()
    return json.loads(Path(__file__).with_name("manifest.json").read_text(encoding="utf-8"))["version"]


def installed_graph_revision(root):
    """Identify actual installed bytes, never announce a graph still inside the bundle."""
    path = Path(root) / "www/vitapower-plan-card.js"
    return sha256(path.read_bytes()).hexdigest()[:16] if path.is_file() else None


def active_graph_revision(revision, urls):
    """Wait until Core also serves the registered module URL for these bytes."""
    if not isinstance(revision,str) or not re.fullmatch(r"[a-f0-9]{16}",revision):
        return None
    for url in urls:
        if isinstance(url,str) and url.startswith("/local/vitapower-plan-card.js?"):
            if parse_qs(urlsplit(url).query).get("vp_rev") == [revision]:
                return revision
    return None


def _legacy_source(hass, row, attrs):
    """Require the exact GitHub project or its registry device when no URL is published."""
    url = attrs.get("release_url")
    if url is not None:
        repo = f"https://github.com/{LEGACY_REPOSITORY}"
        latest = attrs.get("latest_version")
        if url == repo:
            return True
        if not isinstance(latest, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._+-]*", latest):
            return False
        return url == f"{repo}/releases/tag/{latest}" or (
            row.platform == "hacs" and url == f"{repo}/releases/{latest}")

    if not row.device_id:
        return False
    from homeassistant.helpers import device_registry as dr

    device = dr.async_get(hass).async_get(row.device_id)
    return (device is not None and (row.platform, LEGACY_REPOSITORY_ID) in device.identifiers
            and device.configuration_url == f"homeassistant://{row.platform}/repository/{LEGACY_REPOSITORY_ID}")


def _driver_loaded(entry):
    """Core exposes ConfigEntryState, whose string value is used in diagnostics."""
    return (getattr(entry.state, "value", entry.state) == "loaded"
            and entry.disabled_by is None)


def _legacy_candidate(hass, registry):
    """Identify a single enabled update and the already loaded NL runtime, without importing a driver."""
    import sys

    entries = hass.config_entries.async_entries(DRIVER)
    if not hass.is_running or len(entries) != 1 or not _driver_loaded(entries[0]):
        return None
    runtime = getattr(entries[0], "runtime_data", None)
    package = f"custom_components.{DRIVER}"
    coordinator = sys.modules.get(f"{package}.coordinator")
    version = getattr(sys.modules.get(f"{package}.const"), "DRIVER_VERSION", None)
    if (runtime is None or type(runtime) is not getattr(coordinator, "VitaPowerRuntimeData", None)
            or not version_key(version)):
        return None

    candidates = []
    for platform in ("marketplace", "hacs"):
        entity_id = registry.async_get_entity_id("update", platform, LEGACY_REPOSITORY_ID)
        if entity_id is None:
            continue
        row = registry.async_get(entity_id)
        if (row is None or row.entity_id != entity_id or not entity_id.startswith("update.")
                or row.platform != platform or row.unique_id != LEGACY_REPOSITORY_ID):
            return None
        if row.disabled_by is None:
            candidates.append(row)
    if len(candidates) != 1:
        return None
    row = candidates[0]
    state = hass.states.get(row.entity_id)
    if state is None or state.state not in ("on", "off"):
        return None
    attrs = state.attributes
    if (attrs.get("restored") or not attrs.get("installed_version")
            or attrs.get("auto_update") is not False or attrs.get("in_progress") is not False
            or attrs.get("update_percentage") is not None or not _legacy_source(hass, row, attrs)):
        return None
    return row, runtime, version


async def legacy_driver_update(hass, *, disable=None, ready=None, automatic=False) -> str | None:
    """Preview one legacy update or disable the verified entity, preserving who made the choice."""
    registry = er.async_get(hass)
    before = _legacy_candidate(hass, registry)
    if not before:
        return None
    row, runtime, version = before
    if type(automatic) is not bool or (disable is not None and disable != row.entity_id):
        return None
    try:
        # The known file hashes must match the running driver, even after an upgrade or restore.
        driver = await hass.async_add_executor_job(release_driver, Path(hass.config.path()), "guided", True)
        if not isinstance(driver, str) or not driver.startswith(f"VitaPower NL {version} "):
            return None
        # Do not yield between rechecking the target and updating the registry.
        after = _legacy_candidate(hass, registry)
        if (not after or after[0] is not row or after[1] is not runtime or after[2] != version
                or (ready is not None and not ready())):
            return None
        if disable is not None:
            owner = er.RegistryEntryDisabler.INTEGRATION if automatic else er.RegistryEntryDisabler.USER
            changed = registry.async_update_entity(row.entity_id, disabled_by=owner)
            if changed.disabled_by != owner or changed.entity_id != row.entity_id:
                return None
        return row.entity_id
    except (HomeAssistantError, OSError, KeyError, ValueError):
        return None


class SetupIncomplete(ValueError):
    """Wait for the user to complete the wizard, without locking it."""


class ReleaseUpdater:
    def __init__(self, hass, entry, running_version):
        self.hass, self.entry, self.running_version = hass, entry, running_version
        self.boot = hass.data.setdefault(DOMAIN + "_update_boot", uuid4().hex)
        self.latest = None
        self.beta = None
        self.published_versions = set()
        self.error = None
        self.check_failures = 0
        self.busy = False
        self.restart_requested = False
        self.listeners = set()
        self.lock = asyncio.Lock()

    @property
    def enabled(self):
        # The wizard supplies True only for new installations.
        return self.entry.data.get("auto_update_enabled") is True

    @property
    def show_betas(self):
        return self.entry.data.get("show_beta_releases", self.entry.data.get("auto_update_prereleases")) is True

    @property
    def beta_offer(self):
        if not self.show_betas or not _beta(self.beta) or self.pending or self.restart_requested:
            return None
        key = version_key(self.beta["tag_name"])
        for tag in (self.running_version, self.entry.data.get("release_update_applied"),
                    self.latest and self.latest.get("tag_name")):
            if tag and (version_key(tag) is None or key <= version_key(tag)):
                return None
        return self.beta

    async def install_beta(self, version):
        """Only the reconfiguration form supplies a per-version confirmation."""
        if not self.beta_offer or self.beta_offer["tag_name"] != version:
            return False
        return await self.check(beta_version=version) is True

    @property
    def pending(self):
        return self.entry.data.get("release_update_pending")

    @callback
    def save(self, **changes):
        self.hass.config_entries.async_update_entry(self.entry, data={**self.entry.data, **changes})
        if self.pending:
            entity = er.async_get(self.hass).async_get_entity_id(
                "sensor", DOMAIN, f"{self.entry.entry_id}_installation_status")
            state = self.hass.states.get(entity) if entity else None
            if state:
                self.hass.states.async_set(entity, "wachten", {**state.attributes, "confirmed_profile": None,
                    "summary": "VitaPower past de volledige software-uitgave toe."})
        for listener in tuple(self.listeners):
            listener()

    @callback
    def start(self):
        if self.entry.data.get("auto_update_prereleases"):
            self.save(show_beta_releases=self.show_betas, auto_update_prereleases=False)
        self.entry.async_on_unload(async_track_time_interval(self.hass, self.schedule, INTERVAL))
        self.entry.async_on_unload(async_track_time_interval(self.hass, self.schedule_resume, timedelta(seconds=15)))
        if self.hass.is_running:
            self.schedule()
        else:
            self.entry.async_on_unload(self.hass.bus.async_listen(EVENT_HOMEASSISTANT_STARTED, self.schedule))

    @callback
    def schedule(self, _event=None):
        if not self.lock.locked():
            self.entry.async_create_background_task(self.hass, self.scheduled_check(), "VitaPower-uitgave bijwerken")

    async def scheduled_check(self):
        """Run independently of network access and stable-update preferences."""
        await self.check_legacy_update()
        finishing = bool(self.pending)
        await self.check()
        if finishing and not self.pending:
            await self.check_legacy_update()

    def _guard_ready(self):
        runtime = getattr(self.entry, "runtime_data", None)
        return (self.hass.is_running and isinstance(runtime, dict)
                and runtime.get("release_updater") is self and not self.pending
                and not self.restart_requested and not self.busy and not self.lock.locked())

    async def check_legacy_update(self):
        """Only manage a verified legacy repository on an installation we maintain."""
        if not self._guard_ready():
            return
        try:
            await self._sync_legacy_update()
        except (HomeAssistantError, OSError, KeyError, ValueError, RuntimeError):
            # A registry problem must not prevent a pending release from resuming.
            _LOGGER.warning("Controle van de oude VitaPower-update kon niet worden afgerond", exc_info=True)

    async def _sync_legacy_update(self):
        registry = er.async_get(self.hass)
        data = self.entry.data
        marker = data.get("legacy_update_guard")
        if isinstance(marker, dict) and marker.get("platform") in ("marketplace", "hacs"):
            key = registry.async_get_entity_id("update", marker["platform"], LEGACY_REPOSITORY_ID)
            row = registry.async_get(key) if key else None
            if row is not None and row.id == marker.get("id"):
                if marker.get("manual"):
                    return
                if row.disabled_by is None:
                    # A person explicitly re-enabled the same entity. Offer the
                    # manual wizard action instead of undoing their choice.
                    self.save(legacy_update_guard={**marker, "manual": True})
                elif row.disabled_by == er.RegistryEntryDisabler.INTEGRATION:
                    await self._restore_legacy_update(registry, row)
                return
        if data.get("installation_mode") != "guided" and not data.get("read_only"):
            return
        candidate = _legacy_candidate(self.hass, registry)
        if not candidate:
            return
        row = candidate[0]
        if await legacy_driver_update(self.hass, disable=row.entity_id, automatic=True,
                                      ready=self._guard_ready):
            self.save(legacy_update_guard={"platform": row.platform, "id": row.id})

    async def _restore_legacy_update(self, registry, row):
        """Only undo our own change after a return to a known stock driver."""
        import sys
        from functools import partial
        from .marketplace_bundle import check_guarded_driver

        def stock_runtime():
            entries = self.hass.config_entries.async_entries(DRIVER)
            if len(entries) != 1 or not _driver_loaded(entries[0]):
                return None
            module = sys.modules.get(f"custom_components.{DRIVER}.const")
            if module is None or hasattr(module, "DRIVER_VERSION"):
                return None
            return entries[0]

        original = stock_runtime()
        if original is None:
            return
        name = await self.hass.async_add_executor_job(
            partial(check_guarded_driver, Path(self.hass.config.path()), running=True))
        if (name in ("0.3.0 standaard", "0.4.0 standaard")
                and self._guard_ready() and stock_runtime() is original
                and registry.async_get(row.entity_id) is row):
            registry.async_update_entity(row.entity_id, disabled_by=None)
            self.save(legacy_update_guard=None)

    @callback
    def schedule_resume(self, _event=None):
        if not self.pending and not self.lock.locked() and self.entry.data.get("release_update_resume"):
            self.entry.async_create_background_task(self.hass, self.maybe_resume(), "VitaPower-regeling hervatten")

    async def set_enabled(self, enabled):
        changes = {"auto_update_enabled": enabled}
        if not enabled:
            changes["release_update_resume"] = False
            if self.pending:
                changes["release_update_pending"] = {**self.pending, "resume": False}
        self.save(**changes)
        if enabled:
            self.schedule()

    @callback
    def set_show_betas(self, visible):
        # Visibility alone must never initiate a download.
        self.save(show_beta_releases=visible, auto_update_prereleases=False)

    async def fetch_latest(self):
        session = async_get_clientsession(self.hass)
        async with session.get(f"https://api.github.com/repos/{REPOSITORY}/releases?per_page=30",
                               headers={"Accept": "application/vnd.github+json", "User-Agent": "VitaPower-HA"},
                               timeout=ClientTimeout(total=20)) as response:
            response.raise_for_status()
            rows = await response.json()
        if not isinstance(rows, list):
            raise ValueError("GitHub gaf geen lijst met gepubliceerde uitgaven terug.")
        self.published_versions = {row["tag_name"] for row in rows if _stable(row)}
        self.latest = newest_release(rows)
        self.beta = newest_release([row for row in rows if _beta(row)], True)
        if self.latest is None and len(rows) >= 30:
            # A long series of betas can push the stable tag off the first page.
            async with session.get(f"https://api.github.com/repos/{REPOSITORY}/releases/latest",
                                   headers={"Accept": "application/vnd.github+json", "User-Agent": "VitaPower-HA"},
                                   timeout=ClientTimeout(total=20)) as response:
                response.raise_for_status()
                stable = await response.json()
            if _stable(stable):
                self.latest = stable
                self.published_versions.add(stable["tag_name"])
        if self.latest is None:
            raise ValueError("Er is geen passende gepubliceerde uitgave gevonden.")

    async def check_latest(self):
        """Retry transient discovery failures without alarming on one failure."""
        from homeassistant.components import persistent_notification
        try:
            await self.fetch_latest()
        except (OSError, ValueError, ClientError, TimeoutError) as exc:
            self.check_failures += 1
            # Only fixed categories and numeric HTTP status: no private URLs,
            # headers, exception messages or configuration data.
            if isinstance(exc, TimeoutError):
                reason = "time-out"
            elif isinstance(exc, ClientResponseError):
                reason = f"HTTP {exc.status}"
            elif isinstance(exc, ValueError):
                reason = "ongeldige releasegegevens"
            else:
                reason = "verbindings- of leesfout"
            self.error = f"Versiecontrole mislukt ({reason}); poging {self.check_failures}."
            _LOGGER.log(logging.WARNING if self.check_failures >= CHECK_WARNING_THRESHOLD else logging.INFO,
                        "%s", self.error)
            if self.enabled and self.check_failures >= CHECK_WARNING_THRESHOLD:
                persistent_notification.async_create(
                    self.hass, self.error + " De controle wordt herhaald.",
                    "VitaPower versiecontrole", DOMAIN + "_check")
            return False
        self.check_failures = 0
        self.error = None
        persistent_notification.async_dismiss(self.hass, DOMAIN + "_check")
        return True

    async def check(self, *, install=False, beta_version=None):
        if self.lock.locked() or self.restart_requested:
            return
        async with self.lock:
            self.busy = True
            preparing = False
            try:
                self.error = None
                if not self.pending:
                    await self.maybe_resume()
                if self.pending:
                    if beta_version is not None:
                        return False
                    requested = version_key(self.pending.get("version"))
                    if requested is None:
                        raise ValueError("De wachtende update bevat geen geldige versie.")
                    try:
                        await self.fetch_latest()
                    except (ClientError, TimeoutError, ValueError):
                        # Verification of an already approved release does not
                        # need a working Internet connection after every boot.
                        if version_key(self.running_version) > requested:
                            raise
                    candidate = self.latest["tag_name"] if _stable(self.latest) else None
                    if (candidate and (self.enabled or not self.pending.get("confirmed_beta"))
                            and version_key(candidate) > requested
                            and version_key(candidate) >= version_key(self.running_version)):
                        # A published repair must be able to supersede a held
                        # release without first arming the old installation.
                        self.save(release_update_pending={"version": candidate, "stage": "download",
                                                          "resume": self.pending.get("resume", False)})
                    elif version_key(self.running_version) > requested:
                        # A manual recovery may have loaded a newer published
                        # component while the earlier asset transaction was held.
                        if self.running_version not in self.published_versions or version_key(self.running_version)[3] != 2:
                            raise ValueError("De nieuw geladen versie is nog niet gepubliceerd.")
                        self.save(release_update_pending={"version": self.running_version, "stage": "activate",
                                                          "resume": self.pending.get("resume", False)})
                    await self.advance()
                else:
                    if not await self.check_latest():
                        return
                    # A successful check with no pending transaction also clears
                    # the legacy notification from older versions.
                    from homeassistant.components import persistent_notification
                    persistent_notification.async_dismiss(self.hass, DOMAIN + "_update")
                    if beta_version is not None:
                        # Always re-check the exact release after the user's confirmation.
                        if not self.beta_offer or self.beta_offer["tag_name"] != beta_version:
                            return False
                        target = beta_version
                        install = True
                    elif _stable(self.latest):
                        target = self.latest["tag_name"]
                    else:
                        return False
                    applied = self.entry.data.get("release_update_applied")
                    mode = self.entry.data.get("installation_mode")
                    if not install and (mode not in ("monitor", "guided") or self.entry.data.get("read_only_pending")
                                        or self.entry.data.get("pending_helpers")):
                        return
                    if not install and target == self.running_version and not applied:
                        # Verify a fresh copy without installing, disarming or restarting.
                        # Incomplete setups retain the manual repair path.
                        try:
                            await self.hass.async_add_executor_job(verify_release, Path(self.hass.config.path()), mode)
                        except (OSError, ValueError):
                            return
                        if mode == self.entry.data.get("installation_mode") and not self.pending:
                            self.save(release_update_applied=target)
                        return
                    if ((install or self.enabled) and version_key(target) >= version_key(self.running_version)
                            and (not applied or version_key(target) > version_key(applied))):
                        await self.check_setup()
                        if beta_version is not None and not self.show_betas:
                            return False
                        if not install and not self.enabled:
                            return
                        # Only Marketplace's setup component changes on disk.
                        # A pending transaction itself invalidates the active
                        # profile, so do not save it until preparation succeeds.
                        preparing = True
                        revision = self.entry.data.get("profile_revision")
                        await self.download(target)
                        # Installer compatibility is checked byte for byte, even across months.
                        reviewed = await self.hass.async_add_executor_job(
                            prepare_release, Path(self.hass.config.path()), mode)
                        on_disk = await self.hass.async_add_executor_job(disk_version)
                        if not install and not self.enabled:
                            return
                        if (mode != self.entry.data.get("installation_mode")
                                or revision != self.entry.data.get("profile_revision")
                                or on_disk != target):
                            raise ValueError("De installatie is tijdens de voorbereiding gewijzigd.")
                        preparing = False
                        resume = (not self.entry.data.get("read_only")
                                  and self.hass.states.is_state("input_boolean.vp_control_enabled", "on")
                                  and self.hass.states.is_state("input_select.vp_mode", "Automatisch"))
                        txn = {"version": target, "stage": "activate", "resume": resume}
                        if beta_version is not None:
                            txn["confirmed_beta"] = beta_version
                        self.save(release_update_pending=txn)
                        await self.advance(reviewed)
                        if beta_version is not None:
                            return True
                if not self.pending and not self.restart_requested:
                    await self.maybe_resume()
            except (OSError, ValueError, HomeAssistantError, ClientError, TimeoutError) as exc:
                # Do not log exception messages: they may contain private YAML or URLs.
                stage = self.pending.get("stage") if self.pending else None
                stage = stage if stage in ("download", "activate", "verify") else "regeling/herstel"
                if preparing:
                    stage = "voorbereiding"
                category = ("time-out" if isinstance(exc, TimeoutError) else
                            f"HTTP {exc.status}" if isinstance(exc, ClientResponseError) else
                            "validatiefout" if isinstance(exc, ValueError) else
                            "Home Assistant-fout" if isinstance(exc, HomeAssistantError) else
                            "verbindings- of bestandsfout")
                self.error = f"VitaPower-update/herstel gestopt ({stage}: {category}); de controle wordt herhaald."
                if isinstance(exc, SetupIncomplete):
                    self.error = ("Volledige update nog niet gestart. Controleer de installatiehulp, "
                                  "de beheerde driver en de koppeling met de accu.")
                if self.enabled or self.pending:
                    _LOGGER.warning(self.error)
                    from homeassistant.components import persistent_notification
                    persistent_notification.async_create(self.hass, self.error, "VitaPower bijwerken", DOMAIN + "_update")
            finally:
                self.busy = False
                self.save()

    async def check_setup(self):
        """Leave onboarding accessible if an install cannot even start a release."""
        mode = self.entry.data.get("installation_mode")
        if mode == "monitor":
            return
        hw = self.entry.runtime_data.get("hardware", {})
        if mode != "guided" or not hw.get("writer_select") or not hw.get("remote_active"):
            raise SetupIncomplete
        for key in ("writer_select", "remote_active"):
            state = self.hass.states.get(hw[key])
            if state is None or state.state in ("unknown", "unavailable") or state.attributes.get("restored"):
                raise SetupIncomplete
        try:
            await self.hass.async_add_executor_job(release_driver, self.hass.config.path(), mode, True)
        except (OSError, ValueError) as exc:
            raise SetupIncomplete from exc

    async def release_control(self):
        config = self.entry.runtime_data
        hw = config.get("hardware", {})
        if self.entry.data.get("installation_mode") != "guided":
            return
        entries = {row.entry_id for row in self.hass.config_entries.async_entries(DRIVER)
                   if not row.disabled_by and row.source != "ignore"}
        devices = {row.device_id for row in er.async_get(self.hass).entities.values()
                   if row.platform == DRIVER and row.config_entry_id in entries and row.device_id}
        if len(entries) > 1 or len(devices) > 1:
            raise ValueError("De automatische driverupdate ondersteunt één VitaPower-hoofdunit.")
        if not hw.get("writer_select") or not hw.get("remote_active"):
            raise ValueError("De fysieke koppeling ontbreekt.")
        await self.hass.services.async_call("input_boolean", "turn_off", {"entity_id": "input_boolean.vp_control_enabled"}, blocking=True)
        await self.hass.services.async_call("select", "select_option", {
            "entity_id": hw["writer_select"], "option": hw.get("release_option", "auto")}, blocking=True)
        for _ in range(30):
            template = Template("{% from 'vitapower_control.jinja' import neutral %}"
                                "{{ (neutral|as_function)(hw,as_timestamp(now())) }}", self.hass)
            if template.async_render({"hw": hw}) is True:
                await self.hass.services.async_call("input_boolean", "turn_off", {"entity_id": "input_boolean.vp_remote_owned"}, blocking=True)
                return
            await asyncio.sleep(1)
        raise ValueError("De accu heeft de fysieke vrijgave nog niet bevestigd.")

    async def validate(self):
        if await async_check_ha_config_file(self.hass):
            raise ValueError("De Home Assistant-configuratie is niet geldig.")

    async def restart(self):
        await self.validate()
        self.restart_requested = True
        try:
            await self.hass.services.async_call("homeassistant", "restart", {}, blocking=True)
        except HomeAssistantError:
            self.restart_requested = False
            raise

    async def download(self, target):
        on_disk = await self.hass.async_add_executor_job(disk_version)
        if on_disk == target:
            return
        if not version_key(on_disk) or version_key(on_disk) > version_key(target):
            raise ValueError("De versie op schijf kan niet automatisch worden vervangen.")
        entity = er.async_get(self.hass).async_get_entity_id("update", "marketplace", REPOSITORY_ID)
        if not entity:
            raise ValueError("De VitaPower-installatie ontbreekt in de Marktplaats.")
        await self.hass.services.async_call("update", "install", {"entity_id": entity, "version": target}, blocking=True)
        if await self.hass.async_add_executor_job(disk_version) != target:
            raise ValueError("De Marktplaats heeft de gevraagde uitgave niet geplaatst.")

    @callback
    def activate_static_files(self, result):
        """Avoid a second Core boot only for proven non-runtime changes."""
        changed = set(result["changed"]) - STATIC_DOCS
        if result.get("driver_backup"):
            return False
        if not changed:
            return True
        if changed != {CONFIG, CARD_PATH} or not result.get("module_change"):
            return False
        old_url, new_url, previous, revision = result["module_change"]
        if self.entry.runtime_data.get("frontend_revision") != previous:
            return False
        try:
            from homeassistant.components import frontend
            modules = self.hass.data[frontend.DATA_EXTRA_MODULE_URL]
            original = frozenset(modules.urls)
            if {url for url in original if urlsplit(url).path == MODULE} != {old_url}:
                return False
            # Both HA frontend calls are synchronous on the Core event loop.
            # The on-disk URL has already been saved and config-checked.
            frontend.remove_extra_js_url(self.hass, old_url)
            frontend.add_extra_js_url(self.hass, new_url)
            if (modules.urls != (original - {old_url}) | {new_url}
                    or active_graph_revision(revision, modules.urls) != revision):
                return False
        except Exception as exc:
            # A different HA API or a failed registration must never make us
            # claim that the new card is live. Core will load the saved config.
            _LOGGER.warning("Kaart vergt een Core-herstart (%s)", type(exc).__name__)
            return False
        self.entry.runtime_data["frontend_revision"] = revision
        return True

    async def advance(self, reviewed=None):
        txn = dict(self.pending)
        target = txn["version"]
        if not version_key(target) or txn["stage"] not in ("download", "activate", "verify"):
            raise ValueError("Ongeldige updatebewerking.")
        if version_key(target)[3] != 2 and (version_key(target)[3] != 0
                                          or txn.get("confirmed_beta") != target
                                          or txn["stage"] == "download"):
            raise ValueError("Bevestig deze bètaversie eerst in de installatiehulp.")
        await self.release_control()
        if txn["stage"] == "download":
            # Existing interrupted transactions and published repairs already
            # have the physical hold. Recover through the original boundaries.
            await self.download(target)
            txn.update(stage="activate", resume=bool(self.pending.get("resume")))
            self.save(release_update_pending=txn)
        if self.running_version != target:
            if await self.hass.async_add_executor_job(disk_version) != target:
                raise ValueError("De versie op schijf wijkt af van de gevraagde uitgave.")
            if reviewed is None:
                await self.restart()
                return
        mode = self.entry.data.get("installation_mode")
        if mode not in ("guided", "monitor"):
            raise ValueError("Rond de pakketinstallatie eerst af via de installatiehulp.")
        root = Path(self.hass.config.path())
        if txn["stage"] == "activate":
            def validate_in_executor():
                asyncio.run_coroutine_threadsafe(self.validate(), self.hass.loop).result(timeout=90)
            result = await self.hass.async_add_executor_job(apply_release, root, mode, validate_in_executor, reviewed)
            txn["resume"] = bool(self.pending.get("resume"))
            txn.update(stage="verify", installed_boot=self.boot)
            updates = {"release_update_pending": txn}
            if result["driver_backup"]:
                updates["driver_backup"] = result["driver_backup"]
            self.save(**updates)
            if self.running_version != target or not self.activate_static_files(result):
                await self.restart()
                return
            txn["installed_boot"] = None  # No pending change needs a new Core process.
            self.save(release_update_pending=txn)
        if txn.get("installed_boot") == self.boot:
            await self.restart()
            return
        await self.hass.async_add_executor_job(verify_release, root, mode)
        await self.validate()
        self.save(release_update_applied=target, release_update_pending=None,
                  release_update_resume=bool(self.pending.get("resume")))
        from homeassistant.components import persistent_notification
        persistent_notification.async_dismiss(self.hass, DOMAIN + "_update")

    async def maybe_resume(self):
        if self.entry.data.get("read_only"):
            return
        if not self.entry.data.get("release_update_resume") or self.entry.data.get("pending_helpers"):
            return
        if self.hass.states.is_state("input_boolean.vp_calibration_hold", "on"):
            self.save(release_update_resume=False)
            return
        hw = self.entry.runtime_data.get("hardware", {})
        template = Template("{% from 'vitapower_control.jinja' import released, current, profile_confirmed %}"
            "{{ is_state('input_select.vp_mode','Automatisch') and "
            "(profile_confirmed|as_function)(hw.installation_profile,as_timestamp(now())) and "
            "(released|as_function)(hw,as_timestamp(now())) and "
            "(current|as_function)(hw,as_timestamp(now()),physical=false) is number }}", self.hass)
        if self.hass.states.is_state("input_boolean.vp_control_enabled", "on"):
            self.save(release_update_resume=False)
        elif template.async_render({"hw": hw}) is True:
            await self.hass.services.async_call("input_boolean", "turn_on", {"entity_id": "input_boolean.vp_control_enabled"}, blocking=True)
            self.save(release_update_resume=False)
