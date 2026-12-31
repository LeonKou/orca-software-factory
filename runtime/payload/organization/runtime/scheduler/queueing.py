import json
import re
import time
from pathlib import Path
from core import ORG, ROOT, Refused, audit, clean, config, digest, encode, git, managed_state, meta, one, project, read, refresh_intent, require, rows, save, scope_path, task, transaction, uid
from decisions import request, protection, authorized, supersede_handoff
from gates import web
import rework
import stages
import meter
import intake

EDGES={
    'BACKLOG':['DISCOVERY'], 'DISCOVERY':['PLANNING'], 'PLANNING':['READY','AWAITING_APPROVAL'],
    'READY':['IN_PROGRESS'], 'IN_PROGRESS':['CODE_REVIEW','NEEDS_CHANGES'],
    'CODE_REVIEW':['VERIFYING','NEEDS_CHANGES','AWAITING_FINAL'], 'AWAITING_FINAL':['HANDOFF_BLOCKED'],
    'VERIFYING':['READY_FOR_HANDOFF','HANDOFF_BLOCKED','NEEDS_CHANGES','AWAITING_APPROVAL'],
    'HANDOFF_BLOCKED':['READY_FOR_HANDOFF','CANCELLED'],
    'NEEDS_CHANGES':['IN_PROGRESS'], 'AWAITING_APPROVAL':['READY','NEEDS_CHANGES'],
    'READY_FOR_HANDOFF':['NEEDS_CHANGES','BLOCKED','MERGE_BLOCKED'], 'MERGE_BLOCKED':['READY_FOR_HANDOFF'], 'DONE':[], 'PAUSED':['AWAITING_FINAL','READY','NEEDS_CHANGES','AWAITING_APPROVAL'],
    'BLOCKED':['READY','NEEDS_CHANGES'], 'FAILED':[], 'CANCELLED':[]}
ACTIVE=('IN_PROGRESS','CODE_REVIEW','VERIFYING')


def message(db,item,kind,actor,to,payload,mid=None):
    schema=read(ORG/'schemas/message.json')
    require(kind in schema['properties']['type']['enum'],'消息类型不受支持')
    current=task(item['id'],db)
    require(current['project']==item['project'] and current['version']==item['version'],'消息项目或版本不匹配')
    mid=mid or uid('M')
    body=dict(message_id=mid,correlation_id=item['id'],project_id=item['project'],task_id=item['id'],to=to,type=kind,priority=item['priority'],payload=clean(payload),artifacts=[],expected_output={},deadline=item['deadline'],timestamp=time.time(),version=item['version'])
    body['from']=actor
    prior=rows('SELECT * FROM messages WHERE id=?',mid,db=db)
    if prior:
        old=json.loads(prior[0]['body'])
        body['timestamp']=old['timestamp']
        require(old==body,'消息 ID 已绑定不同请求')
        return False
    db.execute('INSERT INTO messages VALUES(?,?,?,?,?,?)',(mid,item['project'],item['id'],item['version'],encode(body),body['timestamp']))
    return True


