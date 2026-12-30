import { spawn } from 'node:child_process'
import { access, mkdir, readFile, realpath, stat } from 'node:fs/promises'
import { dirname, isAbsolute, join, relative, sep } from 'node:path'
import { fileURLToPath } from 'node:url'
import snapshots from './snapshot.mjs'

const pluginDir = dirname(fileURLToPath(import.meta.url))
const archive = 'factory-portable-2.1.0-p3-linux-x86_64.tar.gz'
const lifecycle = new Set(['install','backup','upgrade','rollback','exercise','resetLab'])
const tasks = new Set(['dispatch','review','verify','explore','gate','handoff','merge-request','record-merge','pause','resumeTask','cancel'])
const permitted = new Set([...lifecycle, ...tasks, 'import','example','enqueue','stop','resume','recover','org-doctor','dashboard','bind','probe','collect','opencode','askBot','receiveBot','inspectTransfer','importTransfer','undoTransfer'])
const children = new Set()
let closing = false

function requireValue(value, code) {
  if (!value) throw new Error(code)
  return value
}

async function exists(path) {
  try { await access(path); return true } catch (error) {
    if (error.code === 'ENOENT') return false
    throw error
  }
}

export function hostLayout(directory, profile, system = process.platform, arch = process.arch) {
  const info = { system, arch, supported:system === 'linux' && arch === 'x64' }
  if (!profile || !isAbsolute(profile)) return { ...info, blocked:'profile' }
  const [key, revision, ...extra] = relative(join(profile,'plugins'),directory).split(sep)
  if (!/^[a-z0-9-]+[.]software-factory$/.test(key) || !/^(?:[0-9a-f]{32}|[0-9a-f]{64})$/.test(revision) || extra.length) {
    return { ...info, blocked:'profile' }
  }
  return { ...info, key, revision, profile, base:join(profile,'plugins-data',key,'factory') }
}

async function prepare(layout) {
  if (!layout.supported) throw new Error('platform')
  if (layout.blocked) throw new Error(layout.blocked)
  const {profile,base,key,revision} = layout
  requireValue(await realpath(profile) === profile,'unsafePath')
  const lock = JSON.parse(await readFile(join(profile,'plugins/plugins.lock.json'),'utf8'))
  const entry = lock.plugins[key]
  requireValue(entry?.contentHash === revision,'profile')
  for (const path of [join(profile,'plugins-data'),dirname(base),base]) {
    try { await mkdir(path,{ mode:0o700 }) } catch (error) { if (error.code !== 'EEXIST') throw error }
    requireValue(await realpath(path) === path && (await stat(path)).isDirectory(),'unsafePath')
  }
  for (const binary of ['python3','git','node','bwrap']) {
    requireValue(await exists('/usr/bin/'+binary),'dependency:'+binary)
  }
  if (entry.source.kind === 'local-path') {
    const file = join(dirname(entry.source.path),archive)
    if (await exists(file)) return file
  }
  return ''
}

function engine(base, request, onStage = () => {}) {
  requireValue(base && !closing,'profile')
  return new Promise((resolveJob,reject) => {
    const child = spawn('/usr/bin/python3',['-I','-B',join(pluginDir,'engine.py'),base],{
      cwd:base, detached:true, stdio:['pipe','pipe','pipe'],
      env:{...process.env,TMPDIR:base,PYTHONDONTWRITEBYTECODE:'1',GIT_CONFIG_NOSYSTEM:'1',GIT_CONFIG_GLOBAL:'/dev/null'}
    })
    children.add(child)
    let output = '', errors = '', result
    const timer = setTimeout(() => terminate(child), 3000*1000)
    child.on('error',reject)
    child.stdin.on('error',() => {})
    child.stdin.end(JSON.stringify(request))
    child.stderr.setEncoding('utf8').on('data',part => {errors=(errors+part).slice(-800)})
    child.stdout.setEncoding('utf8').on('data',part => {
      output+=part
      if (output.length>8*1024*1024) { terminate(child); return }
      let newline
      while ((newline=output.indexOf('\n'))>=0) {
        const line=output.slice(0,newline)
        output=output.slice(newline+1)
        try {
          const message=JSON.parse(line)
          if (message.stage) onStage(message.stage)
          else result=message
        } catch { errors='invalidResponse' }
      }
    })
    child.once('close',code => {
      children.delete(child)
      clearTimeout(timer)
      if (code || !result || result.error) reject(new Error(result?.error || errors || 'commandFailed'))
      else resolveJob(result.result)
    })
  })
}

