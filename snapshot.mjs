import { open, realpath } from 'node:fs/promises'
import { isAbsolute, join, relative, sep } from 'node:path'
import { createHash } from 'node:crypto'

const chunkSize = 384 * 1024
const snapshotLimit = 16 * 1024 * 1024
const mediaLimit = 32 * 1024 * 1024

async function readInside(root, path, limit, offset = 0, length = limit) {
  const canonical = await realpath(join(root, path))
  const local = relative(root, canonical)
  if (isAbsolute(local) || local.split(sep).includes('..') || local !== path.split('/').join(sep)) {
    throw new Error('Expected a regular file inside the factory directory')
  }
  const handle = await open(canonical, 'r')
  try {
    const stat = await handle.stat()
    if (!stat.isFile() || stat.size > limit || offset > stat.size) throw new Error('File unavailable or too large')
    const data = Buffer.alloc(Math.min(stat.size - offset, length))
    let total = 0
    while (total < data.length) {
      const { bytesRead } = await handle.read(data, total, data.length - total, offset + total)
      if (!bytesRead) throw new Error('File changed during read, refresh the panel')
      total += bytesRead
    }
    return { data, size: stat.size }
  } finally {
    await handle.close()
  }
}

function slice(data, offset) {
  if (!Number.isSafeInteger(offset) || offset < 0 || offset > data.length) throw new Error('Invalid offset')
  return { bytes: data.subarray(offset, offset + chunkSize).toString('base64'), size: data.length }
}

export default function snapshots(orca, managed) {
  let snapshot
  async function directory() {
    const root = (await orca.settings.get('factoryRoot'))?.trim()
    if (!root) return managed()
    if (!isAbsolute(root)) throw new Error('Please set an absolute factory directory')
    return realpath(root)
  }

  orca.panels.handle('factory.read', async ({ known } = {}) => {
    const root = await directory()
    if (!root) {
      snapshot = null
      return { disconnected: true }
    }
    const { data } = await readInside(root, 'dashboard/index.html', snapshotLimit)
    const revision = createHash('sha256').update(data).digest('hex')
    if (snapshot?.root !== root || snapshot.revision !== revision) {
      const page = data.toString('utf8')
      const match = page.match(/<main data-snapshot="([0-9 :T-]+)">([\s\S]*?)<\/main>/)
      const legacy = page.match(/<small>[^<]*?(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)[^<]*<\/small>[\s\S]*?<main>([\s\S]*?)<\/main>/)
      const content = match || legacy
      if (!content) throw new Error('HUD snapshot required. Run ./ai-org dashboard in the updated factory.')
      const files = new Set()
      const links = /(?:href|src)="\.\.\/((?:reports\/[\w-]+|projects\/[\w-]+\/evidence)\/(?:[\w-]+\/)*[\w.-]+\.(?:json|png|webm|zip|bin))"/g
      for (const link of content[2].matchAll(links)) files.add(link[1])
      snapshot = { root, revision, files, time: content[1], body: Buffer.from(content[2]) }
    }
    if (known === revision) return { unchanged: true }
    return { revision, time: snapshot.time, ...slice(snapshot.body, 0) }
  })

  orca.panels.handle('factory.chunk', async ({ revision, offset, file }) => {
    if (!snapshot || snapshot.root !== await directory() || revision !== snapshot.revision) {
      throw new Error('Refresh the factory snapshot')
    }
    if (file === undefined) return slice(snapshot.body, offset)
    if (!snapshot.files.has(file) || !Number.isSafeInteger(offset) || offset < 0) throw new Error('Invalid attachment')
    const { data, size } = await readInside(snapshot.root, file, mediaLimit, offset, chunkSize)
    return { bytes: data.toString('base64'), size }
  })
}
