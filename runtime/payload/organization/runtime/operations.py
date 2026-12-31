import datetime as dt
import json
import time
from zoneinfo import ZoneInfo
from core import (ROOT, ORG, Refused, audit, clean, config, digest, encode, meta, one, project,
                  read, require, rows, save, task, transaction, uid)
from scheduler.queueing import approved, recover, transition
from orchestrator.pipeline import run
from decisions import protection, request

ZONE=ZoneInfo('Asia/Shanghai')


def control(action,t=None):
    if action=='resume':
        recover()
    with transaction() as db:
        if t:
            item=task(t,db)
            state={'pause':'PAUSED','cancel':'CANCELLED','resume':'READY'}[action]
            if action=='resume':
                require(item['status']=='AWAITING_APPROVAL' and approved(db,item),'reworkOwnerRequired')
                require(not item['deadline'] or time.time()<item['deadline'],'已超预算，需重新规划')
            return transition(db,t,state,'operator',action)
        stopped=int(action=='stop')
        db.execute('UPDATE organizations SET stopped=?',(stopped,))
        audit(db,'commander','SYSTEM_STOP' if stopped else 'RESUME')
        return dict(stopped=bool(stopped))


def route(p,kind,subject):
    project(p)
    route=config('routing.yaml').get(kind,kind)
    require(route in config('routing.yaml').values(),'未知工作流')
    wf=read(ORG/'workflows'/(route+'.json'))
    if route in ('WF-11','WF-12'):
        from capabilities import role_skill
        for role in ('learning','evolution','commander'):
            role_skill(role)
    with transaction() as db:
        ref=uid('WF')
        db.execute('INSERT INTO flows VALUES(?,?,?,?,?,?,?,?)',(ref,p,route,clean(subject),0,'ACTIVE','[]',time.time()))
        audit(db,'commander','flow.start',p,details=[ref,subject])
    return dict(id=ref,workflow=route,current=wf['steps'][0],steps=wf['steps'])


def advance(ref,evidence,error=False):
    with transaction() as db:
        flow=one('SELECT * FROM flows WHERE id=?',ref,db=db)
        require(flow['status']!='DONE','工作流已结束')
        steps=read(ORG/'workflows'/(flow['workflow']+'.json'))['steps']
        path=(meta(flow['project'])/evidence).resolve()
        if not error:
            require(meta(flow['project']) in path.parents and path.is_file() and path.stat().st_size,'缺少项目内阶段工件')
        notes=json.loads(flow['notes'])
        notes.append(dict(stage=steps[flow['stage']],evidence=clean(evidence),failure=error,at=time.time(),digest=None if error else digest(path)))
        stage=flow['stage']+int(not error)
        status='BLOCKED' if error else 'DONE' if stage==len(steps) else 'ACTIVE'
        db.execute('UPDATE flows SET stage=?,status=?,notes=?,updated=? WHERE id=?',(stage,status,encode(notes),time.time(),ref))
        audit(db,'commander','flow.step',flow['project'],details=notes[-1])
        return dict(id=ref,status=status,current=steps[stage] if stage<len(steps) else None)


def window(now=None):
    now=now or dt.datetime.now(ZONE)
    cfg=config('autonomy.yaml')['night_shift']
    start=dt.datetime.combine(now.date(),dt.time.fromisoformat(cfg['start']),ZONE)
    if now<start:
        start-=dt.timedelta(days=1)
    def following(key):
        return dt.datetime.combine(start.date()+dt.timedelta(days=1),dt.time.fromisoformat(cfg[key]),ZONE)
    stop=following('stop_dispatch')
    hard=following('hard_stop')
    return dict(start=start.timestamp(),cutoff=stop.timestamp(),hard=hard.timestamp(),open=start<=now<stop)


def eligible(night=False,now=None):
    bounds=window(now)
    if night and not bounds['open']:
        return []
    result=[]
    with transaction() as db:
        if one('SELECT stopped FROM organizations',db=db)['stopped']:
            return []
        for item in rows("SELECT t.* FROM tasks t JOIN projects p ON p.id=t.project WHERE t.status IN ('READY','NEEDS_CHANGES') AND p.status='ACTIVE' ORDER BY t.priority,p.priority,t.created",db=db):
            c=json.loads(item['contract'])
            if not approved(db,item) or rows("SELECT 1 FROM task_dependencies d JOIN tasks t ON d.requires=t.id WHERE d.task=? AND t.status NOT IN ('READY_FOR_HANDOFF','DONE')",item['id'],db=db):
                continue
            if night and (protection(c) or item['risk']!='low' or not approved(db,item,'night')):
                continue
            from rework import permit
            try:
                permit(db,item)
            except Refused:
                continue
            result.append(item['id'])
    return result


def shift(night=False,preview=False):
    policy=config('autonomy.yaml')
    limits=config('budgets.yaml')['night']
    bounds=window()
    queue=eligible(night)
    if preview:
        return dict(queue=queue,night=night,window=bounds,enabled=policy['night_shift']['enabled'])
    require(policy['level']>=2,'自主执行需主人启用 L2')
    require(not night or policy['night_shift']['enabled'] and bounds['open'],'夜班未启用或已过派单窗口')
    sid=uid('SHIFT')
    start=time.time()
    end=start+limits['max_minutes']*60
    if night:
        end=min(end,bounds['hard'])
    history=[]
    with transaction() as db:
        require(not rows("SELECT id FROM shifts WHERE status='RUNNING'",db=db),'已有班次，需先核查检查点')
        db.execute('INSERT INTO shifts VALUES(?,?,NULL,?,?,?)',(sid,start,'RUNNING','[]',encode(dict(night=night))))
    status='INTERRUPTED'
    try:
        for t in queue[:limits['max_tasks']]:
            c=json.loads(task(t)['contract'])
            if time.time()+c['budget']['max_minutes']*60>end or (night and not window()['open']):
                break
            if project(task(t)['project'])['level']<2:
                continue
            history.append(t)
            with transaction() as db:
                db.execute('UPDATE shifts SET tasks=?,checkpoint=? WHERE id=?',(encode(history),encode(dict(night=night,current=t)),sid))
            outcome=run(t,night=night,cutoff=bounds['cutoff'])
            if outcome['status']!='READY_FOR_HANDOFF':
                break
        status='STOPPED'
    finally:
        with transaction() as db:
            db.execute('UPDATE shifts SET ended=?,status=? WHERE id=?',(time.time(),status,sid))
        from reporting import report
        report('morning-report')
    return one('SELECT * FROM shifts WHERE id=?',sid)


def night_request(t):
    with transaction() as db:
        item=task(t,db)
        c=json.loads(item['contract'])
        require(not protection(c) and item['risk']=='low' and item['status']=='READY','非可授权夜班任务')
        return request(db,item['project'],t,'night',t,digest([item['base'],c]),'仅当前低风险合同夜班执行')
