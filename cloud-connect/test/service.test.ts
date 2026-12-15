import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { CloudflareTunnelProvider } from '../src/cloudflare.ts'
import worker from '../src/index.ts'
import { ConnectService, ServiceError } from '../src/service.ts'
import type { ConnectConfig, Env, HostStore, HostTunnelRow, ProvisionedTunnel, TunnelProvider } from '../src/types.ts'

class MemoryHostStore implements HostStore {
  rows = new Map<string, HostTunnelRow>()
  buckets = new Map<string, { windowStart: number; count: number }>()

  async getByHostId(hostId: string) {
    const row = this.rows.get(hostId)
    return row ? { ...row } : null
  }

  async getBySubdomain(subdomain: string) {
    for (const row of this.rows.values()) {
      if (row.subdomain === subdomain) return row
    }
    return null
  }

  async countActive() {
    let count = 0
    for (const row of this.rows.values()) {
      if (row.status === 'active') count += 1
    }
    return count
  }

  async listReclaimableHosts(cutoffMs: number, limit: number) {
    return [...this.rows.values()]
      .filter(row => row.status === 'active' ? row.last_seen_at <= cutoffMs : row.cf_tunnel_id || row.cf_dns_record_id)
      .sort((a, b) => a.updated_at - b.updated_at)
      .slice(0, limit)
      .map(row => ({ ...row }))
  }

  async upsertHost(row: HostTunnelRow) {
    this.rows.set(row.host_id, { ...row })
    return true
  }

  async updateLastSeen(host: HostTunnelRow, now: number, localPort?: number) {
    const row = this.rows.get(host.host_id)
    if (!row || row.status !== 'active' || row.cf_tunnel_id !== host.cf_tunnel_id) return false
    row.last_seen_at = now
    row.updated_at = now
    if (localPort !== undefined) row.local_port = localPort
    return true
  }

  async beginReclaim(host: HostTunnelRow, now: number, idleCutoff?: number) {
    const row = this.rows.get(host.host_id)
    if (!row || row.status !== 'active' || row.cf_tunnel_id !== host.cf_tunnel_id || row.cf_dns_record_id !== host.cf_dns_record_id) return false
    if (idleCutoff !== undefined && row.last_seen_at > idleCutoff) return false
    row.status = 'reclaimed'
    row.updated_at = now
    row.reclaimed_at = now
    return true
  }

  async finishReclaim(host: HostTunnelRow) {
    const row = this.rows.get(host.host_id)
    if (!row || row.status !== 'reclaimed' || row.cf_tunnel_id !== host.cf_tunnel_id || row.cf_dns_record_id !== host.cf_dns_record_id) return false
    row.cf_tunnel_id = null
    row.cf_dns_record_id = null
    return true
  }

  async checkRateLimit(bucketKey: string, maxRequests: number, windowMs: number, now: number) {
    const current = this.buckets.get(bucketKey)
    if (!current || now - current.windowStart >= windowMs) {
      this.buckets.set(bucketKey, { windowStart: now, count: 1 })
      return true
    }
    if (current.count >= maxRequests) return false
    current.count += 1
    return true
  }

  async pruneRateLimits(cutoffMs: number) {
    for (const [key, entry] of this.buckets.entries()) {
      if (entry.windowStart < cutoffMs) this.buckets.delete(key)
    }
  }
}

class FakeTunnelProvider implements TunnelProvider {
  seq = 0
  tunnels = new Map<string, { hostname: string; localPort: number; token: string }>()
  deleted: string[] = []
  deletedDns: string[] = []
  failDns = false

  async createTunnel(params: {
    name: string
    hostname: string
    localPort: number
  }): Promise<ProvisionedTunnel> {
    this.seq += 1
    const tunnelId = `cf-tunnel-${this.seq}`
    const token = `tok-${this.seq}`
    this.tunnels.set(tunnelId, { hostname: params.hostname, localPort: params.localPort, token })
    return { tunnelId, tunnelToken: token, dnsRecordId: `dns-${this.seq}` }
  }

  async updateIngress(params: { tunnelId: string; hostname: string; localPort: number }) {
    const item = this.tunnels.get(params.tunnelId)
    if (item) {
      item.hostname = params.hostname
      item.localPort = params.localPort
    }
  }

  async getTunnelToken(tunnelId: string) {
    return this.tunnels.get(tunnelId)?.token ?? null
  }

