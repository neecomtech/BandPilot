"""Hard-supervised offline continuous-paper soak. No credential or live mode."""
from dataclasses import dataclass,asdict
from datetime import datetime,timezone
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from .process_limits import ProcessLimits,child_limits
from .worker_lock import WorkerLock

MIB=1024*1024


@dataclass
class SoakLimits:
    hours:int=720
    seconds:float=300
    cpu_seconds:float=240
    memory_mb:int=256
    disk_mb:int=128
    events:int=10000
    orders:int=200
    history:int=5000
    state_mb:int=16

    def validate(self):
        for name,low,high in (('hours',240,20000),('memory_mb',64,4096),('disk_mb',1,4096),
                ('events',1,200000),('orders',0,10000),('history',84,30000),('state_mb',1,128)):
            value=getattr(self,name)
            if type(value) is not int or not low<=value<=high:raise ValueError('Invalid soak '+name+' limit')
        for name in ('seconds','cpu_seconds'):
            value=getattr(self,name)
            if isinstance(value,bool) or not math.isfinite(value) or not 0<value<=86400:raise ValueError('Invalid soak '+name+' limit')
        return self


def atomic(path,value):
    tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(value,indent=2),encoding='utf-8');tmp.replace(path)


def read_json(path,default=None):
    try:
        if path.stat().st_size>32*MIB:return default
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError,ValueError):return default


def disk_usage(root):
    total=0
    for directory,_,files in os.walk(root):
        # Windows Path.stat may briefly open a file with no sharing, racing the
        # worker's atomic report replacement. DirEntry uses enumeration metadata
        # for ordinary Windows files and does not open their contents/handles.
        names=set(files)
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if entry.name not in names:continue
                    try:total+=entry.stat().st_size
                    except FileNotFoundError:pass  # WAL checkpoint/atomic replacement.
        except FileNotFoundError:pass  # A directory disappeared between scans.
    return total


