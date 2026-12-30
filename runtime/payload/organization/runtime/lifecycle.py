"""Task-bound local worktrees and audited handoffs. The owner controls remote writes."""
import fcntl
import json
from pathlib import Path
import re
from urllib.parse import quote
from adapters import orca_projects as host
from core import (ROOT, audit, clean, digest, git, meta, project, read, require, rows,
                  save, task, transaction, uid)
from decisions import authorized, request
from orchestrator.pipeline import gates


def checkpoint(item,file,state,event):
    with transaction() as db:
        require(task(item['id'],db)['version']==item['version'],'staleReview')
        audit(db,'portfolio','ade.'+event,item['project'],item['id'],state)
        save(file,clean(state))
    return state


def approval(item,action,proof):
    target='ade:'+action+':'+proof['branch']
    key=digest(proof)
    with transaction() as db:
        require(task(item['id'],db)['version']==item['version'],'staleReview')
        args=(db,item['project'],item['id'],'policy',target,key)
        if not authorized(*args):
            return dict(decision=request(*args,json.dumps(proof,ensure_ascii=False)),operation=action,digest=key)
    return None


def clean_tree(path,ignored=False):
    require(path.resolve()==path and git(path,'rev-parse','--show-toplevel')==str(path),'projectPath')
    args=['status','--porcelain','--untracked-files=all','--ignore-submodules=none']
    if ignored:
        args.append('--ignored')
    require(not git(path,*args),'dirtyTree')
    folder=Path(git(path,'rev-parse','--absolute-git-dir'))
    for name in ('locked','MERGE_HEAD','CHERRY_PICK_HEAD','REVERT_HEAD','rebase-apply','rebase-merge','BISECT_LOG'):
        require(not (folder/name).exists(),'treeBusy')
    return git(path,'rev-parse','HEAD')


def remote(repo,branch):
    data=host.github(repo,'/branches/'+quote(branch,safe=''))
    require(data['name']==branch,'upstreamChanged')
    return data['commit']['sha'],data['protected']


def dependencies(item):
    return rows("SELECT t.id,t.status FROM task_dependencies d JOIN tasks t ON t.id=d.task WHERE d.requires=? AND t.status NOT IN ('DONE','CANCELLED')",item['id'])


def matching(trees,branch):
    found=[r for r in trees if r['branch']==branch]
    require(len(found)<=1,'registryConflict')
    return found[0] if found else None


def unclaimed(state,tree):
    # The site-wide ADE lock serializes claims across projects, including aliases of one checkout.
    # An interrupted create reserves the branch until its instance can be reconciled.
    for path in (ROOT/'projects').glob('*/tasks/*.ade.json'):
        require(path.resolve()==path,'registryConflict')
        other=read(path)
        if other['task']==state['task'] or other.get('removed'):
            continue
        if other['repo']==state['repo']:
            require(other.get('instance')!=tree['instance'] and other['branch']!=state['branch'],'treeClaimed')


def attach(item,record,state,trees,op):
    branch=state['branch']
    tree=matching(trees,branch)
    if not tree and op=='create' and 'instance' not in state:
        unclaimed(state,dict(instance='pending'))
        root=Path(state['path'])
        require(not git(root,'branch','--list',branch) and not git(root,'branch','-r','--list','origin/'+branch),'registryConflict')
        require(not host.github(state['repository'],'/git/matching-refs/heads/'+quote(branch,safe='/')),'registryConflict')
        state.update(intent=state.get('intent') or uid('factory'),owned=True)
        checkpoint(item,record,state,'intent')
        host.orca('worktree','create','--repo','id:'+state['repo'],'--name',state['intent'],
                  '--base-branch',state['default'],'--branch',branch,'--setup','skip','--no-parent','--comment',state['intent'])
        tree=matching(host.worktrees(state['repo']),branch)
    require(tree and not tree['main'] and not tree['archived'] and tree['instance'],'treeMissing')
    require(not tree['occupied'],'treeBusy')
    unclaimed(state,tree)
    if state.get('owned'):
        require(tree['comment']==state['intent'],'registryConflict')
    else:
        require(op=='adopt' or state.get('instance'),'registryConflict')
    require(tree['instance']==state.get('instance',tree['instance']) and tree['id']==state.get('tree',tree['id']),'registryConflict')
    folder=Path(tree['path'])
    require(folder.resolve()==folder and git(folder,'branch','--show-current')==branch and
            git(folder,'rev-parse','--path-format=absolute','--git-common-dir')==str(Path(state['path'])/'.git'),'registryConflict')
    state.update(tree=tree['id'],instance=tree['instance'],workspace=tree['path'])
    return tree


