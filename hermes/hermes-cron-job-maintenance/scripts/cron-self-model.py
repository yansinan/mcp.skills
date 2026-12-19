#!/usr/bin/env python3
"""Print the model/provider actually used by the CURRENT Hermes session.

Authoritative source is state.db (runtime record), not jobs.json (config).
Used by the daily-skill-maintenance cron job so its briefing reports the
real model instead of a hardcoded template value.
"""
import os
import sqlite3
from pathlib import Path

DB = str(Path.home() / ".hermes" / "state.db")


def main() -> int:
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    sid = os.environ.get("HERMES_SESSION_ID", "").strip()
    row = None
    source = "最近一条 cron 会话"
    if sid:
        row = con.execute(
            "select model, billing_provider, billing_base_url from sessions where id=?",
            (sid,),
        ).fetchone()
        if row:
            source = "HERMES_SESSION_ID"
    if not row:
        row = con.execute(
            "select model, billing_provider, billing_base_url from sessions "
            "where source='cron' order by last_activity_at desc limit 1"
        ).fetchone()
        source = "最近一条 cron 会话"
    if not row:
        print("模型：未确认")
        return 0
    model, provider, base_url = row
    print(f"模型：{model}")
    print(f"Provider：{provider}")
    print(f"Base URL：{base_url}")
    print(f"来源：{source}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())