function terminate(child) {
  if (!child.pid || child.exitCode !== null) return
  try { process.kill(-child.pid,'SIGTERM') } catch { child.kill() }
}

export async function deactivate() {
  closing=true
  for (const child of children) terminate(child)
  if (children.size) await new Promise(resolveWait=>setTimeout(resolveWait,350))
  for (const child of children) {
    if (child.pid) try { process.kill(-child.pid,'SIGKILL') } catch { /* Already exited. */ }
  }
}

function checkedRequest(data) {
  const { action,task,project,contract,source,name,run,commit,mapping,executor,model,job,path,role,goal }=data
  requireValue(permitted.has(action),'unknown')
  if (tasks.has(action)) requireValue(/^[A-Za-z][A-Za-z0-9_-]{2,63}$/.test(task || ''),'taskId')
  if (action==='import') requireValue(/^[a-z][a-z0-9-]{1,48}$/.test(project || '') && isAbsolute(path),'projectPath')
  if (action==='enqueue') requireValue(contract?.id && JSON.stringify(contract).length<100000,'contract')
  return {action,task,project,contract,source,name,run,commit,mapping,executor,model,job,path,role,goal}
}

function shellQuote(value) {
  return "'" + value.replaceAll("'", "'\\''") + "'"
}

async function approval(orca,root,input) {
  const {decision,verdict,minutes}=input
  requireValue(/^D-[a-f0-9]{16}$/.test(decision) && ['approve','reject','defer'].includes(verdict),'decision')
  requireValue(Number.isInteger(minutes) && minutes>0 && minutes<=1440,'decision')
  const context = await orca.host.call('workspace.readContext',{})
  const {workspaces}=await orca.host.call('workspace.list',{})
  const workspace=workspaces.find(item=>item.id===context?.workspaceId)
  requireValue(workspace && (!workspace.hostId || workspace.hostId==='local') && !workspace.path.startsWith('\\'),'workspace')
  const command=[join(root,'ai-org'),verdict,decision,String(minutes)].map(shellQuote).join(' ')
  const {terminalId}=await orca.host.call('terminal.create',{workspaceId:workspace.id,title:'Factory · '+decision,command})
  return {terminalId,decision,pending:true}
}

