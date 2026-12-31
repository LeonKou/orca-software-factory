"""Canonical delivery and retry policy. Mutations run under BEGIN IMMEDIATE."""
import json
import time
import unicodedata
from pathlib import Path

from core import ROOT, audit, digest, encode, one, project, require, rows, task, transaction


WINDOW = 600
FINAL = 'AWAITING_FINAL'


def criteria(contract):
    return sorted({' '.join(unicodedata.normalize('NFKC', value).casefold().split())
                   for value in contract['acceptance_criteria']})


def root_task(db, item):
    contract = json.loads(item['contract'])
    frozen = records(db, item, 'delivery.v1')
    if frozen:
        return task(frozen[0]['delivery'], db)
    target = criteria(contract)
    parent = contract.get('delivery_task')
    if parent:
        main = task(parent, db)
        require(main['project'] == item['project'] and main['id'] != item['id'], 'invalidDelivery')
        return root_task(db, main)
    for other in rows('SELECT * FROM tasks WHERE project=? ORDER BY created,rowid', item['project'], db=db):
        if other['id'] == item['id']:
            break
        if other['status'] == 'CANCELLED' and not other['attempt']:
            continue
        # A registered merge or an owner-approved withdrawal closes that delivery.
        if other['base'] != item['base'] and (other['status']=='DONE' or (
                other['status']=='CANCELLED' and records(db,other,'ade.withdraw'))):
            continue
        previous = json.loads(other['contract'])
        if not previous.get('delivery_task') and criteria(previous) == target:
            return root_task(db, other)
    return item


def records(db, item, action):
    return [json.loads(row['details']) for row in rows(
        'SELECT details FROM audit_logs WHERE project=? AND task=? AND action=? ORDER BY id',
        item['project'], item['id'], action, db=db)]


def note(db, item, action, details):
    audit(db, 'scheduler', action, item['project'], item['id'], details)


def evidence(db, item, kind, *, include_source=False):
    key = (item['id'], item['attempt'], item['head'])
    if kind == 'review':
        proof = rows('''SELECT r.*,a.path,a.digest FROM reviews r JOIN agent_instances i ON i.id=r.instance
            JOIN artifacts a ON a.path=i.result AND a.task=r.task WHERE r.task=? AND r.attempt=? AND r.revision=?
            AND i.project=a.project AND a.project=(SELECT project FROM tasks WHERE id=r.task) AND a.kind='reviewer' AND i.role='reviewer' AND i.task=r.task AND i.state='DONE' ORDER BY r.at DESC,r.rowid DESC LIMIT 1''', *key, db=db)
    else:
        proof = rows('''SELECT e.*,a.path,a.digest FROM evidence e JOIN artifacts a ON a.id=e.artifact AND a.task=e.task AND a.project=e.project AND e.project=(SELECT project FROM tasks WHERE id=e.task) AND a.kind='verification'
            WHERE e.task=? AND e.attempt=? AND e.revision=? ORDER BY e.at DESC,e.rowid DESC LIMIT 1''', *key, db=db)
    if not proof or proof[0]['result'] != 'FAIL':
        return None
    row = proof[0]
    path = ROOT / row['path']
    if ROOT not in path.parents or path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
        return None
    raw = path.read_bytes()
    if digest(raw) != row['digest']:
        return None
    if kind == 'review':
        from adapters.codex import structured
        receipt = json.loads(raw)
        findings = json.loads(row['findings'])
        if receipt['instance'] != row['instance'] or structured(receipt)['findings'] != findings:
            return None
        if records(db,item,'delivery.v1') and (receipt.get('revision') != item['head'] or
                receipt.get('contract') != digest(json.loads(item['contract'])) or
                receipt.get('attempt') != item['attempt'] or receipt.get('task') != item['id'] or
                receipt.get('project') != item['project'] or receipt.get('role') != 'reviewer'):
            return None
        failures = [f for f in findings if f['severity'] in ('P0', 'P1')]
    else:
        data = json.loads(row['details'])
        if data != json.loads(raw) or data.get('contract') != digest(json.loads(item['contract'])) or data.get('result') != 'FAIL':
            return None
        failures = [data.get('error')] if data.get('error') and data.get('actions') else []
    if not failures:
        return None
    proof = dict(kind=kind, id=row['id'], artifact=row['digest'], revision=item['head'], failures=failures)
    if include_source and kind == 'review':
        proof['source'] = receipt.get('source')
    return proof


