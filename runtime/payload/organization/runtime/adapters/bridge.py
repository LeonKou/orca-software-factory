"""One stdin/stdout JSON exchange per call. Role output cannot grant approval."""
import json
import os
import bounded
import subprocess
import time
from pathlib import Path
from core import ROOT, ORG, clean, config, digest, encode, read, require, save, uid

BINDING=ROOT/'data/platform.json'
FEATURES={'fresh_context','no_tools','scoped_messages','correlated_reply','role_skills','deadline','deduplicate'}


def run(args, payload=None, timeout=15):
    try:
        proc=bounded.run(args,input=payload or '',text=True,capture_output=True,timeout=timeout,cwd=ROOT)
        require(proc.returncode==0,'平台进程失败 '+str(proc.returncode))
        return json.loads(proc.stdout)
    except subprocess.TimeoutExpired as exc:
        raise ValueError('平台超时，先对账再重试') from exc


def executable(value):
    path=Path(value)
    require(path.is_absolute() and path.is_file() and os.access(path,os.X_OK),'需要目标机可执行文件的绝对路径')
    return str(path)


def bindings(cfg):
    bots=cfg['bots']
    require(set(bots)==set(config('agents.json')),'角色映射必须覆盖 12 个角色')
    ids=[entry['id'] for entry in bots.values()]
    require(all(isinstance(x,str) and x.strip() for x in ids) and len(set(ids))==12,'缺失或重复 Bot 标识')
    return {r:b['id'] for r,b in bots.items()}


def packet(cfg,role,project,task,instance,goal,context,timeout):
    from capabilities import role_skill, guidance
    skill=config('role-skills.json')[role]
    return clean(dict(protocol=1,op='invoke',request=instance,project=project,task=task,role=role,
        bot=bindings(cfg)[role],skill_sha256=skill['sha256'],skill=role_skill(role),
        system=(ORG/'agents'/role/'SYSTEM.md').read_text()+guidance(role),goal=goal,context=context,
        deadline=time.time()+timeout,tools=[],fresh_context=True))


def validate_reply(req,reply):
    require(reply['tools']==[],'拒绝有工具调用的回执')
    return validate_fields(req,reply)


def validate_native_reply(req,reply):
    require(reply['tool_audit']=='UNVERIFIED' and 'tools' not in reply,'原生信道无工具审计证明')
    return validate_fields(req,reply)


def validate_fields(req,reply):
    clean(reply)
    for k in ['protocol','request','project','role','task','bot','skill_sha256']:
        require(req[k]==reply[k],'回执不匹配 '+k)
    require(time.time()<req['deadline'] and reply['status']=='OK','迟到或失败回执')
    require(isinstance(reply['result'],str) and 0<len(reply['result'].strip())<=100000,'角色输出无效')
    require(isinstance(reply['thread'],str) and reply['thread'].strip(),'缺少独立会话标识')
    tokens=reply.get('tokens')
    require(tokens is None or type(tokens)==int and tokens>=0,'用量格式错误')
    return reply['thread'],tokens,reply['result']


def probe(cfg,read_only=False):
    kind=cfg['platform']
    bots=bindings(cfg)
    cli=executable(cfg['cli'])
    skills={r:e['sha256'] for r,e in config('role-skills.json').items()}
    require('executor' not in cfg or kind=='orca' and cfg['executor'] in ('codex','native'),'执行器配置无效')
    legacy=[]
    if kind=='orca':
        available=run([cli,'bot','list','--json'])['result']['bots']
        for role,bot in bots.items():
            matches=[b for b in available if b['id']==bot and b['paused'] is False]
            require(len(matches)==1,'Orca Bot 未找到或已暂停 '+role)
            home=Path(cfg['bots'][role]['home'])
            require(home.is_absolute() and home.resolve()==home and read(home/'bot.json')['id']==bot,'原生身份不匹配 '+role)
            if cfg['bots'][role].get('skillSource')=='packet':
                # The runtime supplies the complete pinned skill in every request.
                path=ORG/'skills'/('factory-'+role)/'SKILL.md'
            else:
                path=home/'skills'/('factory-'+role)/'SKILL.md'
            require(path.resolve()==path and path.is_file() and path.stat().st_nlink==1,'目标原生技能缺失或非独立文件 '+role)
            actual=digest(path)
            if actual!=skills[role]:
                require(actual in config('role-skills.json')[role].get('previous',[]),'目标原生技能漂移 '+role)
                legacy.append(role)
        for command,flag in [('send','--chat'),('inbox','--run'),('reply','--id')]:
            out=bounded.run([cli,'orchestration',command,'--help'],capture_output=True,text=True,timeout=10)
            require(out.returncode==0 and flag in out.stdout+out.stderr,'Orca 消息能力缺失 '+command)
        if cfg.get('executor')!='native':
            codex=executable(cfg['codex'])
            out=bounded.run([codex,'--version'],capture_output=True,text=True,timeout=10)
            require(out.returncode==0 and out.stdout.strip()=='codex-cli 0.173.0','Codex 版本不匹配')
        v=bounded.run([cli,'--version'],capture_output=True,text=True,timeout=10,check=True)
        require(v.stdout.strip()=='1.4.326','Orca 版本待复核')
    else:
        require(kind=='ade','未知平台')
        nonce=uid('probe')
        result=run([cli],encode(dict(op='probe',protocol=1,challenge=nonce)))
        require(result['protocol']==1 and result['challenge']==nonce and result['platform']==kind,'平台握手不匹配')
        require(result['bots']==bots and result['skills']==skills,'角色或技能版本不一致')
        require(FEATURES<=set(result['features']),'ADE 缺少能力 '+str(sorted(FEATURES-set(result['features']))))
    return dict(platform=kind,executor=cfg.get('executor','codex' if kind=='orca' else kind),roles=len(bots),bindings='READ_ONLY' if read_only else 'PASS',source_skill=legacy,native_roundtrip='UNVERIFIED')


