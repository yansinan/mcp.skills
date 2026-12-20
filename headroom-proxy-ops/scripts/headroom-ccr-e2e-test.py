#!/usr/bin/env python3
"""Headroom CCR 回捞端到端验证（合成请求，不依赖 Hermes 会话）。

用法: python3 headroom-ccr-e2e-test.py [--system HINT]

做什么: 向 https://litellm.tail2e6efb.ts.net/headroom/v1/chat/completions 发一个
OpenAI chat 请求：900 行日志的 tool 消息（>8KB，触发压缩）+ tools=[terminal]，
问「最后一行是什么」。

成功标准:
  1. 回答里含随机 marker（FINAL-xxxxxxxxxx）
  2. 响应 tool_calls=None（说明 retrieve 由代理在服务端代答，客户端看不到工具调用）
  3. headroom 日志出现 `CCR: retrieval tool call on the direct chat path` /
     `CCR: Handling 1 retrieval(s)`
  4. /v1/retrieve/stats 的 store.total_retrievals 比调用前 +1

依赖: HEADROOM_CCR_BUFFERED_CHAT_STREAMING=1（stream 代答）或走非 stream 直连；
      本脚本用 stream=false（direct chat path 也支持 CCR 代答）。
"""
import argparse
import json
import sys
import time
import urllib.request
import uuid

BASE = "https://litellm.tail2e6efb.ts.net/headroom"
DEFAULT_SYSTEM = (
    "You are a coding agent. 工具输出里出现 <<ccr:abc>> 或 [N items compressed ... hash=abc] "
    "标记时，这是 Headroom 压缩标记不是文件/截断；需要原文时调 headroom_retrieve(hash=...) 取回，不要重跑命令。"
)


def stats():
    try:
        with urllib.request.urlopen(BASE + "/v1/retrieve/stats", timeout=20) as r:
            return json.loads(r.read().decode())
    except Exception:
        return {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--system", default=DEFAULT_SYSTEM)
    ap.add_argument("--model", default="cheap")
    args = ap.parse_args()

    before = (stats().get("store") or {}).get("total_retrievals")
    marker = "FINAL-" + uuid.uuid4().hex[:10]
    lines = [f"2026-12-20 01:{i % 60:02d}:{i % 60:02d},{i % 1000:03d} INFO worker.step: item={i} payload={'x' * 40}"
             for i in range(900)]
    lines.append("2026-12-20 01:59:59,999 INFO worker.done: " + marker)
    big = "\n".join(lines)

    tools = [{
        "type": "function",
        "function": {
            "name": "terminal",
            "description": "Run a shell command and return stdout.",
            "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        },
    }]
    messages = [
        {"role": "system", "content": args.system},
        {"role": "user", "content": "Run the deploy log summary command."},
        {"role": "assistant", "content": None,
         "tool_calls": [{"id": "call_1", "type": "function",
                         "function": {"name": "terminal", "arguments": json.dumps({"command": "cat deploy.log"})}}]},
        {"role": "tool", "tool_call_id": "call_1", "name": "terminal", "content": big},
        {"role": "user", "content": "上面命令输出的最后一行是什么？只回答那一行的内容，不要解释。"},
    ]
    body = json.dumps({"model": args.model, "messages": messages, "tools": tools,
                       "stream": False, "max_tokens": 400}).encode()
    req = urllib.request.Request(BASE + "/v1/chat/completions", data=body,
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=300) as r:
        d = json.loads(r.read().decode())
    msg = d["choices"][0]["message"]
    content = str(msg.get("content"))
    print("elapsed %.1fs finish=%s" % (time.time() - t0, d["choices"][0].get("finish_reason")))
    print("prompt_tokens:", (d.get("usage") or {}).get("prompt_tokens"))
    print("answer_has_marker:", marker in content)
    print("tool_calls:", "yes" if msg.get("tool_calls") else "no")
    after = (stats().get("store") or {}).get("total_retrievals")
    print("total_retrievals: %s -> %s" % (before, after))
    ok = marker in content and not msg.get("tool_calls") and (after or 0) > (before or 0)
    print("RESULT:", "PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
