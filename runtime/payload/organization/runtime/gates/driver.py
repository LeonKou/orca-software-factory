import ast
import os
import resource
import stat
import subprocess
import tempfile
from pathlib import Path
from core import ORG, SECRET, digest, inside, require


def limit_resources():
    resource.setrlimit(resource.RLIMIT_FSIZE,(1048576,1048576))
    resource.setrlimit(resource.RLIMIT_CPU,(3,3))
    resource.setrlimit(resource.RLIMIT_AS,(160*1024**2,160*1024**2))
    resource.setrlimit(resource.RLIMIT_NOFILE,(64,64))


def identity():
    return digest([digest(Path(__file__)),digest(ORG/'config/profiles.json')])


def read_output(path):
    with os.fdopen(os.open(path,os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDONLY),'rb') as stream:
        info=os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink==1,'测试数据须为独立普通文件')
        require(info.st_size<=1048576,'测试数据超限')
        return stream.read(1048577).decode()


def verify_code(path,contract,explore=False):
    log=[]
    checks=[]
    source=path.read_text()

    def run(case):
        args=case['args']
        cmd=['/usr/bin/bwrap','--unshare-all','--die-with-parent','--new-session','--cap-drop','ALL','--ro-bind','/usr','/usr','--symlink','usr/lib64','/lib64','--symlink','usr/lib','/lib','--dev','/dev','--proc','/proc','--tmpfs','/tmp','--ro-bind',str(path),'/app/main.py','--bind',temp,'/work','--chdir','/work','--clearenv','--setenv','LC_ALL','C.UTF-8','--','/usr/bin/python3','-I','-B','/app/main.py',*args]
        with tempfile.TemporaryFile() as out,tempfile.TemporaryFile() as err:
            proc=subprocess.run(cmd,stdin=subprocess.DEVNULL,stdout=out,stderr=err,timeout=6,
                                preexec_fn=limit_resources,env={'PATH':'/usr/bin:/bin'})
            out.seek(0)
            err.seek(0)
            stdout=out.read(32768).decode()
            stderr=err.read(4096).decode()
        log.append(dict(argv=args,exit_code=proc.returncode,stdout=SECRET.sub('[redacted]',stdout[:1500]),
                        stderr=SECRET.sub('[redacted]',stderr[:600])))
        require(not stderr.startswith('bwrap:'),'环境无法运行隔离驱动')
        require(proc.returncode==case['exit'],'退出码异常 '+str(args))
        require(not proc.returncode or stderr.strip(),'缺少错误反馈')
        require(stdout==case['stdout'],'标准输出不匹配')
        if 'file' in case:
            require(read_output(inside(temp,case['file']))==case['content'],'落盘内容不匹配')
        checks.append(case['check'])

    try:
        require(contract['verification_profile']=='python-cli','未知验证配置')
        compile(source,str(path),'exec')
        tree=ast.parse(source)
        require(not any(isinstance(x,ast.Call) and isinstance(x.func,ast.Name) and x.func.id in ('exec','eval') for x in ast.walk(tree)),'禁止动态代码执行')
        require(all(line==line.rstrip() for line in source.splitlines()),'行尾空白')
        checks.extend(['compile','static','whitespace'])
        with tempfile.TemporaryDirectory(prefix='ai-org-verify-') as temp:
            for case in contract['cases']:
                run(case)
            if explore:
                for case in contract['cases']:
                    if case['check']=='negative':
                        run(case)
        require(set(contract['required_evidence']).issubset(checks),'断言不完整')
        return dict(result='PASS',exit_code=0,assertions=checks,actions=log)
    except Exception as exc:
        return dict(result='FAIL',exit_code=1,assertions=checks,actions=log,error=SECRET.sub('[redacted]',str(exc)[:300]))
