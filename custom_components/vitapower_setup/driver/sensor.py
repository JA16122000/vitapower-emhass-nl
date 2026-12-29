# Embedded under vitapower_setup, December 2026. See WIJZIGINGEN.txt.
# Modified for VitaPower NL register diagnostics, 2026-12-28. See WIJZIGINGEN.txt.
# Modified for VitaPower Dev54 offline, 2026-12-23. See WIJZIGINGEN.txt.
# Modified for VitaPower Dev49 offline, 2026-12-22. See WIJZIGINGEN.txt.
# Modified for VitaPower EMHASS offline integration, 2026-12-18. See WIJZIGINGEN.txt.
# Modified for the VitaPower EMHASS offline prototype. See WIJZIGINGEN.txt.
"""Support for AlphaESS VitaPower sensors."""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Self, override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfFrequency,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util

from .bms_diagnostics import KEYS as BMS_KEYS, diagnostic
from .coordinator import VitaPowerConfigEntry, VitaPowerRuntimeData
from time import monotonic
from .daily import DailyCounter, restore_fields
from .entity import VitaPowerEntity, VitaPowerEntityDescription, comparable_ac_dc
from .register_codes import CODES
from .register_entities import (
    ADDRESSES, INVERTER, STATES, register_attributes, register_keys, register_value,
)
from .sensors_extra import (
    DIRECTIONS,
    EXTRA_COMPONENTS,
    WORK_MODES,
    checked,
    efficiency,
    read_extra,
)
from .vendor.protocol import VitaPower

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class VitaPowerSensorDescription(VitaPowerEntityDescription, SensorEntityDescription):
    """Describe a VitaPower sensor."""

    value_fn: Callable[[VitaPower], StateType]


@dataclass(frozen=True, kw_only=True)
class VitaPowerDailyEnergySensorDescription(
    VitaPowerEntityDescription, SensorEntityDescription
):
    """Describe a VitaPower energy counter that starts again at midnight."""

    total_fn: Callable[[VitaPower], float | None]


def _bms_description(key: str) -> VitaPowerSensorDescription:
    """Register a passive diagnostic against the existing readings coordinator."""
    options: dict[str, Any] = {}
    if key in ("max_charge_voltage", "min_discharge_voltage", "cell_spread_mv"):
        spread = key == "cell_spread_mv"
        options.update(
            native_unit_of_measurement="mV" if spread else UnitOfElectricPotential.VOLT,
            device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=0 if spread else 1,
        )
    elif key == "cell_temperature_spread":
        # Temperature difference. Never convert as an absolute temperature.
        options.update(
            native_unit_of_measurement="K",
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=1,
        )
    return VitaPowerSensorDescription(
        key=key,
        translation_key=key,
        component="battery",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: diagnostic(device.battery, key),
        **options,
    )


def _extra_description(key: str, component: str) -> VitaPowerSensorDescription:
    """Read optional diagnostics from the existing polls only."""
    options: dict[str, Any] = {}
    if key in ("dc_vi_power", "dc_vi_delta"):
        options.update(
            native_unit_of_measurement=UnitOfPower.WATT,
            device_class=SensorDeviceClass.POWER,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=1,
        )
    elif key == "dc_time_to_limit":
        options.update(
            native_unit_of_measurement="min",
            device_class=SensorDeviceClass.DURATION,
            suggested_display_precision=1,
        )
    elif key in ("dc_power_direction", "inverter_work_mode"):
        options["device_class"] = SensorDeviceClass.ENUM
    return VitaPowerSensorDescription(
        key=key,
        translation_key=key,
        component=component,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: read_extra(device, key),
        **options,
    )


