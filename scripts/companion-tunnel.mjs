#!/usr/bin/env node

import { spawn, spawnSync } from 'node:child_process'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { request } from 'node:http'
import { homedir } from 'node:os'
import { join } from 'node:path'

const tunnelName = 'subtext-home'
const directory = join(homedir(), '.cloudflared')
const configPath = join(directory, 'subtext.json')
const uuidPattern = /^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i
const dnsLabel = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/
const audiencePattern = /^[\da-f]{64}$/i
const usage = `用法
  node scripts/companion-tunnel.mjs setup <域名> <Access 团队名> <Access AUD> [网关端口]
  node scripts/companion-tunnel.mjs check
  node scripts/companion-tunnel.mjs run

setup  创建或复用 ${tunnelName}，登记 DNS，并写入 ${configPath}
check  检查隧道配置、凭据与 Subtext 回环网关
run    检查后在前台启动隧道，按 Ctrl+C 停止

默认网关端口为 17890。先在 Cloudflare 创建允许个人邮箱的 Access 应用，并运行 cloudflared tunnel login。`

function validateOptions(hostname, teamName, audience, port) {
  const labels = typeof hostname === 'string' ? hostname.split('.') : []
  if (labels.length < 2 || hostname.length > 253 || !labels.every(label => dnsLabel.test(label))) {
    throw new Error('请输入伴读域名，例如 read.example.com。')
  }
  if (!dnsLabel.test(teamName)) throw new Error('请输入 .cloudflareaccess.com 前面的 Access 团队名。')
  if (!audiencePattern.test(audience)) throw new Error('Access AUD 应为应用的 64 位十六进制 Audience Tag。')
  if (!/^\d{4,5}$/.test(port) || Number(port) < 1024 || Number(port) > 65535) {
    throw new Error('网关端口应在 1024–65535 之间。')
  }
}

function runCloudflared(args, { capture = false } = {}) {
  const result = spawnSync('cloudflared', args, {
    encoding: 'utf8',
    stdio: capture ? ['inherit', 'pipe', 'inherit'] : 'inherit',
  })
  if (result.error?.code === 'ENOENT') throw new Error('未找到 cloudflared。macOS 可用 brew install cloudflared 安装。')
  if (result.error) throw result.error
  if (result.status !== 0) throw new Error(`cloudflared ${args.slice(0, 2).join(' ')} 执行失败，请查看上方输出。`)
  return result.stdout
}

function findTunnel() {
  const list = runCloudflared(['tunnel', 'list', '--name', tunnelName, '--output', 'json'], { capture: true })
  const tunnels = JSON.parse(list) ?? []
  if (!Array.isArray(tunnels)) throw new Error('cloudflared 未返回有效的隧道列表。')
  return tunnels.find(entry => entry.name === tunnelName)
}

function setup([hostname, teamName, audience, port = '17890']) {
  hostname = hostname.toLowerCase()
  teamName = teamName.toLowerCase().replace(/\.cloudflareaccess\.com$/, '')
  validateOptions(hostname, teamName, audience, port)

  let tunnel = findTunnel()
  if (!tunnel) {
    runCloudflared(['tunnel', 'create', tunnelName])
    tunnel = findTunnel()
  }
  if (!uuidPattern.test(tunnel?.id ?? '')) throw new Error('cloudflared 未返回有效的隧道 ID。')

  const credentials = join(directory, `${tunnel.id}.json`)
  if (!existsSync(credentials)) throw new Error(`找不到命名隧道的本地凭据 ${credentials}。`)
  const config = {
    tunnel: tunnel.id,
    'credentials-file': credentials,
    ingress: [
      {
        hostname,
        service: `http://127.0.0.1:${Number(port)}`,
        originRequest: {
          httpHostHeader: hostname,
          access: { required: true, teamName, audTag: [audience] },
        },
      },
      { service: 'http_status:404' },
    ],
  }

  mkdirSync(directory, { recursive: true, mode: 0o700 })
  const stage = mkdtempSync(join(directory, '.subtext-'))
  const stagedConfig = join(stage, 'subtext.json')
  try {
    writeFileSync(stagedConfig, `${JSON.stringify(config, null, 2)}\n`, { mode: 0o600 })
    runCloudflared(['tunnel', '--config', stagedConfig, 'ingress', 'validate'])
    runCloudflared(['tunnel', 'route', 'dns', tunnel.id, hostname])
    renameSync(stagedConfig, configPath)
  } finally {
    rmSync(stage, { recursive: true, force: true })
  }
  console.log(`已保存 ${configPath}`)
  console.log(`在 Subtext 的「个人伴读网关」填写 https://${hostname} 和端口 ${Number(port)}，开启后执行 check 或 run。`)
}

