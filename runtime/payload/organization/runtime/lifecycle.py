"""Task-bound local worktrees and audited handoffs. The owner controls remote writes."""
import fcntl
import json
from pathlib import Path
import re
import tempfile
from urllib.parse import quote
from adapters import orca_projects as host
from core import (ROOT, audit, clean, digest, git, meta, project, read, require, rows,
                  save, task, transaction, uid)
from decisions import approval_id, request
from orchestrator.pipeline import gates


def checkpoint(item,file,state,event):
    with transaction() as db:
        require(task(item['id'],db)['version']==item['version'],'staleReview')
        audit(db,'portfolio','ade.'+event,item['project'],item['id'],state)
        save(file,clean(state))
    return state


def approval(item,action,proof,receipt=None):
    target='ade:'+action+':'+proof['branch']
    key=digest(proof)
    with transaction() as db:
        require(task(item['id'],db)['version']==item['version'],'staleReview')
        args=(db,item['project'],item['id'],'policy',target,key)
        decision=approval_id(*args)
        if not decision:
            return dict(decision=request(*args,json.dumps(proof,ensure_ascii=False)),operation=action,digest=key)
        if receipt is not None:
            receipt.update(operation=action,digest=key,decision=decision)
    return None


def artifacts(item,report):
    require(report['result']=='PASS','staleReview')
    paths={k:report[k] for k in ('review','evidence','result')}
    evidence={k:digest(ROOT/report[k]) for k in ('review','evidence')}
    folder=meta(item['project'])/'releases'/item['id']/item['head']
    return dict(paths=paths,evidence=evidence,notes=digest(folder/'notes.json'))


def handoff_scope(state,checks,files,observed=None):
    keys=('task','project','repository','path','repo','default','branch','base','tree','instance',
          'workspace','owned','candidate','pr')
    scope={k:state[k] for k in keys}
    scope.update(files)
    scope['checks']={k:checks[k] for k in ('pr','head','reviewers','reviewIds','checks','statuses')}
    if observed:
        scope.update(observedMerge=observed,original=state.get('original'))
    return scope


def approved_handoff(item,state,scope,db=None,*,active=False):
    receipt=state.get('handoff',{})
    action='reconfirm' if 'observedMerge' in scope else 'merge'
    target='ade:'+action+':'+state['branch']
    if receipt.get('digest')!=digest(scope) or receipt.get('operation')!=action:
        return False
    args=(item['project'],item['id'],'policy',target,receipt['digest'])
    if active:
        return receipt['decision']==approval_id(db,*args)
    # Final registration has a separate deadline. Preserve the historical handoff receipt.
    return bool(rows("SELECT id FROM decisions WHERE project=? AND task=? AND operation=? AND target=? AND digest=? AND id=? AND status='APPROVED' AND approved_by='Human Owner' AND conditions=''",*args,receipt['decision'],db=db))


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
        if other['task']==state['task'] or other.get('removed') or other.get('released'):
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


def merged(root,state,proof,tip):
    sha=proof['merge']
    require(sha and re.fullmatch('[0-9a-f]{40}',sha),'mergeMissing')
    # Inspect remote objects outside both checkouts. Even FETCH_HEAD and tracking refs
    # must remain untouched while the owner is reviewing a new set of evidence.
    with tempfile.TemporaryDirectory() as tmp:
        git(tmp,'init','--bare','-q')
        require(chr(10) not in str(root),'projectPath')
        (Path(tmp)/'objects/info/alternates').write_text(str(root/'.git/objects')+chr(10))
        git(tmp,'fetch','--no-tags','--no-recurse-submodules',git(root,'remote','get-url','origin'),
            'refs/heads/'+state['default'])
        require(tip==git(tmp,'rev-parse','FETCH_HEAD'),'baselineChanged')
        git(tmp,'merge-base','--is-ancestor',sha,tip)
        parents=git(tmp,'show','-s','--format=%P',sha).split()
        tree=git(tmp,'rev-parse',sha+'^{tree}')
        require(parents in ([state['base']],[state['base'],proof['head']]) and
                tree==git(root,'rev-parse',proof['head']+'^{tree}'),'mergeMissing')
    return dict(commit=sha,parents=parents,tree=tree)


