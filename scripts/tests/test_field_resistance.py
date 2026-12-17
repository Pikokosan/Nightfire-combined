"""Host tests for field resistance calibration and NFCP payload parsing."""

import ast
from pathlib import Path
from types import SimpleNamespace
import unittest


ROOT = Path(__file__).resolve().parents[2]


class ResistanceCalibrationTests(unittest.TestCase):
    def setUp(self):
        namespace = {}
        source = ROOT / "main" / "field_measurement.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        calibration = next(
            node for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == "ResistanceCalibration"
        )
        exec(
            compile(ast.Module(body=[calibration], type_ignores=[]), str(source), "exec"),
            namespace,
        )
        self.calibration_type = namespace["ResistanceCalibration"]

    def test_piecewise_reference_values_and_interpolation(self):
        calibration = self.calibration_type(((100, 0), (300, 20), (600, 47)))
        self.assertTrue(calibration.is_valid())
        self.assertEqual(calibration.deci_ohms_from_adc_mv(100), 0)
        self.assertEqual(calibration.deci_ohms_from_adc_mv(300), 20)
        self.assertEqual(calibration.deci_ohms_from_adc_mv(600), 47)
        self.assertEqual(calibration.deci_ohms_from_adc_mv(200), 10)
        self.assertEqual(calibration.deci_ohms_from_adc_mv(295), 20)

    def test_rejects_duplicate_adc_points(self):
        calibration = self.calibration_type(((100, 0), (100, 20)))
        self.assertFalse(calibration.is_valid())
        self.assertIsNone(calibration.deci_ohms_from_adc_mv(100))


class ArmedResistanceMeasurementTests(unittest.TestCase):
    def make_namespace(self, armed=True, fire_mask=0, script_running=False):
        source = ROOT / "main" / "field_main.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        functions = [
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name in (
                "begin_resistance_measurement",
                "end_resistance_measurement",
            )
        ]
        calls = []
        namespace = {
            "ARMED": armed,
            "cues": SimpleNamespace(mask=fire_mask),
            "script": SimpleNamespace(running=script_running),
            "set_armed_outputs": lambda value: calls.append(("armed", value)),
            "disable_measurement_frontend": lambda: calls.append(("disable", None)),
        }
        exec(
            compile(ast.Module(body=functions, type_ignores=[]), str(source), "exec"),
            namespace,
        )
        return namespace, calls

    def test_armed_scan_temporarily_safes_and_restores_outputs(self):
        namespace, calls = self.make_namespace(armed=True)
        restore = namespace["begin_resistance_measurement"]()
        namespace["end_resistance_measurement"](restore)
        self.assertTrue(restore)
        self.assertEqual(
            calls,
            [("armed", False), ("disable", None), ("armed", True)],
        )

    def test_scan_is_blocked_during_an_active_fire_pulse(self):
        namespace, calls = self.make_namespace(armed=True, fire_mask=1)
        with self.assertRaises(RuntimeError):
            namespace["begin_resistance_measurement"]()
        self.assertEqual(calls, [])

    def test_scan_is_blocked_while_a_script_runs(self):
        namespace, calls = self.make_namespace(armed=True, script_running=True)
        with self.assertRaises(RuntimeError):
            namespace["begin_resistance_measurement"]()
        self.assertEqual(calls, [])


