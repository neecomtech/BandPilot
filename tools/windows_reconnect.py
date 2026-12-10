"""Bounded, credential-free investigation of the durable disconnect/backfill boundary.

Runs the stock supervisor/worker, keeps every attempt and workload report, and never
exports these diagnostic sessions as a verifier release or resets their budgets.
"""
import argparse
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
import time
from bandpilot.paper_soak import SoakLimits,run_soak,read_json,disk_usage
from bandpilot.soak_recovery import hashes


def sampler_child(root,seconds,parent):
    from bandpilot.process_limits import child_limits
    child_limits(128*1024*1024,30,parent)
    root=Path(root);deadline=time.monotonic()+10
    while not (root/'armed.signal').exists():
        if time.monotonic()>deadline:raise RuntimeError('Race sampler was not armed')
        time.sleep(.005)
    deadline=time.monotonic()+seconds;calls=0
    while time.monotonic()<deadline:
        disk_usage(root);calls+=1
    print(json.dumps(dict(samples=calls)))


def stat_race(output,seconds=5):
    """Exercise actual concurrent stock disk sampling/report replacement, without accounts."""
    from bandpilot.paper_soak import atomic
    from bandpilot.process_limits import ProcessLimits
    from .prepare_github import command_environment
    if not 1<=seconds<=30:raise ValueError('Race duration must be 1–30 seconds')
    output=Path(output).resolve()
    if output.exists():raise ValueError('Race output must be fresh')
    output.mkdir(parents=True);work=output/'workload';work.mkdir();target=work/'report.json'
    atomic(target,dict(sequence=0,diagnostic_only=True))
    command=[sys.executable,'-m','tools.windows_reconnect','--sampler-child',str(work),'--race-seconds',str(seconds),'--sampler-parent',str(os.getpid())]
    options=dict(stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=command_environment())
    if os.name=='nt':options['creationflags']=subprocess.CREATE_NO_WINDOW
    else:options['start_new_session']=True
    process=subprocess.Popen(command,**options);guard=None;errors=[];error_count=0;writes=0;started=time.monotonic()
    try:
        guard=ProcessLimits(process,128*1024*1024,30)
        (work/'armed.signal').write_text('armed')
        while time.monotonic()-started<seconds:
            try:atomic(target,dict(sequence=writes+1,diagnostic_only=True));writes+=1
            except OSError as exc:
                error_count+=1
                if len(errors)<32:errors.append(dict(type=type(exc).__name__,errno=exc.errno,winerror=getattr(exc,'winerror',None),filename=exc.filename,filename2=getattr(exc,'filename2',None),message=str(exc)))
        stdout,stderr=process.communicate(timeout=3)
    finally:
        if process.poll() is None:
            if guard:guard.stop()
            else:process.kill()
            process.wait(timeout=3)
        if guard:guard.close()
    try:samples=json.loads(stdout)['samples']
    except (ValueError,KeyError,TypeError):samples=0
    result=dict(status='sampler_failed' if process.returncode or not samples else 'observed_io_failure' if errors else 'passed',diagnostic_only=True,accounts_used=False,
        writes=writes,seconds=time.monotonic()-started,errors=errors,error_count=error_count,sampler_returncode=process.returncode,
        sampler_stdout=stdout,sampler_stderr=stderr,python=platform.python_version(),
        source_sha256=hashes(),tool_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),live_enabled=False)
    (output/'race.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    return result


def fault_child():
    """One real Windows sharing denial at the archived failure boundary; diagnostic only."""
    from bandpilot import paper_soak
    root=Path(sys.argv[sys.argv.index('--child')+1]);marker=root/'injected-sharing.json'
    original=paper_soak.atomic;fired=False
    def atomic(path,value):
        nonlocal fired
        checks=value.get('checks',[]) if isinstance(value,dict) else []
        if fired or marker.exists() or path!=root/'workload'/'report.json' or not checks or checks[-1]['name']!='disconnect':
            return original(path,value)
        fired=True;handle=None;kernel=None
        try:
            if os.name=='nt':
                import ctypes
                from ctypes import wintypes
                kernel=ctypes.WinDLL('kernel32',use_last_error=True)
                kernel.CreateFileW.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,ctypes.c_void_p,wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
                kernel.CreateFileW.restype=wintypes.HANDLE
                kernel.CloseHandle.argtypes=[wintypes.HANDLE]
                handle=kernel.CreateFileW(str(path),0x80,0,None,3,0,None)
                if handle==ctypes.c_void_p(-1).value:raise ctypes.WinError(ctypes.get_last_error())
                return original(path,value)
            raise PermissionError(13,'Injected checkpoint sharing denial',str(path))
        except OSError as exc:
            marker.write_text(json.dumps(dict(diagnostic_only=True,native_windows=os.name=='nt',error=str(exc),
                type=type(exc).__name__,winerror=getattr(exc,'winerror',None),boundary='after_disconnect_check_before_backfill')),encoding='utf-8')
            raise
        finally:
            if kernel and handle and handle!=ctypes.c_void_p(-1).value:kernel.CloseHandle(handle)
    paper_soak.atomic=atomic
    paper_soak.main()


def investigate(output,iterations=20,max_seconds=180,full=False,fault=False):
    if not 1<=iterations<=100 or not 30<=max_seconds<=3600:raise ValueError('Invalid investigation bounds')
    output=Path(output).resolve()
    if output.exists():raise ValueError('Investigation output must be fresh')
    output.mkdir(parents=True)
    started=time.monotonic();records=[];failures=[];stopped=None
    seconds=180 if full else 20
    limits=SoakLimits(hours=240,seconds=seconds,cpu_seconds=150 if full else 15,events=2)
    original_popen=subprocess.Popen
    def spawn(command,**kwargs):
        command=list(command)
        if fault and '--child' in command and Path(command[command.index('--child')+1]).name=='resumed':
            module=command.index('bandpilot.paper_soak');command[module]='tools.windows_reconnect'
            command.insert(module+1,'--fault-child')
        return original_popen(command,**kwargs)
    def launch(*args,**kwargs):
        if not fault:return run_soak(*args,**kwargs)
        from unittest.mock import patch
        with patch('bandpilot.paper_soak.subprocess.Popen',side_effect=spawn):return run_soak(*args,**kwargs)
    def record(trial,stage,path,report,expected):
        workload=read_json(path/'workload'/'report.json')
        item=dict(trial=trial,stage=stage,path=str(path),expected=expected,status=report['status'],
            worker_returncode=report.get('worker_returncode'),reason=report.get('reason'),
            workload_error=(workload or {}).get('error'),cursor=report.get('fixture_checkpoint',{}).get('cursor'),
            pending=report.get('fixture_checkpoint',{}).get('pending'),events=report.get('lineage',{}).get('reserved_feed_events'))
        records.append(item)
        if report['status']!=expected:failures.append(item)
        return not failures
    for trial in range(1,iterations+1):
        # Reserve room for bounded workers before starting another trial.
        if max_seconds-(time.monotonic()-started)<seconds*(2 if full else 1)+5:
            stopped='investigation_wall_reservation';break
        if disk_usage(output)>256*1024*1024:stopped='investigation_disk_bytes';break
        root=output/f'trial-{trial:03d}';root.mkdir()
        baseline=None
        if full:
            baseline=launch(root/'baseline',replace(limits,events=10000))
            if not record(trial,'baseline',root/'baseline',baseline,'passed'):break
        source=root/'resumed'
        first=launch(source,limits)
        if not record(trial,'partial',source,first,'resource_limited'):break
        resumed=launch(source,replace(limits,events=10000 if full else 4),resume=True,extend_budget=True)
        if fault:
            if not record(trial,'sharing_fault',source,resumed,'failed'):break
            state=resumed['fixture_checkpoint']
            if state['cursor']!=14 or state['pending'] is not None or state['events']!=4 or state['fixture']['feed_ready']:
                failures.append(dict(trial=trial,stage='fault_signature',error='Fault did not match archived checkpoint boundary'));break
            resumed=launch(source,resume=True)
        if not record(trial,'resume',source,resumed,'passed' if full else 'resource_limited'):break
        if not full:
            checkpoint=resumed['fixture_checkpoint']
            if checkpoint['cursor']!=18 or checkpoint['pending'] is not None or not checkpoint['fixture']['feed_ready']:
                failures.append(dict(trial=trial,stage='checkpoint',error='Did not cross disconnect/backfill/cancel boundary'));break
        else:
            for key in ('local_account','fees','realized','completed_cycles','residuals','submitted_orders','trades'):
                if resumed['end_state'][key]!=baseline['end_state'][key]:
                    failures.append(dict(trial=trial,stage='financial_equivalence',field=key));break
            if failures:break
            final=launch(source,resume=True)
            if not record(trial,'completed_read_only',source,final,'passed'):break
            if 'worker_pid' in final:raise AssertionError('Completed verification started a worker')
    result=dict(status='observed_failure' if failures else 'bounded' if stopped else 'passed',
        diagnostic_only=True,stock_worker=not fault,fault_injection=fault,full_profile=full,requested_iterations=iterations,
        completed_trials=sum(r['stage']==('completed_read_only' if full else 'resume') and r['status']==r['expected'] for r in records),
        attempted_trials=max((r['trial'] for r in records),default=0),seconds=time.monotonic()-started,
        max_seconds=max_seconds,stop_reason=stopped,records=records,failures=failures,
        host=dict(os=platform.system(),release=platform.release(),python=platform.python_version(),
            sqlite=sqlite3.sqlite_version,executable=sys.executable,flags=str(sys.flags)),
        tool_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),source_sha256=hashes(),
        live_enabled=False,published=False)
    (output/'investigation.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    return result


def main():
    if '--fault-child' in sys.argv:
        sys.argv.remove('--fault-child');fault_child();return 0
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output');p.add_argument('--iterations',type=int,default=20)
    p.add_argument('--max-seconds',type=float,default=180);p.add_argument('--full',action='store_true')
    p.add_argument('--stat-race',action='store_true');p.add_argument('--race-seconds',type=float,default=5)
    p.add_argument('--sampler-child')
    p.add_argument('--sampler-parent',type=int);p.add_argument('--fault-checkpoint',action='store_true')
    a=p.parse_args()
    if a.sampler_child:sampler_child(a.sampler_child,a.race_seconds,a.sampler_parent);return 0
    if not a.output:p.error('--output is required')
    result=stat_race(a.output,a.race_seconds) if a.stat_race else investigate(a.output,a.iterations,a.max_seconds,a.full,a.fault_checkpoint)
    print(json.dumps({k:v for k,v in result.items() if k not in ('records','source_sha256','errors')},indent=2))
    return 0 if result['status']=='passed' else 2


if __name__=='__main__':raise SystemExit(main())
