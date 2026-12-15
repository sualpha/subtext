-- Subtext Cloud Connect (类 T3 Connect 免注册一键云端伴读控制面)
-- 管理最多 1000 个免费 Cloudflare Named Tunnel 槽位，支持闲置自动回收与同域名冷启动重建。

CREATE TABLE IF NOT EXISTS host_tunnels (
  host_id TEXT PRIMARY KEY,
  secret_hash TEXT NOT NULL,
  subdomain TEXT NOT NULL UNIQUE,
  cf_tunnel_id TEXT,
  cf_dns_record_id TEXT,
  local_port INTEGER NOT NULL DEFAULT 17890,
  status TEXT NOT NULL DEFAULT 'reclaimed' CHECK (status IN ('active', 'reclaimed')),
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  last_seen_at INTEGER NOT NULL,
  reclaimed_at INTEGER
);

CREATE INDEX IF NOT EXISTS idx_host_tunnels_status_seen
  ON host_tunnels (status, last_seen_at);

CREATE TABLE IF NOT EXISTS rate_limits (
  bucket_key TEXT PRIMARY KEY,
  window_start INTEGER NOT NULL,
  count INTEGER NOT NULL
);
