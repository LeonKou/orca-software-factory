import ast
import json
import os
import resource
import stat
import subprocess
import tempfile
import time
from pathlib import Path
from core import ROOT, ORG, SECRET, clean, config, digest, encode, inside, meta, require, save


def limit_resources():
    resource.setrlimit(resource.RLIMIT_FSIZE,(1048576,1048576))
    resource.setrlimit(resource.RLIMIT_CPU,(3,3))
    resource.setrlimit(resource.RLIMIT_AS,(160*1024**2,160*1024**2))
    resource.setrlimit(resource.RLIMIT_NOFILE,(64,64))


def identity():
    return digest([digest(Path(__file__)),digest(ORG/'config/profiles.json')])


def fixture_bytes(path, replacement=None):
    # Open the current inode after every candidate invocation. Truncate only after validation.
    flags=os.O_NOFOLLOW | os.O_NONBLOCK | (os.O_RDONLY if replacement is None else os.O_WRONLY)
    with os.fdopen(os.open(path,flags),'rb' if replacement is None else 'wb') as stream:
        info=os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink==1,'测试数据须为独立普通文件')
        require(info.st_size<=1048576,'测试数据超限')
        if replacement is None:
            return stream.read(1048577)
        stream.truncate(0)
        stream.write(replacement)


