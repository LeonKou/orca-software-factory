"""Replay review findings with the installed driver, retaining both observations."""
import json
from core import ROOT, digest, meta, one, require
from gates import web
import bounded
import rework


def targets(db, item):
    if item['attempt'] <= 1:
        return None
    # Only a pre-plan task that already completed its old test can use legacy recovery.
    if not rework.records(db, item, 'delivery.v1') and not rework.records(db, item, 'rework.tested'):
        resolved = rework.records(db, item, 'rework.resolved')
        if resolved and resolved[-1].get('revision') == item['head'] and 'checks' not in resolved[-1]:
            return None
    proof = rework.window(db, item)['proof']
    require(proof and proof.get('revision') and proof.get('failures'), 'reworkMissingEvidence')
    original = dict(item, attempt=1, head=proof['revision'])
    recorded = rework.evidence(db, original, proof['kind'], include_source=True)
    require(recorded, 'reworkMissingEvidence')
    source = recorded.pop('source', None)
    require(recorded == proof, 'reworkMissingEvidence')
    if proof['kind'] != 'review':
        require(proof['kind'] == 'verify', 'reworkMissingEvidence')
        return None  # A driver failure already identifies a frozen contract check.
    require(source, 'reworkMissingEvidence')
    return dict(proof, source=source)


def suite(contract, proof):
    if not proof:
        return contract
    from scheduler.queueing import validate
    key = 'behaviors' if contract['verification_profile'] == web.PROFILE else 'cases'
    cases = []
    for finding in proof['failures']:
        case = finding.get('case')
        require(isinstance(case, dict) and isinstance(finding['location'],str) and
                finding['location'].split(':')[0] in contract['allowed_paths'],
                'reworkMissingEvidence 缺少受影响路径或可执行反例')
        if key == 'cases':
            require(isinstance(case.get('stdout'), str) and
                    set(case) <= {'check','args','exit','stdout','file','content'} and
                    (case.get('check') == 'persist' or not {'file','content'}.intersection(case)),
                    'reworkMissingEvidence 无效反例')
        cases.append(case)
    return validate(dict(contract, **{key: contract[key] + cases}))


def reproduce(path, contract, proof, folder):
    observations = []
    for index, finding in enumerate(proof['failures']):
        case = finding['case']
        ui = contract['verification_profile'] == web.PROFILE
        if ui:
            probe = dict(contract, behaviors=contract['behaviors'] + [case])
        else:
            probe = dict(contract, cases=[case], required_evidence=[case['check']])
        result = bounded.self_test(path, probe, folder.with_name(folder.name+'-original-'+str(index)))
        actions = result['actions']
        require(result['result'] == 'FAIL' and actions and result.get('error'), 'reworkNotReproduced')
        actual = actions[-1]
        if ui:
            require(actual['id'] == case['id'] and actual['result'] == 'FAIL', 'reworkNotReproduced')
        else:
            require(actual['argv'] == case['args'] and not actual['stderr'].startswith('bwrap:') and
                    actual['exit_code'] >= 0,
                    'reworkNotReproduced')
        observations.append(dict(finding=digest(finding), case=case, before=actual, error=result['error']))
    return observations


def confirm(path, contract, observations, folder, result):
    # The contract suite has shared filesystem state. Also replay CLI defects
    # under the same clean starting conditions as the original reproduction.
    if contract['verification_profile'] == web.PROFILE or result['result'] != 'PASS':
        return
    for observation in observations:
        case = observation['case']
        probe = dict(contract, cases=[case], required_evidence=[case['check']])
        replay = bounded.self_test(path, probe, folder)
        observation['replay'] = replay
        if replay['result'] != 'PASS':
            result.update(result='FAIL', exit_code=1, error=replay.get('error','反例复验失败'))
            return


def verified(db, item, proof, source, driver):
    """The final receipt must refer to every reproduced defect on this exact candidate."""
    tested = rework.records(db, item, 'rework.tested')
    require(tested and tested[-1]['revision'] == item['head'], 'reworkMissingEvidence')
    eid = tested[-1]['evidence']
    row = one("""SELECT e.details,a.path,a.digest FROM evidence e JOIN artifacts a ON e.artifact=a.id
        WHERE e.id=? AND e.project=? AND e.task=? AND e.attempt=? AND e.revision=? AND e.driver=?
        AND e.result='PASS' AND a.task=e.task AND a.project=e.project AND a.kind='verification'""",
        eid, item['project'], item['id'], item['attempt'], item['head'], driver, db=db)
    path = meta(item['project'])/'evidence'/(eid+'.json')
    require(path == ROOT/row['path'] and path.resolve() == path and path.is_file() and path.stat().st_nlink == 1,
            'reworkMissingEvidence')
    raw = path.read_bytes()
    data = json.loads(raw)
    contract = json.loads(item['contract'])
    require(digest(raw) == row['digest'] == tested[-1]['digest'] and data == json.loads(row['details']) and
            data['source'] == source and data['revision'] == item['head'] and data['driver'] == driver and
            data['contract'] == digest(contract) and data['attempt_id'] == item['attempt'] and
            data['project_id'] == item['project'] and data['task_id'] == item['id'] and
            data['layer'] == 'targeted' and data['result'] == 'PASS' and data['exit_code'] == 0 and
            data['original'] == digest(proof), 'reworkMissingEvidence')
    expanded = suite(contract, proof)
    ui = contract['verification_profile'] == web.PROFILE
    if ui:
        web.check_media(data, expanded)
    else:
        require(len(data['actions']) == len(expanded['cases']) and
                set(contract['required_evidence']) <= set(data['assertions']), 'reworkMissingEvidence')
        for case, action in zip(expanded['cases'], data['actions']):
            require(action['argv'] == case['args'] and action['exit_code'] == case['exit'] and
                    (not case['exit'] or action['stderr'].strip()), 'reworkMissingEvidence')
    observations = data['regressions']
    require(len(observations) == len(proof['failures']), 'reworkMissingEvidence')
    checks = []
    for index, finding in enumerate(proof['failures']):
        case = finding['case']
        observation = observations[index]
        require(observation['finding'] == digest(finding) and observation['case'] == case and
                observation['before'] and observation['error'], 'reworkMissingEvidence')
        if ui:
            actual = data['behaviors'][len(contract['behaviors']) + index]
        else:
            replay = observation['replay']
            require(replay['result'] == 'PASS' and len(replay['actions']) == 1 and
                    case['check'] in replay['assertions'], 'reworkMissingEvidence')
            actual = replay['actions'][0]
            require(actual['argv'] == case['args'] and actual['exit_code'] == case['exit'] and
                    (not case['exit'] or actual['stderr'].strip()), 'reworkMissingEvidence')
        checks.append(dict(id=digest([eid,row['digest'],index,finding]), result='PASS'))
        observation['after'] = actual
    return dict(id=eid, digest=row['digest'], revision=item['head'], checks=checks, observations=observations)
