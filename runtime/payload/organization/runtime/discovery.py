"""Discover shared runtime support independently of the selected workspace."""
from pathlib import Path
from core import ROOT, digest, read, meta, rows, encode, save
from gates import web, exploration


def available(info):
    root=Path(info['root'])
    p=info['id']
    profiles={x['profile'] for x in rows("SELECT DISTINCT json_extract(contract,'$.verification_profile') profile FROM tasks WHERE project=?",p)}
    entries=[str(f.relative_to(root)) for f in root.glob('*.html') if f.is_file() and not f.is_symlink()]
    ui=bool(entries or web.PROFILE in profiles)
    result=dict(profiles=sorted(profiles),html=entries,ui=ui,driver='offline-ui' if ui else '按合同选择 CLI 或专用适配器')
    if ui:
        try:
            result['playwright']=read(web.runtime()/'package.json')['version']
        except (ValueError,OSError):
            result['playwright']='MISSING'
        result['chromium']=bool(list(web.BROWSERS.glob('chromium_headless_shell-*/chrome-headless-shell-linux*/chrome-headless-shell')))
        result['recorder']=bool(list(web.BROWSERS.glob('ffmpeg-*/ffmpeg-linux')))
        result['decoder']=web.DECODER.is_file()
        result['bombadil']='NOT_APPLICABLE'
        if root==ROOT/'examples'/p and read(meta(p)/'project.yaml')['description']=='隔离示例':
            result['bombadil']='0.9.0' if exploration.BINARY.is_file() and digest(exploration.BINARY)==exploration.PIN else 'MISSING'
    return result


def feature_map(c):
    folder=meta(c['project_id'])/'verification'
    t=c['id']
    lines=['# '+c['title'],'','隔离新会话，合成数据。按下列顺序执行，末项后销毁临时档案。','']
    for case in c['behaviors']:
        key=case['id']
        relative='features/'+t+'/'+key+'.md'
        lines.append(f"- [{key} · {case['entry']}]({relative}) — {case['expected']}")
        body=[f"# {key} · {case['entry']}",'','前置条件为'+case['precondition']+'。预期'+case['expected']+'。易误判情况为'+case['pitfall']+'。','']
        body.extend(f'{i}. '+encode(step) for i,step in enumerate(case['steps'],1))
        body.extend(['',f'证据为 {key}.png、动作区间和断言，整条旅程附 session.webm、trace.zip、run.json。'])
        save(folder/relative,chr(10).join(body))
    lines.extend(['',f'运行 ./ai-org verify {t}，再用 ./ai-org prove {t} 和 ./ai-org gate {t} 对照候选及当前工件。'])
    save(folder/(t+'.md'),chr(10).join(lines))
    index=folder/'INDEX.md'
    previous=index.read_text()
    if previous.startswith('# 功能索引\n待建立驱动'):
        previous='# 用户行为地图\n'
    if '('+t+'.md)' not in previous:
        save(index,previous+'\n- ['+t+' · '+c['title']+']('+t+'.md)\n')