class WorkloadGuard:
    """Exact event/submission guards; sampled history/state and directory limits."""
    def __init__(self,root,limits,event_budget=True):
        self.root,self.limits=root,limits;self.account=None
        self.event_budget=event_budget
        self.usage=dict(events=0,orders=0,history_peak=0,state_peak_bytes=0,disk_peak_bytes=0,stopped=None)

    def stop(self,reason):
        from .paper_extended import ExtendedBound
        self.usage['stopped']=reason;atomic(self.root/'resources.json',self.usage)
        raise ExtendedBound('Soak '+reason+' resource limit reached')

    def __call__(self,runtime,events,phase):
        self.usage['events']=events
        if self.account is not runtime.account:
            self.account=runtime.account
            submit=runtime.account.submit
            def guarded(params):
                from .rate import Deferred
                count=runtime.account.db.execute('SELECT COUNT(*) FROM paper_orders').fetchone()[0]
                if count>=self.limits.orders:
                    self.usage['stopped']='orders';atomic(self.root/'resources.json',self.usage)
                    raise Deferred(2**62,'Soak order cap before local submission')
                return submit(params)
            runtime.account.submit=guarded
            # Bound each SQLite main file; directory/WAL totals are sampled separately.
            for connection in (runtime.store.db,runtime.journal.db,runtime.account.db):
                pages=max(16,self.limits.disk_mb*MIB//(6*connection.execute('PRAGMA page_size').fetchone()[0]))
                connection.execute(f'PRAGMA max_page_count={pages}')
                connection.execute('PRAGMA wal_autocheckpoint=128')
                connection.execute('PRAGMA journal_size_limit=1048576')
        if self.usage['stopped']:self.stop(self.usage['stopped'])
        if self.event_budget and phase=='before' and events>=self.limits.events:self.stop('events')
        # Engine serializes its whole durable history already; inspect its JSON at
        # bounded checkpoints rather than duplicating that work on every quote.
        if phase=='setup' or phase=='after' and events%20==0:
            size=runtime.store.db.execute('SELECT length(CAST(payload AS BLOB)) FROM state WHERE id=1').fetchone()[0]
            self.usage['state_peak_bytes']=max(size,self.usage['state_peak_bytes'])
            if size>self.limits.state_mb*MIB:self.stop('state_bytes')
            engine=runtime.store.load()
            history=max(len(engine.s[name]) for name in ('series','hours','fours','events','trades','cycles'))
            self.usage['history_peak']=max(history,self.usage['history_peak'])
            self.usage['orders']=runtime.account.db.execute('SELECT COUNT(*) FROM paper_orders').fetchone()[0]
            self.usage['disk_peak_bytes']=max(disk_usage(self.root/'workload'),self.usage['disk_peak_bytes'])
            if history>self.limits.history:self.stop('history')
            if self.usage['disk_peak_bytes']>self.limits.disk_mb*MIB:self.stop('disk_bytes')
            atomic(self.root/'resources.json',self.usage)


def snapshot(root,state_mb=16):
    """Read committed WAL state only. Never instantiate a worker or mutate orders."""
    session=root/'workload'/'session';engine=session/'engine.sqlite'
    result=dict(session_created=session.exists(),snapshot_unavailable=False,recovery_required=False,
        position=None,outstanding=[],residuals=[],local_account=None,inventory_may_differ_from_engine=False)
    if not session.exists():return result
    connections=[]
    try:
        def connect(path):
            db=sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=.2,isolation_level=None)
            db.execute('PRAGMA query_only=ON');connections.append(db);return db
        db=connect(engine)
        if db.execute("SELECT value FROM metadata WHERE key='mode'").fetchone()!=('paper-market',):raise ValueError('Mode mismatch')
        size=db.execute('SELECT length(CAST(payload AS BLOB)) FROM state WHERE id=1').fetchone()[0]
        if size>state_mb*MIB:raise ValueError('Snapshot exceeds read budget')
        state=json.loads(db.execute('SELECT payload FROM state WHERE id=1').fetchone()[0])['state']
        terminal=('FILLED','CANCELED','REJECTED','EXPIRED','EXPIRED_IN_MATCH')
        orders=state['execution']['orders']
        pending=[{k:o[k] for k in ('sequence','side','status','reservation','cancel')} for o in orders if o['status'] not in terminal]
        account=connect(session/'account.sqlite')
        account_state=json.loads(account.execute('SELECT payload FROM paper_account WHERE id=1').fetchone()[0])
        submitted=account.execute('SELECT COUNT(*) FROM paper_orders').fetchone()[0]
        model=account.execute('SELECT payload FROM paper_model WHERE id=1').fetchone()
        journal=connect(session/'journal.sqlite')
        if journal.execute('SELECT mode FROM journal_metadata').fetchone()!=('paper-market',):raise ValueError('Journal mode mismatch')
        statuses=[s for s, in journal.execute('SELECT status FROM intents')]
        uncertain=any(s not in terminal and s!='DEFERRED' for s in statuses)
        from .paper_market import PaperRuntime
        from types import SimpleNamespace
        reconciled=PaperRuntime.reconciled(SimpleNamespace(s=state,x=state['execution']),account_state)
        cy=state['cycle']
        result.update(position={k:cy[k] for k in ('qty','cost','spent')} if cy else None,
            outstanding=pending,residuals=[dict(qty=r['qty'],cost=r['cost']) for r in state['residuals']],
            fees=state['fees'],realized=state['realized'],completed_cycles=len(state['cycles']),
            local_account={k:account_state[k] for k in ('cash','inventory','fees')},account_reconciled=reconciled,
            fill_model=json.loads(model[0]) if model else None,orders=len(orders),trades=len(state['trades']),
            submitted_orders=submitted,
            serialized_state_bytes=size,history=max(len(state[name]) for name in ('series','hours','fours','events','trades','cycles')),
            inventory_may_differ_from_engine=not reconciled,
            recovery_required=bool(cy or pending or uncertain or not reconciled),
            worker_status_at_last_commit=state['execution'].get('runtime',{}))
    except (sqlite3.Error,ValueError,KeyError,TypeError,ArithmeticError,IndexError):
        result.update(snapshot_unavailable=True,recovery_required=True,inventory_may_differ_from_engine=True)
    finally:
        for db in connections:db.close()
    return result