def synchronize(item,state,record,main,tip,proof,result,clone,local,files):
    root=Path(state['path'])
    t=item['id']
    require(state.get('original') or state.get('checks'),'staleReview')
    if state.get('merged'):
        require(state['merged']==result,'mergeMissing')
    scope=handoff_scope(state,proof,files)
    if not approved_handoff(item,state,scope,active=True):
        scope=handoff_scope(state,proof,files,result)
        receipt={}
        pending=approval(item,'reconfirm',scope,receipt)
        if pending:
            return pending
        state['handoff']=receipt
    require(not main['occupied'] and local==clean_tree(root,ignored=True),'treeBusy')
    require(clean_tree(clone,ignored=True) in (item['base'],result['commit']),'baselineChanged')
    require(matching(host.worktrees(state['repo']),state['default'])==main,'treeBusy')
    latest=host.reviews(state['repository'],state['pr'],state['branch'],state['default'],item['head'])
    require(latest['merge']==result['commit'] and all(latest[k]==v for k,v in scope['checks'].items()),'staleReview')
    with transaction() as db:
        require(task(t,db)['version']==item['version'] and approved_handoff(item,state,scope,db,active=True),'staleReview')
        current=clean_tree(clone,True)
        require(current in (item['base'],result['commit']),'baselineChanged')
        require(files==artifacts(item,gates(t,merged=current,db=db)),'staleReview')
        require(git(root,'branch','--show-current')==state['default']==git(clone,'branch','--show-current')
                and host.origin(root)==state['repository'],'upstreamChanged')
        git(root,'fetch','--no-tags','--no-recurse-submodules','origin','refs/heads/'+state['default'])
        require(tip==git(root,'rev-parse','FETCH_HEAD') and local==clean_tree(root,True),'baselineChanged')
        require(approved_handoff(item,state,scope,db,active=True),'staleReview')
        fast_forward(root,tip)
        git(clone,'fetch','--no-tags','--no-recurse-submodules',str(root),result['commit'])
        require(clean_tree(clone,True) in (item['base'],result['commit']),'baselineChanged')
        require(approved_handoff(item,state,scope,db,active=True),'staleReview')
        fast_forward(clone,result['commit'])
        state.update(files,checks=proof,merged=result,synced=tip)
        audit(db,'portfolio','ade.sync',item['project'],t,state)
        save(record,clean(state))
    from orchestrator.closure import request_record
    return dict(state,recordApproval=request_record(t))


def fast_forward(root,commit):
    git(root,'merge','--ff-only','--no-overwrite-ignore','--no-autostash','--no-edit',commit)
    require(clean_tree(root,True)==commit,'baselineChanged')


def abandon(item,record,state,tree,head,upstream,tip):
    require(item['status'] in ('CANCELLED','FAILED') and not state.get('merged'),'staleReview')
    require(not dependencies(item) and not tree['children'] and not rows(
        "SELECT 1 FROM agent_instances WHERE task=? AND state='RUNNING'",item['id']),'treeBusy')
    if upstream:
        pushed,protected=remote(state['repository'],state['branch'])
        require(not protected and head==pushed==git(tree['path'],'rev-parse','@{upstream}'),'unpublished')
    else:
        require(head==item['base'] and not host.github(state['repository'],
                '/git/matching-refs/heads/'+quote(state['branch'],safe='/')),'unpublished')
    scope=dict(state,status=item['status'],current=head,upstream=upstream,tip=tip,releaseClaimOnly=True)
    pending=approval(item,'abandon',scope)
    if pending:
        return pending
    require(matching(host.worktrees(state['repo']),state['branch'])==tree and
            clean_tree(Path(tree['path']),True)==head and not dependencies(item),'treeBusy')
    state.update(released=True,archived=True)
    return checkpoint(item,record,state,'abandon')


def refresh(params):
    p=params['project']
    with transaction() as db:
        info=project(p,db)
        clone=Path(info['root'])
        require(clone==ROOT/'examples'/p and clone.resolve()==clone and info['status']!='ARCHIVED','projectPath')
        source=Path(params['path'])
        require(source.is_absolute() and source.resolve()==source and
                git(clone,'config','--local','--get','factory.source')==str(source),'projectPath')
        branch=git(clone,'branch','--show-current')
        require(git(source,'branch','--show-current')==branch,'upstreamChanged')
        old=clean_tree(clone,True)
        tip=git(source,'rev-parse','HEAD')
        if old!=tip:
            require(branch,'upstreamChanged')
            require(not rows("SELECT id FROM tasks WHERE project=? AND status NOT IN ('CANCELLED','FAILED','DONE')",p,db=db)
                    and not rows("SELECT id FROM flows WHERE project=? AND status!='DONE'",p,db=db)
                    and not rows('SELECT task FROM task_locks WHERE project=?',p,db=db)
                    and not rows("SELECT id FROM agent_instances WHERE project=? AND state='RUNNING'",p,db=db),'activeWork')
            require(clean_tree(source)==tip,'baselineChanged')
            git(clone,'-c','protocol.allow=never','-c','protocol.file.allow=always','fetch','--no-tags',
                '--no-recurse-submodules',str(source),'refs/heads/'+branch)
            require(git(clone,'rev-parse','FETCH_HEAD')==tip==git(source,'rev-parse','HEAD') and
                    git(source,'branch','--show-current')==branch and clean_tree(clone,True)==old,'baselineChanged')
            git(clone,'merge-base','--is-ancestor',old,tip)
            fast_forward(clone,tip)
        result=dict(project=p,branch=branch,previous=old,base=tip)
        audit(db,'portfolio','ade.refresh',p,details=result)
    return result


