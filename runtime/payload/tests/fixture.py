#!/usr/bin/python3 -B
"""Synthetic ADE protocol peer. Never call a model or accept a real project."""
import hashlib
import json
import sys
import time
from pathlib import Path

root=Path(__file__).resolve().parents[1]
if not (root.parent/'.lab').is_file():
    sys.exit('test site required')
roles=json.loads((root/'organization/config/role-skills.json').read_text())
bots={r:'fixture-'+r for r in roles}
skills={r:v['sha256'] for r,v in roles.items()}
req=json.load(sys.stdin)
if req['op']=='probe':
    print(json.dumps(dict(protocol=1,challenge=req['challenge'],platform='fixture',bots=bots,skills=skills,
        features='fresh_context no_tools scoped_messages correlated_reply role_skills deadline deduplicate'.split())))
    sys.exit(0)
role=req['role']
project=req['project']
assert req['protocol']==1 and req['op']=='invoke' and req['fresh_context'] and not req['tools']
assert project in ('lantern-demo','tide-demo') and req['deadline']>time.time()
assert bots[role]==req['bot'] and skills[role]==hashlib.sha256(req['skill'].encode()).hexdigest()
assert ('tide-demo' if project=='lantern-demo' else 'lantern-demo') not in json.dumps(req)
ctx=req['context']
case=json.loads((root/'fixtures'/project/'contract.json').read_text())
result=json.dumps(dict(role=role,project=project,goal=case['goal'],criteria=case['acceptance_criteria']),ensure_ascii=False)
if req['task']:
    assert req['task']==case['id'] and ctx['contract']==case
    if role=='builder':
        if project=='lantern-demo':
            # First attempt intentionally mishandles spaces. Rework uses the rejection.
            change='input.value.trim()' if ctx['previous'] else 'input.value.length'
            result=ctx['base'].replace('if (!input.value)', 'if (!'+change+')')
        else:
            result=ctx['base'].replace('amount === 0','amount < 1')
    elif role=='reviewer':
        assert 'base' not in ctx and 'diff' in ctx and 'revision' in ctx
        required='if (!input.value.trim())' if project=='lantern-demo' else 'amount < 1'
        issues=[] if required in ctx['source'] and required in ctx['diff'] else [dict(severity='P1',location='index.html:69',reason='纯空白仍可进入清单')]
        result=json.dumps(dict(result='FAIL' if issues else 'PASS',findings=issues),ensure_ascii=False)
    else:
        raise ValueError('unsupported test role')
reply={k:req[k] for k in ('protocol','request','project','task','role','bot','skill_sha256')}
print(json.dumps(dict(reply,status='OK',thread='simulation-'+req['request'],tools=[],result=result),ensure_ascii=False))
