import contextlib
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts' / 'build'))
import build_firmware_package as packer


class FirmwarePackageTests(unittest.TestCase):
    def test_the_audio_box_gets_one_file_from_every_builder(self):
        from build_field_mpy_bundle import AUDIO_BUNDLE_FILES, AUDIO_MARKER, build_audio_bundle
        bundle = build_audio_bundle(str(ROOT / 'main'), str(ROOT / 'audio_box/main'))
        self.assertIn(AUDIO_MARKER, bundle)
        for name in AUDIO_BUNDLE_FILES:
            # Nothing left to load from another file on the box.
            self.assertNotRegex(bundle, r'(?m)^\s*(import|from) %s\b' % name[:-3])
        script = (ROOT / 'scripts/install/upload_audio_box.ps1').read_text(encoding='utf-8')
        self.assertIn('--audio-dir', script)
        for name in AUDIO_BUNDLE_FILES:
            self.assertIn('"%s"' % name[:-3], script)      # old copies are deleted

    def test_nothing_is_packed_when_a_test_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            tests = Path(folder) / 'scripts' / 'tests'
            tests.mkdir(parents=True)
            (tests / 'good.py').write_text('')
            (tests / 'bad.py').write_text('raise SystemExit(1)')
            packer.check_sources(('good.py',), Path(folder))
            with self.assertRaisesRegex(SystemExit, 'bad.py failed'):
                with contextlib.redirect_stdout(io.StringIO()):
                    packer.check_sources(('good.py', 'bad.py'), Path(folder))

    def test_versions_come_from_the_sources(self):
        self.assertRegex(packer.version('radio'), r'^usb-master-\d+\.\d+\.\d+$')
        self.assertRegex(packer.version('field'), r'^\d+\.\d+\.\d+$')
        self.assertRegex(packer.version('audio'), r'^\d+\.\d+\.\d+$')

    def test_the_package_lists_and_holds_each_boards_files(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            one, two = folder / 'field_main.mpy', folder / 'main.py'
            one.write_bytes(b'field' * 100)
            two.write_bytes(b'radio')
            output = folder / 'new' / 'x.nfw'
            packer.write_package(output, 'Test', {'field': [one], 'radio': [two]},
                                 {'field': '1.2.3', 'radio': 'r'})
            with zipfile.ZipFile(output) as package:
                self.assertEqual(package.namelist(),
                                 ['package.json', 'field/field_main.mpy', 'radio/main.py'])
                self.assertEqual(package.read('field/field_main.mpy'), one.read_bytes())
                manifest = json.loads(package.read('package.json'))
        self.assertEqual((manifest['nightfire'], manifest['format'], manifest['name']),
                         ('firmware', 2, 'Test'))
        self.assertEqual(manifest['boards']['field'],
                         {'version': '1.2.3', 'files': ['field_main.mpy']})


if __name__ == '__main__':
    unittest.main()
