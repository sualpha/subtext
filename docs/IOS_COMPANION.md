# iPhone 伴读

Subtext 伴读在 iPhone Safari 中运行，也可以从主屏幕独立打开。书库、原文快照和正式研究保存在运行 Subtext 的电脑上。手机按需读取原文，并把书签、批注和阅读位置同步回相同快照。

如需快速查看手机配对、添加到主屏幕与常见排查，可直接查看 [iPhone 伴读配对与使用](IOS_COMPANION_PAIRING.md)。

## 初次连接

Subtext 的「个人伴读网关」支持三种连接方式，可在弹窗顶部自由切换：

### 方式一：局域网直连（Direct LAN，最快捷）

1. 确保手机与电脑连在同一个 Wi-Fi / 局域网中。
2. 在桌面端书库底部点击手机图标「个人伴读网关」，选择「**局域网直连**」，点击「开启局域网伴读」（Windows 若弹出防火墙提示，请允许专用网络访问）。
3. 桌面端会自动探测局域网地址（例如 `http://192.168.1.23:17890`）并生成一次性配对二维码与六位配对码，直接用手机扫码即可连接。

### 方式二：云端一键伴读（Subtext Connect，推荐外网使用）

适合出门在外用 4G/5G 随时远程续读，支持 iOS「添加到主屏幕」与离线缓存：

1. 在「个人伴读网关」选择「**云端一键伴读**」，界面会自动显示当前「云端剩余槽位」并提供「刷新」按钮；若剩余槽位为 `0`，会暂停新配对，可稍后刷新重试或改用局域网直连 / 自定义域名。直接点击「开启云端伴读」（内置官方服务 `https://connect.cloudyi.tech`，无需注册账号或购买域名）。
2. 桌面端会自动检查并在需要时下载官方 `cloudflared` 到应用数据目录，自动申请固定专属 HTTPS 域名并拉起加密隧道（仅转发回环地址 `127.0.0.1:17890`）。
3. 连续 3 天未收到桌面端心跳时会自动释放云端槽位与 DNS 记录，下次打开桌面端将沿用原固定网址秒级冷启动恢复。
4. 隧道在线后，用手机 Safari 扫码或输入六位配对码即可完成连接；在 Safari 中选择「分享 → 添加到主屏幕」即可像原生 App 一样使用。

### 方式三：自定义域名（高级）

1. 在「个人伴读网关」选择「**自定义域名**」，默认回环地址为 `http://127.0.0.1:17890`。可在网关关闭时改用其他端口。
2. 如需从 iPhone 访问，先按下文设置 Cloudflare Tunnel 和 Access（或 Tailscale Funnel / Caddy / frp），再将完整的 HTTPS 地址填入「自定义伴读 HTTPS 地址」，开启网关。
3. 用 Safari 打开该地址并完成访问验证。在桌面点击「生成新配对码」，输入显示的六位数字，或扫描配对二维码。配对码五分钟有效，只能用一次。
4. 在 Safari 中选择「分享 → 添加到主屏幕」。首次从主屏幕启动时，若 iOS 使用独立的登录状态，请在新窗口完成验证，并从桌面生成一个新配对码。

