"""Short connect-poll-disconnect BLE client for GoveeLife H8120 via ESPHome Proxy."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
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
    BLE_PSK,
    CHAR_NOTIFY_UUID,
    CHAR_WRITE_UUID,
    COMMAND_CONFIRM_WAIT_SECONDS,
    HANDSHAKE_TIMEOUT_SECONDS,
    MAX_CONSECUTIVE_POLL_FAILURES,
    MIN_WRITE_SPACING_SECONDS,
    POLL_READ_SPACING_SECONDS,
    TEMP_WAIT_TIMEOUT_SECONDS,
)
from .protocol import (
    POLL_QUERIES,
    ActionBlockedError,
    H8120State,
    build_frame,
    build_handshake_e701,
    build_handshake_e702,
    decrypt_frame,
    encrypt_frame,
    parse_frame,
    plan_ice_making_frames,
    plan_light_frames,
)

_LOGGER = logging.getLogger(__name__)


class H8120BleClient:
    """Short-session encrypted BLE client (avoids persistent-link H8120 resets)."""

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

        self._op_lock = asyncio.Lock()
        self._client: BleakClientWithServiceCache | None = None
        self._session_key: bytes | None = None
        self._handshake_complete = False

        self._e701_event = asyncio.Event()
        self._e702_event = asyncio.Event()
        self._temp_event = asyncio.Event()
        self._mode_event = asyncio.Event()
        self._light_event = asyncio.Event()

        self._last_write_monotonic: float = 0.0
        self._ever_polled = False
        self._consecutive_failures = 0
        self._stop_requested = False

    def is_available(self) -> bool:
        """Return True when we have polled cleanly or are within transient-miss grace."""
        if not self._ever_polled:
            return False
        return self._consecutive_failures <= MAX_CONSECUTIVE_POLL_FAILURES

    async def stop(self) -> None:
        """Signal shutdown and ensure any active short session is disconnected."""
        self._stop_requested = True
        async with self._op_lock:
            await self._disconnect_quietly(clear_stale=False)

    def _handle_notification(self, _sender: object, data: bytearray) -> None:
        """Decrypt and parse incoming notifications from CHAR_NOTIFY_UUID."""
        raw = bytes(data)
        if len(raw) != 20:
            _LOGGER.debug("Ignoring short BLE frame (%d bytes): %s", len(raw), raw.hex())
            return

        # Critical ordering: E7 02 ACK is still encrypted with PSK, so only
        # switch to session_key decryption after _handshake_complete is True.
        if self._handshake_complete and self._session_key is not None:
            frame = decrypt_frame(self._session_key, raw)
            result = parse_frame(frame, self.state)
            if result.is_temp_frame:
                self._temp_event.set()
            if result.is_mode_frame:
                self._mode_event.set()
            if result.is_light_frame:
                self._light_event.set()

            if not result.is_temp_frame:
                _LOGGER.debug(
                    "RX %s: %s (changed=%s)",
                    self.address,
                    frame.hex(" "),
                    result.state_changed,
                )
            return

        frame_psk = decrypt_frame(BLE_PSK, raw)
        if frame_psk[:2] == b"\xe7\x01":
            self._session_key = frame_psk[2:18]
            self._e701_event.set()
        elif frame_psk[:2] == b"\xe7\x02":
            self._handshake_complete = True
            self._e702_event.set()

    async def _write_encrypted(self, key: bytes, frame20: bytes) -> None:
        """Write one encrypted 20-byte frame with safe inter-write pacing."""
        client = self._client
        if client is None or not client.is_connected:
            raise BleakError(f"Not connected to Govee H8120 ({self.address})")

        elapsed = time.monotonic() - self._last_write_monotonic
        if elapsed < MIN_WRITE_SPACING_SECONDS:
            await asyncio.sleep(MIN_WRITE_SPACING_SECONDS - elapsed)

        _LOGGER.debug("TX %s: %s", self.address, frame20[:10].hex(" "))
        encrypted = encrypt_frame(key, frame20)
        await client.write_gatt_char(CHAR_WRITE_UUID, encrypted, response=True)
        self._last_write_monotonic = time.monotonic()

    async def _disconnect_quietly(self, *, clear_stale: bool) -> None:
        """Disconnect cleanly and optionally clear stale ESPHome proxy slots."""
        client = self._client
        self._client = None
        self._handshake_complete = False
        self._session_key = None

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

    async def _run_session(self, action: Callable[[bytes], Awaitable[None]]) -> None:
        """Open a short encrypted BLE session, run `action`, then disconnect cleanly."""
        if self._stop_requested:
            raise BleakError("Integration is stopping")

        async with self._op_lock:
            ble_device = self._ble_device_callback()
            if ble_device is None:
                raise BleakNotFoundError(
                    f"Device {self.address} not currently visible to any HA Bluetooth adapter/proxy"
                )

            self._session_key = None
            self._handshake_complete = False
            self._e701_event.clear()
            self._e702_event.clear()

            had_error = False
            try:
                client = await establish_connection(
                    BleakClientWithServiceCache,
                    ble_device,
                    self.name,
                    use_services_cache=True,
                    ble_device_callback=self._ble_device_callback,
                    max_attempts=3,
                )
                self._client = client

                await client.start_notify(CHAR_NOTIFY_UUID, self._handle_notification)

                await self._write_encrypted(BLE_PSK, build_handshake_e701())
                await asyncio.wait_for(
                    self._e701_event.wait(), timeout=HANDSHAKE_TIMEOUT_SECONDS
                )

                await self._write_encrypted(BLE_PSK, build_handshake_e702())
                await asyncio.wait_for(
                    self._e702_event.wait(), timeout=HANDSHAKE_TIMEOUT_SECONDS
                )

                assert self._session_key is not None
                await action(self._session_key)
            except ActionBlockedError:
                # BLE link itself succeeded; do not blame or reset the proxy slot.
                raise
            except Exception:
                had_error = True
                raise
            finally:
                await self._disconnect_quietly(clear_stale=had_error)

    async def _read_all_registers(
        self, session_key: bytes, *, notify_ha: bool = True
    ) -> None:
        """Read all safe status registers and optionally sync fresh state to HA."""
        for query in POLL_QUERIES:
            if self._stop_requested:
                return
            await self._write_encrypted(session_key, build_frame(query))
            await asyncio.sleep(POLL_READ_SPACING_SECONDS)
        # Brief settle so the final AA reply is parsed before inspecting state.
        await asyncio.sleep(0.20)
        if notify_ha:
            self._ever_polled = True
            self._consecutive_failures = 0
            self._on_state_update()

    async def async_poll(self) -> None:
        """Connect (~3 s), read safe status registers + 1 exhaust temp, then disconnect."""

        async def _poll_action(session_key: bytes) -> None:
            started = time.monotonic()
            self._temp_event.clear()

            await self._read_all_registers(session_key, notify_ha=False)

            # Wait briefly for one unsolicited EE F0 01 temperature push (~every 3 s)
            # if it did not already arrive during the status reads.
            remaining = TEMP_WAIT_TIMEOUT_SECONDS - (time.monotonic() - started)
            if remaining > 0 and not self._temp_event.is_set():
                try:
                    await asyncio.wait_for(self._temp_event.wait(), timeout=remaining)
                except TimeoutError:
                    pass

        try:
            await self._run_session(_poll_action)
        except (BleakError, BleakNotFoundError, TimeoutError, OSError):
            self._consecutive_failures += 1
            self.state.reconnect_count += 1
            raise

        self._ever_polled = True
        self._consecutive_failures = 0
        _LOGGER.debug(
            "Poll complete for %s: mode=%s ice_full=%s add_water=%s light=%s/%s temp=%sC",
            self.address,
            self.state.mode,
            self.state.ice_full,
            self.state.add_water,
            self.state.light_on,
            self.state.light_brightness_pct,
            self.state.internal_temp_c,
        )

    async def async_set_ice_making(self, turn_on: bool) -> None:
        """Read live state, update HA, then start or stop ice making if appropriate."""

        async def _cmd_action(session_key: bytes) -> None:
            await self._read_all_registers(session_key)
            frames = plan_ice_making_frames(self.state, turn_on)
            if not frames:
                _LOGGER.debug(
                    "Govee H8120 (%s) already in mode=%s; skipping redundant ice_making=%s write",
                    self.address,
                    self.state.mode,
                    turn_on,
                )
                return

            self._mode_event.clear()
            for frame in frames:
                await self._write_encrypted(session_key, frame)

            try:
                await asyncio.wait_for(
                    self._mode_event.wait(), timeout=COMMAND_CONFIRM_WAIT_SECONDS
                )
            except TimeoutError:
                await self._write_encrypted(session_key, build_frame(b"\xaa\x19"))
                await asyncio.sleep(0.4)

        await self._run_session(_cmd_action)
        self._ever_polled = True
        self._consecutive_failures = 0
        self._on_state_update()

    async def async_set_light(
        self,
        *,
        turn_on: bool,
        brightness_pct: int | None = None,
        rgb_color: tuple[int, int, int] | None = None,
    ) -> None:
        """Read live state, update HA, then send minimal ambient-light commands."""

        async def _light_action(session_key: bytes) -> None:
            await self._read_all_registers(session_key)
            frames = plan_light_frames(
                self.state,
                turn_on=turn_on,
                brightness_pct=brightness_pct,
                rgb_color=rgb_color,
            )
            if not frames:
                _LOGGER.debug(
                    "Govee H8120 (%s) light already matches target (on=%s, brightness=%s); skipping write",
                    self.address,
                    self.state.light_on,
                    self.state.light_brightness_pct,
                )
                return

            if rgb_color is not None and self.state.ice_full:
                _LOGGER.debug(
                    "Govee H8120 (%s) has Ice Full active; LEDs stay pulsing blue until cleared or Standby",
                    self.address,
                )

            self._light_event.clear()
            wrote_power_or_brightness = False
            for frame in frames:
                await self._write_encrypted(session_key, frame)
                if frame[0] == 0x3A and frame[1] == 0x1B:
                    wrote_power_or_brightness = True
                elif frame[0] == 0x3A and frame[1] == 0xB6 and rgb_color is not None:
                    self.state.light_rgb = tuple(
                        max(0, min(255, int(c))) for c in rgb_color
                    )  # type: ignore[assignment]

            if wrote_power_or_brightness:
                try:
                    await asyncio.wait_for(self._light_event.wait(), timeout=0.8)
                except TimeoutError:
                    await self._write_encrypted(session_key, build_frame(b"\xaa\x1b\x01"))
                    await asyncio.sleep(0.3)

        await self._run_session(_light_action)
        self._ever_polled = True
        self._consecutive_failures = 0
        self._on_state_update()
