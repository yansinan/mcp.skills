#!/usr/bin/env python3
"""Batch reset all bundled skills listed in ``.bundled_manifest``.

Targets every name in the manifest, not just the ones discoverable in the
installed bundle tree.  A manifest entry can point at three different places:

1. the repo ``skills/`` tree          -> ``reset_bundled_skill(restore=True)``
2. ``optional-skills/``               -> ``reset`` returns ``bundled_missing``;
   repair the copy with ``restore_official_optional_skill`` when it is
   missing or has drifted from the official source
3. nowhere (upstream removed/folded it) -> nothing to restore, report only

Two rules that the naive "call reset on every name" loop breaks:

* Only a *drifted* optional copy is repaired.  Calling
  ``restore_official_optional_skill`` on an already-canonical copy still moves
  every same-named stray into a fresh backup dir, which deepens the backup
  nesting and leaks more phantom skills into ``hermes skills list``.
* A manifest entry is provenance (#95415): it is the only record that a copy is
  upstream-authored rather than agent-authored.  Optional and no-source names
  must therefore keep their entry, and their hash must track the CURRENT
  source (not the stale hash from when they still lived in the repo tree).

Run with the hermes venv interpreter and the repo on PYTHONPATH:

    PYTHONPATH=/home/dr/.hermes/hermes-agent \
      /home/dr/.hermes/hermes-agent/venv/bin/python \
      reset_bundled_skills.py --restore
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

LOG_DIR = Path("/home/dr/.hermes/logs")


def _log_line(path: Path, text: str) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write(text.rstrip("\n") + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description="Batch reset bundled skills")
    parser.add_argument("--restore", action="store_true",
                        help="Delete user copies and restore bundled versions (default)")
    parser.add_argument("--rebaseline", action="store_true",
                        help="Only re-baseline the manifest; keep user copies")
    parser.add_argument("--dry-run", action="store_true",
                        help="List manifest targets without changing anything")
    parser.add_argument("--name", action="append", default=[],
                        help="Only reset specific bundled skill names; repeatable")
    args = parser.parse_args()

    restore = not args.rebaseline

    # Hermes imports live from its venv/wrapper; keep import local.
    # 2026-11-27: reset_bundled_skill moved out of tools.skills_sync into
    # tools.skills_sync_bundled_ops; the old import path raises ImportError.
    from tools.skills_sync import _read_manifest
    from tools.skills_sync_bundled_ops import reset_bundled_skill
    from tools.skills_sync_optional import _optional_skill_index, _ss, restore_official_optional_skill

    ss = _ss()
    manifest = _read_manifest()
    target_names = args.name or sorted(manifest)

    if args.dry_run:
        for name in target_names:
            print(name)
        return 0

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d")
    log_path = LOG_DIR / f"reset-bundle-{stamp}.log"
    _log_line(log_path, f"=== run {dt.datetime.now().isoformat()} restore={restore} targets={len(target_names)} ===")

    bundled_index = dict(ss._discover_bundled_skills(ss._get_bundled_dir()))
    optional_index = _optional_skill_index()
    counts = {"restored": 0, "repaired": 0, "already_canonical": 0, "no_source": 0,
              "rebaselined": 0, "failed": 0}
    failures: list[str] = []
    repaired: list[str] = []

    for name in target_names:
        # --- 1. repo tree: the bundled-ops reset owns the manifest entry ---
        if name in bundled_index:
            result = reset_bundled_skill(name, restore=restore)
            if result.get("ok"):
                counts["restored"] += 1
                _log_line(log_path, f"OK\t{name}\t{result.get('action')}")
                print(f"OK\t{name}\t{result.get('action')}")
            else:
                counts["failed"] += 1
                failures.append(f"{name}: {result.get('message')}")
                _log_line(log_path, f"FAIL\t{name}\t{result.get('message')}")
                print(f"FAIL\t{name}\t{result.get('message')}")
            continue

        # --- 2. optional-skills/ ---
        if name not in optional_index:
            # --- 3. no upstream source at all: keep the manifest entry as
            # provenance and report only. ---
            counts["no_source"] += 1
            _log_line(log_path, f"NO-SOURCE\t{name}\tupstream removed or hub-installed")
            print(f"NO-SOURCE\t{name}")
            continue

        folder_name, install_path, src = optional_index[name]
        dest = ss._skills_dir().joinpath(*install_path.split("/"))
        canonical = dest.exists() and ss.dir_hash(dest) == ss.dir_hash(src)

        if restore and not canonical:
            repair = restore_official_optional_skill(name, restore=True)
            message = repair.get("message", "")
            # Two-part verdict (2026-11-30): the success string is exactly
            # "Official optional skill repair complete." — grepping for
            # "ok"/"restored"/"success" misclassifies it as a failure.
            if not (repair.get("ok") and message.startswith("Official optional skill repair complete.")):
                counts["failed"] += 1
                failures.append(f"{name}: {message}")
                _log_line(log_path, f"FAIL\t{name}\t{message}")
                print(f"FAIL\t{name}\t{message}")
                continue
            counts["repaired"] += 1
            repaired.append(name)
            canonical = True
            _log_line(log_path, f"REPAIRED\t{name}\t{install_path}")
            print(f"REPAIRED\t{name}\t{install_path}")
        elif canonical:
            counts["already_canonical"] += 1
            _log_line(log_path, f"CANONICAL\t{name}\t{install_path}")
            print(f"CANONICAL\t{name}\t{install_path}")

        # Re-baseline the manifest hash to the CURRENT source hash.  The old
        # entry still carried the hash from when the skill lived in the repo
        # tree, so every optional skill read as permanently drifted.
        if name in manifest:
            current = ss.dir_hash(src)
            if manifest[name] != current:
                manifest[name] = current
                ss._write_manifest(manifest)
                counts["rebaselined"] += 1
                _log_line(log_path, f"REBASELINED\t{name}\t{manifest[name][:8]}")
                print(f"REBASELINED\t{name}\t{manifest[name][:8]}")

    summary = (f"DONE restored={counts['restored']} repaired={counts['repaired']} "
               f"canonical={counts['already_canonical']} no_source={counts['no_source']} "
               f"rebaselined={counts['rebaselined']} failed={counts['failed']}")
    _log_line(log_path, summary)
    print(summary)
    if repaired:
        print("repaired: " + ", ".join(repaired))
    if failures:
        print("failures:")
        for line in failures:
            print("  " + line)
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
