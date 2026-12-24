# Modified for VitaPower EMHASS offline integration, 2026-12-18. See WIJZIGINGEN.txt.
"""Support for AlphaESS VitaPower binary sensors."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import VitaPowerConfigEntry
from .entity import VitaPowerEntity, VitaPowerEntityDescription
from .vendor.alphaess_modbus_vitapower import VitaPower

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class VitaPowerBinarySensorDescription(
    VitaPowerEntityDescription, BinarySensorEntityDescription
):
    """Describe a VitaPower binary sensor."""

    value_fn: Callable[[VitaPower], bool | int | None]
    """A flag, or a bitmask that is on while any bit is set."""


def _fault(
    key: str, component: str, value_fn: Callable[[VitaPower], int | None]
) -> VitaPowerBinarySensorDescription:
    """A fault bitmask whose bits are undocumented: on for any of them."""
    return VitaPowerBinarySensorDescription(
        key=key,
        translation_key=key,
        component=component,
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=value_fn,
    )


BINARY_SENSOR_DESCRIPTIONS: tuple[VitaPowerBinarySensorDescription, ...] = (
    VitaPowerBinarySensorDescription(
        key="dispatch_active",
        translation_key="dispatch_active",
        component="dispatch",
        device_class=BinarySensorDeviceClass.RUNNING,
        value_fn=lambda device: device.dispatch.active,
    ),
    _fault("battery_warning", "battery", lambda device: device.battery.warning),
    _fault("battery_fault", "battery", lambda device: device.battery.fault),
    _fault("inverter_fault", "inverter", lambda device: device.inverter.fault),
    _fault("system_fault", "system", lambda device: device.system.fault),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VitaPowerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the VitaPower binary sensor platform."""
    async_add_entities(
        VitaPowerBinarySensor(entry.runtime_data, description)
        for description in BINARY_SENSOR_DESCRIPTIONS
    )


class VitaPowerBinarySensor(VitaPowerEntity, BinarySensorEntity):
    """Defines a VitaPower binary sensor."""

    entity_description: VitaPowerBinarySensorDescription

    @property
    @override
    def is_on(self) -> bool | None:
        if not self.available:
            return None
        if self.entity_description.key == "dispatch_active":
            ack=self.coordinator.device.modbus_unit.fresh_ack("dispatch_active")
            if ack is not None:
                return ack
        value = self.entity_description.value_fn(self.coordinator.device)
        if self.entity_description.key == "dispatch_active":
            return value if type(value) is bool else None
        return bool(value) if type(value) is int and 0 <= value <= 0xFFFF_FFFF else None