def report(db, item, kind, result):
    import meter
    meter.progress(db,item,result,kind)
    if item['status'] in ('READY_FOR_HANDOFF', 'MERGE_BLOCKED', FINAL) or item['attempt'] > 1:
        if result != 'PASS':
            note(db, item, 'rework.finding', dict(kind=kind, result=result, revision=item['head']))
        return
    if result == 'PASS' or records(db, item, 'rework.open'):
        return
    first = one('SELECT min(at) AS at FROM reviews WHERE task=? AND attempt=?',
                item['id'], item['attempt'], db=db)['at']
    first = first if first is not None else time.time()
    note(db, item, 'rework.open', dict(first=first, deadline=meter.repair_end(db,item,first), contract=digest(json.loads(item['contract'])),
                                        proof=evidence(db, item, kind), result=result))


def window(db, item):
    opened = records(db, item, 'rework.open')
    if opened:
        state = opened[0].copy()
    else:
        # Existing installations retain the first report and previously spent attempts.
        first = one('SELECT min(at) AS at FROM reviews WHERE task=?', item['id'], db=db)['at']
        proof = evidence(db, item, 'review') or evidence(db, item, 'verify')
        require(first and proof and item['attempt'] == 1, 'reworkMissingEvidence')
        state = dict(first=first, deadline=first + WINDOW, proof=proof, result='FAIL',
                     contract=digest(json.loads(item['contract'])))
    state['limit'] = 1
    state['used'] = max(item['attempt'] - 1, len(records(db, item, 'rework.claim')))
    grants = records(db, item, 'rework.owner')
    if grants:
        state.update(limit=grants[-1]['limit'], deadline=grants[-1]['deadline'])
    explicit = json.loads(item['contract'])['budget'].get('rework_seconds')
    if explicit:
        state['deadline'] = min(state['deadline'], state['first']+explicit)
    return state


def permit(db, item):
    main = root_task(db, item)
    require(main['id'] == item['id'], 'reworkUseMainTask ' + main['id'])
    import meter
    meter.check_claim(db,item)
    if not item['attempt']:
        require(item['status'] == 'READY', 'reworkMissingEvidence')
        return None
    require(item['status'] in ('NEEDS_CHANGES', 'READY'), 'reworkInactive')
    state = window(db, item)
    require(state['used'] < state['limit'], 'reworkExhausted')
    require(state['first'] <= time.time() < state['deadline'], 'reworkExpired')
    require(state['contract'] == digest(json.loads(item['contract'])), 'reworkScopeChanged')
    proof = state['proof']
    require(state['result'] == 'FAIL' and proof, 'reworkMissingEvidence')
    require(not records(db, item, 'rework.resolved'), 'reworkResolved')
    require(not records(db, item, 'rework.finding'), 'reworkNewFinding')
    original = dict(item, attempt=1, head=proof['revision'])
    require(evidence(db, original, proof['kind']) == proof, 'reworkMissingEvidence')
    require(not rows("SELECT 1 FROM agent_instances WHERE task=? AND state='RUNNING'", item['id'], db=db), 'reworkInFlight')
    require(not rows('SELECT 1 FROM task_attempts WHERE task=? AND ended IS NULL', item['id'], db=db), 'reworkInFlight')
    return state


def reserve(db, item, nonce):
    state = permit(db, item)
    if state:
        if not records(db, item, 'rework.open'):
            note(db, item, 'rework.open', state)
        note(db, item, 'rework.claim', dict(attempt=item['attempt'] + 1, nonce=nonce,
                                            deadline=state['deadline'], proof=state['proof']['id']))
    return state


