"""Bounded read-only observation of native Linux worker-exit/partial-fixture failures."""
import argparse
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
import traceback
from unittest.mock import patch
from bandpilot import paper_soak
from bandpilot.process_limits import ProcessLimits,child_limits
from bandpilot.soak_recovery import hashes
from .prepare_github import command_environment


def capture_exception(exc,process):
    native={};tb=exc.__traceback__
    while tb:
        if tb.tb_frame.f_code is ProcessLimits.usage.__code__:
            for key in ('status','peak','stat'):
                value=tb.tb_frame.f_locals.get(key)
                native[key]=value[:8192] if isinstance(value,str) else value
        tb=tb.tb_next
    after={}
    for name in ('status','stat'):
        try:after[name]=(Path('/proc')/str(process.pid)/name).read_text()[:8192]
        except Exception as error:after[name]=type(error).__name__+': '+str(error)
    return dict(type=type(exc).__name__,message=str(exc),traceback=traceback.format_exc(limit=12),
        pid=process.pid,native_at_exception=native,native_after_exception=after,
        process_returncode_at_capture=process.returncode)


def traced_guard(output,errors):
    class ObservedLimits(ProcessLimits):
        def usage(self):
            try:return super().usage()
            except Exception as exc:
                data=capture_exception(exc,self.process);errors.append(data)
                try:
                    (output/f'native-error-{len(errors):03d}.json').write_text(json.dumps(data,indent=2),encoding='utf-8')
                except OSError:pass  # Never replace the original guard error.
                raise
    return ObservedLimits


def probe(output,mode,iterations,max_seconds):
    if sys.platform!='linux':raise ValueError('This diagnostic requires native Linux')
    if mode not in ('fixture','exit') or not 1<=iterations<=500 or not 30<=max_seconds<=900:
        raise ValueError('Invalid probe bounds')
    root=Path(output).resolve()
    if root.exists():raise ValueError('Probe output must be fresh')
    root.mkdir(parents=True);started=time.monotonic();records=[];errors=[];stopped=None
    limits=paper_soak.SoakLimits(hours=240,events=2,seconds=60,cpu_seconds=30)
    for index in range(iterations):
        reserve=65 if mode=='fixture' else 3
        if max_seconds-(time.monotonic()-started)<reserve:stopped='wall_reservation';break
        if paper_soak.disk_usage(root)>256*1024*1024:stopped='diagnostic_disk_bytes';break
        trial=root/f'trial-{index+1:03d}';trial.mkdir();guard_class=traced_guard(trial,errors)
        if mode=='fixture':
            # Same original fixture limits and worker; only exceptions are observed.
            with patch.object(paper_soak,'ProcessLimits',guard_class):report=paper_soak.run_soak(trial/'lineage',limits)
            records.append(dict(trial=index+1,status=report['status'],reason=report.get('reason'),
                worker_returncode=report.get('worker_returncode'),workload=paper_soak.read_json(trial/'lineage/workload/report.json')))
            if report['status']!='resource_limited':break
        else:
            command=[sys.executable,'-m','tools.ubuntu_verifier_probe','--exit-child',str(os.getpid())]
            process=subprocess.Popen(command,env=command_environment(),start_new_session=True,
                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            guard=guard_class(process,128*1024*1024,2);deadline=time.monotonic()+2;samples=0;error=None
            try:
                while process.poll() is None:
                    if time.monotonic()>deadline:stopped='exit_worker_wall';break
                    try:guard.usage();samples+=1
                    except Exception as exc:error=type(exc).__name__+': '+str(exc);break
            finally:
                # Preserve an unforced exit observation when a sampler raises.
                if process.poll() is None and error:
                    try:process.wait(timeout=.1)
                    except subprocess.TimeoutExpired:pass
                if process.poll() is None:guard.stop()
                process.wait(timeout=2);guard.close()
            normal=process.returncode==2 and samples>0
            records.append(dict(trial=index+1,status='sampler_error' if error else 'exited' if normal else 'unexpected_worker_exit',error=error,
                samples=samples,worker_returncode=process.returncode))
            if error or stopped or not normal:break
    failure=bool(errors) or bool(records and records[-1]['status'] not in ('resource_limited','exited'))
    result=dict(status='observed_failure' if failure else 'bounded' if stopped else 'passed',
        diagnostic_only=True,production_guard_decisions_unchanged=True,mode=mode,requested_iterations=iterations,
        attempted=len(records),seconds=time.monotonic()-started,max_seconds=max_seconds,stop_reason=stopped,
        records=records,native_errors=errors,limits=asdict(limits) if mode=='fixture' else dict(memory_mb=128,cpu_seconds=2,wall_seconds=2),
        host=dict(os=platform.system(),release=platform.release(),python=platform.python_version(),sqlite=__import__('sqlite3').sqlite_version),
        tool_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),source_sha256=hashes(),live_enabled=False,published=False)
    (root/'probe.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--exit-child',type=int)
    p.add_argument('--output');p.add_argument('--mode',choices=('fixture','exit'),default='fixture')
    p.add_argument('--iterations',type=int,default=150);p.add_argument('--max-seconds',type=float,default=600)
    args=p.parse_args()
    if args.exit_child:
        child_limits(128*1024*1024,2,args.exit_child);time.sleep(.005);return 2
    if not args.output:p.error('--output is required')
    result=probe(args.output,args.mode,args.iterations,args.max_seconds)
    print(json.dumps({k:v for k,v in result.items() if k not in ('records','source_sha256','native_errors')},indent=2))
    return 0 if result['status']=='passed' else 2


if __name__=='__main__':raise SystemExit(main())