  async deleteTunnel(params: { tunnelId: string | null; dnsRecordId: string | null; hostname: string }) {
    if (params.tunnelId && this.tunnels.delete(params.tunnelId)) this.deleted.push(params.tunnelId)
    if (this.failDns) throw new Error('DNS temporarily unavailable')
    if (params.dnsRecordId) this.deletedDns.push(params.dnsRecordId)
  }
}

const baseConfig: ConnectConfig = {
  tunnelRootDomain: 'read.subtext.test',
  maxActiveTunnels: 2,
  idleReclaimDays: 7,
  idleReclaimMs: 7 * 24 * 60 * 60 * 1000,
  heartbeatIntervalSec: 900,
}

describe('Worker hostname routing', () => {
  it('serves the control plane alongside first-level companion hostnames', async () => {
    const env: Env = {
      DB: {
        prepare(sql: string) {
          if (sql.includes('COUNT(*)')) return { first: async () => ({ count: 0 }) }
          return { bind: () => ({ first: async () => null }) }
        },
      } as unknown as D1Database,
      CF_ACCOUNT_ID: 'test-account',
      CF_ZONE_ID: 'test-zone',
      CF_API_TOKEN: 'test-token',
      TUNNEL_ROOT_DOMAIN: 'example.com',
    }

    const health = await worker.fetch(new Request('https://connect.example.com/api/v1/health'), env)
    assert.equal(health.status, 200)
    assert.deepEqual(await health.json(), {
      status: 'success',
      data: {
        active_tunnels: 0,
        max_active_tunnels: 180,
        idle_reclaim_days: 3,
        heartbeat_interval_sec: 900,
        tunnel_root_domain: 'example.com',
      },
    })

    const companion = await worker.fetch(new Request('https://r-abcd2345.example.com/api/v1/health'), env)
    assert.equal(companion.status, 503)
    assert.match(await companion.text(), /"code":"tunnel_reclaimed"/)
  })
})

