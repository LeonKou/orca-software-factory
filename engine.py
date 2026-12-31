"""Local factory lifecycle. Only the pinned, verified factory kit can be executed."""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import signal
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.umask(0o077)
MANIFEST = 'bd2d303763200be221c72348c0bb669ca9543b1225c35651f7ea89cbee1154d2'
INDEX = '1688ccfaef60348cb967fabc34ac5affaa2737712f1e5a94a3e582216af89a7e'
DEPLOY = '5c14535d4998d8f5886f4450f4d7d0513cfec68849546b33e939d66ef14a2ed1'
PUBLIC_PREVIOUS = {'d3f9cbef94d955c5a591c6a449a560a1517fd81d2f471a152be7c81b09037673',
             'b37596dee4f4cb12f2b5b7e001a095bb92478db0081238a8cb54de78d25e3525',
             '9bc631ad01cfc208f1321a34f2fbe3ef5f67ff549a75148bcf9adca1c6708b02',
             'b900ea43b6eabb24a8af502407208e9db517b32e6acbca6298e0e80e806ddb0e',
             'b4c304951c871ddb39116b260660770b7bd94a993573b595a69b5eaa1a3f4725',
             '77b8bf602e2bec7c596bd4e1a0356c63c85f8a6d8e066fca00ad5b7d73401517'}
PREVIOUS = PUBLIC_PREVIOUS | {'ead2d63d5bbc0d2d8718c44b73ea14e980fbf90f41ce387962b47d4eed38efd4',
            '46dbac77ab742e7f9411746e420b2ea876a7f2b93301382ea9e25d77e673fb32'}
BASE = Path(sys.argv[1])
KIT = Path(__file__).resolve().parent/'runtime'
TOOLS = BASE/'verified-tools-v1'
SITE = BASE / 'site'
LIVE = SITE / 'live'
REQUEST = json.load(sys.stdin)
ACTION = REQUEST['action']


def check(value, code):
    if not value:
        raise ValueError(code)
    return value


def plain(path):
    check(path.is_absolute() and path == path.resolve(), 'unsafePath')
    return path


def document(path):
    return json.loads(plain(path).read_text())


def atomic(path, value):
    plain(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode='w', delete=False) as temp:
        json.dump(value, temp, ensure_ascii=False)
    Path(temp.name).replace(path)


def sha(path):
    value = hashlib.sha256()
    with plain(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(chunk)
    return value.hexdigest()


def run(*args, timeout=120, text=False, stdin=None, cwd=BASE):
    cmd = list(map(str, args))
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, input=stdin or '', text=True, timeout=timeout)
    if proc.returncode:
        raise ValueError((proc.stderr or proc.stdout or 'commandFailed').strip()[:1200])
    return proc.stdout.strip() if text else json.loads(proc.stdout)


def status(stage):
    print(json.dumps({'stage': stage}), flush=True)


def validate_kit(root):
    check(sha(root/'SHA256SUMS') == INDEX, 'integrity')
    entries = {'SHA256SUMS'}
    for line in (root/'SHA256SUMS').read_text().splitlines():
        digest, name = line.split('  ', 1)
        check(sha(root/name) == digest, 'integrity')
        entries.add(name)
    check(entries == {str(p.relative_to(root)) for p in root.rglob('*') if not p.is_dir() or p.is_symlink()}, 'integrity')


def helper(name,*args,**kwargs):
    return run('/usr/bin/python3','-I','-B',plain(KIT/name),*args,**kwargs)


def tool_hashes():
    check(sha(KIT/'manifest.json')==MANIFEST,'integrity')
    path=KIT/'payload/dependencies.lock.json'
    check(sha(path)==document(KIT/'manifest.json')['dependencies.lock.json'],'integrity')
    return document(path)['sha256']


def prerequisites(web=False):
    for exe in (['git','bwrap','node'] if web else ['git','bwrap']):
        check(os.access('/usr/bin/'+exe,os.X_OK),'dependency:'+exe)
    sandbox=['/usr/bin/bwrap','--unshare-all','--die-with-parent','--ro-bind','/usr','/usr',
             '--symlink','usr/lib64','/lib64','--symlink','usr/lib','/lib','--dev','/dev',
             '--proc','/proc','--tmpfs','/tmp','--','/usr/bin/true']
    run(*sandbox,text=True,timeout=10)
    if web:
        import toolchain
        toolchain.verify(TOOLS,tool_hashes(),True)


