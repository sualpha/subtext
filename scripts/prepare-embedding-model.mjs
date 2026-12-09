#!/usr/bin/env node
/**
 * 本地向量模型准备与校验脚本：准备 BAAI/bge-small-zh-v1.5 (INT8 量化 ONNX，MIT 许可)。
 *
 * 目标目录：
 *   src-tauri/resources/models/bge-small-zh-v1.5-int8/
 *     - model_quantized.onnx
 *     - tokenizer.json
 *     - config.json
 *     - LICENSE
 *     - manifest.json
 *
 * 用法：
 *   node scripts/prepare-embedding-model.mjs [--check] [--required] [--model-dir <目录>]
 *   可通过 SUBTEXT_HF_ENDPOINT 指定镜像（例如 https://hf-mirror.com）。
 */
import { createHash } from 'node:crypto'
import { createWriteStream, existsSync, mkdirSync, readFileSync, renameSync, statSync, unlinkSync, writeFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { Readable } from 'node:stream'
import { pipeline } from 'node:stream/promises'

const MODEL_ID = 'bge-small-zh-v1.5-int8'
const HF_REPO = 'Xenova/bge-small-zh-v1.5'
const UPSTREAM_REPO = 'BAAI/bge-small-zh-v1.5'

const REQUIRED_FILES = [
  { name: 'model_quantized.onnx', repoPath: 'onnx/model_quantized.onnx', minBytes: 5_000_000 },
  { name: 'tokenizer.json', repoPath: 'tokenizer.json', minBytes: 100_000 },
  { name: 'config.json', repoPath: 'config.json', minBytes: 200 },
]

const MIT_LICENSE_TEXT = `MIT License

Copyright (c) 2023 BAAI (Beijing Academy of Artificial Intelligence)

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
`

const args = process.argv.slice(2)
const dirFlag = args.indexOf('--model-dir')
if (dirFlag >= 0 && (!args[dirFlag + 1] || args[dirFlag + 1].startsWith('--'))) {
  console.error('请为 --model-dir 提供模型目录路径。')
  process.exit(1)
}
const checkOnly = args.includes('--check')
const required = args.includes('--required')
const targetDir = resolve(
  dirFlag >= 0 ? args[dirFlag + 1] : `src-tauri/resources/models/${MODEL_ID}`,
)

function sha256File(filePath) {
  const hash = createHash('sha256')
  hash.update(readFileSync(filePath))
  return hash.digest('hex')
}

function validateModelDir() {
  const missing = []
  const sizes = {}
  for (const item of REQUIRED_FILES) {
    const p = resolve(targetDir, item.name)
    const st = statSync(p, { throwIfNoEntry: false })
    if (!st?.isFile() || st.size < item.minBytes) {
      missing.push(item.name)
    } else {
      sizes[item.name] = st.size
    }
  }
  if (missing.length) {
    return { ok: false, missing, sizes }
  }
  const manifestPath = resolve(targetDir, 'manifest.json')
  if (existsSync(manifestPath)) {
    try {
      const manifest = JSON.parse(readFileSync(manifestPath, 'utf-8'))
      for (const item of REQUIRED_FILES) {
        const expected = manifest?.files?.[item.name]?.sha256
        if (expected) {
          const actual = sha256File(resolve(targetDir, item.name))
          if (actual !== expected) {
            return { ok: false, missing: [`${item.name} (SHA-256 不匹配)`], sizes }
          }
        }
      }
    } catch {
      return { ok: false, missing: ['manifest.json (格式损坏)'], sizes }
    }
  }
  return { ok: true, missing: [], sizes }
}

async function downloadFile(endpoints, repoPath, destination) {
  let lastErr = null
  for (const base of endpoints) {
    const url = `${base.replace(/\/+$/, '')}/${HF_REPO}/resolve/main/${repoPath}`
    const temp = `${destination}.part`
    try {
      console.log(`[Subtext Model] 正在下载 ${url} ...`)
      const response = await fetch(url, {
        redirect: 'follow',
        headers: { 'User-Agent': 'Subtext-Model-Preparer/0.1' },
      })
      if (!response.ok || !response.body) {
        throw new Error(`HTTP ${response.status} ${response.statusText}`)
      }
      await pipeline(Readable.fromWeb(response.body), createWriteStream(temp))
      renameSync(temp, destination)
      return url
    } catch (err) {
      lastErr = err
      try {
        if (existsSync(temp)) unlinkSync(temp)
      } catch {
        // ignore cleanup error
      }
      console.warn(`[Subtext Model] 从 ${base} 下载失败：${err instanceof Error ? err.message : err}`)
    }
  }
  throw lastErr || new Error(`无法下载 ${repoPath}`)
}

async function main() {
  const initial = validateModelDir()
  if (initial.ok) {
    const onnxMb = (initial.sizes['model_quantized.onnx'] / (1024 * 1024)).toFixed(1)
    console.log(`[Subtext Model Check] 通过。模型 ${MODEL_ID} 已就绪（ONNX ${onnxMb} MiB），目录：${targetDir}`)
    return
  }

  if (checkOnly) {
    console.error(`[Subtext Model Check] 未检测到完整模型 ${MODEL_ID}（缺失：${initial.missing.join(', ')}）。请先运行 npm run prepare:model。`)
    process.exit(required ? 1 : 0)
  }

  mkdirSync(targetDir, { recursive: true })
  const customEndpoint = (process.env.SUBTEXT_HF_ENDPOINT || '').trim()
  const endpoints = [
    ...(customEndpoint ? [customEndpoint] : []),
    'https://huggingface.co',
    'https://hf-mirror.com',
  ]

  const fileMeta = {}
  for (const item of REQUIRED_FILES) {
    const dest = resolve(targetDir, item.name)
    const st = statSync(dest, { throwIfNoEntry: false })
    if (!st?.isFile() || st.size < item.minBytes) {
      await downloadFile(endpoints, item.repoPath, dest)
    }
    const finalStat = statSync(dest)
    if (finalStat.size < item.minBytes) {
      throw new Error(`下载的文件 ${item.name} 大小异常（${finalStat.size} bytes）`)
    }
    fileMeta[item.name] = {
      bytes: finalStat.size,
      sha256: sha256File(dest),
    }
  }

  const licensePath = resolve(targetDir, 'LICENSE')
  if (!existsSync(licensePath)) {
    writeFileSync(licensePath, MIT_LICENSE_TEXT, 'utf-8')
  }

  const manifest = {
    model_id: MODEL_ID,
    source_repo: HF_REPO,
    upstream_repo: UPSTREAM_REPO,
    license: 'MIT',
    vector_dim: 512,
    max_seq_len: 512,
    pooling: 'cls',
    query_instruction: '为这个句子生成表示以用于检索相关文章：',
    prepared_at: new Date().toISOString(),
    files: fileMeta,
  }
  writeFileSync(resolve(targetDir, 'manifest.json'), JSON.stringify(manifest, null, 2) + '\n', 'utf-8')

  const verified = validateModelDir()
  if (!verified.ok) {
    throw new Error(`模型校验失败：${verified.missing.join(', ')}`)
  }
  const onnxMb = (verified.sizes['model_quantized.onnx'] / (1024 * 1024)).toFixed(1)
  console.log(`[Subtext Model] 准备完成：${MODEL_ID}（ONNX ${onnxMb} MiB），已写入 ${targetDir}`)
}

main().catch((err) => {
  console.error('[Subtext Model] 失败：', err instanceof Error ? err.message : err)
  process.exit(1)
})
