import { CloudflareApiError, CloudflareTunnelProvider } from './cloudflare.ts'
import { renderOfflineCompanionPage, renderStatusPage } from './pages.ts'
import { ConnectService, ServiceError } from './service.ts'
import { D1HostStore } from './store.ts'
import type { ConnectConfig, Env } from './types.ts'

function loadConfig(env: Env): ConnectConfig {
  const maxActiveTunnels = clampInt(env.MAX_ACTIVE_TUNNELS, 180, 1, 1000)
  const idleReclaimDays = clampInt(env.IDLE_RECLAIM_DAYS, 3, 1, 90)
  const heartbeatIntervalSec = clampInt(env.HEARTBEAT_INTERVAL_SEC, 900, 60, 3600)
  const tunnelRootDomain = (env.TUNNEL_ROOT_DOMAIN || '').trim().toLowerCase().replace(/^\.+|\.+$/g, '')
  if (!tunnelRootDomain) {
    throw new ServiceError(500, 'misconfigured', '服务端未配置 TUNNEL_ROOT_DOMAIN。')
  }
  return {
    tunnelRootDomain,
    maxActiveTunnels,
    idleReclaimDays,
    idleReclaimMs: idleReclaimDays * 24 * 60 * 60 * 1000,
    heartbeatIntervalSec,
    inviteCode: env.INVITE_CODE?.trim() || undefined,
  }
}

function clampInt(raw: string | undefined, fallback: number, min: number, max: number): number {
  const parsed = Number.parseInt(raw ?? '', 10)
  if (!Number.isFinite(parsed)) return fallback
  return Math.min(max, Math.max(min, parsed))
}

function buildService(env: Env): { service: ConnectService; store: D1HostStore; config: ConnectConfig } {
  const config = loadConfig(env)
  if (!env.CF_ACCOUNT_ID || !env.CF_ZONE_ID || !env.CF_API_TOKEN) {
    throw new ServiceError(500, 'misconfigured', '服务端缺少 Cloudflare API 凭据配置。')
  }
  const store = new D1HostStore(env.DB)
  const provider = new CloudflareTunnelProvider(env.CF_ACCOUNT_ID, env.CF_ZONE_ID, env.CF_API_TOKEN)
  return { service: new ConnectService(store, provider, config), store, config }
}

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      'Content-Type': 'application/json; charset=utf-8',
      'Cache-Control': 'no-store',
    },
  })
}

function htmlResponse(status: number, html: string): Response {
  return new Response(html, {
    status,
    headers: {
      'Content-Type': 'text/html; charset=utf-8',
      'Cache-Control': 'no-store',
      'X-Robots-Tag': 'noindex, nofollow',
    },
  })
}

function extractBearer(request: Request): string {
  const header = request.headers.get('Authorization') || ''
  const match = header.match(/^Bearer\s+(.+)$/i)
  return match?.[1]?.trim() ?? ''
}

async function readJson<T>(request: Request): Promise<T> {
  try {
    return (await request.json()) as T
  } catch {
    throw new ServiceError(400, 'invalid_json', '请求体必须是有效的 JSON。')
  }
}

async function handleSubdomainFallback(request: Request, env: Env, hostname: string): Promise<Response> {
  const store = new D1HostStore(env.DB)
  const row = await store.getBySubdomain(hostname)
  const url = new URL(request.url)
  const isApi = url.pathname.startsWith('/api/')

  if (row && row.status === 'active') {
    try {
      const upstream = await fetch(request)
      if (upstream.status !== 530 && upstream.status !== 502) {
        return upstream
      }
    } catch {
      // 上游隧道不可达，回落到离线提示
    }
    if (isApi) {
      return jsonResponse(503, { status: 'failure', code: 'host_offline', error: '桌面端暂未在线。' })
    }
    return htmlResponse(503, renderOfflineCompanionPage(hostname, false))
  }

  if (isApi) {
    return jsonResponse(503, { status: 'failure', code: 'tunnel_reclaimed', error: '桌面端当前休眠或未开启云端伴读。' })
  }
  return htmlResponse(503, renderOfflineCompanionPage(hostname, Boolean(row)))
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    try {
      const url = new URL(request.url)
      const hostname = url.hostname.toLowerCase()
      const tunnelRoot = (env.TUNNEL_ROOT_DOMAIN || '').trim().toLowerCase().replace(/^\.+|\.+$/g, '')

      const companionLabel = hostname.split('.', 1)[0]
      // 控制面和伴读地址可以同属一级子域，只有分配给主机的地址走隧道回退。
      if (tunnelRoot && /^r-[a-z2-9]{8}$/.test(companionLabel ?? '') && hostname === `${companionLabel}.${tunnelRoot}`) {
        return await handleSubdomainFallback(request, env, hostname)
      }

      if (request.method === 'GET' && url.pathname === '/api/v1/health') {
        const { service } = buildService(env)
        const stats = await service.getPublicStats()
        return jsonResponse(200, { status: 'success', data: stats })
      }

      if (request.method === 'GET' && (url.pathname === '/' || url.pathname === '/status')) {
        const { service } = buildService(env)
        const stats = await service.getPublicStats()
        return htmlResponse(
          200,
          renderStatusPage({
            activeTunnels: stats.active_tunnels,
            maxActiveTunnels: stats.max_active_tunnels,
            idleReclaimDays: stats.idle_reclaim_days,
            tunnelRootDomain: stats.tunnel_root_domain,
          }),
        )
      }

      if (request.method === 'POST' && url.pathname === '/api/v1/connect/activate') {
        const { service } = buildService(env)
        const body = await readJson<{ host_id?: string; local_port?: number; invite_code?: string }>(request)
        const data = await service.activate({
          hostId: String(body.host_id ?? ''),
          hostSecret: extractBearer(request),
          localPort: Number(body.local_port ?? 17890),
          inviteCode: body.invite_code,
          clientIp: request.headers.get('CF-Connecting-IP') ?? undefined,
        })
        return jsonResponse(200, { status: 'success', data })
      }

      if (request.method === 'POST' && url.pathname === '/api/v1/connect/heartbeat') {
        const { service } = buildService(env)
        const body = await readJson<{ host_id?: string; local_port?: number }>(request)
        const data = await service.heartbeat({
          hostId: String(body.host_id ?? ''),
          hostSecret: extractBearer(request),
          localPort: body.local_port,
        })
        return jsonResponse(200, { status: 'success', data })
      }

      if (request.method === 'POST' && url.pathname === '/api/v1/connect/deactivate') {
        const { service } = buildService(env)
        const body = await readJson<{ host_id?: string }>(request)
        const data = await service.deactivate({
          hostId: String(body.host_id ?? ''),
          hostSecret: extractBearer(request),
        })
        return jsonResponse(200, { status: 'success', data })
      }

      return jsonResponse(404, { status: 'failure', code: 'not_found', error: '接口不存在。' })
    } catch (error) {
      if (error instanceof ServiceError) {
        return jsonResponse(error.status, { status: 'failure', code: error.code, error: error.message })
      }
      if (error instanceof CloudflareApiError) {
        return jsonResponse(502, {
          status: 'failure',
          code: 'cloudflare_upstream_error',
          error: '云端隧道分配失败，请稍后重试。',
        })
      }
      return jsonResponse(500, { status: 'failure', code: 'internal_error', error: '服务暂时不可用，请稍后重试。' })
    }
  },

  async scheduled(_controller: ScheduledController, env: Env, ctx: ExecutionContext): Promise<void> {
    const { service } = buildService(env)
    ctx.waitUntil(service.reclaimIdleTunnels(100))
  },
}
