"""Unit tests for GoveeLife H8120 BLE protocol, cipher, and state machine."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import types
import unittest

# Load `const.py` and `protocol.py` directly without requiring homeassistant installed locally.
COMP_DIR = (
    Path(__file__).resolve().parents[1]
    / "custom_components"
    / "govee_h8120_ble"
)
PKG_NAME = "govee_h8120_ble_pkg"
pkg = types.ModuleType(PKG_NAME)
pkg.__path__ = [str(COMP_DIR)]
sys.modules[PKG_NAME] = pkg


def _load(mod_name: str):
    spec = importlib.util.spec_from_file_location(
        f"{PKG_NAME}.{mod_name}", COMP_DIR / f"{mod_name}.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[f"{PKG_NAME}.{mod_name}"] = module
    spec.loader.exec_module(module)
    return module


const = _load("const")
protocol = _load("protocol")


class TestH8120Protocol(unittest.TestCase):
    """Verify cipher, frame builders, and live-captured H8120 frames."""

    def test_cipher_round_trip(self) -> None:
        key = const.BLE_PSK
        frame = protocol.build_handshake_e701()
        self.assertEqual(len(frame), 20)
        self.assertEqual(frame[0], 0xE7)
        self.assertEqual(frame[1], 0x01)
        self.assertEqual(frame[19], 0xE6)

        enc = protocol.encrypt_frame(key, frame)
        self.assertNotEqual(enc, frame)
        self.assertEqual(protocol.decrypt_frame(key, enc), frame)

    def test_verified_command_frames(self) -> None:
        self.assertEqual(
            protocol.build_ice_making_cmd(True),
            bytes.fromhex("33 01 01 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 33"),
        )
        self.assertEqual(
            protocol.build_ice_making_cmd(False),
            bytes.fromhex("33 01 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 32"),
        )
        self.assertEqual(
            protocol.build_light_power_cmd(False),
            bytes.fromhex("3a 1b 01 01 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 21"),
        )
        self.assertEqual(
            protocol.build_light_power_cmd(True),
            bytes.fromhex("3a 1b 01 01 01 00 00 00 00 00 00 00 00 00 00 00 00 00 00 20"),
        )
        self.assertEqual(
            protocol.build_light_brightness_cmd(50),
            bytes.fromhex("3a 1b 01 02 32 00 00 00 00 00 00 00 00 00 00 00 00 00 00 10"),
        )
        self.assertEqual(
            protocol.build_light_rgb_cmd(0, 255, 0),
            bytes.fromhex("3a b6 15 fc 01 00 ff 00 00 00 00 00 00 00 00 00 00 00 00 9b"),
        )

    def test_parse_live_captured_frames(self) -> None:
        state = protocol.H8120State()

        # AA 01 Standby (verified keep-alive reply)
        res = protocol.parse_frame(
            bytes.fromhex("aa 01 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 ab"),
            state,
        )
        self.assertTrue(res.is_keepalive_reply)
        self.assertTrue(res.state_changed)
        self.assertFalse(state.is_making_ice)
        self.assertEqual(state.mode, const.MODE_STANDBY)

        # Unsolicited EE 19 01 push (Making Ice, trailing byte 00 != XOR[0:19])
        res = protocol.parse_frame(
            bytes.fromhex("ee 19 01 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00"),
            state,
        )
        self.assertFalse(res.is_keepalive_reply)
        self.assertTrue(res.state_changed)
        self.assertTrue(state.is_making_ice)
        self.assertEqual(state.mode, const.MODE_MAKING_ICE)

        # 33 01 00 generic OK ACK must NOT flip power to Off!
        res = protocol.parse_frame(
            bytes.fromhex("33 01 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 32"),
            state,
        )
        self.assertFalse(res.state_changed)
        self.assertTrue(state.is_making_ice)

        # AA 01 Cleaning state (01 01)
        res = protocol.parse_frame(
            bytes.fromhex("aa 01 01 01 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 ab"),
            state,
        )
        self.assertTrue(res.is_keepalive_reply)
        self.assertFalse(state.is_making_ice)
        self.assertEqual(state.mode, const.MODE_CLEANING)

        # AA 17 Ice Full (02)
        res = protocol.parse_frame(
            bytes.fromhex("aa 17 02 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 bf"),
            state,
        )
        self.assertTrue(res.state_changed)
        self.assertTrue(state.ice_full)
        self.assertFalse(state.add_water)
        self.assertEqual(state.alert_code, 2)

        # AA 1B 01 Ambient light ON @ 60% (0x3c)
        res = protocol.parse_frame(
            bytes.fromhex("aa 1b 01 01 3c 00 00 00 00 00 00 00 00 00 00 00 00 00 00 8d"),
            state,
        )
        self.assertTrue(res.state_changed)
        self.assertTrue(state.light_on)
        self.assertEqual(state.light_brightness_pct, 60)

        # EE 1B 01 Ambient light OFF @ 60%
        res = protocol.parse_frame(
            bytes.fromhex("ee 1b 01 00 3c 00 00 00 00 00 00 00 00 00 00 00 00 00 00 1d"),
            state,
        )
        self.assertTrue(res.state_changed)
        self.assertFalse(state.light_on)
        self.assertEqual(state.light_brightness_pct, 60)

        # EE F0 01 Exhaust/chassis temperature (20.50 C = 0x0802)
        res = protocol.parse_frame(
            bytes.fromhex("ee f0 01 08 02 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00"),
            state,
        )
        self.assertTrue(res.state_changed)
        self.assertEqual(state.internal_temp_c, 20.5)

        # AA 28 diagnostic
        res = protocol.parse_frame(
            bytes.fromhex("aa 28 fd 02 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 7d"),
            state,
        )
        self.assertTrue(res.state_changed)
        self.assertEqual(state.reg_28_hex, "fd02")

        # AA C1 02 runtime
        res = protocol.parse_frame(
            bytes.fromhex("aa c1 02 00 00 00 78 00 00 00 00 00 00 00 00 00 00 00 00 11"),
            state,
        )
        self.assertTrue(res.state_changed)
        self.assertEqual(state.runtime_minutes, 120)

    def test_corrupt_aa_checksum_rejected(self) -> None:
        state = protocol.H8120State()
        bad = bytes.fromhex("aa 01 01 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 ff")
        res = protocol.parse_frame(bad, state)
        self.assertFalse(res.state_changed)
        self.assertFalse(res.is_keepalive_reply)
        self.assertIsNone(state.is_making_ice)

    def test_poll_queries_safe_and_low_opcode(self) -> None:
        opcodes = [q[1] for q in protocol.POLL_QUERIES]
        for op in opcodes:
            self.assertGreater(op, 0x00)
            self.assertLess(op, 0xB0)
        self.assertIn(0x19, opcodes)
        self.assertIn(0x17, opcodes)
        self.assertIn(0x1B, opcodes)
        self.assertNotIn(0x01, opcodes)

    def test_plan_ice_making_read_before_write_guards(self) -> None:
        # Active cleaning cycle must NEVER be interrupted by switch writes
        cleaning = protocol.H8120State(mode=const.MODE_CLEANING, is_making_ice=False)
        with self.assertRaises(protocol.ActionBlockedError):
            protocol.plan_ice_making_frames(cleaning, True)
        with self.assertRaises(protocol.ActionBlockedError):
            protocol.plan_ice_making_frames(cleaning, False)

        # Redundant writes are skipped when hardware already matches target
        standby = protocol.H8120State(mode=const.MODE_STANDBY, is_making_ice=False)
        self.assertEqual(protocol.plan_ice_making_frames(standby, False), [])
        self.assertEqual(
            protocol.plan_ice_making_frames(standby, True),
            [protocol.build_ice_making_cmd(True)],
        )

        making = protocol.H8120State(mode=const.MODE_MAKING_ICE, is_making_ice=True)
        self.assertEqual(protocol.plan_ice_making_frames(making, True), [])
        self.assertEqual(
            protocol.plan_ice_making_frames(making, False),
            [protocol.build_ice_making_cmd(False)],
        )

    def test_plan_light_read_before_write_decisions(self) -> None:
        # Turning off when already off -> no-op
        off_state = protocol.H8120State(light_on=False, light_brightness_pct=60)
        self.assertEqual(protocol.plan_light_frames(off_state, turn_on=False), [])

        # Brightness drag when physically turned off -> sends power ON + brightness
        self.assertEqual(
            protocol.plan_light_frames(off_state, turn_on=True, brightness_pct=80),
            [
                protocol.build_light_power_cmd(True),
                protocol.build_light_brightness_cmd(80),
            ],
        )

        # Already on at 60% -> turning on at 60% is a no-op
        on_state = protocol.H8120State(light_on=True, light_brightness_pct=60)
        self.assertEqual(
            protocol.plan_light_frames(on_state, turn_on=True, brightness_pct=60),
            [],
        )

        # Already on -> RGB-only sends only 3A B6
        self.assertEqual(
            protocol.plan_light_frames(on_state, turn_on=True, rgb_color=(0, 255, 0)),
            [protocol.build_light_rgb_cmd(0, 255, 0)],
        )

        # Already on -> turn off sends 3A 1B 01 01 00
        self.assertEqual(
            protocol.plan_light_frames(on_state, turn_on=False),
            [protocol.build_light_power_cmd(False)],
        )


if __name__ == "__main__":
    unittest.main()
