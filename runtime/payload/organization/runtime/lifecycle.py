"""Task-bound local worktrees and audited handoffs. The owner controls remote writes."""
from copy import deepcopy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
from urllib.parse import quote
from adapters import orca_projects as host
from core import (ROOT, audit, clean, digest, git, git_command, managed_state, meta, project, read, require, rows,
                  refresh_intent, save, task, transaction, uid)
from decisions import approval_id, reconcile_pending, request, supersede_handoff
from orchestrator.pipeline import delivery_snapshot, gates, last_delivery, scope as candidate_scope, verify


def checkpoint(item,file,state,event):
    with transaction() as db:
        require(task(item['id'],db)['version']==item['version'],'staleReview')
        if state.get('removed'):
            require(managed_state(item,db).get('removing'),'staleReview')
            state.pop('removing',None)
            retire_cleanup(db,item)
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
        if action=='reconfirm':
            state=managed_state(item,db)
            signed=state.get('handoff',{})
            if item['status']=='READY_FOR_HANDOFF':
                clone=project(item['project'],db)['root']
                report=gates(item['id'],merged=git(clone,'rev-parse','HEAD'),db=db)
                require(all(proof[k]==v for k,v in artifacts(item,report).items()),'staleReview')
            if not decision or signed.get('digest')!=key or signed.get('decision')!=decision:
                supersede_handoff(db,item,keep=(target,key))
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
    current=delivery_snapshot(folder)
    try:
        notes=read(folder/'notes.json')
    except (ValueError,OSError):
        raise ValueError('staleReview') from None
    require(current==report.get('delivery',current) and 'notes.json' in current and
            isinstance(notes,dict) and notes.get('patch') and current.get('change.patch')==notes['patch'],'staleReview')
    return dict(paths=paths,evidence=evidence,notes=current['notes.json'])


def handoff_scope(state,checks,files,observed=None):
    keys=('task','project','repository','path','repo','default','branch','base','tree','instance',
          'workspace','owned','candidate','pr','primaryInstance')
    scope={k:state[k] for k in keys}
    scope.update(files)
    scope['checks']={k:checks[k] for k in ('pr','head','reviewers','reviewIds','checks','statuses')}
    if observed:
        scope.update(observedMerge=observed,original=state.get('original'))
    return scope


def reconfirmation_scope(item,state,proof,files,result,position=None):
    scope=handoff_scope(state,proof,files,result)
    if item['status']=='DONE':
        # A post-registration change to hosted checks is a separate decision.
        scope.update(doneVersion=item['version'],position=position)
    return scope


def review_comment(item,db=None):
    row=rows("""SELECT r.instance,a.digest FROM reviews r JOIN agent_instances i ON i.id=r.instance
        JOIN artifacts a ON a.path=i.result AND a.kind='reviewer' AND a.task=r.task AND a.project=i.project
        WHERE r.task=? AND r.attempt=? AND r.revision=? AND i.project=? AND r.result='PASS'
        ORDER BY r.at DESC,r.rowid DESC LIMIT 1""",item['id'],item['attempt'],item['head'],item['project'],db=db)
    require(row,'staleReview')
    return 'Factory review PASS '+ ' '.join([item['project'],item['id'],item['base'],item['head'],
                                             row[0]['instance'],row[0]['digest']])


def hosted(item,state,number,db=None):
    import stages
    frozen=stages.locked(db,item)
    checks=frozen['checks'] if frozen else []
    comment=review_comment(item,db) if frozen else None
    return host.reviews(state['repository'],number,state['branch'],state['default'],item['head'],checks,comment)


def current_reconfirmation(item,db,request_scope):
    require(item['status'] in ('READY_FOR_HANDOFF','DONE'),'staleReview')
    state=managed_state(item,db)
    require(state.get('candidate')==item['head'] and not state.get('released') and not state.get('removed'),'staleReview')
    root=Path(state['path'])
    clone=Path(project(item['project'],db)['root'])
    require(git(clone,'config','--local','--get','factory.source')==str(root),'registryConflict')
    # A controlling PTY can itself make the checkout occupied. Approval binds
    # identity and evidence. Only execution requires an idle checkout.
    require(host.default_branch(root,state['repository'])==state['default'],'registryConflict')
    primary=git(root,'rev-parse','HEAD')
    tip,_=remote(state['repository'],state['default'])
    proof=hosted(item,state,state['pr'],db)
    require(proof['head']==item['head'] and proof['pr']==state['pr'],'staleReview')
    result=merged(root,state,proof,tip)
    observed=state.get('merged') or state.get('recovery',{}).get('merge')
    require(not observed or result==observed,'mergeMissing')
    current=git(clone,'rev-parse','HEAD')
    confirm_proof(state,proof,tip)
    final_targets(state,writing=False)
    position=None
    if item['status']=='DONE':
        require(request_scope.get('doneVersion')==item['version'] and state['merged']==result,'staleReview')
        position=completed_position(state,clone,tip,db)
        files=artifacts(item,state['paths'])
        require(all(state[k]==v for k,v in files.items()) and checks_changed(state,proof),'staleReview')
    else:
        require(current in (item['base'],result['commit']),'mergeMissing')
        verify_local_targets(state,clone,current,primary)
        files=artifacts(item,gates(item['id'],merged=current,db=db))
        require(state.get('recovery') or not approved_handoff(item,state,handoff_scope(state,proof,files),db,active=True),'staleReview')
    return 'ade:reconfirm:'+state['branch'],digest(reconfirmation_scope(item,state,proof,files,result,position))


def checks_changed(state,proof):
    return any(proof[k]!=state['checks'][k] for k in ('pr','head','reviewers','reviewIds','checks','statuses'))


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


def matches_index(path,mode,oid):
    # Compare raw Git blob bytes. Filters and text conversions can otherwise
    # hide local edits. Never follow a flagged symlink or open a special file.
    info=path.lstat()
    blob=hashlib.new('sha256' if len(oid)==64 else 'sha1')
    if mode==b'120000' and stat.S_ISLNK(info.st_mode):
        target=os.fsencode(os.readlink(path))
        blob.update(b'blob %d\0'%len(target)+target)
    elif mode in (b'100644',b'100755') and stat.S_ISREG(info.st_mode):
        if bool(info.st_mode & stat.S_IXUSR)!=(mode==b'100755'):
            return False
        with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as stream:
            if not os.path.samestat(info,os.fstat(stream.fileno())):
                return False
            blob.update(b'blob %d\0'%info.st_size)
            for block in iter(lambda:stream.read(1024*1024),b''):
                blob.update(block)
    else:
        return False
    current=path.lstat()
    return (os.path.samestat(info,current) and info.st_ctime_ns==current.st_ctime_ns and
            blob.hexdigest().encode()==oid)


