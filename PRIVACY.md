# 隐私与数据处理说明（Privacy & Data Processing）

适用版本：v1.9.7 起 ｜ 适用对象：部署本工具的站点运营者（自托管），以及被统计网站的访客。

本工具是**自托管**软件：数据保存在运营者自己的服务器（SQLite 文件）里，本项目不运营任何云端服务、**不向第三方发送任何数据**。

---

## 1. 采集的数据

| 类别 | 字段（服务端落库） | 来源 / 说明 |
|---|---|---|
| 页面行为 | `site`、`path`（服务端剥离 `?查询串`/`#片段`，最长 300 字）、`ref`（**仅保留 scheme://host/path**，剥离 query 与 fragment，最长 300 字）、`type`（pageview / pagehide / perf）、`duration`（秒，单页 ≤1800）、`ts` | 第一方 `tracker.js` 上报 |
| 访客标识 | `visitor`、`session`（随机 ID，字符集 `[A-Za-z0-9._~-]`） | 第一方 Cookie：`ssa_visitor`（1 年）、`ssa_session`（30 分钟滑动） |
| 环境 | `device` / `browser` / `os`（服务端解析）；`ua` 原文**不再入库**（仅在内存中用于爬虫过滤与解析）；**不采集 `lang`、`screen`** | 用于设备/浏览器/操作系统分布 |
| 性能（可选） | `meta` JSON：FCP / LCP / TTFB / CLS / Speed Index（估算） | Core Web Vitals 趋势 |
| 网络 | **不存 IP**。IP 仅在内存中用于解析：`country_code`、`country_name`、`city`、`isp`、`asn` | 本地 MaxMind GeoLite2（City / ASN）库，**无任何外部请求**；解析后即丢弃 |
| 不采集 | 表单内容、精确 GPS、姓名 / 邮箱 / 电话等直接身份信息 | — |

> 说明：`visitor` 是随机生成的假名标识符（不与账号、邮箱等绑定），但配合 1 年有效期 + 城市/运营商等，在法域上可能仍属「个人信息 / 个人数据」——请按假名化个人信息对待。

> 历史数据：v1.9.7 起启动时会对旧数据做一次最小化清洗（清空 `ua` / `lang` / `screen`，剥离 `ref` 的 query 与 fragment）；此前的数据库备份/归档里仍可能保留旧值，请按保留期一并清理。

## 2. Cookie / 本地存储

| 名称 | 类型 | 用途 | 有效期 | 属性 |
|---|---|---|---|---|
| `ssa_visitor` | 第一方 Cookie（UA 客户端 JS 写入） | 匿名访客 ID，跨同主域子域共享 | 1 年 | `Path=/; SameSite=Lax`；HTTPS 下 `Secure`；非 HttpOnly（需 JS 读取） |
| `ssa_session` | 第一方 Cookie | 会话 ID（30 分钟无新页面即新会话） | 30 分钟滑动 | 同上 |
| `ssa_optout` | 第一方 Cookie | 访客退出标记（存在即不采集） | 1 年 | 同上 |
| `sid` | 第一方 Cookie（仅后台登录） | 看板登录会话 | 7 天 | `HttpOnly; SameSite=Lax`；HTTPS 下 `Secure` |

- 浏览器禁用 Cookie 时，tracker 回退为 `localStorage` / 每页新 ID（UV 会偏高），不会阻断页面。
- v1.9.7 起**不再读取**屏幕分辨率与界面语言，也不读取任何设备权限（摄像头/定位等）。

## 3. 访客的隐私信号与退出

| 机制 | 行为 |
|---|---|
| Do Not Track（`navigator.doNotTrack` / `window.doNotTrack`） | **默认尊重**：命中即不采集、不写 Cookie |
| Global Privacy Control（`navigator.globalPrivacyControl === true`） | **默认尊重** |
| （如需关闭上述尊重） | 给 script 标签显式加 `data-respect-dnt="false"` |
| 访客退出 | 站点隐私页给出「退出访问统计」链接：`<a href="#" onclick="window.ssaOptOut(); return false;">退出访问统计</a>`；撤销用 `window.ssaOptIn()` |
| 同意门控（可选） | `<script src=".../tracker.js" data-endpoint="..." data-require-consent="true">`：只有页面把 `window.ssaConsent = true` 后才上报（未同意前不写任何统计 Cookie） |

CMP 接入示意（接受后再放行）：

```html
<script>
  // 例：在 Cookie 同意工具的「接受」回调里调用
  function onAnalyticsConsentAccepted() {
    if (window.ssaConsent === true) return;
    window.ssaConsent = true;
    if (!document.querySelector('script[data-sa-loader]')) {
      var s = document.createElement('script');
      s.src = 'https://你的分析域名/tracker.js';
      s.defer = true;
      s.setAttribute('data-sa-loader', '1');
      s.setAttribute('data-endpoint', 'https://你的分析域名/api/event');
      s.setAttribute('data-require-consent', 'true');
      document.head.appendChild(s);
    }
  }
  if (window.ssaConsent !== true) {
    window.ssaConsent = true;
    var s = document.createElement('script');
    s.src = 'https://你的分析域名/tracker.js';
    s.defer = true;
    s.setAttribute('data-sa-loader', '1');
    s.setAttribute('data-endpoint', 'https://你的分析域名/api/event');
    s.setAttribute('data-require-consent', 'true');
    document.head.appendChild(s);
  }
</script>
```

或更简单：在用户同意后才由你的同意工具动态插入通常的 loader 片段即可。

## 4. 保留期与删除

