import json
import os
import stat
import re
import sys
import time
from core import ROOT, audit, clean, config, digest, encode, managed_state, meta, one, project, read, require, rows, save, task, transaction, uid


RISK={'production':'生产|部署|production|deploy','payment':'支付|资金|payment|billing','auth':'认证|登录|鉴权|login|auth|密码','permissions':'权限|permission|提权','migration':'迁移|迁库|migration|drop table','sensitive':'敏感|隐私|个人数据|凭据|凭证|secret','external':'对外|发送邮件|远程|推送|publish|remote|push|send mail','cost':'付费|购买|高成本|购买服务','policy':'门禁|组织规则|核心策略','dependency':'升级依赖|新增依赖|install dependency'}


def protection(contract):
    text=encode([contract.get(key) for key in ('goal','title','allowed_paths','operation','outcome')])
    for key,pattern in RISK.items():
        if re.search(pattern,text,re.I):
            return key
    operation=contract.get('operation','local')
    if operation!='local':
        require(operation in config('permissions.yaml')['approval'],'未知操作')
        return operation
    if contract['risk']!='low' or contract.get('approval_required'):
        return 'policy'


def supersede_handoff(db,item,keep=None,*,publish=True,retain_done=False):
    """Retire requests in the transaction that changes the handoff or its phase."""
    target,summary=keep or ('','')
    done_version=item['version'] if retain_done and item['status']=='DONE' else None
    changed=db.execute("""UPDATE decisions SET status='SUPERSEDED'
        WHERE project=? AND task=? AND operation='policy'
        AND (target LIKE 'record-merge:%' OR (target LIKE 'ade:reconfirm:%'
             AND (? IS NULL OR json_extract(details,'$.scope.doneVersion') IS NOT ?)))
        AND status IN ('PENDING','DEFERRED') AND (target!=? OR digest!=?)""",
        (item['project'],item['id'],done_version,done_version,target,summary))
    if changed.rowcount and publish:
        db.after_commit.append(lambda:reconcile_pending(item['project'],item['id']))


def reconcile_pending(p,t):
    # Serialize cache repair with decisions for this site. Quarantine only
    # recognizable legacy requests for this exact task, preserving their bytes.
    folder=ROOT/'decision-center/pending'
    require(folder.resolve()==folder,'projectPath')
    with transaction() as db:
        if t:
            item=task(t,db)
            if item['project']==p and item['status']!='READY_FOR_HANDOFF':
                supersede_handoff(db,item,publish=False,retain_done=True)
                if item['status']=='DONE' and managed_state(item,db).get('removed'):
                    from lifecycle import retire_cleanup
                    retire_cleanup(db,item,publish=False)
        records={row['id']:row for row in rows('SELECT id,status,details FROM decisions WHERE project IS ? AND task IS ?',p,t,db=db)}
        pending={did:json.loads(row['details']) for did,row in records.items() if row['status'] in ('PENDING','DEFERRED')}
        for path in folder.glob('D-*.json'):
            if not re.fullmatch(r'D-[a-f0-9]{16}',path.stem) or path.is_symlink() or not path.is_file():
                continue
            try:
                details=read(path)
            except (ValueError,OSError):
                continue
            scope=details.get('scope') if isinstance(details,dict) else None
            if not isinstance(scope,dict) or scope.get('project')!=p or scope.get('task')!=t:
                continue
            if path.stem in pending:
                continue
            if path.stem in records and json.loads(records[path.stem]['details'])==details:
                path.unlink(missing_ok=True)
            elif (scope.get('operation')=='policy' and str(scope.get('target','')).startswith(('record-merge:','ade:')) and
                  not rows('SELECT id FROM decisions WHERE id=?',path.stem,db=db)):
                path.rename(path.with_suffix('.orphan-'+uid('copy')))
        for did,details in pending.items():
            path=folder/(did+'.json')
            require(path.resolve()==path,'projectPath')
            try:
                cached=read(path)
            except (FileNotFoundError,json.JSONDecodeError):
                cached=None
            if cached!=details:
                if path.exists():
                    path.rename(path.with_suffix('.conflict-'+uid('copy')))
                save(path,details)


def request(db,p,t,op,target,summary,reason):
    require(op in config('permissions.yaml')['approval'],'未知授权类型')
    clean([p,t,op,target,summary,reason])
    if t:
        item=task(t,db)
        require(item['project']==p,'任务项目不一致')
    if p:
        project(p,db)
    prior=rows("SELECT id FROM decisions WHERE project IS ? AND task IS ? AND operation=? AND target=? AND digest=? AND status IN ('PENDING','DEFERRED')",p,t,op,target,summary,db=db)
    db.after_commit.append(lambda:reconcile_pending(p,t))
    if prior:
        return prior[0]['id']
    did=uid('D')
    level='L3' if op in ('production','payment','permissions','sensitive','migration') else 'L2'
    details=dict(title=f'{op} · {target}',background=reason,scope=dict(project=p,task=t,operation=op,target=target,digest=summary),options=['限时批准','拒绝','延后'],recommendation='核实目标和变更摘要后限时批准，范围有疑问时延后',reason='涉及受保护操作，需要 Human Owner 决定',cost='仅本地登记，外部费用未核定',risks=[op,'授权范围误用'],impact_if_delayed='仅阻塞关联操作',blocking=True,reversible=level!='L3')
    if t and target.startswith('ade:reconfirm:') and item['status']=='DONE':
        details['scope']['doneVersion']=item['version']
    db.execute("INSERT INTO decisions VALUES(?,?,?,?,?,?,?,?,'PENDING',NULL,NULL,NULL,NULL,?)",(did,p,t,op,target,summary,level,encode(details),time.time()))
    audit(db,'secretary','DECISION_REQUEST',p,t,dict(id=did,scope=details['scope']))
    return did


