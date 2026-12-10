"""Prepare a source-only GitHub handoff and disposable local tagged-build rehearsal."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
ROOT_FILES=('.gitattributes','.gitignore','README.md','PROGRESS.md','requirements-testnet.txt',
    'config.example.json','config.paper-fills.example.json','config.testnet.example.json','data/backtest.json')
TREES={'.github':{'.yml','.yaml'},'bandpilot':{'.py','.json'},'tests':{'.py'},'tools':{'.py'},
    'web':{'.html','.js','.css'},'docs':{'.md'},'verifier':{'.txt','.in'}}


def inventory(root=ROOT):
    root=Path(root);files=list(ROOT_FILES)
    for tree,extensions in TREES.items():
        base=root/tree
        if base.is_symlink() or getattr(base,'is_junction',lambda:False)():raise ValueError('Linked source tree rejected')
        for directory,dirs,names in os.walk(root/tree,followlinks=False):
            for name in dirs:
                if (Path(directory)/name).is_symlink() or getattr(Path(directory)/name,'is_junction',lambda:False)():
                    raise ValueError('Linked source directory rejected')
            dirs[:]=[name for name in dirs if name!='__pycache__']
            for name in names:
                path=Path(directory)/name
                if path.suffix not in extensions and path.relative_to(root).as_posix()!='verifier/VERSION':
                    raise ValueError('Unreviewed source handoff file: '+str(path.relative_to(root)))
                files.append(path.relative_to(root).as_posix())
    result={}
    for name in sorted(files):
        path=root/name
        if path.is_symlink() or not path.is_file() or path.stat().st_size>2*1024*1024:raise ValueError('Unsafe/missing source file: '+name)
        result[name]=hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def command_environment():
    # Local rehearsal never needs credentials, host Git overrides or Python import overrides.
    allowed={'SYSTEMROOT','WINDIR','PATH','TEMP','TMP','USERPROFILE','HOMEDRIVE','HOMEPATH','LANG','LC_ALL'}
    env={key:value for key,value in os.environ.items() if key.upper() in allowed}
    env.update(GIT_CONFIG_NOSYSTEM='1',GIT_CONFIG_GLOBAL=os.devnull,GIT_TERMINAL_PROMPT='0')
    return env


def run(args,cwd):
    result=subprocess.run(args,cwd=cwd,capture_output=True,text=True,timeout=120,env=command_environment())
    if result.returncode:raise ValueError('Rehearsal command failed: '+str(args[:3])+' '+result.stderr[-2000:])
    return result.stdout.strip()


def git(args,cwd):return run(['git','-c','core.hooksPath='+str(Path(cwd)/'.no-hooks'),*args],cwd)


def prepare(output,root=ROOT,rehearse=False):
    root=Path(root).resolve();output=Path(output).resolve()
    if output.exists():raise ValueError('Handoff destination must be fresh')
    if output==root or root in output.parents and output.relative_to(root).parts[0]!='data':
        raise ValueError('Place handoff outside source trees (or under ignored data/)')
    before=inventory(root);output.mkdir(parents=True);source=output/'source';source.mkdir()
    for name in before:
        target=source/name;target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(root/name,target)
    copied=inventory(source)
    if copied!=before or inventory(root)!=before:raise ValueError('Source changed during handoff')
    version=(source/'verifier/VERSION').read_text().strip()
    result=dict(status='prepared',version=version,proposed_tag='verifier-v'+version,files=before,
        source_directory=str(source),live_enabled=False,remote_mutations=False,published=False,hosted_ci_observed=False)
    if rehearse:
        checkout=output/'rehearsal';shutil.copytree(source,checkout)
        git(['init','--initial-branch=main'],checkout)
        git(['config','core.autocrlf','false'],checkout)
        git(['add','--all'],checkout)
        tracked=git(['ls-files'],checkout).splitlines()
        if set(tracked)!=set(before):raise ValueError('Git source inventory differs from handoff')
        git(['-c','user.name=BandPilot local rehearsal','-c','user.email=rehearsal@invalid.example',
            'commit','-m','Local activation rehearsal; not publisher provenance'],checkout)
        revision=git(['rev-parse','HEAD'],checkout)
        git(['-c','core.whitespace=cr-at-eol,-blank-at-eof','diff-tree','--check','--root','HEAD'],checkout)
        tag='rehearsal/verifier-v'+version;git(['tag',tag,revision],checkout)
        first=json.loads(run([sys.executable,'-m','bandpilot.verifier_release','build','--output','dist','--revision',revision],checkout))
        clone=output/'recheckout'
        run(['git','clone','--config','core.autocrlf=true','--no-local',str(checkout),str(clone)],output)
        git(['checkout','--detach',tag],clone)
        from bandpilot.soak_recovery import FILES
        for name in FILES:
            relative='bandpilot/'+name
            if hashlib.sha256((clone/relative).read_bytes()).hexdigest()!=before[relative]:
                raise ValueError('Checkout altered frozen lineage bytes: '+relative)
        second=json.loads(run([sys.executable,'-m','bandpilot.verifier_release','build','--output','dist','--revision',revision],clone))
        if first['sha256']!=second['sha256']:raise ValueError('Tagged checkout failed reproducibility')
        if git(['status','--porcelain','--untracked-files=normal'],checkout) or git(['status','--porcelain','--untracked-files=normal'],clone):
            raise ValueError('Build dirtied clean source checkout')
        result['rehearsal']=dict(status='passed',local_only=True,publisher_authenticated=False,commit=revision,
            tag=tag,archive_sha256=first['sha256'],development=first['development'],checkout_autocrlf=True,
            frozen_source_files=len(FILES),source_clean=True)
    (output/'handoff.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',required=True);p.add_argument('--rehearse',action='store_true')
    args=p.parse_args();result=prepare(args.output,rehearse=args.rehearse)
    print(json.dumps({k:v for k,v in result.items() if k!='files'},indent=2))


if __name__=='__main__':
    try:main()
    except (ValueError,OSError,subprocess.SubprocessError) as exc:raise SystemExit('GitHub preparation failed: '+str(exc)) from None