def child(root,limits,parent_pid):
    try:
        child_limits(limits.memory_mb*MIB,limits.cpu_seconds,parent_pid)
        # Wait until the parent attaches its OS guard. No workload starts first.
        deadline=time.monotonic()+10
        while not (root/'start.signal').exists():
            if time.monotonic()>deadline:raise RuntimeError('Supervisor did not arm limits')
            time.sleep(.01)
        import socket
        import urllib.request
        def forbidden(*args,**kwargs):raise RuntimeError('External network/subprocess disabled in offline soak')
        socket.create_connection=socket.getaddrinfo=forbidden
        socket.socket.connect=socket.socket.connect_ex=forbidden
        urllib.request.urlopen=forbidden
        subprocess.Popen=forbidden
        from .soak_recovery import run_durable
        report=run_durable(root,limits,WorkloadGuard(root,limits,event_budget=False))
        return 0 if report['status']=='passed' else 2
    except BaseException as exc:
        try:atomic(root/'worker-error.json',dict(error=type(exc).__name__,detail=str(exc)[:300]))
        except Exception:pass
        return 2


def stop_worker(process,guard):
    if guard:guard.stop()
    elif process.poll() is None:process.kill()
    try:process.wait(timeout=2)
    except subprocess.TimeoutExpired:process.kill();process.wait(timeout=2)


def write_report(root,report):
    atomic(root/'report.json',report)
    lines=['# Supervised continuous-paper soak','',f"Status: **{report['status']}**. Live execution disabled. Offline synthetic feed; no credentials or external requests.",'',
        report.get('reason',''),'',f"Completed acceptance checks: {sum(bool(c.get('passed')) for c in report.get('checks',[]))}.",'',
        '```json',json.dumps({k:report.get(k) for k in ('limits','usage','enforcement','end_state')},indent=2),'```','',
        report['operator_action'],'','No cleanup trading occurs after a bound. Retained residuals remain attributable. Synthetic fills/P&L do not establish market profitability.']
    lines+=['','## Checkpoint checks','']+[f"- {'PASS' if c.get('passed') else 'FAIL'}: {c.get('name')}" for c in report.get('checks',[])]
    (root/'REPORT.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')


def run_soak(directory,limits=None,resume=False,extend_budget=False):
    root=Path(directory).resolve()
    if limits is not None:limits.validate()
    if not resume and root.exists() and any(root.iterdir()):raise ValueError('Soak output must be fresh; use explicit --resume for a durable checkpoint')
    if resume and not (root/'soak.sqlite').is_file():raise ValueError('No durable checkpoint; legacy sessions cannot be inferred')
    if not resume and extend_budget:raise ValueError('--extend-budget requires --resume')
    if not resume:root.mkdir(parents=True,exist_ok=True)
    lock=WorkerLock(root);control=None
    try:
        from .soak_recovery import Recovery
        control=Recovery(root,limits if resume else (limits or SoakLimits()).validate(),create=not resume,extend=extend_budget)
        effective=SoakLimits(**control.manifest()['limits']).validate()
        seq,launch=control.begin();attempt=root/'attempts'/f'{seq:04d}';attempt.mkdir(parents=True)
        previous=read_json(root/'workload'/'report.json')
        if previous is not None:
            atomic(attempt/'previous-workload-report.json',previous)
            if not control.progress()['complete'] and launch['reserved_seconds']>0 and launch['reserved_cpu']>0:
                (root/'workload'/'report.json').unlink()
        for name in ('start.signal','worker-error.json','resources.json'):
            path=root/name
            if path.exists():path.unlink()
        remaining=SoakLimits(**{**asdict(effective),'seconds':launch['reserved_seconds'],'cpu_seconds':launch['reserved_cpu']})
        if control.progress()['complete']:
            end=snapshot(root,effective.state_mb)
            report=dict(status='failed' if end['recovery_required'] else 'passed',mode='paper-market',scenario='supervised-offline-soak',
                live_enabled=False,credentials_used=False,external_network_used=False,limits=asdict(effective),
                checks=control.progress()['checks'],usage=dict(events=control.progress()['events'],cpu_seconds=0),duration_seconds=0,
                enforcement={},worker_stopped=True,reason='Completed lineage verified without a worker or clock advance',end_state=end,
                operator_action='Preserve completed lineage and reports')
        elif remaining.seconds<=0 or remaining.cpu_seconds<=0:
            report=dict(status='resource_limited',mode='paper-market',scenario='supervised-offline-soak',live_enabled=False,
                credentials_used=False,external_network_used=False,limits=asdict(effective),checks=[],usage={},duration_seconds=0,
                enforcement={},worker_stopped=True,reason='Cumulative wall/CPU budget exhausted; explicit extension required',
                end_state=snapshot(root,effective.state_mb),operator_action='Preserve lineage; no worker was started')
        else:report=supervise(root,remaining)
        report['attempt_limits']=asdict(remaining);report['limits']=asdict(effective)
        report['lineage']=control.finish(seq,report)
        report['fixture_checkpoint']=control.progress()
        report['checks']=control.progress()['checks']
        report['usage']['events']=control.progress()['events']
        report['source_sha256']=control.manifest()['identity']['source_sha256']
        write_report(attempt,report);write_report(root,report)
        usage=read_json(root/'resources.json')
        if usage is not None:atomic(attempt/'resources.json',usage)
        return report
    finally:
        if control:control.close()
        lock.close()


