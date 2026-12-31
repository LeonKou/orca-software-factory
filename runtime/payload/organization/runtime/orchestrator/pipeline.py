import errno
import json
import os
import platform
import shutil
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from core import (ROOT, ORG, Refused, artifact, audit, clean, config, context, digest, encode, file_text,
                  git, git_command, inside, managed_state, meta, one, project, read, require, rows, save, task, transaction, uid)
from scheduler.queueing import (accepted_evidence, approved, check_dependencies, claim, execution_guard,
                                fail, heartbeat, lease, message, transition, validate)
from adapters.codex import invoke, structured
from decisions import supersede_handoff
from gates.driver import identity, verify_code

from gates import regression, web
import bounded
import intake
import meter
import rework
import stages

LOADED_DRIVER = identity()
LOADED_WEB = web.identity()
RECHECK = ('READY_FOR_HANDOFF','MERGE_BLOCKED')


def location(item):
    return meta(item['project'])/'workspaces'/f"{item['id']}-{item['attempt']}"


def branch(item):
    return f"ai/{item['id']}-{item['attempt']}"


def source(item):
    return inside(location(item),json.loads(item['contract'])['allowed_paths'][0])


def committed_source(item):
    name=json.loads(item['contract'])['allowed_paths'][0]
    cmd,env=git_command(location(item),'cat-file','blob',item['head']+':'+name)
    result=bounded.run(cmd,env=env,capture_output=True,timeout=30)
    require(result.returncode==0 and len(result.stdout)<=70000,'候选源码无效')
    return result.stdout


def scope(item,merged=None):
    workspace = location(item)
    c = validate(json.loads(item['contract']))
    repo = project(item['project'])['root']
    require(workspace.resolve()==workspace and git(workspace,'rev-parse','--show-toplevel')==str(workspace),'工作区不符')
    require(git(workspace,'rev-parse','--path-format=absolute','--git-common-dir')==
            git(repo,'rev-parse','--path-format=absolute','--git-common-dir'),'工作区仓库不符')
    require(git(workspace,'branch','--show-current')==branch(item),'分支不符')
    require(git(workspace,'rev-parse','HEAD')==item['head'] and git(workspace,'show','-s','--format=%P','HEAD')==item['base'],'版本不符')
    head=git(repo,'rev-parse','HEAD')
    if not merged and head!=item['base'] and item['status'] in RECHECK:
        state=managed_state(item)
        observed=state.get('merged') or state.get('recovery',{}).get('merge',{})
        require(state.get('candidate')==item['head'] and observed.get('commit')==head and
                git(repo,'symbolic-ref','HEAD')=='refs/heads/'+state['default'] and
                git(repo,'show','-s','--format=%P',head).split()==observed['parents'] and
                git(repo,'rev-parse',head+'^{tree}')==observed['tree']==git(workspace,'rev-parse','HEAD^{tree}'),'mergeMissing')
        merged=head
    require(head==(merged or item['base']) and not git(repo,'--no-optional-locks','status','--porcelain'),'项目基线变化')
    require(not git(workspace,'--no-optional-locks','status','--porcelain','--ignored'),'工作区包含未验证修改')
    require(git(workspace,'diff','--name-only',item['base'],item['head']).splitlines()==c['allowed_paths'],'变更越界或为空')
    added,removed,_ = git(workspace,'diff','--numstat',item['base'],item['head']).split(chr(9))
    require(int(added)+int(removed)<=c['budget']['max_changed_lines'] and int(removed)<=250,'BUDGET_EXCEEDED 行数或删除量')
    path = source(item)
    require(path.is_file() and path.stat().st_size<=70000,'变更文件无效')
    require(path.read_bytes()==committed_source(item),'工作区与提交源码不符')
    return path


def candidate_text(receipt):
    code = receipt['result'].strip()
    if code.startswith(chr(96)*3):
        require(chr(10) in code,'无效源码')
        code=code.split(chr(10),1)[1].rsplit(chr(96)*3,1)[0]
    return code.rstrip()+chr(10)