- **自动清理**：事件（`events`）与屏蔽记录（`blocked_visitors`）按「数据保留期」定期清理（启动时 + 每 6 小时），默认 **720 天**，可在面板设置 **7–3650 天**（服务端强制范围）。
- **日志**：`data/debug.log` 只写哈希后的访客标识前 8 位（不可还原），并按 10MB 轮转（最多保留 `.1` 一份）；`data/app.log` 建议用 `logrotate` 轮转（见 `deploy/logrotate.d/site_analytics`）。
- **反向代理日志**：应用自身不写访问日志，但 Nginx/宝塔默认会记录每个请求的 `$remote_addr`、URI、User-Agent——这会留下 IP 与上报参数。**若要做「不存 IP」的承诺，请在统计域名 vhost 关闭或脱敏 access log**：

  ```nginx
  # 方案 A：直接关闭该站点的访问日志（最干净）
  access_log off;

  # 方案 B：保留日志但去掉 IP / 完整 URL / UA（需在 http{} 定义 log_format）
  # log_format sa_private '$time_iso8601 "$request_method $uri $status" $body_bytes_sent';
  # access_log /www/wwwlogs/sa_private.log sa_private;
  ```

- **删除站点**：面板「站点管理 → 删除」会清空该站点的全部事件（不可恢复，先备份 `data/events.db`）。
- **按访客删除（数据主体请求 / DSR）**：
  - 面板入口：站点管理 →「⑥ 数据合规」→ 输入完整访客 ID →「删除该访客数据」（管理员、需二次确认）。对应接口 `POST /api/admin/delete-visitor {"visitor":"..."}`，会**硬删除该访客在全部站点的 `events` 与 `blocked_visitors` 记录**（不可恢复，统计缓存随即失效）。
  - 操作前建议先备份数据库（WAL 模式下用 `sqlite3 ... ".backup ..."`，或直接备份整个 `data/`）。
  - 手工兜底（面板不可用时）：

    ```bash
    sqlite3 /opt/site_analytics/data/events.db "DELETE FROM events WHERE visitor='<VISITOR_ID>'; DELETE FROM blocked_visitors WHERE visitor='<VISITOR_ID>';"
    ```
- **数据导出（可携带权 / CSV 导出）**：
  - **默认关闭，按需开启**：管理员在「站点管理 → ⑥ 数据合规」勾选「启用 CSV 导出」并保存后，访客页出现「导出 CSV」（访客明细）、概览页出现「导出日汇总 CSV」；接口 `GET /api/export?site=&range=&type=visitors|daily`（管理员；开关关闭时返回 403）。
  - 访客明细列：访客 ID、站点、首次/最近访问、PV、访问页数、停留秒、设备、浏览器、系统、国家/地区、城市、运营商、ASN、来路页、落地页、潜在目标访客、疑似异常。
  - 文件为 UTF-8（带 BOM），对 `= + - @` 开头的单元格做防公式注入；按访客手工导出示例：`sqlite3 -header -csv ... "SELECT ts,type,site,path,ref,duration,device,browser,os,country_code,city,isp,asn FROM events WHERE visitor='<VISITOR_ID>';"`。

## 5. 第三方、跨境与安全

- **第三方**：无。ECharts、世界地图 GeoJSON、ISO3166 数据、GeoIP 库（GeoLite2）全部为本地文件；页面不加载外部字体/CDN/脚本。
- **跨境**：自托管部署下数据只存在运营者服务器；如服务器位于境外，由运营者自行评估。
- **安全措施**：后台需账号登录（PBKDF2-SHA256 10 万轮 + 每用户盐，会话 7 天、HttpOnly Cookie，生产建议仅经 HTTPS 反向代理暴露）；支持 admin / viewer 两级权限；默认关闭自助注册；应用以低权限系统用户运行并启用 systemd 沙箱。漏洞请按 [SECURITY.md](SECURITY.md) 私下报告。

## 6. 运营者上线检查清单

- [ ] 用 `sa-console` / 面板设置保留期（建议按业务需要取最小合理值，非必要不设 720 天）。
- [ ] 需要报表时再在「数据合规」开启 CSV 导出（默认关闭）；不需要时保持关闭。
- [ ] 统计域名的 Nginx vhost：`access_log off;`（或脱敏格式），并配置日志轮转。
- [ ] 安装 `deploy/logrotate.d/site_analytics` 并确认 `data/*.log` 有轮转。
- [ ] 面向 EU/UK 等需要同意的地区：给埋点加 `data-require-consent="true"` 并接入 CMP；或至少确认 DNT/GPC 默认尊重未被关闭。
- [ ] 在网站隐私政策中披露：使用自建访问统计、采集上表所列字段、Cookie 用途与有效期、保留期、退出方式（`ssaOptOut`）与联系方式。
- [ ] 定期备份 `data/events.db`；备份文件同样受保留期约束。

隐私政策披露样例（中文）：

> 本站使用自托管的网站访问统计工具，用于了解页面访问量与内容效果。该工具会写入第一方 Cookie（`ssa_visitor`、`ssa_session`，用于区分访客与会话），并记录访问路径、来源页（仅域名与路径）、停留时长、浏览器/设备/操作系统信息与基于 IP 解析出的城市/运营商（不存储 IP 原文，也不采集界面语言与屏幕分辨率）。数据仅保存在本站服务器，不向第三方提供。你可通过[退出访问统计](#) 停止被统计。数据保留期 X 天，逾期自动删除。

---

*本说明随版本更新；如与实际部署配置不一致，以实际配置为准，并欢迎提交 PR 修正。*
