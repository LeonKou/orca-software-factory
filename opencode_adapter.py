#!/usr/bin/python3 -I
"""P3 protocol peer for OpenCode. All role workspaces and receipts are site-owned."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

FEATURES = 'fresh_context no_tools scoped_messages correlated_reply role_skills deadline deduplicate'.split()


def require(value):
    if not value:
        raise ValueError('OpenCode contract mismatch')
    return value


def configure(root, model):
    require(re.fullmatch(r'[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.:/-]+',model))
    binary = require(shutil.which('opencode'))
    folder=root/'data/opencode'
    require(folder.resolve()==folder)
    folder.mkdir(exist_ok=True,mode=0o700)
    adapter=folder/'bridge.py'
    roles=json.loads((root/'organization/config/role-skills.json').read_text())
    settings={'model':model,'binary':str(Path(binary).resolve())}
    config=folder/'provider.json'
    if config.exists():
        require(config.resolve()==config and json.loads(config.read_text())==settings)
    else:
        with config.open('x') as stream:
            json.dump(settings,stream)
    if not adapter.exists():
        with adapter.open('xb') as target:
            target.write(Path(__file__).read_bytes())
        adapter.chmod(0o700)
    require(adapter.resolve()==adapter and adapter.read_bytes()==Path(__file__).read_bytes())
    return {'platform':'ade','cli':str(adapter),'bots':{role:{'id':'factory-'+role} for role in roles}}


def invoke(folder, config, req, bots, skills):
    role=req['role']
    require(req['fresh_context'] is True and req['tools']==[] and req['bot']==bots[role])
    require(skills[role]==req['skill_sha256']==hashlib.sha256(req['skill'].encode()).hexdigest())
    require(re.fullmatch('[a-z]+-[0-9a-f]{16}',req['request']))
    deadline=req['deadline']
    require(time.time()<deadline)
    path=folder/req['request']
    signature=hashlib.sha256(json.dumps(req,sort_keys=True).encode()).hexdigest()
    if path.exists():
        saved=json.loads((path/'receipt.json').read_text())
        require(saved['hash']==signature)
        return saved['reply']
    path.mkdir(mode=0o700)
    agent=bots[role]
    options={'model':config['model'],'permission':{'*':'deny'},'autoupdate':False,
             'agent':{agent:{'mode':'primary','description':role,'permission':{'*':'deny'},
                             'prompt':req['system']+'\n'+req['skill']}}}
    # For an offline or self-hosted OpenAI-compatible provider, use a local endpoint.
    if config['model'].startswith('local/'):
        model=config['model'].split('/',1)[1]
        options['provider']={'local':{'npm':'@ai-sdk/openai-compatible','name':'Local',
            'options':{'baseURL':'http://127.0.0.1:11434/v1','apiKey':'local'},'models':{model:{'name':model}}}}
        options['enabled_providers']=['local']
    env={k:v for k,v in os.environ.items() if k in ('LANG','PATH','SSL_CERT_FILE','SSL_CERT_DIR','OPENAI_API_KEY','ANTHROPIC_API_KEY')}
    env.update(HOME=str(path),XDG_CONFIG_HOME=str(path/'config'),XDG_DATA_HOME=str(path/'data'),
               XDG_CACHE_HOME=str(path/'cache'),XDG_STATE_HOME=str(path/'state'),
               OPENCODE_CONFIG_CONTENT=json.dumps(options),OPENCODE_DISABLE_AUTOUPDATE='1',
               OPENCODE_DISABLE_MODELS_FETCH='1',OPENCODE_DISABLE_DEFAULT_PLUGINS='1',
               OPENCODE_DISABLE_PROJECT_CONFIG='1',OPENCODE_DISABLE_CLAUDE_CODE='1')
    prompt=req['goal']+'\n'+json.dumps(req['context'],ensure_ascii=False)
    args=[config['binary'],'run','--pure','--format','json','--agent',agent,'--model',config['model']]
    result=subprocess.run(args,cwd=path,input=prompt,env=env,capture_output=True,text=True,timeout=max(1,deadline-time.time()-1))
    require(result.returncode==0 and time.time()<deadline)
    events=[json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    require(all(e['type'] in ('step_start','step_finish','text','reasoning') for e in events))
    ids={e['sessionID'] for e in events}
    require(len(ids)==1 and any(e['type']=='step_finish' and e['part']['reason']=='stop' for e in events))
    value=''.join(e['part']['text'] for e in events if e['type']=='text')
    require(0<len(value.strip())<=100000)
    reply={k:req[k] for k in ('protocol','request','project','task','role','bot','skill_sha256')}
    steps=[event['part'] for event in events if event['type']=='step_finish']
    usage={}
    for name, field in [('input_tokens','input'),('output_tokens','output'),('cached_input_tokens','cache')]:
        values=[(part.get('tokens') or {}).get(field) for part in steps]
        if field=='cache':
            values=[v.get('read') if isinstance(v,dict) else None for v in values]
        if all(type(v) is int and v>=0 for v in values):
            usage[name]=sum(values)
    # CLI list-cost estimates are not provider invoices. Preserve the selected model separately.
    reply.update(thread=ids.pop(),status='OK',tools=[],result=value,usage=usage,
                 requested_model=config['model'],steps=len(steps))
    with tempfile.NamedTemporaryFile(dir=path,mode='w',delete=False) as tmp:
        json.dump({'hash':signature,'reply':reply},tmp)
    Path(tmp.name).replace(path/'receipt.json')
    return reply


def main():
    os.umask(0o077)
    folder=Path(__file__).resolve().parent
    root=folder.parents[1]
    config=json.loads((folder/'provider.json').read_text())
    roles=json.loads((root/'organization/config/role-skills.json').read_text())
    bots={role:'factory-'+role for role in roles}
    skills={role:value['sha256'] for role,value in roles.items()}
    req=json.load(sys.stdin)
    require(req['protocol']==1)
    if req['op']=='probe':
        version=subprocess.check_output([config['binary'],'--version'],cwd=folder,text=True,timeout=5).strip()
        require(re.fullmatch(r'1[.]\d+[.]\d+',version))
        return dict(protocol=1,platform='ade',challenge=req['challenge'],features=FEATURES,bots=bots,skills=skills,version=version)
    require(req['op']=='invoke')
    return invoke(folder,config,req,bots,skills)


if __name__=='__main__':
    print(json.dumps(main(),ensure_ascii=False))
