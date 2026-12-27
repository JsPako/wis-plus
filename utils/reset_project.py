"""Reset generated project state.

Deletes things the project creates at runtime so they regenerate cleanly:

* the database file (database/wis.db). ensure_db() recreates it from
  schema.sql on the next open. Use this after schema changes, since old
  schema files are not migrated automatically.
* cache files for OCR and similar features. There is no persistent OCR
  cache yet (ingest_ocr uses system temp directories that clean
  themselves), so CACHE_DIRS below is where new cache locations go once
  they are implemented. Add a line and it gets deleted too.

Run directly with:

    python -m utils.reset_project          # asks for confirmation
    python -m utils.reset_project --yes    # no prompt
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# The database file. Same location database/connection.py uses.
DATABASE_FILE = PROJECT_ROOT / "database" / "wis.db"

# Directories holding generated cache files. Empty for now: OCR cache and
# friends land here once implemented. Add them as ("name", relative path)
# and reset_project() will remove them.
CACHE_DIRS: list[tuple[str, Path]] = []


def _label(path: Path) -> str:
    """Project relative path when possible, absolute otherwise."""
    try:
        return str(path.relative_to(PROJECT_ROOT))
    except ValueError:
        return str(path)


def _remove_file(path: Path, verbose: bool) -> bool:
    if not path.exists():
        return False
    path.unlink()
    if verbose:
        print(f"Deleted {_label(path)}")
    return True


def _remove_dir(path: Path, verbose: bool) -> bool:
    """Remove a directory tree. Keeps the empty directory."""
    if not path.exists():
        return False
    shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)
    if verbose:
        print(f"Cleared {_label(path)}")
    return True


def reset_project(verbose: bool = True, assume_yes: bool = False) -> list[str]:
    """Delete generated state and return the things that were removed.

    Never touches source data: pdfs/, data/ or crash_reports/.
    """
    targets: list[tuple[str, Path, bool]] = [
        ("database", DATABASE_FILE, False),
        *[(f"cache: {name}", path, True) for name, path in CACHE_DIRS],
    ]

    to_remove = [(label, path, is_dir) for label, path, is_dir in targets if path.exists()]
    if not to_remove:
        if verbose:
            print("Nothing to reset.")
        return []

    if not assume_yes:
        print("About to delete:")
        for label, path, _ in to_remove:
            print(f"  {label}: {_label(path)}")
        answer = input("Continue? [y/N] ").strip().lower()
        if answer not in ("y", "yes"):
            print("Aborted. Nothing was deleted.")
            return []

    removed: list[str] = []
    for label, path, is_dir in to_remove:
        if is_dir:
            if _remove_dir(path, verbose):
                removed.append(label)
        elif _remove_file(path, verbose):
            removed.append(label)

    if verbose and removed:
        print("Reset done. The database will be rebuilt on next open.")
    return removed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Delete generated project state (database, caches).")
    parser.add_argument("--yes", action="store_true", help="Skip the confirmation prompt.")
    parser.add_argument("--quiet", action="store_true", help="Only print the summary line.")
    args = parser.parse_args(argv)

    try:
        reset_project(verbose=not args.quiet, assume_yes=args.yes)
    except (KeyboardInterrupt, EOFError):
        print("\nAborted.")
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())