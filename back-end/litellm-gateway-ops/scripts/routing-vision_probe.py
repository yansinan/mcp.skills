#!/usr/bin/env python3
"""Vision-capability probe: prove whether an image actually reaches each model.

Builds two synthetic two-tone PNGs that are mirror images of each other —
(left blue | right red) and (left red | right blue) — and sends both to every
target. One round alone proves nothing: a model that guesses, or that answers
the default expectation of the first palette, passes it. Two opposite rounds do
not survive guessing, so the printed verdict is trustworthy.

    SEES        both rounds name the halves correctly        -> image arrives
    UNSTABLE    one round right, one wrong                    -> guessing/detail loss
    BLIND       neither round right                           -> image was dropped
    ERROR       request failed (auth/quota/transport)          -> fix that first

Run this BEFORE changing any gateway config: it separates "model cannot" from
"gateway dropped it" in one shot.

Usage:
    python3 vision_probe.py '[
      {"label": "official",  "base_url": "https://api.deepseek.com/v1",
       "key": "$ENV:DEEPSEEK_API_KEY", "model": "deepseek-flash"},
      {"label": "gateway",   "base_url": "http://127.0.0.1:4000",
       "key": "$ENV:LITELLM_MASTER_KEY", "model": "deepseek-v4-flash"},
      {"label": "gateway-generic", "base_url": "http://127.0.0.1:4000",
       "key": "$ENV:LITELLM_MASTER_KEY", "model": "openai/deepseek-flash"}
    ]'

`$ENV:NAME` is resolved from the environment so credentials never appear in
argv or shell history.
"""

from __future__ import annotations

import base64
import json
import os
import struct
import sys
import time
import urllib.request
import zlib

W, H = 640, 480
BLUE = (30, 80, 220)
RED = (230, 40, 40)
# (left, right, expected answer tokens) — the second round is the first mirrored.
ROUNDS = (
    (BLUE, RED, ('蓝', '红')),
    (RED, BLUE, ('红', '蓝')),
)
QUESTION = (
    "这张图片被左右分成两半，颜色不同。请回答：左半边是什么颜色，右半边是什么颜色？"
    "格式：左=X 右=Y"
)
MAX_TOKENS = 800  # reasoning models spend a small budget thinking and return empty content


def build_png(left: tuple[int, int, int], right: tuple[int, int, int]) -> bytes:
    """Solid two-tone RGB PNG, no third-party imaging library."""
    rgb = bytearray()
    for _y in range(H):
        rgb.append(0)  # filter byte
        for x in range(W):
            rgb += bytes(left if x < W // 2 else right)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack('>I', len(data)) + tag + data
                + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff))

    return (b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', struct.pack('>IIBBBBB', W, H, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(bytes(rgb)))
            + chunk(b'IEND', b''))


def resolve_key(value: str) -> str:
    """`$ENV:NAME` -> os.environ['NAME']; anything else is used verbatim."""
    if value.startswith('$ENV:'):
        return os.environ.get(value[len('$ENV:'):], '')
    return value


def ask(base_url: str, key: str, model: str, data_url: str) -> tuple[str, str]:
    """One round. Returns (answer, error); answer is '' on failure."""
    body = {
        "model": model,
        "temperature": 0,
        "max_tokens": MAX_TOKENS,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": QUESTION},
            {"type": "image_url", "image_url": {"url": data_url}},
        ]}],
    }
    req = urllib.request.Request(
        base_url.rstrip('/') + '/chat/completions',
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + key},
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            payload = json.loads(resp.read())
        message = payload['choices'][0]['message']
        answer = (message.get('content') or '').strip()
        if not answer and message.get('reasoning_content'):
            answer = (message.get('reasoning_content') or '').strip()
        return answer, ''
    except Exception as exc:  # noqa: BLE001 - probe reports every failure verbatim
        detail = ''
        try:
            detail = exc.read().decode()[:300]  # type: ignore[attr-defined]
        except Exception:
            pass
        return '', f"{type(exc).__name__}: {exc} {detail}".strip()


def judge(answer: str, expected: tuple[str, str]) -> bool:
    """Did the answer name the halves correctly?

    Tolerant on form, strict on content: models answer "左=蓝 右=红", "左半边是蓝色，
    右半边是红色" or just "蓝色" depending on the day. A terse single colour counts when it
    matches the expected left colour and is not the right one, so a correct answer is never
    scored as blind.
    """
    left, right = expected
    left_at, right_at = answer.find('左'), answer.find('右')
    if left_at < 0 and right_at < 0:
        return left in answer and right not in answer
    if left_at < 0:
        return left in answer
    if right_at < 0 or right_at < left_at:
        return left in answer[left_at:]
    return left in answer[left_at:right_at] and right in answer[right_at:]


def probe(label: str, base_url: str, key: str, model: str) -> None:
    results: list[bool] = []
    for i, (left, right, expected) in enumerate(ROUNDS, start=1):
        data_url = 'data:image/png;base64,' + base64.b64encode(build_png(left, right)).decode()
        started = time.time()
        answer, error = ask(base_url, key, model, data_url)
        elapsed = time.time() - started
        if error:
            print(f"[{label} round{i}] FAIL {elapsed:.1f}s {error}")
            print(f"[{label}] VERDICT ERROR — fix auth/quota/transport before judging vision")
            return
        ok = judge(answer, expected)
        results.append(ok)
        want = f"左={expected[0]} 右={expected[1]}"
        print(f"[{label} round{i}] {elapsed:.1f}s expect[{want}] got={answer!r} -> {'ok' if ok else 'WRONG'}")

    if all(results):
        verdict = 'SEES'
    elif any(results):
        verdict = 'UNSTABLE (correct on one palette only — guessing or detail loss)'
    else:
        verdict = 'BLIND (image never arrived, or the model ignores it)'
    print(f"[{label}] VERDICT {verdict}")


def main(argv: list[str]) -> int:
    raw = argv[1] if len(argv) > 1 else '[]'
    targets = json.loads(raw)
    if not targets:
        print(__doc__)
        return 2
    print(f"probe images {W}x{H}, two mirrored rounds per target")
    for target in targets:
        probe(target["label"], target["base_url"],
              resolve_key(target.get("key", "")), target["model"])
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv))
