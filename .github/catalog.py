"""Publish the tagged factory tree using Orca's v1 framing and v2 release schema."""
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import sys


def git(*args):
    return subprocess.check_output(['git', *args])


def require(ok, reason):
    if not ok:
        raise SystemExit(reason)


def version_key(version):
    require(re.fullmatch(r'\d+\.\d+\.\d+', version), 'Expected a stable semantic version')
    return tuple(map(int, version.split('.')))


def tagged_files(commit):
    # Git sorts a directory as though it ends in '/'. Orca sorts each level by name.
    records = git('ls-tree', '-rz', commit).split(b'\0')[:-1]
    require(len(records) <= 2000, 'Too many plugin files')
    files = {}
    total = 0
    for record in records:
        header, path = record.split(b'\t', 1)
        mode, kind, blob = header.decode().split()
        require(kind == 'blob' and mode in ('100644', '100755'), 'Expected plain files')
        data = git('cat-file', 'blob', blob)
        total += len(data)
        require(total <= 50 * 1024 * 1024, 'Plugin exceeds 50 MiB')
        files[path.decode()] = data
    return files


def tree_hash(files):
    digest = hashlib.sha256(b'orca-plugin-tree-v1\0')
    for name in sorted(files, key=lambda path: path.split('/')):
        for part in (name.encode(), files[name]):
            digest.update(struct.pack('>Q', len(part)))
            digest.update(part)
    return digest.hexdigest()


def release_entry(tag, commit):
    files = tagged_files(commit)
    manifest = json.loads(files['orca-plugin.json'])
    require(manifest['manifestVersion'] == 2 and manifest['id'] == 'software-factory', 'Wrong plugin')
    require('v' + manifest['version'] == tag, 'Tag differs from manifest version')
    require(manifest['main'] in files, 'Missing worker')
    points = manifest['contributes']
    require(set(points) == {'panels', 'settings', 'statusBarItems'}, 'Review changed contribution types with orca plugin release-entry')
    contributions = []
    for panel in points['panels']:
        require(panel['entry'] in files, 'Missing panel')
        contributions.append(dict(kind='panels', name=panel['title']))
    for item in points['statusBarItems']:
        contributions.append(dict(kind='statusBarItems', name=item.get('text') or item['id']))

    def image(info):
        data = files[info['path']]
        require(data.startswith(b'\x89PNG\r\n\x1a\n'), 'Expected static PNG artwork')
        width, height = struct.unpack('>II', data[16:24])
        return dict(path=info['path'], alt=info['alt'], sha256=hashlib.sha256(data).hexdigest(),
                    width=width, height=height)

    images = dict(icon=image(dict(path=manifest['icon'], alt=manifest['name'])),
                  cover=image(manifest['cover']), screenshots=[image(row) for row in manifest['screenshots']])
    return dict(version=manifest['version'], commit=commit, contentHash=tree_hash(files),
                execution=manifest['execution'], minimumOrca=manifest['engines']['orca'].removeprefix('>='),
                name=manifest['name'], contributes=contributions,
                capabilities=list(dict.fromkeys(c['kind'] for c in manifest['capabilities'])), images=images)


def publish(tag):
    require(tag.startswith('v'), 'Expected a vX.Y.Z tag')
    version_key(tag[1:])
    commit = git('rev-parse', '--verify', 'refs/tags/' + tag + '^{commit}').decode().strip()
    git('merge-base', '--is-ancestor', commit, 'HEAD')
    entry = release_entry(tag, commit)
    path = Path('orca-catalog.json')
    catalog = json.loads(path.read_bytes())
    listing = next(row for row in catalog['plugins'] if row['id'] == 'leonkou.software-factory')
    releases = listing['releases']
    for prior in releases:
        if prior['version'] == entry['version']:
            require(all(prior.get(k) == v for k, v in entry.items()), 'Refusing to replace a pinned release')
            return
    releases.append(entry)
    releases.sort(key=lambda row: version_key(row['version']), reverse=True)
    path.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    publish(sys.argv[1])
