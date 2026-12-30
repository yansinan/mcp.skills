---
name: pwa-installable
description: 给 Web 应用加 PWA 主屏幕安装（iOS standalone、自定义图标），并处理子路径、MIME、部署与真实浏览器验证
version: 1.0.0
author: Hermes Agent
license: MIT
tags: [pwa, webmanifest, apple-touch-icon, icons, ios, nginx, mime, static-deploy]
metadata:
  hermes:
    tags: [pwa, webmanifest, apple-touch-icon, icons, ios, nginx, mime, static-deploy]
    related_skills: [primary-school-mathematics, mcp-skills-publish]
---

# PWA 主屏幕安装（iOS standalone + 自定义图标）

适用：纯静态站、Vite/Vue、零依赖页面。目标不是做离线应用，而是让 iOS/Android 的“添加到主屏幕”以独立应用打开，并显示自定义图标。

## When to Use

- 页面缺少 `apple-mobile-web-app-capable` / `mobile-web-app-capable`，Home Screen 打开仍有 Safari 工具栏；
- 需要自定义主屏图标（不要只放字母/网页缩略图）；
- 部署在子路径（`/math/`、`/demo/xxx/`、版本化路径）下，manifest 或图标 404 / 跳域名根；
- `.webmanifest` 返回 `application/octet-stream` 或浏览器不识别 manifest；
- 发布归档/白名单复制/nginx 静态目录里漏掉 manifest 或 icons。

## 最小实现

### 1. 入口 HTML `<head>`

```html
<meta name="apple-mobile-web-app-capable" content="yes" />
<meta name="mobile-web-app-capable" content="yes" />
<meta name="apple-mobile-web-app-status-bar-style" content="default" />
<meta name="apple-mobile-web-app-title" content="短名称" />
<meta name="theme-color" content="#1CB0F6" />
<link rel="manifest" href="./manifest.webmanifest" />
<link rel="apple-touch-icon" sizes="180x180" href="./icons/icon-180.png" />
<link rel="icon" type="image/svg+xml" href="./icons/icon.svg" />
```

- 路径用相对当前 HTML URL 的写法；若项目有 `<base>`、Vite `base`、或子路径部署，构建后再确认最终 HTML 中的 href（Vite 会把 `./` 改成实际 base，例如 `/math/...`）。
- 不要只改 `index.html`。manifest、图标、MIME、部署归档/发布路径必须一起改。

### 2. `manifest.webmanifest`

放静态资源根目录（`public/` 会被 Vite 原样复制到产物根）。最小字段：

```json
{
  "name": "完整名称",
  "short_name": "短名称",
  "description": "项目描述",
  "lang": "zh-CN",
  "start_url": "./",
  "scope": "./",
  "display": "standalone",
  "background_color": "#FFFFFF",
  "theme_color": "#1CB0F6",
  "icons": [
    { "src": "./icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any" },
    { "src": "./icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable" }
  ]
}
```

- `start_url` / `scope` / icons 的相对路径都**相对 manifest 所在 URL**，不是相对域名根。
- 子路径部署时用 `./` 让它们保持在应用目录内（`/math/` → `/math/`，不会跳到 `/`）。
- 没有离线需求就不要引入 Service Worker。PWA 安装不要求 SW。

### 3. 图标

- 提供 `icons/icon.svg` 源文件 + 不透明 PNG：`icon-180.png`（Apple）、`icon-192.png`、`icon-512.png`。
- 设计：背景可全出血（便于 maskable），主体放在中心安全区；512 的内容半径控制在画布中心 80% 圆内。避免只有单个字母。
- PNG 最好为不透明 RGB（无 alpha），尤其 Apple touch icon；`purpose: "any maskable"` 的 512 要能承受圆形/方形裁切。
- 小尺寸（180px 或更小）和浅色/深色桌面背景都要能辨认；不要引入运行时依赖生成图标。临时生成脚本用完删除。