def build(item):
    t,p = item['id'],item['project']
    c = json.loads(item['contract'])
    repo = project(p)['root']
    workspace = location(item)
    require(workspace.resolve()==workspace and not workspace.exists(),'工作区已存在')
    git(repo,'worktree','add','-q','-b',branch(item),str(workspace),item['base'])
    target = source(item)

    packet = dict(project_baseline=context(p)['baseline'],base_revision=item['base'],contract=c,
                  base=target.read_text() if target.exists() else '')
    if item['attempt']>1:
        packet['original_blocker']=item['rework']['proof']
        packet['targeted_checks']=['原反例','正常对照','冻结合同内受影响路径']
        previous = dict(item,attempt=item['attempt']-1)
        packet['base']=committed_source(previous).decode()
    language='离线自包含 HTML（内联 CSS 和 JavaScript，禁外部资源）' if c['verification_profile']==web.PROFILE else 'Python 3.9 标准库'
    result = invoke('builder',p,'交付完整 '+language+' 单文件源码，直接输出源码，勿使用 Markdown 或说明。遵守合同与预算，清晰可读，避免行尾空白。',packet,t,user_goal=packet['contract']['goal'])
    code = candidate_text(result)
    with transaction() as db:
        lease(db,t,item['nonce'])
        save(target,code)
        git(workspace,'add','--',c['allowed_paths'][0])
        git(workspace,'commit','-qm',t+' local candidate')
        lease(db,t,item['nonce'])
        head=git(workspace,'rev-parse','HEAD')
        db.execute('UPDATE tasks SET head=? WHERE id=?',(head,t))
        audit(db,'builder','candidate',p,t,dict(instance=result['instance'],revision=head))
        current=transition(db,t,'CODE_REVIEW','builder','候选代码提交独立审查')
        plan=stages.locked(db,current)
    if plan and 'architecture' in plan['stages']:
        scope(current)
        packet=dict(contract=c,base_revision=current['base'],revision=head,source=committed_source(current).decode(),
                    diff=git(workspace,'diff','--no-ext-diff','--no-textconv',current['base'],head))
        answer=invoke('architect',p,'评估候选对契约、兼容、故障恢复的影响。仅输出 JSON '
                      '{"result":"PASS 或 FAIL","impact":"具体影响","recovery":"恢复与验证措施"}。',
                      packet,t,user_goal=c['goal'])
        assessment=structured(answer)
        with transaction() as db:
            current=lease(db,t,item['nonce'])
            message(db,current,'REVIEW_RESULT','architect','commander',dict(instance=answer['instance'],
                    revision=head,assessment=assessment))
            architecture_evidence(db,current,plan)
            if current['attempt']==1:
                message(db,current,'REVIEW_REQUEST','commander','reviewer',dict(revision=head,architecture=answer['instance']))
    return task(t)


def architecture_evidence(db,item,plan):
    row=one("""SELECT i.id,i.thread,i.result,m.body FROM agent_instances i JOIN messages m ON
        m.task=i.task AND m.project=i.project AND json_extract(m.body,'$.payload.instance')=i.id
        WHERE i.project=? AND i.task=? AND i.role='architect' AND i.state='DONE'
        AND json_extract(m.body,'$.from')='architect' AND json_extract(m.body,'$.to')='commander'
        AND json_extract(m.body,'$.payload.revision')=? AND m.version IN
        (SELECT version FROM task_events WHERE task=i.task AND attempt=? AND status='CODE_REVIEW')""",
        item['project'],item['id'],item['head'],item['attempt'],db=db)
    receipt=read_receipt(db,item,row['id'],'architect',row['result'],row['thread'],plan)
    assessment=structured(receipt)
    require(isinstance(assessment,dict) and receipt['source']==digest(committed_source(item)) and receipt['revision']==item['head'] and
            assessment==json.loads(row['body'])['payload']['assessment'] and
            assessment.get('result')=='PASS' and all(isinstance(assessment.get(k),str) and assessment[k].strip()
            for k in ('impact','recovery')),'architectureEvidenceRequired')
    return row['result']


def review(item, *, nonce=None):
    if item['status']=='HANDOFF_BLOCKED':
        # Only a previously accepted, unbound legacy review can be replaced here.
        with transaction() as db:
            current=execution_guard(item,db)
            require(current['head']==item['head'],'版本过期')
            item=transition(db,current['id'],rework.FINAL,'reviewer','升级后复审缺少源码绑定的旧报告')
    try:
        return review_candidate(item,nonce)
    except Exception as exc:
        if item['status']==rework.FINAL:
            reconcile_final_failure(item,exc)
        raise


def reconcile_final_failure(item,exc):
    with transaction() as db:
        current=task(item['id'],db)
        if current['status']!=rework.FINAL or current['version']!=item['version']:
            return
        reason=str(exc)[:360] or type(exc).__name__
        if meter.stalled(db,current):
            if reason=='reworkStalled' and current['reason'].startswith('reworkStalled'):
                reason=current['reason']
            elif reason!='reworkStalled':
                reason='reworkStalled '+reason
            action='核对连续失败原因，暂停后凭主人签名恢复原候选终审'
        elif reason in ('reworkStageLimit','reworkExhausted'):
            action='冻结额度已用尽，请主人核对计划与调用账本，重新规划'
        elif rework.final_instance(db,current):
            action='核对原终审实例与收件证明，使用 review 对账，禁止重发'
        else:
            action='检查站点、授权及额度，恢复后用 review 重试原候选终审'
        intake.interrupted(db,current,'reviewer',reason,action)


