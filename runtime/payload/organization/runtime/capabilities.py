from pathlib import Path
from core import ORG, ROOT, config, digest, read, require


def role_skill(role,command=None):
    manifest=ORG/'config/role-skills.json'
    require(digest(manifest)==read(ROOT/'data/release.json')['organization/config/role-skills.json'],'角色技能清单指纹漂移')
    entry=config('role-skills.json')[role]
    policy=read(ORG/'agents'/role/'TOOLS.yaml')
    require(policy['id']==role and policy['skill']==entry['skill']=='factory-'+role,'专属技能错配')
    commands=policy['on_demand']
    require(commands==entry['tools']==config('agents.json')[role]['skills'],'工具清单漂移')
    if command:
        require(command in commands and config('skills.json')[command]['role']==role,'角色工具未绑定')
    path=ORG/'skills'/entry['skill']/'SKILL.md'
    require(digest(path)==entry['sha256'],'技能内容已变更')
    return path.read_text()


def self_test():
    results={}
    for role,entry in config('role-skills.json').items():
        for command in entry['tools']:
            role_skill(role,command)
        results[role]=dict(version=entry['version'],sha256=entry['sha256'],bound=entry['tools'],scope='package')
    require(set(results)==set(config('agents.json')),'角色覆盖不完整')
    return results