SENSOR_DESCRIPTIONS: tuple[VitaPowerSensorDescription, ...] = (
    *(
        VitaPowerSensorDescription(
            key=key, translation_key=key, component="battery",
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda _: None,
            **({"device_class": SensorDeviceClass.POWER,
                "native_unit_of_measurement": UnitOfPower.WATT,
                "suggested_display_precision": 0} if key.endswith("_w") else
               {"device_class": SensorDeviceClass.ENUM}),
        )
        for key in ("firmware_status", "ac_limit_status", "charge_ac_limit_w", "discharge_ac_limit_w")
    ),
    VitaPowerSensorDescription(
        key="ac_read_interval", name="AC-uitleesinterval",
        component="inverter", entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement="ms", device_class=SensorDeviceClass.DURATION,
        suggested_display_precision=0,
        value_fn=lambda device: device.modbus_unit.ac_median_ms,
    ),
    # --- battery
    VitaPowerSensorDescription(
        key="state_of_charge",
        component="battery",
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda device: device.battery.soc,
    ),
    VitaPowerSensorDescription(
        key="battery_voltage",
        translation_key="battery_voltage",
        component="battery",
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda device: device.battery.voltage,
    ),
    VitaPowerSensorDescription(
        key="battery_current",
        translation_key="battery_current",
        component="battery",
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda device: device.battery.current,
    ),
    VitaPowerSensorDescription(
        key="battery_power",
        translation_key="battery_power",
        component="battery",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda device: device.battery.dc_power,
    ),
    VitaPowerSensorDescription(
        key="state_of_health",
        translation_key="state_of_health",
        component="battery",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=1,
        value_fn=lambda device: device.battery.soh,
    ),
    VitaPowerSensorDescription(
        key="min_cell_voltage",
        translation_key="min_cell_voltage",
        component="battery",
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=3,
        value_fn=lambda device: device.battery.min_cell_voltage,
    ),
    VitaPowerSensorDescription(
        key="max_cell_voltage",
        translation_key="max_cell_voltage",
        component="battery",
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=3,
        value_fn=lambda device: device.battery.max_cell_voltage,
    ),
    VitaPowerSensorDescription(
        key="min_cell_temperature",
        translation_key="min_cell_temperature",
        component="battery",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=1,
        value_fn=lambda device: device.battery.min_cell_temperature,
    ),
    VitaPowerSensorDescription(
        key="max_cell_temperature",
        translation_key="max_cell_temperature",
        component="battery",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=1,
        value_fn=lambda device: device.battery.max_cell_temperature,
    ),
    VitaPowerSensorDescription(
        key="max_charge_power",
        translation_key="max_charge_power",
        component="battery",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: device.battery.max_charge_power,
    ),
    VitaPowerSensorDescription(
        key="max_discharge_power",
        translation_key="max_discharge_power",
        component="battery",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: device.battery.max_discharge_power,
    ),
    VitaPowerSensorDescription(
        key="max_charge_current",
        translation_key="max_charge_current",
        component="battery",
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=1,
        value_fn=lambda device: device.battery.max_charge_current,
    ),
    VitaPowerSensorDescription(
        key="max_discharge_current",
        translation_key="max_discharge_current",
        component="battery",
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=1,
        value_fn=lambda device: device.battery.max_discharge_current,
    ),
    VitaPowerSensorDescription(
        key="capacity",
        translation_key="capacity",
        component="battery",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY_STORAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=1,
        value_fn=lambda device: device.battery.capacity,
    ),
    # The battery updates these in batches, minutes behind; they are not live.
    VitaPowerSensorDescription(
        key="energy_charged",
        translation_key="energy_charged",
        component="battery",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=1,
        value_fn=lambda device: device.battery.energy_charged,
    ),
    VitaPowerSensorDescription(
        key="energy_discharged",
        translation_key="energy_discharged",
        component="battery",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=1,
        value_fn=lambda device: device.battery.energy_discharged,
    ),
    VitaPowerSensorDescription(
        key="energy_charged_from_grid",
        translation_key="energy_charged_from_grid",
        component="battery",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=1,
        value_fn=lambda device: device.battery.energy_charged_from_grid,
    ),
    *(_bms_description(key) for key in BMS_KEYS),
    # --- inverter
    VitaPowerSensorDescription(
        key="ac_power",
        translation_key="ac_power",
        component="inverter",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda device: device.inverter.ac_power,
    ),
    VitaPowerSensorDescription(
        key="grid_voltage",
        translation_key="grid_voltage",
        component="inverter",
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda device: device.inverter.grid_voltage,
    ),
    VitaPowerSensorDescription(
        key="ac_current",
        translation_key="ac_current",
        component="inverter",
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda device: device.inverter.ac_current,
    ),
    VitaPowerSensorDescription(
        key="grid_frequency",
        translation_key="grid_frequency",
        component="inverter",
        native_unit_of_measurement=UnitOfFrequency.HERTZ,
        device_class=SensorDeviceClass.FREQUENCY,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=2,
        value_fn=lambda device: device.inverter.grid_frequency,
    ),
    VitaPowerSensorDescription(
        key="inverter_temperature",
        translation_key="inverter_temperature",
        component="inverter",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=1,
        value_fn=lambda device: device.inverter.temperature,
    ),
    VitaPowerSensorDescription(
        key="efficiency",
        translation_key="efficiency",
        # Worked out from both the inverter's and the battery's power.
        component="inverter",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=1,
        value_fn=efficiency,
    ),
    # --- dispatch
    VitaPowerSensorDescription(
        key="dispatch_power",
        translation_key="dispatch_power",
        component="dispatch",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda device: device.dispatch.power,
    ),
    VitaPowerSensorDescription(
        key="dispatch_soc_target",
        translation_key="dispatch_soc_target",
        component="dispatch",
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=1,
        value_fn=lambda device: device.dispatch.soc_target,
    ),
    VitaPowerSensorDescription(
        key="dispatch_duration",
        translation_key="dispatch_duration",
        component="dispatch",
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: device.dispatch.duration,
    ),
    # --- settings
    VitaPowerSensorDescription(
        key="discharge_cutoff_soc",
        translation_key="discharge_cutoff_soc",
        component="settings",
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: device.settings.discharge_cutoff_soc,
    ),
    VitaPowerSensorDescription(
        key="charge_cutoff_soc",
        translation_key="charge_cutoff_soc",
        component="settings",
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: device.settings.charge_cutoff_soc,
    ),
    VitaPowerSensorDescription(
        key="max_feed_in",
        translation_key="max_feed_in",
        component="settings",
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: device.settings.max_feed_in,
    ),
    *(_extra_description(key, component) for key, component in EXTRA_COMPONENTS.items()),
)


