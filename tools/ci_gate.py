"""Credential-free CI evidence, fixture production and cross-platform verifier checks."""
import argparse
import json
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from bandpilot.verifier_release import extract_release

def host():return dict(os=platform.system(),release=platform.release(),machine=platform.machine(),python=platform.python_version(),sqlite=sqlite3.sqlite_version)
def save(path,data):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(data,indent=2),encoding='utf-8')

def suite(evidence):
    started=time.monotonic();tests=unittest.defaultTestLoader.discover('tests')
    result=unittest.TextTestRunner(verbosity=2).run(tests)
    save(evidence,dict(status='passed' if result.wasSuccessful() and not result.skipped else 'failed',host=host(),tests=result.testsRun,
        failures=len(result.failures),errors=len(result.errors),skipped=len(result.skipped),seconds=time.monotonic()-started,live_enabled=False))
    return 0 if result.wasSuccessful() and not result.skipped else 2

def release_archive(directory):
    files=list(Path(directory).rglob('bandpilot-verifier-*.zip'))
    if len(files)!=1:raise ValueError('Expected exactly one verifier distribution')
    return files[0],Path(str(files[0])+'.sha256').read_text(encoding='ascii').split()[0]

def verify_all(release,fixtures,evidence,expected_producers):
    archive,checksum=release_archive(release);packages=sorted(Path(fixtures).rglob('*.zip'))
    if len(packages)!=expected_producers:raise ValueError('Cross-platform fixture count mismatch')
    results=[]
    with tempfile.TemporaryDirectory(prefix='bandpilot-ci-consumer-') as d:
        root=Path(d);launcher=extract_release(archive,root/'verifier',checksum)
        for index,package in enumerate(packages):
            digest=Path(str(package)+'.sha256').read_text(encoding='ascii').split()[0]
            command=[sys.executable,'-I','-S',str(launcher),'--archive',str(package.resolve()),'--expected-sha256',digest,
                '--restore-directory',str(root/('restored-'+str(index)))]
            result=subprocess.run(command,cwd=root,capture_output=True,text=True,timeout=120)
            if result.returncode!=0:raise ValueError('Distribution failed foreign bundle: '+package.name+' '+result.stderr+' '+result.stdout)
            data=json.loads(result.stdout)
            if data['status']!='passed' or data['live_enabled'] is not False:raise ValueError('Invalid verifier result')
            results.append(dict(producer=package.stem,package_sha256=digest,verifier_version=data['verifier_version'],facts=data['facts']))
    save(evidence,dict(status='passed',consumer=host(),release_sha256=checksum,verified=len(results),results=results,live_enabled=False))

def produce(output,label,release):
    from bandpilot.paper_soak import run_soak,SoakLimits
    from bandpilot.soak_portable import export_lineage
    import re
    if not re.fullmatch('[A-Za-z0-9_.-]+',label):raise ValueError('Invalid producer label')
    root=Path(output).resolve();root.mkdir(parents=True,exist_ok=True)
    session=root/'lineage';report=run_soak(session,SoakLimits(hours=240,events=2,seconds=60,cpu_seconds=30))
    if report['status']!='resource_limited' or not report['end_state']['account_reconciled']:raise ValueError('Producer did not retain reconciled partial inventory')
    (session/'unicode café.txt').write_text('Portable cross-platform evidence',encoding='utf-8')
    fixtures=root/'fixtures';fixtures.mkdir()
    export=export_lineage(session,fixtures/(label+'.zip'))
    save(fixtures/'producer.json',dict(status='passed',label=label,host=host(),enforcement=report['enforcement'],package=export,live_enabled=False))
    verify_all(release,fixtures,root/'distribution-smoke.json',1)

def compare(expected,actual):
    first,one=release_archive(expected);second,two=release_archive(actual)
    from bandpilot.soak_integrity import file_hash
    if first.name!=second.name or one!=two or file_hash(first)!=one or file_hash(second)!=two:
        raise ValueError('Release rebuild differs from the distribution tested on all platforms')
    print(json.dumps(dict(status='passed',tested_release_sha256=one)))

def main():
    p=argparse.ArgumentParser();sub=p.add_subparsers(dest='command',required=True)
    a=sub.add_parser('suite');a.add_argument('--evidence',required=True)
    a=sub.add_parser('produce');a.add_argument('--output',required=True);a.add_argument('--label',required=True);a.add_argument('--release',required=True)
    a=sub.add_parser('verify');a.add_argument('--release',required=True);a.add_argument('--fixtures',required=True);a.add_argument('--evidence',required=True);a.add_argument('--expected-producers',type=int,required=True)
    a=sub.add_parser('compare');a.add_argument('--expected',required=True);a.add_argument('--actual',required=True)
    args=p.parse_args()
    if args.command=='suite':raise SystemExit(suite(args.evidence))
    if args.command=='produce':produce(args.output,args.label,args.release)
    elif args.command=='verify':verify_all(args.release,args.fixtures,args.evidence,args.expected_producers)
    else:compare(args.expected,args.actual)

if __name__=='__main__':main()
