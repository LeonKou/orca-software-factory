import datetime as dt
import html
import json
from core import ROOT, config, one, project, read, rows, save, task
from native_evidence import summary, verified
from operations import ZONE
from discovery import available
from orchestrator.closure import LANES, phase


def portfolio(p=None):
    result=[]
    selected=[project(p)] if p else rows('SELECT * FROM projects ORDER BY priority,id')
    for info in selected:
        items=rows('SELECT id,status,updated,reason FROM tasks WHERE project=? ORDER BY updated DESC',info['id'])
        active=[x['id'] for x in items if x['status'] in ('IN_PROGRESS','CODE_REVIEW','VERIFYING')]
        blocked=[x['id'] for x in items if x['status'] in ('BLOCKED','PAUSED','FAILED','AWAITING_APPROVAL','MERGE_BLOCKED','HANDOFF_BLOCKED')]
        result.append(dict(json.loads(info['metadata']),capabilities=available(info),status=info['status'],level=info['level'],active_tasks=active,blocked_tasks=blocked,
            last_activity=items[0]['updated'] if items else info['created'],milestone=next((x['reason'] for x in items if x['status']!='CANCELLED'),'N/A'),
            health='需处理' if blocked else '有任务记录' if items else 'N/A'))
    return result


def project_status(p):
    info=portfolio(p)[0]
    tasks=rows('SELECT id,status,attempt,owner,head,deadline FROM tasks WHERE project=? ORDER BY updated DESC',p)
    locks=rows('SELECT task,worker,heartbeat,expires FROM task_locks WHERE project=?',p)
    return dict(info,tasks=tasks,locks=locks,stopped=bool(one('SELECT stopped FROM organizations')['stopped']))


def project_budget(p):
    project(p)
    limits=config('budgets.yaml')
    usage=rows('SELECT task,count(*) calls,sum(tokens) tokens FROM agent_instances WHERE project=? GROUP BY task',p)
    return dict(project=p,limits=limits,by_task=usage)


def metrics(since=0):
    tasks=rows('SELECT * FROM tasks WHERE created>=?',since)
    done=[x for x in tasks if x['status']=='READY_FOR_HANDOFF']
    attempts=rows('SELECT * FROM task_attempts WHERE started>=?',since)
    evidence=rows('SELECT task,attempt,result FROM evidence WHERE at>=? ORDER BY at',since)
    agents=rows('SELECT tokens,task FROM agent_instances WHERE started>=?',since)
    def average(values):
        return round(sum(values)/len(values),3) if values else 'N/A'
    first={}
    for ev in evidence:
        first.setdefault(ev['task'],ev['result'])
    known=[x['tokens'] for x in agents if x['tokens'] is not None]
    return dict(新增任务=len(tasks),本地待交接=len(done),已合并完成=sum(x['status']=='DONE' for x in tasks),
        平均交接秒=average([x['updated']-x['created'] for x in done]),平均等待秒=average([a['started']-x['created'] for x in tasks for a in attempts if a['task']==x['id'] and a['n']==1]),
        首次验收通过率=average([r=='PASS' for r in first.values()]),平均返工次数=average([max(x['attempt']-1,0) for x in tasks if x['attempt']]),
        验证失败率=average([x['result']=='FAIL' for x in evidence]),有验证记录任务占比=average([x['id'] in first for x in tasks]),
        无通过记录交接数=sum(not any(e['task']==x['id'] and e['attempt']==x['attempt'] and e['result']=='PASS' for e in evidence) for x in done),
        模型进程数=len(agents),有用量记录数=len(known),已知Token=sum(known) if known else 'N/A',费用='N/A',
        人工决策数=one('SELECT COUNT(*) n FROM decisions WHERE resolved>=?',since)['n'],
        在库资产数=one('SELECT count(*) n FROM assets')['n'],采用记录数=one('SELECT count(*) n FROM adoptions')['n'],
        交付后回退率='N/A',重复缺陷率='N/A',资源利用率='N/A',改进有效率='N/A',样本说明='不足以得出稳定结论' if len(tasks)<30 else '按本期任务统计')


def status():
    ledger=read(ROOT/'reports/organization/native.json')
    return dict(native=summary(ledger),organization=one('SELECT * FROM organizations'),mode=config('organization.yaml')['mode'],autonomy=config('autonomy.yaml'),
        projects=portfolio(),factory_version=(ROOT/'VERSION').read_text().strip(),
        tasks=[dict(x,phase=phase(x['status'])) for x in rows('SELECT project,id,status,attempt,owner,head,reason,updated FROM tasks ORDER BY updated DESC')],
        locks=rows('SELECT task,project,worker,heartbeat,expires FROM task_locks'),metrics=metrics(),
        decisions=rows("SELECT id,level,target,status,details FROM decisions WHERE status IN ('PENDING','DEFERRED') ORDER BY level DESC"))


