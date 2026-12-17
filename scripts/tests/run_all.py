"""Run every offline test file, each in its own Python process.

The tests replace board modules (time, machine, nrf_radio) with fakes before
they import the firmware, and the firmware keeps those fakes. Sharing one
process lets one file's fakes leak into the next, so each file gets its own.

    py -3 scripts/tests/run_all.py           # all files
    py -3 scripts/tests/run_all.py mesh ltc  # files whose name contains a word

Exits non-zero if any file fails.
"""

import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def main(words):
    files = sorted(HERE.glob("test_*.py"))
    if words:
        files = [f for f in files if any(w in f.stem for w in words)]
    if not files:
        print("No test files match.")
        return 1
    failed = []
    start = time.monotonic()
    for path in files:
        result = subprocess.run(
            [sys.executable, str(path)], cwd=str(ROOT),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            universal_newlines=True, encoding="utf-8", errors="replace")
        ok = result.returncode == 0
        print("%-4s %s" % ("ok" if ok else "FAIL", path.name))
        if not ok:
            failed.append(path.name)
            print(result.stdout)
    print("%d files, %d failed, %.1f s" % (
        len(files), len(failed), time.monotonic() - start))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
