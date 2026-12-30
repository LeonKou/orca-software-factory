import json
import subprocess
from pathlib import Path
from core import ROOT, digest, meta, project, require, save, read, encode
from gates.web import BROWSERS, TOOLS, sandbox

BINARY=TOOLS/'bombadil/0.9.0/bombadil'
PIN='8c5d4a2963a2856931f3251630c5627b8b5e84cd1c5f02f0198f6db23c00b7a4'
SPEC=Path(__file__).with_name('property.ts')


def samples(c):
    probes=[]
    for case in c['behaviors']:
        steps=case['steps']
        if any(s['op'] not in ('count','text','checked','value') for s in steps[3:]):
            continue
        if case['check']=='negative' and [s['op'] for s in steps[:3]]==['fill','click','text']:
            field,button,feedback=steps[:3]
            effects=[dict(op=s['op'],selector=s['selector']) for s in steps[3:] if s['op'] in ('count','text','checked','value')]
            probes.append(dict(field=field['selector'],value=field['value'],button=button['selector'],
                               feedback=feedback['selector'],expected=feedback['value'],effects=effects))
    return probes


def execute(path,c,folder,name,replay=None):
    p=c['project_id']
    require(owned(p) and path.resolve()==path and path.is_file(),'仅允许隔离自有示例')
    require(path==ROOT/'examples'/p/c['allowed_paths'][0] or meta(p)/'workspaces' in path.parents,'入口超出示例范围')
    require(BINARY.is_file() and digest(BINARY)==PIN,'Bombadil 缺失或校验失败')
    chrome=BROWSERS/'chromium_headless_shell-1259/chrome-headless-shell-linux64/chrome-headless-shell'
    probes=samples(c)
    require(probes,'未找到独立可重放的异常输入')
    require(folder.resolve()==folder and meta(p)/'evidence' in folder.parents,'探索目录越界')
    folder.mkdir(parents=True,exist_ok=True)
    spec=folder/'property.ts'
    save(spec,SPEC.read_text().replace('SAMPLES',encode(probes)))
    cmd=sandbox(path,folder)+['--ro-bind',str(BINARY),'/bombadil','--setenv','CHROME','/browsers/'+str(chrome.relative_to(BROWSERS)),
                            '--','/bombadil','browser','test','--chrome-variant','headless-shell','--no-sandbox',
                            '--output-path',name+'.bin']
    cmd+=['--reproduce',replay+'.bin'] if replay else ['--time-limit','3s','--exit-on-violation']
    cmd+=['file:///app/index.html','property.ts']
    proc=subprocess.run(cmd,capture_output=True,text=True,timeout=35)
    save(folder/(name+'.log'),proc.stdout+proc.stderr)
    trace=folder/(name+'.bin')
    require(trace.is_file() and trace.stat().st_size,'Bombadil 未生成轨迹 '+proc.stderr[-360:])
    parser=sandbox(path,folder)+['--ro-bind',str(BINARY),'/bombadil','--','/bombadil','trace','--json',name+'.bin']
    parsed=subprocess.run(parser,capture_output=True,text=True,timeout=20,check=True)
    states=[json.loads(line) for line in parsed.stdout.splitlines()]
    save(folder/(name+'.json'),states)
    if states and not replay and states[-1].get('error',{}).get('kind')=='time_limit':
        states.pop()
    require(all('metadata' in s for s in states),'探索引擎报错')
    records=[s['metadata'] for s in states]
    actions=[r['action'] for r in records if r.get('action')]
    outcomes=[x['value'] for r in records for x in r['snapshots'] if x['name']=='outcome']
    violations=[v['name'] for r in records for v in r['violations']]
    require(actions and outcomes and outcomes[-1] in ('accepted','rejected'),'未实际执行异常输入')
    require(all(r['state']['url']=='file:///app/index.html' for r in records),'探索越界')
    require(proc.returncode==(2 if violations else 0),'异常探索进程失败')
    return dict(name=name,exit=proc.returncode,source=digest(path),states=len(states),trace=digest(trace),
                actions=digest(actions),count=len(actions),violations=violations,outcome=outcomes[-1])


def owned(p):
    root=ROOT/'examples'/p
    return root.resolve()==root and project(p)['root']==str(root) and read(meta(p)/'project.yaml')['description']=='隔离示例'


def run(path,c,folder):
    if not owned(c['project_id']):
        return dict(result='NOT_APPLICABLE',reason='仅限自有隔离示例')
    if not samples(c):
        return dict(result='NOT_APPLICABLE',reason='没有独立 fill/click/text 异常用例')
    baseline=ROOT/'examples'/c['project_id']/c['allowed_paths'][0]
    runs=[]
    if baseline.is_file():
        original=execute(baseline,c,folder,'baseline')
        runs.append(original)
        if original['violations']:
            require(set(original['violations'])=={'rejectsInvalidInput'},'基线出现意外异常')
            replay=execute(baseline,c,folder,'reproduce','baseline')
            require(replay['actions']==original['actions'] and replay['violations']==original['violations'],'基线异常未能复现')
            runs.append(replay)
        fixed=execute(path,c,folder,'regression','baseline')
        runs.append(fixed)
        require(fixed['actions']==original['actions'],'回归动作与原轨迹不同')
    fresh=execute(path,c,folder,'candidate')
    runs.append(fresh)
    passed=all(not r['violations'] and r['outcome']=='rejected' for r in runs if r['name'] in ('candidate','regression'))
    files={f.name:dict(path=str(f.relative_to(ROOT)),sha256=digest(f)) for f in folder.iterdir()}
    return dict(result='PASS' if passed else 'FAIL',version='0.9.0',sha256=PIN,runs=runs,files=files)


def check(data,c):
    report=data['bombadil']
    if not owned(c['project_id']) or not samples(c):
        require(report['result']=='NOT_APPLICABLE','探索范围不一致')
        return
    require(report['result']=='PASS' and report['sha256']==PIN and digest(BINARY)==PIN,'异常探索缺失或版本变化')
    folder=ROOT/Path(data['artifact_path']).with_suffix('')/'bombadil'
    for name,entry in report['files'].items():
        path=folder/name
        require(path.resolve()==path and str(path.relative_to(ROOT))==entry['path'] and digest(path)==entry['sha256'],'异常探索工件变化')
    for run in report['runs']:
        require(run['trace']==report['files'][run['name']+'.bin']['sha256'] and run['count']>0,'轨迹内容不符')
    require(report['runs'][-1]['name']=='candidate' and report['runs'][-1]['source']==data['source'],'探索版本不一致')
