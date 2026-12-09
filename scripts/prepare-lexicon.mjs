#!/usr/bin/env node
/**
 * 本机离线中文词典准备与校验脚本：基于 MIT 许可的 chinese-xinhua 语料编译纯中文离线 SQLite 词库。
 *
 * 目标目录：
 *   src-tauri/resources/lexicon/
 *     - subtext_lexicon_zh.sqlite3
 *     - LICENSE
 *     - manifest.json
 *
 * 用法：
 *   node scripts/prepare-lexicon.mjs [--check] [--required] [--lexicon-dir <目录>]
 *   可通过 SUBTEXT_LEXICON_BASE_URL 指定镜像前缀（默认 https://raw.githubusercontent.com/pwxcoo/chinese-xinhua/master）。
 */
import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import {
  createWriteStream,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  renameSync,
  rmSync,
  statSync,
  writeFileSync,
} from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { Readable } from 'node:stream'
import { pipeline } from 'node:stream/promises'

const LEXICON_ID = 'subtext-lexicon-zh-v1'
const DB_FILENAME = 'subtext_lexicon_zh.sqlite3'
const MIN_DB_BYTES = 1_000_000
const DEFAULT_BASE_URL = 'https://raw.githubusercontent.com/pwxcoo/chinese-xinhua/master'

const SOURCE_FILES = [
  { name: 'word.json', repoPath: 'data/word.json', minBytes: 1_000_000 },
  { name: 'idiom.json', repoPath: 'data/idiom.json', minBytes: 500_000 },
  { name: 'ci.json', repoPath: 'data/ci.json', minBytes: 1_000_000 },
  { name: 'LICENSE', repoPath: 'LICENSE', minBytes: 100 },
]

const args = process.argv.slice(2)
const dirFlag = args.indexOf('--lexicon-dir')
if (dirFlag >= 0 && (!args[dirFlag + 1] || args[dirFlag + 1].startsWith('--'))) {
  console.error('请为 --lexicon-dir 提供词典目录路径。')
  process.exit(1)
}
const checkOnly = args.includes('--check')
const required = args.includes('--required')
const targetDir = resolve(
  dirFlag >= 0 ? args[dirFlag + 1] : 'src-tauri/resources/lexicon',
)

function sha256File(filePath) {
  const hash = createHash('sha256')
  hash.update(readFileSync(filePath))
  return hash.digest('hex')
}

function resolvePythonBin() {
  const envPy = process.env.SUBTEXT_PYTHON
  if (envPy && existsSync(envPy)) return envPy
  return process.platform === 'win32' ? 'python' : 'python3'
}

function validateLexiconDir() {
  const dbPath = resolve(targetDir, DB_FILENAME)
  const licensePath = resolve(targetDir, 'LICENSE')
  const manifestPath = resolve(targetDir, 'manifest.json')
  const missing = []
  const dbStat = statSync(dbPath, { throwIfNoEntry: false })
  if (!dbStat?.isFile() || dbStat.size < MIN_DB_BYTES) missing.push(DB_FILENAME)
  const licStat = statSync(licensePath, { throwIfNoEntry: false })
  if (!licStat?.isFile() || licStat.size < 100) missing.push('LICENSE')
  if (missing.length) {
    return { ok: false, missing }
  }
  if (existsSync(manifestPath)) {
    try {
      const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'))
      const expected = manifest?.files?.[DB_FILENAME]?.sha256
      if (expected && sha256File(dbPath) !== expected) {
        return { ok: false, missing: [`${DB_FILENAME} (SHA-256 校验失败)`] }
      }
      return { ok: true, dbBytes: dbStat.size, counts: manifest?.counts ?? {} }
    } catch {
      return { ok: false, missing: ['manifest.json (格式损坏)'] }
    }
  }
  return { ok: true, dbBytes: dbStat.size, counts: {} }
}

async function downloadFile(url, destPath) {
  const response = await fetch(url, {
    redirect: 'follow',
    headers: { 'User-Agent': 'Subtext/0.1 (+https://github.com/sualpha/subtext)' },
  })
  if (!response.ok || !response.body) {
    throw new Error(`HTTP ${response.status} ${response.statusText}`)
  }
  const tmpPath = `${destPath}.part`
  try {
    await pipeline(Readable.fromWeb(response.body), createWriteStream(tmpPath))
    renameSync(tmpPath, destPath)
  } catch (err) {
    try { rmSync(tmpPath, { force: true }) } catch {}
    throw err
  }
}

