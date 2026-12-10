"""Versioned offline fixture actions and non-resetting soak budget lineage."""
from dataclasses import asdict
from datetime import datetime,timezone
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import uuid
from .engine import Config,D,HOUR
from .paper_acceptance import FixtureMarket
from .paper_fills import FillModel
from .paper_market import PaperRuntime

MODEL=FillModel(latency_ms=1000,interval_ms=1000,fraction='.4',timeout_ms=10000)
FILES=('soak_recovery.py','paper_soak.py','paper_market.py','paper_fills.py','fixture.py',
       'paper_acceptance.py','engine.py','execution.py','feed.py','dispatcher.py','testnet.py','process_limits.py',
       'store.py','preflight.py','rate.py','worker_lock.py','soak_seals.py','soak_integrity.py','soak_migration.py',
       'migrations/durable-v1-baseline.json','soak_adapters.py','soak_portable.py','migrations/durable-v2-baseline.json')


def stamp():return datetime.now(timezone.utc).isoformat()
def hashes():return {name:hashlib.sha256((Path(__file__).parent/name).read_bytes()).hexdigest() for name in FILES}
def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'))


class DurableFixture(FixtureMarket):
    durable_offline=True
    def dump(self,feed_ready=True):
        return {**{k:getattr(self,k) for k in ('index','time','tick','step','minimum','status','rules_error')},'feed_ready':feed_ready}
    def restore(self,value):
        for key in ('index','time','tick','step','minimum','status','rules_error'):setattr(self,key,value[key])


