# Caller-side model id resolution

A gateway group answers only to the exact id it is configured with. Callers decorate ids for their
own routing (`<provider>/<model>`, `@custom:<slug>:<model>`), and whether that decoration is
stripped before the request leaves the caller decides whether the group works at all.

## The three id shapes

| Shape the caller sends | Who must resolve it | What the gateway sees |
|---|---|---|
| `cheep` | nothing to do | `cheep` — the real group |
| `litellm/cheep` | caller strips the prefix | `litellm/cheep` — no such group, HTTP 400 |
| `@custom:litellm:cheep` | caller splits provider + model | the bare model id |

A 400 reading `You passed in model=<prefix>/<id>. There are no healthy deployments for this model`
means the group was never looked up — not that it is unhealthy. Probe the bare id to confirm.

## Hermes resolution ladder

`hermes_cli/model_switch.py::_resolve_named_custom_model_id` maps a `<prefix>/<model>` selection
to its configured id only when ALL of three hold: the target provider is a NAMED custom provider
(`custom:<name>`), the prefix names that same entry, and the id is declared under that entry's
`models:` mapping. Miss any one and the decorated id is returned unchanged, so the prefix reaches
the gateway verbatim and the caller's own fallback chain takes over. **A bare `custom` target
disables stripping outright** — a correct config still leaks. See "The three-part strip gate"
below for the full condition and the leak matrix.

Declare the model, then verify through the resolver rather than by reading the config:

```python
from hermes_cli.config import load_config_readonly, get_compatible_custom_providers
from hermes_cli.model_switch import _resolve_named_custom_model_id
from hermes_cli.models_validate import validate_requested_model
from hermes_cli.runtime_provider import resolve_runtime_provider

cps = get_compatible_custom_providers(load_config_readonly())
print(_resolve_named_custom_model_id("litellm/cheep", "custom:litellm", cps))   # want 'cheep'
print(_resolve_named_custom_model_id("litellm/cheep", "custom", cps))           # 'litellm/cheep' — unchanged

print(validate_requested_model("cheep", "custom:litellm", api_key=KEY, base_url=BASE))
# recognized: False + "Similar models: `cheep`"  -> id is decorated or misspelled

rt = resolve_runtime_provider(requested="custom:litellm", target_model="cheep")
# rt['model'] is what the outgoing request will actually carry
```

Then send one real request built from `rt` and read the answer. Run with the Hermes venv
interpreter (`/home/dr/.hermes/hermes-agent/venv/bin/python3`); the system `python3` often has no
PyYAML and dies on import. The venv interpreter alone is not enough either — `hermes_yaml` and
`hermes_cli` live in the source tree, so add it to `PYTHONPATH`:

```bash
cd /home/dr/.hermes/hermes-agent && PYTHONPATH=/home/dr/.hermes/hermes-agent \
    /home/dr/.hermes/hermes-agent/venv/bin/python3 your_probe.py
```

## Where the evidence lives

| Surface | Log | What it shows |
|---|---|---|
| Hermes gateway (messaging platforms, cron) | `journalctl --user -u hermes-gateway.service` | gateway-originated turns only |
| Hermes WebUI agent | `~/.hermes/logs/agent.log`, `~/.hermes/logs/errors.log` | the `model=` actually sent, 400 bodies, `Fallback activated: X → Y` |
| Hermes WebUI server | `~/.hermes/webui.log` | HTTP access log, picker/catalog warnings |

Grep the model id in all three before concluding a request was never sent: a WebUI session runs in
its own process, so the gateway journal stays silent while the agent log holds the misroute.

## The three-part strip gate

`_resolve_named_custom_model_id` returns the bare id only when ALL of these hold. Any one
failing means the decorated id leaves the caller verbatim:

1. `target_provider` starts with `custom:` — a bare `custom` target disables stripping entirely.
2. The prefix names the SAME entry as the target provider.
3. The candidate id is declared under that entry's `models:` mapping.

Condition 1 is the one that bites in practice: the config can be perfectly correct — model
declared, prefix matching — and the id still leaks, because the caller reached the resolver with
a bare `custom` target instead of `custom:<name>`.

## Leak matrix

Verified by running the real `switch_model()` against a live config. `M` is the bare group id,
`P/M` the decorated form:

| Caller's current provider | Input | Resolved model id | Reaches gateway as |
|---|---|---|---|
| `custom:litellm` | `M` | `M` | `M` — works |
| `custom:litellm` | `P/M` | `M` | `M` — works |
| `custom` (bare) | `M` | `M` | `M` — works |
| `custom` (bare) | `P/M` | `P/M` | `P/M` — **400, no such group** |
| `custom` (bare) | `P/M` + `--provider custom:litellm` | `M` | `M` — works |
| `custom` (bare) | `M` + `--provider custom:litellm` | `M` | `M` — works |

So the bare id and an explicit `--provider` are both immune to the leak; the decorated id is
only safe while the target provider stays named. Reproduce with
`scripts/caller_switch_probe.py` rather than trusting this table for your own config.

## Where the bare `custom` state comes from

A bare-`custom` target is not something the user typed — it is restored state. In Hermes the
session row carries the provider in TWO places that can disagree:

- `sessions.model_config.provider` — the top-level key.
- `sessions.model_config.gateway_runtime.provider` — the canonical nested route.

Read-only:

```bash
python3 -c "
import sqlite3, json
c = sqlite3.connect('file:/home/dr/.hermes/state.db?mode=ro', uri=True)
c.row_factory = sqlite3.Row
for r in c.execute(\"select id, model, billing_provider, model_config from sessions \
                    where id like 'local-%' order by last_activity_at desc limit 5\"):
    mc = json.loads(r['model_config'] or '{}')
    print(r['id'][:26], '| model=', r['model'], '| top.provider=', mc.get('provider'),
          '| gw_runtime.provider=', (mc.get('gateway_runtime') or {}).get('provider'))
"
```

When the two disagree, the restored provider and its base_url come from the stale one, and a
subsequent decorated id leaks. A session whose `top.provider` is `custom:<other>` while
`gw_runtime.provider` is `custom:<this>` is the fingerprint.

The CLI also *heals* a bare `custom` on resume (`_heal_bare_custom_provider`), but only when the
stored endpoint matches a configured entry — a stale endpoint heals to nothing and the bare
`custom` survives.

**A bare `custom` with no explicit base_url does not fail — it falls back to
`https://openrouter.ai/api/v1`.** A restored bare-`custom` route that lost its endpoint is
therefore not a loud error but a silent misroute to a different vendor, carrying the caller's
gateway key. Verified: `resolve_runtime_provider(requested="custom", target_model=M)` with no
`explicit_base_url` returns `source='explicit'`, `provider='custom'`,
`base_url='https://openrouter.ai/api/v1'`, `model=None`. Always pass the endpoint or the named
`custom:<slug>` when resolving a bare custom, and read `rt['base_url']` back — never assume a
custom provider implies a custom endpoint.

## Aux slots inherit the main model's id

An aux call that times out is retried on the MAIN agent model. A main model whose id is
decorated therefore surfaces as an aux failure, and the aux provider looks guilty when it is
not. In the logs this reads as `Auxiliary <slot>: request ... timed out ... trying fallback`
immediately followed by the main model's 400. Check the main model's `model=` first.

## Catalog endpoints

`/api/models` is a cached catalog and can list fewer ids than the gateway actually serves;
`/api/models/live?provider=custom:<slug>` probes the upstream and is the honest inventory. A model
present in live but missing from the picker means the picker's own admission rules are involved,
not the gateway — check that provider's `models:` shape and any `discover_models` opt-out first.
