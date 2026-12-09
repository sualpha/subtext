#!/usr/bin/env node
/**
 * 内置开源阅读字体（霞鹜文楷 GB 屏幕阅读版 · SIL OFL 1.1）准备与完整性预检脚本。
 *
 * 目标目录：
 *   public/fonts/lxgw-wenkai/
 *     - font.css
 *     - OFL.txt
 *     - LICENSE
 *     - manifest.json
 *     - files/lxgwwenkaigbscreen-subset-*.woff2
 *
 * 用法：
 *   node scripts/prepare-fonts.mjs [--check] [--required] [--fonts-dir <目录>]
 *   可通过 SUBTEXT_WENKAI_TGZ_URL 指定镜像 tarball 地址。
 */
import { createHash } from 'node:crypto'
import {
  cpSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  renameSync,
  rmSync,
  statSync,
  writeFileSync,
} from 'node:fs'
import { dirname, join, posix, resolve } from 'node:path'
import { gunzipSync } from 'node:zlib'

const FONT_BUNDLE_ID = 'subtext-lxgw-wenkai-gb-screen-v1'
const DEFAULT_TGZ_URL =
  process.env.SUBTEXT_WENKAI_TGZ_URL ||
  'https://registry.npmjs.org/lxgw-wenkai-screen-webfont/-/lxgw-wenkai-screen-webfont-1.7.0.tgz'
const MIN_SUBSET_COUNT = 80
const WOFF2_MAGIC = Buffer.from('wOF2', 'ascii')

const args = process.argv.slice(2)
const dirFlag = args.indexOf('--fonts-dir')
if (dirFlag >= 0 && (!args[dirFlag + 1] || args[dirFlag + 1].startsWith('--'))) {
  console.error('请为 --fonts-dir 提供目标目录路径。')
  process.exit(1)
}
const checkOnly = args.includes('--check')
const required = args.includes('--required')
const targetDir = resolve(dirFlag >= 0 ? args[dirFlag + 1] : 'public/fonts/lxgw-wenkai')

function sha256Buffer(buf) {
  return createHash('sha256').update(buf).digest('hex')
}

function sha256File(filePath) {
  return sha256Buffer(readFileSync(filePath))
}

function parseTarEntries(tarBuffer) {
  const entries = new Map()
  let offset = 0
  let pendingLongName = null

  while (offset + 512 <= tarBuffer.length) {
    const header = tarBuffer.subarray(offset, offset + 512)
    offset += 512
    const isZeroBlock = header.every(byte => byte === 0)
    if (isZeroBlock) continue

    const rawName = header.subarray(0, 100).toString('utf8').replace(/\0.*$/, '')
    const prefix = header.subarray(345, 500).toString('utf8').replace(/\0.*$/, '')
    const sizeOctal = header.subarray(124, 136).toString('ascii').replace(/\0.*$/, '').trim()
    const size = sizeOctal ? parseInt(sizeOctal, 8) : 0
    const typeFlag = String.fromCharCode(header[156] || 48)

    if (!Number.isFinite(size) || size < 0 || offset + size > tarBuffer.length) {
      throw new Error('字体压缩包 TAR 结构损坏。')
    }

    const body = tarBuffer.subarray(offset, offset + size)
    offset += Math.ceil(size / 512) * 512

    if (typeFlag === 'L') {
      pendingLongName = body.toString('utf8').replace(/\0.*$/, '')
      continue
    }

    const fullName = pendingLongName || (prefix ? `${prefix}/${rawName}` : rawName)
    pendingLongName = null

    if (typeFlag === '0' || typeFlag === '\0') {
      const normalized = posix.normalize(fullName).replace(/^\/+/, '')
      entries.set(normalized, body)
    }
  }
  return entries
}

