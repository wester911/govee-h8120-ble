"""Pure-Python GoveeLife H8120 encrypted BLE protocol implementation.

Verified empirically on H8120 firmware 1.00.51:
- Cipher: AES-128-ECB on bytes 0..15 + fresh-state RC4 on bytes 16..19.
- Handshake: E7 01 / E7 02 encrypted with static PSK `MakingLifeSmarte`
  yielding a 16-byte session key for all subsequent frames.
- Guardrail: NEVER query opcode 0x00 or unknown high opcodes (0xB0..0xFF),
  and never rapid-fire writes or hold a persistent 24/7 BLE session.
"""

from __future__ import annotations

from dataclasses import dataclass

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .const import (
    MODE_CLEANING,
    MODE_MAKING_ICE,
    MODE_STANDBY,
)

# Verified safe low-opcode status queries for short connect-poll-disconnect cycles.
# AA 19 provides standby/making_ice/cleaning directly without AA 01's transient glitch.
POLL_QUERIES: tuple[bytes, ...] = (
    b"\xaa\x19",  # Operating mode (00=standby, 01=making_ice, 02=cleaning)
    b"\xaa\x17",  # Alerts (00=normal, 01=add water, 02=ice full)
    b"\xaa\x1b\x01",  # Ambient light on/off + brightness (1..100%)
    b"\xaa\x25",  # Clean / mode event
    b"\xaa\x28",  # Diagnostic register 0x28
)


class ActionBlockedError(Exception):
    """Raised when a requested command is blocked by live appliance state."""


@dataclass
class H8120State:
    """Decoded live state of a GoveeLife H8120 ice maker."""

    is_making_ice: bool | None = None
    mode: str | None = None
    ice_full: bool | None = None
    add_water: bool | None = None
    alert_code: int | None = None
    internal_temp_c: float | None = None
    light_on: bool | None = None
    light_brightness_pct: int | None = None  # 1..100
    light_rgb: tuple[int, int, int] = (255, 255, 255)
    runtime_minutes: int | None = None
    clean_event_code: int | None = None
    reg_28_hex: str | None = None
    rssi: int | None = None
    reconnect_count: int = 0  # Counts BLE poll retries / errors


@dataclass(frozen=True)
class FrameParseResult:
    """Result of parsing a single decrypted 20-byte frame."""

    state_changed: bool = False
    is_keepalive_reply: bool = False
    is_temp_frame: bool = False
    is_mode_frame: bool = False
    is_light_frame: bool = False


def rc4(key: bytes, data: bytes) -> bytes:
    """Encrypt/decrypt bytes using fresh-state RC4."""
    s_box = list(range(256))
    j = 0
    key_len = len(key)
    for i in range(256):
        j = (j + s_box[i] + key[i % key_len]) & 0xFF
        s_box[i], s_box[j] = s_box[j], s_box[i]

    i = 0
    j = 0
    out = bytearray(len(data))
    for idx, byte in enumerate(data):
        i = (i + 1) & 0xFF
        j = (j + s_box[i]) & 0xFF
        s_box[i], s_box[j] = s_box[j], s_box[i]
        out[idx] = byte ^ s_box[(s_box[i] + s_box[j]) & 0xFF]
    return bytes(out)


def aes_ecb_encrypt(key: bytes, block16: bytes) -> bytes:
    """Encrypt a single 16-byte block using AES-128-ECB."""
    encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return encryptor.update(block16) + encryptor.finalize()


def aes_ecb_decrypt(key: bytes, block16: bytes) -> bytes:
    """Decrypt a single 16-byte block using AES-128-ECB."""
    decryptor = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    return decryptor.update(block16) + decryptor.finalize()


def xor_checksum(data: bytes) -> int:
    """Compute Govee 1-byte XOR checksum over bytes 0..18."""
    acc = 0
    for byte in data:
        acc ^= byte
    return acc


def build_frame(payload: bytes) -> bytes:
    """Pad a payload to 19 bytes and append the XOR checksum byte."""
    if len(payload) > 19:
        raise ValueError(f"Payload too long ({len(payload)} bytes; max 19)")
    buf = bytearray(payload)
    buf.extend(bytes(19 - len(buf)))
    buf.append(xor_checksum(buf))
    return bytes(buf)