def verify_live(root, allow_previous=False):
    check(plain(root.parent/'.factory-site').read_text() == 'factory-portable-v1', 'site')
    release = root/'data/release.json'
    digest = sha(release)
    check(digest == MANIFEST or (allow_previous and digest in PREVIOUS), 'version')
    entries=document(release)
    for folder in ('organization/runtime','scripts'):
        for path in plain(root/folder).rglob('*'):
            check(not path.is_symlink() and (path.is_dir() or str(path.relative_to(root)) in entries),'integrity')
    for name, expected in entries.items():
        if not name.startswith('tools/') or ACTION in ('dispatch','review','verify','explore','handoff','gate','export','merge-request','record-merge'):
            check(sha(root/name)==expected, 'integrity')
    for name in ['data/org.db','data/platform.json','reports/organization/native.json','dashboard/index.html']:
        plain(root/name)
    return digest


def deploy(action, site, *args):
    check(sha(KIT/'deploy')==DEPLOY,'integrity')
    check(sha(KIT/'manifest.json') == MANIFEST, 'integrity')
    return helper('deploy',action,plain(site),*args,timeout=480)


def cli(root, *args):
    return run(root/'ai-org', *args, timeout=2900, cwd=root)


def setup():
    import toolchain
    validate_kit(KIT)
    status('installing')
    if LIVE.exists():
        revision=verify_live(LIVE,True)
        if revision!=MANIFEST:
            hold=plain(SITE/'rollback.json')
            check(revision in PUBLIC_PREVIOUS and not (hold.exists() and document(hold).get('target')==MANIFEST),'version')
            status('upgrade')
            try:
                deploy('update',SITE)
            except ValueError as error:
                if str(error)=='BLOCKED activeWork':
                    raise ValueError('activeWork') from None
                raise
    deploy('init',SITE)
    status('verifying')
    verify_live(LIVE)
    skills=deploy('stage-skills',SITE)
    health=deploy('doctor',SITE)
    cli(LIVE,'dashboard')
    tools=0
    limitation=''
    try:
        prerequisites()
    except (OSError,ValueError,subprocess.TimeoutExpired) as exc:
        limitation=str(exc)[:180]
    if TOOLS.exists():
        try:
            tools=toolchain.verify(TOOLS,tool_hashes(),True)
        except (OSError,ValueError,subprocess.TimeoutExpired) as exc:
            limitation=str(exc)[:180]
    return {'release':health['package'],'health':health['health'],'roles':skills['roles'],
            'changed':len(skills['changed']),'tools':tools,'host':health['host'],'limitation':limitation,
            'commands':len(document(LIVE/'organization/config/skills.json')),
            'workflows':len(document(LIVE/'organization/config/routing.yaml')),
            'sources':[s[1] for s in toolchain.SOURCES]}


def query(db, sql, *args):
    return [dict(row) for row in db.execute(sql,args)]


@contextlib.contextmanager
def database(root):
    path=plain(root/'data/org.db')
    check(path.is_file(),'site')
    with contextlib.ExitStack() as stack:
        if root!=LIVE:
            # SQLite may write a WAL index even for mode=ro. Open a stable private copy.
            scratch=Path(stack.enter_context(tempfile.TemporaryDirectory(dir=BASE)))
            wal=plain(path.with_name('org.db-wal'))
            def versions():
                return [(p,s.st_ino,s.st_size,s.st_mtime_ns) for p in (path,wal) if p.exists() for s in [p.stat()]]
            before=versions()
            for source,_,size,_ in before:
                check(source.is_file() and size<=512*1024*1024,'site')
                shutil.copyfile(source,scratch/source.name)
            check(before==versions(),'busy')
            path=scratch/path.name
        db=stack.enter_context(contextlib.closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=2)))
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA query_only=1')
        yield db