def verify_flagged_files(path):
    # Read the stored flags even if sparse checkout would clear skip-worktree
    # in memory for a materialized file. Never refresh the user's index.
    cmd,env=git_command(path,'--no-optional-locks','-c','core.sparseCheckout=false',
                        'ls-files','--stage','-v','-z')
    result=subprocess.run(cmd,env=env,capture_output=True,timeout=30)
    require(result.returncode==0,'dirtyTree: 无法读取索引，请核对检出后重试')
    for entry in result.stdout.split(b'\0'):
        if not entry or entry[:1]==b'H':
            continue
        header,name=entry.split(b'\t',1)
        flag,mode,oid,stage=header.split()
        if not (flag.islower() or flag==b'S'):
            continue
        file=path/os.fsdecode(name)
        try:
            valid=stage==b'0' and file.parent.resolve()==file.parent and matches_index(file,mode,oid)
        except (OSError,RuntimeError):
            valid=False
        require(valid,f'dirtyTree {str(file)!r} [{flag.decode()}] 请先另存修改，核对索引标志和稀疏检出，恢复已验证内容后重试')


def clean_tree(path,ignored=False,*,refresh_stat=False):
    require(path.resolve()==path and git(path,'rev-parse','--show-toplevel')==str(path),'projectPath')
    verify_flagged_files(path)
    args=['status','--porcelain','--untracked-files=all','--ignore-submodules=none']
    if not refresh_stat:
        args.insert(0,'--no-optional-locks')
    if ignored:
        args.append('--ignored')
    require(not git(path,*args),'dirtyTree')
    folder=Path(git(path,'rev-parse','--absolute-git-dir'))
    for name in ('locked','MERGE_HEAD','CHERRY_PICK_HEAD','REVERT_HEAD','rebase-apply','rebase-merge','BISECT_LOG'):
        require(not (folder/name).exists(),'treeBusy')
    return git(path,'rev-parse','HEAD')


def remote(repo,branch):
    data=host.github(repo,'/branches/'+quote(branch,safe=''))
    require(data['name']==branch and type(data.get('protected')) is bool,'upstreamChanged')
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
    for row in rows("""SELECT details FROM audit_logs WHERE id IN
            (SELECT MAX(id) FROM audit_logs WHERE task IS NOT NULL AND action LIKE 'ade.%'
            AND action!='ade.sync-partial' GROUP BY task)"""):
        other=json.loads(row['details'])
        if other['task']==state['task'] or other.get('removed') or other.get('released'):
            continue
        if other['repo']==state['repo']:
            require(other.get('instance')!=tree['instance'] and other['branch']!=state['branch'],'treeClaimed')


def create_checkpoint(item,record,state,event):
    # Cancellation may race the host reply. Keep the receipt on the original
    # claim while the site lock is held, even if the task has just terminated.
    current=task(item['id'])
    require(current['version']==item['version'] or current['status'] in ('CANCELLED','FAILED'),'staleReview')
    require(read(record)['intent']==state['intent'],'registryConflict')
    checkpoint(current,record,state,event)


def create_request(item,record,state,*,replay=False):
    args=['worktree','create','--repo','id:'+state['repo'],'--name',state['intent'],
          '--base-branch',state['default'],'--branch',state['branch'],'--setup','skip',
          '--no-parent','--comment',state['intent']]
    if replay:
        require(re.fullmatch(r'[0-9a-fA-F-]{36}',state.get('requestId','')),'creationUncertain')
        args+=['--retry-request',state['requestId']]
    try:
        host.orca(*args)
    except host.CreatePending as error:
        if error.request and not replay:
            state['requestId']=error.request
            create_checkpoint(item,record,state,'create-pending')
        raise
    except FileNotFoundError:
        if replay:
            raise ValueError('creationUncertain') from None
        state['creating']=False
        create_checkpoint(item,record,state,'create-stopped')
        raise
    except host.CreateStopped:
        # The local adapter may fail before sending. subprocess.TimeoutExpired
        # and lost Orca responses are deliberately left unresolved.
        state['creating']=False
        create_checkpoint(item,record,state,'create-stopped')
        if not replay:
            raise
    else:
        # A successful response without a visible instance still needs
        # reconciliation. Only a terminal refusal can release an empty claim.
        create_checkpoint(item,record,state,'create-returned')


def attach(item,record,state,trees,op):
    branch=state['branch']
    tree=matching(trees,branch)
    if not tree and op=='create' and 'instance' not in state:
        require(not state.get('intent') or state.get('creating') is False,'creationUncertain')
        state.update(intent=state.get('intent') or uid('factory'),owned=True,creating=False)
        state.pop('requestId',None)
        vacant(state)
        checkpoint(item,record,state,'intent')
        state['creating']=True
        checkpoint(item,record,state,'create-dispatched')
        create_request(item,record,state)
        tree=matching(host.worktrees(state['repo']),branch)
    require(tree and not tree['main'] and not tree['archived'] and tree['instance'],'treeMissing')
    require(not tree['occupied'],'treeBusy')
    unclaimed(state,tree)
    if state.get('owned'):
        require(tree['comment']==state['intent'],'registryConflict')
        state['creating']=False
    else:
        require(op=='adopt' or state.get('instance'),'registryConflict')
        if op=='adopt' and 'instance' not in state:
            state['linkedComment']=digest(tree['comment'])
        require('linkedComment' not in state or state['linkedComment']==digest(tree['comment']),'registryConflict')
    require(tree['instance']==state.get('instance',tree['instance']) and tree['id']==state.get('tree',tree['id']) and
            tree['path']==state.get('workspace',tree['path']),'registryConflict')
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
        if state.get('synced'):
            git(tmp,'merge-base','--is-ancestor',state['synced'],tip)
        verify_merge_base(tmp,state,proof,tip)
        parents=git(tmp,'show','-s','--format=%P',sha).split()
        tree=git(tmp,'rev-parse',sha+'^{tree}')
        require(parents in ([state['base']],[state['base'],proof['head']]) and
                tree==git(root,'rev-parse',proof['head']+'^{tree}'),'mergeMissing')
    return dict(commit=sha,parents=parents,tree=tree)