def guard(db, item):
    if item['status'] == FINAL and item['checkpoint'] == 'PAUSED':
        grants = records(db, item, 'rework.owner')
        require(grants and time.time() < grants[-1]['deadline'], 'reworkExpired')
        return grants[-1]['deadline']
    if item['attempt'] <= 1 or item['status'] not in ('IN_PROGRESS', 'CODE_REVIEW'):
        return None
    claims = records(db, item, 'rework.claim')
    require(claims and claims[-1]['attempt'] == item['attempt'], 'reworkMissingClaim')
    claim = claims[-1]
    lock = one('SELECT nonce,expires FROM task_locks WHERE task=?', item['id'], db=db)
    require(lock['nonce'] == claim['nonce'] and time.time() < min(lock['expires'], claim['deadline']), 'reworkExpired')
    return claim['deadline']


def refusal(t, reason):
    with transaction() as db:
        item = task(t, db)
        note(db, item, 'rework.denied', dict(reason=str(reason)[:240], version=item['version']))
        if item['status'] in ('READY', 'NEEDS_CHANGES') and str(reason).startswith('rework'):
            from scheduler.queueing import transition
            transition(db, t, 'BLOCKED', 'scheduler', str(reason))


def advisory(p, db=None):
    # Unbound free-text packets have no trustworthy task or plan identity.
    require(not rows("""SELECT 1 FROM tasks t WHERE project=? AND status NOT IN ('DONE','CANCELLED')
        AND (status IN ('NEEDS_CHANGES','PAUSED','BLOCKED','AWAITING_FINAL','MERGE_BLOCKED') OR
        EXISTS (SELECT 1 FROM audit_logs a WHERE a.task=t.id AND a.action='rework.open'))""", p, db=db),
        'reworkTaskRequired')


def owner_scope(t, limit, deadline, db=None):
    item = task(t, db)
    require(item['status'] in ('PAUSED', 'BLOCKED', 'NEEDS_CHANGES'), 'reworkInactive')
    require(root_task(db, item)['id'] == t, 'reworkUseMainTask')
    state = window(db, item) if item['attempt'] else None
    require(type(limit) is int and 0 <= limit <= 100 and type(deadline) is int and deadline > time.time(), 'reworkOwnerScope')
    return dict(operation='factory.rework.resume.v1', project=item['project'], task=t, version=item['version'],
                contract=digest(json.loads(item['contract'])), revision=item['head'], base=item['base'],
                first=state['first'] if state else None, used=state['used'] if state else 0,
                limit=limit, deadline=deadline, site=digest(str(ROOT)))


def authorize(t, limit, deadline, signature):
    """Only a signature over this exact revision, version and absolute limits can resume."""
    import subprocess
    from scheduler.queueing import approved, transition
    key = ROOT / 'decision-center/policies/rework-owner.pub'
    require(key.is_file() and key.resolve() == key and key.stat().st_nlink == 1, 'reworkOwnerKeyMissing')
    signature = Path(signature)
    require(signature.is_file() and signature.stat().st_size <= 16384, 'reworkSignature')
    scope = owner_scope(t, limit, deadline)
    result = subprocess.run(['/usr/bin/openssl', 'dgst', '-sha256', '-verify', str(key), '-signature', str(signature)],
                            input=(encode(scope) + '\n').encode(), capture_output=True, timeout=5)
    require(result.returncode == 0, 'reworkSignature')
    with transaction() as db:
        require(scope == owner_scope(t, limit, deadline, db), 'reworkStaleGrant')
        item = task(t, db)
        require(approved(db, item) and project(item['project'], db)['status'] == 'ACTIVE', 'reworkInactive')
        require(not item['deadline'] or time.time() < item['deadline'], 'taskExpired')
        note(db, item, 'rework.owner', scope)
        if item['status'] == 'NEEDS_CHANGES':
            transition(db, t, 'PAUSED', 'owner', 'signed rework adjustment')
        if item['checkpoint'] == FINAL and item['status'] == 'PAUSED':
            tested = records(db, item, 'rework.tested') or records(db, item, 'rework.resolved')
            require(tested and tested[-1]['revision'] == item['head'], 'reworkMissingEvidence')
            return transition(db, t, FINAL, 'owner', 'signed final review resume')
        ready = transition(db, t, 'READY', 'owner', 'signed rework resume')
        require(item['attempt'] < json.loads(item['contract'])['budget']['max_attempts'], 'reworkExhausted')
        permit(db, ready)
        return ready


