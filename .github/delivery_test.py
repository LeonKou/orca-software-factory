"""Portable pull-request smoke test. No provider, hosting credentials or active site."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile


repo = Path(__file__).resolve().parents[1]


def exercise(directory):
    base = directory/'plugins-data/local.software-factory/factory'
    base.mkdir(parents=True,mode=0o700)
    live = base/'site/live'

    def engine(action, **params):
        raw = subprocess.check_output([sys.executable,'-IB',repo/'engine.py',base],text=True,
                                      input=json.dumps(dict(action=action,**params)))
        return json.loads(raw.splitlines()[-1])['result']

    assert engine('install')['changed']==12
    assert engine('install')['changed']==0
    assert len(engine('capability-report')['roles'])==12
    sys.path.insert(0,str(live/'organization/runtime'))
    from core import Refused, register, rows, task, transaction
    import meter
    import stages
    from scheduler.queueing import enqueue, claim
    register('example')
    cases=[dict(check=name,args=[name],exit=int(name=='negative'),stdout='')
           for name in ('positive','negative','regression','persist')]
    cases[-1].update(file='test.txt',content='ok')
    contract=dict(id='ONE',project_id='example',title='Save',goal='Save values',risk='low',
                  type='feature',priority='P1',verification_profile='python-cli',allowed_paths=['cli.py'],
                  acceptance_criteria=['Save or fail'],required_evidence=[case['check'] for case in cases],
                  cases=cases,budget=dict(max_minutes=30,max_attempts=2,max_changed_lines=60))
    assert engine('enqueue',contract=contract)['status']=='READY'
    plan=engine('stage',task='ONE')['plan']
    assert plan['delivery']=='ONE' and plan['risk']=='L1'
    assert stages.plan(dict(contract,operation='production'),'base','id')['risk']=='L4'
    assert enqueue(dict(contract,id='TWO',acceptance_criteria=['  SAVE or FAIL ']))['status']=='READY'
    try:
        claim('TWO')
    except Refused as error:
        assert 'reworkUseMainTask' in str(error)
    else:
        raise AssertionError('renumbered delivery consumed another lease')
    assert task('TWO')['attempt']==0
    assert not rows('SELECT 1 FROM agent_instances')
    from orchestrator.pipeline import gates
    assert gates('ONE')['result']=='BLOCKED'
    inputs=stages.condition_inputs(contract,'src','driver')
    assert not stages.invalidated(inputs,inputs)
    assert set(stages.invalidated(inputs,stages.condition_inputs(contract,'changed','driver')))==set(inputs)
    with transaction() as db:
        item=task('ONE',db)
        assert meter.repair_end(db,dict(item,deadline=2000),100)==700
        meter.progress(db,item,'FAIL','review')
        meter.progress(db,item,'FAIL','review')
        assert meter.stalled(db,item)
    assert [meter.threshold(n,100) for n in (69,70,85,100)]==['open','warn','finish','stop']
    print('Verified package, role coverage, frozen plans, deduplication, fallback and stop conditions')


if __name__=='__main__':
    with tempfile.TemporaryDirectory() as folder:
        exercise(Path(folder))