def board(root, cursor):
    path=plain(root/'data/org.db')
    with database(root) as db:
        db.execute('BEGIN')
        org = query(db,'SELECT stopped,created FROM organizations')[0]
        projects = query(db,'SELECT id,name,status FROM projects ORDER BY priority,id')
        tasks = query(db,"""SELECT id,project,status,version,attempt,priority,risk,head,updated,
            substr(json_extract(contract,'$.title'),1,200) title,
            (SELECT actor FROM task_events WHERE task=tasks.id ORDER BY id DESC LIMIT 1) actor
            FROM tasks ORDER BY updated DESC""")
        last = db.execute('SELECT coalesce(max(id),0) FROM task_events').fetchone()[0]
        epoch = hashlib.sha256((str(path)+str(path.stat().st_ino)+str(org['created'])).encode()).hexdigest()[:20]
        seen = cursor.get('id',-1) if cursor.get('epoch') == epoch else -1
        baseline = not isinstance(seen,int) or seen < 0 or seen > last
        events = [] if baseline else query(db,"""SELECT e.id,e.task,t.project,e.actor,e.at,e.previous,e.status,e.version,e.attempt,
            (SELECT id FROM agent_instances i WHERE i.task=e.task AND i.role=e.actor AND i.project=t.project AND i.started<=e.at
              AND i.started>=coalesce((SELECT max(t0.at) FROM task_events t0 WHERE t0.task=e.task AND t0.id<e.id),t.created)
              AND i.state='DONE' AND i.ended<=e.at ORDER BY i.ended DESC LIMIT 1) instance
            FROM task_events e JOIN tasks t ON e.task=t.id WHERE e.id>? ORDER BY e.id LIMIT 150""",seen)
        recent = query(db,"""SELECT e.id,e.task,t.project,e.actor,e.at,e.previous,e.status,e.version
            FROM task_events e JOIN tasks t ON e.task=t.id ORDER BY e.id DESC LIMIT 10""") if baseline else []
        position = events[-1]['id'] if events else last
        roles = query(db,'SELECT id FROM agents ORDER BY rowid')
        active = query(db,"SELECT id,role,task,project FROM agent_instances WHERE state='RUNNING'")
        flows=query(db,"SELECT id,project,workflow,subject,stage,status FROM flows WHERE status!='DONE' ORDER BY updated DESC") if root==LIVE else []
        decisions = query(db,"SELECT id,project,task,level,operation,status FROM decisions WHERE status IN ('PENDING','DEFERRED')")
        leases = db.execute('SELECT count(*) FROM task_locks').fetchone()[0]
        quality = query(db,"SELECT count(*) total,coalesce(sum(result='PASS'),0) passed FROM evidence")[0]
        quality.update(query(db,"""SELECT count(*) attempts,coalesce(sum(n>1),0) repairs,
            round(avg(ended-started),1) seconds FROM task_attempts""")[0])
        quality['blocked']=sum(t['status'] in ('BLOCKED','PAUSED','MERGE_BLOCKED','HANDOFF_BLOCKED','FAILED') for t in tasks)
        quality['reused']=db.execute("SELECT count(*) FROM audit_logs WHERE action='delivery.reuse'").fetchone()[0]
        quality['usage']=query(db,"""SELECT r.project,r.task,json_extract(r.details,'$.stage') stage,
            count(*) dispatches,count(s.id) receipts,
            count(json_extract(s.details,'$.input_tokens')) inputs,
            count(json_extract(s.details,'$.output_tokens')) outputs,
            count(json_extract(s.details,'$.cached_input_tokens')) caches,
            count(json_extract(s.details,'$.cost_usd_micros')) billed,
            sum(json_extract(s.details,'$.input_tokens')) inputTokens,
            sum(json_extract(s.details,'$.output_tokens')) outputTokens,
            sum(json_extract(s.details,'$.cached_input_tokens')) cachedTokens,
            sum(json_extract(s.details,'$.cost_usd_micros')) costMicros
            FROM audit_logs r JOIN audit_logs d ON d.action='call.sent' AND d.project=r.project
              AND d.task IS r.task AND json_extract(d.details,'$.instance')=json_extract(r.details,'$.instance')
            LEFT JOIN audit_logs s ON s.action='call.settle' AND s.project=r.project AND s.task IS r.task
              AND json_extract(s.details,'$.instance')=json_extract(r.details,'$.instance')
            WHERE r.action='call.reserve' GROUP BY r.project,r.task,stage ORDER BY max(r.id) DESC""")
        quality['unmetered']=db.execute("""SELECT count(*) FROM agent_instances i WHERE NOT EXISTS
            (SELECT 1 FROM audit_logs a WHERE a.action='call.reserve' AND json_extract(a.details,'$.instance')=i.id)""").fetchone()[0]
    backend = root/'data/platform.json'
    mode = document(backend).get('platform') if backend.exists() else None
    check(mode in (None,'orca','ade'),'binding')
    ledger = document(root/'reports/organization/native.json')
    pending=[]
    for ready in (root/'data/native-jobs').glob('job-*/ready'):
        if ready.is_fifo() and (ready.parent/'request.json').is_file() and re.fullmatch('job-[a-f0-9]{16}',ready.parent.name):
            job=document(ready.parent/'request.json')['request']
            if job['deadline']>time.time():
                pending.append({'id':ready.parent.name,'task':job['task'],'role':job['role']})
    routes={}
    if root==LIVE and ACTION=='board':
        routes=document(root/'organization/config/routing.yaml')
        for flow in flows:
            code=flow['workflow']
            check(code in routes.values() and re.fullmatch('WF-[0-9]{2}',code),'integrity')
            flow['step']=document(root/'organization/workflows'/(code+'.json'))['steps'][flow['stage']]
    verified=[]
    if mode=='orca':
        proof=KIT/'payload/organization/runtime/native_evidence.py'
        check(sha(KIT/'manifest.json')==MANIFEST and sha(proof)==document(KIT/'manifest.json')['organization/runtime/native_evidence.py'],'integrity')
        sys.path.insert(0,str(proof.parent))
        from native_evidence import summary
        verified=sorted(set(ledger)-set(summary(ledger)['pending']))
    return dict(routes=routes,flows=flows,verified=verified,recent=recent,pending=pending,epoch=epoch,id=position,more=position<last,baseline=baseline,events=events,projects=projects,tasks=tasks,
                decisions=decisions,leases=leases,stopped=bool(org['stopped']),roles=[r['id'] for r in roles],active=active,
                registered=sum(len(ledger.get(r['id'],{}).get('registered',[]))==1 for r in roles),quality=quality,backend=mode)