def review_candidate(item,nonce):
    if item['status']=='CODE_REVIEW':
        require(item['attempt']==1 and nonce,'reworkReviewNotPlanned')
        lease(None,item['id'],nonce)
    else:
        require(item['status'] in (*RECHECK,rework.FINAL),'reworkReviewNotPlanned')
    execution_guard(item)
    scope(item)
    t,p=item['id'],item['project']
    packet=dict(project_baseline=context(p)['baseline'],contract=json.loads(item['contract']),
                base_revision=item['base'],revision=item['head'],source=committed_source(item).decode(),
                diff=git(location(item),'diff','--no-ext-diff','--no-textconv',item['base'],item['head']),principles=(ROOT/'brain/principles/CORE.md').read_text())
    target=regression.targets(None,item)
    driver=web.identity() if packet['contract']['verification_profile']==web.PROFILE else identity()
    if item['status']==rework.FINAL and item['attempt']>1:
        packet['review_scope']='仅定向复验原阻断和受影响路径。新建议入待办，重大风险单列阻断。'
        if not target:
            packet['target']=rework.window(None,item)['proof']
            packet['verified']=one("SELECT id FROM evidence WHERE task=? AND attempt=? AND revision=? AND result='PASS' ORDER BY rowid DESC LIMIT 1",t,item['attempt'],item['head'])
    if target:
        packet['target']=target
        packet['verified']=regression.verified(None,item,target,digest(packet['source'].encode()),driver)
    answer=rework.final_receipt(item,packet['source']) if item['status']==rework.FINAL else None
    if answer is None:
        goal=('独立审查当前变更，功能由独立驱动另验。仅输出 JSON '
              '{"result":"PASS 或 FAIL 或 NEEDS_HUMAN","findings":[{"severity":"P1","location":"file:line","reason":"具体理由"}]}。'
              '每个 P0/P1 还需 case，按合同 cases 或 behaviors 单项格式给出可执行反例，行为 ID 须唯一。无 P0/P1 时可 PASS。')
        if target:
            goal+='逐项核对 verified.observations 和候选代码，全部通过才可 PASS，须在顶层 checks 返回对应 verified.checks 的全部 id 和 result。'
        answer=invoke('reviewer',p,goal,packet,t,user_goal=packet['contract']['goal'])
    data=structured(answer)
    require(data['result'] in ('PASS','FAIL','NEEDS_HUMAN') and isinstance(data['findings'],list),'审查响应无效')
    for f in data['findings']:
        require(f['severity'] in ('P0','P1','P2','P3') and f['location'] and f['reason'],'审查依据不完整')
        if f['severity'] in ('P0','P1'):
            data['result']='FAIL'
    with transaction() as db:
        current=execution_guard(item,db)
        require(current['head']==item['head'] and current['version']==item['version'],'版本过期')
        if target and data['result']=='PASS':
            require(target==regression.targets(db,current) and
                    packet['verified']==regression.verified(db,current,target,digest(committed_source(current)),driver),
                    'reworkMissingEvidence')
            if data.get('checks')!=packet['verified']['checks']:
                data.update(result='FAIL',error='reworkMissingEvidence 终审未逐项确认原反例')
        db.execute('INSERT INTO reviews VALUES(?,?,?,?,?,?,?,?)',(uid('R'),t,item['attempt'],item['head'],answer['instance'],data['result'],encode(data['findings']),time.time()))
        supersede_handoff(db,current)
        rework.report(db,current,'review',data['result'])
        suggestions=[f for f in data['findings'] if f['severity'] in ('P2','P3')]
        if suggestions:
            audit(db,'reviewer','delivery.backlog',p,t,dict(instance=answer['instance'],findings=suggestions))
        message(db,task(t,db),'REVIEW_RESULT','reviewer','commander',data)
        if current['status']==rework.FINAL:
            if data['result']=='PASS':
                if current['attempt']>1 and not rework.records(db,current,'rework.resolved'):
                    rework.note(db,current,'rework.resolved',dict(evidence=packet['verified']['id'],
                        revision=current['head'],instance=answer['instance'],checks=data.get('checks',[])))
                # The repair lease ended with the targeted test. Persist a retryable
                # handoff before publication so a crash cannot strand the final review.
                transition(db,t,'HANDOFF_BLOCKED','reviewer','最终独审与定向自测通过，待生成交接包')
            else:
                fail(db,t,encode(data),actor='reviewer')
        elif current['status'] in RECHECK and data['result']!='PASS':
            fail(db,t,encode(data),actor='reviewer')
    if data['result']=='PASS' and current['status']==rework.FINAL:
        handoff(t)
    if data['result']=='PASS' and current['status'] in RECHECK:
        handoff(t,recheck=True)
    return data


