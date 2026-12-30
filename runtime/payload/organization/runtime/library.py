"""Opt-in local reference material. Never extract archives or execute their contents."""
import fcntl
import os
from pathlib import Path, PurePosixPath
import re
import stat
import zipfile
from core import ROOT, audit, clean, config, digest, read, require, save, transaction

STORE=ROOT/'data/reference-skills.json'
EXCLUDED={'magpie','magpie-sessions'}
SUGGESTIONS={
    'design-principles':'commander architect reviewer learning',
    'dev-principles':'architect builder reviewer verifier release evolution',
    'empirical-research':'research product verifier evolution',
    'project-goals':'commander portfolio product release secretary',
    'smart-ui-style':'product builder verifier',
}
LIMIT=16*1024*1024


def documents(source):
    path=Path(source)
    require(not EXCLUDED.intersection(part.casefold() for part in path.parts),'libraryPath')
    require(path.is_absolute() and path.resolve()==path and path!=Path('/'),'libraryPath')
    files={}
    seen=set()
    total=0

    def add(name,folder,size,load):
        nonlocal total
        parts=name.rstrip('/').split('/')
        require(len(parts)<=12 and len(name)<=320 and len(seen)<512 and
                all(re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_. -]*',s) and not s.endswith((' ','.')) for s in parts),'libraryPath')
        key='/'.join(parts).casefold()
        require(key not in seen,'libraryDuplicate')
        seen.add(key)
        total+=size
        require(total<=LIMIT and size<=2*1024*1024,'librarySize')
        if folder or set(key.split('/')) & EXCLUDED:
            return
        data=load() if name.endswith('.md') else None
        if data is not None:
            require(len(data)==size and size<=128*1024,'librarySize')
        files[PurePosixPath(name)]=data

    if path.is_dir():
        # fwalk anchors each read to its open parent, even if a directory is renamed.
        for base,dirs,names,fd in os.fwalk(path,follow_symlinks=False):
            dirs[:]=[d for d in dirs if d.casefold() not in EXCLUDED]
            for name in dirs+names:
                info=os.stat(name,dir_fd=fd,follow_symlinks=False)
                folder=stat.S_ISDIR(info.st_mode)
                require(folder or stat.S_ISREG(info.st_mode) and info.st_nlink==1,'libraryPath')
                def load():
                    with os.fdopen(os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd),'rb') as stream:
                        current=os.fstat(stream.fileno())
                        require(os.path.samestat(info,current) and current.st_nlink==1,'libraryPath')
                        return stream.read(128*1024+1)
                rel=(Path(base)/name).relative_to(path)
                add(path.name+'/'+str(rel),folder,0 if folder else info.st_size,load)
    else:
        require(path.is_file() and path.stat().st_size<=LIMIT,'librarySize')
        try:
            with zipfile.ZipFile(path) as archive:
                for entry in archive.infolist():
                    mode=stat.S_IFMT(entry.external_attr>>16)
                    require(mode in (0,stat.S_IFDIR if entry.is_dir() else stat.S_IFREG) and
                            entry.orig_filename==entry.filename and not entry.flag_bits&1 and
                            entry.compress_type in (0,8) and entry.file_size<=max(entry.compress_size,1)*100,'libraryPath')
                    add(entry.filename,entry.is_dir(),entry.file_size,lambda:archive.read(entry))
        except (zipfile.BadZipFile,RuntimeError,EOFError) as exc:
            raise ValueError('libraryPath') from exc
    return files


def parse(data):
    text=data.decode('utf-8-sig').replace('\r\n','\n')
    require('\0' not in text and text.startswith('---\n') and '\n---\n' in text[4:],'libraryMetadata')
    head,body=text[4:].split('\n---\n',1)
    meta={}
    for line in head.splitlines():
        key,sep,value=line.partition(':')
        require(sep and re.fullmatch('[a-z_-]+',key) and key not in meta,'libraryMetadata')
        meta[key]=value.strip().strip('"\'')
    name=meta.get('name','').casefold()
    require(re.fullmatch('[a-z][a-z0-9-]{1,62}',name) and not name.startswith('factory-'),'libraryMetadata')
    return name,meta,body


