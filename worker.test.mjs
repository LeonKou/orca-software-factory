import { assert, mockHost, mountWorker, test } from 'orca/testing'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import * as main from './worker.mjs'

test('refuses an uninstalled profile, separates host-owned data and detects unsupported hosts', () => {
  const profile = tmpdir()
  const key = 'local.software-factory'
  const path = join(profile,'plugins',key,'a'.repeat(64))
  const linux = main.hostLayout(path,profile,'linux','x64')
  assert.equal(linux.base,join(profile,'plugins-data',key,'factory'))
  assert.equal(linux.supported,true)
  for(const system of ['win32','darwin'])assert.equal(main.hostLayout(path,profile,system,'x64').supported,false)
  assert.equal(main.hostLayout(path,profile,'linux','arm64').supported,false)
  assert.equal(main.hostLayout(join(profile,'workspace'),profile).blocked,'profile')
  assert.equal(main.hostLayout(path,undefined).blocked,'profile')
})

test('requires confirmation and persists only a supported locale', async () => {
  const worker = await mountWorker(main, {host:mockHost({settings:{factoryRoot:''}})})
  try {
    assert.equal(await worker.request('factory.preference',{}),'en')
    await worker.request('factory.language',{language:'ko'})
    assert.equal(await worker.request('factory.preference',{}),'ko')
    await assert.rejects(worker.request('factory.language',{language:'bogus'}))
    await assert.rejects(worker.request('factory.action',{action:'install'}))
    for (const action of ['example','exercise','resetLab']) {
      await assert.rejects(worker.request('factory.action',{action,confirmed:true}), /unknown/)
    }
    await assert.rejects(worker.request('factory.action',{action:'dispatch',confirmed:true,task:'BAD'}))
  } finally {
    await worker.deactivate()
  }
})

test('initializes from shipped files in an empty data directory without fetching tools', async () => {
  if (process.platform !== 'linux' || process.arch !== 'x64') return
  const temporary = await mkdtemp(join(tmpdir(),'factory-cold-'))
  const base = join(temporary,'plugins-data','local.software-factory','factory')
  const engine = fileURLToPath(new URL('./engine.py',import.meta.url))
  const invoke = (action,params={}) => {
    const output = execFileSync('/usr/bin/python3',['-I','-B',engine,base],{
      cwd:base,encoding:'utf8',input:JSON.stringify({action,...params}),
      env:{PATH:'/usr/bin:/bin',LANG:'C.UTF-8',TMPDIR:base,HOME:temporary}
    })
    return JSON.parse(output.trim().split('\n').at(-1)).result
  }
  try {
    await mkdir(base,{recursive:true,mode:0o700})
    const first=invoke('install')
    assert.equal(first.health,'PASS')
    assert.deepEqual([first.roles,first.changed,first.commands,first.workflows,first.tools],[12,12,59,15,0])
    const empty = invoke('board')
    assert.deepEqual(empty.tasks,[])
    assert.deepEqual(empty.projects,[])
    assert.deepEqual(empty.events,[])
    assert.equal(empty.registered,0)
    assert.equal(empty.backend,null)
    assert.equal(invoke('install').changed,0)
    assert.equal(invoke('board').registered,0)
    const report=invoke('capability-report')
    assert.equal(report.binding,'unbound')
    assert.equal(Object.keys(report.roles).length,12)
    assert.equal(Object.values(report.roles).flatMap(row=>row.bound).length,59)
    const library=(name,contract={})=>invoke('library',{name,contract})
    const path=join(temporary,'references')
    const source=join(path,'review-scope')
    const skipped=join(path,'Magpie-Sessions')
    const alias=join(path,'other')
    for (const dir of [source,skipped,alias])await mkdir(dir,{recursive:true})
    const skill=(name,version='1')=>'---\nname: '+name+'\nversion: '+version+'\nlicense: MIT\ndescription: Check retries\n---\nCheck duplicate writes.'
    await writeFile(join(source,'SKILL.md'),skill('review-scope'))
    await writeFile(join(skipped,'SKILL.md'),skill('other-name'))
    await writeFile(join(alias,'SKILL.md'),skill('MAGPIE-SESSIONS'))
    const nested=join(skipped,'nested')
    await mkdir(nested)
    await writeFile(join(nested,'SKILL.md'),skill('nested'))
    assert.throws(()=>library('preview',{path:nested}))
    const entries=library('preview',{path})
    assert.deepEqual(entries.map(entry=>entry.name),['review-scope'])
    const request={path,name:'review-scope',roles:['reviewer'],trigger:'retry',reviewed:true,sha256:entries[0].sha256}
    const added=library('install',request)
    assert.deepEqual(library('install',request),added)
    assert.deepEqual(library('match',{role:'reviewer',goal:'Retry the write'}),[added])
    assert.deepEqual(library('match',{role:'builder',goal:'Retry the write'}),[])
    assert.deepEqual(library('match',{role:'reviewer',goal:'Adjust a comma'}),[])
    await writeFile(join(source,'SKILL.md'),skill('review-scope')+' Changed')
    assert.throws(()=>library('install',request))
    const replace=async (version,body,previous)=>{
      await writeFile(join(source,'SKILL.md'),skill(request.name,version)+body)
      const preview=library('preview',{path,name:request.name})
      return library('install',{...request,sha256:preview.sha256,previous})
    }
    const second=await replace('2',' New text.',added.seal)
    await assert.rejects(replace('1',' Different contents.',second.seal),error=>error.stdout.includes('libraryConflict'))
    assert.deepEqual(library('list'),[second])
    assert.deepEqual(await replace('1','',second.seal),added)
    library('remove',{name:added.name,previous:added.seal})
    assert.deepEqual(library('list'),[])
  } finally {
    await rm(temporary,{recursive:true,force:true})
  }
})

for (const strategy of ['merge','squash']) {
  test('requires current evidence before sync and registration for '+strategy, () => {
    if (process.platform !== 'linux' || process.arch !== 'x64') return
    const script=fileURLToPath(new URL('./.github/handoff_test.py',import.meta.url))
    execFileSync('/usr/bin/python3',['-I','-B',script,strategy],{
      env:{PATH:'/usr/bin:/bin',LANG:'C.UTF-8',GIT_CONFIG_NOSYSTEM:'1',GIT_CONFIG_GLOBAL:'/dev/null'}
    })
  })
}

test('reports a missing snapshot with no filesystem setting', async () => {
  const worker = await mountWorker(main, { host: mockHost({ settings:{factoryRoot:''} }) })
  assert.deepEqual(await worker.request('factory.read', {}), { disconnected:true })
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