def verify(item,explore=False,*,delivery_guard=None,nonce=None):
    if item['status'] in ('CODE_REVIEW','VERIFYING'):
        require(nonce,'reworkLeaseRequired')
        lease(None,item['id'],nonce)
    else:
        require(item['status'] in (*RECHECK,'HANDOFF_BLOCKED'),'reworkVerificationNotPlanned')
    execution_guard(item)
    require(not meter.stalled(None,item),'reworkStalled')
    path=scope(item)
    t,p=item['id'],item['project']
    c=json.loads(item['contract'])
    started=time.time()
    eid=uid('E')
    dest=meta(p)/'evidence'/(eid+'.json')
    ui=c['verification_profile']==web.PROFILE
    driver=web.identity() if ui else identity()
    require(driver==(LOADED_WEB if ui else LOADED_DRIVER),'验证驱动已变更，请重启验证进程')
    execution_guard(item)
    blob=committed_source(item)
    target=regression.targets(None,item)
    suite=regression.suite(c,target)
    inputs=stages.condition_inputs(suite,digest(blob),driver)
    previous=rows('SELECT id,details FROM evidence WHERE task=? ORDER BY rowid DESC LIMIT 1',t)
    prior=json.loads(previous[0]['details']).get('inputs',{}) if previous else {}
    with tempfile.TemporaryDirectory(prefix='factory-candidate-') as directory:
        frozen=Path(directory)/path.name
        targeted=item['attempt']>1 and item['status']=='CODE_REVIEW'
        if target and targeted:
            original=committed_source(dict(item,attempt=1,head=target['revision']))
            require(digest(original)==target['source'],'reworkMissingEvidence')
            frozen.write_bytes(original)
            observations=regression.reproduce(frozen,c,target,dest.with_suffix(''))
            require(frozen.read_bytes()==original,'验证输入变化')
        frozen.write_bytes(blob)
        if targeted:
            result=bounded.self_test(frozen,suite,dest.with_suffix(''))
            if target:
                regression.confirm(frozen,c,observations,dest.with_suffix(''),result)
                if result['result']=='PASS' and original==blob:
                    result.update(result='FAIL',exit_code=1,error='原候选未变化，反例结果不稳定')
                result.update(original=digest(target),regressions=observations)
        else:
            result=web.verify_ui(frozen,suite,dest.with_suffix('')) if ui else verify_code(frozen,suite,explore)
        require(frozen.read_bytes()==blob,'验证输入变化')
    scope(item)
    result.update(inputs=inputs,invalidated=stages.invalidated(prior,inputs),
                  layer='targeted' if targeted else 'stage')
    result.update(project_id=p,task_id=t,attempt_id=item['attempt'],revision=item['head'],environment=platform.platform()+' bwrap Python '+platform.python_version(),execution_time=time.time()-started,command_or_action='isolated CLI regression' if not explore else 'isolated CLI exploration',artifact_path=str(dest.relative_to(ROOT)),driver=driver,contract=digest(c),source=digest(blob),at=started)
    if ui:
        result.update(environment=platform.platform()+' bwrap Chromium '+result.get('chromium','unknown'),command_or_action='Playwright offline regression')
        if result['result']=='PASS':
            web.check_media(result,suite)
    with transaction() as db:
        try:
            current=execution_guard(item,db)
        except Refused:
            if ui and dest.with_suffix('').is_dir():
                shutil.rmtree(dest.with_suffix(''))
            raise
        require(current['version']==item['version'] and (current['head']==item['head'] or current['status']=='CANCELLED'),'验证期间版本已变更')
        save(dest,clean(result))
        aid=artifact(db,p,t,'verification',dest)
        db.execute('INSERT INTO evidence VALUES(?,?,?,?,?,?,?,?,?,?,?)',(eid,p,t,item['attempt'],item['head'],c['verification_profile'],driver,result['result'],encode(result),aid,time.time()))
        supersede_handoff(db,current)
        rework.report(db,current,'verify',result['result'])
        message(db,task(t,db),'VERIFY_RESULT','verifier','commander',dict(evidence=eid,result=result['result']))
        if current['status'] in RECHECK and result['result']!='PASS':
            fail(db,t,result.get('error','回归失败'),result['artifact_path'])
    if result['result']=='PASS' and current['status'] in (*RECHECK,'HANDOFF_BLOCKED'):
        handoff(t,recheck=True,delivery_guard=delivery_guard)
    return dict(id=eid,**result)


def read_receipt(db,item,instance,role,path,thread,frozen):
    expected=meta(item['project'])/'reports'/(instance+'.json')
    require(expected==ROOT/path and expected.resolve()==expected and expected.is_file() and
            expected.stat().st_nlink==1,'实例工件路径不符')
    row=one('SELECT digest FROM artifacts WHERE path=? AND project=? AND task=? AND kind=?',
            path,item['project'],item['id'],role,db=db)
    raw=expected.read_bytes()
    require(digest(raw)==row['digest'],'实例工件变化')
    receipt=json.loads(raw,object_pairs_hook=unique_fields)
    require(isinstance(receipt.get('result'),str) and isinstance(thread,str) and thread.strip() and receipt['instance']==instance and
            receipt['thread']==thread and receipt['role']==role,'实例上下文不符')
    if frozen:
        require(receipt['task']==item['id'] and receipt['project']==item['project'] and
                receipt['base']==item['base'] and receipt['attempt']==item['attempt'] and
                receipt['contract']==frozen['contract'],'实例合同不符')
    return receipt


