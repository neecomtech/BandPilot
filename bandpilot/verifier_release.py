"""Reproducible verifier distribution builder and externally pinned release check."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from .soak_seals import canonical,digest
from .soak_integrity import file_hash
from .soak_portable import safe_name,central_directory_bounds

ROOT=Path(__file__).resolve().parents[1]

def source_revision(revision):
    if revision is None:return None
    if not re.fullmatch('[0-9a-f]{40}',revision):raise ValueError('Official source revision must be a full lowercase Git commit SHA')
    head=subprocess.run(['git','rev-parse','HEAD'],cwd=ROOT,capture_output=True,text=True,check=True).stdout.strip()
    dirty=subprocess.run(['git','status','--porcelain','--untracked-files=normal'],cwd=ROOT,capture_output=True,text=True,check=True).stdout
    if head!=revision or dirty:raise ValueError('Official builds require the exact clean Git revision')
    return head

def build(output,revision=None,version=None):
    from .soak_recovery import FILES,hashes
    declared=(ROOT/'verifier/VERSION').read_text(encoding='utf-8').strip()
    version=version or declared
    if not re.fullmatch(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)',version) or version!=declared:raise ValueError('Version must match verifier/VERSION (X.Y.Z)')
    revision=source_revision(revision)
    output=Path(output).resolve();output.mkdir(parents=True,exist_ok=True)
    archive=output/f'bandpilot-verifier-{version}.zip'
    sidecar=Path(str(archive)+'.sha256')
    if archive.exists() or sidecar.exists():raise ValueError('Versioned release artifacts already exist; never overwrite a release')
    files={('bandpilot/'+name):(ROOT/'bandpilot'/name).read_bytes() for name in FILES}
    files['bandpilot/__init__.py']=(ROOT/'bandpilot/__init__.py').read_bytes()
    files['bandpilot/trusted_verifier.py']=(ROOT/'bandpilot/trusted_verifier.py').read_bytes()
    files['VERSION']=(version+'\n').encode()
    files['README.txt']=(ROOT/'verifier/README.txt').read_bytes()
    manifest=dict(schema=1,version=version,source_revision=revision,development=revision is None,
        python=['3.11','3.12','3.13','3.14'],capabilities=['verify','restore'],bundle_format='bandpilot-lineage-bundle-v1',
        lineage_source_sha256=hashes(),files={name:dict(bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest()) for name,raw in sorted(files.items())})
    raw=canonical(manifest).encode();manifest_sha=hashlib.sha256(raw).hexdigest()
    launcher=(ROOT/'verifier/launcher.py.in').read_text(encoding='utf-8').replace('@VERSION@',version).replace('@MANIFEST_SHA256@',manifest_sha).encode()
    files.update({'RELEASE.json':raw,'verify.py':launcher})
    temporary=archive.with_suffix('.partial')
    if temporary.exists():raise ValueError('Release staging file exists; inspect it before retrying')
    with zipfile.ZipFile(temporary,'w',compression=zipfile.ZIP_STORED) as stream:
        for name,content in sorted(files.items()):
            info=zipfile.ZipInfo(name,(1980,1,1,0,0,0));info.compress_type=zipfile.ZIP_STORED
            info.external_attr=(stat.S_IFREG|0o600)<<16;stream.writestr(info,content)
    checksum=file_hash(temporary)
    verification=check_release(temporary,checksum)
    if verification['status']!='passed':raise ValueError('Built verifier failed self-check')
    if archive.exists() or sidecar.exists():raise ValueError('Release destination appeared during build')
    os.rename(temporary,archive)
    with sidecar.open('x',encoding='ascii') as handle:handle.write(checksum+'  '+archive.name+'\n')
    result=dict(status='passed',version=version,archive=str(archive),sha256=checksum,manifest_sha256=manifest_sha,
        source_revision=revision,development=revision is None,files=len(files),live_enabled=False)
    (output/f'bandpilot-verifier-{version}.build.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    return result

def extract_release(archive,destination,expected_sha256):
    archive=Path(archive).resolve();destination=Path(destination).resolve()
    if not re.fullmatch('[0-9a-fA-F]{64}',expected_sha256) or file_hash(archive)!=expected_sha256.lower():raise ValueError('External release SHA256 mismatch')
    if archive.stat().st_size>16*1024*1024:raise ValueError('Verifier release exceeds 16-MiB bound')
    central_directory_bounds(archive)
    if destination.exists():raise ValueError('Verifier installation directory must be fresh')
    destination.mkdir(parents=True)
    with zipfile.ZipFile(archive) as stream:
        infos=stream.infolist();names=set();total=0
        if len(infos)>128:raise ValueError('Release member limit exceeded')
        for info in infos:
            safe_name(info.filename);key=info.filename.casefold();total+=info.file_size
            if key in names or info.is_dir() or stat.S_IFMT(info.external_attr>>16) not in (0,stat.S_IFREG) or info.flag_bits&1 or info.file_size>2*1024*1024 or total>16*1024*1024:
                raise ValueError('Unsafe verifier release member')
            names.add(key)
        for info in infos:
            target=destination/info.filename;target.parent.mkdir(parents=True,exist_ok=True)
            with stream.open(info) as source,target.open('xb') as handle:shutil.copyfileobj(source,handle,65536)
    if file_hash(archive)!=expected_sha256.lower():raise ValueError('Verifier release changed during extraction')
    return destination/'verify.py'

def check_release(archive,expected_sha256):
    with tempfile.TemporaryDirectory(prefix='bandpilot-verifier-check-') as folder:
        launcher=extract_release(archive,Path(folder)/'release',expected_sha256)
        manifest_raw=(launcher.parent/'RELEASE.json').read_bytes()
        if len(manifest_raw)>1024*1024:raise ValueError('Release manifest too large')
        metadata=json.loads(manifest_raw)
        if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+',metadata['version']):raise ValueError('Invalid release version')
        expected=(ROOT/'verifier/launcher.py.in').read_text(encoding='utf-8').replace('@VERSION@',metadata['version']).replace('@MANIFEST_SHA256@',hashlib.sha256(manifest_raw).hexdigest()).encode()
        if launcher.read_bytes()!=expected:raise ValueError('Unrecognized verifier bootstrap; do not execute this release')
        process=subprocess.run([sys.executable,'-I','-S',str(launcher),'--self-check'],cwd=folder,capture_output=True,text=True,timeout=30)
        if process.returncode!=0:raise ValueError('Verifier bootstrap self-check failed: '+process.stderr.strip())
        result=json.loads(process.stdout)
        if result.get('status')!='passed' or result.get('live_enabled') is not False:raise ValueError('Invalid verifier self-check result')
        return result

def main():
    parser=argparse.ArgumentParser(description='Build/check a versioned offline verifier distribution')
    commands=parser.add_subparsers(dest='command',required=True)
    b=commands.add_parser('build');b.add_argument('--output',required=True);b.add_argument('--revision');b.add_argument('--version')
    c=commands.add_parser('check');c.add_argument('--archive',required=True);c.add_argument('--expected-sha256',required=True)
    a=parser.parse_args()
    result=build(a.output,a.revision,a.version) if a.command=='build' else check_release(a.archive,a.expected_sha256)
    print(json.dumps(result,indent=2))

if __name__=='__main__':
    try:main()
    except (ValueError,OSError,subprocess.SubprocessError) as exc:raise SystemExit('Verifier release: '+str(exc)) from None