def encrypt_frame(key: bytes, frame20: bytes) -> bytes:
    """Encrypt a 20-byte Govee BLE frame (AES-128-ECB + RC4)."""
    if len(frame20) != 20:
        raise ValueError(f"Expected 20-byte frame, got {len(frame20)}")
    return aes_ecb_encrypt(key, frame20[:16]) + rc4(key, frame20[16:])


def decrypt_frame(key: bytes, raw20: bytes) -> bytes:
    """Decrypt a 20-byte Govee BLE frame (AES-128-ECB + RC4)."""
    if len(raw20) != 20:
        raise ValueError(f"Expected 20-byte frame, got {len(raw20)}")
    return aes_ecb_decrypt(key, raw20[:16]) + rc4(key, raw20[16:])


def build_handshake_e701() -> bytes:
    """Build handshake step 1 (session key request)."""
    return build_frame(b"\xe7\x01")


def build_handshake_e702() -> bytes:
    """Build handshake step 2 (session key confirmation)."""
    return build_frame(b"\xe7\x02")


def build_ice_making_cmd(turn_on: bool) -> bytes:
    """Build Start/Stop Ice Making command (`33 01 01` / `33 01 00`)."""
    return build_frame(bytes((0x33, 0x01, 0x01 if turn_on else 0x00)))


def build_light_power_cmd(turn_on: bool) -> bytes:
    """Build Ambient Light On/Off command (`3A 1B 01 01 <0|1>`)."""
    return build_frame(bytes((0x3A, 0x1B, 0x01, 0x01, 0x01 if turn_on else 0x00)))


def build_light_brightness_cmd(pct: int) -> bytes:
    """Build Ambient Light Brightness command (`3A 1B 01 02 <1..100>`)."""
    clamped = max(1, min(100, int(pct)))
    return build_frame(bytes((0x3A, 0x1B, 0x01, 0x02, clamped)))


def build_light_rgb_cmd(red: int, green: int, blue: int) -> bytes:
    """Build Ambient Light RGB commit command (`3A B6 15 FC 01 <R> <G> <B>`)."""
    r = max(0, min(255, int(red)))
    g = max(0, min(255, int(green)))
    b = max(0, min(255, int(blue)))
    return build_frame(bytes((0x3A, 0xB6, 0x15, 0xFC, 0x01, r, g, b)))


def plan_ice_making_frames(state: H8120State, turn_on: bool) -> list[bytes]:
    """Decide ice-making write frames from freshly read live hardware state.

    - Refuses to interrupt an active Cleaning cycle (`MODE_CLEANING`).
    - Skips redundant writes when the unit is already in the requested mode.
    """
    if state.mode == MODE_CLEANING:
        raise ActionBlockedError(
            "Cannot change ice making while a cleaning cycle is active"
        )
    if turn_on and state.mode == MODE_MAKING_ICE:
        return []
    if not turn_on and state.mode == MODE_STANDBY:
        return []
    return [build_ice_making_cmd(turn_on)]


def plan_light_frames(
    state: H8120State,
    *,
    turn_on: bool,
    brightness_pct: int | None = None,
    rgb_color: tuple[int, int, int] | None = None,
) -> list[bytes]:
    """Decide minimal ambient-light write frames from freshly read live state."""
    if not turn_on:
        if state.light_on is False:
            return []
        return [build_light_power_cmd(False)]

    frames: list[bytes] = []
    if state.light_on is not True:
        frames.append(build_light_power_cmd(True))

    if brightness_pct is not None:
        clamped = max(1, min(100, int(brightness_pct)))
        if state.light_brightness_pct != clamped:
            frames.append(build_light_brightness_cmd(clamped))

    if rgb_color is not None:
        r, g, b = (max(0, min(255, int(c))) for c in rgb_color)
        frames.append(build_light_rgb_cmd(r, g, b))

    return frames


