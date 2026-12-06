"""Constants for the GoveeLife H8120 BLE integration."""

from __future__ import annotations

DOMAIN = "govee_h8120_ble"

MANUFACTURER = "GoveeLife"
MODEL = "H8120"
DEFAULT_NAME = "GoveeLife Ice Maker"

# BLE GATT UUIDs (Govee custom UART service)
SERVICE_UUID = "00010203-0405-0607-0809-0a0b0c0d1910"
CHAR_NOTIFY_UUID = "00010203-0405-0607-0809-0a0b0c0d2b10"
CHAR_WRITE_UUID = "00010203-0405-0607-0809-0a0b0c0d2b11"

# Govee V1 Encrypted BLE static pre-shared key (AES-128-ECB + RC4)
BLE_PSK = b"MakingLifeSmarte"
BLE_LOCAL_NAME_PREFIX = "GVH8120"
BLE_MANUFACTURER_ID = 0x8842

# Timing & reliability guardrails
# H8120 drops idle links at ~10 s; rapid polling (< 100 ms) freezes the LCD MCU.
KEEPALIVE_INTERVAL_SECONDS = 5.0
KEEPALIVE_REPLY_TIMEOUT_SECONDS = 3.5
MAX_MISSED_KEEPALIVES = 2  # ~10-12 s -> force-disconnect ghost ESPHome proxy links

MIN_WRITE_SPACING_SECONDS = 0.25
RECOVERY_SETTLE_SECONDS = 1.5
RECOVERY_READ_SPACING_SECONDS = 0.35
RGB_DEBOUNCE_SECONDS = 0.30
HANDSHAKE_TIMEOUT_SECONDS = 5.0

# Hold last-known entity state across routine ~7-9 min BLE reconnects (~1-11 s)
# so HA automations do not suffer `unavailable` blips or reset `for:` timers.
AVAILABILITY_GRACE_SECONDS = 50.0

RECONNECT_BACKOFF_SECONDS = (3.0, 5.0, 8.0, 12.0, 15.0)

# Mode enum values (matches translations)
MODE_STANDBY = "standby"
MODE_MAKING_ICE = "making_ice"
MODE_CLEANING = "cleaning"
MODE_OPTIONS = [MODE_STANDBY, MODE_MAKING_ICE, MODE_CLEANING]
