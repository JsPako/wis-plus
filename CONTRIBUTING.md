# Contributing

## Branches

`develop` is the working branch. Changes are merged into `master` once unit tests pass and there are no collisions with other code.

## Commits

`master` holds standardised release commits in this format:

    vX.Y.Z: what was added
    one short line saying what the commit does

Version numbers follow semver: patch for fixes, minor for additions, major for breaking changes. `develop` commits do not need versions.

## Reporting issues

The app installs a crash handler at startup (`utils/crash_handler.py`). Any unhandled exception is written to `crash_reports/` with the error type, message, traceback and environment details.

When opening an issue, attach the crash report file from `crash_reports/`. It contains everything needed to diagnose the problem and no personal data.

## Sources

PDFs are excluded from the repo because they contain copyrighted material from Mercedes and other individuals. See the README for where the sources come from and how to contribute to the people who made them available.