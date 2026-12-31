"""Exercise the deployed runtime with temporary Git remotes and no live provider or owner."""
import errno
import json
import os
import sqlite3
from contextlib import contextmanager, redirect_stdout
from io import StringIO
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch


def exercise(root, strategy):
    from adapters import bridge, orca_projects as host
    from core import config, git, meta, read, rows, save, task, transaction
    from library import operate as library
    import decisions
    import lifecycle
    from lifecycle import operate
    from operations import control
    from orchestrator import closure, pipeline
    from orchestrator.closure import record_merge, request_record
    from scheduler.queueing import enqueue

    def refused(call, reason):
        try:
            call()
        except ValueError as error:
            assert reason in str(error), error
        else:
            raise AssertionError('Expected refusal: ' + reason)

    def review_proof(*pages):
        with patch.object(host, 'command', return_value=pages), patch.object(host, 'github', side_effect=github_checks):
            return host.reviews('test/repo', 7, branch, 'trunk', head)

    def github_checks(repo, suffix):
        assert repo == 'test/repo'
        if suffix == '/pulls/7':
            return pr
        if suffix == '/commits/'+head+'/check-runs?per_page=100':
            return dict(total_count=1, check_runs=[dict(id=12, head_sha=head, conclusion='success')])
        if suffix == '/commits/'+head+'/status?per_page=100':
            return dict(total_count=1, statuses=[dict(id=13, state='success')])
        raise AssertionError(suffix)

    def approve(receipt):
        with transaction() as db:
            changed = db.execute("""UPDATE decisions SET status='APPROVED', approved_by='Human Owner',
                resolved=1, expires=4102444800, conditions='' WHERE id=? AND status='PENDING'""",
                (receipt['decision'],))
            assert changed.rowcount == 1

    def decide(did):
        with patch.object(decisions, 'terminal_context', return_value=dict(method='fixture')):
            with patch('builtins.input', return_value='approve '+did), redirect_stdout(StringIO()):
                return decisions.decide(did, 'approve', 30, '')['status']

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
    (source/'.gitignore').write_text('local.txt\n')
    git(source, 'add', '.gitignore')
    git(source, 'commit', '-qm', 'Start')
    git(source, 'clone', '--bare', '.', str(bare))
    git(source, 'remote', 'add', 'origin', str(bare))
    git(source, 'fetch', 'origin')
    git(source, 'branch', '--set-upstream-to=origin/trunk')
    engine('import', project=project, path=str(source))
    clone = live/'examples'/project
    (source/'local.txt').write_text('tracked')
    git(source, 'add', '-f', 'local.txt')
    git(source, 'commit', '-qm', 'Advance')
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

    def conflict(operation, target, filename):
        (target/'.git/info/exclude').write_text(filename + chr(10))

        def position():
            return (git(target, 'show-ref'), git(target, 'write-tree'), git(target, 'rev-parse', 'HEAD'))

        def inject(path, *args):
            if path == target and args[0] in ('apply', 'read-tree', 'merge'):
                assert not file.exists()
                file.write_bytes(b'concurrent local writer')
            return git(path, *args)

        file = target/filename
        before = position()
        with patch.object(lifecycle, 'git', inject):
            refused(operation, 'Git apply')
        assert position() == before and file.read_bytes() == b'concurrent local writer'
        file.unlink()

    conflict(lambda: operate('refresh', dict(project=project, path=str(source))), clone, 'local.txt')
    # A manual fast-forward cannot complete the interrupted import's intent.
    original = git(clone, 'rev-parse', 'HEAD')
    git(clone, 'merge', '--ff-only', base)
    refused(lambda: operate('refresh', dict(project=project, path=str(source))), 'receipt mismatch')
    git(clone, 'switch', '-qc', 'saved-manual')
    git(clone, 'branch', '-f', 'trunk', original)
    git(clone, 'switch', 'trunk')
    advance = lifecycle.fast_forward
    def interrupt_refresh(*args):
        advance(*args)
        raise InterruptedError('after Git commit')
    with patch.object(lifecycle, 'fast_forward', interrupt_refresh):
        try:
            operate('refresh', dict(project=project, path=str(source)))
        except InterruptedError:
            assert git(clone, 'rev-parse', 'HEAD') == base
        else:
            raise AssertionError('Missing interruption')
    refused(lambda: enqueue(contract), 'baselineChanged')
    recovered = engine('import', project=project, path=str(source))['revision']
    assert recovered['previous'] == original and recovered['base'] == base
    engine('import', project=project, path=str(source))
    assert enqueue(contract)['base'] == base
    def revision(version, body):
        path = root/'history'
        path.mkdir(exist_ok=True)
        lines = ['---', 'name: history', 'version: '+version, 'description: regression', 'license: MIT', '---', body]
        (path/'SKILL.md').write_text(chr(10).join(lines))
        entry = library('preview', dict(path=str(path), name='history'))
        return library('install', dict(path=str(path), name='history', previous=entry['previous'],
                       reviewed=True, roles=['builder'], trigger='history only', sha256=entry['sha256']))

    original = revision('1', 'first')
    revision('2', 'second')
    refused(lambda: revision('1', 'replaced'), 'libraryConflict')
    assert revision('1', 'first') == original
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
        # A site capability failure must not count as a development attempt.
        link = os.link
        denied = errno.EOPNOTSUPP if strategy == 'merge' else errno.EPERM
        name = 'change.patch' if strategy == 'merge' else 'notes.json'
        def reject_link(src, dst):
            if dst.name == name:
                raise OSError(denied, os.strerror(denied))
            return link(src, dst)
        with patch.object(os, 'link', side_effect=OSError(denied, os.strerror(denied))):
            refused(lambda: pipeline.run(task_id), 'handoffLink')
        assert task(task_id)['attempt'] == 0 and not rows('SELECT id FROM agent_instances WHERE task=?', task_id)
        with patch.object(os, 'link', reject_link):
            for _ in range(2):
                refused(lambda: pipeline.run(task_id), errno.errorcode[denied])
                assert task(task_id)['status'] == 'HANDOFF_BLOCKED'
                assert not rows('SELECT task FROM task_locks WHERE task=?', task_id)
                assert pipeline.gates(task_id)['result'] == 'BLOCKED'
        assert task(task_id)['attempt'] == 1
        calls = rows('SELECT id FROM agent_instances WHERE task=?', task_id)
        assert len(calls) == 2
        evidence = live / rows('SELECT path FROM artifacts WHERE task=? AND kind=?', task_id, 'verification')[0]['path']
        evidence.write_text('{}')
        refused(lambda: pipeline.handoff(task_id), 'result')
        subprocess.check_output([live/'ai-org', 'verify', task_id], text=True)
        assert task(task_id)['status'] == 'READY_FOR_HANDOFF'
        assert rows('SELECT id FROM agent_instances WHERE task=?', task_id) == calls
        assert len(rows('SELECT id FROM evidence WHERE task=?', task_id)) == 2
        # A publication can roll back after both files reached disk. A new
        # process must complete that same attempt without another model call.
        delivery_task = 'CHECK-DB'
        enqueue(dict(contract, id=delivery_task, acceptance_criteria=['Recover a rolled-back publication']))
        with transaction() as db:
            db.execute("""CREATE TRIGGER reject_delivery BEFORE INSERT ON audit_logs
                WHEN NEW.action='handoff.published' AND NEW.task='CHECK-DB'
                BEGIN SELECT RAISE(ABORT,'journal unavailable'); END""")
        try:
            pipeline.run(delivery_task)
        except sqlite3.IntegrityError as exc:
            assert 'journal unavailable' in str(exc)
        else:
            raise AssertionError('Expected publication rollback')
        blocked = task(delivery_task)
        assert blocked['status'] == 'HANDOFF_BLOCKED' and blocked['attempt'] == 1
        publications = "SELECT id FROM audit_logs WHERE action='handoff.published' AND task=?"
        assert not rows(publications, delivery_task)
        with transaction() as db:
            db.execute('DROP TRIGGER reject_delivery')
        for _ in range(2):
            subprocess.check_output([live/'ai-org', 'handoff', delivery_task], text=True)
        assert task(delivery_task)['head'] == blocked['head'] and pipeline.gates(delivery_task)['result'] == 'PASS'
        assert len(rows(publications, delivery_task)) == 1
        assert len(rows('SELECT id FROM agent_instances WHERE task=?', delivery_task)) == 2
        with transaction() as db:
            from scheduler.queueing import transition
            transition(db, delivery_task, 'CANCELLED', 'portfolio', 'Fixture complete')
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
        canonical = read(notes)
        for key, value in [('task', 'CHECK-999'), ('result', 'FAIL'), ('checks', {'1': 'FAIL'}),
                           ('goal', 'another goal'), ('rollback', 'wrong baseline'), ('scope', 'publish')]:
            save(notes, dict(canonical, **{key: value}))
            report = pipeline.gates(task_id)
            assert report['result'] == report['checks']['9'] == 'BLOCKED'
            refused(lambda: request_record(task_id), '门禁')
            for file in ('change.patch', 'notes.json'):
                try:
                    engine('export', task=task_id, file=file)
                except subprocess.CalledProcessError as error:
                    assert '交接清单' in error.output
                else:
                    raise AssertionError('Exported invalid '+key)
        save(notes, canonical)
        assert json.loads(engine('export', task=task_id, file='notes.json')['text']) == canonical

    main = dict(id='main', instance='primary', path=str(source), branch='trunk', main=True,
                children=[], active=False, occupied=False, comment='', archived=False)
    trees = [main]
    repo = dict(full_name='test/repo')
    pr = dict(number=7, merged=False, state='open', draft=False, user=dict(login='owner'),
              html_url='https://github.com/test/repo/pull/7', mergeable_state='clean',
              base=dict(sha=base, ref='trunk', repo=repo), head=dict(sha=head, ref=branch, repo=repo))
    proof = review_proof([])
    assert proof['reviewers'] == proof['reviewIds'] == []
    assert proof['checks'] == [12] and proof['statuses'] == [13]
    comment=lifecycle.review_comment(task(task_id))
    with patch.object(host,'github',side_effect=github_checks), patch.object(host,'command',return_value=[[]]):
        refused(lambda: host.reviews('test/repo',7,branch,'trunk',head,['required']), 'checksMissing')
        refused(lambda: host.reviews('test/repo',7,branch,'trunk',head,comment=comment), 'reviewCommentMissing')
    with patch.object(host,'github',side_effect=github_checks), patch.object(host,'command',side_effect=[[],[[dict(user=pr['user'],body=comment)]]]):
        assert host.reviews('test/repo',7,branch,'trunk',head,comment=comment)==proof
    peer = dict(state='APPROVED', user=dict(login='peer'), commit_id=head, id=11)
    assert review_proof([dict(peer, user=pr['user'])]) == proof
    assert review_proof([dict(peer, commit_id=base)]) == proof
    refused(lambda: review_proof([dict(peer, state='CHANGES_REQUESTED')], [peer]), 'staleReview')
    with patch.dict(pr, number=8):
        refused(lambda: review_proof([]), 'staleReview')
    with patch.dict(pr['head'], sha=base):
        refused(lambda: review_proof([]), 'staleReview')
    with patch.dict(pr['base'], ref='other'):
        refused(lambda: review_proof([]), 'staleReview')
    if strategy == 'merge':
        proof = review_proof([peer])
        assert proof['reviewers'] == ['peer'] and proof['reviewIds'] == [11]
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
    # The approval terminal can be attached to either checkout. Occupancy
    # still blocks execution until the host reports both worktrees idle.
    occupied = main if strategy == 'merge' else trees[1]
    occupied['occupied'] = True
    assert decide(pending['decision']) == 'APPROVED'
    refused(lambda: act('sync'), 'treeBusy')
    assert git(source, 'rev-parse', 'HEAD') == git(clone, 'rev-parse', 'HEAD') == base
    occupied['occupied'] = False
    record = meta(project)/'tasks'/(task_id+'.ade.json')

    def no_success():
        assert 'synced' not in read(record)
        assert not rows("SELECT id FROM audit_logs WHERE action='ade.sync'")
        assert not rows("SELECT id FROM decisions WHERE target LIKE 'record-merge:%'")

    def drift(target, key):
        def changing_git(path, *args):
            output = git(path, *args)
            if path == target and args[0] == 'fetch':
                proof[key] = [proof[key][0] + 1]
            return output
        with patch.object(lifecycle, 'git', changing_git):
            refused(lambda: act('sync'), 'staleReview')
        no_success()
        assert git(target, 'rev-parse', 'HEAD') == base
        renewed = act('sync')
        assert renewed['operation'] == 'reconfirm'
        approve(renewed)

    drift(source, 'checks')
    # The same bytes can be staged by an unrelated process during the guard.
    prepared = []
    applied = []

    def observe(path, *args):
        if path == source and args[0] == 'diff' and '--binary' in args:
            prepared.append(True)
        if path == source and args[0] == 'apply':
            applied.append(args)
        return git(path, *args)

    def stage_then_fail(*args):
        if prepared:
            git(source, 'restore', '--source='+head, '--staged', '--worktree', '--', 'cli.py')
            raise ValueError('checksMissing')
        return dict(proof)

    with patch.object(lifecycle, 'git', observe), patch.object(host, 'reviews', stage_then_fail):
        refused(lambda: act('sync'), 'checksMissing')
    assert prepared and not applied and git(source, 'status', '--porcelain') == 'A  cli.py'
    assert git(source, 'write-tree') == git(work, 'rev-parse', head+'^{tree}')
    assert (source/'cli.py').read_bytes() == (work/'cli.py').read_bytes()
    no_success()
    git(source, 'restore', '--source='+base, '--staged', '--worktree', '--', 'cli.py')
    # Both an ordinary restore and a CRLF add can produce the exact target tree.
    # Exercise the gap after apply returns and the exit after the guard rejects.
    def concurrent_stage(early, crlf):
        events = []
        original_run = subprocess.run
        before = git(source, 'show-ref')
        content = (work/'cli.py').read_bytes()
        if crlf:
            content = content.replace(bytes([10]), bytes([13, 10]))

        def external():
            if crlf:
                (source/'cli.py').write_bytes(content)
                git(source, 'add', '--', 'cli.py')
            else:
                git(source, 'restore', '--source='+head, '--staged', '--worktree', '--', 'cli.py')
            events.append('external')

        def intercept(command, *args, **kwargs):
            result = original_run(command, *args, **kwargs)
            if 'apply' in command and '--index' in command and str(source) in command:
                events.append('apply')
                if early:
                    external()
            return result

        def reject_after_write(*args):
            if events:
                if not early:
                    external()
                raise ValueError('checksMissing')
            return dict(proof)

        with patch.object(subprocess, 'run', intercept), patch.object(host, 'reviews', reject_after_write):
            refused(lambda: act('sync'), 'checksMissing')
        assert events == ['apply', 'external']
        assert (source/'cli.py').read_bytes() == content
        assert git(source, 'write-tree') == git(work, 'rev-parse', head+'^{tree}')
        assert git(source, 'show-ref') == before and git(source, 'rev-parse', 'HEAD') == base
        assert json.loads(act('history')[0]['details'])['positions']['primary']['indexPending']
        refused(lambda: act('sync'), 'dirtyTree')
        no_success()
        # The fixture owner has inspected and saved the staged work.
        git(source, 'restore', '--source='+base, '--staged', '--worktree', '--', 'cli.py')

    git(source, 'config', 'core.autocrlf', 'input')
    for early in (True, False):
        for crlf in (True, False):
            concurrent_stage(early, crlf)
    conflict(lambda: act('sync'), source, 'cli.py')
    no_success()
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
    drift(clone, 'reviewIds' if strategy == 'merge' else 'statuses')
    assert git(source, 'rev-parse', 'HEAD') == commit
    partial = rows("SELECT details FROM audit_logs WHERE action='ade.sync-partial'")
    positions = json.loads(partial[-1]['details'])['positions']
    assert positions['primary']['actual'] == commit and positions['managed']['actual'] == base
    conflict(lambda: act('sync'), clone, 'cli.py')
    no_success()
    advance = lifecycle.fast_forward
    artifact = notes.with_name('change.patch')
    original_patch = artifact.read_bytes()
    previous_evidence = read(notes)['evidence']

    damaged = {path: path.read_bytes()[:10] for path in (artifact, notes)}

    def lose_patch(target, revision):
        advance(target, revision)
        if target.path == clone:
            for path, fragment in damaged.items():
                path.write_bytes(fragment)

    with patch.object(lifecycle, 'fast_forward', lose_patch):
        refused(lambda: act('sync'), 'staleReview')
    assert git(source, 'rev-parse', 'HEAD') == git(clone, 'rev-parse', 'HEAD') == commit
    no_success()
    with patch.object(host, 'reviews', side_effect=ValueError('checksMissing')):
        refused(lambda: act('sync'), 'checksMissing')
    assert all(path.read_bytes() == fragment for path, fragment in damaged.items())
    # The recovery intent must survive a new process and a different entry point.
    if strategy == 'merge':
        with patch.object(pipeline, 'verify_code', return_value=dict(result='FAIL', exit_code=1)):
            refused(lambda: act('sync'), 'staleReview')
        assert task(task_id)['status'] == 'MERGE_BLOCKED'
        result = subprocess.check_output([live/'ai-org', 'verify', task_id], text=True)
        assert json.loads(result)['result'] == 'PASS'
    else:
        with patch.object(pipeline, 'handoff', side_effect=ValueError('interrupted')):
            refused(lambda: act('sync'), 'interrupted')
        rename = Path.rename
        def stop_between_files(path, target):
            if path == notes:
                raise ValueError('second rename')
            return rename(path, target)
        with patch.object(Path, 'rename', stop_between_files):
            refused(lambda: pipeline.handoff(task_id), 'second rename')
        assert not artifact.exists() and notes.read_bytes() == damaged[notes]
        artifact.write_bytes(b'late owner sample 02')
        publish = pipeline.publish_delivery_file
        def stop_second_write(path, data):
            if path == notes:
                raise ValueError('second write')
            publish(path, data)
        with patch.object(pipeline, 'publish_delivery_file', stop_second_write):
            refused(lambda: pipeline.handoff(task_id), 'second write')
        assert artifact.read_bytes() == original_patch and not notes.exists()
        notes.write_bytes(b'late owner notes')
        subprocess.check_output([live/'ai-org', 'handoff', task_id], text=True)
        for path, expected in [(artifact, b'late owner sample 02'), (notes, b'late owner notes')]:
            assert any(p.read_bytes() == expected for p in path.parent.glob('superseded-*/'+path.name))
    no_success()
    renewed = act('sync')
    copies = list(notes.parent.glob('recovery-*'))
    assert len(copies) == 1
    assert all((copies[0]/path.name).read_bytes() == fragment for path, fragment in damaged.items())
    pipeline.handoff(task_id)
    assert list(notes.parent.glob('recovery-*')) == copies
    assert all((copies[0]/path.name).read_bytes() == fragment for path, fragment in damaged.items())
    assert renewed['operation'] == 'reconfirm' and renewed == act('sync')
    assert artifact.read_bytes() == original_patch and read(notes)['evidence'] != previous_evidence
    refused(lambda: request_record(task_id), 'mergeMissing')
    approve(renewed)

    @contextmanager
    def broken_commit():
        with transaction() as db:
            yield db
            if db.execute("SELECT 1 FROM audit_logs WHERE action='ade.sync'").fetchone():
                db.execute('PRAGMA defer_foreign_keys=ON')
                db.execute('INSERT INTO task_dependencies VALUES(?,?)', (task_id, 'MISSING'))

    with patch.object(lifecycle, 'transaction', broken_commit):
        try:
            act('sync')
        except sqlite3.IntegrityError as error:
            assert 'FOREIGN KEY' in str(error)
        else:
            raise AssertionError('Expected a deferred constraint failure')
    no_success()
    refused(lambda: request_record(task_id), 'mergeMissing')
    for path in (live/'decision-center/pending').glob('D-*.json'):
        assert rows('SELECT id FROM decisions WHERE id=?', path.stem)
    with patch.object(lifecycle, 'save', side_effect=OSError('cache unavailable')):
        try:
            act('sync')
        except OSError as error:
            assert str(error) == 'cache unavailable'
        else:
            raise AssertionError('Expected a post-commit cache failure')
    committed = request_record(task_id)
    synced = act('sync')
    assert synced['recordApproval'] == committed and read(record)['synced'] == commit
    assert len(rows("SELECT id FROM audit_logs WHERE action='ade.sync'")) == 1
    obsolete = synced['recordApproval']['decision']
    item = task(task_id)
    cached = live/'decision-center/pending'/(obsolete+'.json')
    assert cached.is_file()
    with transaction() as db:
        db.execute("UPDATE decisions SET status='DEFERRED' WHERE id=?", (obsolete,))
    assert pipeline.verify(item)['result'] == 'PASS'
    assert not cached.exists()
    assert rows('SELECT status FROM decisions WHERE id=?', obsolete)[0]['status'] == 'SUPERSEDED'
    old = act('sync')['decision']
    assert act('sync')['decision'] == old
    assert pipeline.verify(item)['result'] == 'PASS'
    assert rows('SELECT status FROM decisions WHERE id=?', old)[0]['status'] == 'SUPERSEDED'
    assert not (cached.parent/(old+'.json')).exists()
    refused(lambda: decide(old), '决策已处理')
    renewed = act('sync')
    proof['checks'].append(999)
    refused(lambda: decide(renewed['decision']), 'staleReview')
    proof['checks'].pop()
    occupied['occupied'] = True
    assert decide(renewed['decision']) == 'APPROVED'
    refused(lambda: act('sync'), 'treeBusy')
    occupied['occupied'] = False
    synced = act('sync')
    assert synced['recordApproval']['decision'] != obsolete
    approve(synced['recordApproval'])

    # Even with a valid owner receipt and optional peer approval, only the
    # independent review for this attempt and candidate can authorize registration.
    with transaction() as db:
        for change in (
            "DELETE FROM reviews WHERE task=?",
            "UPDATE agent_instances SET thread='' WHERE role='builder' AND task=?",
            "UPDATE agent_instances SET project='other' WHERE role='reviewer' AND task=?",
            "UPDATE artifacts SET kind='other' WHERE kind='builder' AND task=?",
            "UPDATE reviews SET findings='[{}]' WHERE task=?",
            "UPDATE reviews SET revision='stale' WHERE task=?",
            "UPDATE reviews SET attempt=attempt+1 WHERE task=?",
            """UPDATE agent_instances SET thread=(SELECT thread FROM agent_instances
               WHERE role='builder' AND task=?1) WHERE role='reviewer' AND task=?1""",
        ):
            db.execute('SAVEPOINT invalid_review')
            db.execute(change, (task_id,))
            refused(lambda: closure.merge_proof(db, item, commit), '门禁')
            db.execute('ROLLBACK TO invalid_review')
            db.execute('RELEASE invalid_review')

    with patch.dict(proof, merge=base):
        refused(lambda: record_merge(task_id, commit), 'mergeMissing')
    with patch.dict(proof, base=head):
        refused(lambda: record_merge(task_id, commit), 'staleReview')

    def changed_tree(path, *args):
        if args == ('rev-parse', commit+'^{tree}'):
            return git(path, 'rev-parse', base+'^{tree}')
        return git(path, *args)

    with patch.object(closure, 'git', changed_tree):
        refused(lambda: record_merge(task_id, commit), '合并树与验收版本不同')
    assert task(task_id)['status'] == 'READY_FOR_HANDOFF'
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
    original_id = trees[1]['id']
    trees[1]['id'] = 'reassigned'
    refused(lambda: decide(current['decision']), 'registryConflict')
    trees[1]['id'] = original_id
    # A historical merged PR alone cannot authorize a withdrawn merge.
    def during_tip(call, field, value, reason, hit=1):
        before = trees[-1][field]
        replies = []
        def changed(repo, path):
            reply = remote(repo, path)
            if path.endswith('/trunk'):
                replies.append(path)
                if len(replies) == hit:
                    trees[-1][field] = value
            return reply
        with patch.object(host, 'github', changed):
            refused(call, reason)
        assert len(replies) == hit and trees[-1][field] == value
        trees[-1][field] = before

    during_tip(lambda: decide(current['decision']), 'comment', 'another owner', 'registryConflict')
    git(bare, 'update-ref', 'refs/heads/trunk', base, commit)
    refused(lambda: decide(current['decision']), 'baselineChanged')
    git(bare, 'update-ref', 'refs/heads/trunk', commit, base)
    assert decide(current['decision']) == 'APPROVED'
    for field, value, reason in [('instance', 'replacement', 'registryConflict'),
                                 ('occupied', True, 'treeBusy'), ('children', ['dependent'], 'treeBusy')]:
        during_tip(lambda: record_merge(task_id, commit), field, value, reason)
        assert not rows("SELECT id FROM task_events WHERE status='DONE' AND task=?", task_id)
    with patch.object(host, 'default_branch', return_value='stable'):
        refused(lambda: record_merge(task_id, commit), 'upstreamChanged')
    git(bare, 'update-ref', 'refs/heads/trunk', base, commit)
    refused(lambda: record_merge(task_id, commit), 'baselineChanged')
    git(bare, 'update-ref', 'refs/heads/trunk', commit, base)
    assert task(task_id)['status'] == 'READY_FOR_HANDOFF'
    trees[1]['id'] = 'reassigned'
    refused(lambda: record_merge(task_id, commit), 'registryConflict')
    trees[1]['id'] = original_id

    def late_change(change, reason):
        queried = []
        def worktrees(repo):
            queried.append(repo)
            if len(queried) == 3:
                change()
            return trees
        with patch.object(host, 'worktrees', worktrees):
            refused(lambda: record_merge(task_id, commit), reason)
        assert len(queried) == 3 and task(task_id)['status'] == 'READY_FOR_HANDOFF'
        assert not rows("SELECT id FROM task_events WHERE status='DONE' AND task=?", task_id)

    for path in (artifact, notes, live/read(notes)['review'], live/read(notes)['evidence']):
        raw = path.read_bytes()
        late_change(lambda: path.write_bytes(b'{}'), '门禁')
        assert path.read_bytes() == b'{}'
        path.write_bytes(raw)
    late_change(lambda: git(clone, 'switch', '-qc', 'unrelated', base), '目标分支')
    assert git(clone, 'branch', '--show-current') == 'unrelated'
    git(clone, 'switch', 'trunk')
    late_change(lambda: git(source, 'switch', '-qc', 'external', commit), 'upstreamChanged')
    assert git(source, 'branch', '--show-current') == 'external'
    git(source, 'switch', 'trunk')
    assert record_merge(task_id, commit)['status'] == 'DONE'
    refused(lambda: closure.deployment(task_id,'prod'), 'deploymentApprovalRequired')
    grant=closure.deployment(task_id,'prod',request_grant=True)
    approve(grant)
    assert closure.deployment(task_id,'prod')['commit']==commit
    refused(lambda: closure.deployment(task_id,'other'), 'deploymentApprovalRequired')
    with transaction() as db:
        db.execute('UPDATE decisions SET expires=0 WHERE id=?',(grant['decision'],))
    refused(lambda: closure.deployment(task_id,'prod'), 'deploymentApprovalRequired')
    # Simulate a stale legacy pending row that predates transactional expiry.
    with transaction() as db:
        db.execute("UPDATE decisions SET status='PENDING' WHERE id=?", (obsolete,))
    with patch.object(decisions, 'terminal_context', return_value=dict(method='fixture')):
        with patch('builtins.input', return_value='approve '+obsolete), redirect_stdout(StringIO()):
            refused(lambda: decisions.decide(obsolete, 'approve', 30, ''), 'staleReview')
    assert record_merge(task_id, commit)['status'] == 'DONE'
    assert rows('SELECT status FROM decisions WHERE id=?', obsolete)[0]['status'] == 'SUPERSEDED'
    refused(lambda: decide(old), '决策已处理')
    proof['checks'].append(1001)
    after_done = act('sync')
    assert record_merge(task_id, commit)['status'] == 'DONE'
    assert act('sync') == after_done
    occupied['occupied'] = True
    assert decide(after_done['decision']) == 'APPROVED'
    refused(lambda: act('sync'), 'treeBusy')
    occupied['occupied'] = False
    assert act('sync')['checks'] == proof
    git(source, 'commit', '--allow-empty', '-qm', 'Later')
    git(source, 'push', 'origin', 'trunk')
    assert act('sync')['synced'] == git(source, 'rev-parse', 'HEAD')
    approve(act('archive'))
    during_tip(lambda: act('archive'), 'occupied', True, 'treeBusy', hit=4)
    assert not rows("SELECT id FROM audit_logs WHERE task=? AND action='ade.archive'", task_id)
    assert act('archive')['archived']

    # A separate ready task may be superseded only after rechecking the PR.
    engine('import', project=project, path=str(source))
    refreshed = act('sync')
    assert refreshed['archived'] and refreshed['managedRevision'] == git(source, 'rev-parse', 'HEAD')
    assert act('archive') == refreshed
    proof['checks'].append(1002)
    assert decide(act('sync')['decision']) == 'APPROVED'
    assert act('sync')['checks'] == proof
    assert record_merge(task_id, commit)['status'] == 'DONE'
    assert len(rows("SELECT id FROM task_events WHERE task=? AND status='DONE'", task_id)) == 1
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
    task_id = 'CHECK-005'
    branch = 'feature/empty'
    with patch.object(bridge, 'run', model), patch.object(bridge, 'probe'):
        assert pipeline.run(task_id)['status'] == 'READY_FOR_HANDOFF'
    if strategy == 'squash':
        with patch.object(host, 'orca', side_effect=host.CreatePending('a'*36)):
            refused(lambda: act('create'), 'creationUncertain')
    git(source, 'commit', '--allow-empty', '-qm', 'New baseline')
    git(source, 'push', 'origin', 'trunk')
    if strategy == 'squash':
        with patch.object(host, 'orca', side_effect=host.CreatePending(None)) as replay:
            refused(lambda: act('withdraw'), 'creationUncertain')
            assert replay.call_args.args[-2:] == ('--retry-request', 'a'*36)
        with patch.object(host, 'orca', side_effect=host.CreateStopped('createStopped')):
            pending = act('withdraw')
    else:
        pending = engine('ade', name='withdraw', contract=dict(task=task_id))
    assert task(task_id)['status'] == 'READY_FOR_HANDOFF'
    approve(pending)
    git(source, 'commit', '--allow-empty', '-qm', 'Another advance')
    git(source, 'push', 'origin', 'trunk')
    replacement = operate('withdraw', dict(task=task_id))
    assert replacement['digest'] != pending['digest']
    approve(replacement)
    assert act('withdraw')['released'] and act('withdraw')['released']
    assert task(task_id)['status'] == 'CANCELLED'
    engine('import', project=project, path=str(source))
    assert enqueue(dict(contract, id='CHECK-006'))['base'] == git(source, 'rev-parse', 'HEAD')
    assert not rows("SELECT id FROM decisions WHERE task='CHECK-006'")

    task_id, branch, work = 'CHECK-006', 'feature/cleanup', root/'cleanup'
    with patch.object(bridge, 'run', model), patch.object(bridge, 'probe'):
        assert pipeline.run(task_id)['status'] == 'READY_FOR_HANDOFF'
    act('create')
    act('prepare')
    git(work, 'push', '-u', 'origin', branch)
    head, base = task(task_id)['head'], task(task_id)['base']
    proof.update(head=head, base=base, merge=None)
    act('submit')
    act('review', pr=7)
    approve(act('merge'))
    act('merge')
    parents = ['-p', base] if strategy == 'squash' else ['-p', base, '-p', head]
    commit = git(work, 'commit-tree', head+'^{tree}', *parents, '-m', 'Merged')
    git(work, 'push', 'origin', commit+':trunk')
    proof['merge'] = commit
    registration = act('sync')['recordApproval']
    approve(registration)

    def replace_worktree(name):
        # Git changes the checkout while Orca still reports the original instance.
        saved = root/name
        git(source, 'worktree', 'move', str(work), str(saved))
        git(saved, 'switch', '--detach')
        git(source, 'worktree', 'add', '-q', str(work), branch)
        assert git(saved, 'rev-parse', 'HEAD') == git(work, 'rev-parse', 'HEAD') == head
        return saved

    def checkout_snapshot():
        index = Path(git(work, 'rev-parse', '--absolute-git-dir'))/'index'
        return (work.stat().st_ino, index, index.read_bytes(), (work/'cli.py').read_bytes(),
                git(work, 'symbolic-ref', 'HEAD'), git(source, 'rev-parse', branch),
                git(bare, 'rev-parse', branch), git(source, 'worktree', 'list', '--porcelain'))

    def hidden_edit(flag, operation):
        tracked = work/'cli.py'
        original = tracked.read_bytes()
        index = Path(git(work, 'rev-parse', '--absolute-git-dir'))/'index'
        git(work, 'update-index', '--'+flag, 'cli.py')
        tracked.write_bytes(original + b'# local edit\r\n')
        before = index.read_bytes(), tracked.read_bytes()
        assert not git(work, '--no-optional-locks', 'status', '--porcelain')
        refused(operation, 'cli.py')
        assert before == (index.read_bytes(), tracked.read_bytes())
        tracked.write_bytes(original)
        git(work, 'update-index', '--no-'+flag, 'cli.py')

    for flag in ('assume-unchanged', 'skip-worktree'):
        hidden_edit(flag, lambda: record_merge(task_id, commit))
        assert not rows("SELECT id FROM task_events WHERE task=? AND status='DONE'", task_id)
    replace_worktree('before-registration')
    before = checkout_snapshot()
    refused(lambda: record_merge(task_id, commit), '需匹配的主人限时批准')
    assert checkout_snapshot() == before
    assert not rows("SELECT id FROM task_events WHERE task=? AND status='DONE'", task_id)
    renewed = request_record(task_id)
    assert renewed['digest'] != registration['digest']
    assert decide(renewed['decision']) == 'APPROVED'
    assert record_merge(task_id, commit)['status'] == 'DONE'
    archive = act('archive')
    approve(archive)
    replace_worktree('before-archive')
    renewed = act('archive')
    assert renewed['digest'] != archive['digest']
    assert decide(renewed['decision']) == 'APPROVED'
    assert act('archive')['archived']
    token = act('preview')['preview']
    def remove():
        return act('remove', preview=token)
    local = remove()
    other = act('remote-delete', preview=token)['decision']
    if strategy == 'squash':
        with transaction() as db:
            db.execute("UPDATE decisions SET status='DEFERRED' WHERE id=?", (other,))
    assert decide(local['decision']) == 'APPROVED'
    calls = []
    def remove_tree(*args):
        calls.append(args)
        assert args == ('worktree', 'rm', '--worktree', 'identity:wt2:local:instance-cleanup')
        git(source, 'worktree', 'remove', str(work))
        trees.pop()
        if strategy == 'squash':
            raise InterruptedError('lost reply')
        return dict(branchDeleted=False)
    with patch.object(host, 'supports_keep_branch', return_value=True), patch.object(host, 'orca', remove_tree):
        for flag in ('assume-unchanged', 'skip-worktree'):
            hidden_edit(flag, lambda: act('preview'))
            hidden_edit(flag, remove)
            assert not calls and not rows("SELECT id FROM audit_logs WHERE task=? AND action='ade.remove-intent'", task_id)
        for key, value, reason in [('comment', 'another claim', 'registryConflict'), ('children', ['child'], 'treeBusy'),
                                   ('instance', 'replacement', 'registryConflict'), ('occupied', True, 'treeBusy')]:
            during_tip(remove, key, value, reason, hit=4)
            assert not calls and work.exists()
            assert not rows("SELECT id FROM audit_logs WHERE task=? AND action='ade.remove-intent'", task_id)
        saved = replace_worktree('before-removal')
        before = checkout_snapshot()
        refused(remove, 'staleReview')
        refused(lambda: act('remote-delete', preview=token), 'staleReview')
        refused(lambda: decide(other), 'staleReview')
        assert checkout_snapshot() == before and not calls
        assert not rows("SELECT id FROM audit_logs WHERE task=? AND action='ade.remove-intent'", task_id)
        refreshed = act('preview')['preview']
        assert refreshed != token
        token = refreshed
        renewed = remove()
        assert renewed['decision'] != local['decision'] and not calls
        assert decide(renewed['decision']) == 'APPROVED'
        assert checkout_snapshot() == before
        try:
            remove()
        except InterruptedError:
            assert strategy == 'squash'
        assert remove()['removed'] and len(calls) == 1
        assert (saved/'cli.py').read_bytes() == before[3]
    assert git(source, 'rev-parse', branch) == git(bare, 'rev-parse', branch) == head
    assert rows('SELECT status FROM decisions WHERE id=?', other)[0]['status'] == 'SUPERSEDED'
    assert not (live/'decision-center/pending'/(other+'.json')).exists()
    refused(lambda: decide(other), '决策已处理')


def engine(action, **kwargs):
    output = subprocess.check_output([sys.executable, '-I', '-B', script, base], text=True,
                                     input=json.dumps(dict(action=action, **kwargs)))
    return json.loads(output.splitlines()[-1])['result']


if __name__ == '__main__':
    # Imports into the verified live tree must not create unlisted .pyc files.
    sys.dont_write_bytecode = True
    script = Path(__file__).resolve().parents[1]/'engine.py'
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        base = root/'plugins-data/local.software-factory/factory'
        base.mkdir(parents=True, mode=0o700)
        live = base/'site/live'
        engine('install')
        sys.path.insert(0, str(live/'organization/runtime'))
        exercise(root, sys.argv[1])