def verify_merge_base(repo,state,proof,tip):
    # The PR may report the original base or the target branch after merge.
    base=proof['base']
    if base!=state['base']:
        require(re.fullmatch('[0-9a-f]{40}',base),'staleReview')
        git(repo,'merge-base','--is-ancestor',proof['merge'],base)
        git(repo,'merge-base','--is-ancestor',base,tip)


def verify_upstream(state,tip):
    require(host.default_branch(Path(state['path']),state['repository'])==state['default'],'upstreamChanged')
    require(remote(state['repository'],state['default'])[0]==tip,'baselineChanged')


def confirm_proof(state,proof,tip):
    current=hosted(task(state['task']),state,state['pr'])
    keys=('pr','head','base','merge','reviewers','reviewIds','checks','statuses')
    require(all(current[k]==proof[k] for k in keys),'staleReview')
    verify_upstream(state,tip)


def delivery_changed(item,files):
    folder=meta(item['project'])/'releases'/item['id']/item['head']
    notes=folder/'notes.json'
    patch=folder/'change.patch'
    try:
        return (any(p.resolve()!=p or not p.is_file() for p in (notes,patch)) or
                digest(notes)!=files['notes'] or digest(patch)!=read(notes)['patch'])
    except (OSError,ValueError,KeyError,TypeError):
        return True


def recover_delivery(item,state,record,main,tree,tip,proof,result,clone):
    # Re-establish a verified observation, never a registration grant. The
    # candidate must pass a new independent verification before it can be signed.
    root=Path(state['path'])
    t=item['id']
    require(state.get('original') and not state.get('released'),'mergeMissing')
    prior=state.get('merged') or state.get('recovery',{}).get('merge')
    require(not prior or prior==result,'mergeMissing')
    candidate_scope(item,merged=result['commit'])
    primary=Checkout(root,state['default'],tip)
    managed=Checkout(clone,state['default'],result['commit'])
    feature=Checkout(tree['path'],state['branch'],item['head'])

    def confirm_recovery():
        confirm_proof(state,proof,tip)
        check_targets(state,main,tree)
        for target in (primary,managed,feature):
            target.verify(target.old)
            require(clean_tree(target.path,True)==target.old,'baselineChanged')
        require(git(clone,'config','--local','--get','factory.source')==str(root),'upstreamChanged')
        require(git(clone,'show','-s','--format=%P','HEAD').split()==result['parents'] and
                git(clone,'rev-parse','HEAD^{tree}')==result['tree']==git(clone,'rev-parse',item['head']+'^{tree}'),'mergeMissing')
        git(root,'merge-base','--is-ancestor',result['commit'],tip)

    confirm_recovery()
    with transaction() as db:
        require(task(t,db)['version']==item['version'] and managed_state(item,db)==state,'staleReview')
        last=rows('SELECT id FROM evidence WHERE task=? AND attempt=? AND revision=? ORDER BY at DESC,rowid DESC LIMIT 1',
                  t,item['attempt'],item['head'],db=db)
        require(last,'staleReview')
        recovery=state.get('recovery')
        if not recovery or last_delivery(item,db).get('recovery')==recovery['previousEvidence']:
            folder=meta(item['project'])/'releases'/t/item['head']
            state['recovery']=dict(merge=result,previousEvidence=last[0]['id'],originals=delivery_snapshot(folder))
        supersede_handoff(db,item)
        audit(db,'portfolio','ade.recovery',item['project'],t,state)
    save(record,state)
    require(verify(item,delivery_guard=confirm_recovery)['result']=='PASS','staleReview')
    confirm_recovery()


def synchronize(item,state,record,main,tree,tip,proof,result,clone,local,files):
    root=Path(state['path'])
    t=item['id']
    require(state.get('original') or state.get('checks'),'staleReview')
    if state.get('merged'):
        require(state['merged']==result,'mergeMissing')
    scope=handoff_scope(state,proof,files)
    if state.get('recovery') or not approved_handoff(item,state,scope,active=True):
        scope=reconfirmation_scope(item,state,proof,files,result)
        receipt={}
        pending=approval(item,'reconfirm',scope,receipt)
        if pending:
            return pending
        state['handoff']=receipt
    require(not main['occupied'] and local==clean_tree(root,ignored=True),'treeBusy')
    require(clean_tree(clone,ignored=True) in (item['base'],result['commit']),'baselineChanged')
    primary=Checkout(root,state['default'],local)
    managed=Checkout(clone,state['default'],git(clone,'rev-parse','HEAD'))
    feature=Checkout(tree['path'],state['branch'],item['head'])

    from orchestrator.closure import binding, request_bound
    snapshot=read(record)
    tracking='refs/remotes/origin/'+state['default']
    primary.tracking=(tracking,git(root,'rev-parse',tracking))
    expected={primary:local,managed:managed.old}

    def confirm(db,staged=False):
        confirm_proof(state,proof,tip)
        check_targets(state,main,tree)
        feature.verify(item['head'])
        require(clean_tree(feature.path,True)==item['head'],'dirtyTree')
        require(git(clone,'config','--local','--get','factory.source')==str(root),'registryConflict')
        require(task(t,db)['version']==item['version'] and read(record)==snapshot==managed_state(item,db),'staleReview')
        for target,revision in expected.items():
            target.verify(revision)
        # While the managed index is staged its HEAD still denotes the old
        # commit. Rehash the frozen artifacts without accepting a dirty gate.
        report=files['paths'] if staged else gates(t,merged=expected[managed],db=db)
        require(files==artifacts(item,report) and approved_handoff(item,state,scope,db,active=True),'staleReview')
        return report

    def advance(target,revision,db):
        target.guard=lambda staged=False:confirm(db,staged and target is managed)
        fast_forward(target,revision)
        target.verify(revision)
        expected[target]=revision

    try:
        with transaction() as db:
            confirm(db)
            # Fetch objects without moving any tracking ref on a rejected write.
            git(root,'fetch','--no-tags','--no-recurse-submodules','--no-write-fetch-head','--refmap=','origin',tip)
            git(root,'merge-base','--is-ancestor',primary.tracking[1],tip)
            require(local==clean_tree(root,True),'baselineChanged')
            confirm(db)
            advance(primary,tip,db)
            confirm(db)
            git(clone,'fetch','--no-tags','--no-recurse-submodules','--no-write-fetch-head',str(root),result['commit'])
            confirm(db)
            advance(managed,result['commit'],db)
            require(clean_tree(root,True)==tip and clean_tree(clone,True)==result['commit'],'dirtyTree')
            completed=dict(state,**files,checks=proof,merged=result,synced=tip,primaryInstance=main['instance'])
            completed.pop('recovery',None)
            report=confirm(db)
            bound=binding(item,report,db,completed)
            require(approved_handoff(item,state,scope,db,active=True),'staleReview')
            if managed_state(item,db)!=completed:
                audit(db,'portfolio','ade.sync',item['project'],t,completed)
            receipt=request_bound(db,item,bound)
    except Exception:
        committed=managed_state(item)
        if committed.get('synced')==tip and committed.get('handoff')==state.get('handoff') and not committed.get('recovery'):
            raise
        # Git commits survive a SQLite rollback. Keep observed positions apart
        # from the last successful handoff so a retry can verify both again.
        progress={}
        for key,target,goal in [('primary',primary,tip),('managed',managed,result['commit'])]:
            actual=git(target.path,'rev-parse',target.ref)
            progress[key]=dict(ref=target.ref,before=target.old,actual=actual,target=goal)
            if actual==target.old and git(target.path,'diff','--cached','--name-only',actual,'--'):
                progress[key]['indexPending']=True
        if any(part['before']!=part['actual'] or part.get('indexPending') for part in progress.values()):
            with transaction() as db:
                audit(db,'portfolio','ade.sync-partial',item['project'],t,
                      dict(positions=progress,merge=result,handoff=state['handoff'],checks=scope['checks'],
                           deliveryMissing=delivery_changed(item,files)))
        raise
    if snapshot!=completed:
        save(record,clean(completed))
    return dict(completed,recordApproval=receipt)