class Recovery:
    def __init__(self,root,limits=None,create=False,extend=False):
        self.root=Path(root);path=self.root/'soak.sqlite'
        if any((self.root/name).exists() for name in ('migration-in-progress.json','portable-in-progress.json')):raise ValueError('Migration/portable restore has not been finalized')
        if not create and not path.is_file():raise ValueError('No durable fixture checkpoint; legacy soaks cannot be guessed or migrated')
        self.db=sqlite3.connect(path,isolation_level=None,timeout=2)
        try:
            if create:
                self.db.execute('PRAGMA journal_mode=WAL')
                self.db.execute('BEGIN IMMEDIATE')
                self.db.execute('CREATE TABLE manifest(id INTEGER PRIMARY KEY,payload TEXT)')
                self.db.execute('CREATE TABLE progress(id INTEGER PRIMARY KEY,payload TEXT)')
                self.db.execute('CREATE TABLE launches(id INTEGER PRIMARY KEY,payload TEXT)')
                fixture=DurableFixture(limits.hours+100)
                identity=dict(protocol='durable-offline-soak-v2',mode='paper-market',lineage=uuid.uuid4().hex,
                    hours=limits.hours,model=asdict(MODEL),strategy=asdict(Config()),source_sha256=hashes(),
                    fixture_sha256=hashlib.sha256(canonical(fixture.bars).encode()).hexdigest())
                manifest=dict(identity=identity,identity_sha256=hashlib.sha256(canonical(identity).encode()).hexdigest(),
                    limits=asdict(limits),revisions=[dict(at=stamp(),limits=asdict(limits),reason='initial')])
                self.db.execute('INSERT INTO manifest VALUES(1,?)',(canonical(manifest),))
                self.db.execute('INSERT INTO progress VALUES(1,?)',(canonical(dict(cursor=0,events=0,fixture=fixture.dump(),
                    pending=None,checks=[],variables={},engine_session=None,complete=False)),))
                from .soak_seals import initialize
                try:initialize(self.db);self.db.execute('COMMIT')
                except BaseException:self.db.execute('ROLLBACK');raise
            manifest=self.manifest()
            identity=manifest['identity']
            if manifest['limits']['hours']!=identity['hours'] or manifest['revisions'][-1]['limits']!=manifest['limits']:raise ValueError('Budget revision lineage mismatch')
            if identity['protocol']!='durable-offline-soak-v2':raise ValueError('Explicit versioned migration required; this runner accepts durable v2 only')
            from .soak_seals import verify
            verify(self.db)
            if identity.get('migration'):
                from .soak_integrity import verify_receipt
                verify_receipt(self.root,manifest,deep=True)
            if identity['mode']!='paper-market' or identity['model']!=asdict(MODEL):raise ValueError('Offline source/model mode mismatch')
            if hashlib.sha256(canonical(identity).encode()).hexdigest()!=manifest['identity_sha256']:raise ValueError('Fixture identity checksum mismatch')
            if identity['source_sha256']!=hashes():raise ValueError('Soak source changed; preserve this lineage for explicit migration')
            fixture=DurableFixture(identity['hours']+100)
            if hashlib.sha256(canonical(fixture.bars).encode()).hexdigest()!=identity['fixture_sha256']:raise ValueError('Fixture data changed')
            self.market=fixture
            progress=self.progress();self.validate_progress(progress)
            if limits is not None and asdict(limits)!=manifest['limits']:
                if not extend:raise ValueError('Budget changes require explicit --extend-budget; usage is never reset')
                old=manifest['limits'];new=asdict(limits)
                if new['hours']!=old['hours'] or any(new[k]<old[k] for k in old if k!='hours'):
                    raise ValueError('Resume preserves the original horizon and cannot reduce lineage ceilings')
                manifest['limits']=new;manifest['revisions'].append(dict(at=stamp(),limits=new,reason='explicit extension'))
                self.write('manifest',1,manifest)
            self.market.restore(progress['fixture'])
        except (sqlite3.Error,KeyError,TypeError,IndexError) as exc:
            self.db.close();raise ValueError('Durable soak checkpoint is incomplete or corrupt') from exc
        except BaseException:self.db.close();raise

    def manifest(self):return json.loads(self.db.execute('SELECT payload FROM manifest WHERE id=1').fetchone()[0])
    def progress(self):return json.loads(self.db.execute('SELECT payload FROM progress WHERE id=1').fetchone()[0])
    def write(self,table,key,value):
        from .soak_seals import write
        write(self.db,table,key,value)
    def save(self,value):self.write('progress',1,value)
    def validate_progress(self,p):
        if type(p['cursor']) is not int or p['cursor']<0 or type(p['events']) is not int or p['events']<0:raise ValueError('Invalid persisted cursor/budget')
        if not 84<=p['fixture']['index']<len(self.market.bars):raise ValueError('Invalid fixture index')
        if p['pending'] and p['pending']['cursor']!=p['cursor']:raise ValueError('Pending action/cursor mismatch')
        steps=plan(self.manifest()['identity']['hours'])
        if p['cursor']>len(steps) or p['complete'] and p['cursor']!=len(steps):raise ValueError('Invalid completed fixture cursor')
        previous=steps[:p['cursor']]
        event_kinds=('quote','candle','duplicate')
        expected=sum(op[0] in event_kinds for op in previous)
        if p['pending']:
            if p['cursor']==len(steps) or p['pending']['operation']!=list(steps[p['cursor']]):raise ValueError('Pending plan mismatch')
            expected+=p['pending']['operation'][0] in event_kinds
        if expected!=p['events']:raise ValueError('Fixture cursor/event budget lineage mismatch')
        if p['fixture']['index']!=84+sum(op[0]=='candle' for op in previous):raise ValueError('Fixture index/cursor mismatch')
        names=[op[1] for op in previous if op[0]=='check']
        if p['checks']!=[dict(name=name,passed=True) for name in names]:raise ValueError('Acceptance checkpoint history mismatch')
        start=self.market.bars[p['fixture']['index']]['time']
        if not start<=p['fixture']['time']<start+HOUR:raise ValueError('Invalid persisted fixture clock')
        # Reconstruct only deterministic feed/control metadata, never trading.
        # This detects a clock/rule rewind even when its index remains plausible.
        ready=True;last_quote=None
        def simulate(op):
            nonlocal ready,last_quote
            frame=None
            if op[0]=='quote':self.market.time+=op[2];frame=self.market.quote(op[1]);last_quote=frame
            elif op[0]=='candle':frame=self.market.advance()
            elif op[0]=='duplicate':frame=last_quote
            elif op[0]=='rules':setattr(self.market,op[1],op[2])
            elif op[0]=='expiry':self.market.time+=MODEL.timeout_ms
            elif op[0]=='disconnect':ready=False
            elif op[0]=='backfill':ready=True
            return frame
        for op in previous:simulate(op)
        if self.market.dump(ready)!=p['fixture']:raise ValueError('Fixture clock/rules differ from durable action cursor')
        if p['pending']:
            frame=simulate(steps[p['cursor']])
            if frame!=p['pending']['frame'] or self.market.dump(ready)!=p['pending']['after']:raise ValueError('Pending event differs from source fixture')

    def launches(self):return [(i,json.loads(raw)) for i,raw in self.db.execute('SELECT id,payload FROM launches ORDER BY id')]
    def begin(self):
        records=self.launches()
        if len(records)>=1000:raise ValueError('Soak launch history limit reached')
        for expected,(i,row) in enumerate(records,1):
            if i!=expected or row['parent']!=(i-1 if i>1 else None):raise ValueError('Launch ancestry mismatch')
            for used,reserved in (('charged_seconds','reserved_seconds'),('charged_cpu','reserved_cpu')):
                values=(row.get(used,0),row[reserved])
                if any(type(v) not in (int,float) or not math.isfinite(v) for v in values) or not 0<=values[0]<=values[1]:raise ValueError('Invalid launch budget charge')
        # A vanished supervisor has no trustworthy final CPU/wall accounting.
        # Charge its complete reserved allowance rather than silently refunding.
        for i,row in records:
            if row['status']=='running':
                p=self.progress()
                row.update(status='abandoned',charged_seconds=row['reserved_seconds'],charged_cpu=row['reserved_cpu'],completed_at=stamp(),
                    events_after=p['events'],cursor_after=p['cursor'],fixture_after=p['fixture'],pending_action=p['pending'])
                self.write('launches',i,row)
                archive=self.root/'attempts'/f'{i:04d}';archive.mkdir(parents=True,exist_ok=True)
                target=archive/'abandoned.json'
                if not target.exists():
                    temporary=target.with_suffix('.tmp');temporary.write_text(canonical(row),encoding='utf-8');temporary.replace(target)
        records=self.launches();limits=self.manifest()['limits']
        wall=sum(r.get('charged_seconds',0) for _,r in records);cpu=sum(r.get('charged_cpu',0) for _,r in records)
        row=dict(status='running',started_at=stamp(),parent=records[-1][0] if records else None,
            reserved_seconds=max(0,limits['seconds']-wall),reserved_cpu=max(0,limits['cpu_seconds']-cpu),
            limits=limits,events_before=self.progress()['events'])
        seq=len(records)+1
        self.write('launches',seq,row)
        return seq,row

    def finish(self,seq,report):
        row=json.loads(self.db.execute('SELECT payload FROM launches WHERE id=?',(seq,)).fetchone()[0])
        row.update(status=report['status'],completed_at=stamp(),report=f'attempts/{seq:04d}/report.json',
            charged_seconds=min(row['reserved_seconds'],report['duration_seconds']),
            charged_cpu=min(row['reserved_cpu'],report['usage'].get('cpu_seconds',row['reserved_cpu'] if report.get('worker_pid') else 0)),
            events_after=self.progress()['events'])
        self.write('launches',seq,row)
        return dict(id=self.manifest()['identity']['lineage'],attempt=seq,parent_attempt=row['parent'],
            identity_sha256=self.manifest()['identity_sha256'],
            limits=self.manifest()['limits'],revisions=self.manifest()['revisions'],
            charged_seconds=sum(r.get('charged_seconds',0) for _,r in self.launches()),
            charged_cpu_seconds=sum(r.get('charged_cpu',0) for _,r in self.launches()),
            reserved_feed_events=self.progress()['events'],cursor=self.progress()['cursor'],
            fixture=self.progress()['fixture'],pending_action=self.progress()['pending'],complete=self.progress()['complete'])

    def close(self):self.db.close()


