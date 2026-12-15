export type TunnelStatus = 'active' | 'reclaimed'

export interface HostTunnelRow {
  host_id: string
  secret_hash: string
  subdomain: string
  cf_tunnel_id: string | null
  cf_dns_record_id: string | null
  local_port: number
  status: TunnelStatus
  created_at: number
  updated_at: number
  last_seen_at: number
  reclaimed_at: number | null
}

export interface Env {
  DB: D1Database
  CF_API_TOKEN: string
  CF_ACCOUNT_ID: string
  CF_ZONE_ID: string
  TUNNEL_ROOT_DOMAIN: string
  MAX_ACTIVE_TUNNELS?: string
  IDLE_RECLAIM_DAYS?: string
  HEARTBEAT_INTERVAL_SEC?: string
  INVITE_CODE?: string
}

export interface ConnectConfig {
  tunnelRootDomain: string
  maxActiveTunnels: number
  idleReclaimMs: number
  idleReclaimDays: number
  heartbeatIntervalSec: number
  inviteCode?: string
}

export interface ProvisionedTunnel {
  tunnelId: string
  tunnelToken: string
  dnsRecordId: string
}

export interface TunnelProvider {
  createTunnel(params: {
    name: string
    hostname: string
    localPort: number
  }): Promise<ProvisionedTunnel>
  updateIngress(params: {
    tunnelId: string
    hostname: string
    localPort: number
  }): Promise<void>
  getTunnelToken(tunnelId: string): Promise<string | null>
  deleteTunnel(params: {
    tunnelId: string | null
    dnsRecordId: string | null
    hostname: string
  }): Promise<void>
}

export interface HostStore {
  getByHostId(hostId: string): Promise<HostTunnelRow | null>
  getBySubdomain(subdomain: string): Promise<HostTunnelRow | null>
  countActive(): Promise<number>
  listReclaimableHosts(cutoffMs: number, limit: number): Promise<HostTunnelRow[]>
  upsertHost(row: HostTunnelRow): Promise<boolean>
  updateLastSeen(host: HostTunnelRow, now: number, localPort?: number): Promise<boolean>
  beginReclaim(host: HostTunnelRow, now: number, idleCutoff?: number): Promise<boolean>
  finishReclaim(host: HostTunnelRow): Promise<boolean>
  checkRateLimit(bucketKey: string, maxRequests: number, windowMs: number, now: number): Promise<boolean>
  pruneRateLimits(cutoffMs: number): Promise<void>
}

export interface ActivateResult {
  host_id: string
  subdomain: string
  origin: string
  tunnel_token: string
  reused_tunnel: boolean
  cold_started: boolean
  heartbeat_interval_sec: number
  idle_reclaim_days: number
  active_tunnels: number
  max_active_tunnels: number
}

export interface HeartbeatResult {
  status: TunnelStatus
  origin: string
  heartbeat_interval_sec: number
}

export interface ReclaimSummary {
  scanned: number
  reclaimed: number
  failed: number
}
