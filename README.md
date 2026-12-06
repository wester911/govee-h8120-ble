# GoveeLife Nugget Ice Maker Pro (H8120) — Local BLE for Home Assistant

100% local, zero-cloud Home Assistant custom integration for the **GoveeLife Smart Nugget Ice Maker Pro (`H8120`)** over Govee's encrypted BLE protocol via Home Assistant Bluetooth / an ESPHome Bluetooth Proxy.

## Highlights
- **100% Offline / Local Polling (`iot_class: local_polling`):** No Govee cloud account, API key, or internet access required.
- **UI Discovery & Setup:** Auto-discovers `GVH8120*` devices via Home Assistant Bluetooth (or manual MAC setup) with zero `configuration.yaml`.
- **Short Connect-Poll-Disconnect Architecture (H8120 & ESPHome Proxy Safe):**
  - Polls every 60 s (~3 s connected / 57 s idle) and connects on-demand for switch/light commands — avoids the H8120 firmware's ~19-minute persistent-BLE watchdog reset and leaves ESP32 proxy BLE slots free.
  - Tolerates up to 2 consecutive transient poll misses before marking entities `unavailable`, and clears stale ESPHome proxy slots on error (`close_stale_connections_by_address()`).
  - Gentle 300 ms spaced low-opcode reads, 250 ms minimum write spacing, and 300 ms RGB color-wheel drag debouncing to protect the appliance MCU/touchscreen.

## Important Prerequisites
1. **Keep the H8120 unprovisioned on Wi-Fi:** Do not pair the ice maker to Wi-Fi (not even to a firewalled IoT SSID). Failed Wi-Fi cloud bootstrap can trigger a ~15-minute BLE advertising shutdown, whereas an unprovisioned H8120 keeps BLE advertising indefinitely.
2. **ESP32 Bluetooth Proxy:** Place an ESP32 (`esp-idf`, `bluetooth_proxy: { active: true }`) near the ice maker.

## Installation via Home Assistant Marketplace (HACS)
1. Open **Marketplace** (HACS) in Home Assistant.
2. Open the **⋮** menu (top right) → **Custom repositories**.
3. Paste your GitHub repository URL (`https://github.com/wester911/govee-h8120-ble`), select **Integration**, and click **Add**.
4. Find **GoveeLife Nugget Ice Maker Pro (H8120 BLE)** in Marketplace and click **Download**.
5. Restart Home Assistant Core.
6. Go to **Settings → Devices & services** — `GVH8120...` should appear automatically as a discovered Bluetooth device (or click **Add integration → GoveeLife Nugget Ice Maker Pro (H8120 BLE)**).

## Entities

| Entity | Domain | Notes |
|---|---|---|
| **Ice making** | `switch` | Start / stop ice making (`33 01 01` / `33 01 00`) |
| **Ambient light** | `light` | On/Off (`3A 1B 01 01`), Brightness 1–100% (`3A 1B 01 02`), RGB (`3A B6 15 FC 01`) |
| **Mode** | `sensor` (`enum`) | `standby`, `making_ice`, `cleaning` |
| **Ice full** | `binary_sensor` | Instant push via `EE 17` / `AA 17` (`0x02`) |
| **Add water** | `binary_sensor` (`problem`) | Instant push via `EE 17` / `AA 17` (`0x01`) |
| **Exhaust temperature** | `sensor` (`temperature`) | Instant push every ~3 s via `EE F0 01` (°C; auto-converted by HA) |
| **Runtime** | `sensor` (`diagnostic`, disabled by default) | Cumulative minutes (`AA C1 02`, not queried by default) |
| **Alert code** | `sensor` (`diagnostic`) | Raw hex byte from `AA 17` / `EE 17` |
| **Bluetooth signal** | `sensor` (`diagnostic`) | RSSI in dBm from HA Bluetooth advertisements |
| **Bluetooth reconnects** | `sensor` (`diagnostic`) | Reconnect counter since HA startup |
| **Register 28** | `sensor` (`diagnostic`, disabled by default) | Raw hex bytes from `AA 28` / `EE 28` |

## Tested Firmware
- Verified on GoveeLife H8120 firmware **`1.00.51`** (radio **`4.03.00`**). Avoid updating firmware via the Govee app if your unit already works locally.
