import re
import subprocess
import tempfile
import zipfile
from pathlib import Path
from core import ROOT, SECRET, digest, encode, read, require

HERE = Path(__file__).parent
TOOLS = ROOT.parents[1]/'verified-tools-v1'
BROWSERS = TOOLS/'browsers'
PROFILE = 'offline-ui'
CHECKS = ['empty','positive','negative','cancel','persist','regression']
ASSERTIONS = {'text','value','count','checked'}


def check_tools():
    lock=read(ROOT/'dependencies.lock.json')
    require(digest(ROOT/'dependencies.lock.json')==read(ROOT/'data/release.json')['dependencies.lock.json'],'依赖锁漂移')
    names={str(p.relative_to(TOOLS)) for p in TOOLS.rglob('*') if p.is_file()}
    require(names==set(lock['sha256']),'工具文件集合漂移')
    for name,expected in lock['sha256'].items():
        path=TOOLS/name
        require(path.resolve()==path and path.is_file() and digest(path)==expected,'工具缺失或变化 '+name)


def identity():
    return digest([digest(HERE/name) for name in ('web.py','browser.cjs','exploration.py','property.ts')])


def validate_map(c):
    require(len(c['allowed_paths'])==1 and c['allowed_paths'][0].endswith('.html'),'需要一个独立 HTML 入口')
    cases=c.get('behaviors')
    require(isinstance(cases,list) and 1<=len(cases)<=30,'缺少行为地图或超限')
    ids=set()
    for case in cases:
        require(isinstance(case,dict) and re.fullmatch('[A-Za-z][A-Za-z0-9_-]{1,48}',case.get('id','')) and case['id'] not in ids,'行为 ID 无效或重复')
        ids.add(case['id'])
        for key in ['entry','expected','pitfall','precondition']:
            require(isinstance(case.get(key),str) and case[key].strip(),'行为地图缺少 '+key)
        steps=case.get('steps')
        require(isinstance(steps,list) and 0<len(steps)<=30,'步骤缺失或超限')
        for step in steps:
            require(isinstance(step,dict) and set(step)<={'op','selector','value'},'无效步骤')
            op=step.get('op')
            require(op in ASSERTIONS|{'click','fill','press','reload'},'未支持的动作')
            if op!='reload':
                require(isinstance(step.get('selector'),str) and 0<len(step['selector'])<200,'定位器无效')
            if op not in ('click','reload'):
                require(type(step.get('value')) is {'count':int,'checked':bool}.get(op,str),'断言值类型错误')
        require(steps[-1]['op'] in ASSERTIONS,'每项行为都需可观察结果')
        if case.get('check')!='empty':
            require(any(s['op'] not in ASSERTIONS for s in steps),'缺少实际动作')
        if case.get('check')=='persist':
            require(any(s['op']=='reload' for s in steps),'持久化必须重载后断言')
    require(set(case.get('check') for case in cases)==set(CHECKS),'缺少关键行为类型')


def sandbox(path,output):
    command=['/usr/bin/bwrap','--unshare-all','--die-with-parent','--new-session','--cap-drop','ALL',
             '--ro-bind','/usr','/usr','--symlink','usr/lib64','/lib64','--symlink','usr/lib','/lib',
             '--symlink','usr/bin','/bin','--dev','/dev','--proc','/proc','--tmpfs','/tmp',
             '--ro-bind','/etc/fonts','/etc/fonts','--ro-bind','/etc/ld.so.cache','/etc/ld.so.cache',
             '--ro-bind',str(path),'/app/index.html','--bind',str(output),'/out','--chdir','/out',
             '--clearenv','--setenv','PATH','/usr/bin:/bin','--setenv','HOME','/tmp','--setenv','LANG','C.UTF-8']
    for folder in (BROWSERS/'chromium_headless_shell-1259',BROWSERS/'ffmpeg-1013'):
        if folder.name.startswith(('chromium','ffmpeg-')):
            command.extend(['--ro-bind',str(folder),'/browsers/'+folder.name])
    return command


def runtime():
    core=TOOLS/'playwright-core'
    require(read(core/'package.json')['version']=='1.66.0','Playwright 版本不符')
    return core


DECODER=TOOLS/'ffmpeg'


def decode(path):
    decoder=DECODER
    require(decoder.is_file(),'缺少 FFmpeg 解码器')
    proc=subprocess.run([str(decoder),'-v','error','-xerror','-i',str(path),'-an','-vf','fps=5,scale=160:100,format=gray','-f','rawvideo','-'],capture_output=True,timeout=35,check=True)
    frames=[proc.stdout[i:i+16000] for i in range(0,len(proc.stdout),16000)]
    changes=[sum(abs(a-b)>22 for a,b in zip(prev,cur)) for prev,cur in zip(frames,frames[1:])]
    visible=sum(max(frame)-min(frame)>50 for frame in frames)
    require(visible>=5 and sum(n>=20 for n in changes)>=2,'录像太短、空白或无显著画面变化')
    return dict(decoder=Path(decoder).name,sample_fps=5,sampled=len(frames),seconds=len(frames)/5,visible=visible,changed_pixels=changes)


