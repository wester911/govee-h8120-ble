"""Binary sensor platform for GoveeLife H8120 BLE."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import H8120ConfigEntry
from .coordinator import H8120Coordinator
from .entity import H8120Entity
from .protocol import H8120State


@dataclass(frozen=True, kw_only=True)
class H8120BinarySensorDescription(BinarySensorEntityDescription):
    """Describes an H8120 binary sensor."""

    value_fn: Callable[[H8120State], bool | None]


BINARY_SENSORS: tuple[H8120BinarySensorDescription, ...] = (
    H8120BinarySensorDescription(
        key="ice_full",
        translation_key="ice_full",
        icon="mdi:snowflake-check",
        value_fn=lambda state: state.ice_full,
    ),
    H8120BinarySensorDescription(
        key="add_water",
        translation_key="add_water",
        device_class=BinarySensorDeviceClass.PROBLEM,
        icon="mdi:water-alert",
        value_fn=lambda state: state.add_water,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: H8120ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up GoveeLife H8120 binary sensor entities."""
    coordinator = entry.runtime_data
    async_add_entities(
        H8120BinarySensor(coordinator, description) for description in BINARY_SENSORS
    )


class H8120BinarySensor(H8120Entity, BinarySensorEntity):
    """Binary sensor for Ice Full and Add Water alerts."""

    entity_description: H8120BinarySensorDescription

    def __init__(
        self,
        coordinator: H8120Coordinator,
        description: H8120BinarySensorDescription,
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        """Return True if the alert condition is active."""
        return self.entity_description.value_fn(self.coordinator.data)