class Checkout:
    """A specific Git worktree, its backing repository and the expected local ref."""
    def __init__(self,path,branch,old):
        self.path=Path(path)
        self.ref='refs/heads/'+branch
        self.old=old
        self.guard=None
        self.tracking=None
        self.receipt=None
        self.identity=self.identify()
        self.verify(old)

    def message(self):
        return 'Software Factory fast-forward'+(' '+self.receipt if self.receipt else '')

    def identify(self):
        tree=Path(git(self.path,'rev-parse','--absolute-git-dir'))
        common=Path(git(self.path,'rev-parse','--path-format=absolute','--git-common-dir'))
        identity={}
        for name,path in [('worktree',self.path),('gitdir',tree),('common',common)]:
            info=path.stat()
            identity[name]=(str(path),info.st_dev,info.st_ino)
        if tree!=common:
            # A remove/add can reuse both directory inodes. Git creates this
            # link to the common repository once per linked worktree.
            marker=(tree/'commondir').lstat()
            require(stat.S_ISREG(marker.st_mode),'registryConflict')
            identity['commondir']=(marker.st_dev,marker.st_ino,marker.st_ctime_ns)
        return identity

    def verify(self,expected):
        require(self.identify()==self.identity and self.path.resolve()==self.path,'registryConflict')
        require(git(self.path,'symbolic-ref','--no-recurse','HEAD')==self.ref,'upstreamChanged')
        require(git(self.path,'rev-parse',self.ref)==expected==git(self.path,'rev-parse','HEAD'),'baselineChanged')


def apply_tree(path,old,new,guard=None):
    # read-tree may silently replace ignored files. Indexed patches check
    # additions against the filesystem even when the path is ignored.
    with tempfile.TemporaryDirectory() as folder:
        patch=Path(folder)/'tree.patch'
        git(path,'diff','--binary','--full-index','--no-renames','--no-ext-diff','--no-textconv',
            '--no-color','--src-prefix=a/','--dst-prefix=b/','--ignore-submodules=none',
            '--output='+str(patch),old,new,'--')
        if guard:
            guard()
        git(path,'apply','--index','--binary','--whitespace=nowarn','--allow-empty',str(patch))


def fast_forward(target,commit):
    # A prepared update to the checked-out ref locks its referent and HEAD together.
    # Never ask merge to implicitly follow a possibly different current branch.
    path=target.path
    old=target.old
    git(path,'merge-base','--is-ancestor',old,commit)
    require(clean_tree(path,True)==old,'baselineChanged')
    target.verify(old)
    if old==commit and (not target.tracking or target.tracking[1]==commit):
        return
    command,env=git_command(path,'update-ref','--no-deref','--stdin','--create-reflog','-m',target.message())
    with subprocess.Popen(command,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL,text=True) as proc:
        try:
            proc.stdin.write(f'start\nupdate {target.ref} {commit} {old}\n')
            if target.tracking and target.tracking[1]!=commit:
                ref,previous=target.tracking
                proc.stdin.write(f'update {ref} {commit} {previous}\n')
            proc.stdin.write('prepare\n')
            proc.stdin.flush()
            require(proc.stdout.readline()=='start: ok\n' and proc.stdout.readline()=='prepare: ok\n','treeBusy')
            target.verify(old)
            # Only the fast-forward writer needs a fresh stat cache for
            # git apply --index, including after a checkout was copied.
            require(clean_tree(path,True,refresh_stat=old!=commit)==old,'baselineChanged')
            if old!=commit:
                apply_tree(path,old,commit,target.guard)
            target.verify(old)
            if target.guard:
                target.guard(staged=old!=commit)
            target.verify(old)
            require(not git(path,'diff','--cached','--name-only',commit,'--') and
                    not git(path,'diff','--name-only'),'dirtyTree')
            output,_=proc.communicate('commit\n',timeout=30)
            require(proc.returncode==0 and output=='commit: ok\n','baselineChanged')
        finally:
            # A prepared ref transaction cannot own the shared index or files.
            # Abort only the refs. A reverse patch could undo another writer.
            if proc.poll() is None:
                proc.stdin.close()  # EOF aborts the prepared transaction and releases Git locks.
    require(clean_tree(path,True)==commit,'dirtyTree')
    target.verify(commit)


def target_identity(state):
    root=Path(state['path'])
    require(host.registration(root)['repo']==state['repo'] and host.origin(root)==state['repository'],'remoteIdentity')
    current=host.worktrees(state['repo'])
    main=matching(current,state['default'])
    tree=matching(current,state['branch'])
    require(main and main['main'] and not main['archived'] and main['path']==str(root) and main['instance']==state['primaryInstance'] and
            main['id']==state.get('primaryTree',main['id']) and
            tree and not tree['main'] and not tree['archived'] and tree['instance']==state['instance'] and
            tree['id']==state['tree'] and tree['path']==state['workspace'] and
            (not state.get('owned') or tree['comment']==state['intent']) and
            ('linkedComment' not in state or digest(tree['comment'])==state['linkedComment']),'registryConflict')
    require(not main['active'] and not tree['active'],'treeBusy')
    require(git(root,'symbolic-ref','HEAD')=='refs/heads/'+state['default'] and
            git(root,'rev-parse','--abbrev-ref','@{upstream}')=='origin/'+state['default'],'upstreamChanged')
    return main,tree