describe('ConnectService', () => {
  it('activates a new host, reuses existing tunnel, and preserves subdomain on cold-start after reclaim', async () => {
    let clock = 1_700_000_000_000
    const store = new MemoryHostStore()
    const provider = new FakeTunnelProvider()
    const service = new ConnectService(store, provider, baseConfig, () => clock)

    const hostId = 'host-alpha-0001'
    const secret = 'secret-alpha-0123456789abcdef'

    const first = await service.activate({ hostId, hostSecret: secret, localPort: 17890 })
    assert.equal(first.reused_tunnel, false)
    assert.equal(first.cold_started, false)
    assert.match(first.origin, /^https:\/\/r-[a-z2-9]{8}\.read\.subtext\.test$/)

    // 同主机再次激活复用已有隧道并同步新端口
    clock += 60_000
    const second = await service.activate({ hostId, hostSecret: secret, localPort: 17900 })
    assert.equal(second.reused_tunnel, true)
    assert.equal(second.subdomain, first.subdomain)
    assert.equal(second.tunnel_token, first.tunnel_token)
    assert.equal(provider.tunnels.get('cf-tunnel-1')?.localPort, 17900)

    // 8 天后 Cron 自动回收闲置隧道
    clock += 8 * 24 * 60 * 60 * 1000
    const reclaim = await service.reclaimIdleTunnels()
    assert.deepEqual(reclaim, { scanned: 1, reclaimed: 1, failed: 0 })
    assert.ok(provider.deleted.includes('cf-tunnel-1'))
    assert.deepEqual(provider.deletedDns, ['dns-1'])
    assert.equal((await store.getByHostId(hostId))?.cf_dns_record_id, null)

    // 心跳检测到已被回收，提醒桌面端走冷启动重建
    const hb = await service.heartbeat({ hostId, hostSecret: secret })
    assert.equal(hb.status, 'reclaimed')

    // 冷启动重新激活：生成新隧道，但严格沿用同一个固定子域名
    const cold = await service.activate({ hostId, hostSecret: secret, localPort: 17900 })
    assert.equal(cold.reused_tunnel, false)
    assert.equal(cold.cold_started, true)
    assert.equal(cold.subdomain, first.subdomain)
    assert.equal(cold.origin, first.origin)
    assert.notEqual(cold.tunnel_token, first.tunnel_token)
  })

  it('rejects wrong host secret and enforces capacity limit with automatic idle eviction', async () => {
    let clock = 1_700_000_000_000
    const store = new MemoryHostStore()
    const provider = new FakeTunnelProvider()
    const service = new ConnectService(store, provider, baseConfig, () => clock)

    await service.activate({ hostId: 'host-000000000001', hostSecret: 'secret-one-0123456789abcdef', localPort: 17890 })
    await assert.rejects(
      () => service.activate({ hostId: 'host-000000000001', hostSecret: 'wrong-secret-0123456789abcdef', localPort: 17890 }),
      (err: unknown) => err instanceof ServiceError && err.status === 403,
    )

    clock += 1000
    await service.activate({ hostId: 'host-000000000002', hostSecret: 'secret-two-0123456789abcdef', localPort: 17890 })

    // 槽位已满（2/2）且均未超时，拒绝第 3 台
    await assert.rejects(
      () => service.activate({ hostId: 'host-000000000003', hostSecret: 'secret-thr-0123456789abcdef', localPort: 17890 }),
      (err: unknown) => err instanceof ServiceError && err.status === 503 && err.code === 'capacity_exhausted',
    )

    // 8 天后第 1、2 台过期，第 3 台激活时自动触发闲置回收并成功拿到槽位
    clock += 8 * 24 * 60 * 60 * 1000
    const third = await service.activate({
      hostId: 'host-000000000003',
      hostSecret: 'secret-thr-0123456789abcdef',
      localPort: 17890,
    })
    assert.equal(third.active_tunnels, 1)
    assert.equal(provider.deleted.length, 2)
  })

  it('immediately frees slot on deactivate while keeping subdomain reserved', async () => {
    const store = new MemoryHostStore()
    const provider = new FakeTunnelProvider()
    const service = new ConnectService(store, provider, baseConfig)

    const activated = await service.activate({
      hostId: 'host-deact-00001',
      hostSecret: 'secret-deact-0123456789abcdef',
      localPort: 17890,
    })
    assert.equal(await store.countActive(), 1)

    const result = await service.deactivate({
      hostId: 'host-deact-00001',
      hostSecret: 'secret-deact-0123456789abcdef',
    })
    assert.deepEqual(result, { status: 'reclaimed', origin: activated.origin })
    assert.equal(await store.countActive(), 0)
    assert.deepEqual(provider.deletedDns, ['dns-1'])
  })

  it('retries DNS failures and releases legacy placeholders without losing host mappings', async () => {
    const store = new MemoryHostStore()
    const provider = new FakeTunnelProvider()
    const service = new ConnectService(store, provider, baseConfig)
    const credentials = { hostId: 'host-retry-00001', hostSecret: 'secret-retry-0123456789abcdef' }
    const activated = await service.activate({ ...credentials, localPort: 17890 })

    provider.failDns = true
    await assert.rejects(service.deactivate(credentials), /DNS temporarily unavailable/)
    assert.equal(await store.countActive(), 0)
    assert.equal((await store.getByHostId(credentials.hostId))?.cf_dns_record_id, 'dns-1')

    const old = { ...store.rows.get(credentials.hostId)!, host_id: 'host-legacy-0001', subdomain: 'r-legacy23.read.subtext.test', cf_tunnel_id: null, cf_dns_record_id: 'legacy-dns' }
    store.rows.set(old.host_id, old)
    provider.failDns = false
    assert.deepEqual(await service.reclaimIdleTunnels(), { scanned: 2, reclaimed: 2, failed: 0 })
    assert.deepEqual(provider.deleted, ['cf-tunnel-1'])
    assert.deepEqual(provider.deletedDns, ['dns-1', 'legacy-dns'])
    assert.equal((await store.getByHostId(old.host_id))?.cf_dns_record_id, null)
    assert.equal((await service.activate({ ...credentials, localPort: 17890 })).origin, activated.origin)
  })

  it('keeps a tunnel whose heartbeat arrives after the idle scan', async () => {
    let now = 1_700_000_000_000
    const provider = new FakeTunnelProvider()
    const credentials = { hostId: 'host-wakes-00001', hostSecret: 'secret-wakes-0123456789abcdef' }
    class WakingHostStore extends MemoryHostStore {
      override async listReclaimableHosts(cutoffMs: number, limit: number) {
        const candidates = await super.listReclaimableHosts(cutoffMs, limit)
        for (const candidate of candidates) await this.updateLastSeen(candidate, now)
        return candidates
      }
    }
    const service = new ConnectService(new WakingHostStore(), provider, baseConfig, () => now)
    await service.activate({ ...credentials, localPort: 17890 })
    now += baseConfig.idleReclaimMs + 1000

    assert.deepEqual(await service.reclaimIdleTunnels(), { scanned: 1, reclaimed: 0, failed: 0 })
    assert.equal((await service.heartbeat(credentials)).status, 'active')
    assert.deepEqual(provider.deletedDns, [])
  })
})

