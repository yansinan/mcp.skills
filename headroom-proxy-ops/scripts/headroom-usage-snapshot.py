#!/usr/bin/env python3
"""Append one compact Headroom usage snapshot to a JSONL ledger.

Used for the ongoing 'watch Headroom: tokens saved vs reruns caused' task.
Pulls /stats + /v1/retrieve/stats through nginx (works after 方案 B) and
writes one JSON line. Optional agent-observed counters (markers seen in
context, rerun commands) are passed via flags.

Usage:
  python3 headroom-usage-snapshot.py [--ledger PATH] [--session ID]
      [--markers N] [--reruns N] [--note TEXT]
"""
import argparse, json, os, time, urllib.request

BASE = "https://litellm.tail2e6efb.ts.net/headroom"
DEFAULT_LEDGER = os.path.expanduser("~/.hermes/cache/scratch/headroom-ledger.jsonl")


def get_json(url):
    with urllib.request.urlopen(url, timeout=25) as r:
        return json.loads(r.read().decode())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ledger", default=DEFAULT_LEDGER)
    ap.add_argument("--session", default=None)
    ap.add_argument("--markers", type=int, default=None)
    ap.add_argument("--reruns", type=int, default=None)
    ap.add_argument("--note", default="")
    a = ap.parse_args()

    st = get_json(BASE + "/stats")
    rs = get_json(BASE + "/v1/retrieve/stats")
    s = st.get("summary", {})
    cc = s.get("compression", {})
    tot = st.get("agent_usage", {}).get("totals", {})
    entry = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "session": a.session,
        "requests": s.get("api_requests"),
        "tokens_before": cc.get("total_tokens_before"),
        "tokens_saved": cc.get("total_tokens_removed"),
        "compressed_requests": cc.get("requests_compressed"),
        "avg_compression_pct": cc.get("avg_compression_pct"),
        "agent_totals": tot,
        "retrieve_entries": rs.get("store", {}).get("entry_count"),
        "retrieve_total": rs.get("store", {}).get("total_retrievals"),
        "overhead_avg_ms": st.get("overhead", {}).get("average_ms"),
        "markers_observed": a.markers,
        "rerun_commands": a.reruns,
        "note": a.note,
    }
    os.makedirs(os.path.dirname(a.ledger), exist_ok=True)
    with open(a.ledger, "a") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    print(json.dumps(entry, ensure_ascii=False))


if __name__ == "__main__":
    main()
