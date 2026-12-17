"""The field module firmware on fake hardware: arming, firing, disarming and
saved settings, through the real command handlers.

Every test runs twice: once importing main/field_main.py and its modules,
and once executing the single-file bundle that build_field_mpy_bundle.py
makes (what the board runs), so the two can't drift apart.

Run: py -3 scripts/tests/test_field_firmware.py
"""

import contextlib
import io
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MAIN = ROOT / "main"
sys.path.insert(0, str(MAIN))
sys.path.insert(0, str(ROOT / "scripts" / "build"))

import build_field_mpy_bundle  # noqa: E402
import nfcp  # noqa: E402

FIRMWARE_MODULES = set(name[:-3] for name in build_field_mpy_bundle.BUNDLE_FILES)
TIME_NAMES = ("ticks_ms", "ticks_us", "ticks_add", "ticks_diff", "sleep_ms", "sleep_us")
SHORT_CHECK_PIN = 31
GOOD_SHORT_CHECK = 20000        # about 1 V on the ADC: the arm check passes
LOW_SHORT_CHECK = 1000          # about 50 mV: it fails


class Clock:
    ms = 100000


class FakePin:
    OUT, IN, PULL_UP, PULL_DOWN = 1, 0, 2, 3
    IRQ_RISING, IRQ_FALLING = 1, 2
    pins = {}

    def __init__(self, pin_id, mode=None, pull=None, value=None):
        self.id = pin_id
        self.level = 0 if value is None else value
        FakePin.pins[pin_id] = self

    def value(self, new_value=None):
        if new_value is None:
            return self.level
        self.level = 1 if new_value else 0
        return self.level

    def irq(self, handler=None, trigger=None):
        pass


class FakeADC:
    levels = {}

    def __init__(self, pin):
        self.pin = getattr(pin, "id", pin)

    def read_u16(self):
        return FakeADC.levels.get(self.pin, 0)


def fake_i2c(*args, **kwargs):
    raise OSError("no LCD")


class FakeRadio(types.ModuleType):
    def __init__(self):
        super().__init__("nrf_radio")
        self.sent = []

    def init(self, channel=None, tx_power=None, address=None):
        pass

    def send(self, payload, **_):
        self.sent.append(bytes(payload))
        return True

    def recv(self, *_):
        return None

    def device_id32(self):
        return 0x52840001

    def last_rssi(self):
        return -50


def make_machine():
    machine = types.ModuleType("machine")
    machine.Pin = FakePin
    machine.ADC = FakeADC
    machine.I2C = fake_i2c
    machine.unique_id = lambda: b"\x01\x02\x03\x04"
    machine.resets = []
    machine.reset = lambda: machine.resets.append(1)
    return machine                       # no mem32: the NFC pin release is skipped


def make_config(**overrides):
    config = types.ModuleType("nrf_node_config")
    exec((MAIN / "configs" / "field_promicro.py").read_text(encoding="utf-8"), config.__dict__)
    config.STARTUP_595_CHAIN_TEST_ENABLED = False    # fake pins can't echo the chain
    for name, value in overrides.items():
        setattr(config, name, value)
    return config


