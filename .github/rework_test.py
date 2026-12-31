"""Run against an isolated installation. No host sends or model calls."""
import concurrent.futures
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch


repo = Path(__file__).resolve().parents[1]


def exercise(root):
    live = root / 'site/live'
    subprocess.run([sys.executable, '-IB', repo/'runtime/deploy', 'init', live.parent], check=True)
    staged = live.parent/'target-bots'/'commander'/'skills'/'user-custom'
    staged.mkdir(parents=True)
    custom_skill = staged/'SKILL.md'
    custom_skill.write_text('owner skill retained\n')
    output = subprocess.check_output([sys.executable, '-IB', repo/'runtime/deploy', 'stage-skills',
                                      live.parent], text=True)
    result = json.loads(output)
    assert result['roles'] == 12 and len(result['changed']) == 12
    roles = json.loads((live/'organization/config/role-skills.json').read_text())
    launcher = (live/'scripts/role_entry.py').read_bytes()
    for role in roles:
        folder = live.parent/'target-bots'/role/'skills'/roles[role]['skill']
        assert (folder/'role_entry.py').read_bytes() == launcher
        assert (folder/'factory-root').read_text() == str(live)+'\n'
    assert custom_skill.read_text() == 'owner skill retained\n'
    repeated = subprocess.check_output([sys.executable, '-IB', repo/'runtime/deploy', 'stage-skills',
                                        live.parent], text=True)
    assert json.loads(repeated)['changed'] == []
    assert custom_skill.read_text() == 'owner skill retained\n'
    sys.path.insert(0, str(live/'organization/runtime'))
    from adapters import bridge
    import bounded
    from core import Refused, config, encode, register, rows, save, task, transaction
    from operations import control
    from orchestrator import pipeline
    import rework
    from scheduler.queueing import claim, enqueue

    def denied(f, reason):
        try:
            f()
        except Refused as error:
            assert reason in str(error), str(error)
        else:
            raise AssertionError(reason)

    register('counter')
    bots = {role: dict(id=role) for role in config('agents.json')}
    save(bridge.BINDING, dict(platform='ade', cli='fixture', bots=bots))
    cases = [dict(check='positive', args=['valid'], exit=0, stdout=''),
             dict(check='negative', args=['invalid'], exit=1, stdout=''),
             dict(check='persist', args=['save'], exit=0, stdout='', file='out.txt', content='ok'),
             dict(check='regression', args=['again'], exit=0, stdout='')]

    def add(t, condition=None, **kw):
        return enqueue(dict(id=t, project_id='counter', title='Save', goal='Persist valid arguments',
                            type='feature', priority='P1', risk='low', allowed_paths=['cli.py'],
                            verification_profile='python-cli', required_evidence=[c['check'] for c in cases],
                            acceptance_criteria=[condition or t], cases=cases,
                            budget=dict(max_attempts=3, max_minutes=30, max_changed_lines=30), **kw))

    findings = [dict(severity='P1', location='cli.py:1', reason='original')]
    calls = []

    def model(args, payload, timeout):
        request = json.loads(payload)
        calls.append(request['role'])
        code = "import sys\nfrom pathlib import Path\nif sys.argv[1] == 'invalid': sys.exit('error')\nif sys.argv[1] == 'save': Path('out.txt').write_text('ok')"
        if request['role'] == 'reviewer':
            code = json.dumps(dict(result='PASS', findings=findings))
        return dict(request, status='OK', thread=request['request'], result=code)

    with patch.object(bridge, 'probe'), patch.object(bridge, 'run', model):
        add('MAIN')
        assert pipeline.run('MAIN')['status'] == 'NEEDS_CHANGES'
        before = rework.window(None, task('MAIN'))
        assert before['deadline'] == before['first'] + 600
        add('CHILD', ' Main ')
        denied(lambda: claim('CHILD'), 'reworkUseMainTask')
        add('SPLIT', delivery_task='MAIN')
        denied(lambda: claim('SPLIT'), 'reworkUseMainTask')
        denied(lambda: pipeline.review(task('MAIN')), 'reworkReviewNotPlanned')
        denied(lambda: rework.advisory('counter'), 'reworkTaskRequired')
        assert pipeline.run('MAIN')['status'] == 'AWAITING_FINAL'
        assert calls == ['builder', 'reviewer', 'builder']
        for i in range(11):
            denied(lambda: claim('MAIN', 'worker-' + str(i)), '任务不可领取')
        assert rework.window(None, task('MAIN'))['used'] == 1
        assert rework.window(None, task('MAIN'))['first'] == before['first']
        findings[0]['reason'] = 'new risk'
        assert pipeline.review(task('MAIN'))['result'] == 'FAIL'
        assert task('MAIN')['status'] == 'BLOCKED'
        assert pipeline.gates('MAIN')['result'] == 'BLOCKED'
        assert len(rework.records(None, task('MAIN'), 'rework.finding')) == 1
        assert len(rework.records(None, task('MAIN'), 'rework.resolved')) == 1
        denied(lambda: control('resume', 'MAIN'), 'reworkOwnerRequired')
        print('12 reports, one claim, separate risk, final delivery blocked')
        add('REPAIR')
        assert pipeline.run('REPAIR')['status'] == 'NEEDS_CHANGES'
        assert pipeline.run('REPAIR')['status'] == 'AWAITING_FINAL'
        findings.clear()
        assert pipeline.review(task('REPAIR'))['result'] == 'PASS'
        assert task('REPAIR')['status'] == 'READY_FOR_HANDOFF'
        add('DUPLICATE', ' repair ')
        denied(lambda: claim('DUPLICATE'), 'reworkUseMainTask')
        findings.append(dict(severity='P1', location='cli.py:1', reason='original'))
        add('RETRY')
        assert pipeline.run('RETRY')['status'] == 'NEEDS_CHANGES'
        assert pipeline.run('RETRY')['status'] == 'AWAITING_FINAL'
        findings.clear()
        with patch.object(pipeline, 'publish_delivery_file', side_effect=pipeline.DeliveryBlocked('link failed')):
            denied(lambda: pipeline.review(task('RETRY')), 'link failed')
        assert task('RETRY')['status'] == 'HANDOFF_BLOCKED'
        before_retry = list(calls)
        subprocess.check_output([live/'ai-org', 'handoff', 'RETRY'])
        assert task('RETRY')['status'] == 'READY_FOR_HANDOFF' and task('RETRY')['attempt'] == 2
        assert calls == before_retry and len(rework.records(None, task('RETRY'), 'rework.claim')) == 1
        add('FRESH')
        assert pipeline.run('FRESH')['status'] == 'READY_FOR_HANDOFF'
        print('initial development, repair, targeted tests and planned final review passed')
        findings.append(dict(severity='P1', location='cli.py:1', reason='original'))
        add('EXPIRED')
        assert pipeline.run('EXPIRED')['status'] == 'NEEDS_CHANGES'
        end = rework.window(None, task('EXPIRED'))['deadline']
        with patch('time.time', return_value=end):
            denied(lambda: claim('EXPIRED'), 'reworkExpired')
        assert task('EXPIRED')['status'] == 'BLOCKED'
        add('RACE')
        assert pipeline.run('RACE')['status'] == 'NEEDS_CHANGES'
        control('pause', 'RACE')
        denied(lambda: claim('RACE'), '任务不可领取')
        denied(lambda: control('resume', 'RACE'), 'reworkOwnerRequired')
        deadline = int(time.time()) + 60
        key = live/'decision-center/policies/rework-owner.pub'
        private = root/'test-only.key'
        signature = root/'grant.sig'
        subprocess.run(['openssl', 'genrsa', '-out', private, '2048'], check=True, capture_output=True)
        subprocess.run(['openssl', 'rsa', '-in', private, '-pubout', '-out', key], check=True, capture_output=True)
        scope = rework.owner_scope('RACE', 1, deadline)
        subprocess.run(['openssl', 'dgst', '-sha256', '-sign', private, '-out', signature],
                       input=(encode(scope)+'\n').encode(), check=True)
        denied(lambda: rework.authorize('RACE', 2, deadline, signature), 'reworkSignature')
        rework.authorize('RACE', 1, deadline, signature)
        denied(lambda: rework.authorize('RACE', 1, deadline, signature), 'reworkInactive')
        print('pause, absolute expiry, signed owner resume, forgery and replay checked')

        def compete(i):
            try:
                return claim('RACE', 'worker-' + str(i))
            except Refused:
                return None

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            winner, = [result for result in pool.map(compete, range(8)) if result]
        assert winner['rework']['deadline'] == deadline
        assert len(rows("SELECT * FROM task_attempts WHERE task='RACE'")) == 2
        restarted = subprocess.run([live/'ai-org', 'dispatch', 'RACE'], capture_output=True, timeout=10)
        assert restarted.returncode == 2 and task('RACE')['attempt'] == 2
        marker = root/'late'
        script = 'import time,pathlib,sys; time.sleep(1);pathlib.Path(sys.argv[1]).touch()'
        parent = 'import subprocess,sys,time;subprocess.Popen(sys.argv[1:]);time.sleep(3)'
        with bounded.repair(winner, winner['nonce']):
            denied(lambda: bounded.run([sys.executable, '-c', parent, sys.executable, '-c', script, str(marker)],
                                       timeout=.4), 'reworkExpired')
        time.sleep(1)
        assert not marker.exists()
        control('pause', 'RACE')
        denied(lambda: pipeline.execution_guard(winner), '任务授权范围已改变')
        print('8 contenders, fresh process replay, group cancellation, late result fenced')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as folder:
        exercise(Path(folder))
