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

import functools
import io
import sys
import unittest
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tqdm import tqdm


class SummaryResult(unittest.TextTestResult):
    """Standard text result that ticks a progress bar per test."""

    BAR_FORMAT = "{desc} {bar} | {n_fmt}/{total_fmt} [{elapsed}<{remaining}]{postfix}"

    def __init__(self, *args, total=0, **kwargs):
        super().__init__(*args, **kwargs)
        self.pbar = tqdm(
            total=total,
            desc="Running tests",
            bar_format=self.BAR_FORMAT,
            dynamic_ncols=True,
            # No bar in CI or redirected logs, where the escape codes
            # and redraws just add noise.
            disable=not sys.stderr.isatty(),
        )

    def startTest(self, test):
        super().startTest(test)
        self.pbar.update(1)

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self._refresh_status()

    def addError(self, test, err):
        super().addError(test, err)
        self._refresh_status()

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self._refresh_status()

    def addExpectedFailure(self, test, err):
        super().addExpectedFailure(test, err)
        self._refresh_status()

    def _refresh_status(self):
        failed = len(self.failures) + len(self.errors) + len(self.unexpectedSuccesses)
        parts = []
        if failed:
            parts.append(f"FAILED: {failed}")
        if self.skipped:
            parts.append(f"skipped: {len(self.skipped)}")
        if self.expectedFailures:
            parts.append(f"expected failures: {len(self.expectedFailures)}")
        self.pbar.set_postfix_str(", ".join(parts), refresh=True)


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
        # Normally we buffer unittest's own output: it always prints a
        # "Ran N tests / OK" block, even at verbosity 0, and that forces
        # the bar to reprint on its own line. On failure the buffer is
        # shown so tracebacks are still available.
        buf = io.StringIO()
        runner = unittest.TextTestRunner(
            stream=sys.stderr if verbose else buf,
            resultclass=functools.partial(SummaryResult, total=total),
            verbosity=2 if verbose else 0,
        )
        result = runner.run(suite)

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
        if not verbose:
            print()
            print(buf.getvalue().rstrip())
        print()
        print("Failures:")
        for test, tb in result.failures + result.errors + result.unexpectedSuccesses:
            last_line = tb.strip().splitlines()[-1] if tb.strip() else "no detail"
            print(f"  {test.id()}: {last_line}")

    if caught:
        # Dedupe by (category, message): once dependencies grow, the
        # same warning can fire hundreds of times.
        seen = set()
        unique = []
        for w in caught:
            key = (w.category.__name__, str(w.message))
            if key not in seen:
                seen.add(key)
                unique.append(w)
        print()
        print(f"Warnings ({len(caught)} total, {len(unique)} unique):")
        for w in unique:
            print(f"  {w.filename}:{w.lineno}: {w.category.__name__}: {w.message}")

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())