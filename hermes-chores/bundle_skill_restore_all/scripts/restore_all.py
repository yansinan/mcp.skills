#!/usr/bin/env python3
"""Deprecated shim — forwards to the canonical ``reset_bundled_skills.py``.

The previous implementation of this file imported ``reset_bundled_skill``
from ``tools.skills_sync``, but that symbol moved to
``tools.skills_sync_bundled_ops`` (2026-11-27).  The old import therefore
raised ``ImportError`` and the script could not run at all.

There is now exactly ONE restore implementation:
``local_share/hermes/reset-bundle-skills/scripts/reset_bundled_skills.py``.
It handles the three-way dispatch (repo tree / optional-skills / no-source)
and preserves manifest provenance.  Do not re-add a second restore path here.

Usage (kept for backwards compatibility)::

    python3 restore_all.py              # same as --restore
    python3 restore_all.py --dry-run    # list manifest targets
    python3 restore_all.py --check      # alias for --dry-run
"""
from __future__ import annotations

import runpy
import sys
from pathlib import Path

CANONICAL = (
    Path(__file__).resolve().parents[3]
    / "hermes"
    / "reset-bundle-skills"
    / "scripts"
    / "reset_bundled_skills.py"
)

# Map the legacy flags onto the canonical runner's flags.
_ARGV_MAP = {"--check": "--dry-run"}


def main() -> int:
    if not CANONICAL.is_file():
        print(f"canonical runner not found: {CANONICAL}", file=sys.stderr)
        return 2

    argv = [str(CANONICAL)]
    for arg in sys.argv[1:]:
        argv.append(_ARGV_MAP.get(arg, arg))
    if not any(a in ("--restore", "--rebaseline", "--dry-run") for a in argv[1:]):
        argv.append("--restore")

    print(
        "[deprecated] restore_all.py forwards to "
        f"{CANONICAL.name}; use reset-bundle-skills directly.",
        file=sys.stderr,
    )
    sys.argv = argv
    runpy.run_path(str(CANONICAL), run_name="__main__")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
