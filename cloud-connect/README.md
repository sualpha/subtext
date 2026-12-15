# Subtext Cloud Connect（类 T3 Connect 免注册云端控制面）

这是一个跑在 **Cloudflare Workers + D1 + Cron Triggers** 上的轻量控制面，用来管理 Cloudflare Named Tunnel 槽位（默认按单个新免费域名 200 条 DNS 上限设为 **180 活跃槽位 + 3 天闲置自动回收**，账号本身最多支持 1,000 条免费隧道），让 Subtext 用户无需注册账号、无需买域名，在桌面端一键开启 HTTPS 手机远程伴读。

## 工作原理

1. **免注册一键开通**：Subtext 桌面端在应用配置目录的 `0600` 本地密钥文件（`companion-secrets.json`）中生成并保存本机专属密钥（避免触发 macOS 钥匙串弹窗），请求 `POST /api/v1/connect/activate` 领取一个**永久固定**的子域名（例如 `https://r-7k3m9p2x.example.com`）与 Cloudflare Tunnel Token。
2. **零中继带宽账单**：本 Worker 只做控制面（隧道分配、DNS 更新、心跳和回收），所有书库与 AI 流式流量直接走 Cloudflare 边缘隧道到用户电脑的 `127.0.0.1:17890`。
3. **回收闲置隧道和 DNS 记录**
   - 默认单免费域名软上限为 `MAX_ACTIVE_TUNNELS = 180`（适配 Cloudflare 新免费域名 200 条 DNS 记录上限并预留 20 条缓冲）。每台活跃主机占用 1 条隧道与 1 条 DNS 记录。
   - 用户主动关闭云端伴读或连续 `IDLE_RECLAIM_DAYS`（默认 3 天）未发送心跳时，控制面删除隧道和对应的 DNS 记录，并在 D1 保留固定子域名。每小时的巡检也会清理旧版本留下的离线占位记录与过期限流记录。
   - 再次开启云端伴读时，控制面为原地址新建隧道和 CNAME。手机可以继续使用原链接和已缓存的内容。DNS 记录重建后，部分网络需要等缓存刷新才能恢复访问。
4. **安全隔离**：子域名直接回源到用户本机的 `companion_gateway`，继续强制执行 6 位一次性配对码、设备上限、`HttpOnly; Secure; SameSite=Strict` 会话 Cookie 与严格 `Host/Origin` 校验。

## 5 分钟部署指南

你需要一个在 Cloudflare 上已启用的域名（如 `example.com`），以及 Node.js 22.13 或更高版本。

### 1. 创建 Cloudflare API Token

前往 Cloudflare Dashboard → **My Profile → API Tokens → Create Token**，选择自定义 Token 并授予以下 2 项权限：
- `Account` → **Cloudflare Tunnel** → `Edit`
- `Zone` → **DNS** → `Edit`（限定到你的伴读域名所在 Zone）

### 2. 初始化依赖与 D1 数据库

```sh
cd cloud-connect
npm install
npx wrangler login
npx wrangler d1 create subtext-connect
```

复制 `wrangler.toml.example` 为 `wrangler.toml`，填入刚才创建的 `database_id`，以及你的：
- `TUNNEL_ROOT_DOMAIN` 填区域根域（例如 `example.com`），以便 Cloudflare Universal SSL 覆盖分配的一级子域名。使用 `read.example.com` 会生成多级子域名，需要另配边缘证书。
- `account_id` 和 `CF_ACCOUNT_ID` 填同一个 Cloudflare 账号 ID。
- `CF_ZONE_ID`
- `[[routes]]` 的 `pattern` 填一个可用的一级子域名（例如 `connect.example.com`），保留 `custom_domain = true`。部署时 Cloudflare 自动创建控制面的 DNS 记录和证书。伴读域名由 Worker 在激活时创建，阅读、AI 流式输出和文件上传直接走对应的 Cloudflare Tunnel。

### 3. 执行建表、写入密钥并上线

```sh
npm run db:migrate:remote
# 可选：若只想给持有邀请码的人使用，先设置邀请码：
# npx wrangler secret put INVITE_CODE
npx wrangler secret put CF_API_TOKEN
npm run deploy
```

上线后访问 `https://connect.example.com` 即可看到在线槽位状态页。桌面端默认内置 `https://connect.cloudyi.tech`，如需指向自己部署的实例，可在编译桌面端前通过环境变量 `SUBTEXT_CONNECT_URL=https://connect.example.com` 覆盖。

## 本地验证

```sh
cd cloud-connect
npm install
npm run typecheck
npm test
```
