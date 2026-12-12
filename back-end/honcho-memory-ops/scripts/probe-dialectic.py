#!/usr/bin/env python3
"""End-to-end Honcho dialectic smoke test.

Creates a throwaway session, writes a few messages, then issues one
`/peers/{peer}/chat` call and reports status + latency + whether the answer
reflects the written context. Prints the UTC window so you can correlate the
call against the gateway spend table (one query = many upstream LLM calls).

Run it INSIDE the api container (uses 127.0.0.1:8000):

    docker cp probe-dialectic.py honcho-api-1:/tmp/ && \
      docker exec honcho-api-1 /app/.venv/bin/python /tmp/probe-dialectic.py \
        --workspace hermes --observer dr --observed dr

API field-name traps this script already handles (they changed across versions):
  * session create takes `peers` (a dict), NOT `peer_names`
  * message create takes `peer_id`, NOT `peer_name`
  * peer names must match ^[a-zA-Z0-9_-]+$ — an '@' (e.g. hermes@x1tablet)
    is rejected on session create; omit it or use a plain alias for the
    observed peer when the real one fails validation.
"""
import argparse
import json
import time
import urllib.error
import urllib.request


BASE = "http://127.0.0.1:8000"


def post(path, body, timeout=240):
    req = urllib.request.Request(
        BASE + path, data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode()), time.time() - t0
    except urllib.error.HTTPError as e:
        return e.code, {"raw": e.read().decode()[:400]}, time.time() - t0
    except Exception as e:  # noqa: BLE001 - probe reports any failure
        return -1, {"err": str(e)}, time.time() - t0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace", default="hermes")
    ap.add_argument("--observer", default="dr")
    ap.add_argument("--observed", default="dr",
                    help="peer to query; must match ^[a-zA-Z0-9_-]+$")
    ap.add_argument("--level", default="medium")
    args = ap.parse_args()

    ws = args.workspace
    sid = f"smoke-{int(time.time())}"

    st, body, _ = post(f"/v3/workspaces/{ws}/sessions", {
        "id": sid,
        "peers": {args.observer: {}, args.observed: {}},
    })
    print(f"[create session] {sid} HTTP {st}" +
          ("" if st == 200 else f"  {str(body)[:200]}"))

    # Write the facts we expect to be recalled, with distinct keywords.
    facts = [
        "The backup strategy is restic to object storage, full run weekly.",
        "The service listens on port 4011 behind a reverse proxy.",
    ]
    for m in facts:
        post(f"/v3/workspaces/{ws}/sessions/{sid}/messages",
             {"messages": [{"peer_id": args.observer, "content": m}]})

    time.sleep(3)  # let the deriver index before querying

    window = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
    st, body, dt = post(f"/v3/workspaces/{ws}/peers/{args.observed}/chat", {
        "query": "What is the backup strategy and which port does the service use?",
        "session_id": sid,
        "reasoning_level": args.level,
    })
    ans = str(body.get("content", body))
    print(f"[dialectic] HTTP {st}  {dt:.2f}s  (UTC {window})")
    print("  answer:", ans[:300])
    hit = any(k in ans.lower() for k in ("restic", "4011"))
    print(f"  recall-check: {'OK — facts surfaced' if hit else 'MISS — no expected keyword'}")
    print("\nCorrelate spend: query the gateway around this UTC window; one dialectic "
          "call fans out into many upstream LLM calls (see references/cost-tuning.md).")


if __name__ == "__main__":
    main()
