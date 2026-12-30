"""Exercise the deployed runtime with temporary Git remotes and no live provider or owner."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch


def exercise(root, strategy):
    from adapters import bridge, orca_projects as host
    from core import config, git, meta, read, save, task, transaction
    from library import operate as library
    import lifecycle
    from lifecycle import operate
    from operations import control
    from orchestrator import pipeline
    from orchestrator.closure import record_merge, request_record
    from scheduler.queueing import enqueue

    def refused(call, reason):
        try:
            call()
        except ValueError as error:
            assert reason in str(error), error
        else:
            raise AssertionError('Expected refusal: ' + reason)

    def approve(receipt):
        with transaction() as db:
            changed = db.execute("""UPDATE decisions SET status='APPROVED', approved_by='Human Owner',
                resolved=1, expires=4102444800, conditions='' WHERE id=? AND status='PENDING'""",
                (receipt['decision'],))
            assert changed.rowcount == 1

    def act(operation, **extra):
        return operate(operation, dict(task=task_id, branch=branch, **extra))

    findings = []

    def model(args, payload, timeout):
        request = json.loads(payload)
        role = request['role']
        matches = library('match', dict(role=role, goal=contract['goal']))
        material = request['context'].get('reference_material', [])
        assert [row['sha256'] for row in material] == [row['sha256'] for row in matches]
        assert 'TEMPLATE_ONLY' not in payload
        assert ('USER_GOAL' in payload) == (role == 'reviewer')
        code = "import sys\nfrom pathlib import Path\nif sys.argv[1] == 'invalid': sys.exit('error')\nif sys.argv[1] == 'save': Path('out.txt').write_text('ok')"
        code += '\n# ' + request['task']
        result = code if role == 'builder' else json.dumps(dict(result='PASS', findings=findings))
        return dict(request, status='OK', thread=request['request'], result=result)

    def create(*args):
        assert args[:2] == ('worktree', 'create')
        git(source, 'worktree', 'add', '-q', '-b', branch, str(work), 'trunk')
        trees.append(dict(main, id=work.name, instance='instance-'+work.name, path=str(work), branch=branch,
                          main=False, comment=args[args.index('--comment') + 1]))

    def remote(repo, path):
        if path.startswith('/git/matching-refs/'):
            return []
        ref = 'trunk' if path.endswith('/trunk') else branch
        return dict(name=ref, protected=False, commit=dict(sha=git(bare, 'rev-parse', ref)))

    source, bare, work = root/'repo', root/'origin.git', root/'work'
    project = 'counter'
    task_id = 'CHECK-001'
    branch = 'feature/flow'
    source.mkdir()
    git(source, 'init', '-q', '-b', 'trunk')
    (source/'cli.py').write_text('print(1)\n')
    git(source, 'add', 'cli.py')
    git(source, 'commit', '-qm', 'Start')
    git(source, 'clone', '--bare', '.', str(bare))
    git(source, 'remote', 'add', 'origin', str(bare))
    git(source, 'fetch', 'origin')
    git(source, 'branch', '--set-upstream-to=origin/trunk')
    engine('import', project=project, path=str(source))
    clone = live/'examples'/project
    git(source, 'commit', '--allow-empty', '-qm', 'Advance')
    base = git(source, 'rev-parse', 'HEAD')
    git(source, 'push', 'origin', 'trunk')
    cases = [dict(check='positive', args=['valid'], exit=0, stdout=''),
             dict(check='negative', args=['invalid'], exit=1, stdout=''),
             dict(check='persist', args=['save'], exit=0, stdout='', file='out.txt', content='ok'),
             dict(check='regression', args=['again'], exit=0, stdout='')]
    contract = dict(id=task_id, project_id=project, title='Save', goal='Persist valid arguments',
                    type='feature', priority='P1', risk='low', allowed_paths=['cli.py'],
                    verification_profile='python-cli', required_evidence=[c['check'] for c in cases],
                    acceptance_criteria=['Persist'], cases=cases,
                    budget=dict(max_attempts=2, max_minutes=15, max_changed_lines=30))
    refused(lambda: enqueue(contract), 'baselineChanged')
    engine('import', project=project, path=str(source))
    assert enqueue(contract)['base'] == base
    for name, role, trigger, marker in [('fixed', 'builder', '单文件源码', 'TEMPLATE_ONLY'),
                                        ('selected', 'reviewer', 'persist', 'USER_GOAL')]:
        path = root/name
        path.mkdir()
        (path/'SKILL.md').write_text(f'---\nname: {name}\ndescription: regression\nlicense: MIT\n---\n{marker}')
        entry = library('preview', dict(path=str(path), name=name))
        library('install', dict(path=str(path), name=name, reviewed=True, roles=[role],
                                trigger=trigger, sha256=entry['sha256']))
    bots = {role: dict(id=role) for role in config('agents.json')}
    save(bridge.BINDING, dict(platform='ade', cli='fixture', bots=bots))
    with patch.object(bridge, 'run', model), patch.object(bridge, 'probe'):
        assert pipeline.run(task_id)['status'] == 'READY_FOR_HANDOFF'
        item = task(task_id)
        head = item['head']
        notes = meta(project)/'releases'/task_id/head/'notes.json'
        previous = read(notes)
        pipeline.review(item)
        assert read(notes)['review'] != previous['review']
        save(notes, previous)
        assert pipeline.gates(task_id)['result'] == 'BLOCKED'
        refused(lambda: request_record(task_id), '门禁')
        pipeline.handoff(task_id)
        assert read(notes)['review'] == pipeline.gates(task_id)['review']

    main = dict(id='main', instance='primary', path=str(source), branch='trunk', main=True,
                children=[], active=False, occupied=False, comment='', archived=False)
    trees = [main]
    proof = dict(pr=7, head=head, base=base, reviewers=['peer'], reviewIds=[11], checks=[12],
                 statuses=[13], mergeable='clean', merge=None, url='https://github.com/test/repo/pull/7')
    host.registration = lambda root: dict(repo='repo')
    host.origin = lambda root: 'test/repo'
    host.default_branch = lambda *args: 'trunk'
    host.worktrees = lambda repo: trees
    host.github = remote
    host.orca = create
    host.reviews = lambda *args: dict(proof)
    missing = dict(task='CHECK-003', branch=branch)
    enqueue(dict(contract, id=missing['task']))
    with patch.object(host, 'orca', side_effect=host.CreateStopped('createStopped')):
        refused(lambda: operate('create', missing), 'createStopped')
    control('cancel', missing['task'])
    pending = operate('abandon', missing)
    approve(pending)
    assert operate('abandon', missing)['released'] and not work.exists()
    cancelled = 'CHECK-002'
    enqueue(dict(contract, id=cancelled))
    operate('create', dict(task=cancelled, branch=branch))
    control('cancel', cancelled)
    release = lambda: operate('abandon', dict(task=cancelled, branch=branch))
    pending = release()
    refused(lambda: act('adopt'), 'treeClaimed')
    approve(pending)
    assert release()['released'] and work.exists()
    assert not act('adopt')['owned']
    git(work, 'fetch', str(clone), head)
    git(work, 'merge', '--ff-only', head)
    git(work, 'push', '-u', 'origin', branch)
    act('submit')
    act('review', pr=7)
    approve(act('merge'))
    assert not act('merge')['remoteWrite']
    if strategy == 'merge':
        pipeline.verify(item)
        act('submit')
        assert act('merge')['operation'] == 'merge'
    parents = ['-p', base] if strategy == 'squash' else ['-p', base, '-p', head]
    commit = git(work, 'commit-tree', head+'^{tree}', *parents, '-m', 'Merged')
    git(work, 'push', 'origin', commit+':trunk')
    proof['merge'] = commit
    if strategy == 'squash':
        pipeline.verify(item)
    pending = act('sync')
    assert pending['operation'] == 'reconfirm' and act('sync') == pending
    assert git(source, 'rev-parse', 'HEAD') == git(clone, 'rev-parse', 'HEAD') == base
    approve(pending)
    # Switch to another branch pointing at the exact same object after fetch.
    for target in [source, clone]:
        def switching_git(path, *args):
            output = git(path, *args)
            if path == target and args[0] == 'fetch':
                git(path, 'switch', '-c', 'parallel', base)
            return output
        with patch.object(lifecycle, 'git', switching_git):
            refused(lambda: act('sync'), 'upstreamChanged')
        assert git(target, 'rev-parse', 'parallel') == git(target, 'rev-parse', 'trunk') == base
        assert 'synced' not in read(meta(project)/'tasks'/(task_id+'.ade.json'))
        git(target, 'switch', 'trunk')
    synced = act('sync')
    approve(synced['recordApproval'])
    with patch.object(bridge, 'run', model), patch.object(bridge, 'probe'):
        findings.append(dict(severity='P1', location='cli.py:1', reason='review again'))
        assert pipeline.review(item)['result'] == 'FAIL'
        assert task(task_id)['status'] == 'MERGE_BLOCKED'
        refused(lambda: record_merge(task_id, commit), 'MERGE_BLOCKED')
        refused(lambda: control('cancel', task_id), 'MERGE_BLOCKED')
        with patch.object(pipeline, 'verify_code', return_value=dict(result='FAIL', exit_code=1)):
            assert pipeline.verify(task(task_id))['result'] == 'FAIL'
        findings.clear()
        assert pipeline.review(task(task_id))['result'] == 'PASS'
        assert task(task_id)['status'] == 'MERGE_BLOCKED'
        pipeline.verify(task(task_id))
        assert task(task_id)['status'] == 'READY_FOR_HANDOFF'
    refused(lambda: record_merge(task_id, commit), 'staleReview')
    approve(act('sync'))
    current = act('sync')['recordApproval']
    assert current['digest'] != synced['recordApproval']['digest']
    approve(current)
    assert record_merge(task_id, commit)['status'] == 'DONE'
    git(source, 'commit', '--allow-empty', '-qm', 'Later')
    git(source, 'push', 'origin', 'trunk')
    assert act('sync')['synced'] == git(source, 'rev-parse', 'HEAD')
    approve(act('archive'))
    assert act('archive')['archived']

    # A separate ready task may be superseded only after rechecking the PR.
    engine('import', project=project, path=str(source))
    task_id = 'CHECK-004'
    branch = 'feature/replacement'
    work = root/'replacement'
    base = enqueue(dict(contract, id=task_id))['base']
    with patch.object(bridge, 'run', model), patch.object(bridge, 'probe'):
        # The new baseline already contains the first candidate.
        assert pipeline.run(task_id)['status'] == 'READY_FOR_HANDOFF'
    act('create')
    act('prepare')
    git(work, 'push', '-u', 'origin', branch)
    head = task(task_id)['head']
    proof.update(head=head, base=base, merge=None)
    act('submit')
    act('review', pr=7)
    approve(act('merge'))
    act('merge')
    git(source, 'commit', '--allow-empty', '-qm', 'Concurrent change')
    git(source, 'push', 'origin', 'trunk')
    host.pull_status = lambda *args: dict(merged=bool(proof['merge']), state='open', head=head)
    approve(act('withdraw'))
    proof['merge'] = head
    refused(lambda: act('withdraw'), 'mergeMissing')
    proof['merge'] = None
    assert act('withdraw')['released'] and task(task_id)['status'] == 'CANCELLED'
    assert work.exists() and git(work, 'rev-parse', 'HEAD') == head
    engine('import', project=project, path=str(source))
    assert enqueue(dict(contract, id='CHECK-005'))['base'] == git(source, 'rev-parse', 'HEAD')


def engine(action, **kwargs):
    output = subprocess.check_output([sys.executable, '-I', '-B', script, base], text=True,
                                     input=json.dumps(dict(action=action, **kwargs)))
    return json.loads(output.splitlines()[-1])['result']


if __name__ == '__main__':
    script = Path(__file__).resolve().parents[1]/'engine.py'
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        base = root/'plugins-data/local.software-factory/factory'
        base.mkdir(parents=True, mode=0o700)
        live = base/'site/live'
        engine('install')
        sys.path.insert(0, str(live/'organization/runtime'))
        exercise(root, sys.argv[1])