def merged(root,state,proof):
    sha=proof['merge']
    require(sha and re.fullmatch('[0-9a-f]{40}',sha),'mergeMissing')
    git(root,'fetch','--no-tags','--no-recurse-submodules','origin','refs/heads/'+state['default'])
    git(root,'merge-base','--is-ancestor',sha,'FETCH_HEAD')
    parents=git(root,'show','-s','--format=%P',sha).split()
    require(parents in ([state['base']],[state['base'],proof['head']]) and
            git(root,'rev-parse',sha+'^{tree}')==git(root,'rev-parse',proof['head']+'^{tree}'),'mergeMissing')
    return dict(commit=sha,parents=parents,tree=git(root,'rev-parse',sha+'^{tree}'))


def operate(op,params):
    if op=='inventory':
        return host.inventory()
    if op in ('register','inspect'):
        row=host.registration(params['path'],allow_add=op=='register')
        return dict(row,default=host.default_branch(row['path'],host.origin(row['path'])),worktrees=host.worktrees(row['repo']))
    require(op in ('create','adopt','resume','prepare','submit','review','merge','sync','archive','preview','remove','remote-delete','history'),'unknown')
    lock=ROOT/'data/ade.lock'
    require(lock.resolve()==lock,'projectPath')
    with lock.open('a') as handle:
        fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
        return manage(op,params)


