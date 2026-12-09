# LiteLLM adapter quirks (content-part and tool-type loss)

Only needed when the suspect is a LiteLLM proxy. Distilled from reading the adapter
source inside a running container rather than from docs.

## Two things a provider adapter can silently drop

Same mechanism, two payload members. Both run on every request and both discard data
before the upstream call, with only a WARNING line to show for it:

| Dropped | Symptom | Log line |
|---|---|---|
| `messages[].content` list parts (images) | "I cannot see any image" | (silent — no log) |
| `tools[]` entries whose `type` is not `function` | model answers "I cannot browse" instead of searching | `dropping unsupported tool type(s) ['deepseek_web_search']` |

The tool-type case matters for every *server-side* search tool (DeepSeek's
`deepseek_web_search` / `deepseek_read_url`, `{"type": "web_search"}`, Anthropic's
`web_search_20250305`): the provider would execute them itself, but the adapter strips them
first, so the request arrives with no search capability and no error. Grep the container log
for `dropping unsupported` before concluding the model lacks the feature.

Both have the same escape hatch: the `openai/` prefix routes through the plain
OpenAI-compatible transformer, which forwards `content` arrays and non-function `tools`
untouched.

## Where the decision is made

`litellm/llms/<provider>/chat/transformation.py` → `class <Provider>ChatConfig` →
`_transform_messages()`. This runs on every request and can rewrite `messages`
independently of whether the model is registered as vision-capable.

The pathological shape (seen in LiteLLM ≤ 1.89.x):

```python
def _transform_messages(self, messages, model, is_async=False):
    """DeepSeek does not support content in list format."""
    messages = handle_messages_with_content_list_to_str_conversion(messages)
```

Unconditional. Every `{"type": "image_url", ...}` part is flattened into a plain string,
so the upstream API receives text only and answers "I cannot see any image".

The fixed shape gates it on capability and forwards the list as-is when the model can see:

```python
forward_images = any(isinstance(m.get("content"), list) for m in messages) \
                 and supports_vision(model=model, custom_llm_provider="deepseek")
```

If the installed adapter has no such gate, no amount of config on the client side helps.

## Inspecting the live version

```bash
# rolling tags lag the main branch — check the running build, not the tag name
docker exec <container> python -c "import importlib.metadata as md; print(md.version('litellm'))"

# does its registry think the model sees images?
docker exec <container> python -c "
from litellm.utils import supports_vision
print(supports_vision(model='deepseek-flash', custom_llm_provider='deepseek'))"

# the actual transformer
docker exec <container> python -c "
import inspect
from litellm.llms.deepseek.chat.transformation import DeepSeekChatConfig
src = inspect.getsource(DeepSeekChatConfig)
print(src[src.find('_transform_messages'):][:2000])"
```

`supports_vision(...) == True` while images still vanish is the normal failure: the
registry and the transformer are separate code paths.

## Proxy-level view

`GET /model/info` (Authorization: Bearer <master key>) lists each deployment with its
`litellm_params.model` and `model_info.supports_vision`. Useful for confirming which
upstream string a model group actually resolves to (`deepseek-v4-flash` →
`deepseek/deepseek-flash` → `https://api.deepseek.com/v1`), and for spotting a group that
silently points at a different vendor than its name suggests.

## The generic-adapter escape hatch

Prefixing the upstream model with `openai/` routes the deployment through LiteLLM's plain
OpenAI-compatible transformer, which forwards `content` arrays untouched:

```yaml
- model_name: deepseek-vl
  litellm_params:
    model: openai/deepseek-flash
    api_base: os.environ/DEEPSEEK_API_BASE
    api_key: os.environ/DEEPSEEK_API_KEY
```

Trade-off: the generic path does not apply provider-specific parameter mapping. For
DeepSeek that means the `thinking` / `reasoning_effort` shaping done by
`DeepSeekChatConfig.map_openai_params` is skipped — so use the generic alias for the
modality that is broken (e.g. vision) and leave the text group on the native adapter.

Prove the escape hatch inside the container before editing config: call
`litellm.completion(model='openai/<model>', ...)` and `model='<provider>/<model>'` with the
same messages and compare. Both results come from the same process and credentials, so a
difference is attributable to the adapter alone.

## Restart discipline

Editing `config.yaml` and recreating the container restarts the gateway for every consumer
you share it with (agent gateways, memory services, MCP routing). If your own session is
routed through it, you will kill your own stream mid-answer. Make the edit, verify statically,
and hand the recreate command to the user with an explicit downtime estimate.
