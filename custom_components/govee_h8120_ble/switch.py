"""Switch platform for GoveeLife H8120 BLE."""

from __future__ import annotations

from typing import Any

from bleak import BleakError

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import H8120ConfigEntry
from .coordinator import H8120Coordinator
from .entity import H8120Entity
from .protocol import ActionBlockedError


async def async_setup_entry(
    hass: HomeAssistant,
    entry: H8120ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up GoveeLife H8120 switch entities."""
    async_add_entities([H8120IceMakingSwitch(entry.runtime_data)])


class H8120IceMakingSwitch(H8120Entity, SwitchEntity):
    """Switch to start or stop ice making (`33 01 01` / `33 01 00`)."""

    _attr_translation_key = "ice_making"
    _attr_device_class = SwitchDeviceClass.SWITCH
    _attr_icon = "mdi:snowflake"

    def __init__(self, coordinator: H8120Coordinator) -> None:
        super().__init__(coordinator, "ice_making")

    @property
    def is_on(self) -> bool | None:
        """Return True if the machine is actively making ice."""
        return self.coordinator.data.is_making_ice

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Start making ice."""
        try:
            await self.coordinator.client.async_set_ice_making(True)
        except (ActionBlockedError, BleakError) as err:
            raise HomeAssistantError(
                f"Failed to start ice making on {self.coordinator.device_name}: {err}"
            ) from err

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Stop making ice (put into Standby)."""
        try:
            await self.coordinator.client.async_set_ice_making(False)
        except (ActionBlockedError, BleakError) as err:
            raise HomeAssistantError(
                f"Failed to stop ice making on {self.coordinator.device_name}: {err}"
            ) from err