def report(kind):
    now=dt.datetime.now(ZONE)
    today=now.replace(hour=0,minute=0,second=0,microsecond=0)
    since=(today-dt.timedelta(days=today.weekday()) if kind=='weekly-report' else today).timestamp()
    versions=rows('SELECT body FROM report_versions JOIN organizations USING(version)')
    title=json.loads(versions[0]['body'])['report_title'] if versions else '研发报告'
    data=dict(title=title,report=kind,generated=now.isoformat(),timezone='Asia/Shanghai')
    if kind=='morning-report':
        shifts=[x for x in rows('SELECT * FROM shifts ORDER BY started DESC') if json.loads(x['checkpoint']).get('night')]
        shift=shifts[0] if shifts else None
        ids=json.loads(shift['tasks']) if shift else []
        data.update(shift=shift or 'N/A',tasks=[dict(id=t,status=task(t)['status'],change=json.loads(task(t)['contract'])['goal'],checkpoint=task(t)['checkpoint']) for t in ids])
        since=shift['started'] if shift else now.timestamp()
        until=(shift['ended'] if shift else None) or now.timestamp()
    else:
        ids=[x['id'] for x in rows('SELECT id FROM tasks WHERE updated>=?',since)]
        until=now.timestamp()
        data.update(metrics=metrics(since),projects=portfolio(),goals=[json.loads(task(t)['contract'])['goal'] for t in ids],
            lessons=rows('SELECT id,project,status,hits FROM knowledge_entries WHERE at>=?',since),
            proposals=rows('SELECT * FROM evolution_proposals'),benchmarks=rows('SELECT * FROM experiments'),
            assets=rows('SELECT id,state,version FROM assets'),technical_debt=rows("SELECT r.task,r.revision,r.findings FROM reviews r JOIN tasks t ON t.id=r.task AND t.head=r.revision WHERE r.at>=? AND t.status!='CANCELLED' AND r.findings!='[]' AND r.at=(SELECT max(at) FROM reviews WHERE task=r.task AND revision=r.revision)",since),
            next_steps='优先处理阻塞与需复验事项，交接前复核当前版本和审批')
    data.update(events=[x for x in rows('SELECT * FROM task_events WHERE at BETWEEN ? AND ?',since,until) if x['task'] in ids],
        evidence=[x for x in rows('SELECT e.task,e.revision,e.result,a.path FROM evidence e JOIN artifacts a ON a.id=e.artifact WHERE e.at BETWEEN ? AND ?',since,until) if x['task'] in ids],
        audit=[x for x in rows('SELECT at,actor,action,task FROM audit_logs WHERE at BETWEEN ? AND ?',since,until) if x['task'] in ids],
        resource=[x for x in rows('SELECT task,role,tokens,state FROM agent_instances WHERE started BETWEEN ? AND ?',since,until) if x['task'] in ids],
        decisions=rows('SELECT id,task,level,status FROM decisions ORDER BY created DESC'))
    folder={'weekly-report':'weekly','evolution-report':'organization'}.get(kind,'daily')
    path=ROOT/'reports'/folder/(now.strftime('%Y%m%d-%H%M%S-%f')+'-'+kind+'.json')
    save(path,data)
    return dict(path=str(path),events=len(data['events']),evidence=len(data['evidence']),shift=data.get('shift'))