def gates(t,merged=None,db=None,*,rebuild=False,deployment=False):
    item=task(t,db)
    c=json.loads(item['contract'])
    checks={str(i):'BLOCKED' for i in range(1,10)}
    report=dict(task=t,revision=item['head'],checks=checks,result='BLOCKED')
    try:
        frozen=stages.locked(db,item)
        validate(c)
        checks['1']='PASS'
        path=scope(item,merged)
        checks['2']=checks['3']='PASS'
        key=(t,item['attempt'],item['head'])
        r=one('SELECT r.*,a.thread,a.role,a.state,a.result AS path,a.project AS owner_project,a.task AS owner_task FROM reviews r JOIN agent_instances a ON r.instance=a.id WHERE r.task=? AND r.attempt=? AND r.revision=? ORDER BY r.at DESC,r.rowid DESC LIMIT 1',*key,db=db)
        builder=one("""SELECT i.* FROM agent_instances i JOIN audit_logs a ON
            i.id=json_extract(a.details,'$.instance') AND a.task=i.task AND a.project=i.project
            WHERE a.actor='builder' AND a.action='candidate' AND i.task=? AND i.role='builder'
            AND i.state='DONE' AND json_extract(a.details,'$.revision')=? ORDER BY a.id DESC LIMIT 1""",
            t,item['head'],db=db)
        require(builder['project']==item['project'] and r['owner_task']==t and r['owner_project']==item['project'],'审查实例归属不符')
        require(r['state']=='DONE' and r['role']=='reviewer' and r['thread'] and r['thread']!=builder['thread'] and r['result']=='PASS','独立审查缺失或失败')
        require(not any(f['severity'] in ('P0','P1') for f in json.loads(r['findings'])),'阻断缺陷')
        require(builder['id']!=r['instance'] and builder['ended']<=r['at'],'独审实例或时间不符')
        require(not rows("SELECT 1 FROM agent_instances WHERE task=? AND state='RUNNING'",t,db=db),'复核在途')
        latest=one("SELECT id,state FROM agent_instances WHERE task=? AND role='reviewer' ORDER BY rowid DESC LIMIT 1",t,db=db)
        require(latest==dict(id=r['instance'],state='DONE'),'最新独审缺失或失败')
        built=read_receipt(db,item,builder['id'],'builder',builder['result'],builder['thread'],frozen)
        require(candidate_text(built).encode()==committed_source(item),'开发工件与候选不符')
        receipt=read_receipt(db,item,r['instance'],'reviewer',r['path'],r['thread'],frozen)
        verdict=structured(receipt)
        require(verdict['result']=='PASS' and verdict['findings']==json.loads(r['findings']),'审查结论不符')
        legacy=item['status']=='HANDOFF_BLOCKED' and 'source' not in receipt and 'revision' not in receipt
        if not legacy:
            require(receipt.get('source')==digest(committed_source(item)) and
                    receipt.get('revision')==item['head'],'审查输入或实例不符')
            checks['5']='PASS'
        ev=one('SELECT e.*,a.path,a.digest,a.task AS artifact_task,a.project AS artifact_project,a.kind FROM evidence e JOIN artifacts a ON a.id=e.artifact WHERE e.task=? AND e.attempt=? AND e.revision=? ORDER BY e.at DESC,e.rowid DESC LIMIT 1',*key,db=db)
        require(ev['artifact_task']==t and ev['artifact_project']==item['project'] and ev['kind']=='verification','验收工件归属不符')
        proof_path=meta(item['project'])/'evidence'/(ev['id']+'.json')
        require(proof_path==ROOT/ev['path'] and proof_path.resolve()==proof_path and proof_path.is_file() and
                proof_path.stat().st_nlink==1 and ev['profile']==c['verification_profile'],'验收工件路径不符')
        data=json.loads(proof_path.read_bytes(),object_pairs_hook=unique_fields)
        recovery=managed_state(item,db).get('recovery')
        if recovery:
            require(ev['id']!=recovery['previousEvidence'],'verificationRequired')
        require(ev['project']==item['project'] and ev['result']==data['result']=='PASS' and data['exit_code']==0,'验收失败')
        require(data==json.loads(ev['details']) and digest(ROOT/ev['path'])==ev['digest'] and ev['driver']==(web.identity() if c['verification_profile']==web.PROFILE else identity()),'证据或驱动变化')
        require(data['project_id']==item['project'] and data['task_id']==t and data['attempt_id']==item['attempt'] and data['artifact_path']==ev['path'],'证据归属不符')
        require(data['contract']==digest(c) and data['source']==digest(committed_source(item)) and data['revision']==item['head'],'证据过期')
        target=regression.targets(db,item)
        suite=regression.suite(c,target)
        if target:
            verified=regression.verified(db,item,target,data['source'],ev['driver'])
            resolved=rework.records(db,item,'rework.resolved')
            require(resolved and resolved[-1]['revision']==item['head'] and
                    resolved[-1]['evidence']==verified['id'] and
                    resolved[-1]['checks']==verdict.get('checks')==verified['checks'],'reworkMissingEvidence')
            report['regressions']=verified['checks']
        if frozen:
            require(frozen['delivery']==t,'deliveryPlanChanged')
            if 'architecture' in frozen['stages']:
                report['architecture']=architecture_evidence(db,item,frozen)
            used=meter.counted(db,item)
            require(len(used)<=frozen['budget']['max_calls'],'reworkExhausted')
            inputs=stages.condition_inputs(suite,digest(committed_source(item)),ev['driver'])
            require(not stages.invalidated(data.get('inputs',{}),inputs),'验收条件已变化')
        checks_needed=set(c['required_evidence'])
        if c['verification_profile']==web.PROFILE:
            web.check_media(data,suite)
            report.update(media=data['files'],behaviors=data['behaviors'],video_check=data['video_check'],bombadil=data['bombadil'])
        else:
            checks_needed.update(['compile','static','whitespace'])
        require(checks_needed<=set(data['assertions']) and data['actions'],'关键断言缺失')
        checks['4']=checks['6']=checks['7']='PASS'
        require(approved(db,item),'未授权')
        require(not one('SELECT stopped FROM organizations',db=db)['stopped'] and
                project(item['project'],db)['status']=='ACTIVE','停止派发或项目暂停')
        check_dependencies(t,db)
        checks['8']='PASS'
        if legacy:
            report.update(legacyReview=True,reason='旧审查缺少源码绑定，请重新独审')
            return report
        require(item['status'] in ('VERIFYING','READY_FOR_HANDOFF') or
                (deployment and item['status']=='DONE') or
                (rebuild and item['status'] in ('MERGE_BLOCKED','HANDOFF_BLOCKED')),'禁止交付当前状态')
        report.update(code=str(path.relative_to(ROOT)),review=r['path'],evidence=ev['path'],rollback='弃用独立候选分支，保留基线 '+item['base'],scope='仅本地，禁止合并和发布')
        checks['9']='PASS'
        report['result']='PASS'
        if (item['status']=='READY_FOR_HANDOFF' or deployment) and not rebuild:
            if recovery:
                require(last_delivery(item,db).get('recovery')==recovery['previousEvidence'],'交接保全尚未完成')
            report['delivery']=check_delivery(item,report)
    except (ValueError,OSError,KeyError,TypeError,AttributeError) as exc:
        if checks['9']=='PASS':
            report['deliveryInvalid']=True
        checks['9']='BLOCKED'
        report.update(result='BLOCKED',reason=str(exc))
    return report


