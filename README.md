# Site Analytics · 站点流量统计

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.7%2B-blue.svg)](https://www.python.org)
[![Self-hosted](https://img.shields.io/badge/Self--hosted-%E2%9C%93-brightgreen.svg)]()
[![Privacy-friendly](https://img.shields.io/badge/Privacy--friendly-%E2%9C%93-brightgreen.svg)]()

> 英文文档：[README_EN.md](README_EN.md)

轻量、自托管、隐私友好的网站访问分析工具。**基于前端埋点，不依赖任何访问日志。**

通过在被统计的网页中嵌入一段极轻量的 JS（`tracker.js`），由**真实访客的浏览器**主动上报访问事件。
相比解析 Nginx/Apache 访问日志，这种方式天然规避了爬虫、监控、CDN 回源、健康检查等机器流量噪音，
信噪比更高，且能拿到日志无法提供的指标（真实停留时长、跳出率、SPA 路由、设备/浏览器归一化维度等）。

- **零必需第三方依赖**：后端仅用 Python 标准库（`http.server`）即可运行，图表使用本地 ECharts，无需联网、无需数据库服务。
- **自托管**：数据存在你自己的服务器上的 SQLite 文件里，不经过任何第三方。
- **可选增强**：GeoIP 地域分布（`maxminddb` + GeoLite2，自由可选，缺失时自动禁用，不影响其它功能）。

---

## 特性

- **浅色暖色仪表盘 / 深色图表控制台双主题**：浅色为暖白底 `#faf8f5` + 青绿 `#4a9d9a`、16px 白卡片与柔和双层阴影、红陶 `#c17767` / 蜂蜜金 `#e8b86d` 辅助色；深色参考 dashboard-charts 控制台风格（`#030712` 底、`#111827` 卡片、`#2563eb` 主蓝、`#3b82f6` 导航高亮、12px 卡片与 8px 按钮）；主题一键切换并持久化，ECharts 配色随主题同步。
- **真实访客指标**：PV、独立访客（UV）、会话数、跳出率、平均停留时长、人均页面数。
- **维度分析**：热门页面、来路域名（referrer）、设备分布、浏览器分布、操作系统分布。
- **实时监控**：最近访客流（近 5 / 10 / 30 分钟可选），面板每 15 秒轮询刷新。
- **访客地域（可选）**：国家 / 地区分布 + 城市 TOP，带国旗；另可识别运营商（ASN）。
- **时间范围**：今天 / 昨天 / 过去 2、7、14、28、60、90 天 / 自定义区间 / 有数据的月份；单日与 ≤48h 按小时聚合，其余按天聚合。
- **站点管理**：手动添加站点，自动生成已含部署令牌的埋点代码，一键复制；支持删除站点（含其全部数据）。
- **设置中心（独立页面 `/settings`）**：集中管理站点与埋点代码、部署令牌、数据保留 / 时区 / 潜在目标访客规则、数据合规（CSV 导出开关、按访客删除）、屏蔽访客、用户管理与账户安全；看板顶栏 ⚙ 与头像菜单可直达。
- **两级导航 + 桌面侧边栏（首屏多站点预览 → 站点详情）**：登录后首屏为「你的网站」多站点数据预览；桌面端左侧固定 224px 导航栏（所有站点 / 概览 / 访客 / 内容 / 性能 / 来源 / 实时监控 / 设置中心 / 账户安全），窄屏自动折叠为顶部页签栏。站点顺序跟随设置中心「站点与埋点」的排序；点击站点行（或「实时监控」）进入该站详情，顶部提供站点选择器与时间范围。**跳转逻辑**：`#sites` 为首屏、`#site=<站点>&tab=<页签>` 为详情深链；页签切换用 `replaceState` 同步地址，侧边栏「所有站点」/品牌徽标返回首屏，「设置中心」直达 `/settings#sites`，「账户安全」直达 `/settings#account`。
- **SQLite 事件存储**，按天聚合查询，单文件易备份。
- **公开上报端点**（`/api/event`，CORS 开放）；看板与查询接口**账号登录鉴权**（v1.5.0 起，admin / viewer 权限分级）。
- **反作弊**：自动剔除 `navigator.webdriver` 与已知爬虫 UA。
- **反向代理友好**：通过 `X-Forwarded-For` / `X-Real-IP` 还原真实访客 IP。

---

## 界面一览（功能模块）

分析面板（`index.html`）为单页仪表盘，顶栏可切换 **中 / EN** 语言、切换深色 / 浅色主题、手动刷新。包含以下模块：

| 模块 | 内容 |
|------|------|
| 概览 | PV / UV / 会话数 / 人均页面数 / 平均停留 / 跳出率 / 当前在线 7 项 KPI，访问趋势（含上期对比与峰值/均值/最低）、访问深度、站点/子域分布、新访客 vs 回访客、设备分布、落地页 TOP、退出页 TOP、页面平均停留 TOP |
| 访客 | 访客明细（来路、设备/浏览器、运营商、地区、停留、最近活跃），潜在目标访客与疑似爬虫/数据采集标记 |
| 内容 | 浏览器分布、操作系统分布、全部热门页面（按访问量） |
| 性能 | 前端性能采样（FCP / LCP / TTFB / CLS / Speed Index） |
| 来源 | 来源类型（图表 + 数字表）、来源域名 TOP；地域内容并入本页签：世界地图、国家/地区排行、国家 → 城市明细（需启用 GeoIP） |
| 实时监控 | 近 5 / 10 / 30 分钟访客流，每 15 秒轮询 |
| 设置中心 | 站点与埋点（添加/删除/排序/令牌）、数据与保留（保留期/时区/潜在目标访客规则）、数据合规（CSV 导出开关、按访客删除）、屏蔽访客（手动屏蔽 + 搜索与恢复）、用户管理、账户安全 |


| 首屏「你的网站」（暖色浅色） | 站点详情 · 概览（暖色浅色） |
|---|---|
| ![多站点首屏](docs/screenshot-home-light.png) | ![概览浅色](docs/screenshot-overview-light.png) |

| 站点详情 · 深色（dashboard-charts 风格） | 设置中心 · 深色 |
|---|---|
| ![概览深色](docs/screenshot-overview-dark.png) | ![设置中心](docs/screenshot-settings-dark.png) |

| 登录页（暖色浅色） |
|---|
| ![登录页](docs/screenshot-login.png) |

### 页面布局与跳转逻辑

| 层级 | 桌面端（≥861px） | 窄屏（≤860px） | 路由 / 跳转 |
|---|---|---|---|
| 首屏「你的网站」 | 左侧导航「所有站点」高亮，无站点页签 | 顶部无页签栏 | `/` 或 `#sites`；点站点行 /「报告」/「实时监控」→ `#site=<站点>&tab=<页签>` |
| 站点详情 | 左侧导航对应页签高亮 + 顶栏站点/时间选择器 | 顶部页签栏 + 顶栏「← 所有站点」 | `#site=<站点>&tab=<页签>`；切页签 `replaceState`（不增加历史记录） |
| 返回首屏 | 侧边栏「所有站点」或品牌徽标 | 顶栏「← 所有站点」 | `location.hash = '#sites'`，浏览器前进/后退可用 |
| 设置中心 | 独立页 `/settings`（左侧 6 区块导航） | 同左（导航横向折叠） | 侧边栏 / 顶栏 ⚙ / 头像菜单；返回链接 → `/`（首屏） |
| 主题切换 | 顶栏 ☀/☾；设置中心、登录页同步 | 同左 | `localStorage.sa_theme`，默认浅色，加载前同步 `data-theme` 防闪屏 |


---

## 工作原理

```
 访客浏览器               你的服务器                       数据
┌──────────┐   加载/上报   ┌──────────────────┐        ┌──────────┐
│ 被统计网页 │ ───────────▶ │  tracker.js       │        │          │
│ (任意站点) │ ◀─────────── │  app.py (8899)    │ ─────▶ │ SQLite   │
└──────────┘   返回脚本     │  事件收集+聚合     │  写入   │ events.db│
                           │  + 面板 index.html │        │          │
                           └──────────────────┘        └──────────┘
                                  ▲
                          面板浏览器访问 (查看图表)
```

1. 你在目标网站的每个页面嵌入 `tracker.js`（一行 `<script>`）。
2. 访客打开页面时，浏览器加载 `tracker.js` 并向 `/api/event` 上报访问（页面隐藏时再上报停留时长）。
3. `app.py` 接收事件写入 `data/events.db`，并按站点（`data-site`）分组。
4. 你通过面板（`index.html`）查看聚合图表；面板与上报端点可置于反向代理之后。

> **为什么不用日志解析？** 日志里混杂大量非人类流量（爬虫、监控、CDN 回源、探活），且拿不到停留时长、跳出率等客户端行为；前端埋点只统计真实浏览器执行，更干净、更准确。

---

## 目录结构

```
site_analytics/
├── app.py                  # 后端服务：事件收集 + 聚合 + 面板 + tracker.js（单文件）
├── tracker.js              # 前端埋点脚本（嵌入被统计网页）
├── index.html              # 分析面板 HTML 壳（v1.6.0 起样式与脚本拆分至 static/）
├── tracker-loader.html     # 可选的「内联加载器」片段（用于缓存/优化插件较重的站点）
├── nginx_bypass_auth.conf  # 反向代理用的两段 location 配置示例（通用 Nginx）
├── static/
│   ├── echarts.min.js      # 本地图表库（已随仓库，无需联网）
│   ├── style.css           # 面板样式（v1.6.0 拆分自 index.html）
│   ├── i18n.js             # 面板多语言字典与翻译函数（中/EN，偏好与登录页共享）
│   ├── iso3166.json        # 国家/地区代码对照表
│   ├── world_map.json      # ECharts 世界地图 GeoJSON（坐标保留 2 位小数）
│   └── app.js              # 面板主逻辑（v1.6.0 拆分自 index.html）
├── start.sh                # 启动脚本（后台运行，写 run.log）
├── restart.sh              # 重启脚本
├── sa-console.sh           # 服务器管理控制台：启停 / 重启 / 版本检查升级 / 一键回滚
├── site_analytics.service  # systemd 服务单元示例
├── update_geoip.sh         # 下载 / 更新 GeoLite2 数据库（City + ASN）
├── tests/                  # 回归测试脚本（10 个纯标准库 / bash 脚本，从仓库根用 python tests/test_xxx.py 运行）
├── geoip/                  # 运行时放置 GeoLite2-*.mmdb（需自行下载，未入库）
└── data/                   # 运行时生成：events.db + run.log / debug.log
```

> `geoip/` 下的 `.mmdb` 数据库约 130MB，已通过 `.gitignore` 排除，不进仓库；克隆后用 `update_geoip.sh` 拉取即可。

> **静态资源清理（本批）**：前端地图实际加载的始终是 `static/world_map.json`。已删除 `static/world.json`（1,010,239 B，全仓零引用，与 `world_map.json` 几何重复）；`static/world_map.json` 的坐标精度降到 **2 位小数**（1,069,687 B → 462,979 B；217 个 features / Polygon 126 / MultiPolygon 91 全部不变）。精度**不能**降到 1 位——实测会产生大量退化边与塌缩环。自更新清单只覆盖运行时文件、不含文档，详见「升级完整性校验」。

> **回归脚本（本批）**：新增 `tests/` 目录，含 10 个纯标准库 / bash 回归脚本，从仓库根用 `python tests/test_xxx.py` 运行，脚本会自动定位 `app.py`。`tests/` 不在 `sha256sums.txt`（只列 21 个运行时文件）中，但 tag tarball 会带上它们；因此 `sa-console.sh` 白名单只放行 `tests/` 顶层的 `.py` 脚本（正则 `tests/[A-Za-z0-9_.-]+\.py`），且覆盖安装时排除 `tests`，避免把测试脚本写进生产目录。

---

## 环境要求

| 组件 | 要求 | 说明 |
|------|------|------|
| Python | **3.7+**（推荐 3.10+） | 仅用标准库即可运行核心功能 |
| 第三方库 | **无（核心功能）** | 不需要 `pip install` 任何东西 |
| `maxminddb` | 可选 | 仅当启用 GeoIP 地域功能时需要：`pip install maxminddb` |
| Web 服务器 | 可选（生产推荐） | Nginx / Caddy / Apache 任一，用于反向代理 + HTTPS |
| 操作系统 | Linux / macOS / Windows | 自托管场景以 Linux 服务器为主 |

> 本项目**不依赖** Node.js、不依赖外部数据库（MySQL/PostgreSQL 等）、不依赖任何云服务。

---

## 快速开始

```bash
# 1. 获取代码
git clone https://github.com/gg4midas/site_analytics.git
cd site_analytics

# 国内访问 GitHub 缓慢时，可用 Gitee 镜像（与 GitHub 同步）：
git clone https://gitee.com/operations-go_0/site_analytics.git

# 2. 启动（默认监听 127.0.0.1:8899，不依赖任何第三方库）
python3 app.py

# 3. 建管理员账号（自助注册默认关闭，这是唯一的引导方式）
python3 app.py --create-admin admin 你的密码

# 4. 浏览器打开面板登录
#    http://localhost:8899/    （未登录会自动跳转到 /login 登录页）
```

面板启动后，在你要统计的网站里嵌入埋点脚本（见下文「嵌入埋点代码」），有人访问后数据会自动出现。

> 想自定义端口 / 监听地址 / 数据目录，见「配置项」；用户与权限说明见「用户与权限」。

---

## 配置项

启动参数通过命令行传入；部分运行时行为由环境变量调整，均无配置文件：

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `--host` | `127.0.0.1` | 监听地址。生产建议保持 `127.0.0.1`，由反向代理对外暴露；若直接暴露公网可设为 `0.0.0.0`（不推荐）。 |
| `--port` | `8899` | 监听端口。 |
| `--create-admin 用户名 密码` | 无 | 以管理员身份创建账户后退出（无头引导）。**这是首次部署唯一的建号方式**（自助注册默认关闭），适合 systemd / 脚本化部署。 |
| `--data-dir` | `./data` | 数据存储目录（放 `events.db`、日志）。可指向其它磁盘/挂载点。 |
| `--geoip-db` | `./geoip/GeoLite2-City.mmdb` | GeoIP 城市库路径。文件不存在时地域功能自动禁用。 |
| `--asn-db` | `./geoip/GeoLite2-ASN.mmdb` | GeoIP ASN 库路径，用于识别访客运营商。 |
| `SA_EVENT_RATE_LIMIT`（环境变量） | `600` | `/api/event` 上报限流：单个客户端 IP 在限流窗口内允许上报的事件数，超限返回 `429`。 |
| `SA_EVENT_RATE_WINDOW`（环境变量） | `60`（秒） | 上报限流的计数窗口长度（秒），与 `SA_EVENT_RATE_LIMIT` 配合，按客户端 IP 全局计数。 |

示例：

```bash
# 仅本机、自定义端口（配合反向代理最常用；面板走账号登录）
python3 app.py --host 127.0.0.1 --port 8899

# 脚本化部署：直接预建管理员账户（创建后立即退出）
python3 app.py --create-admin admin 你的密码

# 数据存到独立挂载点，并启用地理库
python3 app.py --data-dir /var/lib/site_analytics --geoip-db /opt/geo/GeoLite2-City.mmdb
```

> **`--token` 已废弃**：v1.5.0 起面板改用账号登录鉴权，该参数保留但被忽略（兼容旧 systemd 单元，传入不会再报错）。旧的 `?token=xxx` 访问方式已失效，请注册 / 登录后使用面板。

## 用户与权限

v1.5.0 起面板内置账号登录鉴权，**登录完全取代旧的 `?token=` 访问令牌**：未登录用户访问面板会跳转到 `/login` 登录页，全部查询 API 返回 401。

### 注册与登录

**自助注册默认关闭**（v1.8.6 起）。登录页不显示「注册」页签，`POST /api/register` 直接返回 403。

- **首次使用（唯一引导方式）**：`python3 app.py --create-admin 用户名 密码` 无头预建管理员（创建后立即退出）。
- 之后要加人：管理员登录 → 设置中心 `/settings#users`「用户管理」→ 新建账户并指定角色。
- 登录会话以 Cookie（HttpOnly）保存，有效期 7 天，过期或点击顶栏「退出」后需重新登录。

> **为什么不默认开放注册**：库内已有用户后，新注册者拿到的是 `viewer` 角色，而 `viewer` 能读 `/api/stats`、`/api/visitors`、`/api/admin/blocked`、`/api/admin/settings` —— 也就是**全站访客明细与地域数据**。对公网可达的实例，开放注册等于「任何人填个用户名密码就能看你的流量」。

#### 可选：开放自助注册（待审制）

确实需要让人自助申请账号时，用环境变量开启：

```bash
SA_ALLOW_REGISTER=1 python3 app.py          # 或写进 systemd 单元 Environment=
```

开启后的行为：

| 场景 | 结果 |
|------|------|
| 用户表**为空**时首个注册者 | 成为 `admin` 并直接登录（引导用）。**开启前请先用 `--create-admin` 建好管理员**，否则第一个来注册的人就是管理员 —— 启动时会对这种组合打印 `[warn]` |
| 已有用户后的注册 | 建成 `viewer` + `status='disabled'`（**待审**）：不种会话、不能登录、读不到任何数据；返回 `{"status": true, "pending": true}` |
| 管理员审核 | 「用户管理」里点「启用」即可（`POST /api/admin/user`，`action=status&status=active`） |

启动日志会打印当前状态：`[info] 自助注册：已关闭` / `[info] 自助注册：已开启（新注册须管理员审核启用后才能登录）`。

### 权限分级

| 角色 | 权限 |
|------|------|
| `admin` 管理员 | 全部功能：站点增删、埋点令牌管理、数据保留期 / 立即清理、访客屏蔽与恢复、统计时区、用户管理（建号 / 改角色 / 停用 / 重置密码 / 删除） |
| `viewer` 普通用户 | 只读：查看全部分析看板与数据，不能修改任何设置 |

- 系统始终保留至少一名管理员：最后一名管理员不可被降级 / 停用 / 删除。
- 登录 / 注册接口按来源 IP 限流（10 次 / 5 分钟）；密码以 PBKDF2-SHA256（10 万次迭代 + 每用户随机盐）存储，会话令牌为 48 位十六进制随机值。
- 已登录用户可在顶栏「改密码」修改自己的密码（需验证原密码）。

### 公开端点

仅以下端点无需登录：`/api/event`（埋点上报）、`/tracker.js`、`/static/*` 静态资源、`/login` 登录页及登录 / 会话查询接口。`/api/register` 默认关闭（返回 403），仅在设了 `SA_ALLOW_REGISTER=1` 时才可用。其余接口一律需要登录，管理类接口仅限管理员。

> `/api/event` 现在按客户端 IP 做上报限流：超过配额的请求返回 `429`（响应体 `{'status':false,'error':'上报过于频繁，请稍后再试'}`），但仍带 `Access-Control-Allow-Origin: *`，浏览器埋点不受影响。详见「/api/event 上报限流」。

---

## 安全加固（v1.8.7）

以下是 v1.8.7 这批应用层与运维加固的行为说明，涵盖全局安全响应头、会话 Cookie 的 `Secure` 条件、CSRF 默认兼容模式，以及后端统计缓存调整。

### 应用层安全响应头

所有 HTTP 响应统一在 `app.py` 的 `Handler.end_headers()` 收口追加响应头，这是唯一的注入点，覆盖全部响应类型（含 gzip 压缩、ETag `304`、`204`、`302`、`404`、`HEAD`），且不会破坏 `Content-Length`：

| 响应头 | 值 |
|--------|-----|
| `X-Content-Type-Options` | `nosniff` |
| `Referrer-Policy` | `strict-origin-when-cross-origin` |
| `X-Frame-Options` | `SAMEORIGIN` |
| `Content-Security-Policy` | `default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'` |

> **为何 CSP 保留 `'unsafe-inline'`**：登录页是服务端输出的内联 `<script>` / `<style>`；`index.html` 含 33 个 HTML `on*` 事件属性；`static/app.js` 动态拼装的 HTML 里还有 20+ 处 `on*`。去掉 `'unsafe-inline'` 会直接破坏看板渲染与交互，因此按现状保留，并非临时遗留。

### 会话 Cookie 的 `Secure` 条件

会话 Cookie 名仍是 `sid`。仅当满足以下任一条件时才追加 `; Secure`：可信反向代理透传了 `X-Forwarded-Proto: https`，或显式设置 `SA_SECURE_COOKIE=1`。本地纯 HTTP 直连（开发 / 内网部署）不带 `Secure`，避免登录会话在明文 HTTP 下无法写回而回归。已有的 `HttpOnly`、`Path=/`、`Max-Age` 保持不变。

### CSRF 防护（默认兼容模式）

对管理类写请求（`POST` / `DELETE`）按来源校验：

- 缺失 `Origin` / `Referer` → **放行**（兼容老客户端、`curl`、非浏览器调用）。
- 明确跨站的 `Origin` → 返回 `403`。
- 设置 `SA_CSRF_STRICT=1` 切到严格模式：此时即使缺失来源头也拒绝。

豁免路径：`/api/event`、`/api/login`、`/api/register`、`/api/logout`。其中 `/api/event` 必须保持任意 `Origin` 可跨域匿名上报，并返回 `Access-Control-Allow-Origin: *`（浏览器埋点所需），它**不属于** CSRF 保护范围。

### 统计缓存与手动刷新（后端）

- 后端统计缓存 `STATS_CACHE_TTL` 由 45 秒调整为 **90 秒**。这是**后端统计接口的缓存**，不是前端轮询 / 刷新间隔；前端自动刷新定时器（15s / 30s / 60s 三档）本批未改。
- `GET /api/stats?fresh=1` 绕过读缓存重新聚合，但**仍写回同一个缓存 key**，并由 `_fresh_rate_ok()` 限流（每 10 秒最多 3 次），避免被频繁穿透。
- 统计 JSON 响应新增 `Cache-Control: no-store`。

---

## 本批新增：上报限流与统计查询性能

### /api/event 上报限流

`/api/event` 现按**客户端 IP 全局计数**做上报限流，由两个新增环境变量控制：

- `SA_EVENT_RATE_LIMIT`（默认 `600`）：单个客户端 IP 在一个窗口内允许上报的事件数。
- `SA_EVENT_RATE_WINDOW`（默认 `60` 秒）：计数窗口长度。

超限请求返回 `429` + `{'status':false,'error':'上报过于频繁，请稍后再试'}`，响应仍带 `Access-Control-Allow-Origin: *`。限流发生在 `client_ip()` 之后、`_deploy_ok()` 与 `add_event()` 之前：**被限流的请求不会触发 GeoIP 解析、DB 写入或缓存失效**。GET beacon 与 POST 两条路径都限流、共享同一配额。

> **前置条件（务必确认）**：限流按 `client_ip()` 还原出的客户端 IP 分桶，而 `client_ip()` 依赖可信代理。若 Nginx 反代**不在应用同机**，或前面另有 **CDN / 二层代理**，必须设置 `SA_TRUSTED_PROXIES=<反代IP或CIDR>`，否则所有访客会被归到反代 IP 这一个桶、正常埋点被全量 `429`。同机 loopback 反代（默认部署）无需改动。此外 NAT / 企业共享出口下的多个真实访客可能共用一个 IP 而被误伤，阈值应按上线后的观测调整。

### 统计查询性能收敛

- `_conn()` 增加连接级 `PRAGMA cache_size=-64000` 与 `mmap_size=268435456`。
- `_init_db()` 增加覆盖索引 `idx_events_site_type_ts_visitor ON events(site,type,ts,visitor)`，让 anti-join 统计查询走 index-only scan。

这是**零 schema 迁移、零统计口径变化**的读侧优化：读侧聚合显著提速、写入路径影响可忽略。对旧库，`CREATE INDEX IF NOT EXISTS` 会在启动时自动建好，无需手工迁移。

---

## 部署到生产

### 1) 后台运行 / 启动脚本

仓库自带 `start.sh` / `restart.sh`，会自动 `cd` 到自身目录并以 `nohup` 后台启动，日志写入 `run.log`：

```bash
bash start.sh                       # 默认端口 8899（账号登录鉴权）
PORT=8899 bash start.sh

bash restart.sh                    # 先释放端口再重启
```

### 2) systemd 服务（Linux 服务器推荐）

将示例单元放到系统目录并启用开机自启：

```bash
sudo cp site_analytics.service /etc/systemd/system/
sudo nano /etc/systemd/system/site_analytics.service   # 修改 WorkingDirectory 与 ExecStart 里的路径
sudo systemctl daemon-reload
sudo systemctl enable --now site_analytics
```

单元文件关键项（默认示例）：

```
WorkingDirectory=/opt/site_analytics
User=site_analytics
Group=site_analytics
ExecStart=/usr/bin/python3 /opt/site_analytics/app.py --host 127.0.0.1 --port 8899
ReadWritePaths=/opt/site_analytics/data
```

#### 以非 root 运行（推荐，当前模板默认启用）

示例单元默认用专用低权限账户 `site_analytics` 运行，并加了 `NoNewPrivileges` / `PrivateTmp` /
`ProtectSystem=strict` / `ProtectHome` / `ReadWritePaths` 等加固。应用**只读**代码、静态资源与 GeoIP 库，
唯一需要写入的是 `data/`（数据库、`debug.log` 及轮转文件），因此只需给该目录授权：

```bash
sudo useradd -r -s /sbin/nologin -M -d /opt/site_analytics site_analytics
sudo chown -R site_analytics:site_analytics /opt/site_analytics/data
sudo cp site_analytics.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl restart site_analytics
```

- **从旧版（root 运行）升级**：先按上面前两条建用户并改 `data/` 属主，再替换单元文件并重启。
  `data/` 之外不要 chown —— 代码与静态资源保持 root 属主、app 只读即可，这样 `root` 手动执行
  `sa-console.sh` 自更新覆盖代码时不受影响。
- 进程加固段需要 **systemd ≥ 232**（`ProtectSystem=strict` / `ReadWritePaths` / `ProtectClock`）。
  CentOS 7 自带的 219 不支持，请删掉模板里「进程加固」以下整段，只保留 `User`/`Group` 降权；
  `StandardOutput=append:` 还需 systemd ≥ 240，更低版本改成 `StandardOutput=journal`。
- 回滚：把备份的旧单元放回 `/etc/systemd/system/`，`daemon-reload` 后 `restart`。
- 验证：`systemctl show site_analytics -p User -p ProtectSystem -p NoNewPrivileges`、
  `ps -o user,group,cmd -C python3`，以及控制台的健康检查。

> 把代码放到 `/opt/site_analytics` 后，将上面的 `/opt/site_analytics` 改成你的实际路径（含 `ReadWritePaths`）。
> 首次部署先执行一次 `python3 app.py --create-admin 用户名 密码` 预建管理员（自助注册默认关闭，这是唯一的建号方式；确需开放自助注册见「注册与登录」）。旧版本 systemd 单元里若有 `--token` 段，删除或保留均可（该参数已废弃、被忽略；模板已不再写入）。

### 3) 反向代理（通用，不绑定任何面板）

生产环境**不要**把 `8899` 端口直接暴露公网。标准做法：后端监听 `127.0.0.1`，由 Web 服务器（Nginx / Caddy / Apache）反代到独立域名并配置 HTTPS。
宝塔、aaPanel、1Panel、cPanel 等面板本质上都是这些 Web 服务器的图形外壳——把对应的 `location` 段粘贴进站点配置即可，无需任何面板专属操作。

下面以 **Nginx** 为例（完整 `server` 块，含 TLS、公开上报路径、可选面板保护、真实 IP 透传）：

```nginx
server {
    listen 80;
    server_name analytics.example.com;   # 改成你的分析域名

    # ---- 必须公开：埋点脚本，所有访客浏览器都要加载 ----
    location = /tracker.js {
        proxy_pass http://127.0.0.1:8899;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    # ---- 必须公开：事件上报接口，POST/GET 都要放行，否则统计不到 ----
    location /api/event {
        proxy_pass http://127.0.0.1:8899;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        client_max_body_size 256k;       # 上报多为 sendBeacon/fetch，放宽体积限制
    }

    # ---- 面板其余路径：应用内已内置账号登录鉴权，basic auth 可选叠加 ----
    location / {
        proxy_pass http://127.0.0.1:8899;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;

        # v1.5.0 起面板自带账号登录（未登录自动跳 /login），一般无需再叠加认证；
        # 如仍想加一层 basic auth，取消下面两行，并提前用 `htpasswd` 生成密码文件
        # auth_basic "Restricted";
        # auth_basic_user_file /etc/nginx/conf.d/analytics.htpasswd;
    }
}
```

> 上述三段 `location` 也已单独提供在 `nginx_bypass_auth.conf`，可直接复制使用。
> 在各类面板里：进入站点「设置 / 配置文件」，把这两段（tracker.js 与 /api/event）粘进 `server { … }` 内部即可，其余路径仍保持面板原有的访问控制。

**Caddy（自动 HTTPS，最简）：**

```caddyfile
analytics.example.com {
    encode gzip
    reverse_proxy 127.0.0.1:8899
}
```

**Apache（`<VirtualHost>` 内）：**

```apache
ProxyPass        /tracker.js http://127.0.0.1:8899/tracker.js
ProxyPass        /api/event  http://127.0.0.1:8899/api/event
ProxyPass        /           http://127.0.0.1:8899/
ProxyPreserveHost On
RemoteIPHeader   X-Forwarded-For
```

### 4) 真实 IP 透传（GeoIP / 准确统计的前提）

地域分布与准确来源统计依赖访客真实 IP。经反向代理后，后端默认看到的源 IP 是 `127.0.0.1`，
因此代理**必须**携带 `X-Forwarded-For` / `X-Real-IP`（上面各示例均已包含）。

```nginx
proxy_set_header X-Forwarded-For $remote_addr;
proxy_set_header X-Real-IP $remote_addr;
```

> **v1.8.5 起必须用 `$remote_addr` 覆盖，不要用 `$proxy_add_x_forwarded_for` 追加**：客户端可自行伪造
> `X-Forwarded-For`，追加式会把伪造值留在请求头里；后端只采信 XFF 的**最右一跳**（反代自己追加的那段真实 IP），
> 两者配合才不会被绕过。完整说明见 `nginx_bypass_auth.conf` 文件头。若站点前面还有 CDN，先用 nginx
> `real_ip` 模块把 `$remote_addr` 还原成真实客户端 IP；反代不在同机时给后端进程设置
> `SA_TRUSTED_PROXIES=<反代IP或CIDR>`。

内网 / 本地 IP 在地域图会显示为「(内网/本地)」，属正常现象。

---

## 服务管理控制台（sa-console.sh，服务器运维）

部署到服务器后，可用自带的控制台统一管理启停与升级，无需记忆命令。

### 安装与软链

```bash
# 把 sa-console.sh 放到安装目录（如 /opt/site_analytics），赋予执行权限
chmod +x sa-console.sh
# 可选：软链到 PATH，之后任意目录输入 sa-console 即可
ln -s "$(pwd)/sa-console.sh" /usr/local/bin/sa-console
```

### 交互式菜单

```text
=========== site_analytics 服务管理控制台 ===========
 1: 检查版本更新（升级）
 2: 回滚到旧版本
 3: 启动服务
 4: 关闭服务
 5: 重启服务
 6: 健康检查
 7: 查看日志
 0: 退出
======================================================
```

- **1 检查版本更新**：读取 `app.py` 里的 `VERSION`，联网比对**最新的 Release**（默认 GitHub；若配置了国内镜像源则改从镜像读取）；若发现新版本，确认后自动下载对应 tarball 覆盖并重启（保留 `data/` 数据库与本地配置）。
- **2 回滚到旧版本**：列出**所有已发布的 Release**（默认 GitHub；若配置了镜像源则从镜像列出），选择其一即可把代码回滚到该版本（同样保留 `data/` 数据库与本地配置，并重启服务）。当某次升级出现问题时，可用它快速回退到上一个稳定版。
- **3 启动 / 4 关闭 / 5 重启**：兼容「`nohup` + `start.sh`」与「systemd 服务」两种运行方式；按监听端口反查进程，状态显示准确。
- **6 健康检查**：覆盖进程 / 端口监听 / HTTP 探针（直连本机 `127.0.0.1:$PORT`，不受反向代理影响）/ 数据目录可写性。
- **7 查看日志**：输出 `run.log` 最近 40 行。

### 升级完整性校验（sha256sums.txt）

「检查版本更新（升级）」在 `sa-console.sh` 的 `do_install_release()` 中增加了一套可选的完整性校验：

- 新环境变量 `SA_REQUIRE_CHECKSUM=1`：找不到或非法的 `sha256sums.txt` 时**中止升级**，并打印「未解压、未停服」；**默认不设时只告警并继续**——因为历史约 37 个 tag 没有清单，硬拒绝会废掉「回滚到旧版本」的能力。
- 校验顺序固定为：下载 → 按**首个成功下载源**推导清单 URL → 清单格式校验 → tar 条目名安全检查 → 解压 → 逐文件 sha256 校验 → 清单外文件白名单 → **全部在 `do_stop` 之前完成**（先校验、后停服）。
- tar 条目名检查**无条件强制**，拒绝：绝对路径、`..`、反斜杠、控制字符，以及 symlink / hardlink / FIFO / 设备文件。
- GNU tar 使用 `--no-same-owner --no-same-permissions -k`；非 GNU tar（busybox / bsdtar）降级为普通 `tar -xzf`，但解压后统一执行 `chown -R` 与 `chmod a-s`。
- `sha256sums.txt` **只列 21 个运行时文件**：`app.py`、`index.html`、`settings.html`、`tracker.js`、`tracker-loader.html`、`sa-console.sh`、`site_analytics.service`、`nginx_bypass_auth.conf`、`update_geoip.sh`、`make_mirror.sh`、`start.sh`、`restart.sh`、`LICENSE`、`static/app.js`、`static/settings.js`、`static/settings.css`、`static/echarts.min.js`、`static/i18n.js`、`static/iso3166.json`、`static/style.css`、`static/world_map.json`。文档与 `.gitignore` 被排除——因为 gitee 分支与 main 的 `README.md` 字节不同、且缺少 `README_EN.md`，按分支打包的镜像若用全量清单会误报；白名单额外允许 `static/world.json`（旧 tag 回滚需要）与 `tests/` 顶层的 `.py` 回归脚本——后者会随 tag tarball 一起分发、但既非运行时文件也不纳入清单；覆盖安装时用 `--exclude='tests'` 排除，不会写进生产目录。

> **可信边界（如实说明）**：同源归档 + 清单能防传输损坏、CDN 投毒与二级镜像投毒；但它**防不住 Release 资产本身被篡改**——那需要 GPG / minisign / Sigstore 之类的签名，本项目当前不提供，请勿据此认为资产已获签名保护。

### 国内镜像（Gitee / 自托管，可选）

GitHub 的源码包实际存放在 `codeload.github.com`，该域名在国内经常被墙或超时，导致「升级 / 回滚」下载失败。控制台支持配置**镜像源**：下载与版本列表都优先走镜像。最省事的方案是用 **Gitee** 做镜像：

1. 在 Gitee 新建仓库时选择「导入已有仓库」并粘贴 GitHub 地址，仓库**设为公开**，再把 `main` 分支与所有 `vX.Y.Z` 标签推送上去（`git push --tags`）。
2. 国内服务器**一次性**引导新版控制台（Gitee 的 raw 文件国内通常可达）：
   ```bash
   cd /你的安装目录
   curl -fsSL https://gitee.com/operations-go_0/site_analytics/raw/main/sa-console.sh -o sa-console.sh
   chmod +x sa-console.sh
   ```
3. 把镜像地址写进安装目录的 `.update_mirror`（永久生效，一行一个 URL）：
   ```bash
   echo 'https://gitee.com/operations-go_0/site_analytics/repository/archive/{tag}.tar.gz' > /你的安装目录/.update_mirror
   ```

之后控制台的「升级 / 回滚」全自动走 Gitee，完全不依赖 GitHub。

> 也可不写文件、临时用环境变量：`SA_UPDATE_MIRROR='https://gitee.com/operations-go_0/site_analytics/repository/archive/{tag}.tar.gz' sa-console update`。
> 镜像地址支持 `{tag}` 占位符（自动替换为版本号）；目录型镜像则写成基址（控制台拼成 `<基址>/<tag>.tar.gz`，并额外读取 `<基址>/versions.json` 作为版本清单）。

### 自建镜像生成器（make_mirror.sh，可选）

若没有现成 Gitee 仓库、想完全自托管镜像，仓库内置 `make_mirror.sh`：在**能直连 GitHub** 的机器（通常是国外服务器）运行一次，即可把各 Release 的 tarball、`versions.json` 与最新 `sa-console.sh` 拉到本地目录，再将该目录通过 Web 服务 / 对象存储 + CDN 暴露为 https 地址，国内服务器把 `.update_mirror` 指向它即可。

```bash
SA_UPDATE_MIRROR_OUT=/var/www/site_analytics-mirror bash make_mirror.sh
# 不指定 OUT 时默认输出到 ./site_analytics-mirror
```

之后把输出目录暴露为 https（如 `https://<你的域名>/site_analytics-mirror/`），并在国内服务器执行 `echo 'https://<你的域名>/site_analytics-mirror' > /安装目录/.update_mirror`，升级 / 回滚即走你的自建镜像。

> `make_mirror.sh` 还会为每个 tag 同步 `<tag>.sha256sums.txt`，以及 latest 的 `sha256sums.txt`（供升级校验使用，见上节）。旧 tag 拉取清单失败属正常现象——历史 tag 本就没有清单。

### 单命令（便于脚本 / 监控调用）

```bash
sa-console start | stop | restart | status | update
sa-console rollback <tag>          # 例如 sa-console rollback v1.2.0
```

> 版本管理基于 **GitHub Release（或等价的 Gitee 镜像）**：先在 GitHub 上发布一个带 `vX.Y.Z` 标签的 Release，控制台才能检查 / 升级 / 回滚；若配置了国内镜像源（`SA_UPDATE_MIRROR` 或安装目录下的 `.update_mirror`），则改从镜像读取版本列表与下载包。当前版本号记录在 `app.py` 的 `VERSION` 常量中（发版时改此处即可，控制台会自动比对并提示升级）。

---

## 站点部署令牌（防 tracker 盗用 / 抗压）

`/api/event` 是公开端点（埋点跑在访客浏览器里，无法强制登录）。但公开的 `tracker.js` 一旦被他人整段复制、嵌到自己的高流量站点，你的服务器就要为每个伪造访客做 GeoIP/ASN 解析 + 落库，产生不必要的压力。**站点部署令牌**让服务端只接受「携带正确令牌」的上报，把压力挡在落库之前。

### 工作原理

- 每个站点在面板「+ 添加站点」时，服务端自动为其生成**独立**的部署令牌（与其他站点互不相同）。
- 面板的「站点管理」会为**每个站点**生成已含该令牌的埋点代码，直接复制嵌入目标站即可——无需手动记令牌。
- 服务端在落库前校验令牌：非法/缺失令牌的**陌生站点**请求直接 `403` 拒绝，不产生任何 GeoIP/落库开销。
- **令牌按主域生效并覆盖其全部子域**：每个站点的部署令牌保存在主域条目上，`www.` / 语言子域（如 `de.example.com`）等真实上报 hostname 都会按主域取令牌校验——在面板启用令牌后，未带令牌（或令牌错误）的旧嵌入代码在所有子域都会被 `403` 拒绝。
- 已接入且**未启用令牌**的站点（面板里已添加、或已有历史数据的站点）即使暂时未带令牌也照常接收，保证现有监控数据平滑、零中断。

### 两种模式

| 模式 | 如何开启 | 已知站点（已有数据） | 陌生（新）站点 |
|---|---|---|---|
| **宽松模式（默认）** | 不额外配置 | 照常接收（无需令牌） | 无令牌则拒绝 |
| **严格模式** | 启动加 `--require-key` / `SA_REQUIRE_KEY=1` | 必须带正确令牌，否则拒绝 | 必须带正确令牌，否则拒绝 |

> 宽松模式的设计目的就是**平稳迁移**：你现有的站点（example.com 等）已在 `sites` 表 / 事件库里，属于「已知站点」，即使还没带令牌也照常上报、数据不断；只有**陌生域名**会被拦截。因此开启令牌后现有监控零中断。

### 启用步骤（推荐路径）

- **已有站点（升级前已在监控的站点）**：默认未启用每站点令牌、在「宽松模式」下照常接收，数据不断、零中断。要启用保护，在面板「站点管理」点该站点的「重新生成令牌」，用生成的新代码重新嵌入**该主域的所有子域**即可——启用后旧嵌入（不带 `data-id`）会立即被 `403` 拒绝，请先完成全部子域的嵌入再启用。
1. **添加站点**：在面板「+ 添加站点」填写要监控的域名，提交后「站点管理」里该站点即显示**已含部署令牌的埋点代码**，复制嵌入目标网站 `</body>` 前。
   - 想统一锁死所有站点：可设一个**全局兜底令牌**（`SA_DEPLOY_KEY` 环境变量或 `--deploy-key` 启动参数），任何站点可用；主要用于「严格模式」下一键管控。
2. **（可选）彻底锁死**：确认所有自有站点都用「站点管理」生成的代码正常上报后，启动加 `--require-key`（或环境变量 `SA_REQUIRE_KEY=1`）。此后连已知站点也必须带正确令牌，被盗用上报也会被拒。
3. **轮换 / 吊销**：在「站点管理」重新生成该站点的令牌（或改 `SA_DEPLOY_KEY` 全局令牌）并重新嵌入即可；旧令牌立即失效。

### 本批修复与启用顺序

- **`GET /api/site` 的 `site_key` 曾恒为空**（返回键名与库不一致），现已与库一致；面板「站点管理」能正确读到每站点令牌。
- **`POST /api/site/key` 曾对「只在 `events` 有历史数据、`sites` 表无行」的站点 UPDATE 0 行却仍返回假 200**，现已自动补登记行。运维可在面板正常完成「启用令牌 / 重新生成令牌」，生成的嵌入代码会带 `data-id`。

> **顺序纪律（务必遵守）**：先把**所有**站点换成带令牌的嵌入代码，并验证 `/api/event` 仍返回 200，再考虑开启 `SA_REQUIRE_KEY=1`（`--require-key`）。否则旧脚本（无令牌）会被拒收、数据中断。宽松模式是这段迁移窗口的安全默认。

### 注意事项

- 令牌写在公开 JS 中，**不是密码学机密**——它挡的是「直接打 endpoint」「陌生域名盗用」这类最常见滥用，并支持随时轮换。对「完整盗走含令牌的 tracker.js 并原样复用」的针对性攻击无效（客户端代码无法保密）；那种情况应在反向代理层按来源 IP / 域名做白名单等额外限制。
- v1.4.0 起，未在面板添加、也无历史数据的陌生域名上报会被拒绝；如需接入新站点，请先在面板「+ 添加站点」获取带令牌的埋点代码。

---

## 嵌入埋点代码

**推荐**：在面板「站点管理」里为每个站点复制**自动生成的埋点代码**（已含上报地址与本站部署令牌，缓存插件友好），粘贴到目标网站 `</body>` 前即可。无需手敲、无需记令牌。

若手动嵌入，把下面这段放在每个页面的 `</body>` 之前（或全站公共模板里）：

```html
<script>
(function(){
  var s=document.createElement("script");
  s.src="https://你的分析域名/tracker.js";
  s.defer=true;
  s.setAttribute("data-endpoint","https://你的分析域名/api/event");
  document.head.appendChild(s);
})();
</script>
```

- 说明：脚本运行时动态加载 `tracker.js` 并向同域 `/api/event` 上报，已开放 CORS，无需额外配置；`data-endpoint` 显式指定上报地址，防止脚本被意外改造时算错目标。
- **隐私默认开启**：默认尊重浏览器 `Do Not Track` 与 `Global Privacy Control`（带这些信号的访客不上报、不写统计 Cookie）；如确需关闭，显式设 `data-respect-dnt="false"`（旧写法 `data-respect-dnt="true"` 仍兼容）。
- **同意门控（可选）**：给 script 标签加 `data-require-consent="true"` 后，只有页面先把 `window.ssaConsent = true`（通常放在 Cookie 同意工具「接受」回调里）才会上报；未同意前不写任何统计 Cookie。
- **访客退出**：站点隐私页可放「退出访问统计」链接调用 `window.ssaOptOut()`（写入 `ssa_optout=1`，1 年）；`window.ssaOptIn()` 撤销。
- **SPA / 前端路由**：`tracker.js` 监听 `pushState` / `popstate`，单页应用路由切换会自动按新路径上报，无需手动调用。
- **站点标识**：默认取当前 `location.hostname` 自动分组；多语言 / 子域站点见下方说明，无需手动指定。

### 面板内自动生成代码（推荐）

在面板顶栏点 **「+ 添加站点」**，填写要监控的域名（如 `example.com`，可带备注名），提交后「站点管理」里该站点即显示**已含部署令牌的埋点代码**，点「复制埋点代码」粘贴到目标网站 `</body>` 前即可。**无需重启后端**，新站点立即出现在顶部下拉框。
- **多语言 / 子域型站点（如 WPML）**：只需在「+ 添加站点」填写主域名（不含 `www`，如 `example.com`）。把同一段通用部署代码粘贴到 `www` / `de` / `fr` 等所有语言子域，tracker 自动按各子域的 `location.hostname` 上报，后端自动归并到主域统一监控并按语言区分；**不要**为每个子域分别添加站点，也**不要**加 `www.` 前缀。


### 缓存 / 优化插件较重的站点（可选）

若目标站用了激进的缓存或「Delay JS / 合并 JS」类优化插件，可能拦截外部 `tracker.js`。
此时用 `tracker-loader.html` 里的**内联加载器**替代上面的 `<script src>`：它是一段内联脚本，
运行时才动态注入 `tracker.js`，能在插件输出阶段「隐身」，从而避开本地化 / 合并。
该加载器对**任何 CMS（WordPress / 织梦 / 自建站点等）**都适用，不仅限于 WordPress。

---

## 启用访客地域（GeoIP，可选）

地域分布依赖 MaxMind GeoLite2 数据库，默认**不启用**（不影响其它功能）。

1. **安装解析库**（仅需一次，在服务端）：
   ```bash
   pip install maxminddb        # 纯 Python 解析，无需编译
   ```
2. **获取免费数据库**（任选其一）：
   - **MaxMind GeoLite2**（CC BY-SA 4.0，可免费非商用）：到 https://www.maxmind.com/ 注册 → My Account → Generate License Key。
   - **db-ip 免费库**（免 Key、免注册）：直接用 `--dbip` 参数即可，见下一步。
3. **下载并更新**（脚本解压到 `geoip/`）：
   ```bash
   GEOIP_LICENSE_KEY=你的Key ./update_geoip.sh
   # 或： ./update_geoip.sh 你的Key
   # 免 Key 的 db-ip 源：
   ./update_geoip.sh --dbip
   ```
4. **重启后端**，启动时出现 `GeoIP: 已启用 (...)` 即生效：
   ```bash
   python3 app.py --host 127.0.0.1 --port 8899 --geoip-db geoip/GeoLite2-City.mmdb --asn-db geoip/GeoLite2-ASN.mmdb
   ```
   若 `--geoip-db` 省略，默认读取 `geoip/GeoLite2-City.mmdb`。
5. 面板「地域」标签页即可看到国家 / 地区排行（带旗帜）与城市 TOP。

> 数据库约每 1–2 月更新一次，重跑 `update_geoip.sh` 后**重启后端**即可（GeoIP reader 在启动时加载）。

---

## API 参考

| 端点 | 鉴权 | 说明 |
|------|------|------|
| `GET  /tracker.js` | 无 | 返回埋点脚本 |
| `POST/GET /api/event` | 无 | 接收上报事件（JSON / form / 图片 beacon）；按客户端 IP 限流，超限返回 429 |
| `GET  /login` | 无 | 登录页（自包含单页；未开 `SA_ALLOW_REGISTER` 时不渲染注册页签） |
| `POST /api/register` | 无（默认关闭） | 注册新用户。**默认返回 403**；需 `SA_ALLOW_REGISTER=1`。开启后：空库首个注册者=admin 并种会话；其余建成 viewer + 待审（`pending: true`，不种会话）。IP 限流 |
| `POST /api/login` | 无 | 登录（IP 限流；成功种会话 Cookie） |
| `POST /api/logout` | 无 | 退出登录（清除会话 Cookie） |
| `GET  /api/me` | 无 | 查询当前登录用户 `{user:{username,role}}`；未登录返回 401 |
| `GET  /api/sites` | 登录 | 站点列表（手动注册 ∪ 事件发现，去重） |
| `GET  /api/stats?site=&days=` | 登录 | 聚合统计 |
| `GET  /api/sites/overview?range=` | 登录 | 多站点数据一览：各站点当前区间 PV / UV 与分桶趋势 |
| `GET  /api/recent?site=&limit=` | 登录 | 最近事件（实时监控） |
| `GET  /api/visitors?site=&days=&source=&refdomain=&inquiry=` | 登录 | 访客明细（含可疑 / 询盘计数，可按来源、引荐域、询盘筛选） |
| `GET  /api/months?site=` | 登录 | 该站点有数据的月份列表（面板按月切换） |
| `GET  /api/site` | 登录 | 手动注册的站点及备注（含每站点部署令牌） |
| `GET  /api/export?site=&range=&type=visitors\|daily` | 管理员 + 已开启导出开关 | **CSV 导出（默认关闭，按需开启）**：`visitors` 访客明细 / `daily` 按日汇总；UTF-8 BOM、防公式注入 |
| `GET  /api/admin/settings` | 登录 | 读取保留期 / 时区 / 潜在访客规则 / CSV 导出开关 |
| `GET  /api/admin/blocked` | 登录 | 已屏蔽访客列表 |
| `POST /api/user/password` | 登录 | 本人修改密码 `{"old","new"}`（需验证原密码） |
| `POST /api/site` | 管理员 | 添加站点 `{"site","label"}`，自动生成独立部署令牌 |
| `POST /api/site/key` | 管理员 | 重新生成某站点的部署令牌 `{"site"}` |
| `POST /api/site/reorder` | 管理员 | 保存站点排序 `{"order":[...]}` |
| `POST /api/admin/settings` | 管理员 | 保存保留期 / 时区 / 潜在访客规则 / CSV 导出开关（`export_enabled`）/ 立即清理 |
| `POST /api/admin/block` | 管理员 | 软屏蔽访客（保留原始数据，统计排除，可恢复） |
| `POST /api/admin/delete-visitor` | 管理员 | DSR 按访客硬删除 `{"visitor"}`：删除该访客在全部站点的事件与屏蔽记录（不可恢复） |
| `POST /api/admin/unblock` | 管理员 | 解除软屏蔽 |
| `DELETE /api/site?site=` | 管理员 | 删除站点（含其全部数据） |
| `GET/POST /api/admin/users` | 管理员 | 用户列表 / 创建用户（可指定角色） |
| `POST /api/admin/user` | 管理员 | 单用户操作 `{"username","action"}`：role / status / reset_password / delete（最后一名管理员受保护） |

> 鉴权基于会话 Cookie（登录后自动携带，HttpOnly）；未登录访问受保护接口返回 401，viewer 调用管理接口返回 403。

---

## 指标口径说明

- **跳出率**：仅含 1 个 pageview 的会话 / 总会话。
- **平均停留**：按会话汇总 `pagehide` 上报的停留时长后取均值（关闭过快未触发上报的会话不计入）。
- **独立访客（UV）**：基于埋点分配的第一方 Cookie 访客 ID（`ssa_visitor`，约 1 年有效期），**非 IP**，因此不受 NAT / 共享出口 IP 影响，更接近真实人数。
- **会话**：基于访客 ID + 活跃窗口（默认 30 分钟无新事件则会话结束）划分。
- **页面性能（Core Web Vitals）精度说明**：
  - **FCP / LCP / TTFB / CLS 为真实用户测量（RUM）**：头部汇总取区间 **P75（第 75 分位）**，口径与 Google PageSpeed Insights 的 field data 一致；精度取决于采样量（面板右上角「采样」数 `perf_count`），样本越小、P75 置信区间越宽，建议以足够流量周期的数据为准。
  - **Speed Index 为合成估算值**：浏览器端无法获取逐帧截图，本项目以 FCP / LCP / TTFB 构造「视觉完成度曲线」积分得出，**并非 Lighthouse 实测 Speed Index**，仅作趋势参考，请勿当作绝对值解读（与真实值偏差可达 ±30%~50% 且不可校准）。UI 中该项已标注「(估算)」。
  - **口径偏差提示**：TTFB 仅含 `responseStart − requestStart`，**不含**连接 / TLS / 重定向耗时，故比标准 TTFB 偏小；LCP / CLS 在访客提前离开（未触发最终上报）时可能**偏低**；老版本浏览器 / 部分 Safari 不支持相关 Performance API，相关样本会被自动丢弃，整体样本偏向 Chromium 内核。
  - **头部 P75 与各页面 / 各设备均值口径不同**：头部汇总为 P75，而「各页面 / 各设备」明细表为**算术均值**，二者统计口径不同，数值不可直接横向比较。
- **被软屏蔽占比**：概览 KPI 下方「被软屏蔽」说明行的占比 = `COUNT(events) - COUNT(visible_events)` / 同窗口落库受理事件数。分子是被 `blocked_visitors` 软屏蔽、**仍完整留在 `events` 表**的事件（含机房自动屏蔽与人工手动屏蔽）；分母是同窗口落库受理的事件数（**不限 pageview**）。因此它与上方 PV（仅 pageview）、与面板「已屏蔽访客」的累计去重访客数（不限时间窗口、含人工屏蔽）都不是同一口径。该占比是**下界**：爬虫 UA 由 `is_bot()` 在落库前静默丢弃、本版本未计数，历史与当前均不可得（详见「异常流量标注与软屏蔽」）。

---

## 异常流量标注与软屏蔽

为提升统计信噪比，面板对疑似非真实访客自动标注，且支持**无损软屏蔽**（原始事件保留、可恢复）。

### 运营商（ISP）识别
基于 GeoLite2-ASN 库（需安装 `maxminddb` 并放置 `geoip/GeoLite2-ASN.mmdb`），服务端按访客 IP 解析运营商。内网 / 本地 IP 显示「(内网/本地)」；未装 ASN 库或库缺失时该列留空、不报错。

### 疑似异常访客标注（满足任一即标记）
- **数据中心 / 云主机 / 爬虫托管 ISP**：运营商命中已知 AS 号或组织名关键词（AWS、Google Cloud、Azure、阿里云、腾讯云、华为云、Baidu、Cloudflare、OVH、Vultr、Hetzner、Datacamp、M247、Leaseweb 等；刻意排除 Starlink 等住宅卫星网络以免误伤真实用户）。显示为紫色「疑似数据采集」徽章。
- **单访客浏览量畸高**：该访客 PV ≥ 全部访客 PV 中位数 × 8，且 ≥ 30，且样本 ≥ 5 位访客时命中。显示为橙色「浏览量畸高」徽章。
- 两类条件为「或」关系，可并存；访客页顶部提示分别计数（`suspect_dc_count` / `suspect_highpv_count`）。

> 标注依赖 ISP 解析，须确保 ASN 库已部署并定期更新（`bash update_geoip.sh`），且反向代理已透传真实访客 IP（见「真实 IP 透传」）；若置于隐藏真实 IP 的代理之后，全部流量会被误判为机房网络。

### 软屏蔽（仅排除、可恢复）
在访客 / 实时监控表点该访客的「剔除」，即把其加入 `blocked_visitors`。所有统计经数据库视图 `visible_events` 自动排除其数据，但**原始事件完整保留**，可随时在「站点管理 → 已屏蔽访客」点「恢复」还原。读统计走视图、上报 / 删除等基表操作仍走 `events`，故屏蔽不丢原始数据、可无损还原。

### 看板「被软屏蔽」说明行

概览 KPI 下方新增一行说明：`被软屏蔽 N 次（占落库受理事件 P%）· 去重访客 V 位`，并给出自证等式 `受理 - 可见 = 被屏蔽`。其中：

- 分子 `COUNT(events) - COUNT(visible_events)` 是被 `blocked_visitors` 软屏蔽、**仍完整留在 `events` 表**的事件，含机房自动屏蔽与人工手动屏蔽；分母是同窗口落库受理事件数（不限 pageview），与上方 PV（仅 pageview）、面板「已屏蔽访客」累计去重访客数（不限时间窗口、含人工屏蔽）均不同。完整口径见「指标口径说明」。
- **爬虫 UA 未计数**：命中 `is_bot()` 的爬虫在落库前被静默丢弃，本版本未计数，历史与当前均不可得，因此这个占比是**下界**而非全部屏蔽量（它只反映「已落库后被软屏蔽」的那部分）。
- 未启用 ASN 库时，只影响「新增机房流量不再被自动识别」，历史已屏蔽名单仍生效，本行数值可能因人工屏蔽而非零。

> 生产实测锚点（**全时段 lifetime 示例值，非某个 30 天窗口**）：某实例累计 204,219 条事件中，66,080 条（32.4%）被软屏蔽、可见 138,139 条、被屏蔽访客 34,818 位。该服务在持续接收事件，数字会随时间变化，仅作量级参考。

---

## 隐私与合规

完整清单与运营者检查表见 [PRIVACY.md](PRIVACY.md)。要点：

| 类别 | 采集 / 存储 | 说明 |
|---|---|---|
| 页面行为 | 路径（服务端剥离查询串）、来路 URL（**仅保留 scheme://host/path，剥离 query 与 fragment**）、停留时长、事件类型 | 由第一方 `tracker.js` 上报 |
| 访客标识 | 第一方 Cookie `ssa_visitor`（1 年，跨同主域子域共享）、`ssa_session`（30 分钟滑动） | 随机生成；关闭 Cookie 时退化为 localStorage / 每页新 ID |
| 环境 | User-Agent 仅在内存中用于过滤爬虫并解析设备/浏览器/OS（**原文不落库**）、可选 CWV 性能指标；**不采集界面语言 / 屏幕分辨率** | 用于设备/性能维度统计 |
| 网络 | IP **不入库**：仅在内存中解析国家/城市与运营商（本地 MaxMind 库，不上传第三方），随即丢弃 | 应用数据库无 IP 列 |
| 不采集 | 表单内容、精确 GPS、姓名/邮箱等直接身份信息 | — |

- **合规开关**：默认尊重 Do Not Track / Global Privacy Control；`data-require-consent="true"` 可实现「同意前不上报」；`window.ssaOptOut()` 提供访客退出；HTTPS 下统计 Cookie 自动带 `Secure`。
- **保留与删除**：事件与屏蔽记录按保留期自动清理（默认 720 天，可设 **7–3650** 天）；日志仅记录哈希后的访客标识前 8 位；删除站点会清空该站点全部事件；**数据合规 → 按访客删除数据**（管理员，DSR）可硬删除某访客全部事件与屏蔽记录。
- **CSV 导出（默认关闭，按需开启）**：管理员在「设置中心 → 数据合规」勾选并保存后，访客页 / 概览页出现导出按钮（`/api/export`，支持 `type=visitors|daily`）；关闭时接口返回 403。导出文件带 UTF-8 BOM，并对 `= + - @` 开头单元格做防公式注入处理。`daily` 在多日区间按日汇总（表头 `日期(Date)`），在单日 / ≤48 小时区间按小时分时导出（表头 `时间(Time)`，首列为 `YYYY-MM-DD HH:00`）。
- **反向代理日志**：应用不写访问日志，但 Nginx 等反代会记录 IP + URI；对隐私敏感请在统计域名 vhost 关闭 `access_log`（PRIVACY.md 给出现成片段）。
- **第三方**：不向任何第三方发送数据；GeoIP、ECharts、地图数据全部本地文件；自托管场景无跨境传输。

---

## 常见问题 / 排错

- **面板无站点**：确认目标站已嵌入 `tracker.js` 且有真实访问；F12 看 Network 是否有 `/api/event` 请求（成功返回 200；字段被拒返回 400；令牌失败 403）。
- **事件未入库**：检查 `data/run.log` 或 `data/debug.log`；确认上报 UA 未被误判为爬虫（正常浏览器不会）。
- **图表不显示**：确认 `static/echarts.min.js` 存在且可访问。
- **地域为空**：GeoIP 未启用——确认已 `pip install maxminddb`、已下载 `.mmdb`、且重启了后端。
- **全部访客显示同一 IP / 内网**：反向代理未透传 `X-Forwarded-For`，参照「真实 IP 透传」配置。
- **端口占用**：`sa-console 重启` 会自动按端口定位进程并释放；或 `bash restart.sh`、`lsof -i :8899` / `fuser -k 8899/tcp` 手动释放后重启。

### 数据停留在某天，之后没有新数据
看板数据停在某一日（如只有 7/9、7/10），说明之后 tracker 未成功上报。按序排查：

1. **确认部署代码是「通用部署代码」且已生效**：在 WP 后台确认 `</head>` 前存在那段**动态注入 loader**（以 `<script>(function(){...` 开头），而非旧的直接 `<script src=.../tracker.js>`。旧方式易被缓存插件本地化而失效。
2. **清缓存**：到 WP 缓存插件（WP Rocket / Autoptimize / W3TC 等）点「清空缓存」，避免浏览器 / 服务器返回旧页面与脚本。
3. **用调试模式验证上报**：在 loader 标签上加 `data-debug="true"`，打开浏览器控制台（F12 → Console），正常应看到：
   ```
   [tracker] site=de.example.com endpoint=https://你的分析域名/api/event
   [tracker] POST status 200
   ```
   若 `fetch failed` 或被 CSP / 网络拦截，检查分析域名是否可公网访问、有无跨域 / 防火墙限制。
4. **确认分析服务在跑**：`curl -I http://127.0.0.1:8899/` 应返回 200；`ps aux | grep app.py` 确认进程在运行（或用 `sa-console status`）。
5. 排除上述后仍有缺口，多为某段时间站点无真实访问或当时未部署 tracker，属正常；补部署并清缓存后新访问会实时进入看板。

> 多语言（WPML）子域：只需在「+ 添加站点」填**主域名**（不含 `www`，如 `example.com`），同一段代码粘贴到 `www` / `de` / `fr` 等子域，tracker 自动按 `location.hostname` 上报并归并，勿为每个子域分别添加。

---

## 贡献

欢迎 Issue 与 Pull Request！开发指南见 [CONTRIBUTING.md](CONTRIBUTING.md)。

- 本地开发与运行**只需 Python 标准库**，无需额外环境；仅启用 GeoIP 时才需 `pip install maxminddb`。
- 提交前请确认 `python3 app.py` 可正常启动、面板可打开。
- 代码风格保持与现有单文件 `app.py` / `index.html` 一致（零外部依赖优先）。

> **发版与镜像维护**：`sha256sums.txt` 必须在所有代码定稿之后、`git tag` 之前生成并提交进 tag 树，否则 tag 的 raw 地址 404、线上校验会永久降级为告警；Gitee 分支同步有严格约束，禁止把 `main` 直接推到 Gitee 的 `main`。完整发布顺序、校验方式与推送规则见 [CONTRIBUTING.md](CONTRIBUTING.md) 的「发布与维护」章节。

---

## 许可证

本项目以 [MIT License](LICENSE) 开源——可自由使用、修改、分发，但**不提供担保**，作者不对使用后果负责。请在分发时保留版权与许可声明。
