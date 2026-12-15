export function renderStatusPage(params: {
  activeTunnels: number
  maxActiveTunnels: number
  idleReclaimDays: number
  tunnelRootDomain: string
}): string {
  const { activeTunnels, maxActiveTunnels, idleReclaimDays, tunnelRootDomain } = params
  return `<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>Subtext Connect · 云端伴读服务</title>
  <style>
    :root { color-scheme: light dark; --bg: #f6f3ec; --card: #fffdf8; --ink: #1e2421; --muted: #5c6661; --accent: #2e6f5e; --border: #ded8cc; }
    @media (prefers-color-scheme: dark) {
      :root { --bg: #141817; --card: #1c2220; --ink: #ebe7df; --muted: #a2aba6; --accent: #52a992; --border: #2c3532; }
    }
    * { box-sizing: border-box; }
    body { margin: 0; min-height: 100dvh; display: grid; place-items: center; padding: 24px; background: var(--bg); color: var(--ink); font: 15px/1.6 -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif; }
    main { width: min(100%, 460px); padding: 28px; border-radius: 20px; background: var(--card); border: 1px solid var(--border); box-shadow: 0 12px 32px rgba(0,0,0,.06); }
    h1 { margin: 0 0 8px; font-size: 22px; }
    p { margin: 8px 0; color: var(--muted); }
    .meter { margin: 18px 0; padding: 14px 16px; border-radius: 12px; border: 1px solid var(--border); display: flex; justify-content: space-between; align-items: baseline; }
    .meter strong { font-size: 20px; color: var(--accent); font-family: ui-monospace, SFMono-Regular, monospace; }
    code { padding: 2px 6px; border-radius: 6px; background: rgba(127,127,127,.14); font-family: ui-monospace, SFMono-Regular, monospace; font-size: 13px; }
  </style>
</head>
<body>
  <main>
    <h1>Subtext Connect</h1>
    <p>为 Subtext 桌面端提供零配置 HTTPS 远程伴读隧道。藏书、批注与 AI 分析均保留在用户自己的电脑上。</p>
    <div class="meter">
      <span>当前在线隧道槽位</span>
      <strong>${activeTunnels} / ${maxActiveTunnels}</strong>
    </div>
    <p>使用方法：在桌面端 Subtext 打开「个人伴读网关」，选择「云端一键伴读」并填入本服务地址，点击开启即可获得固定 <code>*.${escapeHtml(tunnelRootDomain)}</code> 链接。</p>
    <p>主动关闭云端伴读或连续 ${idleReclaimDays} 天未收到桌面端心跳后，系统会回收隧道和 DNS 记录。重新开启后，原链接将在 DNS 恢复解析后可用。</p>
  </main>
</body>
</html>`
}

export function renderOfflineCompanionPage(hostname: string, isReclaimed: boolean): string {
  const title = isReclaimed ? '桌面端当前处于休眠状态' : '暂时无法连接到电脑上的 Subtext'
  const detail = isReclaimed
    ? '该伴读链接的隧道已回收。桌面端重新开启云端伴读后会恢复原地址，部分网络需要等待 DNS 缓存刷新。'
    : '你的电脑可能已关机、休眠或关闭了 Subtext 桌面端。请确认电脑处于联网状态并已开启「个人伴读网关」。'

  return `<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>${title} · Subtext 伴读</title>
  <style>
    :root { color-scheme: light dark; --bg: #f6f3ec; --card: #fffdf8; --ink: #1e2421; --muted: #5c6661; --accent: #2e6f5e; --border: #ded8cc; }
    @media (prefers-color-scheme: dark) {
      :root { --bg: #141817; --card: #1c2220; --ink: #ebe7df; --muted: #a2aba6; --accent: #52a992; --border: #2c3532; }
    }
    * { box-sizing: border-box; }
    body { margin: 0; min-height: 100dvh; display: grid; place-items: center; padding: 24px; background: var(--bg); color: var(--ink); font: 15px/1.6 -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif; }
    main { width: min(100%, 410px); padding: 28px; border-radius: 20px; background: var(--card); border: 1px solid var(--border); box-shadow: 0 12px 32px rgba(0,0,0,.06); text-align: center; }
    h1 { margin: 0 0 10px; font-size: 20px; }
    p { margin: 10px 0; color: var(--muted); text-align: left; }
    .host { display: inline-block; margin: 6px 0 14px; padding: 4px 10px; border-radius: 999px; border: 1px solid var(--border); font: 12px ui-monospace, SFMono-Regular, monospace; color: var(--muted); }
    button { margin-top: 12px; width: 100%; height: 42px; border: 0; border-radius: 10px; background: var(--accent); color: #fff; font: 600 15px inherit; cursor: pointer; }
    button:active { opacity: .88; }
  </style>
</head>
<body>
  <main>
    <h1>${title}</h1>
    <div class="host">${escapeHtml(hostname)}</div>
    <p>${detail}</p>
    <button type="button" onclick="location.reload()">重新检查连接</button>
  </main>
</body>
</html>`
}

function escapeHtml(input: string): string {
  return input
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;')
}
