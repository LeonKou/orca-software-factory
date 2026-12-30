"""Stage a fixed tool set without package scripts, global installers or shell commands."""
import hashlib
from pathlib import Path
import subprocess
import tarfile
import tempfile
import urllib.parse
import urllib.request
import zipfile

# Only the named members in the installed plugin's file lock may enter the runtime.
SOURCES = [
    ('playwright-core', 'https://registry.npmjs.org/playwright-core/-/playwright-core-1.66.0.tgz', 'package/', 'playwright-core/', 16),
    ('chrome', 'https://storage.googleapis.com/chrome-for-testing-public/160.0.8195.19/linux64/chrome-headless-shell-linux64.zip', '', 'browsers/chromium_headless_shell-1259/', 175),
    ('recorder', 'https://playwright.download.prss.microsoft.com/dbazure/download/playwright/builds/ffmpeg/1013/ffmpeg-linux.zip', '', 'browsers/ffmpeg-1013/', 6),
    ('decoder', 'https://files.pythonhosted.org/packages/a0/2d/43c8522a2038e9d0e7dbdf3a61195ecc31ca576fb1527a528c877e87d973/imageio_ffmpeg-0.6.0-py3-none-manylinux2014_x86_64.whl', 'imageio_ffmpeg/binaries/ffmpeg-linux-x86_64-v7.0.2', 'ffmpeg', 42),
    ('font', 'https://raw.githubusercontent.com/notofonts/noto-cjk/f8d157532fbfaeda587e826d4cd5b21a49186f7c/Sans/OTF/SimplifiedChinese/NotoSansCJKsc-Regular.otf', None, 'fonts/NotoSansSC.otf', 20),
    ('bombadil', 'https://api.github.com/repos/antithesishq/bombadil/releases/assets/896525430', None, 'bombadil/0.9.0/bombadil', 24),
]
ARCHIVE_SHA256={
    'playwright-core':'48c71e982a7bfa578df2dd534f26aab915d19e85ea7aa931ea550da25ef30890',
    'chrome':'0809928b7d89fff5fbb0f135afd93b950be8d4260631eda83f9ab7bda23e5e2b',
    'recorder':'ee986434d158f74fb5d9c5ff1092026ceedb63f324fe90b5be89460926b7b679',
    'decoder':'c7e46fcec401dd990405049d2e2f475e2b397779df2519b544b8aab515195282',
    'font':'2c76254f6fc379fddfce0a7e84fb5385bb135d3e399294f6eeb6680d0365b74b',
    'bombadil':'8c5d4a2963a2856931f3251630c5627b8b5e84cd1c5f02f0198f6db23c00b7a4',
}
EXECUTABLES={'chrome-headless-shell','ffmpeg-linux','ffmpeg','bombadil'}


class ReleaseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        dest=urllib.parse.urlparse(newurl)
        if req.host!='api.github.com' or dest.scheme!='https' or dest.netloc!='release-assets.githubusercontent.com':
            raise ValueError('toolSource')
        return super().redirect_request(req,fp,code,msg,headers,newurl)


def save(stream, target, maximum, expected=None, progress=None):
    target.parent.mkdir(parents=True,exist_ok=True)
    digest=hashlib.sha256()
    with target.open('xb') as output:
        for block in iter(lambda:stream.read(1024*1024),b''):
            if output.tell()+len(block)>maximum:
                raise ValueError('toolSize')
            digest.update(block)
            output.write(block)
            if progress:
                progress()
    if expected and digest.hexdigest()!=expected:
        raise ValueError('integrity:'+target.name)
    if target.name in EXECUTABLES:
        target.chmod(0o700)


def download(stage, hashes, progress=None):
    opener=urllib.request.build_opener(ReleaseRedirect())
    for name,url,source,prefix,limit in SOURCES:
        archive=stage.parent/name
        try:
            request=urllib.request.Request(url,headers={'Accept':'application/octet-stream'})
            with opener.open(request,timeout=120) as response:
                save(response,archive,limit*1024*1024,ARCHIVE_SHA256[name],progress)
        except OSError:
            raise ValueError('toolSource:'+name) from None
        if source is None:
            with archive.open('rb') as stream:
                save(stream,stage/prefix,limit*1024*1024,hashes[prefix])
        elif name=='playwright-core':
            with tarfile.open(archive,'r:gz') as package:
                for item in package:
                    target=prefix+item.name[len(source):]
                    if item.name.startswith(source) and target in hashes and item.isfile():
                        with package.extractfile(item) as stream:
                            save(stream,stage/target,16*1024*1024,hashes[target])
        else:
            with zipfile.ZipFile(archive) as package:
                for target,expected in hashes.items():
                    if target.startswith(prefix):
                        with package.open(source+target[len(prefix):]) as stream:
                            save(stream,stage/target,256*1024*1024,expected)
        archive.unlink()


def verify(folder, hashes, probe=False):
    if folder.resolve()!=folder or not folder.is_dir():
        raise ValueError('toolsMissing')
    actual={str(p.relative_to(folder)) for p in folder.rglob('*') if p.is_symlink() or not p.is_dir()}
    if actual!=set(hashes):
        raise ValueError('integrity:tools')
    for name,expected in hashes.items():
        target=folder/name
        if target.resolve()!=target or not target.is_file() or target.stat().st_nlink!=1:
            raise ValueError('unsafePath')
        digest=hashlib.sha256()
        with target.open('rb') as stream:
            for block in iter(lambda:stream.read(1024*1024),b''):
                digest.update(block)
        if digest.hexdigest()!=expected:
            raise ValueError('integrity:'+name)
    if probe:
        commands=[([folder/'ffmpeg','-version'],'7.0.2'),([folder/'bombadil/0.9.0/bombadil','--version'],'0.9.0'),
                  ([folder/'browsers/chromium_headless_shell-1259/chrome-headless-shell-linux64/chrome-headless-shell','--version'],'160.0.8195.19'),
                  (['/usr/bin/node','-p',"require(process.argv[1]).chromium.name()",folder/'playwright-core'],'chromium')]
        for args,version in commands:
            result=subprocess.run(args,stdin=subprocess.DEVNULL,capture_output=True,timeout=30)
            if result.returncode or version.encode() not in result.stdout:
                raise ValueError('dependency:'+Path(args[0]).name)
    return len(hashes)


def install(base, hashes, source, progress=None):
    folder=base/'verified-tools-v1'
    if folder.is_symlink():
        raise ValueError('unsafePath')
    if folder.exists():
        try:
            return verify(folder,hashes,True)
        except ValueError as exc:
            if not str(exc).startswith('integrity:'):
                raise
    with tempfile.TemporaryDirectory(dir=base) as temp:
        stage=Path(temp)/'tools'
        stage.mkdir()
        if source=='official':
            download(stage,hashes,progress)
        else:
            root=Path(source)
            if not root.is_absolute() or root.resolve()!=root or not root.is_dir():
                raise ValueError('toolSource')
            for name,expected in hashes.items():
                path=root/name
                if path.resolve()!=path or not path.is_file():
                    raise ValueError('toolSource:'+name)
                with path.open('rb') as stream:
                    save(stream,stage/name,256*1024*1024,expected)
        count=verify(stage,hashes,True)
        if folder.exists():
            # Keep the prior tools available until every replacement has passed verification.
            import ctypes
            libc=ctypes.CDLL(None,use_errno=True)
            if not hasattr(libc,'renameat2') or libc.renameat2(-100,bytes(stage),-100,bytes(folder),2):
                raise ValueError('dependency:renameat2')
        else:
            stage.rename(folder)
        return count
