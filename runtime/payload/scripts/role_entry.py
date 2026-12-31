#!/usr/bin/python3 -IB
"""Role-local entry installed beside the managed skill. Resolve identity from its real home."""
import hashlib
import json
import os
from pathlib import Path
import sys


def main():
    here = Path(__file__).resolve()
    skill = here.parent
    home = skill.parents[1]
    role = skill.name.removeprefix('factory-')
    root = Path((skill / 'factory-root').read_text().strip())
    if root.resolve() != root or not root.is_absolute():
        raise ValueError('factoryRoot')
    config = root / 'organization/config'
    spec = json.loads((config / 'role-skills.json').read_text())[role]
    agents = json.loads((config / 'agents.json').read_text())
    policy = json.loads((root / 'organization/agents' / role / 'TOOLS.yaml').read_text())
    bot = json.loads((home / 'bot.json').read_text())
    registered = json.loads((root / 'reports/organization/native.json').read_text())[role]['registered']
    if (skill != home / 'skills' / ('factory-' + role) or spec['skill'] != skill.name or
            registered != [bot['id']] or spec.get('bot_id', bot['id']) != bot['id'] or
            bot['name'] != agents[role]['name'] or spec.get('native', str(skill)) != str(skill) or
            hashlib.sha256((skill / 'SKILL.md').read_bytes()).hexdigest() != spec['sha256'] or
            here.read_bytes() != (root / 'scripts/role_entry.py').read_bytes()):
        raise ValueError('roleOwnership')
    if 'native' not in spec:
        binding = json.loads((root / 'data/platform.json').read_text())['bots'][role]
        if binding['id'] != bot['id'] or binding['home'] != str(home):
            raise ValueError('roleBinding')
    commands = set(spec['tools']) | {'stage'}
    if role == 'commander':
        commands.add('intake')
    if role == 'release':
        commands.add('deploy-check')
    if len(sys.argv) < 2 or sys.argv[1] not in commands or spec['tools'] != policy['on_demand']:
        raise ValueError('roleCommandDenied ' + role)
    # No relay for worker-start, dispatch:<id> follow-ups or arbitrary raw commands.
    os.execv('/usr/bin/python3', ['python3', '-I', '-B', str(root / 'ai-org'), *sys.argv[1:]])


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError) as error:
        sys.exit('BLOCKED ' + str(error)[:160])
