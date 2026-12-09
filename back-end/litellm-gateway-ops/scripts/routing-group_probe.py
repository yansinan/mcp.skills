#!/usr/bin/env python3
"""Probe an OpenAI-compatible gateway model group across the payload shapes a caller sends.

Answers two questions at once:
  1. Is the group healthy for every shape the caller really uses
     (bare, reasoning_effort, tools + parallel_tool_calls, stream)?
  2. Does the gateway answer the bare id but reject a decorated one (`<provider>/<id>`)?

Usage:
    python3 group_probe.py --base-url http://host/litellm/hermes --api-key "$KEY" --model cheep
    python3 group_probe.py --base-url http://host/litellm/hermes --api-key "$KEY" \\
            --model cheep --also litellm/cheep

Exit code 0 when every probe returned HTTP 200. The API key is never printed. Stdlib only.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

PROMPT = "reply with exactly one word: pong"
TOOLS = [{
    "type": "function",
    "function": {
        "name": "get_time",
        "description": "get the current time",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
}]


def _post(url: str, key: str, body: dict, timeout: float) -> tuple[int, str]:
    """POST one probe. Never raises: a probe must finish and report."""
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001 - report transport failures, do not abort the run
        return 0, f"{type(exc).__name__}: {exc}"


def _summarize(status: int, raw: str) -> str:
    if status == 0:
        return raw[:200].replace("\n", " ")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return raw[:200].replace("\n", " ")
    if "error" in data:
        err = data["error"]
        msg = err.get("message") if isinstance(err, dict) else str(err)
        return f"ERROR {str(msg)[:240]}".replace("\n", " ")
    choices = data.get("choices") or []
    if choices:
        msg = choices[0].get("message") or {}
        out = f"content={(msg.get('content') or '').strip()[:60]!r}"
        reasoning = (msg.get("reasoning_content") or "").strip()
        if reasoning:
            out += f" reasoning={reasoning[:60]!r}"
        return out
    return raw[:200].replace("\n", " ")


def _summarize_stream(raw: str) -> str:
    chunks: list[str] = []
    saw_done = False
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            saw_done = True
            continue
        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            continue
        for choice in data.get("choices") or []:
            delta = choice.get("delta") or {}
            if delta.get("content"):
                chunks.append(delta["content"])
    return f"content={''.join(chunks).strip()[:60]!r} done={saw_done}"


def probe(base_url: str, key: str, model: str, timeout: float) -> int:
    url = base_url.rstrip("/") + "/v1/chat/completions"
    msg = [{"role": "user", "content": PROMPT}]
    shapes = [
        ("bare", {"model": model, "messages": msg, "max_tokens": 64}),
        ("reasoning_effort", {"model": model, "messages": msg, "max_tokens": 64,
                              "reasoning_effort": "max"}),
        ("tools+parallel", {"model": model, "messages": msg, "max_tokens": 64,
                            "reasoning_effort": "max", "parallel_tool_calls": True,
                            "tools": TOOLS}),
        ("stream", {"model": model, "messages": msg, "max_tokens": 64,
                    "reasoning_effort": "max", "stream": True}),
    ]
    failures = 0
    print(f"== model={model!r} -> {url}")
    for name, body in shapes:
        status, raw = _post(url, key, body, timeout)
        if name == "stream" and status == 200:
            summary = _summarize_stream(raw)
        else:
            summary = _summarize(status, raw)
        ok = status == 200
        failures += 0 if ok else 1
        print(f"  [{'ok  ' if ok else 'FAIL'}] {name:18} HTTP {status}  {summary}")
    return failures


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base-url", required=True, help="gateway base, e.g. http://host/litellm/hermes")
    ap.add_argument("--api-key", required=True, help="bearer key (never printed)")
    ap.add_argument("--model", required=True, help="bare group id to probe")
    ap.add_argument("--also", action="append", default=[],
                    help="extra id to probe, e.g. a decorated '<provider>/<id>' for the bisect")
    ap.add_argument("--timeout", type=float, default=90.0)
    args = ap.parse_args()

    failures = 0
    for model in [args.model, *args.also]:
        failures += probe(args.base_url, args.api_key, model, args.timeout)
        print()
    print("ALL SHAPES OK" if failures == 0 else f"{failures} probe(s) failed")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
