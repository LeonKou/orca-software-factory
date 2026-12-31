"""Dispatch accounting in the same SQLite write transaction as the task/instance."""
import json
import time
import unicodedata
from core import ROOT, audit, config, digest, managed_state, one, project, read, require, rows, task
import stages
import rework


FIELDS = ('input_tokens', 'output_tokens', 'cached_input_tokens', 'cost_usd_micros')


def threshold(used, limit):
    for percent, label in ((100, 'stop'), (85, 'finish'), (70, 'warn')):
        if used * 100 >= limit * percent:
            return label
    return 'open'


def daily(db, p):
    limits = config('budgets.yaml')
    now = time.time()
    today = now - (now + 28800) % 86400
    # New native reservations survive lost files. Legacy outbox records still count.
    native = rows("""SELECT project,at,details FROM audit_logs WHERE task IS NULL AND action='call.reserve'
                     AND json_extract(details,'$.provider')='orca:native' AND at>=?""", today-1200, db=db)
    active = set()
    recorded = set()
    calls = rows("""SELECT project FROM agent_instances i WHERE started>=? AND NOT EXISTS
        (SELECT 1 FROM audit_logs a WHERE a.action='call.settle' AND a.task IS i.task AND a.project=i.project
         AND json_extract(a.details,'$.instance')=i.id AND json_extract(a.details,'$.state')='UNSENT')""", today, db=db)
    for record in native:
        entry = json.loads(record['details'])
        key = entry['instance']
        recorded.add(key)
        if record['at']>=today:
            calls.append(record)
        if entry['deadline']>now and not rows("""SELECT 1 FROM audit_logs WHERE action='call.settle'
                AND json_extract(details,'$.instance')=?""",key,db=db):
            active.add(key)
    for path in (ROOT/'data/outbox').glob('native-*.json'):
        if path.stem in recorded or path.stat().st_mtime<today-1200:
            continue
        entry=read(path)
        if entry['request']['deadline']>now and entry['state']!='RECEIVED':
            active.add(path.stem)
        if path.stat().st_mtime>=today:
            calls.append(entry['request'])
    running = one("SELECT count(*) n FROM agent_instances WHERE state='RUNNING'", db=db)['n']
    require(running + len(active) < limits['agent']['max_inflight'], 'deliveryConcurrent')
    counts = [(len(calls), limits['organization']['max_calls_day']),
              (sum(c['project']==p for c in calls), limits['project']['max_calls_day'])]
    require(all(n < cap for n, cap in counts), 'deliveryDailyLimit')
    return [threshold(n, cap) for n, cap in counts]


def journal(db, p, t):
    events = rows("""SELECT action,details FROM audit_logs WHERE project=? AND task IS ?
                     AND action IN ('call.reserve','call.settle','call.sent','call.recovered') ORDER BY id""", p, t, db=db)
    ledger = {}
    for event in events:
        data = json.loads(event['details'])
        key = data['instance']
        if event['action'] == 'call.reserve':
            ledger[key] = data
        elif key in ledger:
            ledger[key].update(data)
    return list(ledger.values())


def stalled(db, item):
    events = rows("""SELECT action,details FROM audit_logs WHERE project=? AND task=? AND
        action IN ('stage.failed','stage.progress','rework.owner') ORDER BY id DESC LIMIT 2""",
        item['project'], item['id'], db=db)
    if len(events) != 2 or any(e['action']!='stage.failed' for e in events):
        return False
    return json.loads(events[0]['details'])['cause']==json.loads(events[1]['details'])['cause']


def progress(db, item, result, evidence):
    # Only an actual driver result or review counts. Heartbeats and elapsed time never do.
    action = 'stage.progress' if result == 'PASS' else 'stage.failed'
    cause = evidence if evidence in ('review','verify') else 'transport'
    audit(db, 'scheduler', action, item['project'], item['id'], dict(evidence=evidence, cause=cause, result=result))


def counted(db, item):
    ledger = journal(db, item['project'], item['id'])
    instances = rows('SELECT id FROM agent_instances WHERE project=? AND task=?',
                     item['project'], item['id'], db=db)
    require({row['id'] for row in instances} == {entry['instance'] for entry in ledger},
            'deliveryReservationMissing')
    return [entry for entry in ledger if entry['state'] != 'UNSENT']


def check_claim(db, item):
    plan = stages.locked(db, item)
    if not plan:
        return
    require(plan['delivery']==item['id'], 'reworkUseMainTask '+plan['delivery'])
    require(not stalled(db,item), 'reworkStalled')
    phase = stages.current(item)
    used = counted(db, item)
    require(not any(r['state'] in ('RESERVED','SENT') for r in used), 'reworkInFlight')
    if phase in ('build','repair'):
        pressure=daily(db,item['project'])
        if phase=='build':
            require('finish' not in pressure and 'stop' not in pressure,'reworkFinishOnly')
        require(sum(r['stage']==phase for r in used) < plan['budget']['calls'][phase], 'reworkStageLimit')
    require(len(used) < plan['budget']['max_calls'], 'reworkExhausted')