def verify_local_targets(state,clone,revision,primary):
    """Re-read local facts after the last host call, without another network round trip."""
    root=Path(state['path'])
    feature=Path(state['workspace'])
    clone=Path(clone)
    require(clone==ROOT/'examples'/state['project'] and
            git(clone,'config','--local','--get','factory.source')==str(root) and
            host.origin(root)==state['repository'],'registryConflict')
    upstream=git(feature,'for-each-ref','--format=%(upstream:short)','refs/heads/'+state['branch'])
    require(not upstream or upstream=='origin/'+state['branch'],'upstreamChanged')
    require(git(root,'rev-parse','--abbrev-ref','@{upstream}')=='origin/'+state['default'],'upstreamChanged')
    identities=[]
    for path,branch,expected,common in ((root,state['default'],primary,root),
                                        (clone,state['default'],revision,clone),
                                        (feature,state['branch'],state['candidate'],root)):
        head=clean_tree(path,True)
        require(head==expected,'upstreamChanged')
        checkout=Checkout(path,branch,head)
        require(checkout.identity['common'][0]==str(common/'.git'),'registryConflict')
        identities.append(checkout.identity)
    return identities


def completed_position(state,clone,tip,db=None):
    """Only a committed project write can advance the managed copy after DONE."""
    records=rows("""SELECT action,details FROM audit_logs WHERE project=? AND
        (action='ade.sync' OR (action='ade.refresh' AND
         json_extract(details,'$.previous')!=json_extract(details,'$.base')))
        ORDER BY id DESC LIMIT 1""",state['project'],db=db)
    require(records,'mergeMissing')
    entry=records[0]
    receipt=json.loads(entry['details'])
    require(receipt['project']==state['project'],'registryConflict')
    if entry['action']=='ade.sync':
        require(all(receipt[key]==state[key] for key in ('path','repository','repo','default','primaryInstance')),'registryConflict')
        revision=receipt['merged']['commit']
    else:
        # Older refreshes recorded the project and branch only. Verify the
        # registered source on the live clone for both receipt formats.
        require(receipt['branch']==state['default'] and receipt.get('source',state['path'])==state['path'],'registryConflict')
        revision=receipt['base']
        git(clone,'merge-base','--is-ancestor',receipt['previous'],revision)
    root=Path(state['path'])
    git(root,'merge-base','--is-ancestor',state['synced'],tip)
    git(root,'merge-base','--is-ancestor',state['merged']['commit'],revision)
    git(root,'merge-base','--is-ancestor',revision,tip)
    identities=verify_local_targets(state,clone,revision,tip)
    return dict(synced=tip,managedRevision=revision,checkouts=identities)


def final_targets(state,*,writing):
    """After all remote reads, check the host, then only local facts and grants."""
    main,tree=target_identity(state)
    require(not tree['children'],'treeBusy')
    if writing:
        require(not main['occupied'] and not tree['occupied'],'treeBusy')
    unclaimed(state,tree)


def check_targets(state,main,tree):
    primary,feature=target_identity(state)
    require(not primary['occupied'] and not feature['occupied'] and primary==main and feature==tree,'treeBusy')


def retire_cleanup(db,item,*,publish=True):
    changed=db.execute("""UPDATE decisions SET status='SUPERSEDED' WHERE project=? AND task=?
        AND operation='policy' AND status IN ('PENDING','DEFERRED') AND
        (target LIKE 'ade:archive:%' OR target LIKE 'ade:remove:%' OR target LIKE 'ade:remote-delete:%')""",
        (item['project'],item['id']))
    if changed.rowcount and publish:
        db.after_commit.append(lambda:reconcile_pending(item['project'],item['id']))


def cleanup_scope(item,state,action,db=None,*,writing=False):
    require(item['status']=='DONE' and not state.get('removed') and not state.get('released'),'staleReview')
    clone=project(item['project'],db)['root']
    scope=dict(state)
    scope.pop('removing',None)
    confirm_proof(state,state['checks'],state['synced'])
    if action=='archive':
        require(not state.get('archived'),'staleReview')
    else:
        require(state.get('owned') and state.get('archived'),'branchProtected')
        pushed,protected=remote(state['repository'],state['branch'])
        require(protected is False and pushed==state['candidate'],'unpublished')
        scope.update(upstream=pushed,workspaceOnly=True)
    final_targets(state,writing=writing)
    require(not dependencies(item),'treeBusy')
    if action!='archive':
        require(pushed==git(state['workspace'],'rev-parse','@{upstream}'),'unpublished')
    position=completed_position(state,clone,state['synced'],db)
    # Bind preview, owner decision and final execution to the live checkouts.
    # A new preview can authorize a replacement without rewriting the sync receipt.
    scope['checkouts']=position.pop('checkouts')
    require(all(state.get(k)==v for k,v in position.items()),'staleReview')
    require(all(state[k]==v for k,v in artifacts(item,state['paths']).items()),'staleReview')
    return scope


def confirm_removed(state,trees):
    require(not any(r['instance']==state['instance'] or r['id']==state['tree'] or
                    r['path']==state['workspace'] or r['branch']==state['branch'] for r in trees),'hostScope')
    folder=Path(state['workspace'])
    require(not folder.exists() and not folder.is_symlink() and
            git(state['path'],'rev-parse','refs/heads/'+state['branch'])==state['candidate'],'hostScope')


def vacant(state):
    branch=state['branch']
    root=Path(state['path'])
    require(not git(root,'branch','--list',branch) and not git(root,'branch','-r','--list','origin/'+branch),'registryConflict')
    require('branch refs/heads/'+branch not in git(root,'worktree','list','--porcelain').splitlines(),'registryConflict')
    require(not host.github(state['repository'],'/git/matching-refs/heads/'+quote(branch,safe='/')),'registryConflict')
    trees=host.worktrees(state['repo'])
    require(not matching(trees,branch) and not any(r['comment']==state['intent'] for r in trees),'registryConflict')
    unclaimed(state,dict(instance='pending'))


