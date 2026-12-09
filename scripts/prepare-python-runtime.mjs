#!/usr/bin/env node
/**
 * 发行打包辅助脚本：检查或验证供 Tauri 打包内置的独立 Python 3.10+ 运行时目录。
 *
 * 目录约定：
 *   macOS / Linux: src-tauri/resources/python/bin/python3
 *   Windows:       src-tauri/resources/python/python.exe
 *
 * 用法：
 *   node scripts/prepare-python-runtime.mjs [--required] [--runtime-dir <便携Python目录>]
 */
import { execFileSync } from 'node:child_process'
import { realpathSync, statSync } from 'node:fs'
import { resolve } from 'node:path'

const args = process.argv.slice(2)
const dirFlag = args.indexOf('--runtime-dir')
if (dirFlag >= 0 && (!args[dirFlag + 1] || args[dirFlag + 1].startsWith('--'))) {
  console.error('请为 --runtime-dir 提供便携 Python 目录。')
  process.exit(1)
}

const required = args.includes('--required')
const targetDir = resolve(dirFlag >= 0 ? args[dirFlag + 1] : 'src-tauri/resources/python')
const isWin = process.platform === 'win32'
const candidates = isWin ? ['python.exe', 'bin/python.exe'] : ['bin/python3', 'python3']
const pythonBin = candidates.map((name) => resolve(targetDir, name))
  .find((path) => statSync(path, { throwIfNoEntry: false })?.isFile())

if (!pythonBin) {
  console.error(`[Subtext Runtime Check] 未检测到内置 Python。请将目标平台的便携 Python 3.10+ 解压至 ${targetDir}。`)
  process.exit(required ? 1 : 0)
}

const probeSource = `
import json, platform, sqlite3, ssl, sys, sysconfig, zipfile

if sys.version_info < (3, 10):
    raise SystemExit("需要 Python 3.10 或更新版本。")

try:
    _db = sqlite3.connect(":memory:")
    _db.execute("CREATE VIRTUAL TABLE _fts5_probe USING fts5(x)")
    _db.close()
except sqlite3.Error as exc:
    raise SystemExit(f"内置 Python SQLite 缺少 FTS5 扩展：{exc}")

machine = sysconfig.get_platform() if sys.platform == "win32" else platform.machine()
print(json.dumps({"prefix": sys.base_prefix, "machine": machine,
                  "python": platform.python_version(), "sqlite": sqlite3.sqlite_version}))
`

const architectures = {
  arm64: 'aarch64',
  'win-arm64': 'aarch64',
  amd64: 'x86_64',
  'win-amd64': 'x86_64',
  'win32': 'i686',
  i386: 'i686',
}

try {
  const probe = JSON.parse(execFileSync(
    pythonBin,
    ['-I', '-X', 'utf8', '-c', probeSource],
    { encoding: 'utf-8', timeout: 8000 },
  ))
  const actualPrefix = realpathSync(probe.prefix)
  const expectedDir = realpathSync(targetDir)
  const prefixMatches = isWin
    ? actualPrefix.toLowerCase() === expectedDir.toLowerCase()
    : actualPrefix === expectedDir
  if (!prefixMatches) {
    throw new Error('请提供完整的便携运行时目录。')
  }
  const targetArch = process.env.TAURI_ENV_ARCH
  const machine = probe.machine.toLowerCase()
  if (targetArch && (architectures[machine] ?? machine) !== targetArch) {
    throw new Error(`Python 架构 ${probe.machine} 与打包目标 ${targetArch} 不一致。`)
  }
  console.log(`[Subtext Runtime Check] 通过。Python ${probe.python}，SQLite ${probe.sqlite}，${probe.machine}。`)
} catch (err) {
  console.error('[Subtext Runtime Check] 内置 Python 运行时自检失败：', err instanceof Error ? err.message : err)
  process.exit(1)
}
