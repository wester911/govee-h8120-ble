"""Base entity for GoveeLife H8120 BLE."""

from __future__ import annotations

from homeassistant.helpers.device_registry import (
    CONNECTION_BLUETOOTH,
    DeviceInfo,
    format_mac,
)
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER, MODEL
from .coordinator import H8120Coordinator


class H8120Entity(CoordinatorEntity[H8120Coordinator]):
    """Shared base entity linking all H8120 entities to one HA Device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: H8120Coordinator, unique_suffix: str) -> None:
        super().__init__(coordinator)
        mac_norm = format_mac(coordinator.address)
        self._attr_unique_id = f"{mac_norm}_{unique_suffix}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, mac_norm)},
            connections={(CONNECTION_BLUETOOTH, mac_norm)},
            manufacturer=MANUFACTURER,
            model=MODEL,
            name=coordinator.device_name,
        )

    @property
    def available(self) -> bool:
        """Return availability shielded by the coordinator's reconnect grace window."""
        return self.coordinator.available