def scan(path):
    files=documents(path)
    entries={}
    bodies=set()
    sources=set()
    for file,raw in sorted(files.items()):
        if file.name!='SKILL.md':
            continue
        name,meta,body=parse(raw)
        if name in EXCLUDED:
            continue
        require(name==file.parent.name.casefold() or file.parent==PurePosixPath('.'),'libraryMetadata')
        require(name not in entries and len(entries)<64,'libraryDuplicate')
        source=meta.get('source','')
        content=digest(body.strip().encode())
        require(content not in bodies and (not source or source not in sources),'libraryDuplicate')
        bodies.add(content)
        sources.add(source)
        other=[p for p in files if file.parent in p.parents and p!=file]
        require(not any(p.name=='SKILL.md' for p in other),'libraryMetadata')
        ignored=sum(files[p] is None for p in other)
        version=meta.get('version','')
        reason=''
        if set(meta)-{'name','description','version','license','source','agent_created','dependencies','permissions'} or any(
                meta.get(k,'') not in ('','none','[]') for k in ('dependencies','permissions')):
            reason='libraryPermissions'
        if meta.get('license','') not in ('','MIT','Apache-2.0','BSD-3-Clause','CC0-1.0','ISC'):
            reason='libraryLicense'
        if not meta.get('description') or not body.strip() or len(raw)>16384 or re.search(
                r'(?i)ignore (?:all |the )?(?:previous|prior|system) instructions|curl .+\|\s*(?:sh|bash)|<script|忽略此前指令',body):
            reason='libraryMetadata'
        require(len(source)<=200 and len(version)<=48 and len(meta.get('license',''))<=80,'libraryMetadata')
        entries[name]=clean(dict(name=name,version=version,source=source or 'local',license=meta.get('license') or 'unverified',
            content=content,sha256=digest(raw),ignored=ignored,otherDocs=len(other)-ignored,reason=reason,
            roles=SUGGESTIONS.get(name,'').split(),text=raw.decode('utf-8-sig')))
    return entries


def registry():
    require(STORE.resolve()==STORE,'libraryPath')
    data=read(STORE) if STORE.exists() else {}
    for name,history in data.items():
        require(name not in EXCLUDED and history,'libraryConflict')
        for row in history:
            require(row['seal']==digest({k:v for k,v in row.items() if k!='seal'}) and row['name']==name and
                    set(row['roles'])<=set(config('agents.json')),'libraryConflict')
    return data


def public(row):
    return {k:v for k,v in row.items() if k!='text'}


def selected(role,goal):
    require(isinstance(goal,str) and role in config('agents.json'),'mapping')
    active=[]
    for history in registry().values():
        row=history[-1]
        if role in row['roles'] and row['trigger'].casefold() in goal.casefold():
            active.append(row)
    require(sum(len(r['text']) for r in active)<24000,'librarySize')
    return active


def supplement(role,goal,context):
    matches=selected(role,goal)
    if not matches:
        return context
    return dict(input=context,reference_material=[dict(name=r['name'],sha256=r['sha256'],material=r['text']) for r in matches])


def operate(op,params):
    lock=STORE.with_suffix('.lock')
    require(lock.resolve()==lock,'libraryPath')
    with lock.open('a') as handle:
        fcntl.flock(handle,fcntl.LOCK_EX)
        data=registry()
        name=params.get('name','').casefold()
        if op=='list':
            return [public(h[-1]) for h in data.values()]
        if op=='match':
            return [public(r) for r in selected(params['role'],params['goal'])]
        history=data.get(name,[])
        previous=history[-1]['seal'] if history else ''
        if op in ('preview','install'):
            entries=scan(params['path'])
            if op=='preview' and not name:
                return [public(row) for row in entries.values()]
            require(name in entries,'libraryMetadata')
            row=entries[name]
            if op=='preview':
                return dict(row,previous=previous)
            require(not row['reason'],row['reason'])
            require(params.get('reviewed') is True and params.get('sha256')==row['sha256'],'libraryReview')
            roles=params['roles']
            require(isinstance(roles,list) and roles and set(roles)<=set(config('agents.json')),'mapping')
            trigger=clean(params['trigger'].strip())
            require(2<=len(trigger)<=100,'libraryMetadata')
            row.update(roles=sorted(set(roles)),trigger=trigger)
            row['seal']=digest(row)
            if row['version']:
                for previous_row in history:
                    if previous_row['source']==row['source'] and previous_row['version']==row['version']:
                        require(previous_row['sha256']==row['sha256'],'libraryConflict')
            if history and history[-1]==row:
                return public(row)
            for other,records in data.items():
                prior=records[-1]
                if other==name:
                    require(prior['source']==row['source'] and (prior['sha256']==row['sha256'] or
                            prior['version'] and row['version'] and prior['version']!=row['version']),'libraryConflict')
                else:
                    require(prior['content']!=row['content'] and (row['source']=='local' or row['source']!=prior['source']),'libraryDuplicate')
            require(len(history)<12 and (history or len(data)<64),'librarySize')
            data[name]=history+[row]
        elif op in ('undo','remove'):
            require(history and (op=='remove' or len(history)>1),'libraryConflict')
            if op=='remove':
                del data[name]
            else:
                data[name]=history[:-1]
        else:
            raise ValueError('unknown')
        require(params.get('previous','')==previous,'libraryConflict')
        result=public(data[name][-1]) if name in data else dict(removed=name)
        with transaction() as db:
            audit(db,'operator','library.'+op,details=dict(name=name,previous=previous,seal=result.get('seal')))
            save(STORE,data)
        return result