def plan(hours):
    p=[('entry',),('quote','100',0),('check','latency'),('quote','100',1000),('capture','partial'),('check','partial'),
       ('duplicate',),('tick',),('check','duplicate'),('restart',),('check','restart'),('disconnect',),('quote','100',1000),
       ('check','disconnect'),('backfill',),('pause',),('tick',),('check','cancel'),('quote','100',0),('exit',),
       ('rules','step','.1'),('tick',),('check','invalid_sell'),('tick',),('quote','100',1000),('check','replan')]
    p += [('quote','100',1000)]*4
    p += [('check','dust'),('rules','step','.00001'),('resume',),('entry',),('rules','rules_error',True),
        ('quote','100',1000),('check','rules_blocked'),('rules','rules_error',False),('quote','100',1000),
        ('check','rules_recovered'),('expiry',),('check','expired')]
    for i in range(hours):
        p.append(('candle',))
        if i in (60,180):p.extend([('rules','tick','.1' if i==60 else '.01'),('check','periodic_'+str(i))])
        p += [('quote',None,1000)]*4
        if i in (120,240):p.extend([('capture','restart'),('restart',),('check','long_restart_'+str(i))])
    p += [('check','cycles'),('exit',)]+[('quote',None,1000)]*24
    p += [('check','finished'),('check','account'),('check','budget'),('check','slices')]
    return p


