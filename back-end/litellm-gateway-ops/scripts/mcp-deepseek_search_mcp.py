#!/usr/bin/env python3
"""DeepSeek 官方 Search/Fetch API 的 MCP 包装（模板）。

官方依据：https://api-docs.deepseek.com/guides/search/
  POST {base}/tools/search  -> {results:[{title,url,snippet,summary,rerank_score,authority,date}]}
  POST {base}/tools/fetch   -> {title, content}
鉴权：Authorization: Bearer <DEEPSEEK_API_KEY>
依赖：仅 mcp SDK + requests（LiteLLM 镜像自带，无需 pip）

计费：直接调此 API 为 $0.75/1000 次成功请求；模型走 server-side
工具（deepseek_web_search）时搜索不另计费，只算 token。

注意：mcp_servers 的 env 不会继承容器环境，必须在 config.yaml 里逐项写全
（DEEPSEEK_API_KEY / DEEPSEEK_API_BASE），否则子进程 KeyError -> MCPError。
"""
import os
import json
import requests
from mcp.server import MCPServer
from mcp.types import TextContent

API_BASE = os.environ.get("DEEPSEEK_API_BASE", "https://api.deepseek.com/v1").rstrip("/")
API_KEY = os.environ["DEEPSEEK_API_KEY"]

mcp = MCPServer("deepseek-search", log_level="WARNING")


def _post(path, body):
    r = requests.post(
        API_BASE + path,
        headers={"Authorization": "Bearer " + API_KEY, "Content-Type": "application/json"},
        json=body,
        timeout=90,
    )
    r.raise_for_status()
    return r.json()


@mcp.tool(description=(
    "Search the live web via DeepSeek's in-house search engine. "
    "Returns ranked results with title, url, snippet, summary, publish date and authority tier. "
    "Supports operators: site:, -site:, quoted exact phrase, lang:zh,en, after:2025, before:2026."
))
def web_search(query: str, count: int = 10, need_content: bool = False) -> TextContent:
    try:
        data = _post("/tools/search", {"query": query,
                                       "count": max(1, min(int(count), 50)),
                                       "need_content": bool(need_content)})
        return TextContent(type="text", text=json.dumps(data, ensure_ascii=False, indent=2))
    except Exception as e:
        return TextContent(type="text", text="DeepSeek web_search failed: %s" % (e,))


@mcp.tool(description=(
    "Fetch a single web page and return its readable content as Markdown. "
    "Use after web_search to read a promising result in full."
))
def web_fetch(url: str) -> TextContent:
    try:
        data = _post("/tools/fetch", {"url": url})
        return TextContent(type="text", text=json.dumps(data, ensure_ascii=False, indent=2))
    except Exception as e:
        return TextContent(type="text", text="DeepSeek web_fetch failed: %s" % (e,))


if __name__ == "__main__":
    # 同一份脚本既可 stdio（LiteLLM 同容器直接跑），也可独立 streamable-http
    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    if transport == "stdio":
        mcp.run()
    else:
        mcp.run(transport="streamable-http", host="0.0.0.0",
                port=int(os.environ.get("PORT", "8000")))
