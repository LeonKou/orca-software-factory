"""Local Orca project registry and GitHub repository evidence."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import urlencode
from core import require, git


class CreatePending(ValueError):
    def __init__(self,request):
        super().__init__('creationUncertain')
        self.request=request


class CreateStopped(ValueError):
    pass


def create_failure(output,replay):
    # A transport timeout may leave the host working. Only explicit terminal
    # failures or a replay-only response can prove that nothing is in flight.
    try:
        error=json.loads(output).get('error',{})
        data=error.get('data') or error.get('details') or {}
        request=data.get('requestId') or error.get('requestId')
        code=error.get('code')
    except (ValueError,AttributeError):
        raise CreatePending(None) from None
    if (replay and code=='retry_not_replayable') or (not replay and (data.get('requestSent') is False or code=='invalid_argument')):
        raise CreateStopped('createStopped')
    if not isinstance(request,str) or not re.fullmatch(r'[a-fA-F0-9-]{36}',request):
        request=None
    raise CreatePending(request)


def command(*args):
    require(shutil.which(args[0]),'dependency:'+args[0])
    proc=subprocess.run(args,stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=90,
                        env=dict(os.environ,GIT_TERMINAL_PROMPT='0',GH_PROMPT_DISABLED='1'))
    if proc.returncode:
        if args[1:3]==('worktree','create'):
            create_failure(proc.stdout or proc.stderr,'--retry-request' in args)
        # Never relay command output containing credentials, headers or private URLs.
        raise ValueError('hostCommand:'+args[0]+' '+args[1])
    return json.loads(proc.stdout)


def orca(*args):
    result=command(shutil.which('orca') or 'orca-ide',*args,'--environment','local','--json')
    if not result.get('ok') and args[:2]==('worktree','create'):
        create_failure(json.dumps(result),'--retry-request' in args)
    require(result.get('ok'),'hostCommand:Orca')
    return result['result']


def github(repo,suffix='',*args):
    require(re.fullmatch(r'[\w.-]+/[\w.-]+',repo) and not set(repo.split('/')) & {'.','..'},'projectPath')
    return command('gh','api','--hostname','github.com','repos/'+repo+suffix,*args)


def origin(path):
    url=git(path,'remote','get-url','origin')
    match=re.fullmatch(r'(?:https://github[.]com/|git@github[.]com:|ssh://git@github[.]com/)([\w.-]+/[\w.-]+?)(?:[.]git)?/?',url,re.I)
    require(match and git(path,'remote','get-url','--push','origin')==url,'remoteIdentity')
    return match[1].lower()


def inventory():
    projects=orca('project','list')['projects']
    repos=orca('repo','list')['repos']
    setups=orca('project','setups','--host','local')['setups']
    result=[]
    for setup in setups:
        if setup.get('hostId')!='local' or setup.get('setupState')!='ready' or setup.get('kind')!='git':
            continue
        matches=[r for r in repos if r['id']==setup['repoId'] and r['path']==setup['path']]
        require(len(matches)==1 and any(p['id']==setup['projectId'] for p in projects),'registryConflict')
        identity=matches[0].get('gitRemoteIdentity') or {}
        result.append(dict(project=setup['projectId'],repo=setup['repoId'],path=setup['path'],
                           name=setup['displayName'],remote=identity.get('canonicalKey','').lower()))
    roots=sorted({str(Path(row['path']).parent) for row in result})
    return dict(host='local',roots=roots,projects=result)


def registration(path,allow_add=False):
    path=Path(path)
    require(path.is_absolute() and path.resolve()==path and (path/'.git').is_dir() and
            git(path,'rev-parse','--show-toplevel')==str(path),'projectPath')
    repo=origin(path)
    inventory_rows=inventory()['projects']
    matching=[row for row in inventory_rows if row['path']==str(path) or row['remote']=='github.com/'+repo or
              row['name'].casefold()==path.name.casefold() or row['project'].lower()=='github:'+repo]
    if not matching and allow_add:
        default_branch(path,repo)
        # Guard unresolved and non-Git registrations too, before touching the host.
        other=orca('project','list')['projects']
        require(not any(p['displayName'].casefold()==path.name.casefold() or p['id'].lower()=='github:'+repo for p in other),'registryConflict')
        orca('repo','add','--path',str(path),'--kind','git')
        return registration(path)
    require(len(matching)==1 and matching[0]['remote']=='github.com/'+repo and
            matching[0]['path']==str(path) and matching[0]['project'].lower()=='github:'+repo,'registryConflict')
    return matching[0]


def instance_selector(instance):
    require(isinstance(instance,str) and re.fullmatch(r'[A-Za-z0-9_-]+',instance),'hostScope')
    return 'identity:wt2:local:'+instance


def worktrees(repo_id):
    data=orca('worktree','list','--repo','id:'+repo_id,'--limit','500')
    status=orca('worktree','ps','--limit','500')
    agents=orca('agent','list')
    for group in (data,status,agents):
        require(not group.get('truncated') and 'local' in group['hostScope']['hostIds'],'hostScope')
    rows=[]
    identities=set()
    for tree in data['worktrees']:
        if tree['hostId']!='local' or tree['repoId']!=repo_id:
            continue
        identity=tree.get('identity')
        if identity is not None:
            require(identity.get('executionHostId')=='local' and identity.get('instanceId')==tree['instanceId'] and
                    'identity:'+identity['key']==instance_selector(tree['instanceId']),'hostScope')
        for key in ('id','path','instanceId'):
            require(tree[key] and (key,tree[key]) not in identities,'hostScope')
            identities.add((key,tree[key]))
        ps=[w for w in status['worktrees'] if w['worktreeId']==tree['id']]
        require(len(ps)==1 and ps[0].get('worktreeInstanceId')==tree['instanceId'] and
                ps[0]['path']==tree['path'] and ps[0]['branch']==tree['branch'],'hostScope')
        row=ps[0]
        active=bool(row['agents']) or any(a['worktreeId']==tree['id'] and a['state']!='done' for a in agents['agents'])
        occupied=bool(row['agents'] or active or row['isActive'] or row['liveTerminalCount'] or
                      row['unverifiableTerminalCount'] or row['hasAttachedPty'])
        rows.append(dict(id=tree['id'],instance=tree['instanceId'],path=tree['path'],branch=tree['branch'].removeprefix('refs/heads/'),
                         main=tree['isMainWorktree'],children=row['childWorktreeIds'],active=active,occupied=occupied,
                         comment=tree.get('comment'),archived=tree['isArchived']))
    return rows


def default_branch(root,repo):
    info=github(repo)
    require(info['full_name'].lower()==repo and not info['archived'] and origin(root)==repo,'remoteIdentity')
    branch=info['default_branch']
    git(root,'check-ref-format','--branch',branch)
    require(git(root,'branch','--show-current')==branch and
            git(root,'rev-parse','--abbrev-ref','@{upstream}')=='origin/'+branch,'upstreamChanged')
    return branch


def pull_request(repo,number,branch,default,head):
    path='/pulls/'+str(number)
    pr=github(repo,path)
    require(pr['number']==number and pr['head']['repo']['full_name'].lower()==repo==pr['base']['repo']['full_name'].lower() and
            pr['head']['ref']==branch and pr['base']['ref']==default and pr['head']['sha']==head,'staleReview')
    return pr


def pull_status(repo,number,branch,default,head):
    pr=pull_request(repo,number,branch,default,head)
    return dict(pr=number,head=head,base=pr['base']['sha'],merged=pr['merged'],state=pr['state'])


def unmerged_pulls(repo,branch,default,head):
    query=urlencode(dict(state='all',head=repo.split('/')[0]+':'+branch,base=default,per_page=100))
    pulls=github(repo,'/pulls?'+query)
    require(isinstance(pulls,list) and len(pulls)<100,'hostScope')
    matches=[]
    for pr in pulls:
        if pr['head']['sha']==head:
            status=pull_status(repo,pr['number'],branch,default,head)
            require(status['merged'] is False,'mergeMissing')
            matches.append(status)
    return matches


def reviews(repo,number,branch,default,head,required=(),comment=None):
    path='/pulls/'+str(number)
    pr=pull_request(repo,number,branch,default,head)
    require(pr['merged'] or (pr['state']=='open' and not pr['draft']),'staleReview')
    votes={}
    for page in command('gh','api','--hostname','github.com','--paginate','--slurp','repos/'+repo+path+'/reviews?per_page=100'):
        for review in page:
            # A later vote by the same login cannot hide a request for changes.
            require(review['state']!='CHANGES_REQUESTED','staleReview')
            if review['state'] in ('APPROVED','DISMISSED'):
                votes[review['user']['login']]=review
    # Preserve optional peer evidence in existing handoff receipts.
    valid=[name for name,v in votes.items() if name!=pr['user']['login'] and v['state']=='APPROVED' and v['commit_id']==head]
    runs=github(repo,'/commits/'+head+'/check-runs?per_page=100')
    statuses=github(repo,'/commits/'+head+'/status?per_page=100')
    require(runs['total_count']==len(runs['check_runs']) and statuses['total_count']==len(statuses['statuses']),'hostScope')
    require(runs['check_runs'] or statuses['statuses'],'checksMissing')
    require(all(r['head_sha']==head and r['conclusion']=='success' for r in runs['check_runs']) and
            all(s['state']=='success' for s in statuses['statuses']),'checksMissing')
    names={r.get('name') for r in runs['check_runs']} | {s.get('context') for s in statuses['statuses']}
    require(set(required)<=names,'checksMissing')
    if repo.lower()=='leonkou/orca-software-factory':
        require(any(r.get('name')=='factory-delivery' and r.get('app',{}).get('slug')=='github-actions'
                    for r in runs['check_runs']),'checksMissing')
    if comment and not valid:
        pages=command('gh','api','--hostname','github.com','--paginate','--slurp',
                      'repos/'+repo+'/issues/'+str(number)+'/comments?per_page=100')
        require(any(c['user']['login']==pr['user']['login'] and comment in c['body'].splitlines()
                    for page in pages for c in page),'reviewCommentMissing')
    return dict(pr=number,url=pr['html_url'],reviewers=sorted(valid),
                reviewIds=sorted(votes[name]['id'] for name in valid),checks=sorted(r['id'] for r in runs['check_runs']),
                statuses=sorted(s['id'] for s in statuses['statuses']),base=pr['base']['sha'],head=head,
                merge=pr['merge_commit_sha'] if pr['merged'] else None,mergeable=pr.get('mergeable_state'))


def supports_keep_branch():
    # Older servers could implicitly delete the branch on removal.
    exe=shutil.which('orca') or 'orca-ide'
    version=subprocess.run([exe,'--version'],capture_output=True,text=True,timeout=10,check=True)
    return version.stdout.strip()=='1.4.326'
