"""Verify an already existing Git merge. Never move refs or grant approval."""
import json
import re
import time
from pathlib import Path
from core import digest, git, managed_state, meta, one, project, require, task, transaction
from decisions import approval_id, request, supersede_handoff
from scheduler.queueing import transition
from orchestrator.pipeline import gates

LANES = {
    '待规划': ('BACKLOG','DISCOVERY','PLANNING','READY'),
    '开发中': ('IN_PROGRESS','NEEDS_CHANGES'),
    '验证中': ('AWAITING_FINAL','CODE_REVIEW','VERIFYING','HANDOFF_BLOCKED','MERGE_BLOCKED'),
    '等待审批': ('READY_FOR_HANDOFF','AWAITING_APPROVAL'),
    '已合并': ('DONE',),
}


def phase(status):
    return next((name for name,states in LANES.items() if status in states),'暂停、阻塞或取消')


def binding(item,report,db,state):
    """Build the registration scope from local facts only, after host queries."""
    t=item['id']
    require(item['status'] in ('READY_FOR_HANDOFF','DONE') and report['result']=='PASS' and
            report['task']==t and report['revision']==item['head'],'需通过当前候选的内部审查与交接门禁')
    repo=project(item['project'],db)['root']
    ref=git(repo,'symbolic-ref','HEAD')
    require(ref.startswith('refs/heads/') and not ref.startswith('refs/heads/ai/'),'目标须为独立基线分支')
    notes=meta(item['project'])/'releases'/t/item['head']/'notes.json'
    evidence=one('SELECT a.path,a.digest FROM evidence e JOIN artifacts a ON a.id=e.artifact WHERE e.task=? AND e.attempt=? AND e.revision=? ORDER BY e.at DESC,e.rowid DESC LIMIT 1',t,item['attempt'],item['head'],db=db)
    require(report['evidence']==evidence['path'] and digest(notes)==report['delivery']['notes.json'],'需重新生成当前交接清单')
    review=one('SELECT instance,result FROM reviews WHERE task=? AND attempt=? AND revision=? ORDER BY at DESC,rowid DESC LIMIT 1',t,item['attempt'],item['head'],db=db)
    require(review['result']=='PASS' and report['review'].endswith('/'+review['instance']+'.json'),'审查记录已更新')
    scope=[item['project'],t,item['version'],item['base'],item['head'],ref,report['delivery']['notes.json'],review,evidence]
    managed=meta(item['project'])/'tasks'/(t+'.ade.json')
    require(managed.resolve()==managed,'projectPath')
    if state or managed.exists():
        require(state.get('merged') and state.get('checks') and not state.get('released') and not state.get('recovery'),'mergeMissing')
        require(state.get('primaryInstance'),'staleReview')
        require(ref=='refs/heads/'+state['default'] and git(repo,'rev-parse',ref)==state['merged']['commit'],'upstreamChanged')
        from lifecycle import approved_handoff, artifacts, handoff_scope, verify_local_targets
        identities=verify_local_targets(state,repo,state['merged']['commit'],state['synced'])
        observed=state['merged'] if state.get('handoff',{}).get('operation')=='reconfirm' else None
        signed=handoff_scope(state,state['checks'],artifacts(item,report),observed)
        require(approved_handoff(item,state,signed,db),'staleReview')
        scope.append([state['repository'],state['pr'],state['merged'],state['checks'],state['handoff'],
                      state['synced'],identities])
    summary=digest(scope)
    return repo,'record-merge:'+ref,summary


def git_proof(repo,item,commit,state):
    require(git(repo,'rev-parse','HEAD')==commit,'目标分支未指向合并提交')
    parents=git(repo,'show','-s','--format=%P',commit).split()
    tree=git(repo,'rev-parse',commit+'^{tree}')
    require(tree==git(repo,'rev-parse',item['head']+'^{tree}'),'合并树与验收版本不同')
    if state:
        require(parents in ([item['base']],[item['base'],item['head']]) and
                state.get('merged')==dict(commit=commit,parents=parents,tree=tree) and
                state['candidate']==item['head'] and state['checks']['head']==item['head'],'mergeMissing')
    else:
        require(parents==[item['base'],item['head']],'双亲须为已审批基线与候选')
    return parents,tree


