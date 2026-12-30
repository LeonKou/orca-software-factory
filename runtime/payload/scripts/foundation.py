import json
import re
import sqlite3
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORG = ROOT/'organization'


def initialize():
    for parent, children in {
        'organization':'config agents skills workflows policies templates schemas tools',
        'organization/runtime':'orchestrator scheduler adapters events gates locks recovery storage',
        'brain':'principles engineering architecture patterns antipatterns lessons decisions assets',
        'projects':'registry templates', 'decision-center':'policies templates pending history',
        'evolution':'observations proposals experiments benchmarks evaluations versions rollback',
        'reports':'daily weekly projects organization', '.':'dashboard data logs scripts tests examples'
    }.items():
        for name in children.split():
            (ROOT/parent/name).mkdir(exist_ok=True,parents=True)
    roles=json.loads((ORG/'config/agents.json').read_text())
    ledger=ROOT/'reports/organization/native.json'
    if not ledger.exists():
        ledger.write_text(json.dumps({role:dict(name=info['name'],registered=[]) for role,info in roles.items()},ensure_ascii=False))
    with sqlite3.connect(ROOT/'data/org.db',timeout=10) as db:
        db.executescript((ORG/'runtime/storage/schema.sql').read_text())
        db.execute("INSERT OR IGNORE INTO organizations(id,version,created) VALUES('ai-org',?,?)",('2.0.0',time.time()))
        for role,meta in roles.items():
            db.execute('INSERT OR IGNORE INTO agents VALUES(?,?,?,?)',(role,meta['name'],meta['model'],json.dumps(meta['skills'])))
        for key,value in json.loads((ORG/'config/budgets.yaml').read_text()).items():
            db.execute('INSERT OR IGNORE INTO budgets VALUES(?,?)',(key,json.dumps(value)))
    return {'root':str(ROOT),'roles':len(roles),'skills':len(json.loads((ORG/'config/skills.json').read_text())),'flows':len(json.loads((ORG/'config/routing.yaml').read_text()))}