def transition(db,t,new,actor,reason,evidence=None):
    item=task(t,db)
    old=item['status']
    exceptional=new in ('PAUSED','CANCELLED','BLOCKED','FAILED') and old not in ('CANCELLED','FAILED','READY_FOR_HANDOFF','MERGE_BLOCKED','HANDOFF_BLOCKED','DONE',new)
    closure=old=='READY_FOR_HANDOFF' and new=='DONE' and actor=='release'
    if closure:
        from orchestrator.closure import merge_proof
        evidence=merge_proof(db,item,evidence)
    release=actor=='portfolio' and new=='CANCELLED' and old in ('READY_FOR_HANDOFF','MERGE_BLOCKED','NEEDS_CHANGES','BLOCKED')
    legacy_review=old=='HANDOFF_BLOCKED' and new==rework.FINAL and actor=='reviewer'
    if legacy_review:
        from orchestrator.pipeline import gates
        check_dependencies(t,db)
        require(gates(t,db=db).get('legacyReview'),'reworkReviewNotPlanned')
        require(item['deadline'] and item['deadline']>time.time(),'执行时间预算已用尽')
    require(new in EDGES[old] or exceptional or closure or release or legacy_review,f'禁止跳转 {old} → {new}')
    if old=='READY_FOR_HANDOFF' or new in ('DONE','FAILED','CANCELLED','MERGE_BLOCKED','HANDOFF_BLOCKED'):
        supersede_handoff(db,item)
    now=time.time()
    db.execute('UPDATE tasks SET status=?,version=version+1,updated=?,reason=?,checkpoint=? WHERE id=?',(new,now,clean(reason),old,t))
    item=task(t,db)
    db.execute('INSERT INTO task_events(task,actor,previous,status,reason,at,revision,attempt,evidence,version) VALUES(?,?,?,?,?,?,?,?,?,?)',(t,actor,old,new,reason,now,item['head'] or item['base'],item['attempt'],encode(evidence),item['version']))
    kind,to={'IN_PROGRESS':('TASK_ASSIGN','builder'),'CODE_REVIEW':('TASK_PROGRESS','commander') if item['attempt']>1 else ('REVIEW_REQUEST','reviewer'),'VERIFYING':('VERIFY_REQUEST','verifier'),'NEEDS_CHANGES':('CHANGE_REQUEST','builder'),'BLOCKED':('TASK_BLOCKED','commander'),'READY_FOR_HANDOFF':('TASK_COMPLETE','release'),'AWAITING_APPROVAL':('DECISION_REQUEST','secretary')}.get(new,('TASK_PROGRESS','commander'))
    sender='commander' if kind in ('TASK_ASSIGN','REVIEW_REQUEST','VERIFY_REQUEST','CHANGE_REQUEST') else actor
    if new=='CODE_REVIEW':
        plan=stages.locked(db,item)
        if plan and 'architecture' in plan['stages']:
            kind,sender,to='REVIEW_REQUEST','commander','architect'
            evidence=dict(revision=item['head'],contract=plan['contract'])
    if new=='AWAITING_FINAL':
        kind,sender,to='REVIEW_REQUEST','commander','reviewer'
    if new!='BLOCKED' or not rows("SELECT 1 FROM messages WHERE task=? AND id LIKE 'accept-%'",t,db=db):
        message(db,item,kind,sender,to,dict(status=new,reason=reason,evidence=evidence))
    if new not in ACTIVE:
        db.execute('DELETE FROM task_locks WHERE task=?',(t,))
        db.execute('UPDATE tasks SET owner=NULL WHERE id=?',(t,))
        if old=='HANDOFF_BLOCKED' and not legacy_review:
            db.execute('UPDATE task_attempts SET ended=?,result=? WHERE task=? AND n=?',(now,new,t,item['attempt']))
        else:
            db.execute('UPDATE task_attempts SET ended=?,result=? WHERE task=? AND ended IS NULL',(now,new,t))
    intake.publish(db,item,actor)
    audit(db,actor,'transition',item['project'],t,dict(previous=old,status=new,reason=reason))
    return task(t,db)


def validate(c):
    clean(c)
    for k in ['goal','title','project_id','risk','verification_profile','type','priority']:
        require(isinstance(c.get(k),str) and c[k].strip(),'缺少 '+k)
    for k in ['allowed_paths','acceptance_criteria','required_evidence']:
        require(isinstance(c.get(k),list) and c[k] and all(isinstance(x,str) and x.strip() for x in c[k]),'缺少 '+k)
    require(c['risk'] in ('low','medium','high') and c['priority'] in ('P0','P1','P2','P3'),'风险或优先级无效')
    require(c['type'] in ('feature','bug','refactor','test','docs','quality','compat'),'任务类型未配置')
    profile={'assertions':web.CHECKS} if c['verification_profile']==web.PROFILE else config('profiles.json').get(c['verification_profile'])
    require(profile and set(c['required_evidence'])==set(profile['assertions']),'必须使用受信验证配置和所有必需断言')
    for name in c['allowed_paths']:
        scope_path(name)
        require(not any(name==x or name.startswith(x+'/') for x in c.get('forbidden_paths',[])),'禁止路径')
    require(len(set(c['allowed_paths']))==len(c['allowed_paths']),'重复范围')
    limits=config('budgets.yaml')['task']
    for k in ('max_minutes','max_attempts','max_changed_lines'):
        value=c.get('budget',{}).get(k)
        require(type(value)==int and 0<value<=limits[k],'预算缺失或越界 '+k)
    require(isinstance(c.get('dependencies',[]),list),'无效依赖')
    if c['verification_profile']==web.PROFILE:
        web.validate_map(c)
    else:
        require(len(c['allowed_paths'])==1 and c['allowed_paths'][0].endswith('.py'),'当前驱动仅支持 Python 单文件 CLI')
        cases=c.get('cases',[])
        require(isinstance(cases,list) and all(isinstance(x,dict) for x in cases) and set(x.get('check') for x in cases)==set(profile['assertions']),'缺少四类输入输出用例')
        for case in cases:
            require(isinstance(case.get('args'),list) and all(isinstance(x,str) and len(x)<500 for x in case['args']) and type(case.get('exit'))==int and 'stdout' in case,'用例需 args、exit、stdout')
            require((case['exit']!=0)==(case['check']=='negative'),'错误用例和退出码不匹配')
            if case['check']=='persist':
                require('file' in case and 'content' in case and '/' not in scope_path(case['file']),'持久化用例需要副作用断言')
    return c


