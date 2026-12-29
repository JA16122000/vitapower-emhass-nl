# Modified for VitaPower Dev54 offline, 2026-12-23. See WIJZIGINGEN.txt.
# Modified for VitaPower EMHASS offline integration, 2026-12-18. See WIJZIGINGEN.txt.
"""Base entity for AlphaESS VitaPower batteries."""

from collections.abc import Mapping
from dataclasses import dataclass
from time import monotonic
from typing import override

from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import VitaPowerDataUpdateCoordinator, VitaPowerRuntimeData

_CACHE_AGE = {"settings": 600, "identity": 600}
_DEFAULT_AGE = 10
_AC_DC_SKEW = 1


def _recent(stamp: object, now: float, maximum_age: int) -> bool:
    """Monotonic cache receipt time or separate, trusted source time."""
    return (type(stamp) in (float, int) and 0 <= stamp <= now
            and now - stamp <= maximum_age)


def source_available(coordinator: VitaPowerDataUpdateCoordinator, component: str) -> bool:
    """Require evidence for this component even in a partially successful poll."""
    if coordinator.last_update_success is not True:
        return False
    report = coordinator.data
    failures = getattr(report, "failed", None)
    stamps = getattr(report, "captured_s", None)
    updated = getattr(report, "updated", None)
    if not isinstance(failures, (Mapping, set, frozenset)) or component in failures:
        return False
    # Identity has its own check timestamp, independent of AC replies.
    if component != "identity" and (
        not isinstance(updated, (set, frozenset)) or component not in updated
    ):
        return False
    if not isinstance(stamps, Mapping):
        return False
    return _recent(stamps.get(component), monotonic(), _CACHE_AGE.get(component, _DEFAULT_AGE))


def comparable_ac_dc(coordinator: VitaPowerDataUpdateCoordinator) -> bool:
    """AC and DC need verified measurement times, not just two recent replies."""
    if not all(source_available(coordinator, name) for name in ("inverter", "battery")):
        return False
    report = coordinator.data
    stamps = getattr(report, "sampled_s", None)
    if not isinstance(stamps, Mapping):
        return False
    now = monotonic()
    for name in ("inverter", "battery"):
        stamp = stamps.get(name)
        if not _recent(stamp, now, _DEFAULT_AGE) or stamp > report.captured_s[name]:
            return False
    return abs(stamps["inverter"] - stamps["battery"]) <= _AC_DC_SKEW


@dataclass(frozen=True, kw_only=True)
class VitaPowerEntityDescription(EntityDescription):
    """Describe a VitaPower entity."""

    component: str  # attribute name on VitaPower, e.g. 'battery', 'inverter'


def entity_unique_id(serial: str, key: str) -> str:
    """Name an entity by the battery's serial and its key."""
    return f"{serial}_{key}"


class VitaPowerEntity(CoordinatorEntity[VitaPowerDataUpdateCoordinator]):
    """Defines a base VitaPower entity."""

    _attr_has_entity_name = True
    entity_description: VitaPowerEntityDescription

    def __init__(
        self,
        runtime_data: VitaPowerRuntimeData,
        entity_description: VitaPowerEntityDescription,
    ) -> None:
        """Initialize the entity."""
        super().__init__(runtime_data.readings if entity_description.component == "identity"
                         else runtime_data.coordinator_for(entity_description.component))
        self.entity_description = entity_description
        self._attr_unique_id = entity_unique_id(
            self.coordinator.device.serial_number, entity_description.key
        )
        self._attr_device_info = self.coordinator.device_info

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        if self.entity_description.key in ("dispatch_active","dispatch_power","dispatch_duration","dispatch_soc_target"):
            bus=self.coordinator.device.modbus_unit
            callback=self.async_write_ha_state
            bus.listeners.add(callback)
            self.async_on_remove(lambda: bus.listeners.discard(callback))

    def _handle_coordinator_update(self) -> None:
        # Never publish an old battery, dispatch or system sample as a new one.
        if self.coordinator.ac_only and self.coordinator.last_update_success:
            d = self.entity_description
            if d.component != "inverter" or d.key == "efficiency":
                return
        super()._handle_coordinator_update()

    @property
    @override
    def available(self) -> bool:
        """Require a successful coordinator and a recent component read."""
        return bool(super().available and source_available(
            self.coordinator, self.entity_description.component
        ))
