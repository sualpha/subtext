import type { HostStore, HostTunnelRow } from './types.ts'

export class D1HostStore implements HostStore {
  private readonly db: D1Database

  constructor(db: D1Database) {
    this.db = db
  }

  async getByHostId(hostId: string): Promise<HostTunnelRow | null> {
    const row = await this.db
      .prepare('SELECT * FROM host_tunnels WHERE host_id = ?')
      .bind(hostId)
      .first<HostTunnelRow>()
    return row ?? null
  }

  async getBySubdomain(subdomain: string): Promise<HostTunnelRow | null> {
    const row = await this.db
      .prepare('SELECT * FROM host_tunnels WHERE subdomain = ?')
      .bind(subdomain)
      .first<HostTunnelRow>()
    return row ?? null
  }

  async countActive(): Promise<number> {
    const row = await this.db
      .prepare("SELECT COUNT(*) AS count FROM host_tunnels WHERE status = 'active'")
      .first<{ count: number }>()
    return Number(row?.count ?? 0)
  }

  async listReclaimableHosts(cutoffMs: number, limit: number): Promise<HostTunnelRow[]> {
    const result = await this.db
      .prepare(
        `SELECT * FROM host_tunnels
         WHERE (status = 'active' AND last_seen_at <= ?)
            OR (status = 'reclaimed' AND (cf_tunnel_id IS NOT NULL OR cf_dns_record_id IS NOT NULL))
         ORDER BY updated_at ASC LIMIT ?`,
      )
      .bind(cutoffMs, limit)
      .all<HostTunnelRow>()
    return result.results ?? []
  }

  async upsertHost(row: HostTunnelRow): Promise<boolean> {
    const result = await this.db
      .prepare(
        `INSERT INTO host_tunnels (
          host_id, secret_hash, subdomain, cf_tunnel_id, cf_dns_record_id,
          local_port, status, created_at, updated_at, last_seen_at, reclaimed_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(host_id) DO UPDATE SET
          secret_hash = excluded.secret_hash,
          subdomain = excluded.subdomain,
          cf_tunnel_id = excluded.cf_tunnel_id,
          cf_dns_record_id = excluded.cf_dns_record_id,
          local_port = excluded.local_port,
          status = excluded.status,
          updated_at = excluded.updated_at,
          last_seen_at = excluded.last_seen_at,
          reclaimed_at = excluded.reclaimed_at
        WHERE host_tunnels.status = 'reclaimed'
          AND host_tunnels.cf_tunnel_id IS NULL AND host_tunnels.cf_dns_record_id IS NULL
          AND host_tunnels.subdomain = excluded.subdomain AND host_tunnels.secret_hash = excluded.secret_hash`,
      )
      .bind(
        row.host_id,
        row.secret_hash,
        row.subdomain,
        row.cf_tunnel_id,
        row.cf_dns_record_id,
        row.local_port,
        row.status,
        row.created_at,
        row.updated_at,
        row.last_seen_at,
        row.reclaimed_at,
      )
      .run()
    return result.meta.changes > 0
  }

  async updateLastSeen(host: HostTunnelRow, now: number, localPort?: number): Promise<boolean> {
    const result = await this.db
      .prepare(
        `UPDATE host_tunnels SET last_seen_at = MAX(last_seen_at, ?), updated_at = MAX(updated_at, ?),
           local_port = COALESCE(?, local_port)
         WHERE host_id = ? AND status = 'active' AND cf_tunnel_id IS ?`,
      )
      .bind(now, now, localPort ?? null, host.host_id, host.cf_tunnel_id)
      .run()
    return result.meta.changes > 0
  }

  async beginReclaim(host: HostTunnelRow, now: number, idleCutoff?: number): Promise<boolean> {
    const result = await this.db
      .prepare(
        `UPDATE host_tunnels SET status = 'reclaimed', updated_at = ?, reclaimed_at = ?
         WHERE host_id = ? AND status = 'active' AND cf_tunnel_id IS ? AND cf_dns_record_id IS ?
           AND last_seen_at <= COALESCE(?, last_seen_at)`,
      )
      .bind(now, now, host.host_id, host.cf_tunnel_id, host.cf_dns_record_id, idleCutoff ?? null)
      .run()
    return result.meta.changes > 0
  }

  async finishReclaim(host: HostTunnelRow): Promise<boolean> {
    const result = await this.db
      .prepare(
        `UPDATE host_tunnels SET cf_tunnel_id = NULL, cf_dns_record_id = NULL
         WHERE host_id = ? AND status = 'reclaimed' AND cf_tunnel_id IS ? AND cf_dns_record_id IS ?`,
      )
      .bind(host.host_id, host.cf_tunnel_id, host.cf_dns_record_id)
      .run()
    return result.meta.changes > 0
  }

  async checkRateLimit(bucketKey: string, maxRequests: number, windowMs: number, now: number): Promise<boolean> {
    const existing = await this.db
      .prepare('SELECT window_start, count FROM rate_limits WHERE bucket_key = ?')
      .bind(bucketKey)
      .first<{ window_start: number; count: number }>()

    if (!existing || now - existing.window_start >= windowMs) {
      await this.db
        .prepare(
          `INSERT INTO rate_limits (bucket_key, window_start, count) VALUES (?, ?, 1)
           ON CONFLICT(bucket_key) DO UPDATE SET window_start = excluded.window_start, count = 1`,
        )
        .bind(bucketKey, now)
        .run()
      return true
    }

    if (existing.count >= maxRequests) {
      return false
    }

    await this.db
      .prepare('UPDATE rate_limits SET count = count + 1 WHERE bucket_key = ?')
      .bind(bucketKey)
      .run()
    return true
  }

  async pruneRateLimits(cutoffMs: number): Promise<void> {
    await this.db
      .prepare('DELETE FROM rate_limits WHERE window_start < ?')
      .bind(cutoffMs)
      .run()
  }
}