def final_instance(db, item):
    # A legacy handoff reopens review on the same attempt and revision. Keep
    # subsequent pause/resume versions in the same send/reconciliation window.
    start = one("""SELECT coalesce(max(version),0) AS version FROM task_events
                   WHERE task=? AND previous='HANDOFF_BLOCKED' AND status=?""",
                item['id'], FINAL, db=db)['version']
    unsent = {entry['instance'] for entry in records(db, item, 'rework.unsent')}
    for entry in reversed(records(db, item, 'rework.invoke.reviewer')):
        if entry['version'] < start or entry['instance'] in unsent:
            continue
        if rows('SELECT 1 FROM task_events WHERE task=? AND version=? AND status=? AND attempt=? AND revision=?',
                item['id'], entry['version'], FINAL, item['attempt'], item['head'], db=db):
            return entry['instance']


def final_receipt(item, source):
    instance = final_instance(None, item)
    if not instance:
        return None
    from adapters.native import reconcile_final
    native_reply = reconcile_final(item, instance, source)
    result = one("""SELECT i.result,i.thread,a.digest FROM agent_instances i JOIN artifacts a
        ON a.path=i.result AND a.task=i.task AND a.project=i.project AND a.kind=i.role
        WHERE i.id=? AND i.task=? AND i.project=? AND i.role='reviewer' AND i.state='DONE'""",
        instance, item['id'], item['project'])
    path = ROOT / result['result']
    require(path.resolve() == path and ROOT in path.parents, 'reworkMissingEvidence')
    raw = path.read_bytes()
    require(digest(raw) == result['digest'], 'reworkMissingEvidence')
    receipt = json.loads(raw)
    if native_reply is not None:
        require(receipt['thread'] == native_reply['thread'] and receipt['result'] == native_reply['result'],
                'reworkMissingEvidence')
    require(receipt['instance'] == instance and receipt['thread'] == result['thread'] and
            receipt['role'] == 'reviewer' and receipt.get('revision') == item['head'] and
            receipt.get('source') == digest(source.encode()), 'reworkMissingEvidence')
    return receipt


def start_instance(db, item, role, instance):
    state = item['status']
    if role == 'builder':
        require(state == 'IN_PROGRESS', 'reworkLeaseRequired')
    elif role == 'architect':
        import stages
        plan = stages.locked(db, item)
        require(state == 'CODE_REVIEW' and plan and 'architecture' in plan['stages'], 'architectureNotPlanned')
    else:
        require(role == 'reviewer' and (state in (FINAL, 'READY_FOR_HANDOFF', 'MERGE_BLOCKED') or
                (state == 'CODE_REVIEW' and item['attempt'] == 1)), 'reworkReviewNotPlanned')
    require(not rows("SELECT 1 FROM agent_instances WHERE task=? AND state='RUNNING'", item['id'], db=db), 'reworkInFlight')
    if state in ('IN_PROGRESS', 'CODE_REVIEW', FINAL):
        action = 'rework.invoke.' + role
        starts = records(db, item, action)
        if state == FINAL:
            require(not final_instance(db, item), 'reworkAlreadySent')
        else:
            require(not any(entry['version'] == item['version'] for entry in starts), 'reworkAlreadySent')
        note(db, item, action, dict(version=item['version'], instance=instance))


def check_instance(request, instance=None):
    from scheduler.queueing import execution_guard
    item = task(request['task'])
    execution_guard(item)
    row = one('SELECT task,project,role,state FROM agent_instances WHERE id=?', instance or request['request'])
    require(row == dict(task=item['id'], project=item['project'], role=request['role'], state='RUNNING') and
            time.time() < request['deadline'] and item['project'] == request['project'], 'reworkInactive')
    require((request['role'] == 'builder' and item['status'] == 'IN_PROGRESS') or
            (request['role'] == 'architect' and item['status'] == 'CODE_REVIEW') or
            (request['role'] == 'reviewer' and item['status'] in ('CODE_REVIEW', FINAL, 'READY_FOR_HANDOFF', 'MERGE_BLOCKED')),
            'reworkInactive')