def dashboard():
    data=status()
    esc=html.escape
    now=dt.datetime.now(ZONE).strftime('%Y-%m-%d %H:%M:%S')
    def detail(title,value):
        return '<details><summary>'+esc(title)+'</summary><pre>'+esc(json.dumps(value,indent=2,ensure_ascii=False))+'</pre></details>'
    pages=[]
    def panel(title,body):
        pages.append((title,body))
    panel('概览','<div class="stats">'+''.join(f'<article>{k}<strong>{v}</strong></article>' for k,v in [('项目',len(data['projects'])),('原生问答',str(data['native']['verified'])+'/'+str(len(config('agents.json')))),('运行租约',len(data['locks'])),('待交接',data['metrics']['本地待交接']),('待决策',len(data['decisions']))])+'</div>'+detail('经营与质量指标',data['metrics'])+detail('组织状态',data['organization']))
    panel('项目',''.join(detail(x['name']+' · '+x['status'],x) for x in data['projects'])+'<code>./ai-org project-register ID 绝对路径 ｜ ./ai-org project-switch ID</code>')
    lanes=[]
    for title,states in LANES.items():
        matches=[x for x in data['tasks'] if x['status'] in states]
        lanes.append('<article>'+title+' · '+str(len(matches))+''.join(detail(x['id'],dict(x,events=rows('SELECT * FROM task_events WHERE task=? ORDER BY version',x['id']))) for x in matches)+'</article>')
    exceptions=[x for x in data['tasks'] if x['phase'] not in LANES]
    panel('任务看板','<div class="lanes">'+''.join(lanes)+'</div>'+detail('暂停、阻塞或取消',exceptions))
    ledger=read(ROOT/'reports/organization/native.json')
    cards=[]
    for role,value in config('agents.json').items():
        bot=ledger.get(role,{})
        state='原生问答已核验' if verified(role,bot) else '待核验'
        native={key:bot.get(key) for key in ('registered','home_session','checked_at','paused','verification')}
        cards.append(detail(f"{value['name']} · {role} · {state}",dict(native=native,policy=value,
                            instances=rows('SELECT * FROM agent_instances WHERE role=? ORDER BY started DESC',role))))
    panel('角色与实例','<p>本地平台登记 · <a href="../reports/organization/native.json">原生回执</a>　执行器见实例表。</p>'+''.join(cards))
    panel('决策中心',detail('审批与历史',rows('SELECT * FROM decisions'))+'<code>主人终端执行 ./ai-org approve / reject / defer 决策编号</code>')
    retry_links=''.join('<p><a href="../'+esc(x['path'])+'">'+esc(x['task']+' · 输出失败重试 · '+x['kind'])+'</a></p>' for x in rows("SELECT task,path,kind FROM artifacts WHERE kind LIKE 'output-retry-%' ORDER BY at DESC"))
    media=[]
    seen=set()
    for row in rows("SELECT e.task,e.details,a.path FROM evidence e JOIN artifacts a ON a.id=e.artifact WHERE e.profile='offline-ui' ORDER BY e.at DESC"):
        if row['task'] in seen:
            continue
        seen.add(row['task'])
        info=json.loads(row['details'])
        files=info.get('files',{})
        bomb=info.get('bombadil',{})
        links={'验收报告':row['path']}
        links.update({key:val['path'] for key,val in files.items()})
        links.update({'Bombadil '+key:val['path'] for key,val in bomb.get('files',{}).items() if key.endswith(('.json','.bin'))})
        video=''
        if 'session.webm' in files:
            video='<video controls preload="none" src="../'+esc(files['session.webm']['path'])+'"></video>'
        title=esc(row['task']+' · '+info['result']+' · '+info['revision'][:12])
        actions=' '.join('<a href="../'+esc(path)+'">'+esc(label)+'</a>' for label,path in links.items())
        media.append('<article><h3>'+title+'</h3>'+video+'<p>'+actions+'</p>'+detail('逐项验收与异常重放',dict(behaviors=info['behaviors'],bombadil=bomb.get('runs',[])))+'</article>')
    panel('验证证据','<div class="media">'+''.join(media)+'</div>'+retry_links+''.join('<p>'+esc(x['task'])+' · <a href="../'+esc(x['path'])+'">'+esc(x['result']+' · '+x['revision'][:12])+'</a></p>' for x in rows('SELECT e.*,a.path FROM evidence e JOIN artifacts a ON a.id=e.artifact ORDER BY e.at DESC'))+detail('独立审查',rows('SELECT * FROM reviews')))
    panel('知识库',detail('组织原则',(ROOT/'brain/principles/CORE.md').read_text())+detail('项目经验',rows('SELECT * FROM knowledge_entries'))+detail('可复用资产',rows('SELECT * FROM assets')))
    panel('组织进化',detail('改进提案',rows('SELECT * FROM evolution_proposals'))+detail('对照实验',rows('SELECT * FROM experiments')))
    panel('报告',''.join('<p><a href="../'+esc(str(x.relative_to(ROOT)))+'">'+esc(x.name)+'</a></p>' for x in sorted((ROOT/'reports').glob('*/*.json'),reverse=True)[:40]))
    panel('运行设置','<code>紧急停止 ./ai-org stop　恢复 ./ai-org resume</code>'+''.join(detail(x,config(x+'.yaml')) for x in ['autonomy','models','permissions','budgets']))
    nav=''.join(f'<a href="#s{i}">{title}</a>' for i,(title,_) in enumerate(pages))
    sections=''.join(f'<section id="s{i}"><h2>{title}</h2>{body}</section>' for i,(title,body) in enumerate(pages))
    template=(ROOT/'dashboard/template.html').read_text()
    return save(ROOT/'dashboard/index.html',template.replace('@@NOW@@',now).replace('@@NAV@@',nav).replace('@@CONTENT@@',sections))
