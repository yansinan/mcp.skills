#!/usr/bin/env python3
"""LiteLLM config.yaml 重启前静态检查。

专抓 yaml.safe_load 抓不到的坑：
  1. mcp_servers 名字含 '-'  → 整个 proxy 启动失败（Server name cannot contain '-'）
  2. mcp_servers 名字含其他非法字符
  3. stdio server 的 env 为空 → 子进程拿不到密钥，tools/list 报 MCPError
  4. transport 写成了 streamable_http / streamable-http（只认 http|sse|stdio）
  5. os.environ/ 写在 mcp_servers 里 → 不插值，原字符串会发给上游

用法（宿主机或容器里都行）：
    python3 validate_mcp_servers_config.py /path/to/config.yaml
退出码 1 = 有阻断性问题（不要重启）。
"""
import re
import sys

# 与 LiteLLM 的 validate_mcp_server_name 保持一致：字母、数字、下划线
VALID_NAME = re.compile(r"^[A-Za-z0-9_]+$")
VALID_TRANSPORT = {"http", "sse", "stdio"}


def check(path):
    try:
        import yaml
    except ImportError:
        print("need PyYAML: pip install pyyaml  (or run inside the litellm container)")
        return 2

    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}

    servers = cfg.get("mcp_servers") or {}
    if not isinstance(servers, dict):
        print("BLOCKER: mcp_servers 必须是 dict 格式（server_name: {...}），不能是列表")
        return 1

    blockers = []
    warnings = []

    for name, spec in servers.items():
        spec = spec or {}
        transport = spec.get("transport", "http")

        if not VALID_NAME.match(name):
            blockers.append(
                f"server 名 '{name}' 含非法字符 —— LiteLLM 会在启动时抛 "
                f"Server name cannot contain '-' 并让整个 proxy 退出。改用下划线或 camelCase。"
            )

        if transport not in VALID_TRANSPORT:
            blockers.append(
                f"{name}: transport='{transport}' 不合法，只能是 http / sse / stdio"
                f"（streamable HTTP 写 'http'，不是 'streamable_http'）"
            )

        if transport == "stdio":
            one_of = ("command", "args")
            if not any(spec.get(k) for k in one_of):
                blockers.append(f"{name}: stdio 缺 command/args")
            if not spec.get("env"):
                warnings.append(
                    f"{name}: stdio 未声明 env。子进程拿不到容器环境变量；"
                    f"若脚本读 os.environ[\"X\"] 会 KeyError，表现为 tools/list 报 MCPError。"
                )

        for field in ("env", "static_headers"):
            for k, v in (spec.get(field) or {}).items():
                if isinstance(v, str) and v.startswith("os.environ/"):
                    blockers.append(
                        f"{name}.{field}.{k} = '{v}' —— mcp_servers 不做 os.environ/ 插值，"
                        f"会把这个字符串原样发给上游（→401）。用模板渲染成实值。"
                    )

    print(f"mcp_servers: {len(servers)} 台 -> {', '.join(servers) or '(空)'}")
    for w in warnings:
        print(f"WARN:    {w}")
    for b in blockers:
        print(f"BLOCKER: {b}")

    if blockers:
        print(f"\n{len(blockers)} 个阻断问题，不要重启。")
        return 1
    print("\n名字/transport/插值检查通过。")
    return 0


if __name__ == "__main__":
    sys.exit(check(sys.argv[1] if len(sys.argv) > 1 else "config.yaml"))
