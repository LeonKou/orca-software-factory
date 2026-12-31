"""Run against an isolated installation. No host sends or model calls."""
import concurrent.futures
import errno
import json
import os
import sqlite3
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
        budget=dict(max_attempts=3, max_minutes=30, max_changed_lines=30)
        budget.update(kw.pop('budget',{}))
        return enqueue(dict(id=t, project_id='counter', title='Save', goal='Persist valid arguments',
                            type='feature', priority='P1', risk='low', allowed_paths=['cli.py'],
                            verification_profile='python-cli', required_evidence=[c['check'] for c in cases],
                            acceptance_criteria=[condition or t], cases=cases,
                            budget=budget, **kw))

    def defect(arg='broken', severity='P1'):
        return dict(severity=severity, location='cli.py:3', reason=arg+' must exit 1 with an error',
                    case=dict(check='negative', args=[arg], exit=1, stdout=''))

    findings = [defect()]
    calls = []

    def model(args, payload, timeout):
        request = json.loads(payload)
        assert 'private-calendar' not in payload
        calls.append(request['role'])
        code = "import sys\nfrom pathlib import Path\nif sys.argv[1] == 'invalid': sys.exit('error')\nif sys.argv[1] == 'save': Path('out.txt').write_text('ok')"
        context = request['context'].get('input', request['context'])
        blocker = context.get('original_blocker',{})
        if request['role'] == 'builder' and blocker.get('kind') == 'review' and all('case' in f for f in blocker['failures']):
            code = code.replace("== 'invalid'", "in ('invalid', 'broken', 'other')")
        if request['role'] == 'architect':
            code = json.dumps(dict(result='PASS', impact='Only the CLI validation branch changes',
                                   recovery='Revert cli.py and verify persisted output'))
        if request['role'] == 'reviewer':
            code = json.dumps(dict(result='PASS', findings=findings, checks=context.get('verified',{}).get('checks',[])))
        return dict(request, status='OK', thread=request['request'], result=code)

    def review_recovery():
        from adapters import native
        from core import digest, meta, read

        original = read(bridge.BINDING)
        cfg = dict(platform='orca', executor='native', bots=bots, cli='fixture')
        sends = []

        def prepare(t):
            save(bridge.BINDING, original)
            findings[:] = [defect()]
            add(t)
            assert pipeline.run(t)['status'] == 'NEEDS_CHANGES'
            assert pipeline.run(t)['status'] == 'AWAITING_FINAL'
            findings.clear()
            save(bridge.BINDING, cfg)
            return task(t)

        def send(args, payload, timeout):
            key = args[args.index('--subject') + 1]
            folder = native.job(key)
            saved = read(folder/'request.json')
            t = saved['request']['task']
            sends.append(t)
            question = dict(id='q', run_id=saved['run'], delivered_at=time.time())
            verdict = dict(result='PASS', findings=[], checks=saved['request']['context']['verified']['checks'])
            if t == 'DRIFT':
                verdict = dict(result='FAIL', findings=[dict(severity='P1', location='cli.py:1', reason='fault')])
            answer = dict(id='a', run_id=saved['run'], delivered_at=time.time(),
                          from_handle='thread-'+key, body=key+'\n'+encode(verdict))
            with patch.object(bridge, 'find_reply', return_value=(question, answer)):
                assert native.collect(cfg, key)['state'] == 'RECEIVED'
            if t == 'DRIFT':
                reply = read(folder/'reply.json')
                save(folder/'reply.json', dict(reply, result=encode(dict(result='PASS', findings=[]))))
            return dict(ok=True)

        item = prepare('DRIFT')
        with patch.object(bridge, 'run', send):
            for _ in range(2):
                denied(lambda: pipeline.review(item), 'reworkMissingEvidence')
            assert not rows("SELECT * FROM reviews WHERE task='DRIFT' AND attempt=2")
            assert not list((meta('counter')/'releases/DRIFT').rglob('change.patch'))
            assert pipeline.gates('DRIFT')['result'] == 'BLOCKED'

        item = prepare('FIFO')
        with patch.object(bridge, 'run', send):
            with patch.object(native.os, 'mkfifo', side_effect=OSError(errno.ENOSPC, 'site full')):
                try:
                    pipeline.review(item)
                except OSError as error:
                    assert error.errno == errno.ENOSPC
                else:
                    raise AssertionError('expected FIFO creation failure')
            assert len(rework.records(None, item, 'rework.unsent')) == 1
            assert not rework.records(None, item, 'rework.native.request')
            assert pipeline.review(item)['result'] == 'PASS'
            assert task('FIFO')['status'] == 'READY_FOR_HANDOFF'

        item = prepare('REPORT')
        with transaction() as db:
            db.execute("""CREATE TRIGGER stop_report BEFORE INSERT ON artifacts
                WHEN NEW.task='REPORT' AND NEW.kind='reviewer'
                BEGIN SELECT RAISE(ABORT,'storage interrupted'); END""")
        with patch.object(bridge, 'run', send):
            try:
                pipeline.review(item)
            except sqlite3.IntegrityError as error:
                assert 'storage interrupted' in str(error)
            else:
                raise AssertionError('expected artifact transaction rollback')
            instance = rework.final_instance(None, item)
            failed, = rows('SELECT state,thread FROM agent_instances WHERE id=?', instance)
            assert failed['state'] == 'FAILED' and failed['thread']
            with transaction() as db:
                db.execute('DROP TRIGGER stop_report')
                db.execute('UPDATE agent_instances SET thread=? WHERE id=?', ('changed', instance))
            denied(lambda: pipeline.review(item), 'reworkMissingEvidence')
            with transaction() as db:
                db.execute('UPDATE agent_instances SET thread=? WHERE id=?', (failed['thread'], instance))
                db.execute("UPDATE agent_instances SET thread=? WHERE task='DRIFT' AND state='FAILED'", (failed['thread'],))
            denied(lambda: pipeline.review(item), '禁止复用旧上下文')
            with transaction() as db:
                db.execute("UPDATE agent_instances SET thread=NULL WHERE task='DRIFT' AND state='FAILED'")
            assert pipeline.review(item)['result'] == 'PASS'
            assert rows("SELECT instance FROM reviews WHERE task='REPORT' AND attempt=2") == [dict(instance=instance)]
            assert pipeline.gates('REPORT')['result'] == 'PASS'
            assert sends == ['DRIFT', 'FIFO', 'REPORT']

        item = prepare('LEGACY')
        save(bridge.BINDING, original)
        with patch.object(pipeline, 'publish_delivery_file', side_effect=pipeline.DeliveryBlocked('no links')):
            denied(lambda: pipeline.review(item), 'no links')
        held = task('LEGACY')
        denied(lambda: pipeline.review(held), 'reworkReviewNotPlanned')
        # Simulate the pre-upgrade receipt format with its original artifact digest.
        path = live/rows("SELECT result FROM agent_instances WHERE task='LEGACY' AND role='reviewer' ORDER BY ended DESC LIMIT 1")[0]['result']
        receipt = read(path)
        del receipt['source'], receipt['revision']
        relative = save(path, receipt)
        with transaction() as db:
            db.execute('UPDATE artifacts SET digest=? WHERE path=?', (digest(path), relative))
        before = len(calls)
        denied(lambda: pipeline.handoff('LEGACY'), '旧审查缺少源码绑定')
        assert pipeline.review(held)['result'] == 'PASS'
        assert calls[before:] == ['reviewer']
        current = task('LEGACY')
        assert current['status'] == 'READY_FOR_HANDOFF' and pipeline.gates('LEGACY')['result'] == 'PASS'
        assert all(current[k] == held[k] for k in ('attempt', 'head', 'base', 'contract', 'deadline'))
        assert len(rework.records(None, current, 'rework.claim')) == 1
        print('native receipt drift, unsent FIFO, recovered thread and legacy handoff passed')

    def owner_grant(name,deadline):
        key = live/'decision-center/policies/rework-owner.pub'
        private = root/'test-only.key'
        signature = root/'grant.sig'
        subprocess.run(['openssl', 'genrsa', '-out', private, '2048'], check=True, capture_output=True)
        subprocess.run(['openssl', 'rsa', '-in', private, '-pubout', '-out', key], check=True, capture_output=True)
        scope = rework.owner_scope(name, 1, deadline)
        subprocess.run(['openssl', 'dgst', '-sha256', '-sign', private, '-out', signature],
                       input=(encode(scope)+'\n').encode(), check=True)
        return signature

    def controls():
        from intake import handle
        from core import meta
        import meter

        def reply(t):
            request = dict(kind='result',origin='owner',reference=t)
            result = handle(request)['reply']
            assert result == handle(request)['reply']
            return result

        for name in ('SAME','COMMENT','MISSING','EMPTY','PARTIAL'):
            findings[:] = [defect(),defect('other','P0')]
            if name == 'MISSING':
                del findings[1]['case']
            add(name, name+' requires invalid and broken to exit 1 with an error')
            first = pipeline.run(name)
            assert first['status']=='NEEDS_CHANGES'
            original = pipeline.committed_source(first).decode()

            def unchanged(args,payload,timeout):
                answer = model(args,payload,timeout)
                if name in ('SAME','COMMENT'):
                    answer['result'] = original + ('# polish' if name=='COMMENT' else '')
                return answer

            with patch.object(bridge,'run',unchanged):
                if name=='MISSING':
                    denied(lambda:pipeline.run(name),'reworkMissingEvidence')
                else:
                    pipeline.run(name)
            assert not rework.records(None,task(name),'rework.resolved')
            if name in ('EMPTY','PARTIAL'):
                assert task(name)['status']=='AWAITING_FINAL'
                findings.clear()
                def incomplete(args,payload,timeout):
                    answer = model(args,payload,timeout)
                    data = json.loads(answer['result'])
                    data['checks'] = data['checks'][:1] if name=='PARTIAL' else []
                    return dict(answer,result=encode(data))
                with patch.object(bridge,'run',incomplete):
                    assert pipeline.review(task(name))['result']=='FAIL'
            assert reply(name)['payload']['status']=='BLOCKED'
            assert pipeline.gates(name)['result']=='BLOCKED'
            assert not rework.records(None,task(name),'rework.resolved')
            assert not list((meta('counter')/'releases'/name).rglob('change.patch'))
            print(name,task(name)['status'],task(name)['reason'][:120])

        findings.clear()
        add('CURRENT')
        pipeline.run('CURRENT')
        initial = reply('CURRENT')
        findings[:] = [dict(severity='P2',location='cli.py:3',reason='follow up')]
        pipeline.review(task('CURRENT'))
        reviewed = reply('CURRENT')
        assert [len(reviewed['payload'][k]) for k in ('evidence','usage','backlog')]==[4,3,1]
        pipeline.verify(task('CURRENT'))
        verified = reply('CURRENT')
        assert len({receipt['message_id'] for receipt in (initial,reviewed,verified)})==3
        report = pipeline.gates('CURRENT')
        assert report['delivery']==verified['payload']['delivery']['files']
        assert report['evidence']==verified['payload']['delivery']['evidence']
        assert report['review'] in [a['path'] for a in reviewed['payload']['evidence']]
        pipeline.handoff('CURRENT')
        assert verified==reply('CURRENT')
        for prefix in ('result','reply'):
            assert len(rows("SELECT id FROM messages WHERE task='CURRENT' AND id LIKE ?",prefix+'-%'))==3
        print('Same-state review, verify, current proof and three deduplicated receipt pairs passed')

        findings[:] = [defect()]
        add('CAP',stage_calls={'final':0})
        pipeline.run('CAP')
        current = pipeline.run('CAP')
        for _ in range(2):
            denied(lambda:pipeline.review(current),'reworkStageLimit')
        cap = reply('CAP')['payload']
        assert cap['reason']=='reworkStageLimit' and cap['next_step'] and len(cap['usage'])==3
        assert len(rows("SELECT id FROM messages WHERE task='CAP' AND id LIKE 'reply-%'"))==1
        add('STOP',budget={'max_calls':4})
        pipeline.run('STOP')
        current = pipeline.run('STOP')
        with patch.object(bridge,'probe',side_effect=Refused('probe unavailable')):
            for _ in range(2):
                denied(lambda:pipeline.review(current),'probe unavailable')
        stalled = reply('STOP')
        assert stalled['payload']['stalled'] and 'probe unavailable' in stalled['payload']['reason']
        assert '签名' in stalled['payload']['next_step']
        denied(lambda:pipeline.review(current),'reworkStalled')
        assert reply('STOP')==stalled and len(meter.counted(None,current))==3
        control('pause','STOP')
        deadline = int(time.time())+60
        grant = owner_grant('STOP',deadline)
        resumed = rework.authorize('STOP',1,deadline,grant)
        assert resumed['head']==current['head'] and resumed['attempt']==2
        findings.clear()
        assert pipeline.review(resumed)['result']=='PASS'
        assert reply('STOP')['payload']['status']=='READY_FOR_HANDOFF'
        assert len(meter.counted(None,current))==4
        print('Final cap rejection, two unsent failures, idempotent stop and signed final resume passed')

    def limits():
        import stages
        import meter
        findings.clear()
        for limit in (0,1,2,50):
            name = 'LIMIT'+str(limit)
            current = add(name,budget={'max_calls':limit})
            assert stages.locked(None,current)['budget']['max_calls']==min(12,limit)
            if limit<2:
                denied(lambda:pipeline.run(name),'reworkExhausted')
                assert pipeline.gates(name)['result']=='BLOCKED'
            else:
                assert pipeline.run(name)['status']=='READY_FOR_HANDOFF'
            assert len(meter.counted(None,current))==min(2,limit)
            print(name,task(name)['status'],'sent',len(meter.counted(None,current)))
        for invalid in (-1,True,1.5):
            denied(lambda:add('INVALID',budget={'max_calls':invalid}),'invalidCallBudget')

        for name,operation in [('HIGH','local'),('CRITICAL','production')]:
            contract = dict(json.loads(task('LIMIT50')['contract']),id=name,risk='high',
                            operation=operation,acceptance_criteria=[name])
            enqueue(contract)
            denied(lambda:pipeline.run(name),'授权缺失')
            with transaction() as db:
                db.execute("UPDATE decisions SET status='APPROVED',approved_by='Human Owner',expires=?,conditions='' WHERE task=?",
                           (time.time()+600,name))
            control('resume',name)
            assert pipeline.run(name)['status']=='READY_FOR_HANDOFF'
            plan=stages.locked(None,task(name))
            assert plan['risk']==('L3' if name=='HIGH' else 'L4')
            assert [r['stage'] for r in meter.counted(None,task(name))]==['build','architecture','review']
            proof=live/pipeline.gates(name)['architecture']
            saved=proof.read_bytes()
            proof.unlink()
            assert pipeline.gates(name)['result']=='BLOCKED'
            denied(lambda:pipeline.handoff(name),'实例工件')
            proof.write_bytes(saved)
            assert pipeline.gates(name)['result']=='PASS'
            print(name,'bound architect receipt, missing proof blocked and recovery passed')

    with patch.object(bridge, 'probe'), patch.object(bridge, 'run', model):
        if sys.argv[1:] == ['limits']:
            limits()
            return
        if sys.argv[1:] == ['controls']:
            controls()
            return
        if sys.argv[1:] == ['review-recovery']:
            with patch.dict(os.environ, FACTORY_ORCA_RUN='run_isolated'):
                review_recovery()
            return
        add('MAIN')
        assert pipeline.run('MAIN')['status'] == 'NEEDS_CHANGES'
        before = rework.window(None, task('MAIN'))
        assert before['deadline'] == task('MAIN')['deadline'] > before['first'] + 600
        add('CHILD', ' Main ')
        denied(lambda: claim('CHILD'), 'reworkUseMainTask')
        add('SPLIT', delivery_task='MAIN')
        denied(lambda: claim('SPLIT'), 'reworkUseMainTask')
        denied(lambda: pipeline.review(task('MAIN')), 'reworkReviewNotPlanned')
        denied(lambda: rework.advisory('counter'), 'reworkTaskRequired')
        with patch('time.time', return_value=before['first']+650):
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
        assert not rework.records(None, task('MAIN'), 'rework.resolved')
        assert len(rework.records(None, task('MAIN'), 'rework.tested')) == 1
        denied(lambda: control('resume', 'MAIN'), 'reworkOwnerRequired')
        print('12 reports, one claim, separate risk, final delivery blocked')
        add('REPAIR')
        findings[:] = [defect(), defect('other','P0')]
        assert pipeline.run('REPAIR')['status'] == 'NEEDS_CHANGES'
        assert pipeline.run('REPAIR')['status'] == 'AWAITING_FINAL'
        findings.clear()
        assert pipeline.review(task('REPAIR'))['result'] == 'PASS'
        assert task('REPAIR')['status'] == 'READY_FOR_HANDOFF'
        assert len(pipeline.gates('REPAIR')['regressions']) == 2
        assert len(rework.records(None,task('REPAIR'),'rework.resolved')) == 1
        original_test = live/pipeline.gates('REPAIR')['evidence']
        saved_test = original_test.read_bytes()
        checks = json.loads(saved_test)['regressions']
        assert [(c['before']['exit_code'],c['replay']['actions'][0]['exit_code']) for c in checks]==[(0,1),(0,1)]
        assert pipeline.verify(task('REPAIR'))['result']=='PASS'
        original_test.write_text('{}')
        assert pipeline.gates('REPAIR')['result']=='BLOCKED'
        denied(lambda:pipeline.handoff('REPAIR'),'reworkMissingEvidence')
        original_test.write_bytes(saved_test)
        assert pipeline.gates('REPAIR')['result']=='PASS'
        print('P1 and P0 reproduced at exit 0, repaired at exit 1, missing original test blocked after recheck')
        denied(lambda: pipeline.review(task('REPAIR')),'reworkResolved')
        add('DUPLICATE', ' repair ')
        denied(lambda: claim('DUPLICATE'), 'reworkUseMainTask')
        findings.append(defect())
        add('RETRY')
        assert pipeline.run('RETRY')['status'] == 'NEEDS_CHANGES'
        assert pipeline.run('RETRY')['status'] == 'AWAITING_FINAL'
        findings.clear()
        with patch.object(pipeline, 'publish_delivery_file', side_effect=pipeline.DeliveryBlocked('link failed')):
            denied(lambda: pipeline.review(task('RETRY')), 'link failed')
        assert task('RETRY')['status'] == 'HANDOFF_BLOCKED'
        from intake import handle
        held = handle(dict(kind='result',origin='owner',reference='RETRY'))['reply']
        assert held['payload']['reason']=='link failed' and 'handoff' in held['payload']['next_step']
        before_retry = list(calls)
        subprocess.check_output([live/'ai-org', 'handoff', 'RETRY'])
        assert task('RETRY')['status'] == 'READY_FOR_HANDOFF' and task('RETRY')['attempt'] == 2
        assert calls == before_retry and len(rework.records(None, task('RETRY'), 'rework.claim')) == 1
        assert handle(dict(kind='result',origin='owner',reference='RETRY'))['reply']['message_id'] != held['message_id']
        route=dict(origin='assistant',reference='delegated-fix')
        contract=dict(json.loads(task('MAIN')['contract']),id='FRESH',type='bug',
                      goal='Correct a single output line',acceptance_criteria=['FRESH'])
        request=dict(kind='mixed',development=contract,local='private-calendar',**route)
        assert handle(request)==handle(request)
        before_calls=len(calls)
        assert handle(dict(kind='progress',task='FRESH'))['dispatches']==0
        assert len(calls)==before_calls
        assert pipeline.run('FRESH')['status'] == 'READY_FOR_HANDOFF'
        reply=handle(dict(kind='result',**route))
        assert reply==handle(dict(kind='result',**route))
        assert reply['reply']['to']=='assistant' and reply['reply']['from']=='commander'
        assert len(reply['reply']['payload']['usage'])==2 and len(reply['reply']['payload']['evidence'])==3
        for prefix in ('accept','result','reply'):
            assert len(rows("SELECT id FROM messages WHERE task='FRESH' AND id LIKE ?",prefix+'-%'))==1
        assert len(calls)==before_calls+2
        outcome=handle(dict(kind='result',origin='owner',reference='MAIN'))['reply']
        assert outcome['to']=='owner' and outcome['payload']['status']=='BLOCKED'
        print('delegation, owner reply, internal receipts, replay and zero-call progress passed')
        import meter
        from stages import describe
        counts = len(calls)
        assert pipeline.run('FRESH')['status']=='READY_FOR_HANDOFF' and len(calls)==counts
        with transaction() as db:
            snapshot=describe(db,'FRESH')
            assert snapshot['stage']=='accept' and len(snapshot['usage'])==2
            assert all(r['state']=='DONE' and r['cost_usd_micros'] is None for r in snapshot['usage'])
            assert meter.repair_end(db,dict(task('FRESH',db)),time.time())==task('FRESH',db)['deadline']
            assert [meter.threshold(n,100) for n in (69,70,85,100)]==['open','warn','finish','stop']
            for _ in range(2):
                meter.progress(db,task('FRESH',db),'FAIL','verify')
            assert meter.stalled(db,task('FRESH',db))
        denied(lambda: pipeline.verify(task('FRESH')), 'reworkStalled')
        add('ZERO',stage_calls={'build':0})
        denied(lambda: claim('ZERO'), 'reworkStageLimit')
        assert task('ZERO')['attempt']==0
        print('650s repair, threshold enforcement, reuse, zero cap and repeated no-progress stop passed')
        print('initial development, repair, targeted tests and planned final review passed')
        findings.append(defect())
        add('EXPIRED',budget={'rework_seconds': 90})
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
        signature = owner_grant('RACE',deadline)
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
