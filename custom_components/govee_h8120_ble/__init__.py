"""The GoveeLife Nugget Ice Maker Pro (H8120 BLE) integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS, CONF_NAME, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant

from .const import DEFAULT_NAME
from .coordinator import H8120Coordinator

type H8120ConfigEntry = ConfigEntry[H8120Coordinator]

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.LIGHT,
    Platform.SENSOR,
    Platform.SWITCH,
]


async def async_setup_entry(hass: HomeAssistant, entry: H8120ConfigEntry) -> bool:
    """Set up GoveeLife H8120 BLE from a config entry."""
    address: str = entry.data[CONF_ADDRESS]
    name: str = entry.data.get(CONF_NAME) or entry.title or DEFAULT_NAME

    coordinator = H8120Coordinator(hass, address=address, name=name)
    entry.runtime_data = coordinator

    await coordinator.async_start()

    async def _async_stop_on_shutdown(_event: Event) -> None:
        await coordinator.async_stop()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop_on_shutdown)
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: H8120ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_entry_platforms(entry, PLATFORMS)
    await entry.runtime_data.async_stop()
    return unload_ok