class FieldFirmwareCases:
    """Shared tests; subclasses say how the firmware is loaded."""

    def load_firmware(self):
        raise NotImplementedError

    def setUp(self):
        self.saved_time = {name: getattr(time, name, None) for name in TIME_NAMES}
        time.ticks_ms = lambda: Clock.ms
        time.ticks_us = lambda: Clock.ms * 1000
        time.ticks_add = lambda a, b: a + b
        time.ticks_diff = lambda a, b: a - b
        time.sleep_ms = lambda ms: setattr(Clock, "ms", Clock.ms + ms)
        time.sleep_us = lambda us: None
        self.addCleanup(self.restore_time)

        self.saved_modules = {name: sys.modules.get(name)
                              for name in ("machine", "nrf_radio", "nrf_node_config")}
        self.addCleanup(self.restore_modules)

        self.cwd = os.getcwd()
        self.folder = tempfile.TemporaryDirectory()
        os.chdir(self.folder.name)
        self.addCleanup(self.leave_folder)
        open("field_service.flag", "w").close()     # import without running main()

        quiet = contextlib.redirect_stdout(io.StringIO())   # the firmware's prints
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

        FakePin.pins = {}
        FakeADC.levels = {SHORT_CHECK_PIN: GOOD_SHORT_CHECK}
        self.config = {}

    def restore_time(self):
        for name, value in self.saved_time.items():
            if value is None:
                if hasattr(time, name):
                    delattr(time, name)
            else:
                setattr(time, name, value)

    def restore_modules(self):
        for name, module in self.saved_modules.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
        for name in FIRMWARE_MODULES:
            sys.modules.pop(name, None)

    def leave_folder(self):
        os.chdir(self.cwd)
        self.folder.cleanup()

    def boot(self, **config):
        self.radio = FakeRadio()
        sys.modules["machine"] = make_machine()
        sys.modules["nrf_radio"] = self.radio
        sys.modules["nrf_node_config"] = make_config(**config)
        for name in FIRMWARE_MODULES:
            sys.modules.pop(name, None)
        fw = self.load_firmware()
        self.replies = []
        fw.link.ack = lambda pkt, cmd: self.replies.append(("ack", cmd))
        fw.link.nack = lambda pkt, cmd, code: self.replies.append(("nack", cmd, code))
        fw.link.respond = lambda cmd, data: self.replies.append(("rsp", cmd, bytes(data)))
        fw.link.is_for_me = lambda pkt: True
        fw.setup()
        self.fw = fw
        return fw

    def command(self, cmd, data=b""):
        self.replies = []
        self.fw.handle({"cmd": cmd, "data": data})
        return self.replies

    def pin(self, name):
        return FakePin.pins[getattr(self.fw, name + "_PIN")].level

    def assert_safe(self):
        fw = self.fw
        self.assertFalse(fw.ARMED)
        self.assertEqual(self.pin("SAFE_LED"), 1)
        self.assertEqual(self.pin("ARM_LED"), 0)
        self.assertEqual(self.pin("ARM_CONTROL"), 1 - fw.ARM_CONTROL_ACTIVE_VALUE)
        self.assertEqual(self.pin("PRE_TEST"), 0)
        self.assertFalse(fw.outputs.is_enabled())
        self.assertEqual(fw.outputs.current_mask(), 0)
        self.assertEqual(fw.cues.mask, 0)

    def arm(self):
        return self.command(nfcp.CMD_ARM)

    # --- Startup ------------------------------------------------------------

    def test_boots_safe(self):
        self.boot()
        self.assert_safe()
        self.assertFalse(self.fw.STARTUP_FAULT)
        self.assertEqual(self.fw.FieldNode.firmware_version, self.fw.APP_FIRMWARE_VERSION)

    def test_failed_chain_test_is_a_startup_fault_that_blocks_arming(self):
        self.boot(STARTUP_595_CHAIN_TEST_ENABLED=True)
        self.assertTrue(self.fw.STARTUP_FAULT)
        self.assertEqual(self.arm(), [("nack", nfcp.CMD_ARM, nfcp.NACK_INTERNAL_ERROR)])
        self.assert_safe()
        self.assertEqual(self.fw.fire_mask(1), nfcp.NACK_INTERNAL_ERROR)
        self.assertEqual(self.fw.outputs.current_mask(), 0)

    # --- Arming -------------------------------------------------------------

    def test_arm_with_voltage_present(self):
        self.boot()
        self.assertEqual(self.arm(), [("ack", nfcp.CMD_ARM)])
        fw = self.fw
        self.assertTrue(fw.ARMED)
        self.assertEqual(self.pin("SAFE_LED"), 0)
        self.assertEqual(self.pin("ARM_LED"), 1)
        self.assertEqual(self.pin("ARM_CONTROL"), fw.ARM_CONTROL_ACTIVE_VALUE)
        self.assertTrue(fw.outputs.is_enabled())
        self.assertEqual(fw.node.status_text(), "ARMED")

    def test_arm_refused_when_the_short_check_is_low(self):
        self.boot()
        FakeADC.levels[SHORT_CHECK_PIN] = LOW_SHORT_CHECK
        self.assertEqual(self.arm(), [("nack", nfcp.CMD_ARM, nfcp.NACK_INTERNAL_ERROR)])
        self.assert_safe()
        self.assertIn("arm voltage", self.fw.arm_check_error)
        self.assertEqual(self.fw.node.alert_lines()[0], "ARM CHECK FAILED")

    def test_disarm_command(self):
        self.boot()
        self.arm()
        self.fw.fire_mask(0b11)
        self.assertEqual(self.command(nfcp.CMD_DISARM), [("ack", nfcp.CMD_DISARM)])
        self.assert_safe()

    def test_lost_master_link_disarms(self):
        self.boot()
        self.arm()
        self.fw.link.last_rx_ms = Clock.ms        # the master was heard
        self.fw.check_master_link_failsafe()
        self.assertTrue(self.fw.ARMED)
        Clock.ms += self.fw.MASTER_LINK_TIMEOUT_MS + 1000
        self.fw.check_master_link_failsafe()
        self.assert_safe()

    # --- Firing -------------------------------------------------------------

    def test_fire_refused_while_disarmed(self):
        self.boot()
        replies = self.command(nfcp.CMD_FIRE, (1).to_bytes(3, "big"))
        self.assertEqual(replies, [("nack", nfcp.CMD_FIRE, nfcp.NACK_REJECTED_ARMED)])
        self.assertEqual(self.fw.outputs.current_mask(), 0)

    def test_fire_bad_length(self):
        self.boot()
        self.arm()
        for data in (b"", bytes(9)):
            self.assertEqual(self.command(nfcp.CMD_FIRE, data),
                             [("nack", nfcp.CMD_FIRE, nfcp.NACK_BAD_LENGTH)])
        self.assertEqual(self.fw.outputs.current_mask(), 0)

    def test_fired_cues_are_held_for_the_pulse_then_switched_off(self):
        self.boot()
        self.arm()
        fw = self.fw
        pulse = fw.cues.pulse_ms
        replies = self.command(nfcp.CMD_FIRE, (0b101).to_bytes(3, "big"))
        self.assertEqual(replies, [("ack", nfcp.CMD_FIRE)])
        self.assertEqual(fw.outputs.current_mask(), 0b101)
        self.assertEqual(fw.cues.wait_ms(50), pulse)
        Clock.ms += pulse - 1
        fw.cues.poll()
        self.assertEqual(fw.outputs.current_mask(), 0b101)
        Clock.ms += 1
        fw.cues.poll()
        self.assertEqual(fw.outputs.current_mask(), 0)
        status = fw.build_output_status_payload()
        self.assertEqual(status[1] & 0x01, 0x01)               # armed
        self.assertEqual(int.from_bytes(status[11:19], "big"), 0b101)   # last fired
        self.assertEqual(int.from_bytes(status[19:23], "big"), 1)       # fire count

    def test_cues_beyond_the_cue_count_are_ignored(self):
        self.boot(CUE_COUNT=8)
        self.arm()
        self.command(nfcp.CMD_FIRE, (0x1FF).to_bytes(2, "big"))
        self.assertEqual(self.fw.outputs.current_mask(), 0xFF)

    # --- Fire pulse ---------------------------------------------------------

    def test_fire_pulse_is_saved_and_survives_a_restart(self):
        self.boot()
        replies = self.command(nfcp.CMD_FIRE_PULSE, (250).to_bytes(2, "big"))
        self.assertEqual(replies, [("rsp", nfcp.CMD_FIRE_PULSE_RSP, b"\x00\xfa")])
        self.boot()
        self.assertEqual(self.fw.cues.pulse_ms, 250)
        self.assertEqual(self.command(nfcp.CMD_FIRE_PULSE),
                         [("rsp", nfcp.CMD_FIRE_PULSE_RSP, b"\x00\xfa")])

    def test_fire_pulse_refused_while_armed_or_out_of_range(self):
        self.boot()
        for data, code in (((0).to_bytes(2, "big"), nfcp.NACK_INVALID_VALUE),
                           ((2001).to_bytes(2, "big"), nfcp.NACK_INVALID_VALUE),
                           (b"\x01", nfcp.NACK_BAD_LENGTH)):
            self.assertEqual(self.command(nfcp.CMD_FIRE_PULSE, data),
                             [("nack", nfcp.CMD_FIRE_PULSE, code)])
        self.arm()
        self.assertEqual(self.command(nfcp.CMD_FIRE_PULSE, (100).to_bytes(2, "big")),
                         [("nack", nfcp.CMD_FIRE_PULSE, nfcp.NACK_REJECTED_ARMED)])
        self.assertEqual(self.fw.cues.pulse_ms, 5)
        self.assertFalse(os.path.exists("field_fire_pulse.bin"))

    # --- Saved ids ----------------------------------------------------------

    def test_ids_set_by_the_app_survive_a_restart(self):
        self.boot()
        self.assertTrue(self.fw.node.apply_setting("group", 7))
        self.assertTrue(self.fw.node.apply_setting("channel", 80))
        self.boot()
        network, group, uid, channel = self.fw.node.ids()
        self.assertEqual((group, channel), (7, 80))
        self.assertEqual(uid, 0x52840001)

    # --- Resistance ---------------------------------------------------------

    def test_resistance_scan_while_armed_restores_the_armed_outputs(self):
        self.boot()
        self.arm()
        replies = self.command(nfcp.CMD_RESISTANCE_REQ)
        self.assertEqual(replies[0][:2], ("rsp", nfcp.CMD_RESISTANCE_RSP))
        payload = replies[0][2]
        self.assertEqual(payload[2], self.fw.CUE_COUNT)
        self.assertEqual(len(payload), 4 + 2 * self.fw.CUE_COUNT)
        self.assertTrue(self.fw.ARMED)
        self.assertTrue(self.fw.outputs.is_enabled())

    def test_resistance_scan_refused_while_a_cue_is_on(self):
        self.boot()
        self.arm()
        self.fw.fire_mask(1)
        self.assertEqual(self.command(nfcp.CMD_RESISTANCE_REQ),
                         [("nack", nfcp.CMD_RESISTANCE_REQ, nfcp.NACK_INTERNAL_ERROR)])
        self.assertEqual(self.fw.outputs.current_mask(), 1)

    def test_calibration_bank_is_saved_and_survives_a_restart(self):
        self.boot()
        points = ((40, 0), (200, 20), (500, 47))
        data = bytes((nfcp.RESISTANCE_CALIBRATION_VERSION, 1, len(points)))
        for adc_mv, deci_ohms in points:
            data += adc_mv.to_bytes(2, "big") + deci_ohms.to_bytes(2, "big")
        self.assertEqual(self.command(nfcp.CMD_SET_RESISTANCE_CAL, data),
                         [("ack", nfcp.CMD_SET_RESISTANCE_CAL)])
        self.boot()
        # One bank per 8 cues; banks not set stay empty.
        self.assertEqual(self.fw.RESISTANCE_CALIBRATION_BANKS, ((), points, ()))

    def test_calibration_refused_when_armed_or_malformed(self):
        self.boot()
        version = nfcp.RESISTANCE_CALIBRATION_VERSION
        for data, code in ((bytes((version, 0)), nfcp.NACK_BAD_LENGTH),
                           (bytes((version, 3, 2)) + bytes(8), nfcp.NACK_INVALID_VALUE),
                           (bytes((version, 0, 2)) + bytes(4), nfcp.NACK_BAD_LENGTH),
                           (bytes((version, 0, 2)) + bytes(8), nfcp.NACK_INVALID_VALUE)):
            self.assertEqual(self.command(nfcp.CMD_SET_RESISTANCE_CAL, data),
                             [("nack", nfcp.CMD_SET_RESISTANCE_CAL, code)], data)
        self.arm()
        self.assertEqual(self.command(nfcp.CMD_SET_RESISTANCE_CAL, bytes((version, 0, 2))),
                         [("nack", nfcp.CMD_SET_RESISTANCE_CAL, nfcp.NACK_REJECTED_ARMED)])
        self.assertFalse(os.path.exists("field_resistance_cal.bin"))


class ModulesTests(FieldFirmwareCases, unittest.TestCase):
    """main/field_main.py importing its modules."""

    def load_firmware(self):
        sys.path.insert(0, str(MAIN))
        try:
            import field_main
        finally:
            sys.path.remove(str(MAIN))
        return field_main


class BundleTests(FieldFirmwareCases, unittest.TestCase):
    """The single-file image the board runs."""

    bundle = None

    def load_firmware(self):
        if BundleTests.bundle is None:
            BundleTests.bundle = compile(
                build_field_mpy_bundle.build_bundle(str(MAIN)), "field_bundle", "exec")
        module = types.ModuleType("field_bundle")
        exec(BundleTests.bundle, module.__dict__)
        return module


if __name__ == "__main__":
    unittest.main()
