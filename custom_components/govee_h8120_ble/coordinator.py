"""Home Assistant push coordinator for GoveeLife H8120 BLE."""

from __future__ import annotations

from collections.abc import Callable
import logging

from bleak.backends.device import BLEDevice

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .client import H8120BleClient
from .const import DOMAIN
from .protocol import H8120State

_LOGGER = logging.getLogger(__name__)


class H8120Coordinator(DataUpdateCoordinator[H8120State]):
    """Coordinates push updates and BLE proxy routing for one H8120."""

    def __init__(self, hass: HomeAssistant, address: str, name: str) -> None:
        self.address = address.upper()
        self.device_name = name
        self._cancel_ble_callback: Callable[[], None] | None = None

        self.client = H8120BleClient(
            address=self.address,
            name=self.device_name,
            ble_device_callback=self._get_ble_device,
            on_state_update=self._handle_client_update,
        )

        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{self.address}",
            update_interval=None,  # Pure local_push + client supervisor keep-alive
        )
        self.data = self.client.state

    @property
    def available(self) -> bool:
        """Return True when connected or inside the brief reconnect grace window."""
        return self.client.is_available()

    def _get_ble_device(self) -> BLEDevice | None:
        """Fetch the freshest connectable BLEDevice across all HA adapters/proxies."""
        return bluetooth.async_ble_device_from_address(
            self.hass, self.address, connectable=True
        )

    @callback
    def _handle_client_update(self) -> None:
        """Push updated state snapshot to all subscribed HA entities."""
        self.async_set_updated_data(self.client.state)

    @callback
    def _handle_bluetooth_event(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        _change: bluetooth.BluetoothChange,
    ) -> None:
        """Wake reconnect loop and refresh RSSI whenever HA sees an advertisement."""
        self.client.notify_advertisement_seen(service_info.rssi)

    async def async_start(self) -> None:
        """Register HA Bluetooth listener and start persistent BLE supervisor."""
        if last_info := bluetooth.async_last_service_info(
            self.hass, self.address, connectable=True
        ):
            self.client.state.rssi = last_info.rssi

        self._cancel_ble_callback = bluetooth.async_register_callback(
            self.hass,
            self._handle_bluetooth_event,
            bluetooth.BluetoothCallbackMatcher(
                address=self.address,
                connectable=True,
            ),
            bluetooth.BluetoothScanningMode.ACTIVE,
        )
        self.client.start()
        # Wait briefly for first connect so entities populate right away when online,
        # without blocking HA startup if the unit happens to be unplugged.
        await self.client.wait_until_connected(timeout=6.0)

    async def async_stop(self) -> None:
        """Unsubscribe from HA Bluetooth callbacks and disconnect BLE cleanly."""
        if self._cancel_ble_callback is not None:
            self._cancel_ble_callback()
            self._cancel_ble_callback = None
        await self.client.stop()
