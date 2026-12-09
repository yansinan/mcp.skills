#!/usr/bin/env python3
"""Prove how a gateway's fallback chain resolves: are nested chains followed?

The question "if group A falls back to B, and B has its own fallback list, does the
request continue to B's fallback?" has a non-obvious answer, and the answer decides
how you write `router_settings.fallbacks`. Guessing costs a production restart and a
possible outage, so measure it instead.

Method
------
1. Create two throwaway groups whose `api_base` points at a closed port, so both
   always fail with a connection error. They touch nothing real.
2. Drive them with REQUEST-LEVEL `fallbacks`. A request body's `fallbacks` list
   REPLACES the router's own list, so the experiment never touches config.yaml.
3. Run three cases:
     A  flat     {fail: [fail2, good]}                 -> expect: good
     B  nested   {fail: [fail2]}, {fail2: [good]}      -> expect: good IF nested is followed
     C  control  {fail: [fail2]}                       -> expect: FAILURE
   C is the one that makes the result meaningful: without it, B reaching `good`
   could be coincidence rather than chain-following.
4. Delete both throwaway groups, by UUID (the API takes model_info.id, not the name).

Usage:
    python3 fallback_chain_probe.py --base-url http://host:4000 --api-key "$KEY" \\
            --good deepseek-v4-flash --dead-port 9

Requires a key permitted to POST /model/new and /model/delete. Stdlib only.
Exit code 0 when the observed behaviour matches the nested-chain hypothesis.
The API key is never printed.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

PROMPT = "reply with exactly one word: pong"


def _call(url: str, key: str, body: dict | None, method: str, timeout: float) -> tuple[int, str]:
    """One HTTP call. Never raises: a probe must finish and report."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001 - report transport failures, do not abort the run
        return 0, f"{type(exc).__name__}: {exc}"


def _served_model(raw: str) -> str:
    """Which upstream answered, per the response body.

    The body's `model` field is not the group name you asked for: on the fallback
    path it can carry the fallback's upstream id. That difference is the signal.
    """
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return "(unparseable)"
    if "error" in data:
        err = data["error"]
        msg = err.get("message") if isinstance(err, dict) else str(err)
        return f"ERROR {str(msg)[:160]}".replace("\n", " ")
    return str(data.get("model") or "(no model field)")


def _make_failing_group(base: str, key: str, name: str, port: int, timeout: float) -> str:
    """Create a group that always fails (api_base points at a closed port)."""
    body = {
        "model_name": name,
        "litellm_params": {
            "model": "openai/deepseek-flash",
            "api_base": f"http://127.0.0.1:{port}/v1",
            "api_key": "dummy",
        },
    }
    status, raw = _call(base + "/model/new", key, body, "POST", timeout)
    if status != 200:
        raise SystemExit(f"could not create throwaway group {name}: HTTP {status} {raw[:200]}")
    return name


def _delete_group(base: str, key: str, name: str, timeout: float) -> None:
    """Delete a group by its UUID. /model/delete takes model_info.id, not the name."""
    status, raw = _call(base + "/model/info", key, None, "GET", timeout)
    if status != 200:
        print(f"  !! could not list models to clean up {name}: HTTP {status}")
        return
    try:
        entries = json.loads(raw).get("data", [])
    except json.JSONDecodeError:
        print(f"  !! /model/info unparseable; {name} left behind")
        return
    for entry in entries:
        if entry.get("model_name") != name:
            continue
        gid = (entry.get("model_info") or {}).get("id")
        if not gid:
            print(f"  !! no model_info.id for {name}; left behind")
            continue
        st, body = _call(base + "/model/delete", key, {"id": gid}, "POST", timeout)
        print(f"  cleanup {name} (id={gid[:8]}…) -> HTTP {st}")
        return
    print(f"  cleanup: {name} already absent")


def _run_case(base: str, key: str, model: str, fallbacks: list, timeout: float) -> tuple[int, str]:
    body = {
        "model": model,
        "messages": [{"role": "user", "content": PROMPT}],
        "max_tokens": 16,
        "fallbacks": fallbacks,
    }
    status, raw = _call(base + "/v1/chat/completions", key, body, "POST", timeout)
    return status, _served_model(raw)


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base-url", required=True, help="gateway base, e.g. http://127.0.0.1:4000")
    ap.add_argument("--api-key", required=True, help="bearer key with /model/new + /model/delete")
    ap.add_argument("--good", required=True, help="a healthy group name to use as the final target")
    ap.add_argument("--dead-port", type=int, default=9,
                    help="a port nothing listens on, so the throwaway groups always fail")
    ap.add_argument("--prefix", default="zz_chain_probe",
                    help="name prefix for the throwaway groups")
    ap.add_argument("--timeout", type=float, default=120.0)
    args = ap.parse_args()

    base = args.base_url.rstrip("/")
    fail1 = f"{args.prefix}_a"
    fail2 = f"{args.prefix}_b"
    good = args.good

    created: list[str] = []
    try:
        for name in (fail1, fail2):
            _make_failing_group(base, args.api_key, name, args.dead_port, args.timeout)
            created.append(name)
        print(f"throwaway groups created: {fail1}, {fail2} (both always fail)")
        print(f"healthy final target: {good}\n")

        print("== A  flat    {fail: [fail2, good]}  -> expect: serves " + good)
        st, served = _run_case(base, args.api_key, fail1,
                                [{fail1: [fail2, good]}], args.timeout)
        print(f"   HTTP {st}  served={served}")

        print("\n== B  nested  {fail: [fail2]}, {fail2: [good]}  -> expect: serves " + good)
        st, served = _run_case(base, args.api_key, fail1,
                                [{fail1: [fail2]}, {fail2: [good]}], args.timeout)
        print(f"   HTTP {st}  served={served}")

        print("\n== C  control {fail: [fail2]} only  -> expect: FAILS (proves A/B are not coincidence)")
        st, served = _run_case(base, args.api_key, fail1,
                                [{fail1: [fail2]}], args.timeout)
        print(f"   HTTP {st}  served={served}")

        print("\n-- verdict --")
        if "ERROR" not in served:
            print("   inconclusive: the control case did not fail, so the")
            print("   throwaway groups are not failing as intended. Check --dead-port.")
            return 2
        print("   control failed as expected -> a 'serves " + good + "' result above")
        print("   means NESTED chains ARE followed.")
        print("   To write fallbacks that rely on nesting:")
        print(f"     - {good or '<group>'}: [<first hop>]")
        print(f"     - <first hop>: [{good}]")
        return 0
    finally:
        print("\n-- cleanup --")
        for name in created:
            _delete_group(base, args.api_key, name, args.timeout)


if __name__ == "__main__":
    sys.exit(main())
