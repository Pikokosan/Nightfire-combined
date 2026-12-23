"""Build one .nfw file with the firmware for every board the app can update.

    py -3 scripts/build/build_firmware_package.py
    py -3 scripts/build/build_firmware_package.py --name "Nightfire 2027.1"

It is a zip: package.json, then radio/, field/ and audio/ with the files the
app's Firmware page installs. The app reads it with
lib/usb_install/firmware_package.dart in nightfire-app, which also refuses a
set that isn't complete. Board configs are never packed: each board keeps its
own.
"""
import argparse
import datetime
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

from build_field_mpy_bundle import build_audio_bundle, build_bundle
from build_usb_master_bundle import build as build_radio

ROOT = Path(__file__).resolve().parents[2]
# 2: the audio box's firmware is one file. Apps before 0.7.0 know only 1,
# and say they need an update.
FORMAT = 2

# Where each board's version is written.
VERSIONS = {
    'radio': ('main/nrf_usb_monitor_main.py', r'^MASTER_VERSION = b"([^"]+)"'),
    'field': ('main/field_main.py', r'^APP_FIRMWARE_VERSION = "([^"]+)"'),
    'audio': ('audio_box/main/audio_main.py', r'^APP_FIRMWARE_VERSION = "([^"]+)"'),
}


def version(board, root=ROOT):
    path, pattern = VERSIONS[board]
    found = re.search(pattern, (root / path).read_text(encoding='utf-8'), re.M)
    if not found:
        raise RuntimeError('No version in %s' % path)
    return found.group(1)


def compile_mpy(source, output, *options):
    """Compile with mpy-cross from Windows, or the one in WSL."""
    options = [*options, '-s', source.name]
    native = shutil.which('mpy-cross')
    if native:
        try:
            subprocess.run([native, *options, '-o', str(output), str(source)], check=True)
            return
        except (OSError, subprocess.CalledProcessError):
            print('Native mpy-cross could not compile; trying WSL.')

    def wsl_path(path):
        value = str(Path(path).resolve()).replace('\\', '/')
        return '/mnt/' + value[0].lower() + value[2:]
    subprocess.run(
        ['wsl.exe', '--', 'sh', '-lc',
         'compiler=$(command -v mpy-cross || printf "%s" "$HOME/.local/bin/mpy-cross"); '
         'exec "$compiler" "$@"', 'sh',
         *options, '-o', wsl_path(output), wsl_path(source)], check=True)


def build_boards(folder, root=ROOT):
    """Build every board's files into [folder]. Returns {board: [paths]}."""
    entry, bundle = build_radio(root, folder / 'radio')
    field_source = folder / 'field_main.py'
    field_source.write_text(build_bundle(str(root / 'main')), encoding='utf-8', newline='\n')
    field = folder / 'field_main.mpy'
    compile_mpy(field_source, field, '-O3')
    audio_source = folder / 'audio_main.py'
    audio_source.write_text(build_audio_bundle(str(root / 'main'), str(root / 'audio_box/main')),
                            encoding='utf-8', newline='\n')
    audio = folder / 'audio_main.mpy'
    compile_mpy(audio_source, audio, '-O3')
    return {'radio': [bundle, entry], 'field': [field], 'audio': [audio]}


def write_package(output, name, boards, versions):
    manifest = {
        'nightfire': 'firmware',
        'format': FORMAT,
        'name': name,
        'boards': {
            board: {'version': versions[board], 'files': [p.name for p in paths]}
            for board, paths in boards.items()
        },
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as package:
        package.writestr('package.json', json.dumps(manifest, indent=2))
        for board, paths in boards.items():
            for path in paths:
                package.write(path, '%s/%s' % (board, path.name))
    return manifest


# These run the very files that get packed.
TESTS = ('test_field_firmware.py', 'test_audio_box.py', 'test_player_link.py',
         'test_usb_master_control.py')


def check_sources(tests=TESTS, root=ROOT):
    """Run the firmware tests: a package must never hold code that fails them."""
    running = [(name, subprocess.Popen(
        [sys.executable, str(root / 'scripts/tests' / name)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)) for name in tests]
    failed = []
    for name, test in running:
        output = test.communicate()[0]
        if test.returncode:
            print(output)
            failed.append(name)
    if failed:
        raise SystemExit('No package built: %s failed.' % ', '.join(failed))


def main():
    today = datetime.date.today().isoformat()
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--name', default='Nightfire firmware ' + today,
                        help='shown in the app')
    parser.add_argument('--output', type=Path,
                        default=ROOT / 'dist/firmware' / ('nightfire-%s.nfw' % today))
    args = parser.parse_args()
    check_sources()
    versions = {board: version(board) for board in VERSIONS}
    with tempfile.TemporaryDirectory() as folder:
        write_package(args.output, args.name, build_boards(Path(folder)), versions)
    for board, value in versions.items():
        print('%-6s %s' % (board, value))
    print('Built %s (%d bytes)' % (args.output, args.output.stat().st_size))


if __name__ == '__main__':
    main()