def details(root, task):
    with database(root) as db:
        task_info=query(db,'SELECT id,project,status,base,head,contract FROM tasks WHERE id=?',task)[0]
        contract=json.loads(task_info.pop('contract'))
        return dict(task_info,goal=contract['goal'],criteria=contract['acceptance_criteria'],
            timeline=query(db,'SELECT id,actor,status,at,reason FROM task_events WHERE task=? ORDER BY id DESC',task),
            reviews=query(db,'SELECT result,instance,findings,revision FROM reviews WHERE task=? ORDER BY at DESC',task),
            evidence=query(db,'SELECT result,profile,revision,a.path FROM evidence e JOIN artifacts a ON e.artifact=a.id WHERE e.task=? ORDER BY e.at DESC',task))


def clone_project(root, project, source):
    check(re.fullmatch('[a-z][a-z0-9-]{1,48}',project) and project not in ('registry','templates'),'projectPath')
    origin=plain(Path(source))
    check(origin.is_dir() and (origin/'.git').exists() and BASE not in origin.parents, 'projectPath')
    dest=plain(root/'examples'/project)
    git=['/usr/bin/git','-c','core.hooksPath=/dev/null','-c','core.fsmonitor=false','-c','protocol.allow=never','-c','protocol.file.allow=always']
    plain(origin/'.git')
    check(run(*git,'-C',origin,'rev-parse','--show-toplevel',text=True)==str(origin),'projectPath')
    if (origin/'.git').is_file():
        metadata=plain(Path(run(*git,'-C',origin,'rev-parse','--absolute-git-dir',text=True)))
        check(plain(metadata/'gitdir').read_text().strip()==str(origin/'.git'),'projectPath')
    if not dest.exists():
        with tempfile.TemporaryDirectory(dir=root/'examples') as tmp:
            stage=Path(tmp)/'repo'
            run(*git,'clone','--quiet','--no-local','--no-tags','--single-branch',origin,stage,text=True)
            run(*git,'-C',stage,'config','factory.source',origin,text=True)
            run(*git,'-C',stage,'remote','remove','origin',text=True)
            stage.rename(dest)
    check(run(*git,'-C',dest,'config','factory.source',text=True)==str(origin),'projectPath')
    registration=cli(root,'project-register',project,dest)
    revision=run(root/'ai-org','ade','refresh',stdin=json.dumps(dict(project=project,path=str(origin))),cwd=root)
    cli(root,'project-audit',project)
    if registration['status']=='REGISTERED':
        cli(root,'project-resume',project)
    return dict(cli(root,'project-status',project),revision=revision)


