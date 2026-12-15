import type { ProvisionedTunnel, TunnelProvider } from './types.ts'

interface CfApiEnvelope<T> {
  success: boolean
  result: T
  errors?: Array<{ code: number; message: string }>
}

interface CfTunnelRecord {
  id: string
  name: string
}

interface CfDnsRecord {
  id: string
  name: string
  type: string
  content: string
  comment?: string | null
}

const ACTIVE_DNS_COMMENT = 'Subtext Cloud Connect active tunnel'
const LEGACY_DNS_COMMENT = 'Subtext Cloud Connect offline placeholder'

export class CloudflareApiError extends Error {
  readonly status: number
  readonly codes: number[]

  constructor(message: string, status: number, codes: number[] = []) {
    super(message)
    this.status = status
    this.codes = codes
  }
}

export class CloudflareTunnelProvider implements TunnelProvider {
  private readonly baseUrl = 'https://api.cloudflare.com/client/v4'
  private readonly accountId: string
  private readonly zoneId: string
  private readonly apiToken: string
  private readonly fetcher: typeof fetch

  constructor(
    accountId: string,
    zoneId: string,
    apiToken: string,
    fetcher: typeof fetch = (input, init) => fetch(input, init),
  ) {
    this.accountId = accountId
    this.zoneId = zoneId
    this.apiToken = apiToken
    this.fetcher = fetcher
  }

  private async request<T>(method: string, path: string, body?: unknown): Promise<T> {
    const response = await this.fetcher(`${this.baseUrl}${path}`, {
      method,
      headers: {
        Authorization: `Bearer ${this.apiToken}`,
        'Content-Type': 'application/json',
      },
      body: body === undefined ? undefined : JSON.stringify(body),
    })

    const payload = (await response.json().catch(() => null)) as CfApiEnvelope<T> | null
    if (!response.ok || !payload?.success) {
      const codes = payload?.errors?.map(e => e.code) ?? []
      const details = payload?.errors?.map(e => `${e.code}: ${e.message}`).join('; ') || `HTTP ${response.status}`
      throw new CloudflareApiError(`Cloudflare API ${method} ${path} failed (${details})`, response.status, codes)
    }
    return payload.result
  }

  private randomTunnelSecretBase64(): string {
    const bytes = new Uint8Array(32)
    crypto.getRandomValues(bytes)
    let binary = ''
    for (const byte of bytes) binary += String.fromCharCode(byte)
    return btoa(binary)
  }

  async createTunnel(params: {
    name: string
    hostname: string
    localPort: number
  }): Promise<ProvisionedTunnel> {
    const created = await this.request<CfTunnelRecord>(
      'POST',
      `/accounts/${this.accountId}/cfd_tunnel`,
      {
        name: params.name,
        config_src: 'cloudflare',
        tunnel_secret: this.randomTunnelSecretBase64(),
      },
    )

    try {
      await this.updateIngress({
        tunnelId: created.id,
        hostname: params.hostname,
        localPort: params.localPort,
      })

      const tunnelToken = await this.getTunnelToken(created.id)
      if (!tunnelToken) {
        throw new CloudflareApiError('Cloudflare 未返回有效的 Tunnel Token。', 502)
      }

      const dnsRecord = await this.request<CfDnsRecord>('POST', `/zones/${this.zoneId}/dns_records`, {
        type: 'CNAME',
        name: params.hostname,
        content: `${created.id}.cfargotunnel.com`,
        proxied: true,
        ttl: 1,
        comment: ACTIVE_DNS_COMMENT,
      })
      return { tunnelId: created.id, tunnelToken, dnsRecordId: dnsRecord.id }
    } catch (error) {
      // 建隧道半途失败时主动清理，避免泄漏 1000 槽位
      await this.safeDeleteTunnelOnly(created.id)
      throw error
    }
  }

  async updateIngress(params: {
    tunnelId: string
    hostname: string
    localPort: number
  }): Promise<void> {
    await this.request(
      'PUT',
      `/accounts/${this.accountId}/cfd_tunnel/${params.tunnelId}/configurations`,
      {
        config: {
          ingress: [
            {
              hostname: params.hostname,
              service: `http://127.0.0.1:${params.localPort}`,
              originRequest: {
                httpHostHeader: params.hostname,
              },
            },
            {
              service: 'http_status:404',
            },
          ],
        },
      },
    )
  }

  async getTunnelToken(tunnelId: string): Promise<string | null> {
    try {
      const token = await this.request<string>(
        'GET',
        `/accounts/${this.accountId}/cfd_tunnel/${tunnelId}/token`,
      )
      return typeof token === 'string' && token.length > 0 ? token : null
    } catch (error) {
      if (error instanceof CloudflareApiError && error.status === 404) {
        return null
      }
      throw error
    }
  }

  async deleteTunnel(params: {
    tunnelId: string | null
    dnsRecordId: string | null
    hostname: string
  }): Promise<void> {
    if (params.tunnelId) await this.safeDeleteTunnelOnly(params.tunnelId)
    if (!params.dnsRecordId) return

    const path = `/zones/${this.zoneId}/dns_records/${params.dnsRecordId}`
    try {
      const record = await this.request<CfDnsRecord>('GET', path)
      if (record.name !== params.hostname) return

      const legacyPlaceholder = record.type === 'AAAA' && record.content === '100::' && record.comment === LEGACY_DNS_COMMENT
      const tunnelRecord = record.type === 'CNAME' && (params.tunnelId
        ? record.content === `${params.tunnelId}.cfargotunnel.com`
        : record.comment === ACTIVE_DNS_COMMENT && record.content.endsWith('.cfargotunnel.com'))
      if (legacyPlaceholder || tunnelRecord) await this.request('DELETE', path)
    } catch (error) {
      if (!(error instanceof CloudflareApiError && (error.status === 404 || error.codes.includes(81044)))) throw error
    }
  }

  private async safeDeleteTunnelOnly(tunnelId: string): Promise<void> {
    try {
      // 先清空活跃连接，否则 Cloudflare 不允许直接删除仍在连接的隧道
      await this.request('DELETE', `/accounts/${this.accountId}/cfd_tunnel/${tunnelId}/connections`)
    } catch (error) {
      if (!(error instanceof CloudflareApiError && error.status === 404)) {
        // 忽略清理连接时的非致命错误，继续尝试删除隧道
      }
    }

    try {
      await this.request('DELETE', `/accounts/${this.accountId}/cfd_tunnel/${tunnelId}`)
    } catch (error) {
      if (error instanceof CloudflareApiError && error.status === 404) {
        return
      }
      throw error
    }
  }
}
