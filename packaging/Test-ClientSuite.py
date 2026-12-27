"""Run each Client unittest module in an isolated interpreter.

Windows Qt can terminate a single process that has loaded the full mixed GUI
and non-GUI suite. Isolating modules preserves each module's normal test run
and gives one reliable aggregate exit status.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "Client"
TESTS = CLIENT / "tests"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", default=sys.executable,
                        help="Python interpreter containing Client test dependencies")
    args = parser.parse_args()
    modules = sorted(TESTS.glob("test_*.py"))
    total = skipped = failures = 0
    for module in modules:
        try:
            run = subprocess.run(
                [args.python, "-m", "unittest", "discover", "-s", "tests",
                 "-p", module.name, "-q"],
                cwd=CLIENT, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=600, check=False)
            output = (run.stdout + run.stderr).strip()
        except (OSError, subprocess.TimeoutExpired) as error:
            failures += 1
            print(f"FAIL {module.name}: {type(error).__name__}: {error}")
            continue
        match = re.search(r"Ran\s+(\d+)\s+tests?", output)
        count = int(match.group(1)) if match else 0
        total += count
        skip_match = re.search(r"OK\s+\(skipped=(\d+)\)", output)
        skipped += int(skip_match.group(1)) if skip_match else 0
        if run.returncode:
            failures += 1
            print(f"FAIL {module.name} (exit {run.returncode})")
            print(output[-8000:])
        else:
            print(f"PASS {module.name}: {count} test(s)")
    print(f"TOTAL {total} test(s), {len(modules)} module(s), "
          f"{skipped} skipped, {failures} failed module(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