def operate(op,params):
    if op=='inventory':
        return host.inventory()
    if op in ('register','inspect'):
        row=host.registration(params['path'],allow_add=op=='register')
        return dict(row,default=host.default_branch(row['path'],host.origin(row['path'])),worktrees=host.worktrees(row['repo']))
    require(op in ('refresh','create','adopt','resume','prepare','submit','review','merge','sync','archive','preview','remove','remote-delete','abandon','history'),'unknown')
    lock=ROOT/'data/ade.lock'
    require(lock.resolve()==lock,'projectPath')
    with lock.open('a') as handle:
        fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if op=='refresh':
            return refresh(params)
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
    if state.get('released') or state.get('removed'):
        require((op=='abandon' and state.get('released')) or (op=='remove' and state.get('removed')),'treeMissing')
        return state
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
        fast_forward(folder,item['head'])
        return checkpoint(item,record,state,'prepared')
    if op=='abandon':
        return abandon(item,record,state,tree,head,upstream,tip)
    require(item['head']==head and item['status'] in ('READY_FOR_HANDOFF','DONE'),'staleReview')
    done=item['status']=='DONE'
    if done:
        require(state.get('merged') and op in ('sync','archive','preview','remove','remote-delete'),'mergeMissing')
        event=rows("SELECT evidence FROM task_events WHERE task=? AND status='DONE'",t)
        require(len(event)==1 and json.loads(event[0]['evidence'])['commit']==state['merged']['commit'],'mergeMissing')
        files=artifacts(item,state['paths'])
    else:
        current=git(clone,'rev-parse','HEAD')
        if op=='sync' and current!=item['base']:
            require(current==state.get('merged',{}).get('commit') or state.get('original'),'mergeMissing')
        files=artifacts(item,gates(t,merged=current if op=='sync' else None))
    if op in ('submit','review','merge'):
        pushed,_=remote(repo,branch)
        require(upstream and pushed==head==git(folder,'rev-parse','@{upstream}'),'unpublished')
    if op=='submit':
        if state.get('candidate')!=head or any(state.get(k)!=v for k,v in files.items()):
            state.pop('checks',None)
            state.pop('handoff',None)
        state.update(files,candidate=head,compare='https://github.com/'+repo+'/compare/'+default+'...'+branch)
        return checkpoint(item,record,state,op)
    require(state.get('candidate')==head,'staleReview')
    if op!='sync' or done:
        require(state.get('evidence')==files['evidence'] and state.get('paths')==files['paths'] and
                state.get('notes',files['notes'])==files['notes'],'staleReview')
    number=params.get('pr') or state.get('pr')
    require(type(number)==int and number>0 and state.get('pr',number)==number,'staleReview')
    proof=host.reviews(repo,number,branch,default,head)
    require(proof['pr']==number and proof['head']==head,'staleReview')
    state.update(pr=number)
    if op in ('review','merge'):
        require(proof['base']==tip and not proof['merge'] and proof['mergeable']=='clean','staleReview')
        checkpoint(item,record,state,'review')
        if op=='review':
            return proof
        scope=handoff_scope(state,proof,files)
        receipt={}
        pending=approval(item,op,scope,receipt)
        if pending:
            return pending
        require(files==artifacts(item,gates(t)),'staleReview')
        state.update(files,checks=proof,handoff=receipt,original=receipt)
        checkpoint(item,record,state,'handoff')
        return dict(ownerAction=proof['url'],head=head,base=tip,remoteWrite=False)
    result=merged(root,state,proof,tip)
    if not done:
        require(op=='sync','mergeMissing')
        return synchronize(item,state,record,main,tip,proof,result,clone,local,files)
    require(state['merged']==result and local==tip,'mergeMissing')
    git(root,'merge-base','--is-ancestor',state['synced'],tip)
    keys=('pr','head','reviewers','reviewIds','checks','statuses')
    if any(proof[k]!=state['checks'][k] for k in keys):
        pending=approval(item,'reconfirm',handoff_scope(state,proof,files,result))
        if pending:
            return pending
        state['checks']=proof
        checkpoint(item,record,state,'reconfirmed')
    if tip!=state['synced']:
        state.update(synced=tip)
        checkpoint(item,record,state,'tip-refreshed')
    if op=='sync':
        return state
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
