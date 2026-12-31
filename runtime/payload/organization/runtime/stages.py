"""One frozen plan per delivery. Task events are the only stage cursor."""
import json
from core import audit, config, digest, one, require, rows, task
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
    'accept': ('secretary', 'owner grant and verified merge'),
}


def plan(contract, base, root):
    protected = protection(contract)
    level = {'low': 1, 'medium': 2, 'high': 3}[contract['risk']]
    if protected:
        level = max(level, 4 if protected in ('production', 'payment', 'migration', 'permissions', 'sensitive') else 2)
    caps = dict(build=1, review=1, repair=1, final=1, recheck=2)
    overrides = contract.get('stage_calls', {})
    require(isinstance(overrides, dict) and overrides.keys() <= caps.keys(), 'invalidStageBudget')
    for name, value in overrides.items():
        require(type(value) is int and 0 <= value <= caps[name], 'invalidStageBudget')
        caps[name] = value
    checks = contract.get('required_checks', [])
    require(isinstance(checks, list) and all(isinstance(s, str) and s.strip() for s in checks), 'invalidChecks')
    budget = contract['budget']
    if 'rework_seconds' in budget:
        require(type(budget['rework_seconds']) is int and 0 < budget['rework_seconds'] <= budget['max_minutes']*60,
                'invalidReworkDeadline')
    return dict(version=VERSION, delivery=root, base=base, contract=digest(contract),
                goal=contract['goal'], criteria=rework.criteria(contract), scope=contract['allowed_paths'],
                risk='L'+str(level), owner='commander', supervisor='super-assistant',
                approval=protected, checks=checks, stages={name: dict(role=role, exit=exit_condition)
                    for name, (role, exit_condition) in STEPS.items()},
                budget=dict(budget, calls=caps, parallel=1, stalled=2,
                            max_calls=config('budgets.yaml')['task']['max_calls']))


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
    frozen, = saved
    require(frozen['version'] == VERSION and frozen['base'] == item['base'] and
            frozen['contract'] == digest(json.loads(item['contract'])), 'deliveryPlanChanged')
    return frozen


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
    return dict(task=t, delivery=root['id'], plan=locked(db, root), status=root['status'],
                stage=current(root), version=root['version'], reason=root['reason'], deadline=root['deadline'],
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