def native_binding(root):
    from native_registry import select
    mapping={}
    for role,bot in select(root,REQUEST['mapping']).items():
        kind=bot['matches'].get(role)
        check(kind in ('exact','legacy','missing'),'skill:'+role)
        entry={'id':bot['id'],'home':bot['home']}
        if kind!='exact':
            entry['skillSource']='packet'
        mapping[role]=entry
    # A previously bound role may now be classified as a known earlier template.
    # Preserve its identity and binding mode. Every invocation carries the current packet.
    if (root/'data/platform.json').exists():
        prior=verify_binding(root)
        check(prior['platform']=='orca','binding')
        for role,entry in mapping.items():
            current=prior['bots'][role]
            check(all(current[k]==entry[k] for k in ('id','home')),'binding')
            mapping[role]=current
    executor=REQUEST['executor']
    check(executor in ('native','codex'),'mapping')
    cfg=dict(platform='orca',cli=shutil.which('orca') or shutil.which('orca-ide'),bots=mapping,executor=executor)
    if executor=='codex':
        cfg['codex']=check(shutil.which('codex'),'cliMissing')
    return cfg


def bind(root, cfg):
    with tempfile.TemporaryDirectory(dir=BASE) as tmp:
        path=Path(tmp)/'binding.json'
        atomic(path,cfg)
        run(root/'platform','probe',path,cwd=root)
        result=run(root/'platform','bind',path,cwd=root)
        check(len(cli(root,'capability-test'))==12,'mapping')
        if cfg['platform']=='orca':
            result['packetSkills']=[r for r,b in cfg['bots'].items() if b.get('skillSource')=='packet']
        return result


def transfer(action):
    validate_kit(KIT)
    project=REQUEST['project']
    check(re.fullmatch('[a-z][a-z0-9-]{1,48}',project),'projectPath')
    path=plain(Path(REQUEST['path']))
    check(path.is_file() and path.stat().st_size<4100000,'site')
    # Inspect and import the same bytes, even if the source changes mid-operation.
    with tempfile.TemporaryDirectory(dir=BASE) as folder:
        copy=Path(folder)/'transfer.json'
        shutil.copyfile(path,copy)
        args=[SITE,copy,'--project',project]
        report=helper('state','inspect',*args)
        if action=='inspectTransfer':
            return report
        check(report['sha256']==REQUEST['name'],'integrity')
        operation='import' if action=='importTransfer' else 'rollback'
        return helper('state',operation,*args,timeout=480)


def verify_binding(root):
    cfg=document(root/'data/platform.json')
    if cfg['platform']=='ade':
        adapter=plain(root/'data/opencode/bridge.py')
        compatible={sha(Path(__file__).with_name('opencode_adapter.py')),
                    '75fb987807c1d1a09175d24a137c146020707a099a7190ab9694fbbd862c2691'}
        check(cfg['cli']==str(adapter) and sha(adapter) in compatible,'integrity')
        binary=check(shutil.which('opencode'),'cliMissing')
        check(document(adapter.parent/'provider.json')['binary']==str(Path(binary).resolve()),'integrity')
    else:
        check(cfg['platform']=='orca' and cfg['cli']==(shutil.which('orca') or shutil.which('orca-ide')) and (cfg.get('executor')=='native' or cfg.get('codex')==shutil.which('codex')),'integrity')
    return cfg