def enqueue(c, *, origin='owner', reference=None, require_main=False):
    validate(c)
    p=c['project_id']
    t=c.get('id') or uid('T')
    require(re.fullmatch('[A-Za-z][A-Za-z0-9_-]{2,63}',t),'无效任务编号')
    reference=reference or t
    with transaction() as db:
        info=project(p,db)
        prior=rows('SELECT * FROM tasks WHERE id=?',t,db=db)
        if prior:
            require(json.loads(prior[0]['contract'])==c,'任务编号已绑定其他合同')
            accepted=rows("SELECT id FROM messages WHERE task=? AND id LIKE 'accept-%'",t,db=db)
            if require_main:
                require(accepted,'invalidOrigin')
            if accepted:
                require(accepted[0]['id']=='accept-'+digest([origin,reference]),'invalidOrigin')
            return prior[0]
        root=Path(info['root'])
        require(git(root,'rev-parse','--show-toplevel')==str(root),'执行需已注册的 Git 根')
        base=git(root,'rev-parse','HEAD')
        if root==ROOT/'examples'/p:
            source=git(root,'config','--local','--default','','--get','factory.source')
            if source:
                branch=git(root,'branch','--show-current')
                require(not refresh_intent(p,db) and Path(source).resolve()==Path(source) and git(source,'branch','--show-current')==branch
                        and git(source,'rev-parse','HEAD')==base,'baselineChanged: re-import the project before freezing a task')
        require(not c.get('base_revision') or c['base_revision']==base,'基线已变化')
        now=time.time()
        db.execute("INSERT INTO tasks(id,project,contract,status,priority,risk,base,created,updated) VALUES(?,?,?,'BACKLOG',?,?,?,?,?)",(t,p,encode(c),c['priority'],c['risk'],base,now,now))
        if 'delivery_task' in c:
            require(isinstance(c['delivery_task'],str) and c['delivery_task'], 'invalidDelivery')
            rework.root_task(db,task(t,db))
        for dep in c.get('dependencies',[]):
            require(dep!=t and task(dep,db)['project']==p,'依赖无效或越界')
            db.execute('INSERT INTO task_dependencies VALUES(?,?)',(t,dep))
        transition(db,t,'DISCOVERY','scheduler','核实 Git 根和基线')
        transition(db,t,'PLANNING','scheduler',stages.VERSION)
        stages.freeze(db,task(t,db))
        if require_main:
            require(rework.root_task(db,task(t,db))['id']==t,'reworkUseMainTask')
        intake.accept(db,task(t,db),origin,reference)
        op=protection(c)
        if op:
            did=request(db,p,t,op,t,digest([base,c]),c['goal'])
            result=transition(db,t,'AWAITING_APPROVAL','scheduler',did)
        else:
            result=transition(db,t,'READY','scheduler','本地监督执行 L1')
        save(meta(p)/'tasks'/(t+'.json'),c)
        if c['verification_profile']==web.PROFILE:
            from discovery import feature_map
            feature_map(dict(c,id=t))
    return result


