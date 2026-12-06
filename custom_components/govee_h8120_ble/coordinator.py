"""Home Assistant polling coordinator for GoveeLife H8120 BLE."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
import logging

from bleak import BleakError
from bleak.backends.device import BLEDevice

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import H8120BleClient
from .const import DOMAIN, POLL_INTERVAL_SECONDS
from .protocol import H8120State

_LOGGER = logging.getLogger(__name__)


class H8120Coordinator(DataUpdateCoordinator[H8120State]):
    """Coordinates short connect-poll-disconnect cycles and on-demand commands."""

    def __init__(self, hass: HomeAssistant, address: str, name: str) -> None:
        self.address = address.upper()
        self.device_name = name
        self._cancel_ble_callback: Callable[[], None] | None = None
        self._refresh_on_adv_scheduled = False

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
            update_interval=timedelta(seconds=POLL_INTERVAL_SECONDS),
        )
        self.data = self.client.state

    @property
    def available(self) -> bool:
        """Return True when last poll succeeded or within transient-miss grace window."""
        return self.client.is_available()

    def _get_ble_device(self) -> BLEDevice | None:
        """Fetch the freshest connectable BLEDevice across all HA adapters/proxies."""
        return bluetooth.async_ble_device_from_address(
            self.hass, self.address, connectable=True
        )

    @callback
    def _handle_client_update(self) -> None:
        """Push updated state snapshot immediately to all subscribed HA entities."""
        self.async_set_updated_data(self.client.state)

    @callback
    def _handle_bluetooth_event(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        _change: bluetooth.BluetoothChange,
    ) -> None:
        """Passively track RSSI from advertisements and trigger immediate first poll."""
        if service_info.rssi is not None and self.client.state.rssi != service_info.rssi:
            self.client.state.rssi = service_info.rssi
            if self.client.is_available():
                self.async_set_updated_data(self.client.state)

        # If entities are currently unavailable (e.g. right after plugging the proxy
        # back in), kick off one immediate poll instead of waiting up to 60 s.
        if not self.client.is_available() and not self._refresh_on_adv_scheduled:
            self._refresh_on_adv_scheduled = True
            self.hass.async_create_task(self._async_refresh_after_adv())

    async def _async_refresh_after_adv(self) -> None:
        try:
            await self.async_request_refresh()
        finally:
            self._refresh_on_adv_scheduled = False

    async def _async_update_data(self) -> H8120State:
        """Run one short (~3 s) connect-poll-disconnect cycle."""
        try:
            await self.client.async_poll()
        except (BleakError, TimeoutError, OSError) as err:
            if not self.client.is_available():
                raise UpdateFailed(f"Error polling Govee H8120 ({self.address}): {err}") from err
            _LOGGER.debug(
                "Transient poll miss on %s (%s); holding last state inside grace window",
                self.address,
                err,
            )
        return self.client.state

    async def async_start(self) -> None:
        """Register passive RSSI callback and run initial poll (non-fatal if offline)."""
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
        await self.async_refresh()

    async def async_stop(self) -> None:
        """Unsubscribe from HA Bluetooth callbacks and release any active BLE session."""
        if self._cancel_ble_callback is not None:
            self._cancel_ble_callback()
            self._cancel_ble_callback = None
        await self.client.stop()