def check_media(data,c):
    files=data['files']
    expected={'session.webm','trace.zip','run.json'}|{x['id']+'.png' for x in c['behaviors']}
    require(set(files)==expected,'录屏、Trace 或截图缺失')
    folder=ROOT/Path(data['artifact_path']).with_suffix('')
    for name,entry in files.items():
        path=folder/name
        require(path.resolve()==path and str(path.relative_to(ROOT))==entry['path'] and path.stat().st_size>0 and digest(path)==entry['sha256'],'媒体变化 '+name)
    require([x['id'] for x in data['behaviors']]==[x['id'] for x in c['behaviors']] and all(x['result']=='PASS' for x in data['behaviors']),'行为覆盖不全')
    for record,case in zip(data['behaviors'],c['behaviors']):
        actions=data['actions'][record['start']:record['end']]
        expected=[dict(step,id=case['id'],result='PASS') for step in case['steps']]
        actual=[{k:v for k,v in step.items() if k!='at'} for step in actions]
        require(actual==expected and record['screenshot']==case['id']+'.png','逐项证据不符')
    require(data['video_check']['visible']>=5,'缺少录像解码结果')
    from gates import exploration
    exploration.check(data,c)


def verify_ui(path,c,folder):
    validate_map(c)
    check_tools()
    require(folder.resolve()==folder,'证据目录越界')
    folder.mkdir(parents=True,exist_ok=False)
    report=dict(result='FAIL',exit_code=1,actions=[],assertions=[],behaviors=[],files={})
    try:
        with tempfile.TemporaryDirectory() as tmp:
            plan=Path(tmp)/'plan.json'
            plan.write_text(encode(c['behaviors']))
            cmd=sandbox(path,folder)+['--ro-bind',str(runtime()),'/runtime','--ro-bind',str(plan),'/plan.json',
                '--ro-bind',str(HERE/'browser.cjs'),'/driver.cjs','--setenv','PLAYWRIGHT_BROWSERS_PATH','/browsers']
            font=TOOLS/'fonts/NotoSansSC.otf'
            conf=Path(tmp)/'fonts.conf'
            conf.write_text('<fontconfig><include>/etc/fonts/fonts.conf</include><dir>/fonts</dir><cachedir>/tmp/fonts</cachedir></fontconfig>')
            cmd+=['--ro-bind',str(font),'/fonts/lantern.otf','--ro-bind',str(conf),'/fonts.conf','--setenv','FONTCONFIG_FILE','/fonts.conf']
            proc=subprocess.run(cmd+['--','/usr/bin/node','/driver.cjs'],capture_output=True,text=True,timeout=100)
            require(proc.returncode==0,proc.stderr[:600] or '浏览器异常退出')
        report.update(read(folder/'run.json'))
        report['assertions']=[x['check'] for x in report['behaviors'] if x['result']=='PASS']
        for file in folder.iterdir():
            require(file.is_file() and not file.is_symlink() and file.stat().st_size>0,'工件无效')
            report['files'][file.name]=dict(path=str(file.relative_to(ROOT)),sha256=digest(file),bytes=file.stat().st_size)
        for case in c['behaviors'][len(report['behaviors']):]:
            report['behaviors'].append(dict(id=case['id'],check=case['check'],result='NOT_RUN'))
        require(report['result']=='PASS' and not report['errors'],report.get('error','浏览器异常'))
        with zipfile.ZipFile(folder/'trace.zip') as trace:
            require(trace.testzip() is None and b'"type":"before"' in trace.read('trace.trace'),'Trace 缺少动作')
        report['video_check']=decode(folder/'session.webm')
        report.update(exit_code=0,result='PASS')
    except Exception as exc:
        report.update(result='FAIL',exit_code=1,error=SECRET.sub('[redacted]',str(exc)[:600]))
    from gates import exploration
    try:
        report['bombadil']=exploration.run(path,c,folder/'bombadil')
        if report['bombadil']['result']=='FAIL':
            report.update(result='FAIL',exit_code=1,error='Bombadil 发现候选异常')
    except Exception as exc:
        report['bombadil']=dict(result='BLOCKED',error=SECRET.sub('[redacted]',str(exc)[:400]))
        report.update(result='FAIL',exit_code=1,error=report.get('error') or report['bombadil']['error'])
    return report
