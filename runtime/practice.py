"""Render the owner-approved practice into role templates and local, opt-in sites."""
import argparse
import hashlib
import json
from pathlib import Path
import os
import re
import tempfile

SOURCE = Path(__file__).resolve().parent / 'payload'
RULES = json.loads((SOURCE/'organization/config/practice.json').read_text())
START = '<!-- factory-practice -->'
END = '<!-- /factory-practice -->'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def section(text, role=None, compact=False):
    lines = ['## ADE 协作规范 · ' + RULES['version']]
    if not compact:
        lines.extend(RULES['common'])
    if role:
        lines.append(role + ' · ' + RULES['roles'][role])
    body = '\n\n'.join(lines)
    marker = START + '\n' + digest(body.encode()) + '\n' + body + '\n' + END
    if START not in text and END not in text:
        return text.rstrip() + '\n\n' + marker + '\n'
    if text.count(START) != 1 or text.count(END) != 1:
        raise ValueError('Conflicting managed section')
    before, tail = text.split(START)
    old, after = tail.split(END)
    checksum, previous = old.strip('\n').split('\n',1)
    if digest(previous.encode()) != checksum:
        raise ValueError('Managed section was edited')
    return before + marker + after


def serialize(data):
    return json.dumps(data, indent=2, ensure_ascii=False) + '\n'


def plan(root, bot_root=None):
    org = root/'organization'
    changes = {}
    def add(path, content):
        if path.resolve() != path or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
            raise ValueError('Unsafe path: ' + str(path))
        before = path.read_bytes() if path.exists() else None
        if before != content.encode():
            changes[path] = (before,content.encode())
    specs = json.loads((org/'config/role-skills.json').read_text())
    if set(specs) != set(RULES['roles']) or set(specs) != set(RULES['methods']):
        raise ValueError('Role coverage')
    add(org/'config/practice.json',serialize(RULES))
    if bot_root:
        add(root/'scripts/role_entry.py',(SOURCE/'scripts/role_entry.py').read_text())
    principles = root/'brain/principles/CORE.md'
    add(principles,section(principles.read_text()))
    for role, spec in specs.items():
        if spec['skill'] != 'factory-'+role or not re.fullmatch('[a-z]+',role):
            raise ValueError('Invalid role')
        skill = org/'skills'/spec['skill']/'SKILL.md'
        original = skill.read_bytes()
        if digest(original) != spec['sha256']:
            raise ValueError('Skill conflict: ' + role)
        updated = section(original.decode(),role)
        add(skill,updated)
        system = org/'agents'/role/'SYSTEM.md'
        add(system,section(system.read_text(),role,compact=True))
        if bot_root:
            native = Path(spec['native'])
            home = native.parents[1]
            if (home.parent!=bot_root or native!=home/'skills'/spec['skill'] or
                json.loads((home/'bot.json').read_text())['id']!=spec['bot_id']):
                raise ValueError('Bot ownership: '+role)
            live = native/'SKILL.md'
            if live.read_bytes()!=original:
                raise ValueError('Local skill conflict: '+role)
            add(live,updated)
            launcher = SOURCE/'scripts/role_entry.py'
            for target, text in [(native/'role_entry.py',launcher.read_text()), (native/'factory-root',str(root)+'\n')]:
                if target.exists() and target.read_text()!=text:
                    raise ValueError('Local entry conflict: '+role)
                add(target,text)
            soul = home/'SOUL.md'
            add(soul,section(soul.read_text(),role))
        latest = digest(updated.encode())
        if latest!=spec['sha256']:
            previous = set(spec.get('previous',[])) | {spec['sha256']}
            if spec.get('source_sha256'):
                previous.add(spec['source_sha256'])
            spec['previous'] = sorted(previous)
            spec['sha256'] = latest
        spec['version'] = RULES['version']
    for code, steps in RULES['workflows'].items():
        path=org/'workflows'/(code+'.json')
        workflow=json.loads(path.read_text())
        for step in steps:
            if step not in workflow['steps']:
                workflow['steps'].append(step)
        add(path,serialize(workflow))
    add(org/'config/role-skills.json',serialize(specs))
    return changes


def write(path,data):
    if data is None:
        path.unlink()
        return
    mode=path.stat().st_mode & 0o777 if path.exists() else 0o600
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as file:
        file.write(data)
        os.fchmod(file.fileno(),mode)
    Path(file.name).replace(path)


def apply(changes):
    done=[]
    try:
        for path,(old,new) in changes.items():
            if (path.read_bytes() if path.exists() else None)!=old:
                raise ValueError('Concurrent edit: '+str(path))
            write(path,new)
            done.append(path)
    except BaseException:
        for path in reversed(done):
            old,new=changes[path]
            if path.read_bytes()==new:
                write(path,old)
        raise


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--write-templates',action='store_true')
    args=parser.parse_args()
    changes=plan(SOURCE)
    if args.write_templates:
        apply(changes)
    elif changes:
        raise SystemExit('Generated practice is stale: '+', '.join(str(p.relative_to(SOURCE)) for p in changes))