def approved(db,item,op=None):
    c=json.loads(item['contract'])
    op=op or protection(c)
    return not op or authorized(db,item['project'],item['id'],op,item['id'],digest([item['base'],c]))


def execution_guard(item,db=None):
    current=task(item['id'],db)
    require(all(current[k]==item[k] for k in ('project','contract','base','version')),'任务授权范围已改变')
    require(not one('SELECT stopped FROM organizations',db=db)['stopped'] and project(current['project'],db)['status']=='ACTIVE','停止派发或项目暂停')
    require(approved(db,current),'授权已失效')
    stages.locked(db,current)
    rework.guard(db,current)
    if current['status'] in ACTIVE:
        require(current['deadline'] and current['deadline']>time.time(),'执行时间预算已用尽')
    return current


def lease(db,t,nonce):
    lock=one('SELECT * FROM task_locks WHERE task=?',t,db=db)
    require(lock['nonce']==nonce and lock['expires']>time.time(),'租约无效')
    item=task(t,db)
    require(item['deadline']>time.time(),'执行时间预算已用尽')
    return execution_guard(item,db)


def heartbeat(t,nonce):
    with transaction() as db:
        item=lease(db,t,nonce)
        now=time.time()
        db.execute('UPDATE task_locks SET heartbeat=?,expires=? WHERE task=?',(now,min(item['deadline'],now+60),t))
        db.execute("UPDATE agent_instances SET heartbeat=? WHERE task=? AND state='RUNNING'",(now,t))


def check_dependencies(t,db):
    require(not rows("SELECT requires FROM task_dependencies JOIN tasks ON requires=tasks.id WHERE task=? AND status NOT IN ('READY_FOR_HANDOFF','DONE')",t,db=db),'依赖尚未完成')


def claim(t,worker='builder-general-01',night=False,cutoff=None,*,preflight=None):
    try:
        return _claim(t,worker,night,cutoff,preflight=preflight)
    except Refused as error:
        if rows('SELECT id FROM tasks WHERE id=?',t):
            rework.refusal(t,error)
        raise


def _claim(t,worker,night,cutoff,preflight=None):
    limits=config('budgets.yaml')
    with transaction() as db:
        item=task(t,db)
        p=item['project']
        c=validate(json.loads(item['contract']))
        info=project(p,db)
        require(info['status']=='ACTIVE' and min(info['level'],config('autonomy.yaml')['level'])>=1,'项目不可执行')
        require(not one('SELECT stopped FROM organizations',db=db)['stopped'],'全局停止')
        require(item['status'] in ('READY','NEEDS_CHANGES') and approved(db,item),'任务不可领取或授权缺失')
        check_dependencies(t,db)
        if night:
            require(c['risk']=='low' and not protection(c) and approved(db,item,'night') and cutoff and time.time()<cutoff,'夜班范围或时间不合规')
        locks=rows('SELECT * FROM task_locks',db=db)
        local=[x for x in locks if x['project']==p]
        for lock in local:
            for a in c['allowed_paths']:
                require(not any(a==b or a.startswith(b+'/') or b.startswith(a+'/') for b in json.loads(lock['scope'])),'文件范围冲突')
        require(len(locks)<min(limits['organization']['max_active'],limits['organization']['max_parallel']) and len(local)<limits['project']['max_parallel'],'并发已满')
        require(re.fullmatch('[a-zA-Z0-9_-]{2,60}',worker),'执行者无效')
        require(not any(x['worker']==worker for x in locks),'执行者忙碌')
        now=time.time()
        deadline=item['deadline'] or now+c['budget']['max_minutes']*60
        grants=rework.records(db,item,'rework.owner')
        if grants and not item['attempt']:
            deadline=min(deadline,grants[-1]['deadline'])
            require(time.time()<deadline,'reworkExpired')
        if deadline<=now:
            return transition(db,t,'PAUSED','scheduler','BUDGET_EXCEEDED 时间到')
        if item['attempt']>=c['budget']['max_attempts']:
            return transition(db,t,'BLOCKED','scheduler','开发次数已达上限')
        require(git(info['root'],'rev-parse','HEAD')==item['base'] and not git(info['root'],'status','--porcelain'),'源仓库有修改或基线已变更')
        if preflight:
            preflight(meta(p)/'releases'/t)
        nonce=uid('lease')
        state=rework.reserve(db,item,nonce)
        require(time.time()<deadline,'reworkExpired')
        attempt=item['attempt']+1
        workspace=str(meta(p)/'workspaces'/f'{t}-{attempt}')
        db.execute('INSERT INTO task_locks VALUES(?,?,?,?,?,?,?)',(t,p,worker,nonce,now,min(deadline,now+60),encode(c['allowed_paths'])))
        db.execute('INSERT INTO task_attempts VALUES(?,?,?,?,NULL,?,NULL)',(t,attempt,worker,now,workspace))
        db.execute('UPDATE tasks SET attempt=?,owner=?,deadline=? WHERE id=?',(attempt,worker,deadline,t))
        result=transition(db,t,'IN_PROGRESS','scheduler','独占租约 '+worker)
        rework.guard(db,result)
        return dict(result,nonce=nonce,workspace=workspace,rework=state)