def delivery(item,report):
    patch=git(location(item),'diff','--no-ext-diff','--no-textconv',item['base'],item['head'])+chr(10)
    notes=dict(report,goal=json.loads(item['contract'])['goal'],base=item['base'],patch=digest(patch.encode()))
    return patch,notes


def unique_fields(pairs):
    fields=dict(pairs)
    require(len(fields)==len(pairs),'交接清单含重复字段')
    return fields


def check_delivery(item,report):
    folder=meta(item['project'])/'releases'/item['id']/item['head']
    patch=folder/'change.patch'
    notes=folder/'notes.json'
    require(folder.resolve()==folder and all(p.resolve()==p and p.is_file() for p in (patch,notes)),'交接文件缺失或路径异常')
    expected,manifest=delivery(item,report)
    raw=notes.read_bytes()
    require(encode(json.loads(raw.decode(),object_pairs_hook=unique_fields))==encode(manifest),'需重新生成当前交接清单')
    require(patch.read_bytes()==expected.encode(),'交接补丁已变化')
    return {'notes.json':digest(raw),'change.patch':manifest['patch']}


def preserve_delivery(folder,backup,originals):
    # A rename can outlive a rolled-back transaction. Resume the same pair and
    # verify each saved file before allowing either live path to be replaced.
    require(backup.resolve()==backup,'projectPath')
    for name in ('change.patch','notes.json'):
        if name not in originals:
            continue
        expected=originals[name]
        source=folder/name
        saved=backup/name
        require(saved.resolve()==saved and not saved.is_symlink(),'projectPath')
        if not saved.exists():
            require(source.is_file() and digest(source)==expected,
                    name+' 原件已变化，请另存当前文件并恢复原件后重试交接')
            backup.mkdir(mode=0o700,exist_ok=True)
            source.rename(saved)
        require(saved.is_file() and digest(saved)==expected,
                name+' 备份已变化，请核对并恢复原备份后重试交接')


class DeliveryBlocked(Refused):
    """The candidate is intact, but this site could not publish the handoff."""


