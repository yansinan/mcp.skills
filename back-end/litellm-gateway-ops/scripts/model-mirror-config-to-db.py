#!/usr/bin/env python3
"""把 LiteLLM config.yaml 的 model_list 镜像到 DB（幂等）。

用途：让模型改动走 /model/new + /model/delete 热加载，不再重启容器。

用法（在 LiteLLM 宿主机执行，需能访问 127.0.0.1:4000）：
  python3 model-mirror-config-to-db.py \\
      --config /home/dr/workspace/liteLLM.docker/config.yaml \\
      --env-file /home/dr/workspace/liteLLM.docker/.env \\
      --base-url http://127.0.0.1:4000

规则：
- (model_name, litellm_params.model) 已在 DB 中存在则跳过，避免同名重复 deployment。
- 其余条目原样创建；os.environ/VAR 会从 env-file 解析成实值（DB 存密文）。
- 创建前后都打印结果；任何失败以非零退出。

注意：config 与 DB 同名组会同时生效，形成负载均衡池；这是过渡态，
      平稳后把 config.yaml 的 model_list 注释掉并重启一次即可。
"""
import argparse
import io
import json
import os
import sys
import urllib.error
import urllib.request

import yaml


def load_env(path):
    env = {}
    for line in io.open(path, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--env-file", required=True)
    ap.add_argument("--base-url", default="http://127.0.0.1:4000")
    args = ap.parse_args()

    env = load_env(args.env_file)
    key = env.get("LITELLM_MASTER_KEY")
    if not key:
        print("missing LITELLM_MASTER_KEY", file=sys.stderr)
        return 2
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}

    def get(path):
        req = urllib.request.Request(args.base_url + path, headers=headers)
        with urllib.request.urlopen(req, timeout=90) as r:
            return json.loads(r.read().decode())

    def post(path, body):
        req = urllib.request.Request(
            args.base_url + path,
            data=json.dumps(body).encode(),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()[:500]

    def resolve(value):
        if isinstance(value, str) and value.startswith("os.environ/"):
            name = value[len("os.environ/"):]
            if name not in env:
                raise RuntimeError("missing env " + name)
            return env[name]
        return value

    info = get("/model/info")
    rows = info.get("data", [])
    db_pairs = {
        (m.get("model_name"), (m.get("litellm_params") or {}).get("model"))
        for m in rows
        if (m.get("model_info") or {}).get("db_model")
    }

    cfg = yaml.safe_load(io.open(args.config, encoding="utf-8"))
    created, skipped, failed = [], [], []
    for m in cfg.get("model_list", []):
        name = m.get("model_name")
        lp0 = m.get("litellm_params") or {}
        model = lp0.get("model")
        if (name, model) in db_pairs:
            skipped.append((name, model))
            continue
        body = {"model_name": name, "litellm_params": {k: resolve(v) for k, v in lp0.items()}}
        if m.get("model_info"):
            body["model_info"] = m["model_info"]
        status, data = post("/model/new", body)
        label = "%s <- %s" % (name, model)
        if status == 200:
            created.append(label)
            db_pairs.add((name, model))
        else:
            failed.append((label, status, str(data)[:180]))

    print("CREATED", len(created))
    for x in created:
        print("  +", x)
    print("SKIPPED", len(skipped))
    for x in skipped:
        print("  =", x)
    print("FAILED", len(failed))
    for x in failed:
        print("  !", x)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
