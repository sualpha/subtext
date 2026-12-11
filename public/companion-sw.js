const CACHE = 'subtext-companion-shell-v8'
const SHELL = [
  '/', '/app-icon.png', '/manifest.webmanifest', '/fonts/lxgw-wenkai/font.css',
  '/companion-icon-180.png', '/companion-icon-192.png', '/companion-icon-512.png',
]

function isAppShell(response) {
  return response.ok && !response.redirected && response.headers.get('x-subtext-companion') === '1'
}

self.addEventListener('install', event => {
  event.waitUntil((async () => {
    const manifest = await fetch('/companion-assets.json', { cache: 'no-store', redirect: 'error' })
    if (!isAppShell(manifest)) throw new Error('伴读离线资源未就绪。')
    const assets = [...SHELL, ...await manifest.json()]
    const cache = await caches.open(CACHE)
    for (const path of assets) {
      const response = await fetch(path, { cache: 'no-store', redirect: 'error' })
      if (!isAppShell(response)) throw new Error(`伴读资源不可用 ${path}`)
      await cache.put(path, response)
    }
    await self.skipWaiting()
  })())
})

self.addEventListener('activate', event => {
  event.waitUntil((async () => {
    await Promise.all((await caches.keys()).filter(name => name.startsWith('subtext-companion-shell-') && name !== CACHE)
      .map(name => caches.delete(name)))
    await self.clients.claim()
  })())
})

self.addEventListener('fetch', event => {
  const { request } = event
  const url = new URL(request.url)
  if (request.method !== 'GET' || url.origin !== self.location.origin || url.pathname.startsWith('/api/')) return
  const navigation = request.mode === 'navigate' && url.pathname === '/'
  if (!navigation && !url.pathname.startsWith('/assets/') && !url.pathname.startsWith('/fonts/') && !SHELL.includes(url.pathname)) return
  event.respondWith((async () => {
    const cache = await caches.open(CACHE)
    const key = navigation ? '/' : request
    if (!navigation) {
      const cached = await cache.match(key)
      if (cached) return cached
    }
    try {
      const response = await fetch(request)
      if (isAppShell(response)) await cache.put(key, response.clone()).catch(() => {})
      if (navigation && response.status >= 500) return await cache.match(key) || response
      return response
    } catch (error) {
      const cached = await cache.match(key)
      if (cached) return cached
      throw error
    }
  })())
})
