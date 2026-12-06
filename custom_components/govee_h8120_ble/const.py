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

# Short connect-poll-disconnect timing guardrails.
# Holding a persistent BLE connection for ~19-20 min causes the H8120 board
# to watchdog-reboot and short-cycle the compressor; short ~3 s polls every
# 60 s keep the unit 100% stable and leave ESP32 proxy slots free.
POLL_INTERVAL_SECONDS = 60
MAX_CONSECUTIVE_POLL_FAILURES = 2  # ~2-3 min grace window before unavailable

HANDSHAKE_TIMEOUT_SECONDS = 5.0
MIN_WRITE_SPACING_SECONDS = 0.25
POLL_READ_SPACING_SECONDS = 0.30
TEMP_WAIT_TIMEOUT_SECONDS = 3.2
COMMAND_CONFIRM_WAIT_SECONDS = 1.2
RGB_DEBOUNCE_SECONDS = 0.30

# Mode enum values (matches translations)
MODE_STANDBY = "standby"
MODE_MAKING_ICE = "making_ice"
MODE_CLEANING = "cleaning"
MODE_OPTIONS = [MODE_STANDBY, MODE_MAKING_ICE, MODE_CLEANING]
