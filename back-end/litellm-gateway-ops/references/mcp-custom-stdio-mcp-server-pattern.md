# 自建 STDIO MCP 服务器模式

将本地文件/技能库暴露为 MCP 工具，注册到 LiteLLM 的通用模式。

## 适用场景

- 有一组本地文档、技能文件或配置文件需要被 LLM agent 通过 MCP 协议访问
- 但相关服务没有现成的 HTTP MCP server（如 mcpSway 技能库）
- 需要 LiteLLM 统一管理对这些本地内容工具的访问权限

## 架构

```
LLM Agent (Hermes) → LiteLLM Gateway → [stdio] → mcpSway-server.py → skills/*/SKILL.md
```

LiteLLM 为 stdio 子进程提供 stdin/stdout 管道，MCP JSON-RPC 协议通过管道通信。

## 标准协议实现

MCP stdio 协议基于 JSON-RPC 2.0，通过 stdin 读请求、stdout 写响应。完整生命周期：

```
Client                                Server
  │                                     │
  ├── initialize (protocolVersion)  →── │
  │                  ←── InitializeResult (protocolVersion, capabilities, serverInfo)
  │                                     │
  ├── initialized (notification)    →── │  (无回复)
  │                                     │
  ├── tools/list                    →── │
  │                  ←── tools[]         │
  ├── tools/call                    →── │
  │                  ←── content[]      │
```

### initialize — 握手（必先执行）

```python
# 输入（Client → Server）
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"litellm","version":"1.0.0"}}}

# 输出（Server → Client）
{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-03-26","capabilities":{"tools":{}},"serverInfo":{"name":"my-server","version":"1.0.0"}}}
```

InitializeResult 必须包含三个字段：
- `protocolVersion`: 与 client 请求的版本对齐
- `capabilities`: 声明服务器能力，至少 `{"tools": {}}`
- `serverInfo`: 服务器名称和版本

### tools/list — 列出工具

```python
# 输入（Agent → LiteLLM → stdio stdin）
{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}

# 输出（stdio stdout → LiteLLM → Agent）
{"jsonrpc":"2.0","id":1,"result":{"tools":[{"name":"waybar-config","description":"...","inputSchema":{"type":"object","properties":{},"required":[]}}]}}
```

每个工具必须包含 `name`、`description`、`inputSchema` 三个字段。

### tools/call — 调用工具

```python
# 输入
{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"waybar-config","arguments":{"list_refs":true}}}

# 输出
{"jsonrpc":"2.0","id":2,"result":{"content":[{"type":"text","text":"..."}]}}
```

`content` 是数组，目前常用 `{"type": "text", "text": "..."}` 格式。

## 附件通道：file / list / grep（技能库必备）

`tools/call` 只回正文的话，references/ 对调用方等于不存在。**不要用 MCP resources 补这个洞** ——
Hermes 客户端不消费（`tools/mcp/connection.py` 对 `resources/list_changed` 直接 ignored），
模型侧只看得见 `inputSchema` 里的参数。把附件做成工具的**可选参数**：

| 参数 | 返回 |
|---|---|
| `{"list": true}` | 附件清单：相对路径 + 字节数 |
| `{"file": "references/x.md"}` | 附件全文；只写 basename 时按后缀唯一匹配 |
| `{"grep": "正则"}` | 附件内容检索：`路径:行号: 内容`，封顶 60 行 |

附件 = 技能目录下除正文文件之外的**全部**文件（references/ scripts/ templates/ 都算）：

```python
files = sorted(
    str(p.relative_to(skill_dir))
    for p in skill_dir.rglob("*")
    if p.is_file() and p != body_file and ".git" not in p.parts
)
```

`inputSchema` 只列前 4 个附件名 + 总数，别全量展开 —— `tools/list` 每轮都进模型上下文，
几十个技能 × 几十个文件名会把提示塞满；完整清单让模型自己 `list` 取。没有附件的技能写
`{"type": "object", "additionalProperties": false}`。

