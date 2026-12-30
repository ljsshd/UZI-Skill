#!/usr/bin/env node
// 将 vite 构建产物 dist/ 复制到 ../internal/webui/dist，
// 清理旧文件但保留 .gitkeep（跨平台，仅使用 Node 标准库）。
import { cp, mkdir, readdir, rm, writeFile } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const webRoot = join(here, '..')
const sourceDir = join(webRoot, 'dist')
const targetDir = join(webRoot, '..', 'internal', 'webui', 'dist')

async function main() {
  await mkdir(targetDir, { recursive: true })

  const entries = await readdir(targetDir)
  for (const entry of entries) {
    if (entry === '.gitkeep') continue
    await rm(join(targetDir, entry), { recursive: true, force: true })
  }

  const sourceEntries = await readdir(sourceDir)
  for (const entry of sourceEntries) {
    await cp(join(sourceDir, entry), join(targetDir, entry), { recursive: true })
  }

  await writeFile(join(targetDir, '.gitkeep'), '', { flag: 'a' })
  console.log(`copied ${sourceEntries.length} item(s) from ${sourceDir} to ${targetDir}`)
}

main().catch((err) => {
  console.error(err)
  process.exit(1)
})