def parse_frame(frame: bytes, state: H8120State) -> FrameParseResult:
    """Update `state` in place from a decrypted 20-byte session frame.

    Note: Unsolicited `EE` push frames do not always carry `XOR(frame[0:19])`
    in byte 19 on H8120 firmware 1.00.51, so we do NOT drop `EE` frames on
    checksum mismatch. Command ACKs (`33 01 00`) are intentionally ignored
    for power state because the H8120 returns `33 01 00` for both ON and OFF.
    """
    if len(frame) != 20:
        return FrameParseResult()

    prefix = frame[0]
    opcode = frame[1]
    changed = False

    # Validate XOR checksum on standard AA query replies only
    if prefix == 0xAA and xor_checksum(frame[:19]) != frame[19]:
        return FrameParseResult()

    # AA 01: Power / sub-state
    if prefix == 0xAA and opcode == 0x01:
        b2, b3 = frame[2], frame[3]
        if b2 == 0x00:
            new_making = False
            new_mode = MODE_STANDBY
        elif b2 == 0x01 and b3 == 0x00:
            new_making = True
            new_mode = MODE_MAKING_ICE
        elif b2 == 0x01 and b3 == 0x01:
            new_making = False
            new_mode = MODE_CLEANING
        else:
            return FrameParseResult(is_keepalive_reply=True)

        if state.is_making_ice != new_making:
            state.is_making_ice = new_making
            changed = True
        if state.mode != new_mode:
            state.mode = new_mode
            changed = True
        return FrameParseResult(state_changed=changed, is_keepalive_reply=True, is_mode_frame=True)

    # AA 19 / EE 19: Operating mode
    if prefix in (0xAA, 0xEE) and opcode == 0x19:
        mode_byte = frame[2]
        if mode_byte == 0x00:
            new_mode = MODE_STANDBY
            new_making = False
        elif mode_byte == 0x01:
            new_mode = MODE_MAKING_ICE
            new_making = True
        elif mode_byte == 0x02:
            new_mode = MODE_CLEANING
            new_making = False
        else:
            return FrameParseResult()

        if state.mode != new_mode:
            state.mode = new_mode
            changed = True
        if state.is_making_ice != new_making:
            state.is_making_ice = new_making
            changed = True
        return FrameParseResult(state_changed=changed, is_mode_frame=True)

    # AA 17 / EE 17: Alerts (00=clear, 01=add water, 02=ice full)
    if prefix in (0xAA, 0xEE) and opcode == 0x17:
        code = frame[2]
        new_add_water = bool(code & 0x01)
        new_ice_full = bool(code & 0x02)
        if state.alert_code != code:
            state.alert_code = code
            changed = True
        if state.add_water != new_add_water:
            state.add_water = new_add_water
            changed = True
        if state.ice_full != new_ice_full:
            state.ice_full = new_ice_full
            changed = True
        return FrameParseResult(state_changed=changed)

    # AA 1B 01 / EE 1B 01: Ambient light on/off + brightness (1..100%)
    if prefix in (0xAA, 0xEE) and opcode == 0x1B and frame[2] == 0x01:
        new_light_on = frame[3] == 0x01
        if state.light_on != new_light_on:
            state.light_on = new_light_on
            changed = True
        bright = frame[4]
        if 1 <= bright <= 100 and state.light_brightness_pct != bright:
            state.light_brightness_pct = bright
            changed = True
        return FrameParseResult(state_changed=changed, is_light_frame=True)

    # EE F0 01: Exhaust/chassis temperature (pushed every ~3 s, uint16 BE / 100 °C)
    if prefix == 0xEE and opcode == 0xF0 and frame[2] == 0x01:
        temp_c = round(int.from_bytes(frame[3:5], "big") / 100.0, 2)
        if -20.0 <= temp_c <= 80.0 and state.internal_temp_c != temp_c:
            state.internal_temp_c = temp_c
            changed = True
        return FrameParseResult(state_changed=changed, is_temp_frame=True)

    # AA 25 / EE 25: Clean / mode event
    if prefix in (0xAA, 0xEE) and opcode == 0x25:
        ev = frame[2]
        if state.clean_event_code != ev:
            state.clean_event_code = ev
            changed = True
        return FrameParseResult(state_changed=changed)

    # AA 28 / EE 28: Diagnostic register 0x28
    if prefix in (0xAA, 0xEE) and opcode == 0x28:
        reg_hex = f"{frame[2]:02x}{frame[3]:02x}"
        if state.reg_28_hex != reg_hex:
            state.reg_28_hex = reg_hex
            changed = True
        return FrameParseResult(state_changed=changed)

    # AA C1 02: Cumulative runtime minutes
    if prefix == 0xAA and opcode == 0xC1 and frame[2] == 0x02:
        runtime = int.from_bytes(frame[3:7], "big")
        if state.runtime_minutes != runtime:
            state.runtime_minutes = runtime
            changed = True
        return FrameParseResult(state_changed=changed)

    return FrameParseResult()