def manage(op,params):
    item=task(params['task'])
    t=item['id']
    if op=='history':
        return rows("SELECT action,details,at FROM audit_logs WHERE task=? AND action LIKE 'ade.%' ORDER BY id DESC LIMIT 30",t)
    clone=Path(project(item['project'])['root'])
    root=Path(git(clone,'config','factory.source'))
    row=host.registration(root)
    repo=host.origin(root)
    default=host.default_branch(root,repo)
    record=meta(item['project'])/'tasks'/(t+'.ade.json')
    require(record.resolve()==record,'projectPath')
    state=read(record) if record.exists() else {}
    branch=params.get('branch') or state.get('branch','')
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,120}',branch) and branch.casefold() not in ('main','master',default.casefold()),'branchProtected')
    git(root,'check-ref-format','--branch',branch)
    identity=dict(task=t,project=item['project'],repository=repo,path=str(root),repo=row['repo'],default=default,branch=branch,base=item['base'])
    if not state:
        require(op in ('create','adopt'),'treeMissing')
        state=dict(identity,owned=False)
    require(all(state[k]==v for k,v in identity.items()),'registryConflict')
    trees=host.worktrees(row['repo'])
    main=matching(trees,default)
    require(main and main['main'] and main['path']==str(root),'upstreamChanged')
    tip,_=remote(repo,default)
    local=clean_tree(root)
    if op in ('create','adopt','resume','prepare','submit','review','merge'):
        require(not main['occupied'] and item['status'] not in ('CANCELLED','FAILED','DONE'),'treeBusy')
        require(not state.get('archived') and local==tip==item['base']==git(root,'rev-parse','@{upstream}'),'baselineChanged')
    if op=='remove' and state.get('removing') and not matching(trees,branch):
        require(not Path(state['workspace']).exists() and git(root,'rev-parse','refs/heads/'+branch)==state['candidate'],'hostScope')
        state.update(removed=True)
        return checkpoint(item,record,state,'removed-observed')
    tree=attach(item,record,state,trees,op)
    folder=Path(tree['path'])
    head=clean_tree(folder,ignored=True)
    git(folder,'merge-base','--is-ancestor',item['base'],head)
    upstream=git(folder,'for-each-ref','--format=%(upstream:short)','refs/heads/'+branch)
    require(not upstream or upstream=='origin/'+branch,'upstreamChanged')
    if op in ('create','adopt'):
        checkpoint(item,record,state,op)
        return dict(state,occupied=tree['occupied'],active=tree['active'])
    if op=='resume':
        return dict(state,current=head,verified=head==item['head'],upstream=upstream,dependents=dependencies(item))
    if op=='prepare':
        require(state['owned'] and item['status']=='READY_FOR_HANDOFF' and gates(t)['result']=='PASS','staleReview')
        require(head in (item['base'],item['head']) and not upstream,'unpublished')
        git(folder,'-c','protocol.file.allow=always','fetch','--no-tags','--no-recurse-submodules',str(clone),item['head'])
        require(clean_tree(folder,True)==head and git(folder,'rev-parse','FETCH_HEAD')==item['head'],'staleReview')
        git(folder,'merge','--ff-only','--no-overwrite-ignore','--no-autostash','--no-edit',item['head'])
        require(clean_tree(folder,True)==item['head'],'staleReview')
        return checkpoint(item,record,state,'prepared')
    require(item['head']==head and item['status'] in ('READY_FOR_HANDOFF','DONE'),'staleReview')
    if item['status']=='DONE':
        require(state.get('merged') and op in ('archive','preview','remove','remote-delete'),'mergeMissing')
        event=rows("SELECT evidence FROM task_events WHERE task=? AND status='DONE'",t)
        require(len(event)==1 and json.loads(event[0]['evidence'])['commit']==state['merged']['commit'],'mergeMissing')
        report=state['paths']
    else:
        report=gates(t,merged=git(clone,'rev-parse','HEAD') if state.get('merged') else None)
    require(report['result']=='PASS','staleReview')
    evidence={k:digest(ROOT/report[k]) for k in ('review','evidence')}
    if op in ('submit','review','merge'):
        pushed,_=remote(repo,branch)
        require(upstream and pushed==head==git(folder,'rev-parse','@{upstream}'),'unpublished')
    if op=='submit':
        state.update(candidate=head,evidence=evidence,paths={k:report[k] for k in ('review','evidence','result')},compare='https://github.com/'+repo+'/compare/'+default+'...'+branch)
        return checkpoint(item,record,state,op)
    require(state.get('candidate')==head and state.get('evidence')==evidence,'staleReview')
    number=params.get('pr') or state.get('pr')
    require(type(number)==int and number>0 and state.get('pr',number)==number,'staleReview')
    proof=host.reviews(repo,number,branch,default,head)
    state.update(pr=number)
    if op in ('review','merge'):
        require(proof['base']==tip and not proof['merge'] and proof['mergeable']=='clean','staleReview')
        checkpoint(item,record,state,'review')
        if op=='review':
            return proof
        scope=dict(state,checks=proof)
        pending=approval(item,op,scope)
        if pending:
            return pending
        # The factory's local policy forbids remote mutations. Give the owner an exact, revalidated handoff.
        checkpoint(item,record,scope,'handoff')
        return dict(ownerAction=proof['url'],head=head,base=tip,remoteWrite=False)
    require(state.get('checks',{}).get('head')==head,'staleReview')
    require(state['checks']['pr']==number and state['checks']['base']==item['base'],'staleReview')
    result=merged(root,state,proof)
    require(tip==git(root,'rev-parse','FETCH_HEAD'),'baselineChanged')
    keys=('pr','head','reviewers','reviewIds','checks','statuses')
    changed=any(proof[k]!=state['checks'][k] for k in keys)
    if changed:
        scope=dict(state,newEvidence={k:proof[k] for k in keys},observedMerge=result)
        pending=approval(item,'reconfirm',scope)
        if pending:
            return pending
        state['checks'].update(scope['newEvidence'])
        checkpoint(item,record,state,'reconfirmed')
    if op=='sync':
        require(not main['occupied'] and local==clean_tree(root,ignored=True),'treeBusy')
        require(clean_tree(clone,ignored=True) in (item['base'],result['commit']),'baselineChanged')
        require(matching(host.worktrees(row['repo']),default)==main,'treeBusy')
        git(root,'merge','--ff-only','--no-overwrite-ignore','--no-autostash','--no-edit',tip)
        require(clean_tree(root)==tip,'baselineChanged')
        state.update(merged=result,synced=tip)
        checkpoint(item,record,state,op)
        git(clone,'fetch','--no-tags','--no-recurse-submodules',str(root),result['commit'])
        require(clean_tree(clone,ignored=True) in (item['base'],result['commit']),'baselineChanged')
        git(clone,'merge','--ff-only','--no-overwrite-ignore','--no-autostash','--no-edit',result['commit'])
        from orchestrator.closure import request_record
        return dict(state,recordApproval=request_record(t))
    require(item['status']=='DONE' and state.get('merged')==result and local==tip==state.get('synced'),'mergeMissing')
    require(not dependencies(item) and not tree['children'],'treeBusy')
    if op=='archive':
        if state.get('archived'):
            return state
        pending=approval(item,op,state)
        if pending:
            return pending
        state.update(archived=True)
        return checkpoint(item,record,state,op)
    require(state.get('owned') and state.get('archived'),'branchProtected')
    pushed,protected=remote(repo,branch)
    require(not protected and upstream and pushed==head==git(folder,'rev-parse','@{upstream}'),'unpublished')
    state.pop('removing',None)
    scope=dict(state,upstream=pushed,workspaceOnly=True)
    if op=='preview':
        return dict(scope,preview=digest(scope))
    require(params.get('preview')==digest(scope),'staleReview')
    pending=approval(item,op,scope)
    if pending:
        return pending
    if op=='remote-delete':
        return dict(ownerAction='https://github.com/'+repo+'/branches',branch=branch,expected=head,remoteWrite=False)
    require(op=='remove','unknown')
    require(host.supports_keep_branch(),'hostScope')
    now=matching(host.worktrees(row['repo']),branch)
    require(now==tree and clean_tree(folder,ignored=True)==head and not dependencies(item),'treeBusy')
    unclaimed(state,now)
    checkpoint(item,record,dict(state,removing=True),'remove-intent')
    receipt=host.orca('worktree','rm','--worktree','id:'+tree['id'])
    require(receipt.get('branchDeleted') is False and not folder.exists() and
            not matching(host.worktrees(row['repo']),branch) and git(root,'rev-parse','refs/heads/'+branch)==head,'hostScope')
    state.update(removed=True)
    return checkpoint(item,record,state,op)