function validateFontsDir() {
  const cssPath = resolve(targetDir, 'font.css')
  const oflPath = resolve(targetDir, 'OFL.txt')
  const licPath = resolve(targetDir, 'LICENSE')
  const manifestPath = resolve(targetDir, 'manifest.json')
  const filesDir = resolve(targetDir, 'files')

  const missing = []
  if (!statSync(cssPath, { throwIfNoEntry: false })?.isFile()) missing.push('font.css')
  const oflStat = statSync(oflPath, { throwIfNoEntry: false })
  if (!oflStat?.isFile() || oflStat.size < 1000) missing.push('OFL.txt')
  if (!statSync(licPath, { throwIfNoEntry: false })?.isFile()) missing.push('LICENSE')
  if (!statSync(manifestPath, { throwIfNoEntry: false })?.isFile()) missing.push('manifest.json')
  if (!statSync(filesDir, { throwIfNoEntry: false })?.isDirectory()) missing.push('files/')
  if (missing.length) {
    return { ok: false, missing }
  }

  let manifest
  try {
    manifest = JSON.parse(readFileSync(manifestPath, 'utf8'))
  } catch {
    return { ok: false, missing: ['manifest.json (JSON 格式损坏)'] }
  }

  const fileEntries = manifest?.files && typeof manifest.files === 'object' ? Object.entries(manifest.files) : []
  const subsetEntries = fileEntries.filter(([rel]) => rel.startsWith('files/') && rel.endsWith('.woff2'))
  if (subsetEntries.length < MIN_SUBSET_COUNT) {
    return { ok: false, missing: [`woff2 分片数量不足 (${subsetEntries.length})`] }
  }

  let totalBytes = 0
  for (const [relPath, meta] of fileEntries) {
    const safeRel = posix.normalize(relPath)
    if (safeRel.startsWith('..') || safeRel.startsWith('/')) {
      return { ok: false, missing: [`非法清单路径: ${relPath}`] }
    }
    const absPath = resolve(targetDir, safeRel)
    const st = statSync(absPath, { throwIfNoEntry: false })
    if (!st?.isFile()) {
      return { ok: false, missing: [`${safeRel} (缺失)`] }
    }
    const buf = readFileSync(absPath)
    if (safeRel.endsWith('.woff2')) {
      if (buf.length < 16 || !buf.subarray(0, 4).equals(WOFF2_MAGIC)) {
        return { ok: false, missing: [`${safeRel} (非有效 WOFF2 魔数)`] }
      }
    }
    if (meta?.sha256 && sha256Buffer(buf) !== meta.sha256) {
      return { ok: false, missing: [`${safeRel} (SHA-256 校验不匹配)`] }
    }
    totalBytes += buf.length
  }

  return {
    ok: true,
    subsetCount: subsetEntries.length,
    totalBytes,
  }
}

