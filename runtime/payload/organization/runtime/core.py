import hashlib
import json
import os
import re
import sqlite3
import subprocess
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ORG = ROOT/'organization'
STORE = ROOT/'data/org.db'


class Refused(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise Refused(message)


def uid(prefix):
    return prefix+'-'+uuid.uuid4().hex[:16]


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def read(path):
    return json.loads(Path(path).read_text())


def config(name):
    return read(ORG/'config'/name)


def digest(data):
    if isinstance(data, Path):
        h=hashlib.sha256()
        with data.open('rb') as stream:
            for block in iter(lambda:stream.read(1024*1024),b''):
                h.update(block)
        return h.hexdigest()
    elif not isinstance(data, bytes):
        data=encode(data).encode()
    return hashlib.sha256(data).hexdigest()


def save(path, data):
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_name(uid('.write'))
    try:
        temp.write_text(data if isinstance(data,str) else json.dumps(data,ensure_ascii=False,indent=2)+'\n')
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return str(path.relative_to(ROOT))


SECRET=re.compile(r'(?i)(?:bearer\s+\S{8,}|(?:password|token|api[_-]?key|secret)\s*[:=]\s*["\x27]?[^\s,;"\x27]{6,}|-----BEGIN [\w ]*PRIVATE KEY-----|(?:gh[pousr]_|github_pat_|sk-)[\w-]{14,}|https?://[^/\s]+:[^/\s]+@)')


SENSITIVE_KEYS = {
    'password', 'passwd', 'passphrase', 'token', 'accesstoken', 'refreshtoken', 'idtoken',
    'apikey', 'secret', 'clientsecret', 'privatekey', 'authorization', 'proxyauthorization',
    'cookie', 'setcookie', 'sessiontoken', 'awssecretaccesskey', 'credentials', '密码', '密钥', '令牌',
}


def clean(value):
    """Inspect structured input before serialization and before model or storage use."""
    pending=[value]
    while pending:
        current=pending.pop()
        if isinstance(current,dict):
            for key,child in current.items():
                normalized=re.sub(r'[-_ .]','',str(key)).casefold()
                require(normalized not in SENSITIVE_KEYS or child in (None,''),'敏感字段已拒绝持久化或传送')
                pending.append(child)
        elif isinstance(current,(list,tuple)):
            pending.extend(current)
        elif isinstance(current,str):
            require(not SECRET.search(current),'疑似敏感内容，已拒绝持久化或传送')
            if current.lstrip().startswith(('{','[')):
                try:
                    pending.append(json.loads(current))
                except json.JSONDecodeError:
                    pass
    require(not SECRET.search(encode(value)),'疑似敏感内容，已拒绝持久化或传送')
    return value


class Connection(sqlite3.Connection):
    """Queue derived files until SQLite has accepted the whole transaction."""
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.after_commit=[]


def connect():
    db=sqlite3.connect(STORE,timeout=20,isolation_level=None,factory=Connection)
    db.row_factory=sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    return db


@contextmanager
def transaction():
    db=connect()
    try:
        db.execute('BEGIN IMMEDIATE')
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()
    for publish in db.after_commit:
        publish()


def rows(sql,*args,db=None):
    conn=db or connect()
    try:
        return [dict(row) for row in conn.execute(sql,args)]
    finally:
        if db is None:
            conn.close()


def one(sql,*args,db=None):
    items=rows(sql,*args,db=db)
    require(len(items)==1,'记录不存在或不唯一')
    return items[0]


def project(p,db=None):
    return one('SELECT * FROM projects WHERE id=?',p,db=db)


def task(t,db=None):
    return one('SELECT * FROM tasks WHERE id=?',t,db=db)


def managed_state(item,db=None):
    # A partial observation records Git positions, never an approved handoff.
    records=rows("""SELECT details FROM audit_logs WHERE project=? AND task=?
        AND action LIKE 'ade.%' AND action!='ade.sync-partial' ORDER BY id DESC LIMIT 1""",
        item['project'],item['id'],db=db)
    if not records:
        return {}
    state=json.loads(records[0]['details'])
    require(state['task']==item['id'] and state['project']==item['project'] and state['base']==item['base'],'registryConflict')
    return state


def meta(p):
    require(re.fullmatch('[a-z][a-z0-9-]{1,48}',p) and p not in ('registry','templates'),'项目 ID 无效')
    path=ROOT/'projects'/p
    require(path.resolve()==path,'项目元数据路径无效')
    return path


def audit(db,actor,action,p=None,t=None,details=None):
    db.execute('INSERT INTO audit_logs(actor,action,project,task,details,at) VALUES(?,?,?,?,?,?)',(actor,action,p,t,encode(clean(details)),time.time()))


def artifact(db,p,t,kind,path):
    aid=uid('A')
    db.execute('INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)',(aid,p,t,kind,str(path.relative_to(ROOT)),digest(path),time.time()))
    return aid


def git_command(root,*args):
    cmd=['git','-c','core.hooksPath=/dev/null','-c','core.fsmonitor=false','-c','commit.gpgSign=false','-c','user.name=AI Organization','-c','user.email=local@ai-org.invalid','-C',str(root),*args]
    env={'PATH':'/usr/bin:/bin','LC_ALL':'C.UTF-8','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_TERMINAL_PROMPT':'0'}
    return cmd,env


applied_index=ContextVar('applied_index',default=None)


def index_identity(index):
    # Ignore access time. A changed index inode or metadata after apply
    # invalidates our right to undo it, even when its tree is identical.
    stat=index.stat()
    return stat.st_dev,stat.st_ino,stat.st_ctime_ns,stat.st_mtime_ns


def git(root,*args):
    import bounded
    cmd,env=git_command(root,*args)
    proc=bounded.run(cmd,env=env,capture_output=True,text=True,timeout=30)
    require(proc.returncode==0,'Git '+args[0]+' 失败 '+SECRET.sub('[redacted]',proc.stderr[:240]))
    if args[:2]==('apply','--index'):
        receipt=applied_index.get()
        if receipt and receipt['path']==root and receipt['patch']==args[-1]:
            receipt['written']=index_identity(receipt['index'])
    return proc.stdout.rstrip('\n')


def scope_path(name):
    require(isinstance(name,str) and re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_./-]{0,159}',name),'仅允许相对文件名')
    parts=name.split('/')
    require(all(x and not x.startswith('.') and x not in config('permissions.yaml')['denied_paths'] for x in parts),'禁止路径')
    require(not re.search(r'(?i)(?:credentials|secrets?|id_rsa|\.pem$|\.key$|lock$|package\.json$|requirements.*txt$|pyproject\.toml$|\.lock$)',name),'受保护文件')
    return name


def inside(root,name):
    path=Path(root)/scope_path(name)
    require(path.resolve()==path and (not path.exists() or path.is_file()),'符号链接或非普通文件')
    return path


def register(p,root=None,name=None):
    dest=meta(p)
    new=root is None
    repo=(ROOT/'examples'/p) if new else Path(root).expanduser().resolve()
    with transaction() as db:
        found=rows('SELECT * FROM projects WHERE id=?',p,db=db)
        if found:
            require(found[0]['root']==str(repo),'ID 已绑定其他根目录')
            return found[0]
        require(not dest.exists() and not rows('SELECT id FROM projects WHERE root=?',str(repo),db=db),'目录已占用')
        if new:
            require(not repo.exists(),'项目目录已存在')
            repo.mkdir()
            git(repo,'init','-q','-b','main')
            git(repo,'commit','-q','--allow-empty','-m','Local baseline')
        require(repo.is_dir() and repo!=Path('/') and (ROOT not in repo.parents or ROOT/'examples' in repo.parents) and repo not in ROOT.parents and repo!=ROOT,'项目根目录无效')
        stack=[label for pattern,label in [('*.html','offline-ui'),('*.py','python'),('package.json','node'),('go.mod','go'),('Cargo.toml','rust'),('pom.xml','java')] if any(repo.glob(pattern))]
        for directory in 'context architecture business knowledge decisions tasks plans verification/features verification/journeys verification/drivers verification/assertions verification/fixtures evidence reports releases workspaces'.split():
            (dest/directory).mkdir(parents=True,exist_ok=True)
        data=dict(project_id=p,name=clean(name or p),description='托管项目' if new else '注册接管',root_path=str(clean(str(repo))),repository='git' if (repo/'.git').exists() else 'folder',technology_stack=stack,priority=2,status='ACTIVE' if new else 'REGISTERED',owners=['Human Owner'],knowledge_scope=p,budget=config('budgets.yaml')['project'],created=time.time())
        save(dest/'project.yaml',data)
        save(ROOT/'projects/registry'/f'{p}.json',dict(id=p,metadata=f'projects/{p}/project.yaml'))
        save(dest/'PROJECT.md',f"# {data['name']}\n\n{repo}\n\n上下文由 ai-org context {p} 加载。测试入口见 verification/INDEX.md。")
        save(dest/'knowledge/INDEX.md','# 项目经验\n由 ai-org learn 和 meditate 更新。')
        save(dest/'verification/INDEX.md','# 功能索引\n待建立驱动与业务断言。自动执行前需通过合同检查。')
        db.execute('INSERT INTO projects VALUES(?,?,?,?,?,?,?,?,?)',(p,data['name'],str(repo),encode(stack),2,data['status'],1,encode(data),time.time()))
        db.execute('UPDATE organizations SET current_project=coalesce(current_project,?)',(p,))
        audit(db,'portfolio','register',p,details=data)
    from discovery import available
    info=project(p)
    return dict(info,capabilities=available(info))


def context(p):
    info=project(p)
    from discovery import available
    baseline={}
    for name in ('PRINCIPLES.md','docs/PRINCIPLES.md','SYSTEM_BLUEPRINT.md','GOALS.md'):
        path=Path(info['root'])/name
        if path.resolve()==path and path.is_file() and path.stat().st_size<=1024*1024:
            baseline[name]=dict(sha256=digest(path),excerpt=path.read_text()[:1600])
    return dict(project=p,baseline=clean(baseline),name=info['name'],capabilities=available(info),stack=json.loads(info['stack']),status=info['status'],
        index=(meta(p)/'PROJECT.md').read_text()[:1300],organization=(ROOT/'brain/INDEX.md').read_text()[:800],
        principles=(ROOT/'brain/principles/CORE.md').read_text()[:2200],
        lessons=rows("SELECT details,status FROM knowledge_entries WHERE project=? AND status IN ('ACTIVE','VALIDATED','CANDIDATE') ORDER BY at DESC LIMIT 5",p),
        tasks=rows('SELECT id,status,reason,attempt,head FROM tasks WHERE project=? ORDER BY updated DESC LIMIT 12',p))


def audit_project(p):
    info=project(p)
    root=Path(info['root'])
    entries=sorted(f.name for f in root.iterdir() if not f.name.startswith('.') and f.name not in ('node_modules','secrets'))[:80]
    result=dict(stack=json.loads(info['stack']),top_level=entries,features=(meta(p)/'verification/INDEX.md').read_text()[:1500],baseline='未运行，需受信验证配置')
    if (root/'.git').exists():
        result.update(head=git(root,'rev-parse','HEAD'),dirty=bool(git(root,'status','--porcelain')))
    save(meta(p)/'context/discovery.json',clean(result))
    return result
