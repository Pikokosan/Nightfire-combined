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
    def test_the_audio_files_are_the_ones_the_pc_installer_uploads(self):
        script = (ROOT / 'scripts/install/upload_audio_box.ps1').read_text(encoding='utf-8')
        listed = dict(re.findall(r'^    "(\w+)" = "\.\\([\w\\]+)\\\w+\.py"', script, re.M))
        self.assertEqual({k: v.replace('\\', '/') for k, v in listed.items()},
                         packer.AUDIO_FILES)
        for name, folder in packer.AUDIO_FILES.items():
            self.assertTrue((ROOT / folder / (name + '.py')).exists(), name)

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
                         ('firmware', 1, 'Test'))
        self.assertEqual(manifest['boards']['field'],
                         {'version': '1.2.3', 'files': ['field_main.mpy']})


if __name__ == '__main__':
    unittest.main()
