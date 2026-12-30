import json
import re
import time
from core import (ROOT, audit, clean, digest, encode, meta, one, project, read,
                  require, rows, save, task, transaction, uid)
from gates.driver import verify_code
from scheduler.queueing import validate
from decisions import authorized, request
from orchestrator.pipeline import source


def learn(t,problem,remedy,reference):
    item=task(t)
    p=item['project']
    require(problem.strip() and remedy.strip() and reference,'经验需要问题、解决与证据')
    require(rows('SELECT id FROM task_events WHERE task=? AND id=?',t,reference),'证据必须是当前任务事件编号')
    fingerprint=digest(problem.strip().casefold())
    with transaction() as db:
        prior=rows('SELECT * FROM knowledge_entries WHERE project=? AND fingerprint=?',p,fingerprint,db=db)
        entry=prior[0] if prior else {}
        old=json.loads(entry.get('details','{}'))
        if reference in old.get('evidence',[]):
            return old
        kid=entry.get('id',uid('K'))
        hits=entry.get('hits',0)+1
        state='CONFLICTED' if old and old['correct_approach']!=remedy else entry.get('status','CANDIDATE')
        now=time.time()
        data=clean(dict(id=kid,title=problem[:65],scope=p,category='regression',context=t,problem=problem,root_cause=problem,
            correct_approach=remedy,avoid='只检查命令返回',enforcement='独立回归' if hits==1 else '检查自动化规则覆盖',
            evidence=old.get('evidence',[])+[reference],confidence='待复核',source=t,created_at=old.get('created_at',now),last_validated=None,status=state,hits=hits))
        db.execute('INSERT INTO knowledge_entries VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET details=excluded.details,hits=excluded.hits,status=excluded.status,at=excluded.at',(kid,p,'regression',fingerprint,encode(data),hits,state,now))
        save(meta(p)/'knowledge'/(kid+'.json'),data)
        audit(db,'learning','LESSON_CREATED',p,t,dict(id=kid,hits=hits,reference=reference))
        if hits==3:
            propose(db,'重复问题达到三次，评估自动化检查','按项目授权查看关联经验 '+kid)
    index(p)
    return data


def index(p):
    project(p)
    entries=rows('SELECT id,status,hits,at FROM knowledge_entries WHERE project=? ORDER BY at DESC',p)
    lines=['# 项目经验']
    for entry in entries:
        age='需复核' if time.time()-entry['at']>90*86400 else entry['status']
        lines.append(f"- [{entry['id']}]({entry['id']}.json) · {age} · {entry['hits']} 次")
    save(meta(p)/'knowledge/INDEX.md','\n'.join(lines))
    return entries


def propose(db,problem,evidence):
    pid='P-'+digest([problem,evidence])[:16]
    proposal=dict(id=pid,problem=problem,evidence=evidence,
        benchmark_plan='在同一任务的失败与通过版本上重放已冻结的验收合同',
        approval_requirement='独立评审和主人批准后方可改变正式规则',rollback_plan='恢复已批准的快照')
    db.execute("INSERT OR IGNORE INTO evolution_proposals VALUES(?,?,'PROPOSED',?)",(pid,encode(proposal),time.time()))
    save(ROOT/'evolution/proposals'/(pid+'.json'),proposal)
    return proposal


def evolve():
    failures=rows("SELECT id,task,project,attempt,revision FROM evidence WHERE result='FAIL' ORDER BY at DESC LIMIT 50")
    require(failures,'缺少失败数据')
    with transaction() as db:
        return propose(db,'复核已记录的验收失败',failures)


def experiment(pid):
    proposal=json.loads(one('SELECT body FROM evolution_proposals WHERE id=?',pid)['body'])
    evidence=proposal['evidence']
    require(isinstance(evidence,list),'需要含任务验收记录的提案')
    ids=[ref['id'] for ref in evidence if isinstance(ref,dict) and ref.get('id')]
    pair=rows("""SELECT a.task,a.attempt AS failed,b.attempt AS passed,
                     a.details AS original,b.details AS fixed FROM evidence a JOIN evidence b
                     ON b.task=a.task AND b.project=a.project AND b.attempt>a.attempt
                     WHERE a.id IN (SELECT value FROM json_each(?)) AND a.profile='python-cli' AND a.result='FAIL' AND b.result='PASS'
                     ORDER BY b.at DESC LIMIT 1""",encode(ids))
    require(pair,'缺少同一 CLI 任务先失败后通过的验收记录')
    row=pair[0]
    item=task(row['task'])
    contract=validate(json.loads(item['contract']))
    eid=uid('EXP')
    records=[]
    for key,detail in [('failed','original'),('passed','fixed')]:
        prior=json.loads(row[detail])
        path=source(dict(item,attempt=row[key]))
        require(digest(path)==prior['source'] and digest(contract)==prior['contract'],'历史版本或合同已变化')
        start=time.monotonic()
        result=verify_code(path,contract)
        records.append(dict(task=item['id'],attempt=row[key],expected=prior['result'],observed=result['result'],
                            seconds=time.monotonic()-start,correct=result['result']==prior['result'],
                            assertions=result['assertions'],source=prior['source'],error=result.get('error')))
    report=dict(id=eid,proposal=pid,records=records,sample_size=len(records),
                reproduced=all(x['correct'] for x in records))
    with transaction() as db:
        db.execute('INSERT INTO experiments VALUES(?,?,?,?)',(eid,pid,encode(report),time.time()))
        db.execute("UPDATE evolution_proposals SET status='AWAITING_REVIEW' WHERE id=?",(pid,))
        audit(db,'evolution','experiment',details=report)
        save(ROOT/'evolution/experiments'/eid/'result.json',report)
    return report


def version_change(version,rollback=False):
    require(re.fullmatch(r'\d+\.\d+\.\d+',version),'版本号无效')
    manifest=ROOT/'evolution/versions'/(version+'.json')
    require(manifest.is_file(),'缺少已评审版本清单')
    target=read(manifest)
    require(target['version']==version and target['review']=='PASS' and target['experiment'],'缺少独立评审或实验')
    require(isinstance(target['report_title'],str) and 1<=len(target['report_title'])<=80,'报表标题无效')
    require(rows('SELECT id FROM experiments WHERE id=?',target['experiment']),'实验不存在')
    with transaction() as db:
        current=one('SELECT version FROM organizations',db=db)['version']
        require(current!=version,'当前已是该版本')
        summary=digest([current,target,rollback])
        if not authorized(db,None,None,'upgrade',version,summary):
            return dict(status='BLOCKED',decision=request(db,None,None,'upgrade',version,summary,'组织版本切换，仅报告模板，保护规则须独立变更'))
        require(not rows('SELECT 1 FROM task_locks',db=db),'存在活动任务')
        save(ROOT/'evolution/rollback'/(uid('snapshot')+'.json'),dict(version=current,target=version,at=time.time()))
        db.execute('CREATE TABLE IF NOT EXISTS report_versions(version TEXT PRIMARY KEY, body TEXT)')
        db.execute('INSERT OR IGNORE INTO report_versions VALUES(?,?)',(version,encode(clean(target))))
        require(one('SELECT body FROM report_versions WHERE version=?',version,db=db)['body']==encode(target),'版本不可覆盖')
        db.execute('UPDATE organizations SET version=?',(version,))
        audit(db,'evolution','rollback' if rollback else 'upgrade',details=[current,version])
    return dict(version=version,scope='版本化报告模板，配置和代码需人工核验')