网关默认关闭。首次开启后，Subtext 会记住设置并在每次启动时恢复网关。隧道在线时，已配对的手机会自动重连。电脑需要保持开机并运行 Subtext，手机才能访问尚未缓存的正文、发起 AI 任务或上传文件。macOS 端网关默认开启「伴读在线时防止 Mac 空闲休眠（允许熄屏）」（托管系统 `caffeinate -i -s -w`，无需管理员权限）；MacBook 合盖仍受系统限制会休眠，外出可保持开盖熄屏或插电配合 [MacMiniMode](https://github.com/Pama-Lee/MacMiniMode) 使用。

云端一键伴读回收闲置隧道时也会释放 DNS 记录。桌面端重新开启后会恢复原地址，手机再次访问时可能需要等 DNS 缓存刷新。

### 设置设备配对有效期

在桌面「个人伴读网关」填写「设备配对有效期（天）」。默认 30 天，可填写 1–365 天。网关已启用时，点击「保存有效期」即可。尚未启用时，开启网关会一并保存。

有效期从设备下次配对成功起算。已有配对按原到期时间结束。想让当前手机使用新时长，可以在原浏览器的新标签页打开桌面生成的新配对链接。浏览器仍保留原凭据时，重新配对会替换该设备的原配对。手动关闭网关或点击「撤销所有设备」可提前结束配对。

如果从尚未保存设备配对的早期版本升级，请在新版中配对一次。已添加到 iPhone 主屏幕的旧图标如果仍有黑边，可以在待同步内容上传后移除它，再用 Safari 添加一次。

## 手机上的阅读与研究

- 首次在手机打开伴读时会自动弹出「手机伴读操作指引」，之后可随时在书库顶栏「?」或「阅读设置」中重新查看。
- 在滚动模式下支持左右滑动切段/切章（长章优先切段避免跳读）；滑走后再向反方向滑回会自动回到上次阅读位置。在翻页模式下左右滑动直接翻页。
- 阅读时轻点屏幕任意非交互区域，顶部工具栏与底部「书库 · 精读 · AI 研究」会同步浮现；再次轻点、上下滑动、翻页或 4.5 秒无操作后自动隐藏，正文零跳动。也可从底部短横条轻点或上拉唤出。
- 双击精读页工具栏的空白处或正文两侧留白，可切换全屏阅读。也可以点工具栏的全屏按钮。全屏时会收起底部导航，保留目录和退出按钮。
- 长按划选正文后，屏幕底部浮出双层操作栏：上排「复制 · 查词 · 百科 · AI 语境 · 批注 · 更多」等宽整齐排列（点击「百科」直接检索免 Key 公开百科，不再二次弹窗），下排支持「高亮 · 直线 · 波浪线」三种样式与五色一键标注；打开批注气泡时输入框固定在顶部安全区下方，不被软键盘遮挡。
- 手机横竖屏切换时自动按原文码点锚定当前阅读位置（滚动与翻页模式均适用），误旋转再转回竖屏不丢失进度；支持网页屏幕方向锁定的移动浏览器会在「阅读设置」中显示「屏幕方向锁定」，iPhone / Safari 因系统限制不显示该选项，如需锁定竖屏请从右上角下滑控制中心开启系统「竖排方向锁定」。
- 「AI 研究」打开对话、主题导图和原文搜索。点击已核验证据会合上抽屉并定位到来源快照。
- 通过书库的「导入文档」上传 TXT、Markdown 或无 DRM EPUB。单个上传文件最多 256 MiB。EPUB 仍按原有安全规则限制解包与正文体积。确认预览后，电脑创建或复用原文快照。
- 字号、行距、版心和主题保存在手机浏览器。桌面端 AI 配置用于手机发起的模型任务，继续遵守现有的发送确认和证据复核。
- 缓存覆盖最近阅读的原文页、当前书目和目录、已读取的批注。连接时会预取后续四页。断线后，可以继续阅读这些页、记录位置和添加批注草稿。
- 重新连接时，离线的进度与批注会同步。若手机和电脑分别更新了进度，手机会提供「使用电脑位置」和「保留手机位置」。尚未同步成功的草稿保留在当前设备，连接后可重试。
- 浏览器或 iOS 清理网站数据会删除设备上的缓存和未同步草稿。可以在 Safari 的网站数据设置中手动清除缓存。

## 配置 Cloudflare Tunnel 与 Access

以下命令在 Subtext 项目目录运行。将示例域名替换成你管理的域名。

1. 安装并登录 `cloudflared`。

   ```sh
   brew install cloudflared
   cloudflared tunnel login
   ```

2. 在 Cloudflare Zero Trust 的 Access 中为伴读域名创建 **Self-hosted** 应用。创建只允许自己邮箱的 **Allow** 策略，按需设置登录期限，并复制 **Application Audience (AUD)**。团队名是 `团队名.cloudflareaccess.com` 中的前缀。[保护私有 Web 应用](https://developers.cloudflare.com/cloudflare-one/setup/secure-private-apps/private-web-app/)

3. 运行配置脚本。它创建或复用 `subtext-home` 命名隧道，登记 DNS，写入独立的 `~/.cloudflared/subtext.json`。隧道只转发到回环地址，并校验 Access JWT。[本地管理隧道](https://developers.cloudflare.com/tunnel/features/locally-managed-tunnels/create-local-tunnel/) · [Cloudflare 源站参数](https://developers.cloudflare.com/tunnel/reference/origin-parameters/#access-settings)

   ```sh
   node scripts/companion-tunnel.mjs setup read.example.com 你的团队名 你的AccessAUD
   ```

   如已在 Subtext 修改网关端口，把端口作为最后一个参数传入。脚本调用 DNS 路由命令时采用 Cloudflare 的默认保护，遇到冲突会报错。生成的配置和隧道凭据保存在项目目录外。

4. 在桌面端开启「个人伴读网关」，填写同一个 HTTPS 地址和端口。运行检查后，在终端前台启动隧道。

   ```sh
   node scripts/companion-tunnel.mjs check
   node scripts/companion-tunnel.mjs run
   ```

   `check` 验证配置并用公开域名测试回环网关。`run` 同样会先检查，按 Ctrl+C 停止隧道。平时启动只需执行 `run`。

5. 在 iPhone Safari 打开 HTTPS 地址并完成 Access 验证和 Subtext 配对。命名隧道支持实时 SSE。Cloudflare Quick Tunnel 缺少这项支持。[Quick Tunnel 限制](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/#limitations)

### 修改 Cloudflare Access 会话时长

通过伴读 HTTPS 地址访问时，Cloudflare Access 会先检查登录状态，随后 Subtext 会检查设备配对。Access 登录过期后，重新完成邮箱验证即可继续使用有效的 Subtext 配对。

1. 打开 Cloudflare Zero Trust 控制台，进入「访问控制 → 策略」。
2. 找到伴读应用使用的邮箱 **Allow** 策略，点击「编辑」。
3. 在「策略会话持续时间」选择所需时长，例如 **24 小时**、**1 周**或**自定义时长**，再点击「保存策略」。

如果策略选择「与应用程序会话持续时间相同」，可以在「访问控制 → 应用程序」编辑伴读应用的「会话持续时间」。上述选项设置 Access 会话的时长。应用会话到期时，如果全局身份会话仍有效且仍符合策略，Cloudflare 可以自动续发应用会话。需要重新验证邮箱时，在登录页请求新验证码。邮件验证码从请求起 10 分钟内有效，只能使用一次。[Cloudflare 会话管理](https://developers.cloudflare.com/cloudflare-one/access-controls/access-settings/session-management/) · [邮件验证码](https://developers.cloudflare.com/cloudflare-one/integrations/identity-providers/one-time-pin/)

### 本机验证

在开发环境先运行 `npm run build` 生成网关使用的前端产物，再运行 `npm run desktop:dev`。桌面端开启网关后，可在同一台电脑的浏览器打开 `http://127.0.0.1:17890` 验证配对、导入和阅读。用窄屏视口查看手机布局。用 iPhone 验证时需使用实际的 HTTPS 地址。