async function prepareFonts() {
  const existing = validateFontsDir()
  if (existing.ok) {
    console.log(
      `[fonts] 内置霞鹜文楷已就绪（${existing.subsetCount} 个 WOFF2 分片，共 ${(existing.totalBytes / 1048576).toFixed(2)} MiB）。`,
    )
    return
  }
  if (checkOnly) {
    const detail = existing.missing.join(', ')
    if (required) {
      console.error(`[fonts] 缺少必需的内置开源字体资源 (${detail})。请先运行 npm run prepare:fonts。`)
      process.exit(1)
    }
    console.warn(`[fonts] 内置开源字体尚未准备 (${detail})，开发环境将自动回退至系统楷体/宋体。`)
    return
  }

  console.log(`[fonts] 正在拉取开源霞鹜文楷 GB 屏幕阅读版 (SIL OFL 1.1): ${DEFAULT_TGZ_URL}`)
  const response = await fetch(DEFAULT_TGZ_URL, {
    redirect: 'follow',
    headers: { 'User-Agent': 'Subtext/0.1 (+https://github.com/sualpha/subtext)' },
  })
  if (!response.ok) {
    throw new Error(`下载字体包失败: HTTP ${response.status}`)
  }
  const tgzBytes = Buffer.from(await response.arrayBuffer())
  const tarBytes = gunzipSync(tgzBytes)
  const entries = parseTarEntries(tarBytes)

  const rawCss = entries.get('package/lxgwwenkaigbscreen.css')
  const rawOfl = entries.get('package/OFL.txt')
  const rawLic = entries.get('package/LICENSE')
  if (!rawCss || !rawOfl || !rawLic) {
    throw new Error('字体压缩包内缺少 lxgwwenkaigbscreen.css 或 OFL.txt 许可文件。')
  }

  const normalizedCss = rawCss
    .toString('utf8')
    .replace(/font-family:\s*['"]LXGW WenKai Screen['"]\s*;/g, "font-family: 'Subtext LXGW WenKai';")

  const subsetFiles = []
  for (const [entryName, buf] of entries.entries()) {
    if (entryName.startsWith('package/files/lxgwwenkaigbscreen-subset-') && entryName.endsWith('.woff2')) {
      if (buf.length < 16 || !buf.subarray(0, 4).equals(WOFF2_MAGIC)) {
        throw new Error(`字体分片魔数校验失败: ${entryName}`)
      }
      const rel = entryName.slice('package/'.length)
      subsetFiles.push([rel, buf])
    }
  }
  subsetFiles.sort((a, b) => a[0].localeCompare(b[0]))
  if (subsetFiles.length < MIN_SUBSET_COUNT) {
    throw new Error(`提取到的霞鹜文楷 WOFF2 分片不足 (${subsetFiles.length})。`)
  }

  const parentDir = dirname(targetDir)
  mkdirSync(parentDir, { recursive: true })
  const stageRoot = mkdtempSync(join(parentDir, '.subtext-fonts-stage-'))
  const stageDir = join(stageRoot, 'lxgw-wenkai')
  try {
    mkdirSync(join(stageDir, 'files'), { recursive: true })
    const manifestFiles = {}

    const writeTracked = (relPath, buf) => {
      const dest = join(stageDir, relPath)
      writeFileSync(dest, buf)
      manifestFiles[relPath] = {
        bytes: buf.length,
        sha256: sha256Buffer(buf),
      }
    }

    writeTracked('font.css', Buffer.from(normalizedCss, 'utf8'))
    writeTracked('OFL.txt', rawOfl)
    writeTracked('LICENSE', rawLic)
    for (const [rel, buf] of subsetFiles) {
      writeTracked(rel, buf)
    }

    const manifest = {
      bundle_id: FONT_BUNDLE_ID,
      font_family: 'Subtext LXGW WenKai',
      upstream_name: 'LXGW WenKai GB Screen (霞鹜文楷 GB 屏幕阅读版)',
      license: 'SIL Open Font License 1.1',
      subset_count: subsetFiles.length,
      files: manifestFiles,
    }
    writeFileSync(join(stageDir, 'manifest.json'), JSON.stringify(manifest, null, 2) + '\n', 'utf8')

    rmSync(targetDir, { recursive: true, force: true })
    try {
      renameSync(stageDir, targetDir)
    } catch (err) {
      if (err && err.code === 'EXDEV') {
        cpSync(stageDir, targetDir, { recursive: true })
      } else {
        throw err
      }
    }
  } finally {
    rmSync(stageRoot, { recursive: true, force: true })
  }

  const verified = validateFontsDir()
  if (!verified.ok) {
    throw new Error(`字体落盘后自检失败: ${verified.missing.join(', ')}`)
  }
  console.log(
    `[fonts] 霞鹜文楷准备完成并通过 SHA-256 校验（${verified.subsetCount} 个分片，共 ${(verified.totalBytes / 1048576).toFixed(2)} MiB）。`,
  )
}

prepareFonts().catch(err => {
  console.error(`[fonts] 错误: ${err instanceof Error ? err.message : String(err)}`)
  process.exit(1)
})
