"""Read the local Orca registry. Bindings and challenge receipts belong to the site."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import time


def check(ok, reason):
    if not ok:
        raise ValueError(reason)
    return ok


def read(path):
    check(path.resolve()==path and path.is_file(),'unsafePath')
    return json.loads(path.read_text())


def write(path, value):
    check(path.resolve()==path,'unsafePath')
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,mode='w',delete=False) as temp:
        json.dump(value,temp,ensure_ascii=False)
    Path(temp.name).replace(path)


def cli(*args, body=''):
    exe=check(shutil.which('orca') or shutil.which('orca-ide'),'cliMissing')
    result=subprocess.run([exe,*args,'--json'],input=body,text=True,capture_output=True,timeout=40)
    response=json.loads(result.stdout or '{}')
    if result.returncode or not response.get('ok'):
        raise ValueError('nativeError:'+response.get('error',{}).get('code','unavailable'))
    return response['result']


def discover(root):
    roles=read(root/'organization/config/agents.json')
    specs=read(root/'organization/config/role-skills.json')
    homes={}
    profile=Path(os.environ['ORCA_USER_DATA_PATH'])
    for path in (profile/'bots').glob('*/bot.json'):
        if path.resolve()!=path or not path.is_file():
            continue
        identity=read(path)['id']
        check(identity not in homes,'mapping')
        homes[identity]=path.parent
    result=[]
    for bot in cli('bot','list')['bots']:
        home=homes.get(bot['id'])
        if not home or bot.get('paused') is not False or bot.get('self'):
            continue
        matches={}
        for role,spec in specs.items():
            path=home/'skills'/spec['skill']/'SKILL.md'
            if path.resolve()!=path:
                matches[role]='conflict'
            elif path.exists():
                check(path.is_file() and path.stat().st_nlink==1 and path.stat().st_size<1024*1024,'unsafePath')
                sha=hashlib.sha256(path.read_bytes()).hexdigest()
                matches[role]='exact' if sha==spec['sha256'] else 'legacy' if sha in spec.get('previous',[]) else 'conflict'
            elif bot['name'] in (spec['skill'],roles[role]['name']):
                matches[role]='missing'
        result.append(dict(id=bot['id'],name=bot['name'],home=str(home),matches=matches))
    return result


def select(root, mapping):
    specs=read(root/'organization/config/role-skills.json')
    check(set(mapping)==set(specs) and len(set(mapping.values()))==len(specs)==12,'mapping')
    inventory={row['id']:row for row in discover(root)}
    return {role:check(inventory.get(identity),'mapping') for role,identity in mapping.items()}


def challenge(root, mapping, run, role, receive=False):
    check(re.fullmatch('run_[A-Za-z0-9_-]+',run) and role in mapping,'runId')
    bot=select(root,mapping)[role]
    check(bot['matches'].get(role) in ('exact','legacy','missing'),'skill:'+role)
    directory=root/'data/connectivity'
    key=hashlib.sha256(json.dumps([run,role,bot['id']]).encode()).hexdigest()
    path=directory/(key+'.json')
    if not path.exists():
        check(not receive,'probeFirst')
        nonce='check-'+secrets.token_hex(12)
        expected='FACTORY_OK '+role+' '+nonce
        record=dict(role=role,bot=bot['id'],run=run,nonce=nonce,expected=expected,state='SUBMITTING',created=time.time())
        write(path,record)
        body=('软件工厂插件只读连通性核验，仅校验本次随机挑战。请勿读取文件、项目、凭据、其他聊天或修改任何资源，不派工。'
              '请仅使用 Orca orchestration reply 回复原消息一次，正文严格为下一行，不附说明或标点。\n'+expected)
        receipt=cli('orchestration','send','--run',run,'--type','question','--chat','new','--to','bot:'+bot['id'],
            '--subject',nonce,'--body-file','-',body=body)
        record['state']='SENT'
        record['deliveryRun']=receipt.get('run_id') or run
        write(path,record)
    record=read(path)
    check((record['role'],record['bot'],record['run'])==(role,bot['id'],run),'mapping')
    if receive and record['state']!='VERIFIED':
        delivery=record.get('deliveryRun',run)
        messages=cli('orchestration','inbox','--run',delivery,'--limit','200','--full')['messages']
        questions=[m for m in messages if m['type']=='question' and m['subject']==record['nonce'] and
                   m['run_id']==delivery and m['delivered_at'] and m['body'].endswith(record['expected'])]
        check(len(questions)==1,'pendingReply')
        question=questions[0]
        replies=[m for m in messages if m['type']=='status' and m.get('thread_id')==question['id'] and
                 m['from_handle']==question['to_handle'] and m['run_id']==delivery and m['delivered_at'] and
                 m['delivered_at']>=question['delivered_at']]
        check(len(replies)==1,'pendingReply')
        reply=replies[0]
        meta=json.loads(reply['payload'])
        check(meta['requestId']==question['id'] and meta['botAnswer']['from']==bot['name'] and
              reply['body'].strip()==record['expected'],'badReply')
        chats=cli('bot','chats','--bot',bot['id'],'--all')['chats']
        check(any('orca_session_id:'+c['id']==question['to_handle'] for c in chats),'badReply')
        record.update(state='VERIFIED',question=question['id'],response=reply['id'],verified=time.time(),
                      sender=question['to_handle'],sent=question['delivered_at'],answered=reply['delivered_at'])
        write(path,record)
    if record['state']=='VERIFIED' and receive:
        update_ledger(root,bot,record)
    return dict(role=role,state=record['state'],skill=bot['matches'][role])


def update_ledger(root,bot,record):
    path=root/'reports/organization/native.json'
    if not path.exists():
        return
    ledger=read(path)
    role=record['role']
    if ledger[role].get('registered')!=[bot['id']]:
        return
    session=record['sender'].removeprefix('orca_session_id:')
    question=dict(id=record['question'],type='question',to_handle=record['sender'],
                  delivered_at=record['sent'],body=record['expected'])
    reply=dict(id=record['response'],type='status',from_handle=record['sender'],
               thread_id=question['id'],request_id=question['id'],bot_name=bot['name'],
               delivered_at=record['answered'],body=record['expected'])
    proof=dict(bot_id=bot['id'],session_id=session,run_id=record.get('deliveryRun',record['run']),
               request_id=question['id'],reply_id=reply['id'],question=question,reply=reply,challenge=record['nonce'])
    ledger[role].update(name=bot['name'],paused=False,home_session=session,checked_at=record['verified'],verification=proof)
    write(path,ledger)
