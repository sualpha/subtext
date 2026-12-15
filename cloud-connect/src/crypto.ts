const SLUG_ALPHABET = 'abcdefghjkmnpqrstuvwxyz23456789'

export async function sha256Hex(input: string): Promise<string> {
  const bytes = new TextEncoder().encode(input)
  const digest = await crypto.subtle.digest('SHA-256', bytes)
  return Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('')
}

export function constantTimeEqualHex(a: string, b: string): boolean {
  if (a.length !== b.length) return false
  let diff = 0
  for (let i = 0; i < a.length; i += 1) {
    diff |= a.charCodeAt(i) ^ b.charCodeAt(i)
  }
  return diff === 0
}

export function generateSubdomainSlug(length = 8): string {
  const random = new Uint8Array(length)
  crypto.getRandomValues(random)
  let out = 'r-'
  for (let i = 0; i < length; i += 1) {
    out += SLUG_ALPHABET[random[i]! % SLUG_ALPHABET.length]
  }
  return out
}

export function isValidHostId(raw: string): boolean {
  return /^[a-zA-Z0-9_-]{12,64}$/.test(raw)
}

export function isValidHostSecret(raw: string): boolean {
  return raw.length >= 24 && raw.length <= 256 && /^[\x21-\x7e]+$/.test(raw)
}

export function isValidPort(port: unknown): port is number {
  return typeof port === 'number' && Number.isInteger(port) && port >= 1024 && port <= 65535
}