# Today's share of a lifetime counter, counted from local midnight. The
# counters lag minutes behind, so energy moved just before midnight can land
# on the next day.
DAILY_ENERGY_DESCRIPTIONS: tuple[VitaPowerDailyEnergySensorDescription, ...] = (
    VitaPowerDailyEnergySensorDescription(
        key="energy_charged_from_grid_today",
        translation_key="energy_charged_from_grid_today",
        component="battery",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=1,
        total_fn=lambda device: device.battery.energy_charged_from_grid,
    ),
    VitaPowerDailyEnergySensorDescription(
        key="energy_discharged_today",
        translation_key="energy_discharged_today",
        component="battery",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=1,
        total_fn=lambda device: device.battery.energy_discharged,
    ),
    VitaPowerDailyEnergySensorDescription(
        key="energy_charged_today",
        translation_key="energy_charged_today",
        component="battery",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=1,
        total_fn=lambda device: device.battery.energy_charged,
    ),
)


def _register_description(readings, key: str) -> VitaPowerSensorDescription:
    """A passive reading. The coordinator owns every hardware request."""
    units = {
        "backup_voltage": (SensorDeviceClass.VOLTAGE, UnitOfElectricPotential.VOLT, 1),
        "backup_current": (SensorDeviceClass.CURRENT, UnitOfElectricCurrent.AMPERE, 1),
        "backup_power": (SensorDeviceClass.POWER, UnitOfPower.WATT, 0),
        "reactive_power": (SensorDeviceClass.REACTIVE_POWER, "var", 0),
        "apparent_power": (SensorDeviceClass.APPARENT_POWER, "VA", 0),
    }
    options = {}
    if key in STATES:
        options["device_class"] = SensorDeviceClass.ENUM
    elif key in units:
        device_class, unit, precision = units[key]
        options.update(
            native_unit_of_measurement=unit, device_class=device_class,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=precision,
        )
    component = "identity" if key == "ems_firmware_full" else (
        "inverter" if key in INVERTER else "battery"
    )
    return VitaPowerSensorDescription(
        key=key, translation_key=key, component=component,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda _: register_value(readings, key),
        **options,
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VitaPowerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the VitaPower sensor platform."""
    from .stable import build_meter
    async_add_entities([build_meter(entry.runtime_data["driver"])])
    async_add_entities(
        VitaPowerSensor(entry.runtime_data["driver"], description)
        for description in SENSOR_DESCRIPTIONS
    )
    readings = entry.runtime_data["driver"].readings
    async_add_entities(
        VitaPowerSensor(entry.runtime_data["driver"], _register_description(readings, key))
        for key in register_keys(readings)
    )
    async_add_entities(
        VitaPowerDailyEnergySensor(entry.runtime_data["driver"], description)
        for description in DAILY_ENERGY_DESCRIPTIONS
    )


from .entity import source_available

class VitaPowerSensor(VitaPowerEntity, SensorEntity):
    """Defines a VitaPower sensor."""

    entity_description: VitaPowerSensorDescription

    def __init__(
        self,
        runtime_data: VitaPowerRuntimeData,
        entity_description: VitaPowerSensorDescription,
    ) -> None:
        super().__init__(runtime_data, entity_description)
        self._runtime_data = runtime_data
        if entity_description.key == "firmware_status":
            self._attr_options = ["unknown", "verified", "changed"]
        elif entity_description.key == "ac_limit_status":
            self._attr_options = ["no_source", "firmware_unknown", "review_firmware",
                                  "review_increase", "invalid", "stale", "verified", "local_only"]
        elif entity_description.key == "dc_power_direction":
            self._attr_options = list(DIRECTIONS)
        elif entity_description.key == "inverter_work_mode":
            self._attr_options = list(WORK_MODES)
        elif entity_description.key in STATES:
            self._attr_options = list(STATES[entity_description.key])

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        if self.entity_description.key == "ac_power":
            self._reported_ac = None
            self.coordinator.ac_listeners.add(self._publish_ac)
            self.async_on_remove(lambda: self.coordinator.ac_listeners.discard(self._publish_ac))

    @callback
    def _publish_ac(self, stamp):
        if self.available and self.hass is not None:
            self.async_write_ha_state()
            self._reported_ac = stamp

    @callback
    def _handle_coordinator_update(self):
        if self.entity_description.key == "ac_power" and self.coordinator.last_update_success:
            stamp = self.coordinator.data.captured_s.get("inverter")
            if stamp is not None and stamp == getattr(self, "_reported_ac", None) and self.available:
                return
            self._reported_ac = stamp
        super()._handle_coordinator_update()

    def _soc_limits(self):
        settings = self._runtime_data.settings
        if (not source_available(settings, "settings") or settings.data.failed
                or monotonic() - settings.data.captured_s["settings"] > 360):
            return None
        cfg = settings.device.settings
        low, high = cfg.discharge_cutoff_soc, cfg.charge_cutoff_soc
        if not all(type(v) in (float, int) and 0 <= v <= 100 for v in (low, high)):
            return None
        return (max(10, low), high) if max(10, low) < high else None

    def _dispatch_sample(self):
        """Pair power and target from one cached 0x0880 block, never across sources."""
        power = None
        try:
            if not super().available:
                return None, None
            device = self.coordinator.device
            bus = device.modbus_unit
            if getattr(bus, "_closed", False):
                return None, None
            active = bus.fresh_ack("dispatch_active")
            if active is not None:
                # A matched write reply or a release. Check freshness once so
                # expiry cannot substitute a poll for just one of the fields.
                _, row = bus.last_seen
                power = checked("dispatch_power", row.get("dispatch_power"))
                target = row.get("dispatch_soc_target") if active is True else None
            else:
                block = device.dispatch
                power = checked("dispatch_power", block.power)
                ack = getattr(bus, "last_seen", None)
                if ack is not None and ack[0] > self.coordinator.data.captured_s["dispatch"]:
                    # An expired reply does not make an earlier poll current.
                    return power, None
                target = block.soc_target if block.active is True and block.mode == 2 else None
            target = checked("dispatch_soc_target", target)
            if power is None or target is None:
                return power, None
            # Allow only floating point noise around the native 0.4% steps.
            canonical = round(target * 2.5) / 2.5
            return power, canonical if abs(target - canonical) < 1e-9 else None
        except (AttributeError, KeyError, IndexError, TypeError, ValueError, ArithmeticError):
            return power, None

    @property
    def extra_state_attributes(self):
        key = self.entity_description.key
        if key in ADDRESSES or key in CODES:
            return register_attributes(self.coordinator, key) if self.available else None
        if key == "dispatch_power":
            # Do not attach a new target to an earlier state, even at equal W.
            sample = self._dispatch_sample()
            target = sample[1] if sample == getattr(self, "_dispatch_state", None) else None
            return {"dispatch_target_pct": target}
        if key == "ac_power":
            return {"vitapower_cadence": "ac900_soc4500"}
        if key == "ac_read_interval":
            return {"doel_ms": 900, "meting": "mediaan van maximaal 60 ontvangstintervallen",
                    "bronmeettijd": "onbekend"}
        if key == "dc_time_to_limit":
            limits = self._soc_limits()
            if limits is None:
                return {"status": "SOC-grenzen niet actueel"}
            dc = self.coordinator.device.battery.dc_power
            return {"ondergrens_pct": limits[0], "bovengrens_pct": limits[1],
                    "status": "in rust" if type(dc) in (float,int) and abs(dc) < 50
                              else "schatting bij constant DC-vermogen"}
        if key == "efficiency":
            return {"timing": "same_poll_receipts", "source_time": "unknown",
                    "soort": "Actueel omvormerrendement", "minimum_ac_en_dc_w": 300,
                    "maximaal_ontvangstverschil_s": 1}
        if key == "firmware_status":
            fw = self.coordinator.firmware
            version = fw.version
            if version is None:
                return None
            return {"ems": version.ems, "inverter": version.inverter,
                    "second_field_0645": version.arm, "bms_raw": version.bms_raw,
                    "revision": fw.revision}
        if key in ("ac_limit_status", "charge_ac_limit_w", "discharge_ac_limit_w"):
            ac = self.coordinator.ac_limits
            fw = self.coordinator.firmware
            pair = ac.current(fw)
            if pair is not None:
                return {"source": "local_ha", "app_limits": "unknown", "revision": ac.revision,
                        "charge_w": pair.charge_w, "discharge_w": pair.discharge_w,
                        "status": ac.status(fw)}
        return super().extra_state_attributes

    @property
    @override
    def available(self) -> bool:
        """A partial failure must not leave plausible but outdated diagnostics."""
        return self.native_value is not None

    @property
    @override
    def native_value(self) -> StateType:
        key = self.entity_description.key
        if key == "dispatch_power":
            self._dispatch_state = self._dispatch_sample()
            return self._dispatch_state[0]
        if not super().available:
            return None
        if key in ("dispatch_duration","dispatch_soc_target"):
            value=self.coordinator.device.modbus_unit.fresh_ack(key)
            if value is not None:
                return checked(key,value)
        if key in ("firmware_status", "ac_limit_status", "charge_ac_limit_w", "discharge_ac_limit_w"):
            fw = self.coordinator.firmware
            ac = self.coordinator.ac_limits
            if key == "firmware_status":
                return fw.status
            if key == "ac_limit_status":
                return ac.status(fw)
            pair = ac.current(fw)
            if pair is None:
                return None
            return pair.charge_w if key == "charge_ac_limit_w" else pair.discharge_w
        if key == "efficiency" and (not all(source_available(self.coordinator,k) for k in ("inverter","battery"))
                or abs(self.coordinator.data.captured_s["inverter"]-self.coordinator.data.captured_s["battery"])>1):
            return None
        device = self.coordinator.device
        try:
            if key == "dc_time_to_limit":
                return read_extra(device, key, self._soc_limits())
            value = self.entity_description.value_fn(device)
            return checked(key, value)
        except (AttributeError, KeyError, TypeError, ValueError, ArithmeticError):
            # Partial cached objects and undecodable values remain unknown.
            return None


@dataclass
class DailyEnergyExtraStoredData(ExtraStoredData):
    """A validated per-entity checkpoint, with the original three b37 keys."""

    day: str
    start: float | None
    last_total: float | None
    schema: int = 1
    sampled_at: str | None = None
    source: str | None = None
    known_ticks: int = 0
    uncertain_ticks: int = 0
    quality: str | None = None
    reset: bool = False

    @override
    def as_dict(self) -> dict[str, Any]:
        if self.schema == 1:
            return dict(day=self.day, start=self.start, last_total=self.last_total)
        return asdict(self)

    @classmethod
    def from_dict(cls, restored: dict[str, Any]) -> Self | None:
        """Reject malformed state instead of silently manufacturing a baseline."""
        fields = restore_fields(restored)
        return cls(**fields) if fields is not None else None


class VitaPowerDailyEnergySensor(VitaPowerEntity, SensorEntity, RestoreEntity):
    """Today's known increase in one lifetime counter, in the configured HA zone."""

    entity_description: VitaPowerDailyEnergySensorDescription
    _counter: DailyCounter | None = None

    @override
    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        extra = await self.async_get_last_extra_data()
        restored = None
        if extra is not None:
            try:
                restored = DailyEnergyExtraStoredData.from_dict(extra.as_dict())
            except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
                # Malformed restore data must not interrupt platform startup.
                restored = None
        self._counter = DailyCounter.restore(
            restored.as_dict() if restored is not None else None, dt_util.now()
        )
        self._track_total()
        if (self.entity_description.key == "energy_charged_today" and
                self._counter.quality == "late" and "recorder" in self.hass.config.components):
            from homeassistant.helpers.start import async_at_started
            self.async_on_remove(async_at_started(self.hass, self._recover_start))
        self.async_on_remove(
            async_track_time_change(
                self.hass, self._async_midnight, hour=0, minute=0, second=0
            )
        )

    @callback
    def _async_midnight(self, now: datetime) -> None:
        """Refresh the display. A timer cannot turn a cached value into a sample."""
        self.async_write_ha_state()

    async def _recover_start(self, *_):
        """Recover a missing start only from this device's own monotone history."""
        counter = self._counter
        if not counter or counter.quality != "late" or counter.source != "received":
            return
        try:
            from homeassistant.components.recorder import get_instance, history
            from homeassistant.helpers import entity_registry as er
            from .entity import entity_unique_id
            from .const import DOMAIN
            now = dt_util.now()
            day = now.date()
            if counter.day != day or counter.pending:
                return
            midnight = dt_util.as_utc(dt_util.start_of_local_day(now))
            serial = self.coordinator.device.serial_number
            source = er.async_get(self.hass).async_get_entity_id(
                "sensor", DOMAIN, entity_unique_id(serial, "energy_charged")
            )
            if not source:
                return
            rows = await get_instance(self.hass).async_add_executor_job(
                history.get_significant_states, self.hass, midnight, dt_util.utcnow(), [source]
            )
            records = rows.get(source, [])
            if (not records or records[0].last_updated > midnight or
                    records[0].attributes.get("unit_of_measurement") != "kWh"):
                return
            if (self._counter is counter and counter.recover_day(day, [r.state for r in records])
                    and self.hass is not None):
                self.async_write_ha_state()
        except Exception:
            import logging
            logging.getLogger(__name__).warning("VitaPower day start unavailable", exc_info=True)

    def _track_total(self) -> None:
        if self._counter is None:
            # The coordinator may notify us while restore is still awaiting data.
            return
        if not super().available:
            self._counter.pending = "missing"
            return
        data = self.coordinator.data
        stamp = getattr(data, "battery_sampled_at", None)
        source = "sampled"
        if stamp is None:
            stamp = getattr(data, "battery_received_at", None)
            source = "received"
        resets = getattr(data, "battery_resets", frozenset())
        if type(resets) is not frozenset or not resets.issubset(
            description.key for description in DAILY_ENERGY_DESCRIPTIONS
        ):
            self._counter.pending = "invalid_reset"
            return
        try:
            total = self.entity_description.total_fn(self.coordinator.device)
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            total = None
        self._counter.observe(
            dt_util.now(), stamp, total,
            source=source, reset=self.entity_description.key in resets,
        )

    @override
    def _handle_coordinator_update(self) -> None:
        if self.coordinator.ac_only and self.coordinator.last_update_success:
            return
        self._track_total()
        super()._handle_coordinator_update()

    @property
    @override
    def native_value(self) -> float | None:
        if self._counter is None or not super().available:
            return None
        return self._counter.value(dt_util.now().date())

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        if self._counter is None:
            return {"daily_quality": "missing"}
        attrs = self._counter.attributes(dt_util.now().date())
        if not super().available:
            attrs["daily_quality"] = "missing"
        return attrs

    @property
    @override
    def extra_restore_state_data(self) -> DailyEnergyExtraStoredData | None:
        if self._counter is None:
            return None
        return DailyEnergyExtraStoredData(**self._counter.checkpoint(dt_util.now().date()))