describe('CloudflareTunnelProvider DNS reclamation', () => {
  it('deletes owned records and preserves unrelated records and a newer activation', async () => {
    const hostname = 'r-test1234.read.subtext.test'
    const dnsRecords = new Map<string, { id: string; name: string; type: string; content: string; comment?: string }>()
    let seq = 0

    const mockFetch: typeof fetch = async (input, init) => {
      const url = new URL(typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url)
      const method = init?.method ?? 'GET'
      const body = init?.body ? JSON.parse(String(init.body)) : undefined

      const ok = (result: unknown) =>
        new Response(JSON.stringify({ success: true, result }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })

      if (method === 'POST' && url.pathname.endsWith('/cfd_tunnel')) {
        seq += 1
        return ok({ id: `tun-${seq}`, name: body.name })
      }
      if (method === 'PUT' && url.pathname.endsWith('/configurations')) {
        return ok({})
      }
      if (method === 'GET' && url.pathname.endsWith('/token')) {
        return ok(`token-${seq}`)
      }
      if (method === 'DELETE' && url.pathname.includes('/cfd_tunnel/')) {
        return ok({})
      }
      if (method === 'GET' && url.pathname.includes('/dns_records/')) {
        const id = url.pathname.split('/').pop()!
        const record = dnsRecords.get(id)
        return record ? ok(record) : new Response('not found', { status: 404 })
      }
      if (method === 'DELETE' && url.pathname.includes('/dns_records/')) {
        const id = url.pathname.split('/').pop()!
        dnsRecords.delete(id)
        return ok({ id })
      }
      if (method === 'POST' && url.pathname.endsWith('/dns_records')) {
        seq += 1
        const id = `dns-${seq}`
        const created = { id, name: body.name, type: body.type, content: body.content, comment: body.comment }
        dnsRecords.set(id, created)
        return ok(created)
      }
      return new Response('not found', { status: 404 })
    }

    const provider = new CloudflareTunnelProvider('acc-1', 'zone-1', 'tok', mockFetch)
    const first = await provider.createTunnel({
      name: 'subtext-a',
      hostname,
      localPort: 17890,
    })
    assert.equal(dnsRecords.get(first.dnsRecordId)?.type, 'CNAME')

    const firstResources = { tunnelId: first.tunnelId, dnsRecordId: first.dnsRecordId, hostname }
    await provider.deleteTunnel(firstResources)
    assert.equal(dnsRecords.size, 0)

    const legacy = { id: 'legacy', name: hostname, type: 'AAAA', content: '100::', comment: 'Subtext Cloud Connect offline placeholder' }
    const unrelated = { ...legacy, id: 'manual', comment: 'Manually managed record' }
    dnsRecords.set(legacy.id, legacy)
    dnsRecords.set(unrelated.id, unrelated)
    await provider.deleteTunnel({ tunnelId: null, dnsRecordId: unrelated.id, hostname })
    await provider.deleteTunnel({ tunnelId: null, dnsRecordId: legacy.id, hostname })
    assert.deepEqual([...dnsRecords.keys()], [unrelated.id])

    dnsRecords.delete(unrelated.id)
    const cold = await provider.createTunnel({
      name: 'subtext-b',
      hostname,
      localPort: 17890,
    })
    await provider.deleteTunnel(firstResources)
    assert.notEqual(cold.dnsRecordId, first.dnsRecordId)
    assert.equal(dnsRecords.size, 1)
    assert.equal(dnsRecords.get(cold.dnsRecordId)?.type, 'CNAME')
    assert.equal(dnsRecords.get(cold.dnsRecordId)?.content, `${cold.tunnelId}.cfargotunnel.com`)
  })
})