def evaluate(name,runtime,variables):
    e=runtime.store.load();account=runtime.account.balances();last=e.x['orders'][-1] if e.x['orders'] else {}
    okay=PaperRuntime.reconciled(e,account)
    conditions=dict(
        latency=last.get('status')=='NEW' and account['cash']=='600',
        partial=last.get('status')=='PARTIALLY_FILLED' and bool(e.s['cycle']) and e.s['cycle']['anchor'] is None and okay,
        duplicate=account==variables.get('partial',{}).get('account'),
        restart=account==variables.get('partial',{}).get('account') and runtime.account.model==MODEL,
        disconnect=account==variables.get('partial',{}).get('account'),
        cancel=last.get('status')=='CANCELED' and bool(e.s['cycle']) and e.s['cycle']['qty']==variables.get('partial',{}).get('qty') and e.s['cycle']['anchor'] is not None and okay,
        invalid_sell=last.get('cancel') and runtime.account.db.execute('SELECT COUNT(*) FROM paper_orders').fetchone()[0]==1,
        replan=last.get('params',{}).get('quantity')=='0.3',
        dust=not e.s['cycle'] and bool(e.s['residuals']) and okay,
        rules_blocked=not e.x.get('symbol_rules',{}).get('ready') and last.get('status')=='READY',
        rules_recovered=last.get('status')=='NEW',expired=last.get('status')=='EXPIRED' and not e.s['cycle'] and okay,
        cycles=len(e.s['cycles'])>=3,finished=not e.outstanding() and not e.s['cycle'],account=okay,
        budget=all(D(c['spent'])<=D(e.c.budget) for c in e.s['cycles']),
        slices=sum(o['side']=='BUY' and len(o['applied'])>1 for o in e.x['orders'])>=2 and sum(o['side']=='SELL' and len(o['applied'])>1 for o in e.x['orders'])>=2)
    if name.startswith('periodic_'):return D(e.c.tick)==D(runtime.market.tick)
    if name.startswith('long_restart_'):return account==variables['restart']['account'] and okay
    return bool(conditions[name])