def link_delivery(source,target):
    try:
        os.link(source,target)
    except FileExistsError as exc:
        raise DeliveryBlocked(target.name+' 写入时出现新文件，请核对后重试交接，原件会另存') from exc
    except OSError as exc:
        code=errno.errorcode.get(exc.errno,str(exc.errno))
        raise DeliveryBlocked(f'handoffLink: {code} (errno {exc.errno}) · {target.parent.relative_to(ROOT)} · '
                              '请检查交接目录的硬链接支持和写权限，修复后重试') from exc


def check_delivery_directory(folder):
    require(folder.resolve()==folder,'projectPath')
    source=folder/uid('.probe')
    target=folder/uid('.link')
    try:
        folder.mkdir(mode=0o700,parents=True,exist_ok=True)
        source.touch(mode=0o600,exist_ok=False)
        try:
            link_delivery(source,target)
            target.unlink()
        finally:
            source.unlink(missing_ok=True)
    except OSError as exc:
        code=errno.errorcode.get(exc.errno,str(exc.errno))
        raise DeliveryBlocked(f'handoffDirectory: {code} · {folder.relative_to(ROOT)} · 请检查写权限后重试') from exc


def publish_delivery_file(path,data):
    # A previous attempt may have moved the original or written only the patch.
    # Never replace a file that arrived after that attempt, even during publish.
    staged=path.with_name(uid('.delivery'))
    try:
        save(staged,data)
        if path.exists():
            require(path.resolve()==path and path.is_file(),'projectPath')
            if digest(path)==digest(staged):
                return
            saved=path.parent/uid('superseded')
            saved.mkdir(mode=0o700)
            path.rename(saved/path.name)
        link_delivery(staged,path)
    finally:
        staged.unlink(missing_ok=True)


def delivery_snapshot(folder):
    require(folder.resolve()==folder,'projectPath')
    files={}
    for name in ('change.patch','notes.json'):
        path=folder/name
        require(path.resolve()==path and not path.is_symlink(),'projectPath')
        if path.exists():
            require(path.is_file(),'projectPath')
            files[name]=digest(path)
    return files


def last_delivery(item,db):
    records=rows("""SELECT details FROM audit_logs WHERE project=? AND task=? AND action='handoff.published'
                    ORDER BY id DESC LIMIT 1""",item['project'],item['id'],db=db)
    previous=json.loads(records[0]['details']) if records else {}
    return previous if previous.get('revision')==item['head'] else {}


def handoff(t,*,recheck=False,delivery_guard=None,nonce=None):
    try:
        return publish_handoff(t,recheck,delivery_guard,nonce)
    except Exception as exc:
        if not nonce:
            with transaction() as db:
                current=task(t,db)
                if current['status']=='HANDOFF_BLOCKED':
                    intake.interrupted(db,current,'release',str(exc)[:360] or type(exc).__name__,
                                       '保留已收独审与候选，核对工件、目录和数据库，修复后用 handoff 重试交接')
        raise


def publish_handoff(t,recheck,delivery_guard,nonce):
    # Serialize regeneration with review/verification commits and final registration.
    with transaction() as db:
        item=task(t,db)
        retry=item['status']=='HANDOFF_BLOCKED'
        if retry:
            execution_guard(item,db)
            check_dependencies(t,db)
        if item['status']=='VERIFYING':
            require(nonce,'请等待当前交接或恢复过期租约')
        if nonce:
            lease(db,t,nonce)
        report=gates(t,db=db,rebuild=True)
        if item['status']=='MERGE_BLOCKED' and recheck and report['result']!='PASS':
            return None  # Another failed check still needs its own passing result.
        require(report['result']=='PASS',report.get('reason','门禁阻断'))
        folder=meta(item['project'])/'releases'/t/item['head']
        if delivery_guard:
            delivery_guard()
        patch,notes=delivery(item,report)
        current=delivery_snapshot(folder)
        expected={'change.patch':notes['patch'],'notes.json':digest(file_text(notes).encode())}
        if current!=expected:
            check_delivery_directory(folder)
        state=managed_state(item,db)
        recovery=state.get('recovery')
        previous=last_delivery(item,db)
        if recovery and previous.get('recovery')!=recovery['previousEvidence']:
            backup=folder/('recovery-'+digest(recovery['previousEvidence'])[:16])
            preserve_delivery(folder,backup,recovery.get('originals',current))
        elif (previous and previous['files']!=current) or (not previous and state.get('merged')):
            # A direct handoff must not restore a damaged signed manifest and
            # thereby make an old registration approval usable again.
            if state.get('merged') and state['paths']['evidence']==report['evidence'] and (
                    current.get('notes.json')!=state.get('notes') or current.get('change.patch')!=notes['patch']):
                raise Refused('需通过同步重新验证交接工件')
            preserve_delivery(folder,folder/uid('superseded'),current)
        # After a rolled-back first publication, reuse every already complete
        # file. The exclusive publisher preserves any different late arrival.
        publish_delivery_file(folder/'change.patch',patch)
        publish_delivery_file(folder/'notes.json',notes)
        require(gates(t,db=db,rebuild=True)==report,'交付版本变化')
        files=check_delivery(item,report)
        published=dict(revision=item['head'],files=files,evidence=report['evidence'],review=report['review'],
                       recovery=recovery and recovery['previousEvidence'])
        if published!=previous:
            supersede_handoff(db,item)
            audit(db,'release','handoff.published',item['project'],t,published)
        if nonce or retry:
            if nonce:
                lease(db,t,nonce)
            else:
                execution_guard(item,db)
            transition(db,t,'READY_FOR_HANDOFF','release','本地交付包已生成，未合并',str(folder))
        elif item['status']=='MERGE_BLOCKED':
            transition(db,t,'READY_FOR_HANDOFF','release','合并后复核通过，需补确认并重新登记')
        elif item['status']=='READY_FOR_HANDOFF':
            intake.publish(db,item,'release')
        return str(folder)


