"""Resilient persistent BLE client for GoveeLife H8120 via ESPHome Bluetooth Proxy."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
import time

from bleak import BleakError
from bleak.backends.device import BLEDevice
from bleak_retry_connector import (
    BleakClientWithServiceCache,
    BleakNotFoundError,
    close_stale_connections_by_address,
    establish_connection,
)

from .const import (
    AVAILABILITY_GRACE_SECONDS,
    BLE_PSK,
    CHAR_NOTIFY_UUID,
    CHAR_WRITE_UUID,
    HANDSHAKE_TIMEOUT_SECONDS,
    KEEPALIVE_INTERVAL_SECONDS,
    KEEPALIVE_REPLY_TIMEOUT_SECONDS,
    MAX_MISSED_KEEPALIVES,
    MIN_WRITE_SPACING_SECONDS,
    RECONNECT_BACKOFF_SECONDS,
    RECOVERY_READ_SPACING_SECONDS,
    RECOVERY_SETTLE_SECONDS,
)
from .protocol import (
    KEEPALIVE_QUERY,
    RECOVERY_QUERIES,
    H8120State,
    build_frame,
    build_handshake_e701,
    build_handshake_e702,
    build_ice_making_cmd,
    build_light_brightness_cmd,
    build_light_power_cmd,
    build_light_rgb_cmd,
    decrypt_frame,
    encrypt_frame,
    parse_frame,
)

_LOGGER = logging.getLogger(__name__)


class H8120BleClient:
    """Manages a persistent encrypted BLE session with stale-link detection."""

    def __init__(
        self,
        address: str,
        name: str,
        ble_device_callback: Callable[[], BLEDevice | None],
        on_state_update: Callable[[], None],
    ) -> None:
        self.address = address.upper()
        self.name = name
        self._ble_device_callback = ble_device_callback
        self._on_state_update = on_state_update

        self.state = H8120State()

        self._client: BleakClientWithServiceCache | None = None
        self._session_key: bytes | None = None
        self._handshake_complete = False
        self._e701_event = asyncio.Event()
        self._e702_event = asyncio.Event()
        self._aa01_event = asyncio.Event()
        self._connected_event = asyncio.Event()
        self._disconnected_event = asyncio.Event()
        self._wake_reconnect_event = asyncio.Event()
        self._write_lock = asyncio.Lock()

        self._last_write_monotonic: float = 0.0
        self._ever_connected = False
        self._disconnected_since: float | None = None
        self._missed_keepalives = 0

        self._stop_requested = False
        self._supervisor_task: asyncio.Task[None] | None = None
        self._grace_expiry_handle: asyncio.TimerHandle | None = None

    @property
    def is_connected(self) -> bool:
        """Return True when GATT link is connected and handshake has succeeded."""
        return (
            self._client is not None
            and self._client.is_connected
            and self._handshake_complete
            and self._session_key is not None
        )

    def is_available(self, now: float | None = None) -> bool:
        """Return True when connected or within the brief reconnect grace window."""
        if self.is_connected:
            return True
        if not self._ever_connected or self._disconnected_since is None:
            return False
        current = time.monotonic() if now is None else now
        return (current - self._disconnected_since) < AVAILABILITY_GRACE_SECONDS

    def start(self) -> None:
        """Start the background connection/keep-alive supervisor task."""
        if self._supervisor_task is not None and not self._supervisor_task.done():
            return
        self._stop_requested = False
        self._supervisor_task = asyncio.create_task(
            self._supervisor_loop(),
            name=f"govee_h8120_ble_{self.address}",
        )

    async def stop(self) -> None:
        """Stop supervisor task and cleanly disconnect BLE."""
        self._stop_requested = True
        self._cancel_grace_timer()
        self._disconnected_event.set()
        self._wake_reconnect_event.set()

        if self._supervisor_task is not None:
            self._supervisor_task.cancel()
            try:
                await self._supervisor_task
            except asyncio.CancelledError:
                pass
            self._supervisor_task = None

        await self._disconnect_quietly(clear_stale=False)

    def notify_advertisement_seen(self, rssi: int | None) -> None:
        """Called by HA Bluetooth callback when a fresh advertisement arrives."""
        changed = False
        if rssi is not None and self.state.rssi != rssi:
            self.state.rssi = rssi
            changed = True
        if not self.is_connected:
            self._wake_reconnect_event.set()
        if changed:
            self._on_state_update()

    def _schedule_grace_expiry(self) -> None:
        """Ensure HA entities flip to unavailable right when grace period expires."""
        self._cancel_grace_timer()
        loop = asyncio.get_running_loop()
        self._grace_expiry_handle = loop.call_later(
            AVAILABILITY_GRACE_SECONDS + 0.5,
            self._on_grace_expired,
        )

    def _cancel_grace_timer(self) -> None:
        if self._grace_expiry_handle is not None:
            self._grace_expiry_handle.cancel()
            self._grace_expiry_handle = None

    def _on_grace_expired(self) -> None:
        self._grace_expiry_handle = None
        if not self.is_connected:
            _LOGGER.warning(
                "Govee H8120 (%s) remained disconnected past %.0fs grace window; marking unavailable",
                self.address,
                AVAILABILITY_GRACE_SECONDS,
            )
            self._on_state_update()

    def _handle_ble_disconnect(self, _client: BleakClientWithServiceCache) -> None:
        """Bleak disconnected callback."""
        was_ready = self._handshake_complete
        self._handshake_complete = False
        self._session_key = None
        self._connected_event.clear()
        if self._ever_connected and self._disconnected_since is None:
            self._disconnected_since = time.monotonic()
            self._schedule_grace_expiry()
        self._disconnected_event.set()
        if was_ready and not self._stop_requested:
            _LOGGER.debug("Govee H8120 (%s) BLE disconnected; will auto-reconnect", self.address)

    def _handle_notification(self, _sender: object, data: bytearray) -> None:
        """Decrypt and dispatch incoming notifications from CHAR_NOTIFY_UUID."""
        raw = bytes(data)
        if len(raw) != 20:
            _LOGGER.debug("Ignoring short BLE frame (%d bytes): %s", len(raw), raw.hex())
            return

        # Critical ordering: E7 02 ACK is still encrypted with PSK, so only
        # switch to session_key decryption after _handshake_complete is True.
        if self._handshake_complete and self._session_key is not None:
            frame = decrypt_frame(self._session_key, raw)
            result = parse_frame(frame, self.state)
            if result.is_keepalive_reply:
                self._aa01_event.set()
            if frame[:3] != b"\xee\xf0\x01" and not (
                result.is_keepalive_reply and not result.state_changed
            ):
                _LOGGER.debug(
                    "RX %s: %s (changed=%s)",
                    self.address,
                    frame.hex(" "),
                    result.state_changed,
                )
            if result.state_changed:
                self._on_state_update()
            return

        frame_psk = decrypt_frame(BLE_PSK, raw)
        if frame_psk[:2] == b"\xe7\x01":
            self._session_key = frame_psk[2:18]
            self._e701_event.set()
        elif frame_psk[:2] == b"\xe7\x02":
            self._handshake_complete = True
            self._e702_event.set()

    async def _write_encrypted(self, key: bytes, frame20: bytes) -> None:
        """Write one encrypted 20-byte frame with inter-write pacing."""
        async with self._write_lock:
            client = self._client
            if client is None or not client.is_connected:
                raise BleakError("Not connected to Govee H8120")

            elapsed = time.monotonic() - self._last_write_monotonic
            if elapsed < MIN_WRITE_SPACING_SECONDS:
                await asyncio.sleep(MIN_WRITE_SPACING_SECONDS - elapsed)

            if frame20[:2] != b"\xaa\x01":
                _LOGGER.debug("TX %s: %s", self.address, frame20[:10].hex(" "))
            encrypted = encrypt_frame(key, frame20)
            await client.write_gatt_char(CHAR_WRITE_UUID, encrypted, response=True)
            self._last_write_monotonic = time.monotonic()

    async def _connect_and_handshake(self) -> None:
        """Establish BLE link via bleak_retry_connector and complete E7 handshake."""
        ble_device = self._ble_device_callback()
        if ble_device is None:
            raise BleakNotFoundError(
                f"Device {self.address} not currently visible to any HA Bluetooth adapter/proxy"
            )

        self._session_key = None
        self._handshake_complete = False
        self._e701_event.clear()
        self._e702_event.clear()
        self._aa01_event.clear()
        self._disconnected_event.clear()
        self._missed_keepalives = 0

        client = await establish_connection(
            BleakClientWithServiceCache,
            ble_device,
            self.name,
            disconnected_callback=self._handle_ble_disconnect,
            use_services_cache=True,
            ble_device_callback=self._ble_device_callback,
            max_attempts=3,
        )
        self._client = client

        try:
            await client.start_notify(CHAR_NOTIFY_UUID, self._handle_notification)

            await self._write_encrypted(BLE_PSK, build_handshake_e701())
            await asyncio.wait_for(self._e701_event.wait(), timeout=HANDSHAKE_TIMEOUT_SECONDS)

            await self._write_encrypted(BLE_PSK, build_handshake_e702())
            await asyncio.wait_for(self._e702_event.wait(), timeout=HANDSHAKE_TIMEOUT_SECONDS)
        except Exception:
            await self._disconnect_quietly(clear_stale=True)
            raise

        if self._ever_connected:
            self.state.reconnect_count += 1
        self._ever_connected = True
        self._disconnected_since = None
        self._cancel_grace_timer()
        self._connected_event.set()

        _LOGGER.info(
            "Connected to Govee H8120 (%s) and completed BLE handshake (reconnects=%d)",
            self.address,
            self.state.reconnect_count,
        )
        self._on_state_update()

    async def _run_state_recovery(self) -> None:
        """Gently read all safe baseline registers after brief post-handshake settle."""
        if not self.is_connected or self._session_key is None:
            return
        # Allow the H8120 radio module ~1.5 s to sync registers with the appliance MCU
        # after a BLE reconnect (avoids a transient AA 01 = 00 00 standby glitch).
        try:
            await asyncio.wait_for(
                self._disconnected_event.wait(),
                timeout=RECOVERY_SETTLE_SECONDS,
            )
            return
        except TimeoutError:
            pass
        for query in RECOVERY_QUERIES:
            if self._stop_requested or self._disconnected_event.is_set():
                return
            await self._write_encrypted(self._session_key, build_frame(query))
            await asyncio.sleep(RECOVERY_READ_SPACING_SECONDS)

    async def _keepalive_loop(self) -> None:
        """Maintain the 10 s H8120 idle watchdog and catch ESPHome ghost links."""
        while not self._stop_requested and not self._disconnected_event.is_set():
            try:
                await asyncio.wait_for(
                    self._disconnected_event.wait(),
                    timeout=KEEPALIVE_INTERVAL_SECONDS,
                )
                return  # Disconnected
            except TimeoutError:
                pass

            if self._stop_requested or not self.is_connected or self._session_key is None:
                return

            self._aa01_event.clear()
            try:
                await self._write_encrypted(self._session_key, build_frame(KEEPALIVE_QUERY))
            except (BleakError, OSError, TimeoutError) as err:
                _LOGGER.debug("Keep-alive write failed for %s: %s", self.address, err)
                return

            try:
                await asyncio.wait_for(
                    self._aa01_event.wait(),
                    timeout=KEEPALIVE_REPLY_TIMEOUT_SECONDS,
                )
                self._missed_keepalives = 0
            except TimeoutError:
                self._missed_keepalives += 1
                _LOGGER.debug(
                    "Missed AA 01 keep-alive reply %d/%d for %s",
                    self._missed_keepalives,
                    MAX_MISSED_KEEPALIVES,
                    self.address,
                )
                if self._missed_keepalives >= MAX_MISSED_KEEPALIVES:
                    _LOGGER.warning(
                        "Stale/ghost BLE link detected on %s (%d missed AA 01 replies); resetting",
                        self.address,
                        self._missed_keepalives,
                    )
                    return

    async def _disconnect_quietly(self, *, clear_stale: bool) -> None:
        """Cleanly tear down the current Bleak client and optionally clear stale proxy slots."""
        client = self._client
        self._client = None
        self._handshake_complete = False
        self._session_key = None
        self._connected_event.clear()

        if client is not None:
            try:
                if client.is_connected:
                    try:
                        await client.stop_notify(CHAR_NOTIFY_UUID)
                    except (BleakError, OSError, TimeoutError):
                        pass
                    await client.disconnect()
            except (BleakError, OSError, TimeoutError):
                pass

        if clear_stale:
            try:
                await close_stale_connections_by_address(self.address)
            except (BleakError, OSError, TimeoutError):
                pass

    async def _supervisor_loop(self) -> None:
        """Run persistent connect -> recover -> keep-alive -> auto-reconnect loop."""
        attempt = 0
        while not self._stop_requested:
            try:
                await self._connect_and_handshake()
                attempt = 0
                await self._run_state_recovery()
                await self._keepalive_loop()
            except asyncio.CancelledError:
                raise
            except (BleakError, BleakNotFoundError, TimeoutError, OSError) as err:
                _LOGGER.debug("BLE session error for %s: %s", self.address, err)
            except Exception:
                _LOGGER.exception("Unexpected error in H8120 BLE loop for %s", self.address)

            if self._stop_requested:
                break

            if self._ever_connected and self._disconnected_since is None:
                self._disconnected_since = time.monotonic()
                self._schedule_grace_expiry()

            await self._disconnect_quietly(clear_stale=True)

            delay = RECONNECT_BACKOFF_SECONDS[min(attempt, len(RECONNECT_BACKOFF_SECONDS) - 1)]
            attempt += 1
            self._wake_reconnect_event.clear()
            try:
                # Independent timer fallback (govee-h5086 pattern): wakes early on
                # a fresh HA advertisement, or retries automatically on `delay`.
                await asyncio.wait_for(self._wake_reconnect_event.wait(), timeout=delay)
                # Brief settle delay after waking from an advertisement
                await asyncio.sleep(0.5)
            except TimeoutError:
                pass

    async def wait_until_connected(self, timeout: float = 8.0) -> bool:
        """Wait up to `timeout` seconds for an active handshaked connection."""
        if self.is_connected:
            return True
        self._wake_reconnect_event.set()
        try:
            await asyncio.wait_for(self._connected_event.wait(), timeout=timeout)
        except TimeoutError:
            return False
        return self.is_connected

    async def _send_session_command(self, frame20: bytes) -> None:
        """Send a verified command frame over the active encrypted session."""
        if not self.is_connected:
            reconnected = await self.wait_until_connected(timeout=8.0)
            if not reconnected or self._session_key is None:
                raise BleakError(f"Govee H8120 ({self.address}) is not connected")
        assert self._session_key is not None
        await self._write_encrypted(self._session_key, frame20)

    async def async_set_ice_making(self, turn_on: bool) -> None:
        """Start or stop ice making (`33 01 01` / `33 01 00`)."""
        await self._send_session_command(build_ice_making_cmd(turn_on))

    async def async_set_light(
        self,
        *,
        turn_on: bool,
        brightness_pct: int | None = None,
        rgb_color: tuple[int, int, int] | None = None,
    ) -> None:
        """Control ambient light power, brightness (1-100%), and RGB color."""
        if not turn_on:
            await self._send_session_command(build_light_power_cmd(False))
            return

        if not self.state.light_on or (brightness_pct is None and rgb_color is None):
            await self._send_session_command(build_light_power_cmd(True))

        if brightness_pct is not None:
            await self._send_session_command(build_light_brightness_cmd(brightness_pct))

        if rgb_color is not None:
            r, g, b = (max(0, min(255, int(c))) for c in rgb_color)
            await self._send_session_command(build_light_rgb_cmd(r, g, b))
            self.state.light_rgb = (r, g, b)
            self._on_state_update()
