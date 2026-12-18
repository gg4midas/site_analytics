# 安全策略（Security Policy）

## 支持的版本

只对最新发布的最新主版本（当前 `v1.9.x`）提供安全修复；旧版本请升级。

## 报告漏洞

请**不要**在公开 Issue 中披露安全漏洞。请使用 GitHub 的私密漏洞报告通道：

- 打开本仓库 **Security → Advisories → Report a vulnerability**
  （https://github.com/gg4midas/site_analytics/security/advisories/new）

报告中请尽量包含：

1. 影响版本 / commit、部署方式（systemd / 反向代理 / 是否开启注册等）；
2. 可复现步骤或 PoC（请求样例 / 脚本）；
3. 影响范围与可能的利用链；
4. 如方便，给出修复建议。

我们会在 48 小时内确认收到，并在评估后同步修复与致谢（如你愿意署名）。

## 范围

欢迎报告的问题（示例）：

- 认证 / 会话 / 权限绕过（admin / viewer 边界、CSRF、会话失效）；
- 注入类：XSS、SQL 注入、路径穿越、SSRF；
- 敏感信息泄露（令牌、密码哈希、密钥、错误栈中不应暴露的数据）；
- 反代场景下 IP/限流绕过（X-Forwarded-For 伪造、可信代理配置错误）；
- 数据完整性：未授权写入 / 删除 / 屏蔽访客数据；
- 采集端 `tracker.js` 的跨站脚本注入或数据污染。

不在范围（示例）：

- 需要物理接触服务器 / 已拥有管理员账号的操作；
- 依赖过期浏览器或用户自行改坏配置的理论问题；
- 拒绝服务（除极低成本即可远程触发且无鉴权的明确问题外，欢迎一并告知但不保证修复节奏）；
- 自动扫描器输出的通用最佳实践建议（欢迎普通 Issue 提交）。

## 部署方安全建议

- 仅通过 HTTPS 反向代理对外暴露，应用只监听 `127.0.0.1`；
- 反代传递 `X-Forwarded-For $remote_addr`（覆盖，不要追加）和 `X-Forwarded-Proto $scheme`；
- 生产设置 `SA_TRUSTED_PROXIES` 仅含反代地址；用 `--create-admin` 预建管理员，勿长期开启 `SA_ALLOW_REGISTER`；
- 定期备份 `data/`；关注 Release 安全说明并升级；
- 保密性相关材料（`data/`、数据库、环境变量）不要在 Issue 里贴出。

感谢你帮助这个项目变得更安全。