class ArmVoltageCheckTests(unittest.TestCase):
    def make_namespace(self, raw_adc):
        source = ROOT / "main" / "field_main.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        functions = [
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name in (
                "read_short_check_mv",
                "check_arm_voltage",
            )
        ]
        calls = []

        class FakePin:
            def value(self, value=None):
                if value is not None:
                    calls.append(("pin", value))

        class FakeOutputs:
            def set_enabled(self, value):
                calls.append(("enabled", value))

            def clear(self):
                calls.append(("clear", None))

        namespace = {
            "ARM_VOLTAGE_CHECK_ENABLED": True,
            "ARM_VOLTAGE_CHECK_SETTLE_MS": 50,
            "ARM_VOLTAGE_CHECK_MIN_MV": 500,
            "ARM_VOLTAGE_CHECK_SAMPLES": 4,
            "ARM_CONTROL_ACTIVE_VALUE": 1,
            "ADC_FULL_SCALE_MV": 3300,
            "ADC_SAMPLE_DELAY_US": 0,
            "arm_check_mv": None,
            "arm_control": FakePin(),
            "sense_adc": SimpleNamespace(read_u16=lambda: raw_adc),
            "pre_test": FakePin(),
            "safe_led": FakePin(),
            "arm_led": FakePin(),
            "outputs": FakeOutputs(),
            "clear_fire_outputs": lambda: calls.append(("fire_clear", None)),
            "time": SimpleNamespace(sleep_ms=lambda delay: calls.append(("sleep", delay))),
        }
        exec(
            compile(ast.Module(body=functions, type_ignores=[]), str(source), "exec"),
            namespace,
        )
        return namespace, calls

    def test_arm_check_passes_when_short_check_has_voltage(self):
        namespace, calls = self.make_namespace(20000)
        self.assertTrue(namespace["check_arm_voltage"]())
        self.assertGreater(namespace["arm_check_mv"], 500)
        self.assertIn(("enabled", False), calls)
        self.assertNotIn(("enabled", True), calls)

    def test_arm_check_fails_when_short_check_is_low(self):
        namespace, calls = self.make_namespace(1000)
        self.assertFalse(namespace["check_arm_voltage"]())
        self.assertLess(namespace["arm_check_mv"], 500)
        self.assertIn(("pin", 1), calls)


class FirePulseTests(unittest.TestCase):
    """The saved cue hold time (field_store) and the receive wait capped to
    it (field_outputs.CueOutputs). CMD_FIRE_PULSE itself is tested in
    test_field_firmware.py."""

    def setUp(self):
        import os
        import sys
        import tempfile
        sys.path.insert(0, str(ROOT / "main"))
        self.addCleanup(sys.path.remove, str(ROOT / "main"))
        import field_store
        self.store = field_store
        cwd = os.getcwd()
        folder = tempfile.TemporaryDirectory()
        os.chdir(folder.name)
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, cwd)

    def test_saved_value_replaces_config_and_bad_values_fall_back(self):
        store = self.store
        self.assertEqual(store.load_fire_pulse_ms(12), 12)      # nothing saved
        store.save_fire_pulse_ms(40)
        self.assertEqual(store.load_fire_pulse_ms(5), 40)
        store.save_crc_payload(store.FIRE_PULSE_PATH,
                               store.FIRE_PULSE_MAGIC + (5000).to_bytes(2, "big"))
        self.assertEqual(store.load_fire_pulse_ms(12), 12)      # out of range
        self.assertEqual(store.load_fire_pulse_ms(0), 5)        # bad config too

    def test_corrupt_file_reads_as_nothing_saved(self):
        store = self.store
        store.save_fire_pulse_ms(40)
        with open(store.FIRE_PULSE_PATH, "r+b") as data_file:
            data_file.seek(5)
            data_file.write(b"\x07")
        self.assertEqual(store.load_fire_pulse_ms(12), 12)

    def test_radio_wait_ends_when_the_earliest_cue_is_due(self):
        import time
        clock = SimpleNamespace(now=1000)
        saved = {name: getattr(time, name, None) for name in ("ticks_ms", "ticks_diff")}
        time.ticks_ms = lambda: clock.now
        time.ticks_diff = lambda a, b: a - b

        def restore():
            for name, value in saved.items():
                if value is None:
                    delattr(time, name)
                else:
                    setattr(time, name, value)
        self.addCleanup(restore)
        from field_outputs import CueOutputs

        cues = CueOutputs(SimpleNamespace(), 4, 5)
        self.assertEqual(cues.wait_ms(50), 50)
        cues.mask = 0b0101
        cues.deadlines[0] = clock.now + 30
        cues.deadlines[2] = clock.now + 8
        self.assertEqual(cues.wait_ms(50), 8)
        clock.now += 20
        self.assertEqual(cues.wait_ms(50), 1)


if __name__ == "__main__":
    unittest.main()
