#!/usr/bin/env python3
"""Resolve a model id through the CALLER's own resolver, across input forms and current states.

Answers one question: which spellings of a model id survive as the bare group id, and which
leak a `<provider>/` prefix to the gateway (which then answers 400 "no healthy deployments for
this model", because no such group exists).

The resolver under test is the real one the runtime calls, so a leak found here is a leak on the
wire — not a guess read off a config file.

Usage:
    /home/dr/.hermes/hermes-agent/venv/bin/python3 caller_switch_probe.py \\
        --provider litellm --model cheep
    ... --provider litellm --model cheep --prefix headroom   # prefix names a DIFFERENT entry

Read-only: it calls switch_model() and prints what WOULD be sent. It never writes config.
Note: switch_model() runs live endpoint validation, so it issues read-only probes to the
gateway (/models and /chat/completions).
"""
from __future__ import annotations

import argparse
import os
import sys


def _ensure_importable() -> None:
    """Put the Hermes source tree on sys.path.

    `hermes_yaml` and `hermes_cli` live in the source checkout, NOT in the venv, so the venv
    interpreter alone raises ModuleNotFoundError on import.
    """
    try:
        import hermes_yaml  # noqa: F401
        return
    except ModuleNotFoundError:
        pass
    root = os.environ.get("HERMES_AGENT_ROOT") or os.path.expanduser("~/.hermes/hermes-agent")
    if os.path.isfile(os.path.join(root, "hermes_yaml.py")):
        sys.path.insert(0, root)
        return
    raise SystemExit(
        "Hermes source tree not found. Set HERMES_AGENT_ROOT to the checkout containing "
        f"hermes_yaml.py (looked in {root})."
    )


_ensure_importable()

from hermes_cli.config import get_compatible_custom_providers, load_config_readonly  # noqa: E402
from hermes_cli.model_switch import switch_model  # noqa: E402


def _entries(cps: list) -> dict:
    """Named custom-provider entries keyed by their config name."""
    out = {}
    for e in cps:
        if isinstance(e, dict) and str(e.get("name") or "").strip():
            out[str(e["name"]).strip()] = e
    return out


def _owner_of_url(entries: dict, url: str) -> str:
    """Which named entry owns this base_url (or '?' when none does)."""
    target = (url or "").rstrip("/").lower()
    for name, e in entries.items():
        if str(e.get("base_url") or "").rstrip("/").lower() == target:
            return name
    return "?"


def _run(label: str, raw: str, cur_provider: str, cur_model: str, cur_url: str,
         key: str, cps: list, user_providers: dict, explicit: str = "") -> dict:
    try:
        res = switch_model(
            raw, cur_provider, cur_model,
            current_base_url=cur_url, current_api_key=key,
            user_providers=user_providers, custom_providers=cps,
            explicit_provider=explicit,
        )
        return {
            "label": label, "input": raw, "explicit": explicit or "-",
            "new_model": res.new_model, "target_provider": res.target_provider,
            "provider_label": res.provider_label, "base_url": res.base_url,
            "success": res.success, "error": res.error_message,
        }
    except Exception as exc:  # noqa: BLE001 - a probe must report, not abort the run
        return {"label": label, "input": raw, "explicit": explicit or "-",
                "new_model": "<exception>", "target_provider": "<exception>",
                "provider_label": "", "base_url": "", "success": False,
                "error": f"{type(exc).__name__}: {exc}"}


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--provider", required=True,
                    help="name of the custom provider that declares the model, e.g. litellm")
    ap.add_argument("--model", required=True, help="bare group id, e.g. cheep")
    ap.add_argument("--prefix", default="",
                    help="prefix to test (default: the provider name itself)")
    ap.add_argument("--key", default="", help="api key (default: the provider entry's own)")
    args = ap.parse_args()

    cfg = load_config_readonly()
    cps = get_compatible_custom_providers(cfg)
    user_providers = cfg.get("providers") or {}
    entries = _entries(cps)
    if args.provider not in entries:
        raise SystemExit(f"custom provider {args.provider!r} not in config. Known: {sorted(entries)}")
    entry = entries[args.provider]
    bare = args.model
    prefix = args.prefix or args.provider
    key = args.key or str(entry.get("api_key") or "")
    base_url = str(entry.get("base_url") or "")

    print(f"== target provider custom:{args.provider}  model={bare!r}  prefix={prefix!r}")
    print(f"   declared models: {sorted(entry.get('models') or {}) if isinstance(entry.get('models'), dict) else entry.get('models')}")
    print(f"   entry base_url : {base_url}")
    print()

    variants = [
        ("named provider, bare id", bare, f"custom:{args.provider}", base_url, ""),
        ("named provider, prefixed id", f"{prefix}/{bare}", f"custom:{args.provider}", base_url, ""),
        ("bare custom, bare id", bare, "custom", base_url, ""),
        ("bare custom, prefixed id", f"{prefix}/{bare}", "custom", base_url, ""),
        ("bare custom, prefixed id + --provider", f"{prefix}/{bare}", "custom", base_url,
         f"custom:{args.provider}"),
        ("bare custom, bare id + --provider", bare, "custom", base_url,
         f"custom:{args.provider}"),
    ]

    results = []
    for label, raw, cur_prov, cur_url, explicit in variants:
        r = _run(label, raw, cur_prov, bare, cur_url, key, cps, user_providers, explicit)
        results.append(r)

    hdr = f"{'variant':38} {'input':22} {'-> model id':22} {'target provider':18} verdict"
    print(hdr)
    print("-" * len(hdr))
    leaks = 0
    for r in results:
        if not r["success"]:
            verdict = f"ERROR {r['error'][:60]}"
        elif r["new_model"] == bare:
            verdict = "ok (bare id reaches the gateway)"
        else:
            verdict = f"LEAKS PREFIX -> gateway sees {r['new_model']!r}"
            leaks += 1
        print(f"{r['label']:38} {r['input']:22} {r['new_model']:22} "
              f"{r['target_provider']:18} {verdict}")
        print(f"{'':38} {'':22} {'':22} {'':18} url={r['base_url']} "
              f"(owned by {_owner_of_url(entries, r['base_url'])})")

    print()
    print(f"{leaks} variant(s) leak a prefix. A leaked prefix reaches the gateway as "
          f"'<prefix>/{bare}', which has no model group -> HTTP 400.")
    print("Fix the CALLER's state, not the gateway: use the bare id, pass --provider, or make "
          "the caller's target provider the NAMED custom provider (custom:<name>).")
    return 1 if leaks else 0


if __name__ == "__main__":
    sys.exit(main())
