#!/usr/bin/env python3
"""Verify a deployed PWA's installability metadata over HTTP.

Usage: verify_pwa.py https://example.com/app/
Checks: head meta/link tags, manifest status+MIME+JSON fields, icon status/type/size,
apple-touch-icon status/type/size. Exit 0 only when all required checks pass.
"""
import json
import re
import struct
import sys
import urllib.parse
import urllib.request

UA = "pwa-verify/1.0"
ok = True


def say(good, msg):
    global ok
    print(("PASS " if good else "FAIL ") + msg)
    if not good:
        ok = False


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=25) as r:
        return r.status, (r.headers.get("Content-Type") or ""), r.read()


def find_tag(html, tag, attrs):
    """Return attrs dict for the first tag matching all required attributes."""
    for m in re.finditer(r"<" + tag + r"\b[^>]*>", html, re.I | re.S):
        text = m.group(0)
        found = {}
        for k, want in attrs.items():
            am = re.search(r"\b" + re.escape(k) + r"\s*=\s*[\"']([^\"']*)[\"']", text, re.I)
            if not am or am.group(1).lower() != want.lower():
                break
            found[k] = am.group(1)
        else:
            # collect href if present
            hm = re.search(r"\bhref\s*=\s*[\"']([^\"']*)[\"']", text, re.I)
            if hm:
                found["href"] = hm.group(1)
            return found
    return None


def png_info(data):
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return None
    w, h = struct.unpack(">II", data[16:24])
    return w, h, data[24], data[25]  # width, height, bit depth, color type


def check_icon(label, url, want_sizes=None):
    try:
        status, ctype, body = fetch(url)
    except Exception as e:
        say(False, f"{label} {url}: {e}")
        return
    say(status == 200, f"{label} HTTP {status}: {url}")
    say(ctype.lower().startswith("image/png"), f"{label} Content-Type {ctype!r}")
    info = png_info(body)
    if not info:
        say(False, f"{label} is not a PNG")
        return
    w, h, depth, color = info
    if want_sizes:
        say((w, h) in want_sizes, f"{label} decoded size {w}x{h}")
    else:
        say(True, f"{label} decoded size {w}x{h} ({len(body)} bytes, colorType={color})")
    if color == 6:
        print(f"WARN {label} has alpha (colorType=6); Apple touch icons are safer opaque")


def main():
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    base = sys.argv[1].rstrip("/") + "/"
    try:
        status, ctype, body = fetch(base)
    except Exception as e:
        print(f"FAIL page {base}: {e}")
        return 1
    say(status == 200, f"page HTTP {status}")
    html = body.decode("utf-8", "replace")

    required_meta = [
        ("apple-mobile-web-app-capable", "yes"),
        ("mobile-web-app-capable", "yes"),
    ]
    for name, value in required_meta:
        say(find_tag(html, "meta", {"name": name, "content": value}) is not None,
            f'meta name="{name}" content="{value}"')
    say(find_tag(html, "meta", {"name": "apple-mobile-web-app-title"}) is not None,
        'meta name="apple-mobile-web-app-title"')
    say(find_tag(html, "meta", {"name": "apple-mobile-web-app-status-bar-style"}) is not None,
        'meta name="apple-mobile-web-app-status-bar-style"')

    manifest_tag = find_tag(html, "link", {"rel": "manifest"})
    say(manifest_tag is not None and "href" in manifest_tag, 'link rel="manifest"')
    if not manifest_tag or "href" not in manifest_tag:
        print("FAIL: no manifest link; cannot continue")
        return 1
    manifest_url = urllib.parse.urljoin(base, manifest_tag["href"])
    try:
        mstatus, mtype, mbody = fetch(manifest_url)
        manifest = json.loads(mbody.decode("utf-8"))
    except Exception as e:
        print(f"FAIL manifest {manifest_url}: {e}")
        return 1
    say(mstatus == 200, f"manifest HTTP {mstatus}: {manifest_url}")
    say(mtype.lower().startswith("application/manifest+json"),
        f"manifest Content-Type {mtype!r}")
    say(manifest.get("display") == "standalone", f"display={manifest.get('display')!r}")
    for field in ("start_url", "scope"):
        val = manifest.get(field, "./")
        resolved = urllib.parse.urljoin(manifest_url, val)
        inside = resolved.startswith(base) and resolved.rstrip("/") == base.rstrip("/")
        say(inside, f"{field}={val!r} resolves to {resolved}")

    icons = manifest.get("icons") or []
    say(len(icons) >= 2, f"manifest has {len(icons)} icons")
    have = {}
    for icon in icons:
        src = icon.get("src")
        sizes = icon.get("sizes", "")
        url = urllib.parse.urljoin(manifest_url, src)
        label = f"icon {sizes}"
        check_icon(label, url, want_sizes={tuple(int(x) for x in sizes.split("x"))} if "x" in sizes else None)
        have[tuple(int(x) for x in sizes.split("x"))] = icon if "x" in sizes else None
    say((192, 192) in have, "192x192 icon present")
    say((512, 512) in have, "512x512 icon present")
    big = have.get((512, 512))
    if big:
        say("maskable" in (big.get("purpose") or ""), "512 icon purpose includes maskable")

    apple_tag = find_tag(html, "link", {"rel": "apple-touch-icon"})
    say(apple_tag is not None and "href" in apple_tag, 'link rel="apple-touch-icon"')
    if apple_tag and "href" in apple_tag:
        apple_url = urllib.parse.urljoin(base, apple_tag["href"])
        check_icon("apple-touch-icon", apple_url, want_sizes={(180, 180)})

    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