def supervise(root,limits):
    started=time.monotonic();process=None;guard=None;stop_reason=None;last_usage={}
    report=dict(schema=1,status='running',mode='paper-market',scenario='supervised-offline-soak',live_enabled=False,
        credentials_used=False,external_network_used=False,limits=asdict(limits),checks=[],
        started_at_utc=datetime.now(timezone.utc).isoformat(),usage={},enforcement={})
    report['supervision_sha256']={name:hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
        for name in ('paper_soak.py','process_limits.py','__main__.py')}
    atomic(root/'report.json',report)
    try:
        env={k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','WINDIR','PATH','TEMP','TMP','USERPROFILE','HOMEDRIVE','HOMEPATH','LANG','LC_ALL')}
        env.update(PYTHONUTF8='1',PYTHONIOENCODING='utf-8')
        command=[sys.executable,'-m','bandpilot.paper_soak','--child',str(root),'--parent',str(os.getpid()),'--limits',json.dumps(asdict(limits))]
        options=dict(cwd=Path(__file__).resolve().parents[1],env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        if os.name=='nt':options['creationflags']=subprocess.CREATE_NO_WINDOW
        else:options['start_new_session']=True
        process=subprocess.Popen(command,**options)
        report['worker_pid']=process.pid
        guard=ProcessLimits(process,limits.memory_mb*MIB,limits.cpu_seconds)
        report['enforcement']=dict(backend='Windows Job Object' if os.name=='nt' else 'Linux rlimit and parent-death guard',
            wall='parent hard stop',memory='OS committed-memory cap' if os.name=='nt' else 'OS address-space cap',
            cpu='OS user-time cap plus sampled total CPU',disk='directory sampled at 100 ms plus per-database main-file page caps',
            history='20-event sampled stop; no ledger pruning',events='before feed delivery',orders='before local submission',
            state='20-event sampled serialized-state stop',stdout='discarded; no unbounded logs')
        (root/'start.signal').write_text('armed',encoding='ascii')
        atomic(root/'report.json',report)
        while process.poll() is None:
            if time.monotonic()-started>=limits.seconds:stop_reason='wall_seconds';break
            current=guard.usage()
            for k,v in current.items():last_usage[k]=max(last_usage.get(k,0),v)
            last_usage['disk_peak_bytes']=max(last_usage.get('disk_peak_bytes',0),disk_usage(root/'workload'))
            if current.get('cpu_seconds',0)>=limits.cpu_seconds:stop_reason='cpu_seconds';break
            if last_usage['disk_peak_bytes']>limits.disk_mb*MIB:stop_reason='disk_bytes';break
            time.sleep(min(.1,max(.001,limits.seconds-(time.monotonic()-started))))
    except KeyboardInterrupt:stop_reason='interrupted'
    except Exception as exc:
        stop_reason='supervisor_failure';report['reason']='Worker/OS guard could not start or monitor: '+type(exc).__name__
    finally:
        if process:
            if process.poll() is None:stop_worker(process,guard)
            else:process.wait(timeout=2)
            if guard:
                try:
                    for k,v in guard.usage().items():last_usage[k]=max(last_usage.get(k,0),v)
                except Exception as exc:report['monitor_error']=type(exc).__name__
                finally:guard.close()
            report['worker_returncode']=process.returncode;report['worker_stopped']=process.poll() is not None
        else:report['worker_stopped']=True
    result=read_json(root/'workload'/'report.json',{})
    resource_usage=read_json(root/'resources.json',{})
    report['checks']=result.get('checks',[]);report['workload_status']=result.get('status','unavailable')
    report['source_sha256']=result.get('source_sha256',{})
    report['usage']={**resource_usage,**last_usage}
    if 'events' in result:report['usage']['events']=result['events']
    report['usage']['disk_peak_bytes']=max(resource_usage.get('disk_peak_bytes',0),last_usage.get('disk_peak_bytes',0),disk_usage(root/'workload'))
    if stop_reason=='wall_seconds':report.update(status='timed_out',reason='Hard wall deadline; worker stopped without cleanup trading')
    elif stop_reason=='interrupted':report.update(status='interrupted',reason='Operator interrupted; worker stopped')
    elif stop_reason=='supervisor_failure':report['status']='failed'
    elif stop_reason:report.update(status='resource_limited',reason='Parent resource limit: '+stop_reason)
    elif resource_usage.get('stopped'):report.update(status='resource_limited',reason='Workload resource limit: '+resource_usage['stopped'])
    elif result.get('status')=='bounded':report.update(status='resource_limited',reason=result.get('error','Cumulative fixture budget reached'))
    elif process and process.returncode!=0 and last_usage.get('cpu_seconds',0)>=limits.cpu_seconds*.95:
        report.update(status='resource_limited',reason='OS CPU limit terminated worker')
    elif process.returncode==0 and result.get('status')=='passed':report.update(status='passed',reason='Supervised offline lifecycle and strategy checks passed')
    else:report.update(status='failed',reason='Worker did not complete cleanly; inspect retained workload/checkpoints')
    report['worker_error']=read_json(root/'worker-error.json')
    if report['worker_error'] and report['worker_error'].get('error')=='MemoryError':report.update(status='resource_limited',reason='OS memory allocation limit reached')
    if result.get('error','').startswith('MemoryError:'):report.update(status='resource_limited',reason='OS memory allocation limit reached')
    if 'database or disk is full' in result.get('error','') or 'database or disk is full' in (report['worker_error'] or {}).get('detail',''):
        report.update(status='resource_limited',reason='SQLite main-file page resource limit reached')
    report['end_state']=snapshot(root,limits.state_mb)
    if 'submitted_orders' in report['end_state']:report['usage']['orders']=report['end_state']['submitted_orders']
    for key,source in (('history_peak','history'),('state_peak_bytes','serialized_state_bytes')):
        report['usage'][key]=max(report['usage'].get(key,0),report['end_state'].get(source,0))
    if report['status']=='passed' and report['end_state']['recovery_required']:report.update(status='failed',reason='Final retained state is not fully reconciled')
    report['duration_seconds']=round(time.monotonic()-started,3)
    report['completed_at_utc']=datetime.now(timezone.utc).isoformat()
    report['operator_action']='Resume explicitly on the same offline lineage; preserve all databases and inspect pending action/order recovery' if report['end_state']['recovery_required'] else 'No unresolved cycle/orders; preserve attributable residuals and the fixture/budget lineage'
    write_report(root,report)
    return report


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--child',required=True);parser.add_argument('--limits',required=True);parser.add_argument('--parent',required=True,type=int)
    args=parser.parse_args();limits=SoakLimits(**json.loads(args.limits)).validate()
    raise SystemExit(child(Path(args.child),limits,args.parent))


if __name__=='__main__':main()