def operate(root):
    action=ACTION
    task=REQUEST.get('task','')
    if action=='capability-report':
        if (root/'data/platform.json').exists():
            verify_binding(root)
        return cli(root,action)
    if action=='intake':
        return run(root/'ai-org','intake',stdin=json.dumps(REQUEST['contract']),cwd=root)
    if action in ('ade','library'):
        return run(root/'ai-org',action,REQUEST['name'],stdin=json.dumps(REQUEST['contract']),cwd=root,timeout=480)
    if action=='botSkill':
        role=REQUEST['role']
        skills=document(root/'organization/config/role-skills.json')
        check(role in skills,'mapping')
        source=plain(root/'organization/skills'/('factory-'+role)/'SKILL.md')
        check(sha(source)==skills[role]['sha256'],'integrity')
        return {'role':role,'sha256':skills[role]['sha256'],'text':source.read_text()}
    if action=='bots':
        from native_registry import discover
        return discover(root)
    if action in ('challenge','collectCheck'):
        from native_registry import challenge
        cfg=verify_binding(root)
        check(cfg['platform']=='orca','binding')
        mapping={role:bot['id'] for role,bot in cfg['bots'].items()}
        return challenge(root,mapping,REQUEST['run'],REQUEST['role'],action=='collectCheck')
    if action=='installTools':
        prerequisites()
        check(os.access('/usr/bin/node',os.X_OK),'dependency:node')
        import toolchain
        def cancelled(signum,frame):
            raise ValueError('toolSource:interrupted')
        signal.signal(signal.SIGTERM,cancelled)
        count=toolchain.install(BASE,tool_hashes(),REQUEST['source'],lambda:status('installTools'))
        return {'count':count}
    if action=='bind':
        return bind(root,native_binding(root))
    if action=='opencode':
        if (root/'data/platform.json').exists():
            check(verify_binding(root)['platform']=='ade','binding')
        from opencode_adapter import configure
        return bind(root,configure(root,REQUEST.get('model','')))
    if action in ('dispatch','verify','explore'):
        with database(root) as db:
            row=db.execute("SELECT json_extract(contract,'$.verification_profile') FROM tasks WHERE id=?",(task,)).fetchone()
            check(row,'taskId')
        prerequisites(row[0]=='offline-ui')
    if action in ('verify','explore','handoff') and (root/'data/platform.json').exists():
        verify_binding(root)
    if action in ('askBot','receiveBot','collect','probe','review','dispatch'):
        check((root/'data/platform.json').exists(),'binding')
        cfg=verify_binding(root)
    if action=='askBot':
        check(cfg['platform']=='orca' and REQUEST['role'] in cfg['bots'],'mapping')
        check(re.fullmatch('run_[a-zA-Z0-9_-]+',REQUEST['run']),'runId')
        check(re.fullmatch('[a-z][a-z0-9-]{1,48}',REQUEST['project']),'projectPath')
        check(0<len(REQUEST['goal'].strip())<=2000,'contract')
        return run(root/'platform','orca-send',REQUEST['role'],REQUEST['project'],REQUEST['goal'],REQUEST['run'],cwd=root)
    if action=='receiveBot':
        check(re.fullmatch('native-[a-f0-9]{16}',REQUEST['job']),'jobId')
        return run(root/'platform','orca-receive',REQUEST['job'],cwd=root)
    if action=='probe':
        return run(root/'platform','probe',cwd=root)
    if action=='workflow':
        check(REQUEST['name'] in document(root/'organization/config/routing.yaml'),'unknown')
        check(re.fullmatch('[a-z][a-z0-9-]{1,48}',REQUEST['project']),'projectPath')
        check(0<len(REQUEST['goal'].strip())<=2000,'contract')
        return cli(root,'workflow',REQUEST['project'],REQUEST['name'],REQUEST['goal'])
    if action in ('advance','block'):
        check(re.fullmatch('WF-[a-f0-9]{16}',REQUEST['job']),'jobId')
        check(0<len(REQUEST['path'].strip())<=1000,'contract')
        return cli(root,action,REQUEST['job'],REQUEST['path'])
    if action=='import':
        return clone_project(root,REQUEST['project'],REQUEST['path'])
    if action=='enqueue':
        contract=REQUEST['contract']
        check(isinstance(contract,dict) and contract.get('id'),'contract')
        with tempfile.TemporaryDirectory(dir=BASE) as tmp:
            path=Path(tmp)/'contract.json'
            atomic(path,contract)
            return cli(root,'enqueue',path)
    if action in ('resume','org-doctor','dashboard'):
        return cli(root,action)
    if action=='resumeTask':
        return cli(root,'resume',task)
    if action in ('stage','dispatch','review','verify','explore','gate','handoff','merge-request','pause','cancel'):
        if action in ('dispatch','review') and cfg.get('executor')=='native':
            run_id=REQUEST.get('run','')
            check(re.fullmatch('run_[a-zA-Z0-9_-]+',run_id),'runId')
            os.environ['FACTORY_ORCA_RUN']=run_id
        return cli(root,action,task)
    if action=='collect':
        check(re.fullmatch('job-[a-f0-9]{16}',REQUEST['job']),'jobId')
        return run(root/'platform','collect',REQUEST['job'],cwd=root)
    if action=='export':
        file=REQUEST['file']
        check(file in ('change.patch','notes.json'),'media')
        info=details(root,task)
        check(info['status']=='READY_FOR_HANDOFF','media')
        report=cli(root,'gate',task)
        check(report['result']=='PASS','media')
        folder=plain(root/'projects'/info['project']/'releases'/task/info['head'])
        check(root/'projects' in folder.parents,'media')
        path=plain(folder/file)
        check(path.stat().st_size<=512*1024,'media')
        content=path.read_bytes()
        check(hashlib.sha256(content).hexdigest()==report['delivery'][file],'media')
        return {'text':content.decode()}
    if action=='record-merge':
        return cli(root,action,task,REQUEST['commit'])
    raise ValueError('unknown')


