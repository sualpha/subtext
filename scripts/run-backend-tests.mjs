#!/usr/bin/env node
/**
 * 跨平台 Python 后端测试启动器（macOS / Linux / Windows）。
 * 优先级：SUBTEXT_PYTHON 环境变量 -> 内置便携 Python -> python3 / python。
 */
import { spawnSync } from 'node:child_process'
import { existsSync } from 'node:fs'
import { resolve } from 'node:path'

function resolvePythonCandidates() {
  const envPy = (process.env.SUBTEXT_PYTHON || '').trim()
  if (envPy && existsSync(envPy)) return [envPy]

  const isWin = process.platform === 'win32'
  const bundled = isWin
    ? [resolve('src-tauri/resources/python/python.exe'), resolve('src-tauri/resources/python/bin/python.exe')]
    : [resolve('src-tauri/resources/python/bin/python3'), resolve('src-tauri/resources/python/python3')]
  const hit = bundled.find((p) => existsSync(p))
  if (hit) return [hit]

  return isWin ? ['python', 'py'] : ['python3', 'python']
}

const extraArgs = process.argv.slice(2)
const unittestArgs = ['-m', 'unittest', ...(extraArgs.length ? extraArgs : ['discover', '-s', 'backend/tests', '-t', '.'])]

for (const candidate of resolvePythonCandidates()) {
  const probe = spawnSync(candidate, ['--version'], { stdio: 'ignore' })
  if (probe.error || probe.status !== 0) continue

  const res = spawnSync(candidate, ['-X', 'utf8', ...unittestArgs], { stdio: 'inherit' })
  process.exit(res.status ?? 1)
}

console.error('[Subtext Test] 未找到可用的 Python 3.10+ 解释器，请安装 Python 或通过 SUBTEXT_PYTHON 指定路径。')
process.exit(1)