```python
if args.get("list"):
    lines = [f"{f}\t{(skill_dir / f).stat().st_size} B" for f in files]
    return {"content": [{"type": "text", "text": f"附件 {len(files)} 个：\n" + "\n".join(lines)}]}

if args.get("grep"):
    rx = re.compile(args["grep"])                      # re.error → isError 结果，别抛
    hits = [f"{rel}:{i}: {line.strip()[:200]}"
            for rel in files
            for i, line in enumerate(Path(skill_dir, rel).read_text("utf-8").splitlines(), 1)
            if rx.search(line)][:60]
    return {"content": [{"type": "text", "text": "\n".join(hits) or "未命中"}]}

wanted = (args.get("file") or "").strip()
target = (skill_dir / wanted).resolve()
if not (target.is_relative_to(skill_dir) and target.is_file()):
    hits = [f for f in files if f == wanted or f.endswith("/" + wanted)]
    if len(hits) == 1:
        target = (skill_dir / hits[0]).resolve()
```

硬规则：

- `file` 先 `resolve()` 再 `is_relative_to(skill_dir)`，挡住 `../` 与指向目录外的符号链接
- 读到二进制只回字节数（`UnicodeDecodeError`），不要抛异常打断 stdio 循环
- 非法正则回 `isError: true`（规范 2025-11-25 «Tools» 的 Tool Execution Errors），让模型自己改写法重试
- **升级已有服务保留旧参数**：mcpSway 早期用 `ref` / `list_refs`，映射到 `file` / 正文+两段清单，旧调用方不断

## 完整主循环骨架（含初始化握手）

```python
import json, sys

MCP_PROTOCOL_VERSION = "2025-03-26"
SERVER_INFO = {"name": "my-server", "version": "1.0.0"}
CAPABILITIES = {"tools": {}}

def handle_list_tools() -> dict:
    return {"tools": [...]}

def handle_call_tool(name: str, arguments: dict) -> dict:
    return {"content": [{"type": "text", "text": "..."}]}

def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = json.loads(line)
        method = req.get("method", "")
        req_id = req.get("id")

        # MCP 初始化握手
        if method == "initialize":
            params = req.get("params", {})
            client_version = params.get("protocolVersion", MCP_PROTOCOL_VERSION)
            resp = {
                "jsonrpc": "2.0", "id": req_id,
                "result": {
                    "protocolVersion": client_version,
                    "capabilities": CAPABILITIES,
                    "serverInfo": SERVER_INFO,
                },
            }
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
            continue

        # initialized notification — 无需回复
        if method == "notifications/initialized":
            continue

        params = req.get("params", {})

        if method == "tools/list":
            result = handle_list_tools()
        elif method == "tools/call":
            result = handle_call_tool(params.get("name"), params.get("arguments", {}))
        else:
            resp = {
                "jsonrpc": "2.0", "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
            continue

        resp = {"jsonrpc": "2.0", "id": req_id, "result": result}
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()

if __name__ == "__main__":
    main()
```

注意：
- `initialize` 的 `req_id` 来自请求，不能硬编码为 1
- `notifications/initialized` 是 notification（无 id 字段），**不可回复**
- 未知方法应返回标准 JSON-RPC 错误码 `-32601`

## 验证

```bash
# 模拟完整 MCP 协议流
printf '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"test","version":"1.0"}}}\n{"jsonrpc":"2.0","id":2,"method":"notifications/initialized","params":{}}\n{"jsonrpc":"2.0","id":3,"method":"tools/list","params":{}}\n{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"...","arguments":{}}}' | python3 my_server.py
```

## 注册到 LiteLLM

### 1. config.yaml

```yaml
mcp_servers:
  my_local_content:
    transport: stdio
    command: python3
    args: [/path/to/server.py]
    description: My local skills and docs
```

### 2. Docker 卷挂载

如果 LiteLLM 在 Docker 中运行，需要挂载脚本目录：

```yaml
volumes:
  - ./mcps:/mcps   # 使 /mcps/server.py 在容器内可访问
```

### 3. 重启令配置生效

```bash
# 只有当 LiteLLM 不服务于当前 Agent 的模型时才能执行
docker compose restart litellm
```