def main():
    plain(BASE)
    check(BASE.name=='factory' and BASE.parent.parent.name=='plugins-data','unsafePath')
    check(BASE.stat().st_uid==os.getuid() and not BASE.stat().st_mode&0o077,'unsafePath')
    root=plain(Path(REQUEST.get('root') or LIVE))
    if ACTION=='media':
        import base64
        task=REQUEST['task']
        record=details(root,task)['evidence']
        evidence=next((row for row in record if row['path']==REQUEST['file']),None)
        check(evidence,'media')
        path=plain(root/evidence['path'])
        check(root/'projects' in path.parents and path.suffix=='.json','media')
        report=document(path)
        check(report['task_id']==task,'media')
        if REQUEST.get('video'):
            path=plain(path.with_suffix('')/'session.webm')
            check(report['files']['session.webm']['path']==str(path.relative_to(root)),'media')
        offset=REQUEST.get('offset',0)
        size=path.stat().st_size
        check(type(offset)==int and 0<=offset<size<=32*1024*1024,'media')
        with path.open('rb') as stream:
            stream.seek(offset)
            return dict(size=size,bytes=base64.b64encode(stream.read(384*1024)).decode())
    if ACTION=='board':
        return board(root,REQUEST.get('cursor',{}))
    if ACTION=='details':
        return details(root,REQUEST['task'])
    inspection=ACTION in ('stage','gate') or (ACTION=='intake' and REQUEST['contract']['kind'] in ('progress','result'))
    if not inspection and ACTION not in ('collect','stop'):
        lock=plain(BASE/'operation.lock').open('a')
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('busy')
    if ACTION=='install':
        return setup()
    if ACTION=='recover':
        check(root==LIVE,'readOnly')
        check(verify_live(root,True) in PUBLIC_PREVIOUS | {MANIFEST},'version')
        recovery=deploy('recover',SITE)
        cli(root,'dashboard')
        return recovery
    if ACTION=='stop':
        verify_live(LIVE,True)
        stopped=cli(LIVE,'stop')
        cli(LIVE,'dashboard')
        return stopped
    if ACTION in ('upgrade','backup','rollback'):
        check(root==LIVE,'readOnly')
        verify_live(root,True)
        validate_kit(KIT)
        name=REQUEST['name']
        check(re.fullmatch('[a-zA-Z0-9_-]{1,64}',name),'snapshotName')
        hold=plain(SITE/'rollback.json')
        if ACTION=='rollback':
            atomic(hold,{'target':MANIFEST})
        result=deploy(ACTION,SITE,name)
        if ACTION=='upgrade':
            hold.unlink(missing_ok=True)
            deploy('stage-skills',SITE)
        verify_live(root,True)
        cli(root,'dashboard')
        return result
    check(root==LIVE,'readOnly')
    verify_live(root)
    if ACTION in ('inspectTransfer','importTransfer','undoTransfer'):
        return transfer(ACTION)
    try:
        return operate(root)
    finally:
        readonly=ACTION in ('stage','gate','intake') or (ACTION=='ade' and REQUEST.get('name')=='review')
        if not readonly and ACTION not in ('bots','botSkill','probe','dashboard','export','collect','challenge','installTools'):
            cli(root,'dashboard')


if __name__=='__main__':
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    try:
        result=main()
        print(json.dumps({'result':result},ensure_ascii=False))
    except Exception as exc:
        print(json.dumps({'error':str(exc)[:1500]},ensure_ascii=False))
        sys.exit(1)