def release_scope(item,state,op,tree,head,upstream,tip):
    root=Path(state['path'])
    require(not dependencies(item) and not rows("SELECT 1 FROM agent_instances WHERE task=? AND state='RUNNING'",item['id'])
            and not rows('SELECT 1 FROM task_locks WHERE task=?',item['id']),'treeBusy')
    scope=dict(state,status=item['status'],version=item['version'],current=head,upstream=upstream,tip=tip,releaseClaimOnly=True)
    if tree is None:
        require(not any(k in state for k in ('instance','workspace','tree','merged','synced','pr','handoff')),'treeMissing')
        if state.get('localOnly'):
            require(op=='withdraw' and not state.get('owned') and not state.get('intent'),'treeMissing')
            require(not rows("SELECT id FROM audit_logs WHERE task=? AND action LIKE 'ade.%'",item['id']),'registryConflict')
        else:
            require(state.get('owned') and state.get('intent'),'treeMissing')
            require(state.get('creating') is False,'creationUncertain')
            vacant(state)
        if op=='withdraw':
            require(item['status']=='READY_FOR_HANDOFF','staleReview')
            clone=Path(project(item['project'])['root'])
            require(clone==ROOT/'examples'/item['project'] and git(clone,'config','--local','--get','factory.source')==str(root),'projectPath')
            require(state['default']==git(root,'branch','--show-current')==git(clone,'branch','--show-current'),'upstreamChanged')
            require(clean_tree(clone,True)==item['base']!=tip==clean_tree(root),'baselineChanged')
            git(root,'merge-base','--is-ancestor',item['base'],tip)
            require(item['head'] not in git(root,'rev-list',item['base']+'..'+tip).splitlines(),'mergeMissing')
            if not state.get('localOnly'):
                main=matching(host.worktrees(state['repo']),state['default'])
                require(main and main['instance']==state['primaryInstance'] and not main['occupied'],'treeBusy')
                require(host.registration(root)['repo']==state['repo'] and host.origin(root)==state['repository'] and
                        remote(state['repository'],state['default'])[0]==tip==git(root,'rev-parse','@{upstream}'),'upstreamChanged')
            scope.update(candidate=item['head'],contract=digest(item['contract']),localEvidence=artifacts(item,gates(item['id'])))
        else:
            require(op=='abandon' and item['status'] in ('CANCELLED','FAILED'),'treeMissing')
        return scope
    require(not tree['children'] and not tree['occupied'],'treeBusy')
    require(host.registration(root)['repo']==state['repo'] and host.origin(root)==state['repository'],'remoteIdentity')
    if upstream:
        pushed,protected=remote(state['repository'],state['branch'])
        require(not protected and head==pushed==git(tree['path'],'rev-parse','@{upstream}'),'unpublished')
    else:
        require(head==item['base'] and not host.github(state['repository'],
                '/git/matching-refs/heads/'+quote(state['branch'],safe='/')),'unpublished')
    if op=='withdraw':
        require(item['status']=='READY_FOR_HANDOFF' and not state.get('merged') and not state.get('recovery'),'staleReview')
        require(tip!=item['base'] and clean_tree(root,True)==tip==git(root,'rev-parse','@{upstream}'),'baselineChanged')
        main=matching(host.worktrees(state['repo']),state['default'])
        require(main and main['main'] and main['path']==str(root) and not main['occupied'],'treeBusy')
        scope['primary']=main['instance']
        require(git(root,'branch','--show-current')==state['default'],'upstreamChanged')
        git(root,'merge-base','--is-ancestor',item['base'],tip)
        require(head in (item['base'],item['head']),'staleReview')
        if head==item['head']:
            require(not git(root,'branch','--contains',head,'--list',state['default']),'mergeMissing')
        if state.get('pr'):
            status=host.pull_status(state['repository'],state['pr'],state['branch'],state['default'],item['head'])
            require(status['merged'] is False and status['state'] in ('open','closed'),'mergeMissing')
            scope['pull']=status
        elif upstream:
            # A published candidate can already have a squash merge even if no
            # PR number was saved before the default branch moved.
            scope['pulls']=host.unmerged_pulls(state['repository'],state['branch'],state['default'],head)
        scope['localEvidence']=artifacts(item,gates(item['id']))
    elif state.get('merged') or state.get('recovery'):
        require(item['status'] in ('MERGE_BLOCKED','NEEDS_CHANGES','CANCELLED','BLOCKED','FAILED') and
                head==item['head']==state['candidate'],'staleReview')
        require(git(root,'rev-parse','refs/heads/'+state['default'])==tip,'baselineChanged')
        observed=state.get('merged') or state['recovery']['merge']
        git(root,'merge-base','--is-ancestor',observed['commit'],tip)
        scope['latest']={table:rows('SELECT id,result FROM '+table+' WHERE task=? ORDER BY at DESC,rowid DESC LIMIT 1',item['id'])
                         for table in ('reviews','evidence')}
    else:
        require(item['status'] in ('CANCELLED','FAILED'),'staleReview')
    require(remote(state['repository'],state['default'])[0]==tip,'baselineChanged')
    require(matching(host.worktrees(state['repo']),state['branch'])==tree and
            git(tree['path'],'branch','--show-current')==state['branch'] and
            clean_tree(Path(tree['path']),True)==head,'treeBusy')
    unclaimed(state,tree)
    return scope


def release_claim(item,record,state,op,tree,head,upstream,tip):
    scope=release_scope(item,state,op,tree,head,upstream,tip)
    receipt={}
    pending=approval(item,op,scope,receipt)
    if pending:
        return pending
    with transaction() as db:
        t=item['id']
        require(task(t,db)['version']==item['version'] and scope==release_scope(item,state,op,tree,head,upstream,tip),'staleReview')
        target='ade:'+op+':'+state['branch']
        require(approval_id(db,item['project'],t,'policy',target,digest(scope))==receipt['decision'],'staleReview')
        if item['status'] not in ('CANCELLED','FAILED'):
            from scheduler.queueing import transition
            transition(db,t,'CANCELLED','portfolio','保留分支、工件与已有合并事实，解除认领',receipt)
        db.execute("UPDATE decisions SET status='SUPERSEDED' WHERE task=? AND status IN ('PENDING','DEFERRED') AND (target LIKE 'ade:%' OR target LIKE 'record-merge:%')",(t,))
        state.update(released=True,archived=True,release=receipt)
        audit(db,'portfolio','ade.'+op,item['project'],t,state)
    # The committed audit entry is authoritative if the process stops before this cache write.
    save(record,clean(state))
    reconcile_pending(item['project'],item['id'])
    return state