function checkLocalGateway(hostname, port) {
  return new Promise((resolve, reject) => {
    const probe = request({
      hostname: '127.0.0.1',
      port,
      path: '/manifest.webmanifest',
      headers: { Host: hostname },
      signal: AbortSignal.timeout(4000),
    }, response => {
      response.resume()
      if (response.statusCode === 200 && response.headers['x-subtext-companion'] === '1') {
        resolve()
      } else if (response.statusCode === 403) {
        reject(new Error(`Subtext 未登记此域名。请在伴读网关的 HTTPS 地址填写 https://${hostname}。`))
      } else {
        reject(new Error(`端口 ${port} 未返回 Subtext 伴读页面。请确认开启的是 Subtext 个人伴读网关。`))
      }
    })
    probe.once('error', () => reject(new Error(`无法连接 127.0.0.1:${port}。请开启 Subtext 伴读网关并核对端口。`)))
    probe.end()
  })
}

async function check() {
  if (!existsSync(configPath)) throw new Error('伴读隧道尚未配置，请先执行 setup。')
  const config = JSON.parse(readFileSync(configPath, 'utf8'))
  const [origin, fallback] = config.ingress ?? []
  const access = origin?.originRequest?.access
  const port = /^http:\/\/127\.0\.0\.1:(\d+)$/.exec(origin?.service ?? '')?.[1]
  if (!uuidPattern.test(config.tunnel ?? '') || !port || origin.originRequest?.httpHostHeader !== origin.hostname
    || access?.required !== true || !Array.isArray(access.audTag) || access.audTag.length !== 1
    || config.ingress.length !== 2 || fallback?.hostname || fallback?.path || fallback?.service !== 'http_status:404') {
    throw new Error('伴读隧道配置无效。请用 setup 重新生成带 Access 校验的回环配置。')
  }
  validateOptions(origin.hostname, access.teamName ?? '', access.audTag[0], port)
  if (config['credentials-file'] !== join(directory, `${config.tunnel}.json`) || !existsSync(config['credentials-file'])) {
    throw new Error('命名隧道的本地凭据缺失，请重新执行 setup。')
  }

  runCloudflared(['tunnel', '--config', configPath, 'ingress', 'validate'])
  await checkLocalGateway(origin.hostname, Number(port))
  console.log(`Subtext 回环网关已就绪，伴读地址为 https://${origin.hostname}。`)
  return config.tunnel
}

async function main([command, ...args]) {
  if (!command || command === '--help' || command === '-h') {
    console.log(usage)
  } else if (command === 'setup' && (args.length === 3 || args.length === 4)) {
    setup(args)
  } else if ((command === 'check' || command === 'run') && args.length === 0) {
    const tunnel = await check()
    if (command === 'run') {
      const child = spawn('cloudflared', ['tunnel', '--config', configPath, 'run', tunnel], { stdio: 'inherit' })
      const forwardInterrupt = () => child.kill('SIGINT')
      const forwardTermination = () => child.kill('SIGTERM')
      process.on('SIGINT', forwardInterrupt)
      process.on('SIGTERM', forwardTermination)
      child.once('error', error => {
        console.error(error.message)
        process.exitCode = 1
      })
      child.once('close', (code, signal) => {
        process.off('SIGINT', forwardInterrupt)
        process.off('SIGTERM', forwardTermination)
        process.exitCode = code ?? (signal === 'SIGINT' ? 130 : 1)
      })
    }
  } else {
    throw new Error(usage)
  }
}

main(process.argv.slice(2)).catch(error => {
  console.error(error.message)
  process.exitCode = 1
})
