import {
  constantTimeEqualHex,
  generateSubdomainSlug,
  isValidHostId,
  isValidHostSecret,
  isValidPort,
  sha256Hex,
} from './crypto.ts'
import type {
  ActivateResult,
  ConnectConfig,
  HeartbeatResult,
  HostStore,
  HostTunnelRow,
  ReclaimSummary,
  TunnelProvider,
} from './types.ts'

export class ServiceError extends Error {
  readonly status: number
  readonly code: string

  constructor(status: number, code: string, message: string) {
    super(message)
    this.status = status
    this.code = code
  }
}

export class ConnectService {
  private readonly store: HostStore
  private readonly provider: TunnelProvider
  private readonly config: ConnectConfig
  private readonly now: () => number

  constructor(
    store: HostStore,
    provider: TunnelProvider,
    config: ConnectConfig,
    now: () => number = () => Date.now(),
  ) {
    this.store = store
    this.provider = provider
    this.config = config
    this.now = now
  }

  async activate(params: {
    hostId: string
    hostSecret: string
    localPort: number
    inviteCode?: string
    clientIp?: string
  }): Promise<ActivateResult> {
    const hostId = params.hostId.trim()
    const hostSecret = params.hostSecret.trim()
    if (!isValidHostId(hostId)) {
      throw new ServiceError(400, 'invalid_host_id', '主机标识格式无效。')
    }
    if (!isValidHostSecret(hostSecret)) {
      throw new ServiceError(401, 'invalid_host_secret', '主机凭据格式无效。')
    }
    if (!isValidPort(params.localPort)) {
      throw new ServiceError(400, 'invalid_port', '本机伴读端口须在 1024–65535 之间。')
    }

    const now = this.now()
    const ipBucket = `activate:ip:${params.clientIp || 'unknown'}`
    const allowed = await this.store.checkRateLimit(ipBucket, 30, 10 * 60 * 1000, now)
    if (!allowed) {
      throw new ServiceError(429, 'rate_limited', '请求过于频繁，请几分钟后再试。')
    }

    const secretHash = await sha256Hex(hostSecret)
    const existing = await this.store.getByHostId(hostId)

    if (existing) {
      if (!constantTimeEqualHex(existing.secret_hash, secretHash)) {
        throw new ServiceError(403, 'host_secret_mismatch', '主机凭据校验失败，无法接管已有伴读地址。')
      }

      if (existing.status === 'active' && existing.cf_tunnel_id) {
        const token = await this.provider.getTunnelToken(existing.cf_tunnel_id)
        if (token) {
          if (existing.local_port !== params.localPort) {
            await this.provider.updateIngress({
              tunnelId: existing.cf_tunnel_id,
              hostname: existing.subdomain,
              localPort: params.localPort,
            })
          }
          if (!await this.store.updateLastSeen(existing, now, params.localPort)) {
            throw new ServiceError(503, 'host_busy', '伴读隧道正在回收，请稍后重试。')
          }
          const activeCount = await this.store.countActive()
          return {
            host_id: hostId,
            subdomain: existing.subdomain,
            origin: `https://${existing.subdomain}`,
            tunnel_token: token,
            reused_tunnel: true,
            cold_started: false,
            heartbeat_interval_sec: this.config.heartbeatIntervalSec,
            idle_reclaim_days: this.config.idleReclaimDays,
            active_tunnels: activeCount,
            max_active_tunnels: this.config.maxActiveTunnels,
          }
        }
      }
      // 冷启动前完成旧资源的回收，避免复用即将被删除的 DNS 记录。
      if (!await this.reclaimHost(existing, now)) {
        throw new ServiceError(503, 'host_busy', '伴读隧道状态已变化，请稍后重试。')
      }
    } else if (this.config.inviteCode) {
      if (params.inviteCode?.trim() !== this.config.inviteCode) {
        throw new ServiceError(403, 'invite_required', '当前云端伴读服务需要有效邀请码才能开通。')
      }
    }

    // 需要分配一个新槽位：若达到上限，先尝试按闲置时间回收旧隧道
    let activeCount = await this.store.countActive()
    if (activeCount >= this.config.maxActiveTunnels) {
      await this.reclaimIdleTunnels(Math.max(5, activeCount - this.config.maxActiveTunnels + 5))
      activeCount = await this.store.countActive()
      if (activeCount >= this.config.maxActiveTunnels) {
        throw new ServiceError(
          503,
          'capacity_exhausted',
          `当前免费云端伴读槽位已满（${activeCount}/${this.config.maxActiveTunnels}），请稍后再试或使用局域网直连。`,
        )
      }
    }

    const subdomain = existing ? existing.subdomain : await this.allocateSubdomain()
    const tunnelName = `subtext-${subdomain.split('.')[0]}-${now.toString(36)}`
    const provisioned = await this.provider.createTunnel({
      name: tunnelName,
      hostname: subdomain,
      localPort: params.localPort,
    })

    const nextRow: HostTunnelRow = {
      host_id: hostId,
      secret_hash: secretHash,
      subdomain,
      cf_tunnel_id: provisioned.tunnelId,
      cf_dns_record_id: provisioned.dnsRecordId,
      local_port: params.localPort,
      status: 'active',
      created_at: existing?.created_at ?? now,
      updated_at: now,
      last_seen_at: now,
      reclaimed_at: null,
    }
    if (!await this.store.upsertHost(nextRow)) {
      await this.provider.deleteTunnel({
        hostname: subdomain,
        tunnelId: provisioned.tunnelId,
        dnsRecordId: provisioned.dnsRecordId,
      })
      throw new ServiceError(503, 'host_busy', '伴读隧道已由另一项请求处理，请稍后重试。')
    }

    return {
      host_id: hostId,
      subdomain,
      origin: `https://${subdomain}`,
      tunnel_token: provisioned.tunnelToken,
      reused_tunnel: false,
      cold_started: Boolean(existing),
      heartbeat_interval_sec: this.config.heartbeatIntervalSec,
      idle_reclaim_days: this.config.idleReclaimDays,
      active_tunnels: activeCount + 1,
      max_active_tunnels: this.config.maxActiveTunnels,
    }
  }