def refresh_idle(p,db):
    require(not rows("SELECT id FROM tasks WHERE project=? AND status NOT IN ('CANCELLED','FAILED','DONE')",p,db=db)
            and not rows("SELECT id FROM flows WHERE project=? AND status!='DONE'",p,db=db)
            and not rows('SELECT task FROM task_locks WHERE project=?',p,db=db)
            and not rows("SELECT id FROM agent_instances WHERE project=? AND state='RUNNING'",p,db=db),'activeWork')


def refresh(params):
    p=params['project']
    source=Path(params['path'])
    with transaction() as db:
        info=project(p,db)
        clone=Path(info['root'])
        require(clone==ROOT/'examples'/p and clone.resolve()==clone and info['status']!='ARCHIVED','projectPath')
        require(source.is_absolute() and source.resolve()==source and
                git(clone,'config','--local','--get','factory.source')==str(source),'projectPath')
        branch=git(clone,'branch','--show-current')
        require(branch and git(source,'branch','--show-current')==branch,'upstreamChanged')
        old=clean_tree(clone,True)
        tip=git(source,'rev-parse','HEAD')
        result=dict(project=p,branch=branch,previous=old,base=tip)
        pending=refresh_intent(p,db)
        if not pending and old==tip:
            audit(db,'portfolio','ade.refresh',p,details=dict(result,source=str(source)))
            return result
        refresh_idle(p,db)
        require(clean_tree(source)==tip,'baselineChanged')
        original=Checkout(source,branch,tip)
        target=Checkout(clone,branch,old)
        scope=dict(project=p,source=str(source),branch=branch,sourceIdentity=digest(original.identity),
                   managedIdentity=digest(target.identity))
        if pending:
            require(all(pending[k]==v for k,v in scope.items()),'registryConflict')
            require(old in (pending['previous'],pending['base']),'baselineChanged')
            if old==pending['base']:
                # Only the ref transaction that moved the checkout can supply
                # this receipt. An intent or matching HEAD alone is insufficient.
                target.receipt=pending['receipt']
                verify_refresh(target,pending)
                git(source,'merge-base','--is-ancestor',old,tip)
                original.verify(tip)
                require(git(clone,'config','--local','--get','factory.source')==str(source),'registryConflict')
                audit(db,'portfolio','ade.refresh',p,details=pending)
                if old==tip:
                    return dict(result,previous=pending['previous'])
            elif old==tip:
                # The source returned to the initial position before any write.
                audit(db,'portfolio','ade.refresh',p,details=dict(result,source=str(source)))
                return result
        git(clone,'-c','protocol.allow=never','-c','protocol.file.allow=always','fetch','--no-tags',
            '--no-recurse-submodules','--no-write-fetch-head',str(source),tip)
        original.verify(tip)
        target.verify(old)
        git(clone,'merge-base','--is-ancestor',old,tip)
        target.receipt=uid('refresh')
        intent=dict(scope,previous=old,base=tip,receipt=target.receipt)
        audit(db,'portfolio','ade.refresh-intent',p,details=intent)

    # Keep the project idle across the durable intent and the Git write. A
    # failed database commit leaves the intent available to a new process.
    with transaction() as db:
        require(refresh_intent(p,db)==intent and project(p,db)==info,'registryConflict')
        refresh_idle(p,db)
        def guard(staged=False):
            original.verify(tip)
            require(clean_tree(source)==tip and git(clone,'config','--local','--get','factory.source')==str(source),'baselineChanged')
        target.guard=guard
        guard()
        fast_forward(target,tip)
        guard()
        verify_refresh(target,intent)
        audit(db,'portfolio','ade.refresh',p,details=intent)
    return result


def verify_refresh(target,intent):
    revision=intent['base']
    target.verify(revision)
    require(clean_tree(target.path,True)==revision,'dirtyTree')
    git(target.path,'merge-base','--is-ancestor',intent['previous'],revision)
    log=git(target.path,'reflog','show','-1','--format=%H %gs',target.ref)
    require(log==revision+' '+target.message(),'baselineChanged: refresh receipt mismatch')


