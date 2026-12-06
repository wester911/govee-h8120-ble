"""Ambient light platform for GoveeLife H8120 BLE."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from bleak import BleakError

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_RGB_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import H8120ConfigEntry
from .const import RGB_DEBOUNCE_SECONDS
from .coordinator import H8120Coordinator
from .entity import H8120Entity

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: H8120ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up GoveeLife H8120 ambient light entity."""
    async_add_entities([H8120AmbientLight(entry.runtime_data)])


class H8120AmbientLight(H8120Entity, RestoreEntity, LightEntity):
    """Ambient RGB night light on the H8120 (`3A 1B 01` + `3A B6 15 FC`)."""

    _attr_translation_key = "ambient_light"
    _attr_supported_color_modes = {ColorMode.RGB}
    _attr_color_mode = ColorMode.RGB

    def __init__(self, coordinator: H8120Coordinator) -> None:
        super().__init__(coordinator, "ambient_light")
        self._rgb_debounce_task: asyncio.Task[None] | None = None

    async def async_will_remove_from_hass(self) -> None:
        """Cancel any pending debounced RGB write when entity is unloaded."""
        self._cancel_rgb_debounce()
        await super().async_will_remove_from_hass()

    def _cancel_rgb_debounce(self) -> None:
        if self._rgb_debounce_task is not None and not self._rgb_debounce_task.done():
            self._rgb_debounce_task.cancel()
        self._rgb_debounce_task = None

    async def _async_send_debounced_rgb(self, rgb_color: tuple[int, int, int]) -> None:
        """Coalesce rapid HA color-wheel drags into a single 3A B6 BLE write."""
        try:
            await asyncio.sleep(RGB_DEBOUNCE_SECONDS)
            await self.coordinator.client.async_set_light(
                turn_on=True,
                rgb_color=rgb_color,
            )
        except asyncio.CancelledError:
            return
        except BleakError as err:
            _LOGGER.warning(
                "Failed to send debounced RGB color to %s: %s",
                self.coordinator.device_name,
                err,
            )

    async def async_added_to_hass(self) -> None:
        """Restore last RGB color since AA 1B 01 only reports power and brightness."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is not None:
            rgb = last_state.attributes.get(ATTR_RGB_COLOR)
            if isinstance(rgb, (list, tuple)) and len(rgb) == 3:
                self.coordinator.data.light_rgb = (int(rgb[0]), int(rgb[1]), int(rgb[2]))

    @property
    def is_on(self) -> bool | None:
        """Return True if the ambient light is on."""
        return self.coordinator.data.light_on

    @property
    def brightness(self) -> int | None:
        """Return HA brightness (1..255) scaled from device percent (1..100)."""
        pct = self.coordinator.data.light_brightness_pct
        if pct is None:
            return None
        return max(1, min(255, round(pct * 255 / 100)))

    @property
    def rgb_color(self) -> tuple[int, int, int]:
        """Return cached RGB tuple."""
        return self.coordinator.data.light_rgb

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on ambient light and optionally update brightness and/or RGB color."""
        brightness_pct: int | None = None
        if ATTR_BRIGHTNESS in kwargs:
            brightness_pct = max(1, min(100, round(int(kwargs[ATTR_BRIGHTNESS]) * 100 / 255)))

        rgb_color: tuple[int, int, int] | None = None
        if ATTR_RGB_COLOR in kwargs:
            raw_rgb = kwargs[ATTR_RGB_COLOR]
            rgb_color = (int(raw_rgb[0]), int(raw_rgb[1]), int(raw_rgb[2]))

        self._cancel_rgb_debounce()

        # Debounce rapid color-wheel drags (RGB-only updates while already on)
        # so dragging the wheel sends 1 final 3A B6 frame instead of flooding UART.
        if rgb_color is not None and brightness_pct is None and self.is_on:
            self.coordinator.data.light_rgb = rgb_color
            self.async_write_ha_state()
            self._rgb_debounce_task = asyncio.create_task(
                self._async_send_debounced_rgb(rgb_color)
            )
            return

        try:
            await self.coordinator.client.async_set_light(
                turn_on=True,
                brightness_pct=brightness_pct,
                rgb_color=rgb_color,
            )
        except BleakError as err:
            raise HomeAssistantError(
                f"Failed to update ambient light on {self.coordinator.device_name}: {err}"
            ) from err

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off ambient light."""
        self._cancel_rgb_debounce()
        try:
            await self.coordinator.client.async_set_light(turn_on=False)
        except BleakError as err:
            raise HomeAssistantError(
                f"Failed to turn off ambient light on {self.coordinator.device_name}: {err}"
            ) from err