def native_send(cfg,role,project,goal,run_id,read_only=False):
    from capabilities import role_skill
    from core import context, one, project as info
    require(cfg['platform']=='orca' and run_id,'需要 Orca 运行标识')
    require(not one('SELECT stopped FROM organizations')['stopped'] and info(project)['status']=='ACTIVE','停止或项目未激活')
    from core import transaction
    import meter
    from rework import advisory
    advisory(project)
    role_skill(role)
    probe(cfg,read_only)
    from library import supplement
    payload={} if read_only else supplement(role,goal,context(project))
    req=packet(cfg,role,project,None,uid('native'),goal,payload,1200)
    body='请仅使用本次输入包附带的 factory-'+role+' 技能。只处理输入数据，禁止调用项目工具或执行写操作。通过原线程回复纯 JSON，保留 protocol, request, project, task, role, bot, skill_sha256，附 status=OK, tools=[], thread=新会话标识, result=文本。\n'+encode(req)
    if read_only:
        require(project=='portable-probe' and info(project)['root']==str(ROOT/'examples'/project),'原生探测只接受空白自有项目 portable-probe')
        req={k:req[k] for k in ('protocol','request','project','task','role','bot','skill_sha256','deadline')}
        body=('软件工厂便携版原生只读连通性测试。仅根据本次校验请求答复，不执行项目操作，不读项目、文件、凭据或历史消息，不派工。请只用 Orca orchestration reply 原线程回复一个纯 JSON 对象，勿用代码围栏。逐字保留 protocol、request、project、task、role、bot、skill_sha256 及其值，另加 status 为 OK、tools 为空数组、thread 为 request 的值、result 为一句中文说明本角色的职责。无需返回 deadline。\n'+encode(req))
    record=ROOT/'data/outbox'/(req['request']+'.json')
    with transaction() as db:
        intent=encode([role,run_id,req['bot'],goal]) if read_only else goal
        meter.reserve(db,project,None,req['request'],role,intent,'orca:native',req['deadline'])
        save(record,dict(request=req,run=run_id,state='SUBMITTING'))
        meter.sent(db,project,None,req['request'])
    receipt=run([cfg['cli'],'orchestration','send','--run',run_id,'--type','question','--chat','new','--to','bot:'+req['bot'],'--subject',req['request'],'--body-file','-','--json'],body,30)
    require(receipt.get('ok',True),'原生消息提交失败')
    saved_run=receipt.get('result',{}).get('run_id') or run_id
    save(record,dict(request=req,run=saved_run,state='SENT'))
    return dict(request=req['request'],state='SENT')


def native_receive(cfg,key):
    import re
    require(cfg['platform']=='orca' and re.fullmatch('native-[a-f0-9]{16}',key),'无效请求')
    record=ROOT/'data/outbox'/(key+'.json')
    saved=read(record)
    req=saved['request']
    require(req['bot']==bindings(cfg)[req['role']] and key==req['request'],'目标已变更')
    from rework import advisory
    advisory(req['project'])
    require(time.time()<req['deadline'],'迟到回执')
    if saved['state']=='RECEIVED':
        return saved['reply']
    _,reply=find_reply(cfg,saved)
    data=json.loads(reply['body'])
    validate_reply(req,data)
    from core import transaction
    import meter
    with transaction() as db:
        advisory(req['project'],db)
        from core import one, project
        require(not one('SELECT stopped FROM organizations',db=db)['stopped'] and project(req['project'],db)['status']=='ACTIVE','deliveryInactive')
        require(time.time()<req['deadline'],'迟到回执')
        current=read(record)
        if current['state']=='RECEIVED':
            require(current['reply']==data,'deliveryReceiptConflict')
            return data
        # Legacy outbox packets have no reservation. Their immutable request remains the receipt key.
        if any(row['instance']==key for row in meter.journal(db,req['project'],None)):
            meter.settle(db,req['project'],None,key,'DONE')
        db.after_commit.append(lambda: save(record,dict(saved,state='RECEIVED',reply=data,message=reply['thread_id'],response=reply['id'])))
    return data


def find_reply(cfg,saved):
    req=saved['request']
    key=req['request']
    messages=run([cfg['cli'],'orchestration','inbox','--run',saved['run'],'--limit','200','--full','--json'])['result']['messages']
    sent=[m for m in messages if m['type']=='question' and m['subject']==key and encode(req) in m['body'] and m['delivered_at']]
    require(len(sent)==1,'未找到唯一已投递请求')
    q=sent[0]
    replies=[m for m in messages if m['type']=='status' and m['thread_id']==q['id'] and m['from_handle']==q['to_handle'] and m['delivered_at'] and m['delivered_at']>=q['delivered_at']]
    require(len(replies)==1,'待回执或多次回执，需核对原线程')
    reply=replies[0]
    meta=json.loads(reply['payload'])
    bots=run([cfg['cli'],'bot','list','--json'])['result']['bots']
    matches=[b for b in bots if b['id']==req['bot'] and b['name']==meta['botAnswer']['from'] and b['paused'] is False]
    require(len(matches)==1 and meta['requestId']==q['id'],'回执身份不匹配')
    chats=run([cfg['cli'],'bot','chats','--bot',req['bot'],'--json'])['result']['chats']
    require(any('orca_session_id:'+c['id']==q['to_handle'] for c in chats),'会话不属于指定 Bot')
    return q,reply