export default function activate(orca) {
  closing=false
  const layout=hostLayout(pluginDir,process.env.ORCA_USER_DATA_PATH)
  let stage='checking', failure='', health=null, source='', current=null, last=null
  const managed=layout.base && join(layout.base,'site/live')
  const lab=layout.base && join(layout.base,'rehearsal/live')
  const selected=async () => (await orca.settings.get('factoryRoot'))?.trim() || managed
  snapshots(orca,async()=>managed && await exists(join(managed,'dashboard/index.html')) ? managed : null)
  function publish(next) {
    stage=next
    if (orca.host?.has?.('statusBar.update')) {
      orca.host.call('statusBar.update',{id:'factory-state',text:'Factory · '+next,tone:next==='blocked'?'warning':'accent'}).catch(()=>{})
    }
  }
  async function bootstrap(provided) {
    failure=''
    health=null
    publish('checking')
    try {
      source=await prepare(layout)
      health=await engine(layout.base,{action:'install',source:provided || source},publish)
      publish('installed')
      return health
    } catch (error) {
      failure=error.message
      publish('blocked')
      throw error
    }
  }
  function start(request) {
    requireValue(!current,'busy')
    const {action}=request
    current={action,started:Date.now()}
    if(!request.afterChange)last=null
    const operation=action==='install'?bootstrap(request.source):engine(layout.base,request,next=>{if(current) current.phase=next})
    operation.then(result=>{
      if (['rollback','upgrade'].includes(action)) {
        health=null
        publish('checking')
      }
      if(action!=='install' || !last)last={action,ok:true,result:JSON.stringify(result).slice(0,14000)}
    }).catch(error=>{last={action,ok:false,error:error.message}}).finally(()=>{
      current=null
      if (!closing && stage==='checking' && ['rollback','upgrade'].includes(action)) start({action:'install',afterChange:true})
    })
    return {started:true}
  }
  orca.panels.handle('factory.state',async ({cursor,view}={})=>{
    const root=view==='lab'?lab:await selected()
    const state={system:layout.system,arch:layout.arch,stage,failure,health,current,last,root:root || '',
      managed:root===managed && !!managed,component:!!source,language:await orca.storage.get('language') || 'en'}
    if (layout.supported && layout.base && root && !['unsafePath','profile'].includes(failure) && await exists(join(root,'data/org.db'))) {
      try { state.board=await engine(layout.base,{action:'board',root,cursor}) }
      catch (error) { state.readError=error.message }
    }
    return state
  })
  orca.panels.handle('factory.preference',async ()=>await orca.storage.get('language') || 'en')
  orca.panels.handle('factory.language',async ({language})=>{
    requireValue(['en','zh','ja','ko'].includes(language),'unknown')
    await orca.storage.set('language',language)
    return {language}
  })
  orca.panels.handle('factory.attach',async ({root})=>{
    requireValue(typeof root==='string' && (!root || isAbsolute(root)),'site')
    if (root) {
      requireValue(layout.supported && layout.base && !['profile','unsafePath'].includes(failure),'platform')
      requireValue(await realpath(root)===root && await exists(join(root,'data/org.db')),'site')
      await engine(layout.base,{action:'board',root})
    }
    await orca.settings.set('factoryRoot',root)
    return {root}
  })
  orca.panels.handle('factory.details',async ({task,view})=>{
    const root=view==='lab'?lab:await selected()
    return engine(layout.base,{action:'details',root,task})
  })
  orca.panels.handle('factory.media',async ({task,view,file,offset,video})=>{
    const root=view==='lab'?lab:await selected()
    return engine(layout.base,{action:'media',root,task,file,offset,video})
  })
  orca.panels.handle('factory.export',async ({task,file})=>{
    requireValue(stage==='installed' && await selected()===managed,'readOnly')
    requireValue(/^[A-Za-z][A-Za-z0-9_-]{2,63}$/.test(task || ''),'taskId')
    return engine(layout.base,{action:'export',task,file})
  })
  orca.panels.handle('factory.skill',async ({role})=>{
    requireValue(stage==='installed' && await selected()===managed,'readOnly')
    return engine(layout.base,{action:'botSkill',role})
  })
  orca.panels.handle('factory.bots',async ()=>{
    requireValue(stage==='installed' && await selected()===managed,'readOnly')
    return engine(layout.base,{action:'bots'})
  })
  orca.panels.handle('factory.action',async data=>{
    requireValue(data.confirmed===true,'confirm')
    if (data.action==='install') return start(checkedRequest(data))
    requireValue(layout.supported && !!layout.base,'platform')
    requireValue(await selected()===managed,'readOnly')
    const recovery=failure==='version' && ['upgrade','rollback','backup'].includes(data.action)
    requireValue(stage==='installed' || recovery,failure || 'busy')
    if (data.action==='decision') {
      requireValue(!current,'busy')
      await engine(layout.base,{action:'org-doctor'})
      return approval(orca,managed,data)
    }
    const request=checkedRequest(data)
    if (current && ['dispatch','review'].includes(current.action) && ['stop','collect'].includes(request.action)) return engine(layout.base,request)
    return start(request)
  })
  if (layout.base && layout.supported) start({action:'install'})
  else { failure=layout.supported?'profile':'platform'; publish('blocked') }
}
