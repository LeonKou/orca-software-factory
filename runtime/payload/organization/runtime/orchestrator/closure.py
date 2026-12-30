"""Verify an already existing Git merge. Never move refs or grant approval."""
import json
import re
import time
from pathlib import Path
from core import digest, git, managed_state, meta, one, project, require, task, transaction
from decisions import approval_id, authorized, request, supersede_handoff
from scheduler.queueing import transition
from orchestrator.pipeline import gates

LANES = {
    '待规划': ('BACKLOG','DISCOVERY','PLANNING','READY'),
    '开发中': ('IN_PROGRESS','NEEDS_CHANGES'),
    '验证中': ('CODE_REVIEW','VERIFYING','HANDOFF_BLOCKED','MERGE_BLOCKED'),
    '等待审批': ('READY_FOR_HANDOFF','AWAITING_APPROVAL'),
    '已合并': ('DONE',),
}


def phase(status):
    return next((name for name,states in LANES.items() if status in states),'暂停、阻塞或取消')


def binding(item,report,db,state=None):
    t=item['id']
    require(item['status']=='READY_FOR_HANDOFF' and report['result']=='PASS','需先通过交接门禁')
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
    if state is None:
        state=managed_state(item,db)
    if state or managed.exists():
        require(state.get('merged') and state.get('checks') and not state.get('released') and not state.get('recovery'),'mergeMissing')
        require(state.get('primaryInstance'),'staleReview')
        require(ref=='refs/heads/'+state['default'] and git(repo,'rev-parse',ref)==state['merged']['commit'],'upstreamChanged')
        verify_checkout(state,repo)
        from lifecycle import approved_handoff, artifacts, handoff_scope
        observed=state['merged'] if state.get('handoff',{}).get('operation')=='reconfirm' else None
        signed=handoff_scope(state,state['checks'],artifacts(item,report),observed)
        require(approved_handoff(item,state,signed,db),'staleReview')
        scope.append([state['repository'],state['pr'],state['merged'],state['checks'],state['handoff']])
    summary=digest(scope)
    return repo,'record-merge:'+ref,summary


def verify_checkout(state,repo):
    from adapters import orca_projects as host
    from lifecycle import matching
    primary=Path(state['path'])
    require(git(repo,'config','--local','--get','factory.source')==str(primary) and
            host.registration(primary)['repo']==state['repo'] and host.origin(primary)==state['repository'],'registryConflict')
    main=matching(host.worktrees(state['repo']),state['default'])
    require(main and main['main'] and main['path']==str(primary) and main['instance']==state.get('primaryInstance'),'registryConflict')
    ref='refs/heads/'+state['default']
    require(git(primary,'symbolic-ref','HEAD')==ref and git(primary,'rev-parse',ref)==state['synced'],'upstreamChanged')
    require(git(repo,'symbolic-ref','HEAD')==ref and git(repo,'rev-parse',ref)==state['merged']['commit'],'upstreamChanged')


def git_proof(repo,item,commit):
    require(git(repo,'rev-parse','HEAD')==commit,'目标分支未指向合并提交')
    parents=git(repo,'show','-s','--format=%P',commit).split()
    path=meta(item['project'])/'tasks'/(item['id']+'.ade.json')
    require(path.resolve()==path,'projectPath')
    state=managed_state(item)
    if state or path.exists() or parents==[item['base']]:
        require(parents in ([item['base']],[item['base'],item['head']]),'mergeMissing')
        require(state.get('merged') and state['merged']['commit']==commit and state['candidate']==item['head'] and
                state['base']==item['base'] and state['checks']['head']==item['head'],'mergeMissing')
        from adapters.orca_projects import reviews
        proof=reviews(state['repository'],state['pr'],state['branch'],state['default'],item['head'])
        require(proof['merge']==commit and proof['reviewers'] and proof['pr']==state['pr'] and
                proof['head']==item['head'],'mergeMissing')
        verify_checkout(state,repo)
        require(all(proof[k]==state['checks'][k] for k in ('reviewers','reviewIds','checks','statuses')),'staleReview')
    else:
        require(parents==[item['base'],item['head']],'双亲须为已审批基线与候选')
    tree=git(repo,'rev-parse',commit+'^{tree}')
    require(tree==git(repo,'rev-parse',item['head']+'^{tree}'),'合并树与验收版本不同')
    return parents,tree


def current_binding(item,db):
    repo=project(item['project'],db)['root']
    head=git(repo,'rev-parse','HEAD')
    if head!=item['base']:
        git_proof(repo,item,head)
    report=gates(item['id'],merged=head,db=db)
    return binding(item,report,db)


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
    report=gates(t,merged=commit,db=db)
    repo,target,summary=binding(item,report,db)
    require(authorized(db,item['project'],t,'policy',target,summary),'需匹配的主人限时批准')
    decision=one("SELECT id,resolved,expires FROM decisions WHERE project=? AND task=? AND operation='policy' AND target=? AND digest=? AND status='APPROVED' AND approved_by='Human Owner' AND conditions='' ORDER BY expires DESC LIMIT 1",item['project'],t,target,summary,db=db)
    parents,tree=git_proof(repo,item,commit)
    state=managed_state(item,db)
    if state:
        from lifecycle import target_identity
        main,feature=target_identity(state)
        require(not main['occupied'] and not feature['occupied'],'treeBusy')
        require(main['instance']==state['primaryInstance'] and feature['instance']==state['instance'],'registryConflict')
    require(decision['expires']>time.time(),'staleReview')
    proof=dict(commit=commit,parents=parents,tree=tree,decision=decision,target=target,digest=summary,evidence=report['evidence'])
    return proof