const BUILD_PY = String.raw`
import json
import re
import sqlite3
import sys
from pathlib import Path

src_dir = Path(sys.argv[1])
out_db = Path(sys.argv[2])
if out_db.exists():
    out_db.unlink()

WS_MULTI = re.compile(r"[ \t\r\f\v]+")
NL_MULTI = re.compile(r"\n{3,}")

def clean_text(raw, limit=640):
    if not raw:
        return ""
    lines = [WS_MULTI.sub(" ", line).strip() for line in str(raw).splitlines()]
    text = "\n".join(line for line in lines if line)
    text = NL_MULTI.sub("\n\n", text).strip()
    if len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return text

conn = sqlite3.connect(str(out_db))
conn.execute("PRAGMA journal_mode = OFF")
conn.execute("PRAGMA synchronous = OFF")
conn.execute("PRAGMA page_size = 4096")
conn.executescript("""
CREATE TABLE lexicon_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE trad_to_simp (
    trad TEXT PRIMARY KEY,
    simp TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE lexicon_chars (
    ch TEXT PRIMARY KEY,
    pinyin TEXT NOT NULL,
    radical TEXT NOT NULL,
    strokes INTEGER NOT NULL,
    oldword TEXT NOT NULL,
    explanation TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE lexicon_idioms (
    word TEXT PRIMARY KEY,
    pinyin TEXT NOT NULL,
    explanation TEXT NOT NULL,
    derivation TEXT NOT NULL,
    example TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE lexicon_words (
    word TEXT PRIMARY KEY,
    explanation TEXT NOT NULL
) WITHOUT ROWID;
""")

words_raw = json.loads((src_dir / "word.json").read_text(encoding="utf-8"))
char_rows = []
trad_map = {}
seen_chars = set()
for item in words_raw:
    if not isinstance(item, dict):
        continue
    ch = str(item.get("word") or "").strip()
    if len(ch) != 1 or ch in seen_chars:
        continue
    seen_chars.add(ch)
    pinyin = clean_text(item.get("pinyin") or "", 64)
    radical = clean_text(item.get("radicals") or "", 12)
    try:
        strokes = int(str(item.get("strokes") or "0").strip() or "0")
    except ValueError:
        strokes = 0
    oldword = str(item.get("oldword") or "").strip()
    if len(oldword) != 1 or oldword == ch:
        oldword = ""
    else:
        trad_map.setdefault(oldword, ch)
    explanation = clean_text(item.get("explanation") or "", 560)
    if not explanation and not pinyin:
        continue
    char_rows.append((ch, pinyin, radical, strokes, oldword, explanation))

conn.executemany(
    "INSERT OR IGNORE INTO lexicon_chars (ch, pinyin, radical, strokes, oldword, explanation) VALUES (?, ?, ?, ?, ?, ?)",
    char_rows,
)
conn.executemany(
    "INSERT OR IGNORE INTO trad_to_simp (trad, simp) VALUES (?, ?)",
    list(trad_map.items()),
)

idioms_raw = json.loads((src_dir / "idiom.json").read_text(encoding="utf-8"))
idiom_rows = []
seen_idioms = set()
for item in idioms_raw:
    if not isinstance(item, dict):
        continue
    w = str(item.get("word") or "").strip()
    if not w or len(w) > 24 or w in seen_idioms:
        continue
    seen_idioms.add(w)
    pinyin = clean_text(item.get("pinyin") or "", 120)
    explanation = clean_text(item.get("explanation") or "", 420)
    derivation = clean_text(item.get("derivation") or "", 260)
    example = clean_text(item.get("example") or "", 220)
    if not explanation:
        continue
    idiom_rows.append((w, pinyin, explanation, derivation, example))

conn.executemany(
    "INSERT OR IGNORE INTO lexicon_idioms (word, pinyin, explanation, derivation, example) VALUES (?, ?, ?, ?, ?)",
    idiom_rows,
)

ci_raw = json.loads((src_dir / "ci.json").read_text(encoding="utf-8"))
word_rows = []
seen_words = set()
for item in ci_raw:
    if not isinstance(item, dict):
        continue
    w = str(item.get("ci") or "").strip()
    if not w or len(w) > 24 or w in seen_words:
        continue
    seen_words.add(w)
    explanation = clean_text(item.get("explanation") or "", 360)
    if not explanation:
        continue
    word_rows.append((w, explanation))

conn.executemany(
    "INSERT OR IGNORE INTO lexicon_words (word, explanation) VALUES (?, ?)",
    word_rows,
)

counts = {
    "chars": len(char_rows),
    "idioms": len(idiom_rows),
    "words": len(word_rows),
    "trad_mappings": len(trad_map),
}
conn.executemany(
    "INSERT INTO lexicon_meta (key, value) VALUES (?, ?)",
    [
        ("lexicon_id", "subtext-lexicon-zh-v1"),
        ("license", "MIT (chinese-xinhua)"),
        ("counts_json", json.dumps(counts, ensure_ascii=False)),
    ],
)
conn.commit()
conn.execute("VACUUM")
conn.close()
print(json.dumps(counts, ensure_ascii=False))
`