### 4. MIME（最容易漏）

服务器必须给 `.webmanifest` 返回：

```
Content-Type: application/manifest+json; charset=utf-8
```

- **nginx 默认 `mime.types` 常常没有 `webmanifest` 映射**，会变成 `application/octet-stream`；加精确 location：

```nginx
location = /math/manifest.webmanifest {
    root /usr/share/nginx/html/amberHomework;
    default_type application/manifest+json;
    charset_types application/manifest+json;
    charset utf-8;
    add_header Cache-Control "no-cache";
}
```

- **Vite dev/preview**：在静态中间件之前设置 `res.setHeader('Content-Type', 'application/manifest+json; charset=utf-8')`；sirv 的 `send()` 会保留已存在的 Content-Type，所以早设置有效。
- 最后用 `curl -sI` 验证，不要假设。

### 5. 部署

- Vite：`public/manifest.webmanifest` 与 `public/icons/` 会进 `dist/`；检查构建产物确实包含它们。
- 若项目用发布归档/白名单复制/Docker 镜像，必须把 manifest 和 icons 一起加入；不能只在源码仓库有。
- 生产是 nginx 静态目录时，构建产物同步过去后同时保留 `/math/manifest.webmanifest` 类型规则。
- 生产镜像/热备多台时，两个以上静态目录同步更新；注意 `rsync --delete` 不要把不该删的删掉（只同步应用目录）。

### 6. 验证（必须真实浏览器 + 真实部署 URL）

1. `scripts/verify_pwa.py https://host/subpath/`（本技能附带）：检查 head、manifest MIME/字段、图标尺寸与 Content-Type。
2. 用已有浏览器（如 x1tablet 的 Chrome / Playwright-core）打开部署 URL，确认：页面 200、无控制台 PWA 相关错误、`#app` 正常渲染、manifest URL 与图标均 200、`display=standalone`、`start_url`/`scope` 解析在子路径内。
3. iOS 真机：**删除旧的主屏幕快捷方式**，刷新页面后重新“添加到主屏幕”，才会看到新图标和 standalone 模式（iOS 会缓存旧图标/启动图）。
4. 不要在内存小的生产机（如 dewfor 905MB）临时安装浏览器或反复 build；用开发机现有浏览器验证。

## 常见坑

| 现象 | 原因 / 处理 |
|---|---|
| 图标仍是旧缩略图/字母 | iOS 缓存旧快捷方式；删除后重新添加；确认 `apple-touch-icon` 指向 180 PNG |
| manifest 404 | 只改了源码没进构建/发布目录；子路径相对路径写错；nginx root 不对 |
| manifest 200 但类型是 octet-stream | nginx `mime.types` 缺 webmanifest；加精确 location + charset |
| 从 `/math/` 点开跳到域名根 | manifest 里用了 `/` 或绝对根路径；start_url/scope/icons 改 `./` |
| iOS 仍有地址栏 | 缺 `apple-mobile-web-app-capable=yes`，或并非从主屏快捷方式打开 |
| maskable 裁掉内容 | 图标主体超出中心安全区；背景全出血、主体缩小 |
| 构建后 manifest 引用的图标路径带 hash | 图标放 `public/` 原样复制，不要放 `src/assets` 走构建哈希 |
| 要“离线可用” | 才需要 Service Worker；无离线需求不要引入 |

## 验收清单

- [ ] `<head>` 8 项（两条 standalone、status-bar、title、theme-color、manifest、apple-touch-icon、icon）
- [ ] manifest `display=standalone`，`start_url`/`scope` 解析到应用子路径
- [ ] 180/192/512 PNG 不透明、尺寸正确、均 200 `image/png`
- [ ] manifest 200 `application/manifest+json; charset=utf-8`
- [ ] 构建/发布产物包含 manifest + icons
- [ ] 真机/真浏览器在最终 URL 验证，清理所有临时文件
