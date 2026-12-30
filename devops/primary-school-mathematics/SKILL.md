---
name: primary-school-mathematics
description: PrimarySchoolMathematics 的开发、测试、构建与双机静态发布（x1tablet 唯一源码，dewfor+fa 静态，无容器）
version: 1.0.0
author: Hermes Agent
license: MIT
tags: [primary-school-mathematics, vite, pwa, static-deploy, nginx, deploy, x1tablet, dewfor, fa]
metadata:
  hermes:
    tags: [primary-school-mathematics, vite, pwa, static-deploy, nginx, deploy, x1tablet, dewfor, fa]
    related_skills: [pwa-installable, mcp-skills-publish, nginx-subdomain-proxy]
---

# PrimarySchoolMathematics 开发与发布

## 当前架构（2026-12-30 收口）

- **唯一源码**：x1tablet `~/workspace/PrimarySchoolMathematics`（Vue 3 + Vite 3 + Pinia + Element Plus）。
- **dewfor 与 fa 不放源码**，只放静态发布目录：
  - dewfor：`/home/dr/workspace/amberHomework/math`
  - fa：`/home/dr/workspace/amberHomework/math`
- **生产入口**：`https://wx.z-core.cn/math/`（dewfor nginx `/math/` 静态服务）。
- **不再使用容器**：PSM 的 `primarySchoolMathematics`（dewfor）、`psm-web`（x1tablet）已删除；`docker-compose.yml`、`dockers/` 子模块已从仓库移除。宿主机直接测试/构建/发布。
- **不要**在 dewfor 上跑 Vite build（约 905MB 内存会 OOM），也不要在那里安装浏览器；用 x1tablet 的 Chrome 测试。

## 工作流

### 开发

```bash
cd ~/workspace/PrimarySchoolMathematics
node node_modules/vite/bin/vite.js --host 0.0.0.0   # 端口固定 8080；有 npm/yarn 时也可 npm run dev
```

- 改 UI 后必须真机/真浏览器实测：x1tablet Chrome（Playwright-core 在 `~/workspace/script-practicing/node_modules/playwright-core`，`executablePath: /usr/bin/google-chrome`）。
- 调试入口：`window.__psm_debug.answerN(4, true)`。
- 开发/验证结束立刻停掉 dev server（见下「发布」脚本自动停止）；不留后台 node/vite。

### 测试

```bash
node node_modules/vitest/vitest.mjs run
```

- 当前基线：41 文件 / 407 tests；PWA 断言在 `test/pwa-assets.spec.js`。
- x1tablet **没有 npm**（corepack 会尝试联网），所以用 `node` 直接调 `node_modules` 里的入口；有 npm 的环境才用 `npm test`。

### 构建

```bash
node node_modules/vite/bin/vite.js build --base=/math/
```

- 产物在 `dist/`；Vite 的 `viteStaticCopy` 还会复制一份到 `docs/`（GitHub Pages 备用）。
- 生产静态站必须用 `--base=/math/`，否则 `/math/` 子路径下资源 404。
- 不要在 dewfor 构建。

### 发布（两台同步）

```bash
bash scripts/deploy-psm.sh
```

脚本（`scripts/deploy-psm.sh`，即本技能 `scripts/deploy-psm.sh`）：

1. `node node_modules/vitest/vitest.mjs run`；
2. `node node_modules/vite/bin/vite.js build --base=/math/`；
3. 检查 `dist/` 含 `index.html`、`manifest.webmanifest`、`icons/icon-180|192|512.png`、`icon.svg`；
4. `rsync -az --delete dist/` 到 dewfor 和 fa 的 `/home/dr/workspace/amberHomework/math`（SSH alias：`dewfor`、`fa`）；
5. 停掉 cwd 为本仓库的 dev server。

参数：`--skip-tests`、`--no-build`、`--keep-dev`。环境变量：`PSM_DEPLOY_HOSTS="dewfor fa"`、`PSM_DEPLOY_PATH="/home/dr/workspace/amberHomework/math"`。

### 发布后验证

```bash
# 部署端 PWA/资源验证（脚本在 pwa-installable 技能里）
python3 <pwa-installable>/scripts/verify_pwa.py https://wx.z-core.cn/math/
```

- 期望：页面 200、head 8 项齐全、manifest `application/manifest+json; charset=utf-8` 且 `display=standalone`、180/192/512 均 200 `image/png`；
- 两台的 `math/` 目录内容一致；`curl` 查 dewfor URL，SSH 查 fa 文件；
- 最后清理：停 dev server、删除临时文件/旧备份；`dist/`、`docs/` 可在发布成功后删除（需要时重新构建）；
- 不要留下 PSM 容器（`docker ps` 不应再有 `primarySchoolMathematics` / `psm-web` / `psm-prod`）。

## nginx（dewfor）

- 静态挂载：`/usr/share/nginx/html` → 宿主 `/home/dr/workspace`，所以 `root /usr/share/nginx/html/amberHomework` = `/home/dr/workspace/amberHomework`。
- `/math/`：

```nginx
location /math/ {
    root /usr/share/nginx/html/amberHomework;
    try_files $uri $uri/ /math/index.html;
}
```

- `.webmanifest` 必须单独精确 location 返回 `application/manifest+json; charset=utf-8`（nginx 默认 mime.types 没 webmanifest 映射）。改完 `docker exec nginx nginx -t && docker exec nginx nginx -s reload`（nginx 是宿主机网络容器）。

## PWA 资源（本仓库）

- `index.html`：standalone meta、manifest、apple-touch-icon、SVG favicon；保留 `psm-kiosk` 和视口锁。
- `public/manifest.webmanifest`：`display=standalone`，`start_url/scope=./`，图标为 `./icons/...`。
- `public/icons/`：`icon.svg` + 180/192/512 不透明 PNG；四则运算符号设计。
- `vite.config.js`：dev/preview 中间件为 `.webmanifest` 设置正确 MIME。

## 常见坑

- `amberHomework/math` 是旧静态部署目录，**不是源码**；源码只有 x1tablet 一份。
- x1tablet 没 npm；用 `node node_modules/...` 直调。`corepack` 会联网，别依赖。
- 生产静态构建不要设 `VITE_SYNC_ENABLED=0`（生产 `/sync` 由 nginx 反代）；GitHub Pages/演示站才用 `build:github`/`build:suiyan`。
- 发布脚本用 `rsync --delete`，只同步 `dist/` 到应用目录；不要指向仓库根。
- fa 当前只收到静态文件；fa nginx 目前只有 `*.fa.z-core.cn` 服务反代，尚未给 `/math` 配路由（需要时再单独接入）。
- 旧 `amberHomework/math.bak.*` 已删除；不要再保留多份备份。
