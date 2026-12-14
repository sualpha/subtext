import { copyFile, cp, mkdir, rm } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { join } from 'node:path'

const source = fileURLToPath(new URL('../backend/', import.meta.url))
const target = fileURLToPath(new URL('../src-tauri/resources/backend/', import.meta.url))
const modules = ['core', 'library', 'research']

await rm(target, { recursive: true, force: true })
await mkdir(target, { recursive: true })
await copyFile(join(source, 'cli.py'), join(target, 'cli.py'))
for (const name of modules) {
  await cp(join(source, name), join(target, name), {
    recursive: true,
    filter: path => !path.split(/[\\/]/).includes('__pycache__'),
  })
}