def committed_delivery(item,db):
    t=item['id']
    report=gates(t,db=db)
    published=last_delivery(item,db)
    require(report['result']=='PASS' and published.get('files')==report.get('delivery') and
            published.get('review',report['review'])==report['review'] and
            published.get('evidence')==report['evidence'],'交接记录或工件已变化，请复核后重试')
    return item


def reconcile_run(item,nonce,exc):
    # A commit may have succeeded even when the caller lost its receipt.
    # Reopen SQLite before classifying the failure, and touch only this lease.
    t=item['id']
    with transaction() as db:
        current=task(t,db)
        if not rows('SELECT task FROM task_locks WHERE task=? AND nonce=?',t,nonce,db=db):
            if current['status']=='READY_FOR_HANDOFF' and current['attempt']==item['attempt'] and current['head']==item['head']:
                return committed_delivery(current,db)
            return
        evidence=accepted_evidence(db,current)
        if evidence:
            reason=str(exc)[:360]
            if isinstance(exc,sqlite3.Error):
                reason='交接事务未提交，请检查数据库后重试交接。'+reason
            transition(db,t,'HANDOFF_BLOCKED','release',reason,evidence)
        else:
            fail(db,t,type(exc).__name__+' '+str(exc)[:300],actor='scheduler',pause='预算' in str(exc) or 'BUDGET' in str(exc))


def run(t,night=False,cutoff=None):
    if task(t)['status']=='READY_FOR_HANDOFF':
        with transaction() as db:
            item=task(t,db)
            execution_guard(item,db)
            result=committed_delivery(item,db)
            audit(db,'scheduler','delivery.reuse',item['project'],t,dict(revision=item['head'],evidence=last_delivery(item,db)['evidence']))
            return result
    if task(t)['status']=='HANDOFF_BLOCKED':
        require(not night,'请在任务详情重试交接')
        handoff(t)
        return task(t)
    item=claim(t,night=night,cutoff=cutoff,preflight=check_delivery_directory)
    if item['status']!='IN_PROGRESS':
        return item
    nonce=item['nonce']
    stop=threading.Event()
    def keepalive():
        while not stop.wait(15):
            try:
                heartbeat(t,nonce)
            except (Refused,sqlite3.Error):
                return
    thread=threading.Thread(target=keepalive,daemon=True)
    thread.start()
    try:
        if item['rework']:
            with bounded.repair(item,nonce):
                item=build(item)
                evidence=verify(item,nonce=nonce)
                with transaction() as db:
                    current=lease(db,t,nonce)
                    if evidence['result']!='PASS':
                        return fail(db,t,evidence.get('error','定向自测失败'),evidence['artifact_path'])
                    test_digest=digest(ROOT/evidence['artifact_path'])
                    require(test_digest==digest(file_text({k:v for k,v in evidence.items() if k!='id'}).encode()),
                            'reworkMissingEvidence')
                    rework.note(db,current,'rework.tested',dict(evidence=evidence['id'],revision=current['head'],
                                digest=test_digest))
                    return transition(db,t,rework.FINAL,'verifier','定向自测通过，待计划内最终独审',evidence['artifact_path'])
        item=build(item)
        verdict=review(item,nonce=nonce)
        with transaction() as db:
            lease(db,t,nonce)
            if verdict['result']=='PASS':
                item=transition(db,t,'VERIFYING','reviewer','独立审查通过')
            else:
                return fail(db,t,encode(verdict),actor='reviewer',pause=verdict['result']=='NEEDS_HUMAN')
        evidence=verify(item,nonce=nonce)
        with transaction() as db:
            lease(db,t,nonce)
            if evidence['result']!='PASS' or verdict['result']!='PASS':
                return fail(db,t,'IMPLEMENTATION_ERROR '+evidence.get('error','审查未通过'),evidence['artifact_path'])
        handoff(t,nonce=nonce)
        return task(t)
    except Exception as exc:
        stop.set()
        committed=reconcile_run(item,nonce,exc)
        if committed:
            return committed
        raise
    finally:
        stop.set()
        thread.join()