def registration(item,db,commit=None):
    from lifecycle import hosted, checks_changed, final_targets, target_identity, verify_merge_base, verify_upstream
    state=managed_state(item,db)
    repo=project(item['project'],db)['root']
    head=git(repo,'rev-parse','HEAD')
    if commit:
        require(head==commit,'目标分支未指向合并提交')
    if state:
        require(state.get('merged') and state.get('checks') and not state.get('released') and
                not state.get('removed') and not state.get('recovery'),'mergeMissing')
        observed=target_identity(state)
        if commit:
            require(not any(tree['occupied'] for tree in observed),'treeBusy')
        require(git(repo,'symbolic-ref','HEAD')=='refs/heads/'+state['default'] and
                git(repo,'rev-parse','HEAD')==state['merged']['commit'],'upstreamChanged')
        proof=hosted(item,state,state['pr'],db)
        verify_upstream(state,state['synced'])
        require(proof['merge']==head,'mergeMissing')
        require(proof['base']==state['checks']['base'] and not checks_changed(state,proof),'staleReview')
        # The upstream observation can itself outlive a workspace claim.
        final_targets(state,writing=bool(commit))
        root=Path(state['path'])
        require(git(root,'rev-parse','@{upstream}')==state['synced'],'upstreamChanged')
        git(root,'merge-base','--is-ancestor',head,state['synced'])
        verify_merge_base(root,state,proof,state['synced'])
    parents=tree=None
    if commit or head!=item['base']:
        parents,tree=git_proof(repo,item,head,state)
    report=gates(item['id'],merged=head,db=db,deployment=item['status']=='DONE')
    bound=binding(item,report,db,state)
    return bound,report,parents,tree


def deployment(t, target, *, request_grant=False):
    """Read-only preflight unless the caller explicitly requests a scoped owner decision."""
    require(re.fullmatch('[a-zA-Z0-9_.-]{1,100}',target),'invalidTarget')
    with transaction() as db:
        item=task(t,db)
        require(item['status']=='DONE','mergeMissing')
        event=one("SELECT evidence FROM task_events WHERE task=? AND status='DONE'",t,db=db)
        recorded=json.loads(event['evidence'])
        state=managed_state(item,db)
        require(state.get('merged') and not state.get('recovery'),'checksMissing')
        bound,report,parents,tree=registration(item,db,recorded['commit'])
        require(recorded['parents']==parents and recorded['tree']==tree and
                recorded['evidence']==report['evidence'],'staleReview')
        summary=digest([item['project'],t,target,recorded,bound[2],report['delivery']])
        args=(db,item['project'],t,'production','deploy:'+target,summary)
        grant=approval_id(*args)
        if request_grant and not grant:
            return dict(decision=request(*args,'部署目标 '+target+' 合并提交 '+recorded['commit']),digest=summary)
        require(grant,'deploymentApprovalRequired')
        return dict(result='PASS',target=target,decision=grant,digest=summary,commit=recorded['commit'],
                    expires=one('SELECT expires FROM decisions WHERE id=?',grant,db=db)['expires'])


def current_binding(item,db):
    require(item['status']=='READY_FOR_HANDOFF','staleReview')
    return registration(item,db)[0]


def request_record(t):
    with transaction() as db:
        item=task(t,db)
        return request_bound(db,item,current_binding(item,db))


def request_bound(db,item,bound):
    _,target,summary=bound
    supersede_handoff(db,item,keep=(target,summary))
    args=(db,item['project'],item['id'],'policy',target,summary)
    did=approval_id(*args) or request(*args,'仅登记外部已完成的合并事实，须核对父提交及已验收文件树，压缩合并另核对托管平台记录。候选 '+item['head']+' 基线 '+item['base'])
    return dict(decision=did,target=target,digest=summary)


def record_merge(t,commit):
    require(re.fullmatch('[0-9a-f]{40}|[0-9a-f]{64}',commit),'需完整 Git 提交 ID')
    with transaction() as db:
        item=task(t,db)
        if item['status']=='DONE':
            supersede_handoff(db,item,retain_done=True)
            event=one("SELECT evidence FROM task_events WHERE task=? AND status='DONE'",t,db=db)
            require(json.loads(event['evidence'])['commit']==commit,'已登记其他版本')
            return item
        return transition(db,t,'DONE','release','核实主人批准及已有 Git 合并记录',commit)


def merge_proof(db,item,commit):
    t=item['id']
    require(isinstance(commit,str) and re.fullmatch('[0-9a-f]{40}|[0-9a-f]{64}',commit),'需完整 Git 提交 ID')
    # Pin the grant and worktrees before the hosted review. The last host
    # query must precede the final local binding and expiry check.
    state=managed_state(item,db)
    if state:
        from lifecycle import target_identity
        require(state.get('merged') and not state.get('released') and not state.get('removed'),'mergeMissing')
        require(not any(tree['occupied'] for tree in target_identity(state)),'treeBusy')
    initial=binding(item,gates(t,merged=commit,db=db),db,state)
    _,target,summary=initial
    args=(item['project'],t,'policy',target,summary)
    did=approval_id(db,*args)
    require(did,'需匹配的主人限时批准')
    bound,report,parents,tree=registration(item,db,commit)
    require(initial==bound and approval_id(db,*args)==did,'staleReview')
    decision=one('SELECT id,resolved,expires FROM decisions WHERE id=?',did,db=db)
    require(decision['expires']>time.time(),'staleReview')
    return dict(commit=commit,parents=parents,tree=tree,decision=decision,target=target,digest=summary,evidence=report['evidence'])
