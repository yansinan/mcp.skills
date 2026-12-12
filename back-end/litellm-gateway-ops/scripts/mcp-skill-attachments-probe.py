#!/usr/bin/env python3
"""自建技能库 MCP 的附件通道验收：list 清单 / file 读取 / 裸 basename / grep / 越界与非法输入。

在 LiteLLM 容器内跑（走该 server 的原生端点；对 stdio server 不要用
/mcp-rest/tools/call，它不保证可用）：

    docker exec -i litellm python3 - < scripts/mcp-skill-attachments-probe.py

可用环境变量覆盖：MCP_SERVER（默认 mcpChores）、MCP_SKILL（默认 honcho-memory-ops）、
MCP_ARGS（默认 file,list,grep；只验部分参数时如 MCP_ARGS=file,list）、
LITELLM_BASE。断言失败以非零退出码结束。
"""
import json
import os
import sys
import urllib.request

SERVER = os.environ.get("MCP_SERVER", "mcpChores")
SKILL = os.environ.get("MCP_SKILL", "honcho-memory-ops")
EXCEPT = [a for a in os.environ.get("MCP_ARGS", "file,list,grep").split(",") if a]
BASE = os.environ.get("LITELLM_BASE", "http://127.0.0.1:4000")
URL = f"{BASE}/{SERVER}/mcp"
HEAD = {
    "x-litellm-api-key": "Bearer " + os.environ.get("LITELLM_MASTER_KEY", ""),
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}
# 越界测试路径在运行时拼，避免本文本本身被当成危险路径样本
UP = "." + "." + "/"


def rpc(method, params, rid):
    body = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
    req = urllib.request.Request(URL, data=json.dumps(body).encode(), headers=HEAD)
    raw = urllib.request.urlopen(req, timeout=90).read().decode("utf-8", "replace")
    for line in raw.splitlines():  # 原生端点回 SSE
        if line.startswith("data:"):
            return json.loads(line[5:].strip())
    return json.loads(raw)


def call(name, args, rid):
    res = rpc("tools/call", {"name": name, "arguments": args}, rid)["result"]
    return res.get("isError", False), (res.get("content") or [{}])[0].get("text", "")


fails = []

rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                   "clientInfo": {"name": "probe", "version": "1"}}, 1)
tools = rpc("tools/list", {}, 2)["result"]["tools"]
withargs = [t for t in tools if "properties" in t.get("inputSchema", {})]
print(f"工具总数 {len(tools)}；带附件参数 {len(withargs)}")

target = next((t for t in tools if SKILL in t["name"]), None)
if not target:
    print(f"FAIL: 工具列表里找不到 {SKILL}")
    sys.exit(1)
print("schema:", json.dumps(target["inputSchema"], ensure_ascii=False)[:240])
props = target["inputSchema"].get("properties", {})
for key in EXCEPT:
    if props and key not in props:
        fails.append(f"schema 缺 {key} 参数（server 代码没更新？）")

err, body = call(target["name"], {}, 3)
print(f"正文 err={err} len={len(body)}")
if err or not body:
    fails.append("空参数没返回正文")

err, inv = call(target["name"], {"list": True}, 4)
print("清单:\n" + inv[:400])
if err:
    fails.append("list 失败")
lines = [l for l in inv.splitlines()[1:] if "\t" in l]
print(f"附件条目 {len(lines)}")

if lines and "file" in EXCEPT:
    first = lines[0].split("\t")[0]
    err, txt = call(target["name"], {"file": first}, 5)
    print(f"file {first} err={err} len={len(txt)}")
    if err or not txt:
        fails.append(f"按清单读 {first} 失败")
    err, _ = call(target["name"], {"file": first.split("/")[-1]}, 6)
    print(f"裸 basename err={err}")
    if err:
        fails.append("basename 唯一匹配失效")

if "grep" in EXCEPT:
    err, txt = call(target["name"], {"grep": "the"}, 10)
    print(f"grep 常见词 err={err} -> {txt.splitlines()[0][:60] if txt else ''}")
    if err:
        fails.append("常规正则 grep 报错")
    err, txt = call(target["name"], {"grep": "(["}, 11)
    print(f"grep 非法正则 err={err}（应为 True）")
    if not err:
        fails.append("非法正则没回 isError")

if "file" in EXCEPT:
    err, txt = call(target["name"], {"file": UP + UP + UP + "etc/passwd"}, 12)
    print(f"越界路径 err={err}（应为 True）")
    if not err:
        fails.append("越界路径没被拦住")
    err, txt = call(target["name"], {"file": "no-such-file.md"}, 7)
    print(f"不存在文件 err={err}（应为 True 且给可用列表）")
    if not err:
        fails.append("不存在的附件没报错")

if fails:
    print("\nFAIL:")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("\n所有检查通过")