def fail(db,t,reason,evidence=None,actor='verifier',pause=False):
    item=task(t,db)
    if item['status'] in ('READY_FOR_HANDOFF','MERGE_BLOCKED'):
        state=managed_state(item,db)
        if state.get('merged') or state.get('recovery'):
            if item['status']=='MERGE_BLOCKED':
                audit(db,actor,'merge.recheck.failed',item['project'],t,dict(reason=reason,evidence=evidence))
                return item
            return transition(db,t,'MERGE_BLOCKED',actor,reason,evidence)
    limit=json.loads(item['contract'])['budget']['max_attempts']
    state='PAUSED' if pause else 'BLOCKED' if item['attempt']>=limit else 'NEEDS_CHANGES'
    if item['attempt']>1 or item['status'] in ('READY_FOR_HANDOFF',rework.FINAL):
        state='BLOCKED'
    opened=rework.records(db,item,'rework.open')
    if state=='NEEDS_CHANGES' and (not opened or not opened[0]['proof']):
        state='BLOCKED'
    result=transition(db,t,state,actor,reason,evidence)
    if state in ('BLOCKED','PAUSED'):
        save(meta(item['project'])/'reports'/f'{t}-{item["attempt"]}-blocked.json',dict(problem=reason,attempts=item['attempt'],evidence=evidence,impact='当前任务及其依赖停止',next_step='核对失败工件、预算与合同，必要时重新规划',human=True))
    return result


def accepted_evidence(db,item):
    if item['status']!='VERIFYING':
        return None
    latest=rows("""SELECT id,result FROM evidence WHERE project=? AND task=? AND attempt=? AND revision=?
                   ORDER BY at DESC,rowid DESC LIMIT 1""",item['project'],item['id'],item['attempt'],item['head'],db=db)
    return latest[0]['id'] if latest and latest[0]['result']=='PASS' else None


def recover():
    with transaction() as db:
        result=[]
        now=time.time()
        for item in rows('SELECT * FROM task_locks WHERE expires<=?',now,db=db):
            t=item['task']
            current=task(t,db)
            path=Path(one('SELECT workspace FROM task_attempts WHERE task=? AND n=?',t,current['attempt'],db=db)['workspace'])
            info={'exists':path.exists(),'revision':None,'dirty':None,'external':'禁止远程操作'}
            if (path/'.git').exists():
                info.update(revision=git(path,'rev-parse','HEAD'),dirty=bool(git(path,'status','--porcelain')))
            if accepted_evidence(db,current):
                state=transition(db,t,'HANDOFF_BLOCKED','scheduler','验收后租约中断，请核对证据并重试交接',info)
            else:
                state=fail(db,t,'租约已过期，保留现场并重新审验',info,'scheduler',current['deadline']<=now or bool(info['dirty']))
            result.append([t,state['status'],info])
        stale=now-config('budgets.yaml')['agent']['max_seconds']-60
        for row in rows("SELECT * FROM agent_instances WHERE state='RUNNING' AND heartbeat<?",stale,db=db):
            meter.settle(db,row['project'],row['task'],row['id'],'INTERRUPTED')
            db.execute("UPDATE agent_instances SET state='INTERRUPTED',ended=? WHERE id=?",(now,row['id']))
        audit(db,'scheduler','recover',details=result)
        return result