  async heartbeat(params: {
    hostId: string
    hostSecret: string
    localPort?: number
  }): Promise<HeartbeatResult> {
    const existing = await this.authenticateHost(params.hostId, params.hostSecret)
    const now = this.now()
    if (existing.status !== 'active' || !existing.cf_tunnel_id) {
      return {
        status: 'reclaimed',
        origin: `https://${existing.subdomain}`,
        heartbeat_interval_sec: this.config.heartbeatIntervalSec,
      }
    }

    const localPort = params.localPort
    const portChanged = isValidPort(localPort) && localPort !== existing.local_port
    if (portChanged) {
      await this.provider.updateIngress({
        tunnelId: existing.cf_tunnel_id,
        hostname: existing.subdomain,
        localPort,
      })
    }
    const updated = await this.store.updateLastSeen(existing, now, portChanged ? localPort : undefined)

    return {
      status: updated ? 'active' : 'reclaimed',
      origin: `https://${existing.subdomain}`,
      heartbeat_interval_sec: this.config.heartbeatIntervalSec,
    }
  }

  async deactivate(params: { hostId: string; hostSecret: string }): Promise<{ status: 'reclaimed'; origin: string }> {
    const existing = await this.authenticateHost(params.hostId, params.hostSecret)
    if (!await this.reclaimHost(existing, this.now())) {
      throw new ServiceError(503, 'host_busy', '伴读隧道状态已变化，请稍后重试。')
    }
    return { status: 'reclaimed', origin: `https://${existing.subdomain}` }
  }

  async reclaimIdleTunnels(limit = 50): Promise<ReclaimSummary> {
    const now = this.now()
    const cutoff = now - this.config.idleReclaimMs
    const candidates = await this.store.listReclaimableHosts(cutoff, limit)
    let reclaimed = 0
    let failed = 0

    for (const host of candidates) {
      try {
        if (await this.reclaimHost(host, now, cutoff)) reclaimed += 1
      } catch {
        failed += 1
      }
    }

    await this.store.pruneRateLimits(now - 24 * 60 * 60 * 1000).catch(() => {})
    return { scanned: candidates.length, reclaimed, failed }
  }

  private async reclaimHost(host: HostTunnelRow, now: number, idleCutoff?: number): Promise<boolean> {
    if (host.status === 'active' && !await this.store.beginReclaim(host, now, idleCutoff)) return false
    if (host.cf_tunnel_id === null && host.cf_dns_record_id === null) return true

    // 先在 D1 标记回收，再保留待清理的 ID，直到两项 Cloudflare 操作均完成。
    await this.provider.deleteTunnel({
      tunnelId: host.cf_tunnel_id,
      dnsRecordId: host.cf_dns_record_id,
      hostname: host.subdomain,
    })
    return await this.store.finishReclaim(host)
  }

  async getPublicStats() {
    const activeTunnels = await this.store.countActive()
    return {
      active_tunnels: activeTunnels,
      max_active_tunnels: this.config.maxActiveTunnels,
      idle_reclaim_days: this.config.idleReclaimDays,
      heartbeat_interval_sec: this.config.heartbeatIntervalSec,
      tunnel_root_domain: this.config.tunnelRootDomain,
    }
  }

  private async authenticateHost(hostIdRaw: string, hostSecretRaw: string): Promise<HostTunnelRow> {
    const hostId = hostIdRaw.trim()
    const hostSecret = hostSecretRaw.trim()
    if (!isValidHostId(hostId) || !isValidHostSecret(hostSecret)) {
      throw new ServiceError(401, 'unauthorized', '主机认证信息无效。')
    }
    const existing = await this.store.getByHostId(hostId)
    if (!existing) {
      throw new ServiceError(404, 'host_not_found', '尚未找到该主机的云端伴读记录，请重新开启。')
    }
    const secretHash = await sha256Hex(hostSecret)
    if (!constantTimeEqualHex(existing.secret_hash, secretHash)) {
      throw new ServiceError(403, 'host_secret_mismatch', '主机凭据不匹配。')
    }
    return existing
  }

  private async allocateSubdomain(): Promise<string> {
    const root = this.config.tunnelRootDomain.toLowerCase().replace(/^\.+|\.+$/g, '')
    for (let attempt = 0; attempt < 8; attempt += 1) {
      const candidate = `${generateSubdomainSlug(8)}.${root}`
      const occupied = await this.store.getBySubdomain(candidate)
      if (!occupied) {
        return candidate
      }
    }
    throw new ServiceError(500, 'subdomain_allocation_failed', '暂时无法分配新的伴读域名，请重试。')
  }
}
