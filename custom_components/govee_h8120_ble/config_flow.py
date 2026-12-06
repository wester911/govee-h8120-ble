"""Config flow for GoveeLife Nugget Ice Maker Pro (H8120 BLE)."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_ADDRESS, CONF_NAME
from homeassistant.helpers.device_registry import format_mac

from .const import BLE_LOCAL_NAME_PREFIX, DEFAULT_NAME, DOMAIN


class H8120ConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for GoveeLife H8120 BLE."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovery_info: BluetoothServiceInfoBleak | None = None
        self._discovered_devices: dict[str, BluetoothServiceInfoBleak] = {}

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle discovery via Home Assistant Bluetooth / ESPHome proxy."""
        unique_id = format_mac(discovery_info.address)
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()

        self._discovery_info = discovery_info
        self.context["title_placeholders"] = {
            "name": discovery_info.name or DEFAULT_NAME,
            "address": discovery_info.address.upper(),
        }
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm Bluetooth discovery in the UI."""
        assert self._discovery_info is not None
        if user_input is not None:
            name = (user_input.get(CONF_NAME) or DEFAULT_NAME).strip()
            return self.async_create_entry(
                title=name,
                data={
                    CONF_ADDRESS: self._discovery_info.address.upper(),
                    CONF_NAME: name,
                },
            )

        return self.async_show_form(
            step_id="bluetooth_confirm",
            data_schema=vol.Schema(
                {vol.Optional(CONF_NAME, default=DEFAULT_NAME): str}
            ),
            description_placeholders={
                "name": self._discovery_info.name or DEFAULT_NAME,
                "address": self._discovery_info.address.upper(),
            },
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle manual or discovered setup from Settings -> Devices & services."""
        errors: dict[str, str] = {}

        if user_input is not None:
            raw_address = user_input[CONF_ADDRESS].strip().upper()
            unique_id = format_mac(raw_address)
            if len(unique_id.replace(":", "")) != 12:
                errors[CONF_ADDRESS] = "invalid_address"
            else:
                await self.async_set_unique_id(unique_id, raise_on_progress=False)
                self._abort_if_unique_id_configured()
                name = (user_input.get(CONF_NAME) or DEFAULT_NAME).strip()
                return self.async_create_entry(
                    title=name,
                    data={
                        CONF_ADDRESS: raw_address,
                        CONF_NAME: name,
                    },
                )

        current_ids = self._async_current_ids()
        for info in async_discovered_service_info(self.hass, connectable=True):
            unique_id = format_mac(info.address)
            if unique_id in current_ids:
                continue
            if info.name and info.name.upper().startswith(BLE_LOCAL_NAME_PREFIX):
                self._discovered_devices[info.address.upper()] = info

        if self._discovered_devices:
            address_field: Any = vol.In(
                {
                    addr: f"{info.name} ({addr})"
                    for addr, info in self._discovered_devices.items()
                }
            )
        else:
            address_field = str

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ADDRESS): address_field,
                    vol.Optional(CONF_NAME, default=DEFAULT_NAME): str,
                }
            ),
            errors=errors,
        )
