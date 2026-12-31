"""Local request and reply mailbox. Routing never starts an agent."""
import json
import re
import time
from core import SECRET, audit, digest, one, require, rows, task, transaction
import meter
import stages


OUTCOMES = ('READY_FOR_HANDOFF', 'BLOCKED', 'FAILED', 'PAUSED', 'CANCELLED',
            'HANDOFF_BLOCKED', 'MERGE_BLOCKED', 'DONE', 'AWAITING_APPROVAL')


def accept(db, item, origin, reference):
    from scheduler.queueing import message
    plan = stages.locked(db,item)
    if not plan or plan['delivery'] != item['id']:
        return
    payload = dict(origin=origin, reference=reference, contract=plan['contract'])
    message(db,item,'TASK_ACCEPT',origin,'commander',payload,'accept-'+digest([origin,reference]))


def publish(db, item, actor, *, recovery=None):
    from scheduler.queueing import message
    if item['status'] not in OUTCOMES and not recovery:
        return
    if item['status']=='HANDOFF_BLOCKED' and actor=='reviewer':
        return  # An accepted final verdict is only a publication checkpoint.
    t = item['id']
    accepted = rows("SELECT body FROM messages WHERE task=? AND id LIKE 'accept-%'",t,db=db)
    if not accepted:
        return
    entry, = accepted
    route = json.loads(entry['body'])['payload']
    evidence = rows('SELECT id,kind,path,digest FROM artifacts WHERE project=? AND task=? ORDER BY rowid',
                    item['project'],t,db=db)
    calls = meter.journal(db,item['project'],t)
    suggestions = rows("SELECT id,details FROM audit_logs WHERE task=? AND action='delivery.backlog' ORDER BY id",t,db=db)
    payload = dict(status=item['status'],revision=item['head'],base=item['base'],reason=item['reason'],
                   evidence=evidence,usage=calls,reference=route['reference'],
                   backlog=[dict(id=row['id'],**json.loads(row['details'])) for row in suggestions])
    if recovery:
        payload.update(recovery)
    elif item['status']=='BLOCKED' and any(code in item['reason'] for code in ('reworkStageLimit','reworkExhausted')):
        payload['next_step']='冻结额度已用尽，请主人核对计划与调用账本，重新规划'
    elif item['status']=='HANDOFF_BLOCKED':
        payload['next_step']='核对交接证据和站点能力，修复后用 handoff 重试交接'
    if item['status']=='READY_FOR_HANDOFF':
        from orchestrator.pipeline import last_delivery
        payload['delivery']=last_delivery(item,db)
    kind = 'TASK_COMPLETE' if item['status'] in ('READY_FOR_HANDOFF','DONE') else 'TASK_BLOCKED'
    key = digest([t,item['version'],route,payload])
    message(db,item,kind,actor,'commander',payload,'result-'+key)
    message(db,item,kind,'commander',route['origin'],dict(payload,source='result-'+key),'reply-'+key)
    return 'reply-'+key


def interrupted(db,item,actor,reason,next_step):
    reason=SECRET.sub('[redacted]',reason)
    recovery=dict(reason=reason,next_step=next_step,stalled=meter.stalled(db,item))
    if item['reason']!=reason:
        db.execute('UPDATE tasks SET reason=?,updated=? WHERE id=?',(reason,time.time(),item['id']))
        audit(db,actor,'delivery.blocked',item['project'],item['id'],
              dict(recovery,version=item['version'],revision=item['head']))
    publish(db,item,actor,recovery=recovery)


def handle(request):
    from scheduler.queueing import enqueue
    kind = request['kind']
    if kind=='progress':
        with transaction() as db:
            return dict(risk='L0',dispatches=0,progress=stages.describe(db,request['task']))
    origin = request['origin']
    reference = request['reference']
    require(origin in ('owner','assistant') and isinstance(reference,str) and
            re.fullmatch('[a-zA-Z0-9_.:-]{1,120}',reference),'invalidOrigin')
    if kind in ('development','mixed'):
        contract = request['development']
        require(isinstance(contract,dict) and contract.get('id'),'contract')
        item = enqueue(contract, origin=origin, reference=reference, require_main=True)
        with transaction() as db:
            plan = stages.locked(db,item)
            require(plan and plan['delivery']==item['id'],'reworkUseMainTask')
            return dict(task=item['id'],route='commander',reference=reference,local=kind=='mixed')
    require(kind=='result','invalidRequest')
    with transaction() as db:
        accepted=one('SELECT task FROM messages WHERE id=?','accept-'+digest([origin,reference]),db=db)
        item=task(accepted['task'],db)
        if item['status']=='READY_FOR_HANDOFF':
            from orchestrator.pipeline import committed_delivery
            committed_delivery(item,db)
            # Reconcile older mailboxes by the committed content, including same-version rechecks.
            key=publish(db,item,'release')
            replies=rows('SELECT body FROM messages WHERE id=?',key,db=db)
        else:
            replies=rows("""SELECT body FROM messages WHERE task=? AND version=? AND id LIKE 'reply-%'
                         AND json_extract(body,'$.payload.reason') IS ? ORDER BY rowid DESC LIMIT 1""",
                         item['id'],item['version'],item['reason'],db=db)
            if not replies and item['status']=='HANDOFF_BLOCKED':
                # The process may have stopped after accepting the verdict but before publication.
                key=publish(db,item,'release')
                replies=rows('SELECT body FROM messages WHERE id=?',key,db=db)
        reply=json.loads(replies[0]['body']) if replies else None
        if reply:
            require(reply['to']==origin and reply['payload']['reference']==reference,'invalidOrigin')
            require(reply['version']==item['version'],'invalidReplyVersion')
        return dict(task=item['id'],current=item['status'],reply=reply)