def run_durable(root,limits,observer):
    """Persist a write-ahead action; replay it at the same quote timestamp after a crash."""
    from .paper_extended import ExtendedBound
    from .paper_soak import atomic
    control=Recovery(root);market=control.market;steps=plan(limits.hours);runtime=None
    report=dict(status='running',scenario='durable-offline-soak-v2',live_enabled=False,external_requests=0,
        source_sha256=control.manifest()['identity']['source_sha256'],checks=control.progress()['checks'])
    work=Path(root)/'workload';work.mkdir(exist_ok=True)
    def open_runtime():
        p=control.progress();fixture=p['pending']['after'] if p['pending'] else p['fixture'];market.restore(fixture)
        if p['engine_session']:
            from .store import Store
            store=Store.existing(work/'session'/'engine.sqlite',mode='paper-market',readonly=True)
            try:
                e=store.load()
                if e.x['session']!=p['engine_session']:raise ValueError('Engine session changed within soak lineage')
                indices={p['fixture']['index'],fixture['index']}
                allowed={market.bars[i-1]['time'] for i in indices}
                if e.s['cursor'] not in allowed:raise ValueError('Engine/fixture cursor mismatch')
                if e.x['quote'] and e.x['quote']['time']>fixture['time']:raise ValueError('Engine clock is ahead of persisted fixture')
            finally:store.db.close()
        r=PaperRuntime(work/'session',Config(),market=market,fill_model=MODEL,
            offline_recovery=fixture if p['engine_session'] else None)
        e=r.store.load()
        if p['engine_session'] and p['engine_session']!=e.x['session']:
            r.close();raise ValueError('Engine session changed within soak lineage')
        if not p['engine_session']:
            account=r.account.balances()
            if e.x['orders'] or r.account.db.execute('SELECT COUNT(*) FROM paper_orders').fetchone()[0] or any(D(account[k])!=D(v) for k,v in (('cash','600'),('inventory','0'),('fees','0'))):
                r.close();raise ValueError('Unregistered engine/account already contains trading history')
            p['engine_session']=e.x['session'];control.save(p)
        try:observer(r,p['events'],'setup')
        except BaseException:r.close();raise
        return r
    try:
        runtime=open_runtime()
        while True:
            p=control.progress()
            if p['complete']:break
            if p['cursor']>=len(steps):p['complete']=True;control.save(p);break
            op=steps[p['cursor']];pending=p['pending']
            if pending is None:
                market.restore(p['fixture']);after=dict(p['fixture']);frame=None
                is_event=op[0] in ('quote','candle','duplicate')
                if is_event and p['events']>=limits.events:raise ExtendedBound('Cumulative feed event budget exhausted')
                if op[0]=='quote':market.time+=op[2];frame=market.quote(op[1]);after=market.dump(p['fixture']['feed_ready'])
                elif op[0]=='candle':frame=market.advance();after=market.dump(p['fixture']['feed_ready'])
                elif op[0]=='duplicate':
                    q=runtime.store.load().x['quote'];frame=dict(e='24hrTicker',s='BTCUSDT',E=q['time'],b=q['bid'],a=q['ask'])
                elif op[0]=='rules':after[op[1]]=op[2]
                elif op[0]=='expiry':after['time']+=MODEL.timeout_ms
                elif op[0]=='disconnect':after['feed_ready']=False
                elif op[0]=='backfill':after['feed_ready']=True
                p['pending']=dict(cursor=p['cursor'],operation=list(op),after=after,frame=frame)
                if is_event:p['events']+=1
                control.save(p);pending=p['pending']
            elif pending['operation']!=list(op):raise ValueError('Persisted action no longer matches fixture plan')
            market.restore(pending['after']);kind=op[0]
            if pending['frame'] is not None:
                observer(runtime,p['events'],'before');runtime.handle(pending['frame']);observer(runtime,p['events'],'after')
            elif kind=='entry':runtime.store.update(lambda e:e.s.update(pending='entry'))
            elif kind in ('tick','expiry'):runtime.tick()
            elif kind=='capture':
                e=runtime.store.load();p['variables'][op[1]]=dict(account=runtime.account.balances(),qty=e.s['cycle']['qty'] if e.s['cycle'] else None)
            elif kind=='check':
                passed=evaluate(op[1],runtime,p['variables'])
                if not passed:raise AssertionError('Durable check failed: '+op[1])
                p['checks'].append(dict(name=op[1],passed=True))
            elif kind=='restart':runtime.close();runtime=None;runtime=open_runtime()
            elif kind=='disconnect':runtime.feed.invalidate('Persisted fixture disconnect')
            elif kind=='backfill':runtime.feed.backfill()
            elif kind=='pause':runtime.store.update(lambda e:e.pause(market.now()))
            elif kind=='resume':runtime.store.update(lambda e:e.resume(market.now()))
            elif kind=='exit':runtime.store.update(lambda e:e.manual_exit(market.now(),e.x['quote']['bid'],True))
            elif kind=='rules':runtime.refresh_rules(force=True)
            observer(runtime,p['events'],'action')
            p['fixture']=pending['after'];p['cursor']+=1;p['pending']=None;control.save(p)
            if kind=='check':report.update(checks=p['checks'],events=p['events']);atomic(work/'report.json',report)
        report.update(status='passed',checks=control.progress()['checks'])
    except ExtendedBound as exc:report.update(status='bounded',error=str(exc))
    except Exception as exc:report.update(status='failed',error=type(exc).__name__+': '+str(exc))
    finally:
        if runtime:runtime.close()
        p=control.progress();report.update(events=p['events'],cursor=p['cursor'],fixture=p['fixture'],complete=p['complete'])
        atomic(work/'report.json',report)
        (work/'REPORT.md').write_text('# Durable offline soak workload\n\nStatus: '+report['status']+'\n\n'+
            '\n'.join('- PASS: '+c['name'] for c in p['checks'])+'\n\nClock/cursor, pending action and budget lineage are retained in soak.sqlite.\n',encoding='utf-8')
        control.close()
    return report
