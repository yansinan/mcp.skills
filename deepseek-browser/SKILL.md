---
name: deepseek-browser
description: "Search the live web through DeepSeek with cited sources."
version: 1.0.0
author: Hermes Agent
license: MIT
metadata:
  hermes:
    tags: [search, deepseek, browser, cdp, smart-search]
    related_skills: [cdp_browser]
---

# DeepSeek Browser Smart Search

## Overview

Drives DeepSeek's web chat (chat.deepseek.com) via CDP browser to use its **Smart Search** capability — searches the web, reads multiple sources, and synthesizes structured answers with **cited source links** (the most valuable output).

## When to Use

- Need **up-to-date info** requiring web search (beyond model knowledge cutoff)
- Need **source links/citations** to verify facts
- Question is complex enough to warrant cross-source synthesis
- `web_search` alone returns shallow/conflicting results

**Don't use for:** simple factual queries (use `web_search` directly), bulk/concurrent requests, sub-second response needs.

## Timing Reference

Measured from experiment (new conversation, Smart Search already enabled by default):

| Time | Event |
|------|-------|
| t=0 | Send message |
| t=2s | URL switches to new conversation ID, title auto-generated |
| **t=4s** | **Response content starts streaming in** |
| t=6s | Full response with all citations present |

**Typical completion: ~6 seconds.** Treat earlier output as streaming, not final; poll every 2s up to 30s before declaring failure.

## Canonical workflow

1. Open `https://chat.deepseek.com/` and wait for the message textarea.
2. Send the question with the native input-value setter plus `input`/`change` events; direct `.value` assignment does not update React state.
3. Run the companion extractor from this skill directory:
   ```bash
   python3 scripts/extract_deepseek.py --pretty
   # or target a known conversation:
   python3 scripts/extract_deepseek.py --url https://chat.deepseek.com/a/chat/s/<uuid>
   ```
4. Verify `conversation_url` changed, `answer_text` is non-empty, and `source_links` excludes `deepseek.com`. Use `web_extract` on source links when full-page verification is needed.

Output fields: `title`, `answer_text`, `source_links`, `web_pages_read`, `conversation_url`.

## Manual fallback

Only when the extractor is unavailable: poll every 2 seconds up to 30 seconds until `.ds-markdown` appears, then extract its text and external `a[href^="http"]` links. Keep the native-setter send pattern; never assign `.value` directly.

## What Smart Search Returns

- **Reading summary**: "Read N web pages" at the top of the assistant message
- **Structured answer**: Markdown with headings, lists, tables, code blocks
- **Inline citations**: Numbered references like `[-1]`, `[-5]` in the text
- **Source links**: GitHub repos, PyPI pages, ArXiv papers, blog posts, news articles
- **Disclaimer**: "AI-generated, for reference only"

**Smart Search is enabled by default** — no toggle needed.

## Real Example Output

For question "开源语音 AI 项目有哪些比较流行？请搜索后列出 3-5 个，给出网址":
- 11 source links extracted (GitHub repos, PyPI, ArXiv, tech news)
- 5 projects: ESPnet, PaddleSpeech, Pipecat, Sherpa-ONNX, AURA
- Each with GitHub URL, description, and key features

## Common Pitfalls

| 症状 | 根因 | 解法 |
|---|---|---|
| 发送按钮一直是 disabled | `ta.value = '...'` 不触发 React state | 用 `Object.getOwnPropertyDescriptor(...).set.call(ta, value)` + dispatch `input`/`change` |
| 消息追加到旧会话 / URL 没变 | "New chat" 会跳到上一个活跃会话 | 先 navigate 到 `chat.deepseek.com/` 全新页面再发 |
| 读到上一轮的回答 | SPA 导航后旧 DOM 仍在 | 确认 `window.location.href` 的会话 ID 是新的 |
| 打字没反应 | 首次导航要 5-10s | 等 `document.querySelector('textarea')` 存在再操作 |

## Verification Checklist

- [ ] Page loaded: textarea exists with "Message DeepSeek" placeholder
- [ ] Question typed using nativeInputValueSetter pattern
- [ ] Send button enabled (no `disabled` class)
- [ ] URL changed to `/a/chat/s/<new-uuid>`
- [ ] `.ds-markdown` elements contain the answer
- [ ] Source links extracted via `scripts/extract_deepseek.py`

> mcpChores 调用：`{"list": true}` 列全部附件（references/ scripts/ templates/），`{"file": "references/x.md"}` 读附件（可只写文件名），留空返回本正文。