def verify_code(path,contract,explore=False):
    log=[]
    checks=[]
    source=path.read_text()
    def check(condition,why):
        if not condition:
            raise AssertionError(why)
    def run(*args,code=0,raw=False,output='capture',fail_replace=False):
        cmd=['/usr/bin/bwrap','--unshare-all','--die-with-parent','--new-session','--cap-drop','ALL','--ro-bind','/usr','/usr','--symlink','usr/lib64','/lib64','--symlink','usr/lib','/lib','--dev','/dev','--proc','/proc','--tmpfs','/tmp','--ro-bind',str(path),'/app/main.py','--bind',temp,'/work','--chdir','/work','--clearenv','--setenv','LC_ALL','C.UTF-8','--','/usr/bin/python3','-I','-B','/app/main.py',*args]
        if fail_replace:
            # Only inject inside the sandbox. This process cannot touch the real project.
            script = ("import runpy,sys; from unittest.mock import patch; "
                      "sys.argv=sys.argv[1:]; "
                      "patch('os.replace',side_effect=OSError('forced replace failure')).start(); "
                      "runpy.run_path(sys.argv[0],run_name='__main__')")
            entry = cmd.index('/app/main.py',cmd.index('--'))
            cmd[entry:entry]=['-c',script]
        with tempfile.TemporaryFile() as out,tempfile.TemporaryFile() as err:
            sink=out
            if output=='dev-full':
                sink=open('/dev/full','wb')
            elif output=='closed-pipe':
                reader,writer=os.pipe()
                os.close(reader)
                sink=os.fdopen(writer,'wb')
            try:
                proc=subprocess.run(cmd,stdin=subprocess.DEVNULL,stdout=sink,stderr=err,timeout=6,preexec_fn=limit_resources,env={'PATH':'/usr/bin:/bin'})
            finally:
                if sink is not out:
                    sink.close()
            out.seek(0)
            err.seek(0)
            stdout=out.read(32768).decode()
            stderr=err.read(4096).decode()
        log.append(dict(argv=list(args),output=output,fail_replace=fail_replace,exit_code=proc.returncode,stdout=SECRET.sub('[redacted]',stdout[:1500]),stderr=SECRET.sub('[redacted]',stderr[:600])))
        check(not stderr.startswith('bwrap:'),'环境无法运行隔离驱动')
        check(proc.returncode==code if code is not None else proc.returncode>0,'退出码异常 '+str(args))
        if code!=0:
            check(bool(stderr.strip()),'缺少错误反馈')
        if raw or code!=0:
            return stdout
        return json.loads(stdout)
    try:
        compile(source,str(path),'exec')
        tree=ast.parse(source)
        check(not any(isinstance(x,ast.Call) and isinstance(x.func,ast.Name) and x.func.id in ('exec','eval') for x in ast.walk(tree)),'禁止动态代码执行')
        check(all(line==line.rstrip() for line in source.splitlines()),'行尾空白')
        checks.extend(['compile','static','whitespace'])
        with tempfile.TemporaryDirectory(prefix='ai-org-verify-') as temp:
            if contract['verification_profile']=='python-cli':
                for case in contract['cases']:
                    actual=run(*case['args'],code=case['exit'],raw=True)
                    check(actual==case['stdout'],'标准输出不匹配')
                    if 'file' in case:
                        check(fixture_bytes(inside(temp,case['file'])).decode()==case['content'],'落盘内容不匹配')
                    checks.append(case['check'])
            else:
                data=Path(temp)/'tasks.json'
                check(run('list')==[],'初始空列表')
                checks.append('empty')
                first=dict(id=1,title='检查 A 线',priority='high',done=False)
                second=dict(id=2,title='库存',priority='low',done=False)
                check(run('add','  检查 A 线  ','high')==first and run('add','库存','low')==second,'创建/编号')
                checks.append('create')
                first.update(title='复核 工位',priority='normal')
                check(run('edit','1',' 复核 工位 ','normal')==first,'编辑结果')
                checks.append('edit')
                check(run('list','all')==[first,second],'优先级和标题跨进程保存')
                checks.append('priority')
                initial=fixture_bytes(data)
                for args in [('add',' ','low'),('edit','1','bad','urgent'),('add','x','urgent'),('list','bad'),('edit','1'),('done','0')]:
                    run(*args,code=None)
                    check(fixture_bytes(data)==initial,'非法操作改变已存数据')
                checks.append('validation')
                run('done','900',code=None)
                check(fixture_bytes(data)==initial,'未知 ID 写入')
                checks.append('missing')
                first['done']=True
                check(run('done','1')==first and run('done','1')==first,'完成与幂等')
                checks.append('complete')
                check(run('list','done')==[first] and run('list','open')==[second],'完成筛选与未完成筛选')
                checks.append('filter')
                check(run('list')==[first,second] and json.loads(fixture_bytes(data).decode())==[first,second],'重启与磁盘内容不一致')
                checks.append('persist')
                first.update(title='终检',priority='low')
                check(run('edit','1','终检','low')==first and run('list')==[first,second],'编辑已完成任务回归')
                original=fixture_bytes(data)
                check(run('add','库存','low',code=None,fail_replace=True)=='','提交失败不应输出成功 JSON')
                check('forced replace failure' in log[-1]['stderr'],'未命中替换失败注入点')
                check(fixture_bytes(data)==original,'提交失败改变已存数据')
                checks.append('replace_failure')
                # A rejected write must not consume an ID, even with an identical existing task.
                for sink in ('dev-full','closed-pipe'):
                    before=fixture_bytes(data)
                    run('add','库存','low',output=sink,code=None)
                    check(fixture_bytes(data)==before,'输出失败修改了已存数据 '+sink)
                    check(list(Path(temp).iterdir())==[data],'输出失败遗留临时文件 '+sink)
                checks.append('output_failure_retry')
                third=dict(second,id=3)
                fourth=dict(second,id=4)
                check(run('add','库存','low')==third,'失败重试应只创建一条')
                check(run('add','库存','low')==fourth,'合法重复创建被吞掉')
                expected=[first,second,third,fourth]
                check(run('list')==expected and json.loads(fixture_bytes(data).decode())==expected,'重试后重启与落盘不一致')
                checks.append('legal_duplicate')
                if explore:
                    for title in ['中 文','⚙','a/b','a  b']:
                        check(run('add',title,'high')['title']==title,'字符探索')
                fixture_bytes(data,b'{invalid')
                run('add','不要覆盖','low',code=None)
                check(fixture_bytes(data).decode()=='{invalid','损坏文件被覆盖')
                checks.append('regression')
        check(set(contract['required_evidence']).issubset(checks),'断言不完整')
        return dict(result='PASS',exit_code=0,assertions=checks,actions=log)
    except Exception as exc:
        return dict(result='FAIL',exit_code=1,assertions=checks,actions=log,error=SECRET.sub('[redacted]',str(exc)[:300]))
