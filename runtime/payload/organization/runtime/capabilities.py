import shutil
from core import ORG, ROOT, config, digest, read, require


def role_skill(role,command=None):
    manifest=ORG/'config/role-skills.json'
    require(digest(manifest)==read(ROOT/'data/release.json')['organization/config/role-skills.json'],'角色技能清单指纹漂移')
    entry=config('role-skills.json')[role]
    practice=config('practice.json')
    require(role in practice['methods'] and practice['methods'][role],'规范版本不匹配 '+role)
    require(entry['version']==practice['version'] and role in practice['roles'],'规范版本不匹配 '+role)
    policy=read(ORG/'agents'/role/'TOOLS.yaml')
    require(policy['id']==role and policy['skill']==entry['skill']=='factory-'+role,'专属技能错配')
    commands=policy['on_demand']
    require(commands==entry['tools']==config('agents.json')[role]['skills'],'工具清单漂移')
    if command:
        require(command in commands and config('skills.json')[command]['role']==role,'角色工具未绑定')
    path=ORG/'skills'/entry['skill']/'SKILL.md'
    require(path.is_file() and path.resolve()==path and digest(path)==entry['sha256'],'技能缺失或摘要不符 '+role)
    text=path.read_text()
    require(practice['roles'][role] in text and all(rule in text for rule in practice['common']),'角色规范缺失 '+role)
    return text


def self_test():
    results={}
    for role,entry in config('role-skills.json').items():
        for command in entry['tools']:
            role_skill(role,command)
        results[role]=dict(version=entry['version'],sha256=entry['sha256'],bound=entry['tools'],scope='package')
    require(set(results)==set(config('agents.json')),'角色覆盖不完整')
    return results


def guidance(role):
    return chr(10)+config('practice.json')['methods'][role]


def report():
    from adapters.bridge import BINDING, probe
    from gates import web
    from library import registry
    result=dict(roles=self_test(),practice=config('practice.json')['version'],binding='unbound',
                references=sorted(registry()),paths={name:bool(shutil.which(name)) for name in
                ('orca','git','gh','codex','opencode','node','bwrap','tlc','lean')})
    if BINDING.exists():
        result['binding']=probe(read(BINDING),read_only=True)
    try:
        web.check_tools()
        result['browser']='verified'
    except (OSError,ValueError) as error:
        result['browser']=str(error)
    return result
