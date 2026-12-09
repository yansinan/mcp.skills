#!/usr/bin/env python3
"""MiniMax Coding-Plan MCP 的自包含实现（模板）。

按官方包 minimax-coding-plan-mcp v0.0.5 的逻辑重写：
  web_search       -> POST {host}/v1/coding_plan/search {"q": query}
  understand_image -> POST {host}/v1/coding_plan/vlm {"prompt","image_url"}
头：Authorization: Bearer <key> + MM-API-Source: Minimax-MCP

为什么要重写而不装官方包：
  1. 官方包纯 stdio，容器内已有 mcp 2.3.0，装包多余；
  2. 宿主 uv 建的 venv 挂进容器会因 ABI 不匹配 segfault（见技能 0b 节）。

两个坑：
  - payload 字段是 q（不是 query）
  - MINIMAX_API_BASE 常带 /v1，而端点本身含 /v1/coding_plan/..，拼接前要剥掉尾部 /v1
"""
import os
import base64
import json
import requests
from mcp.server import MCPServer
from mcp.types import TextContent

_host = os.environ.get("MINIMAX_API_BASE", "https://api.minimaxi.com/v1").rstrip("/")
if _host.endswith("/v1"):
    _host = _host[:-3]
API_HOST = _host
API_KEY = os.environ["MINIMAX_API_KEY"]

mcp = MCPServer("minimax-search", log_level="WARNING")

_session = requests.Session()
_session.headers.update({
    "Authorization": "Bearer " + API_KEY,
    "MM-API-Source": "Minimax-MCP",
    "Content-Type": "application/json",
})


def _post(path, body):
    r = _session.post(API_HOST + path, json=body, timeout=90)
    r.raise_for_status()
    data = r.json()
    base = data.get("base_resp") or {}
    if base.get("status_code") not in (0, None):
        raise RuntimeError("%s-%s" % (base.get("status_code"), base.get("status_msg")))
    return data


def _to_data_url(src):
    if src.startswith("@"):
        src = src[1:]
    if src.startswith("data:"):
        return src
    if src.startswith(("http://", "https://")):
        r = requests.get(src, timeout=60)
        r.raise_for_status()
        ct = r.headers.get("content-type", "").lower()
        fmt = "png" if "png" in ct else ("webp" if "webp" in ct else "jpeg")
        return "data:image/%s;base64,%s" % (fmt, base64.b64encode(r.content).decode())
    with open(src, "rb") as f:
        raw = f.read()
    low = src.lower()
    fmt = "png" if low.endswith(".png") else ("webp" if low.endswith(".webp") else "jpeg")
    return "data:image/%s;base64,%s" % (fmt, base64.b64encode(raw).decode())


@mcp.tool(description=(
    "Search real-time or external information on the web via MiniMax Coding Plan. "
    "Returns organic results with title, link, snippet, date, plus related_searches. "
    "Aim for 3-5 keywords per query."
))
def web_search(query: str) -> TextContent:
    try:
        data = _post("/v1/coding_plan/search", {"q": query})
        return TextContent(type="text", text=json.dumps(data, ensure_ascii=False, indent=2))
    except Exception as e:
        return TextContent(type="text", text="MiniMax web_search failed: %s" % (e,))


@mcp.tool(description=(
    "Analyze or describe an image (JPEG/PNG/WebP only) from an HTTP(S) URL, "
    "a local file path, or a base64 data URL. Returns a text description."
))
def understand_image(prompt: str, image_source: str) -> TextContent:
    try:
        data = _post("/v1/coding_plan/vlm",
                     {"prompt": prompt, "image_url": _to_data_url(image_source)})
        return TextContent(type="text", text=data.get("content", ""))
    except Exception as e:
        return TextContent(type="text", text="MiniMax understand_image failed: %s" % (e,))


if __name__ == "__main__":
    mcp.run()
