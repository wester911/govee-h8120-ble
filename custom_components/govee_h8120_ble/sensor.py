"""Sensor platform for GoveeLife H8120 BLE."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from . import H8120ConfigEntry
from .const import MODE_OPTIONS
from .coordinator import H8120Coordinator
from .entity import H8120Entity
from .protocol import H8120State


@dataclass(frozen=True, kw_only=True)
class H8120SensorDescription(SensorEntityDescription):
    """Describes an H8120 sensor entity."""

    value_fn: Callable[[H8120State], StateType]


SENSORS: tuple[H8120SensorDescription, ...] = (
    H8120SensorDescription(
        key="mode",
        translation_key="mode",
        device_class=SensorDeviceClass.ENUM,
        options=MODE_OPTIONS,
        icon="mdi:state-machine",
        value_fn=lambda state: state.mode,
    ),
    H8120SensorDescription(
        key="internal_temperature",
        translation_key="internal_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        value_fn=lambda state: state.internal_temp_c,
    ),
    H8120SensorDescription(
        key="runtime",
        translation_key="runtime",
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda state: state.runtime_minutes,
    ),
    H8120SensorDescription(
        key="alert_code",
        translation_key="alert_code",
        icon="mdi:alert-circle-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda state: (
            f"0x{state.alert_code:02X}" if state.alert_code is not None else None
        ),
    ),
    H8120SensorDescription(
        key="ble_rssi",
        translation_key="ble_rssi",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda state: state.rssi,
    ),
    H8120SensorDescription(
        key="ble_reconnects",
        translation_key="ble_reconnects",
        state_class=SensorStateClass.TOTAL_INCREASING,
        icon="mdi:bluetooth-connect",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda state: state.reconnect_count,
    ),
    H8120SensorDescription(
        key="register_28",
        translation_key="register_28",
        icon="mdi:chip",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda state: state.reg_28_hex,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: H8120ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up GoveeLife H8120 sensor entities."""
    coordinator = entry.runtime_data
    async_add_entities(
        H8120Sensor(coordinator, description) for description in SENSORS
    )


class H8120Sensor(H8120Entity, SensorEntity):
    """Sensor entity for GoveeLife H8120 telemetry and diagnostics."""

    entity_description: H8120SensorDescription

    def __init__(
        self,
        coordinator: H8120Coordinator,
        description: H8120SensorDescription,
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> StateType:
        """Return the current sensor value."""
        return self.entity_description.value_fn(self.coordinator.data)
