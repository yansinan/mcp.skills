#!/usr/bin/env python3
"""Benchmark three search providers (DeepSeek / MiniMax / StepFun) on one query.

Runs INSIDE the LiteLLM container, which already holds DEEPSEEK_API_KEY,
MINIMAX_API_KEY and STEPFUN_API_KEY. Calls the upstream APIs directly, bypassing
LiteLLM's MCP gateway -- otherwise a key missing from object_permission.mcp_servers
returns 403 and you measure the permission layer instead of the provider.

Usage:
    docker cp search_provider_bench.py litellm:/tmp/bench.py
    docker exec litellm python3 /tmp/bench.py "your query here"

Read-only: issues search requests, writes nothing.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

QUERY = sys.argv[1] if len(sys.argv) > 1 else "Hermes Agent webui performance"

DEEPSEEK_BASE = os.environ.get("DEEPSEEK_API_BASE", "https://api.deepseek.com/v1").rstrip("/")
DEEPSEEK_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
MINIMAX_BASE = os.environ.get("MINIMAX_API_BASE", "https://api.minimaxi.com/v1").rstrip("/")
MINIMAX_KEY = os.environ.get("MINIMAX_API_KEY", "")
STEPFUN_KEY = os.environ.get("STEPFUN_API_KEY", "")
STEPFUN_URL = "https://api.stepfun.ai/step_plan/v1/mcp/web_search/mcp"


def http(method, url, headers, body=None, timeout=120):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace"), (time.time() - t0) * 1000, dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace"), (time.time() - t0) * 1000, dict(e.headers)
    except Exception as e:
        return 0, "%s: %s" % (type(e).__name__, e), (time.time() - t0) * 1000, {}


def json_or_sse(text):
    """StepFun answers with plain JSON-RPC; LiteLLM's own gateway answers SSE.
    Try the whole body first, then fall back to per-line SSE parsing."""
    try:
        return [json.loads(text)]
    except Exception:
        out = []
        for line in text.splitlines():
            if line.startswith("data:"):
                body = line[5:].strip()
                if body and body != "[DONE]":
                    try:
                        out.append(json.loads(body))
                    except Exception:
                        pass
        return out


def call_deepseek():
    return http("POST", DEEPSEEK_BASE + "/tools/search",
                {"Authorization": "Bearer " + DEEPSEEK_KEY, "Content-Type": "application/json"},
                {"query": QUERY, "count": 8})


def call_minimax():
    host = MINIMAX_BASE
    if host.endswith("/v1"):
        host = host[:-3]
    return http("POST", host + "/v1/coding_plan/search",
                {"Authorization": "Bearer " + MINIMAX_KEY,
                 "MM-API-Source": "Minimax-MCP",
                 "Content-Type": "application/json"},
                {"q": QUERY})


def call_stepfun():
    hdrs = {"Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": "Bearer " + STEPFUN_KEY}
    st, body, ms1, hh = http("POST", STEPFUN_URL, hdrs, {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "bench", "version": "1"}}})
    if st != 200:
        return st, body, ms1
    sid = hh.get("Mcp-Session-Id") or hh.get("mcp-session-id")
    if sid:
        hdrs["Mcp-Session-Id"] = sid
    hdrs["MCP-Protocol-Version"] = "2025-06-18"
    st2, body2, ms2, _ = http("POST", STEPFUN_URL, hdrs, {
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "web_search", "arguments": {"query": QUERY}}})
    return st2, body2, ms1 + ms2


def norm_deepseek(body):
    d = json.loads(body)
    return [{"title": r.get("title"), "url": r.get("url"),
             "date": r.get("date"), "score": r.get("rerank_score"),
             "snippet": (r.get("snippet") or "")[:200]}
            for r in (d.get("results") or []) if isinstance(r, dict)]


def norm_minimax(body):
    d = json.loads(body)
    out = []
    for r in (d.get("organic") or []):
        out.append({"title": r.get("title"), "url": r.get("link") or r.get("url"),
                    "date": r.get("date"), "snippet": (r.get("snippet") or "")[:200]})
    return out


def norm_stepfun(body):
    for p in json_or_sse(body):
        res = (p.get("result") or {})
        content = res.get("content")
        if not isinstance(content, list):
            continue
        text = "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
        try:
            inner = json.loads(text)
        except Exception:
            return []
        items = inner.get("results") or inner.get("organic") or inner.get("data") or []
        if isinstance(items, dict):
            items = items.get("results") or []
        return [{"title": i.get("title") or i.get("name"),
                 "url": i.get("url") or i.get("link"),
                 "date": i.get("date") or i.get("time"),
                 "snippet": (str(i.get("snippet") or i.get("summary") or i.get("content") or ""))[:200]}
                for i in items if isinstance(i, dict)]
    return []


PROVIDERS = [
    ("DeepSeek", call_deepseek, norm_deepseek),
    ("MiniMax", call_minimax, norm_minimax),
    ("StepFun", call_stepfun, norm_stepfun),
]


def main():
    print("QUERY: %s" % QUERY)
    print()
    results = {}
    for name, fn, norm in PROVIDERS:
        st, body, ms = fn()
        try:
            items = norm(body)
            err = ""
        except Exception as e:
            items, err = [], ("%s: %s" % (type(e).__name__, e))
        results[name] = {"ms": ms, "items": items}
        print("[%-9s] status=%s ms=%-7.0f results=%-3d %s"
              % (name, st, ms, len(items), err))

    print()
    print("=" * 76)
    for name, r in results.items():
        print("\n### %s  --  %.0f ms, %d results" % (name, r["ms"], len(r["items"])))
        for i, it in enumerate(r["items"][:8], 1):
            print("  %d. %s" % (i, (it.get("title") or "")[:95]))
            print("     %s" % (it.get("url") or "")[:120])
            if it.get("date"):
                print("     date=%s score=%s" % (it.get("date"), it.get("score")))

    def domains(name):
        return set(urllib.parse.urlparse(i.get("url") or "").netloc
                   for i in results[name]["items"])

    print("\n" + "=" * 76)
    print("DOMAIN OVERLAP (low overlap => complementary, keep all three)")
    print("=" * 76)
    names = list(results)
    for a in names:
        for b in names:
            if a < b:
                common = domains(a) & domains(b)
                print("%-9s vs %-9s common=%d %s" % (a, b, len(common), sorted(common)[:6]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
