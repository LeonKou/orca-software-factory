"""One frozen plan per delivery. Task events are the only stage cursor."""
import json
from core import audit, config, digest, require, rows, task
from decisions import protection
import rework


VERSION = 'delivery.v1'
# The independent review is mandatory even for a low-risk code change.
STEPS = {
    'build': ('builder', 'candidate'),
    'review': ('reviewer', 'independent verdict'),
    'verify': ('verifier', 'required assertions'),
    'repair': ('builder', 'one correction and targeted test'),
    'final': ('reviewer', 'one independent targeted verdict'),
    'handoff': ('release', 'verified local package'),
    'accept': ('commander', 'owner grant and verified merge'),
}


def plan(contract, base, root):
    protected = protection(contract)
    level = {'low': 1, 'medium': 2, 'high': 3}[contract['risk']]
    if protected:
        level = max(level, 4 if protected in ('production', 'payment', 'migration', 'permissions', 'sensitive') else 2)
    caps = dict(build=1, review=1, repair=1, final=1, recheck=3, legacy=1)
    steps = STEPS.copy()
    if level >= 3:
        caps['architecture'] = 2  # one assessment per candidate, including a repair
        steps['architecture'] = ('architect', 'candidate impact and recovery assessment')
    overrides = contract.get('stage_calls', {})
    require(isinstance(overrides, dict) and overrides.keys() <= caps.keys(), 'invalidStageBudget')
    for name, value in overrides.items():
        require(type(value) is int and 0 <= value <= caps[name], 'invalidStageBudget')
        caps[name] = value
    checks = contract.get('required_checks', [])
    require(isinstance(checks, list) and all(isinstance(s, str) and s.strip() for s in checks), 'invalidChecks')
    budget = contract['budget']
    site_limit = config('budgets.yaml')['task']['max_calls']
    requested = budget.get('max_calls', site_limit)
    require(type(requested) is int and requested >= 0, 'invalidCallBudget')
    if 'rework_seconds' in budget:
        require(type(budget['rework_seconds']) is int and 0 < budget['rework_seconds'] <= budget['max_minutes']*60,
                'invalidReworkDeadline')
    roles=['commander','builder','reviewer','verifier','release']
    if protected:
        roles.append('secretary')
    if level>=3:
        roles.append('architect')
    return dict(version=VERSION, delivery=root, base=base, contract=digest(contract), roles=roles,
                goal=contract['goal'], criteria=rework.criteria(contract), scope=contract['allowed_paths'],
                risk='L'+str(level), owner='commander', supervisor='super-assistant',
                approval=protected, checks=checks, stages={name: dict(role=role, exit=exit_condition)
                    for name, (role, exit_condition) in steps.items()},
                budget=dict(budget, calls=caps, parallel=1, stalled=2,
                            max_calls=min(requested, site_limit)))


def freeze(db, item):
    root = rework.root_task(db, item)
    contract = json.loads(item['contract'])
    frozen = plan(contract, item['base'], root['id'])
    audit(db, 'commander', VERSION, item['project'], item['id'], frozen)


def locked(db, item):
    saved = rework.records(db, item, VERSION)
    if not saved:
        require(not rows("SELECT 1 FROM task_events WHERE task=? AND status='PLANNING' AND reason=?",
                         item['id'], VERSION, db=db), 'deliveryPlanMissing')
        return None  # Existing tasks keep their original policy.
    require(len(saved)==1, 'deliveryPlanChanged')
    frozen = saved[0]
    expected = plan(json.loads(item['contract']), item['base'], frozen['delivery'])
    if frozen != expected:
        # Older v1 plans used the site cap and listed architect only as a role.
        previous = json.loads(json.dumps(expected))
        previous['stages'].pop('architecture', None)
        previous['budget']['calls'].pop('architecture', None)
        previous['budget']['max_calls'] = config('budgets.yaml')['task']['max_calls']
        require(frozen == previous, 'deliveryPlanChanged')
    require(task(frozen['delivery'],db)['project']==item['project'],'deliveryPlanChanged')
    return expected


def current(item):
    status = item['status']
    if status == 'IN_PROGRESS':
        return 'repair' if item['attempt'] > 1 else 'build'
    if status == 'CODE_REVIEW':
        return 'verify' if item['attempt'] > 1 else 'review'
    return {'AWAITING_FINAL': 'final', 'VERIFYING': 'verify', 'HANDOFF_BLOCKED': 'handoff',
            'NEEDS_CHANGES': 'repair', 'READY_FOR_HANDOFF': 'accept', 'MERGE_BLOCKED': 'accept',
            'READY': 'repair' if item['attempt'] else 'build', 'DONE': 'complete'}.get(status, status.lower())


def describe(db, t):
    item = task(t, db)
    frozen = locked(db, item)
    root = task(frozen['delivery'], db) if frozen else rework.root_task(db, item)
    import meter
    comment=None
    stage=current(root)
    if root['status']=='CODE_REVIEW' and rows("""SELECT 1 FROM messages WHERE task=? AND version=?
            AND json_extract(body,'$.to')='architect' AND NOT EXISTS
            (SELECT 1 FROM messages WHERE task=? AND version=? AND json_extract(body,'$.from')='architect')""",
            root['id'],root['version'],root['id'],root['version'],db=db):
        stage='architecture'
    if root['status']=='READY_FOR_HANDOFF':
        from lifecycle import review_comment
        from orchestrator.pipeline import gates
        if gates(root['id'],db=db)['result']=='PASS':
            comment=review_comment(root,db)
    return dict(review_comment=comment,usage=meter.journal(db,root['project'],root['id']), stalled=meter.stalled(db,root),
                task=t, delivery=root['id'], plan=locked(db, root), status=root['status'],
                stage=stage, version=root['version'], reason=root['reason'], deadline=root['deadline'],
                backlog=rework.records(db, root, 'delivery.backlog'),
                evidence=rows('SELECT id,result,revision,driver,artifact FROM evidence WHERE task=? ORDER BY rowid',
                              root['id'], db=db))


def condition_inputs(contract, source, driver):
    # Single-file drivers share the source and execute the ordered cases in one sandbox.
    # A changed setup can affect every later case, including persistence checks.
    suite = contract.get('cases', contract.get('behaviors'))
    return {name: digest([name, source, driver, suite, rework.criteria(contract)])
            for name in contract['required_evidence']}


def invalidated(previous, inputs):
    return sorted(name for name, key in inputs.items() if previous.get(name) != key)
