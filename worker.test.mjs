import { assert, mockHost, mountWorker, test } from 'orca/testing'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import * as main from './worker.mjs'

test('starts with sample data and no filesystem setting', async () => {
  const worker = await mountWorker(main, { host: mockHost({ settings:{factoryRoot:''} }) })
  assert.deepEqual(await worker.request('factory.read', {}), { sample:true })
  await worker.deactivate()
})

test('streams a snapshot and only its linked evidence, and rejects stale chunk requests', async () => {
  const root = await mkdtemp(join(tmpdir(),'factory-test-'))
  const host = mockHost({settings:{factoryRoot:root}})
  const worker = await mountWorker(main, { host })
  try {
    await mkdir(join(root,'dashboard'))
    await mkdir(join(root,'reports','daily'),{recursive:true})
    const file = 'reports/daily/result.json'
    await writeFile(join(root,file),'{}')
    const body = '<a href="../' + file + '">report</a>' + '文'.repeat(140000)
    const path = join(root,'dashboard','index.html')
    await writeFile(path,'<main data-snapshot="2026-01-01 12:00:00">'+body+'</main>')
    const first = await worker.request('factory.read', {})
    const {revision} = first
    const head = Buffer.from(first.bytes,'base64')
    const rest = await worker.request('factory.chunk',{ revision, offset:head.length })
    assert.equal(Buffer.concat([head,Buffer.from(rest.bytes,'base64')]).toString(),body)
    assert.deepEqual(await worker.request('factory.read',{ known:revision }),{ unchanged:true })
    const read = file => worker.request('factory.chunk',{ revision, offset:0, file })
    assert.equal(Buffer.from((await read(file)).bytes,'base64').toString(),'{}')
    await assert.rejects(read('../outside.json'))
    await assert.rejects(read('reports/daily/other.json'))
    await writeFile(path,'<main data-snapshot="2026-01-01 12:01:00">new</main>')
    await worker.request('factory.read',{})
    await assert.rejects(read(file))
    assert.deepEqual(worker.refusals,[])
  } finally {
    await worker.deactivate()
    await rm(root,{recursive:true,force:true})
  }
})