def reserve(db, p, item, instance, role, goal, provider, deadline):
    limits = daily(db, p)
    t = item and item['id']
    ledger = [r for r in journal(db,p,t) if r['state']!='UNSENT']
    stage = 'advisory'
    if item:
        plan = stages.locked(db,item)
        stage = 'architecture' if role == 'architect' else stages.current(item)
        if stage=='accept':
            stage='recheck'
        if stage=='final' and rows("SELECT 1 FROM task_events WHERE task=? AND previous='HANDOFF_BLOCKED' AND status=?",
                                   t,rework.FINAL,db=db):
            stage='legacy'
        if plan:
            check_claim(db,item)
            if stage in ('build','recheck'):
                require(not {'finish','stop'}.intersection(limits), 'deliveryFinishOnly')
            cap = plan['budget']['calls'][stage]
            used = sum(r['stage']==stage for r in ledger)
            require(used < cap, 'reworkStageLimit')
            limits.append(threshold(used+1,cap))
            limits.append(threshold(len(ledger)+1,plan['budget']['max_calls']))
        # Changes to task number, instance, owner, thread or SHA cannot buy another call.
        context = item['attempt'] if stage == 'architecture' else None
        if stage=='recheck':
            state = managed_state(item,db)
            require(item['attempt']==1 or state.get('merged') or state.get('recovery'), 'reworkResolved')
            context = [bool(state.get('merged')),item['status']]
        intent = digest([p,t,stage,context])
    else:
        rework.advisory(p,db)
        normalized = ' '.join(unicodedata.normalize('NFKC',goal).casefold().split())
        intent = digest([p,normalized])
        require(not rows("SELECT 1 FROM tasks WHERE project=? AND status NOT IN ('DONE','CANCELLED','FAILED')",
                         p,db=db), 'reworkTaskRequired')
        require(not {'finish','stop'}.intersection(limits), 'deliveryFinishOnly')
    require(not any(r['intent']==intent for r in ledger), 'reworkAlreadySent')
    require(not one('SELECT stopped FROM organizations',db=db)['stopped'] and project(p,db)['status']=='ACTIVE',
            'deliveryInactive')
    if item and any(label in ('warn','finish') for label in limits):
        from scheduler.queueing import message
        message(db,item,'BUDGET_WARNING','scheduler','commander',dict(stage=stage,limits=limits))
    audit(db,role,'call.reserve',p,t,dict(instance=instance,stage=stage,delivery=t,role=role,
          intent=intent,provider=provider,state='RESERVED',limits=limits,deadline=deadline))


def sent(db, p, t, instance):
    row = one("""SELECT details FROM audit_logs WHERE project=? AND task IS ? AND action='call.reserve'
                 AND json_extract(details,'$.instance')=?""",p,t,instance,db=db)
    require(time.time()<json.loads(row['details'])['deadline'], 'deliveryExpired')
    require(not rows("""SELECT id FROM audit_logs WHERE action IN ('call.sent','call.settle')
                       AND json_extract(details,'$.instance')=?""",instance,db=db), 'reworkAlreadySent')
    audit(db,'scheduler','call.sent',p,t,dict(instance=instance,state='SENT'))


def settle(db, p, t, instance, state, usage=None, model=None):
    usage = usage or {}
    if not isinstance(usage,dict):
        usage = {}
    data = {}
    for field in FIELDS:
        value = usage.get(field)
        data[field] = value if type(value) is int and 0 <= value < 2**63 else None
    if not usage.get('billing_receipt') or usage.get('estimated') is not False:
        data['cost_usd_micros'] = None
    if data['cost_usd_micros'] is not None:
        data['billing_digest'] = digest(usage['billing_receipt'])
    model = model if isinstance(model,str) and 0 < len(model) <= 160 else None
    requested = usage.get('requested_model')
    if isinstance(requested,str) and len(requested)<=160:
        data['requested_model']=requested
    if type(usage.get('steps')) is int and usage['steps']>0:
        data['steps']=usage['steps']
    data.update(instance=instance,state=state,model=model)
    prior=rows("""SELECT details FROM audit_logs WHERE action='call.settle' AND project=? AND task IS ?
                 AND json_extract(details,'$.instance')=?""",p,t,instance,db=db)
    if prior:
        require(json.loads(prior[0]['details'])==data, 'deliveryReceiptConflict')
        return
    if state not in ('UNSENT','INTERRUPTED'):
        require(rows("""SELECT id FROM audit_logs WHERE project=? AND task IS ? AND action='call.sent'
                        AND json_extract(details,'$.instance')=?""",p,t,instance,db=db), 'deliveryReservationMissing')
    if t and state in ('FAILED','UNSENT','INTERRUPTED'):
        progress(db, task(t,db), state, instance)
    audit(db,'scheduler','call.settle',p,t,data)


def repair_end(db, item, first):
    fallback = first + rework.WINDOW
    plan = stages.locked(db,item)
    if not plan:
        return fallback
    budget = plan['budget']
    end = item['deadline']
    if 'rework_seconds' in budget:
        end = min(end, first+budget['rework_seconds'])
    # Require the actual build reservation and settlement before lifting the legacy ceiling.
    builds = [r for r in journal(db,item['project'],item['id']) if r['stage']=='build' and r['state']=='DONE']
    if len(builds)!=1 or not rows("""SELECT 1 FROM audit_logs WHERE project=? AND task=? AND action='call.sent'
                                  AND json_extract(details,'$.instance')=?""",
                                  item['project'],item['id'],builds[0]['instance'],db=db):
        return min(end,fallback)
    if budget['parallel']!=1 or budget['stalled']!=2 or budget['calls']['repair']!=1 or budget['calls']['final']!=1:
        return min(end,fallback)
    return end
