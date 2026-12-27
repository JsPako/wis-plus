#!/usr/bin/env python3
"""Launcher for every test in the project.

Usage:
    python tests/run_tests.py        normal run
    python tests/run_tests.py -v     verbose (shows each test name)

Discovers all test_*.py files under tests/, runs them with a tqdm
progress bar, and prints a summary with passed, failed, warnings and
skipped counts plus what failed.

Requires tqdm: run with the project .venv interpreter.
"""

import sys
import unittest
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tqdm import tqdm


class SummaryResult(unittest.TextTestResult):
    """Standard text result that ticks a progress bar per test."""

    def __init__(self, *args, total=0, **kwargs):
        super().__init__(*args, **kwargs)
        self.pbar = tqdm(total=total, desc="tests", unit="test")

    def startTest(self, test):
        super().startTest(test)
        self.pbar.update(1)


def main() -> int:
    verbose = "-v" in sys.argv
    tests_dir = ROOT / "tests"
    loader = unittest.TestLoader()
    suite = loader.discover(str(tests_dir), pattern="test_*.py")
    total = suite.countTestCases()

    if total == 0:
        print(f"No tests found under {tests_dir}")
        return 1

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        result = unittest.TextTestRunner(
            resultclass=SummaryResult, verbosity=2 if verbose else 1
        ).run(suite)

    result.pbar.close()

    failed = len(result.failures) + len(result.errors) + len(result.unexpectedSuccesses)
    skipped = len(result.skipped)
    passed = result.testsRun - failed - skipped - len(result.expectedFailures)

    print()
    print("==== Summary ====")
    print(f"Tests run: {result.testsRun}")
    print(f"Passed:    {passed}")
    print(f"Failed:    {failed}")
    print(f"Warnings:  {len(caught)}")
    print(f"Skipped:   {skipped}")

    if result.failures or result.errors or result.unexpectedSuccesses:
        print()
        print("Failures:")
        for test, tb in result.failures + result.errors + result.unexpectedSuccesses:
            last_line = tb.strip().splitlines()[-1] if tb.strip() else "no detail"
            print(f"  {test.id()}: {last_line}")

    if caught:
        print()
        print("Warnings:")
        for w in caught:
            print(f"  {w.filename}:{w.lineno}: {w.category.__name__}: {w.message}")

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())