def operate(op,params):
    if op=='inventory':
        return host.inventory()
    if op in ('register','inspect'):
        row=host.registration(params['path'],allow_add=op=='register')
        return dict(row,default=host.default_branch(row['path'],host.origin(row['path'])),worktrees=host.worktrees(row['repo']))
    require(op in ('refresh','create','adopt','resume','prepare','submit','review','merge','sync','archive','preview','remove','remote-delete','withdraw','abandon','history'),'unknown')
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
    root=Path(git(clone,'config','--local','--get','factory.source'))
    record=meta(item['project'])/'tasks'/(t+'.ade.json')
    require(record.resolve()==record,'projectPath')
    state=managed_state(item)
    require(state or not record.exists(),'registryConflict')
    if state and op!='review':
        try:
            cached=read(record)
        except (FileNotFoundError,json.JSONDecodeError):
            cached=None
        if cached!=state:
            save(record,clean(state))
    if op!='review':
        reconcile_pending(item['project'],t)
    if state.get('localOnly'):
        require(op=='withdraw' and state.get('released') and state['task']==t and state['path']==str(root),'treeMissing')
        return state
    if op=='withdraw' and not state:
        default=git(clone,'branch','--show-current')
        require(default,'upstreamChanged')
        state=dict(task=t,project=item['project'],path=str(root),base=item['base'],default=default,
                   branch=default,localOnly=True,owned=False)
        return release_claim(item,record,state,op,None,None,None,clean_tree(root))
    row=host.registration(root)
    repo=host.origin(root)
    default=host.default_branch(root,repo)
    branch=params.get('branch') or state.get('branch','')
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,120}',branch) and branch.casefold() not in ('main','master',default.casefold()),'branchProtected')
    git(root,'check-ref-format','--branch',branch)
    identity=dict(task=t,project=item['project'],repository=repo,path=str(root),repo=row['repo'],default=default,branch=branch,base=item['base'])
    if not state:
        require(op in ('create','adopt'),'treeMissing')
        state=dict(identity,owned=False)
    require(all(state[k]==v for k,v in identity.items()),'registryConflict')
    if state.get('released') or state.get('removed'):
        require((op==state.get('release',{}).get('operation','abandon') and state.get('released')) or (op=='remove' and state.get('removed')),'treeMissing')
        return state
    trees=host.worktrees(row['repo'])
    main=matching(trees,default)
    require(main and main['main'] and main['path']==str(root) and main['instance'],'upstreamChanged')
    require(state.get('primaryInstance',main['instance'])==main['instance'],'registryConflict')
    if 'primaryInstance' not in state:
        state['primaryTree']=main['id']
    require(main['id']==state.get('primaryTree',main['id']),'registryConflict')
    state['primaryInstance']=main['instance']
    tip,_=remote(repo,default)
    local=clean_tree(root)
    if op in ('create','adopt','resume','prepare','submit','review','merge'):
        require(not main['occupied'] and item['status'] not in ('CANCELLED','FAILED','DONE','MERGE_BLOCKED'),'treeBusy')
        require(not state.get('archived') and local==tip==item['base']==git(root,'rev-parse','@{upstream}'),'baselineChanged')
    if op=='remove' and state.get('removing') and not matching(trees,branch):
        confirm_removed(state,host.worktrees(row['repo']))
        state.update(removed=True)
        return checkpoint(item,record,state,'removed-observed')
    if op in ('create','abandon','withdraw') and state.get('creating') and not matching(trees,branch):
        create_request(item,record,state,replay=True)
        trees=host.worktrees(state['repo'])
        if op=='create' and not matching(trees,branch):
            raise ValueError('creationUncertain' if state.get('creating') else 'createStopped')
    if op in ('abandon','withdraw') and not matching(trees,branch):
        return release_claim(item,record,state,op,None,None,None,tip)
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
        target=Checkout(folder,branch,head)
        check_targets(state,main,tree)
        target.guard=lambda staged=False:check_targets(state,main,tree)
        git(folder,'-c','protocol.file.allow=always','fetch','--no-tags','--no-recurse-submodules','--no-write-fetch-head',str(clone),item['head'])
        require(clean_tree(folder,True)==head,'staleReview')
        check_targets(state,main,tree)
        require(git(root,'rev-parse','HEAD')==tip and gates(t)['result']=='PASS','staleReview')
        fast_forward(target,item['head'])
        check_targets(state,main,tree)
        target.verify(item['head'])
        return checkpoint(item,record,state,'prepared')
    if op in ('withdraw','abandon'):
        return release_claim(item,record,state,op,tree,head,upstream,tip)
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
        if op!='sync':
            files=artifacts(item,gates(t))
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
    proof=deepcopy(hosted(item,state,number))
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
        confirm_proof(state,proof,tip)
        require(files==artifacts(item,gates(t)),'staleReview')
        require(approved_handoff(item,dict(state,handoff=receipt),scope,active=True),'staleReview')
        state.update(files,checks=proof,handoff=receipt,original=receipt)
        checkpoint(item,record,state,'handoff')
        return dict(ownerAction=proof['url'],head=head,base=tip,remoteWrite=False)
    result=merged(root,state,proof,tip)
    if not done:
        require(op=='sync','mergeMissing')
        report=gates(t,merged=current)
        if current==result['commit']:
            last=rows("SELECT details FROM audit_logs WHERE task=? AND action IN ('ade.sync','ade.sync-partial','ade.recovery') ORDER BY id DESC LIMIT 1",t)
            lost=last and json.loads(last[0]['details']).get('deliveryMissing')
            if lost or report.get('deliveryInvalid') or (report['result']!='PASS' and (state.get('recovery') or delivery_changed(item,state))):
                recover_delivery(item,state,record,main,tree,tip,proof,result,clone)
                report=gates(t,merged=current)
        files=artifacts(item,report)
        return synchronize(item,state,record,main,tree,tip,proof,result,clone,local,files)
    require(state['merged']==result and local==tip,'mergeMissing')
    confirm_proof(state,proof,tip)
    check_targets(state,main,tree)
    position=completed_position(state,clone,tip)
    require(files==artifacts(item,state['paths']),'staleReview')
    changed=checks_changed(state,proof)
    if changed:
        scope=reconfirmation_scope(item,state,proof,files,result,position)
        receipt={}
        pending=approval(item,'reconfirm',scope,receipt)
        if pending:
            return pending
        confirm_proof(state,proof,tip)
        check_targets(state,main,tree)
    with transaction() as db:
        require(managed_state(item,db)==state and task(t,db)['version']==item['version'],'staleReview')
        require(position==completed_position(state,clone,tip,db) and files==artifacts(item,state['paths']),'staleReview')
        if changed:
            require(approval_id(db,item['project'],t,'policy','ade:reconfirm:'+branch,digest(scope))==receipt['decision'],'staleReview')
        supersede_handoff(db,item)
        updated=dict(state,synced=tip,managedRevision=position['managedRevision'],checks=proof)
        if updated!=state:
            event='ade.reconfirmed' if changed else 'ade.tip-refreshed'
            audit(db,'portfolio',event,item['project'],t,updated)
            retire_cleanup(db,item)
    if updated!=state:
        state=updated
        save(record,clean(state))
    if op=='sync':
        return state
    require(not dependencies(item) and not tree['children'],'treeBusy')
    if op=='archive' and state.get('archived'):
        return state
    scope=cleanup_scope(item,state,op,writing=True)
    if op=='preview':
        return dict(scope,preview=digest(scope))
    if op!='archive':
        require(params.get('preview')==digest(scope),'staleReview')
    grant={}
    pending=approval(item,op,scope,grant)
    if pending:
        return pending
    if op=='remove':
        require(host.supports_keep_branch(),'hostScope')
        selector=host.instance_selector(state['instance'])
    with transaction() as db:
        require(managed_state(item,db)==state and task(t,db)['version']==item['version'],'staleReview')
        require(scope==cleanup_scope(item,state,op,db,writing=True),'staleReview')
        require(approval_id(db,item['project'],t,'policy','ade:'+op+':'+branch,digest(scope))==grant['decision'],'staleReview')
        if op=='archive':
            state.update(archived=True)
            audit(db,'portfolio','ade.archive',item['project'],t,state)
        if op=='remove' and not state.get('removing'):
            audit(db,'portfolio','ade.remove-intent',item['project'],t,dict(state,removing=True))
    if op=='archive':
        save(record,clean(state))
        return state
    if op=='remote-delete':
        return dict(ownerAction='https://github.com/'+repo+'/branches',branch=branch,expected=head,remoteWrite=False)
    require(op=='remove','unknown')
    receipt=host.orca('worktree','rm','--worktree',selector)
    require(receipt.get('branchDeleted') is False,'hostScope')
    confirm_removed(state,host.worktrees(row['repo']))
    state.update(removed=True)
    return checkpoint(item,record,state,op)