def approval_id(db,p,t,op,target,summary):
    matches=rows("SELECT id FROM decisions WHERE project IS ? AND task IS ? AND operation=? AND target=? AND digest=? AND status='APPROVED' AND approved_by='Human Owner' AND expires>? AND conditions='' ORDER BY expires DESC LIMIT 1",p,t,op,target,summary,time.time(),db=db)
    return matches[0]['id'] if matches else None


def authorized(db,p,t,op,target,summary):
    return approval_id(db,p,t,op,target,summary) is not None


def terminal_context():
    require(sys.stdin.isatty() and sys.stdout.isatty(),'仅 Human Owner 可在交互终端核实范围并确认')
    stdin,stdout=sys.stdin.fileno(),sys.stdout.fileno()
    source,sink=os.fstat(stdin),os.fstat(stdout)
    require(stat.S_ISCHR(source.st_mode) and source.st_rdev==sink.st_rdev,'输入与输出必须使用同一终端')
    require(os.tcgetpgrp(stdin)==os.getpgrp(),'确认进程须位于控制终端前台')
    require(os.getuid()==os.geteuid()==source.st_uid,'终端属主与执行账号不符')
    return dict(uid=os.getuid(),tty=os.ttyname(stdin),session=os.getsid(0),method='interactive-terminal')


def decide(did,action,minutes,conditions):
    terminal=terminal_context()
    require(0<minutes<=1440,'有效时长必须在 1–1440 分钟')
    info=one('SELECT * FROM decisions WHERE id=?',did)
    require(info['status'] in ('PENDING','DEFERRED'),'决策已处理')
    print(encode(info),action,minutes,clean(conditions))
    require(input('Human Owner 请键入操作和编号，例如 approve D-xxx > ')==action+' '+did,'确认不匹配')
    require(terminal_context()==terminal,'确认期间控制终端发生变化')
    state={'approve':'APPROVED','reject':'REJECTED','defer':'DEFERRED'}[action]
    if conditions and state=='APPROVED':
        state='CONDITIONAL'
    with transaction() as db:
        current=one('SELECT * FROM decisions WHERE id=?',did,db=db)
        require(info==current,'状态已改变')
        registration=info['target'].startswith('record-merge:')
        cleanup=info['target'].startswith(('ade:archive:','ade:remove:','ade:remote-delete:'))
        if registration or cleanup or info['target'].startswith('ade:reconfirm:'):
            item=task(info['task'],db)
            require(item['project']==info['project'] and info['operation']=='policy','staleReview')
            scope=json.loads(info['details'])['scope']
            require(all(scope[key]==info[key] for key in ('project','task','operation','target','digest')),'staleReview')
            latest=one("""SELECT id FROM decisions WHERE project=? AND task=? AND operation='policy'
                          AND target=? ORDER BY rowid DESC LIMIT 1""",item['project'],item['id'],info['target'],db=db)
            require(latest['id']==did,'staleReview')
            if registration:
                from orchestrator.closure import current_binding
                require(item['status']=='READY_FOR_HANDOFF','staleReview')
                _,target,summary=current_binding(item,db)
            elif cleanup:
                from lifecycle import cleanup_scope
                saved=managed_state(item,db)
                operation=info['target'].split(':')[1]
                target='ade:'+operation+':'+saved['branch']
                summary=digest(cleanup_scope(item,saved,operation,db))
            else:
                from lifecycle import current_reconfirmation
                target,summary=current_reconfirmation(item,db,scope)
            require((target,summary)==(info['target'],info['digest']),'staleReview')
        require(terminal_context()==terminal,'确认期间控制终端发生变化')
        now=time.time()
        db.execute('UPDATE decisions SET status=?,approved_by=?,resolved=?,expires=?,conditions=? WHERE id=?',(state,'Human Owner',now,now+60*minutes,conditions,did))
        audit(db,'Human Owner','DECISION_RESULT',info['project'],info['task'],dict(id=did,state=state,conditions=conditions,terminal=terminal,scope_digest=info['digest']))
        if state=='REJECTED' and registration:
            from scheduler.queueing import fail
            fail(db,item['id'],'主人拒绝本次交接 '+did,actor='secretary')
        result=one('SELECT * FROM decisions WHERE id=?',did,db=db)
    reconcile_pending(info['project'],info['task'])
    save(ROOT/'decision-center/history'/f'{did}-{int(now)}.json',result)
    if info['project']:
        save(meta(info['project'])/'decisions'/(did+'.json'),result)
    return result