async function prepareLexicon() {
  const existing = validateLexiconDir()
  if (existing.ok) {
    const mb = (existing.dbBytes / (1024 * 1024)).toFixed(2)
    console.log(`离线中文词典已就绪：${targetDir}（${mb} MiB，${JSON.stringify(existing.counts)}）`)
    return
  }

  mkdirSync(targetDir, { recursive: true })
  const baseUrl = (process.env.SUBTEXT_LEXICON_BASE_URL || DEFAULT_BASE_URL).replace(/\/+$/, '')
  const workDir = mkdtempSync(join(tmpdir(), 'subtext-lexicon-'))

  try {
    for (const item of SOURCE_FILES) {
      const url = `${baseUrl}/${item.repoPath}`
      const dest = join(workDir, item.name)
      console.log(`下载词源 ${item.name} ← ${url}`)
      await downloadFile(url, dest)
      const st = statSync(dest)
      if (st.size < item.minBytes) {
        throw new Error(`${item.name} 大小异常（${st.size} 字节）`)
      }
      console.log(`  完成：${(st.size / (1024 * 1024)).toFixed(2)} MiB`)
    }

    const tmpDb = join(targetDir, `${DB_FILENAME}.tmp`)
    const finalDb = join(targetDir, DB_FILENAME)
    console.log('正在编译纯中文离线词典 SQLite 数据库…')
    const pyBin = resolvePythonBin()
    const stdout = execFileSync(pyBin, ['-I', '-X', 'utf8', '-c', BUILD_PY, workDir, tmpDb], {
      encoding: 'utf8',
      maxBuffer: 16 * 1024 * 1024,
    }).trim()
    const counts = JSON.parse(stdout || '{}')
    renameSync(tmpDb, finalDb)

    const licenseText = readFileSync(join(workDir, 'LICENSE'), 'utf8')
    writeFileSync(resolve(targetDir, 'LICENSE'), licenseText, 'utf8')

    const dbStat = statSync(finalDb)
    const manifest = {
      lexicon_id: LEXICON_ID,
      upstream_repo: 'pwxcoo/chinese-xinhua',
      license: 'MIT',
      prepared_at: new Date().toISOString(),
      counts,
      files: {
        [DB_FILENAME]: {
          bytes: dbStat.size,
          sha256: sha256File(finalDb),
        },
      },
    }
    writeFileSync(resolve(targetDir, 'manifest.json'), JSON.stringify(manifest, null, 2) + '\n', 'utf8')
    console.log(
      `离线中文词典构建完成：${finalDb}（${(dbStat.size / (1024 * 1024)).toFixed(2)} MiB，汉字 ${counts.chars} / 成语 ${counts.idioms} / 词语 ${counts.words}）`,
    )
  } finally {
    rmSync(workDir, { recursive: true, force: true })
  }
}

if (checkOnly) {
  const res = validateLexiconDir()
  if (res.ok) {
    const mb = (res.dbBytes / (1024 * 1024)).toFixed(2)
    console.log(`离线中文词典校验通过：${targetDir}（${mb} MiB）`)
    process.exit(0)
  }
  const msg = `离线中文词典未就绪（${targetDir}），缺少或损坏：${res.missing.join(', ')}。请运行 npm run prepare:lexicon`
  if (required) {
    console.error(msg)
    process.exit(1)
  }
  console.warn(msg)
  process.exit(0)
} else {
  prepareLexicon().catch((err) => {
    console.error(`准备离线中文词典失败：${err.message}`)
    process.exit(1)
  })
}
