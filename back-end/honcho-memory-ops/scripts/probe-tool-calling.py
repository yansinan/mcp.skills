#!/usr/bin/env python3
"""Verify a gateway model group can emit tool_calls before repointing a Honcho slot.

Honcho's hard requirement is tool calling, not raw model quality. A group that answers chat
fine can still fail every dream/dialectic iteration if it silently ignores `tools`. Probe
first, repoint second.

Usage:
    python3 probe-tool-calling.py honcho-chat stepfun cheap

Env:
    LITELLM_BASE_URL    default http://127.0.0.1:4000
    LITELLM_ENV_FILE    default /home/dr/workspace/liteLLM.docker/.env
    LITELLM_MASTER_KEY  overrides reading the key from the env file

Always exits 0; read the printed table. Never prints the key.
"""

import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("LITELLM_BASE_URL", "http://127.0.0.1:4000").rstrip("/")
ENV_FILE = os.environ.get("LITELLM_ENV_FILE", "/home/dr/workspace/liteLLM.docker/.env")

TOOLS = [{
    "type": "function",
    "function": {
        "name": "get_recent_history",
        "description": "Fetch recent conversation history",
        "parameters": {
            "type": "object",
            "properties": {"limit": {"type": "integer"}},
            "required": ["limit"],
        },
    },
}]


def master_key() -> str:
    key = os.environ.get("LITELLM_MASTER_KEY")
    if key:
        return key.strip()
    try:
        with open(ENV_FILE, encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("LITELLM_MASTER_KEY"):
                    return line.split("=", 1)[1].strip().strip("'\"")
    except OSError:
        pass
    sys.exit("no key: set LITELLM_MASTER_KEY or point LITELLM_ENV_FILE at the gateway .env")


def probe(key: str, group: str) -> str:
    body = {
        "model": group,
        "messages": [{"role": "user",
                      "content": "Call get_recent_history with limit 5. Use the tool."}],
        "tools": TOOLS,
        "tool_choice": "auto",
        "max_tokens": 200,
    }
    req = urllib.request.Request(
        f"{BASE}/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return f"HTTP {exc.code}: {exc.read().decode()[:120]}"
    except Exception as exc:  # noqa: BLE001 - report anything, never crash the sweep
        return f"ERR {exc}"

    served = data.get("model")
    calls = data["choices"][0]["message"].get("tool_calls")
    if calls:
        return f"OK   tool_calls=YES ({calls[0]['function']['name']})  served_by={served}"
    return f"WARN tool_calls=NO  served_by={served}  <-- do not repoint a tool-using slot here"


def main() -> None:
    groups = sys.argv[1:]
    if not groups:
        sys.exit(__doc__)
    key = master_key()
    for group in groups:
        print(f"{group:22} {probe(key, group)}")


if __name__ == "__main__":
    main()