**如果当前 Agent 正通过此 LiteLLM 获取推理** → 不能重启。做好配置修改后告知用户手动操作的步骤。

**但只改 stdio server 的代码或 skills 内容不用重启。** 子进程按请求拉起，`tools/list` 每次重扫
目录、`tools/call` 每次重读文件，落地即生效——实测拉下新的 `mcp-server.py` 后下一次列举就是
新 `inputSchema`，改 SKILL.md 正文也是下一次调用就变。需要重启的只有 `mcp_servers:` 配置本身。
所以「改了服务端代码」不是重启容器的理由，先拉代码 + 走原生端点验证。

## 通过 LiteLLM 验证部署

注册到 LiteLLM 并重启后，通过以下命令验证 STDIO 服务器是否正常工作。

### 准备工作

需要一个有效的 LiteLLM API key（虚拟 key，非 master key）：

```bash
# 生成临时 key
KEY_DATA=$(curl -s -X POST "http://litellm:4000/key/generate" \
  -H "x-litellm-api-key: Bearer $MASTER_KEY" \
  -H "Content-Type: application/json" -d "{}")
KEY=$(echo "$KEY_DATA" | python3 -c "import sys,json;print(json.load(sys.stdin)['key'])")
```

### 验证 MCP 服务器已注册

```bash
curl -s "http://litellm:4000/v1/mcp/server" \
  -H "x-litellm-api-key: Bearer $KEY" | python3 -m json.tool
```

确认新服务器出现在列表中。

### 验证工具列表（原生 MCP 端点）

原生 MCP 端点使用 Streamable HTTP 协议，需要指明 Accept header：

```bash
curl -s -X POST "http://litellm:4000/{server_name}/mcp" \
  -H "x-litellm-api-key: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
```

响应为 SSE 格式：

```
event: message
data: {"jsonrpc":"2.0","id":1,"result":{"tools":[{"name":"mcpSway-waybar-config",...}]}}
```

**注意**：LiteLLM 会自动为工具名添加 `{server_name}-` 前缀。

### 验证工具调用

```bash
curl -s -X POST "http://litellm:4000/{server_name}/mcp" \
  -H "x-litellm-api-key: Bearer $KEY" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"{server_name}-{tool_name}","arguments":{}}}'
```

### REST API 的局限性

| 端点 | STDIO 支持 | 说明 |
|------|-----------|------|
| `GET /v1/mcp/server` | 完全支持 | 列出服务器 |
| `GET /mcp-rest/tools/list?server_id=xxx` | 完全支持 | 列出工具 |
| `POST /mcp-rest/tools/call` | 可能报 `Tool config not found` | 对 STDIO 不保证可用 |
| `POST /{server_name}/mcp` | 完全支持 | **推荐**使用此端点 |

对于 STDIO 类型的 MCP 服务器，始终优先使用原生 MCP 端点 `POST /{server_name}/mcp`。

### 无 key 验证

配置了 `allow_all_keys: true` 时，任何有效的 LiteLLM 虚拟 key 均可访问，无需额外的 `object_permission`。完全不传 key 会返回 `MCP request failed`。

## 部署到远程主机

这些技能库服务本身就是 git 仓库（`hermes-chores.mcp` / `mcpSway` / `code.mcp`）：改完
commit + push，宿主机上 `cd ~/workspace/liteLLM.docker/mcps/<repo> && git fetch &&
 git merge --ff-only origin/main` 即可。**父仓库与子模块要分别拉** —— superproject 的
fast-forward 不会移动子模块工作树（对 `skills/` 是好事，符合「只更新 server 代码」的预期）。

一次性脚本、没有仓库时再走下面的传输方式：

1. **优先用 `scp`** — 避免 heredoc 引号转义问题
   ```bash
   scp ./server.py user@host:~/project/mcps/server.py
   ```

2. **用 base64 管道传输 Python 脚本**（如无 scp）：
   ```bash
   base64 -w0 server.py | ssh host "cat > server.py && base64 -d > server.py"
   ```

3. **避免 heredoc 嵌套** — `<< 'EOF'` 内嵌 Python 代码含未转义的 `$`、反斜杠、引号时极易出错
