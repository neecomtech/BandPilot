"""Bounded, non-trading forensic inspection of frozen soak artifacts."""
from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time
from .engine import D,Config
from .worker_lock import WorkerLock
from .soak_seals import canonical,digest

REGISTRY=Path(__file__).parent/'migrations'/'durable-v1-baseline.json'
MIB=1024*1024

class Unsupported(ValueError):pass

def read_json(path,limit=32*MIB):
    if path.stat().st_size>limit:raise ValueError('Artifact exceeds JSON read budget')
    return json.loads(path.read_text(encoding='utf-8'))

def file_hash(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(65536),b''):h.update(block)
    return h.hexdigest()

def inventory(root,max_mb=512,max_files=20000):
    if type(max_mb) is not int or not 1<=max_mb<=8192:raise ValueError('Artifact MiB bound must be in 1..8192')
    root=Path(root).resolve();result={};size=0;visited=0;stack=[root]
    while stack:
        with os.scandir(stack.pop()) as entries:
            for entry in entries:
                visited+=1
                if visited>max_files:raise ValueError('Artifact path inventory exceeds bounds')
                path=Path(entry.path)
                if path.is_symlink() or getattr(path,'is_junction',lambda:False)():raise ValueError('Linked artifacts are not supported')
                if not path.resolve().is_relative_to(root):raise ValueError('Artifact escapes lineage directory')
                if entry.is_dir(follow_symlinks=False):stack.append(path);continue
                if not entry.is_file(follow_symlinks=False) or path.name=='worker.lock':continue
                size+=entry.stat().st_size
                if size>max_mb*MIB:raise ValueError('Artifact inventory exceeds bounds')
                result[path.relative_to(root).as_posix()]=dict(bytes=entry.stat().st_size,sha256=file_hash(path))
    return result

@contextmanager
def ownership(root):
    root=Path(root).resolve();locks=[]
    try:
        if not (root/'worker.lock').is_file():raise ValueError('Lineage ownership marker is missing')
        locks.append(WorkerLock(root))
        session=root/'workload'/'session'
        if session.exists():
            if not (session/'worker.lock').is_file():raise ValueError('Session ownership marker is missing')
            locks.append(WorkerLock(session))
        yield
    finally:
        for lock in reversed(locks):lock.close()

def copy_frozen(source,target,max_mb=512):
    before=inventory(source,max_mb)
    for relative in before:
        destination=Path(target)/relative;destination.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(Path(source)/relative,destination)
    if inventory(source,max_mb)!=before or inventory(target,max_mb)!=before:raise ValueError('Source changed during artifact snapshot')
    return before

def verify_receipt(root,manifest,deep=False):
    reference=manifest['identity'].get('migration')
    if not reference:return None
    receipt=read_json(Path(root)/'migration.json')
    core=receipt['core'];checksum=digest(canonical(core))
    if checksum!=receipt['core_sha256'] or checksum!=reference['receipt_sha256'] or receipt['target_identity_sha256']!=manifest['identity_sha256']:
        raise ValueError('Migration receipt checksum mismatch')
    if core['origin_identity_sha256']!=reference['parent_identity_sha256'] or core['lineage']!=manifest['identity']['lineage']:
        raise ValueError('Migration ancestry mismatch')
    if digest(canonical(receipt['origin_inventory']))!=core['origin_inventory_sha256']:raise ValueError('Origin inventory checksum mismatch')
    inherited=core['inherited']
    if manifest['revisions'][:len(inherited['revisions'])]!=inherited['revisions'] or manifest['limits']['hours']!=inherited['limits']['hours']:
        raise ValueError('Inherited budget revision ancestry changed')
    db=sqlite3.connect((Path(root)/'soak.sqlite').resolve().as_uri()+'?mode=ro',uri=True)
    try:
        p=json.loads(db.execute('SELECT payload FROM progress WHERE id=1').fetchone()[0])
        launches=[json.loads(raw) for raw, in db.execute('SELECT payload FROM launches')]
    finally:db.close()
    wall=sum(r['reserved_seconds'] if r['status']=='running' else r.get('charged_seconds',0) for r in launches)
    cpu=sum(r['reserved_cpu'] if r['status']=='running' else r.get('charged_cpu',0) for r in launches)
    if wall+.000001<inherited['charged_wall_conservative'] or cpu+.000001<inherited['charged_cpu_conservative'] or p['events']<inherited['events'] or p['cursor']<inherited['cursor'] or p['fixture']['time']<inherited['clock']['time']:
        raise ValueError('Inherited budget or fixture progress was refunded/rewound')
    relative=core.get('archive_relative','origin')
    if not isinstance(relative,str) or '\\' in relative or ':' in relative or relative.startswith('/') or any(p in ('','..','.') for p in relative.split('/')):
        raise ValueError('Invalid origin archive path')
    archive=Path(root)/relative
    if not archive.resolve().is_relative_to(Path(root).resolve()):raise ValueError('Origin archive escapes lineage')
    if core.get('origin_audit'):
        db=sqlite3.connect((Path(root)/'soak.sqlite').resolve().as_uri()+'?mode=ro',uri=True)
        try:row=db.execute('SELECT hash FROM audit WHERE seq=?',(core['origin_audit']['entries'],)).fetchone()
        finally:db.close()
        if row!=(core['origin_audit']['head'],):raise ValueError('Inherited control audit prefix changed')
    if deep and inventory(archive,core['max_artifact_mb'])!=receipt['origin_inventory']:
        raise ValueError('Preserved origin artifact changed')
    return core

def inspect_copy(root,deep=True):
    from .soak_recovery import Recovery,DurableFixture,MODEL,hashes
    from .paper_soak import SoakLimits
    root=Path(root);connections=[];checks=[];deadline=time.monotonic()+30
    def check(name,value):
        checks.append(dict(name=name,passed=bool(value)))
        if not value:raise ValueError(name)
    def connect(path):
        db=sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=.2)
        db.set_progress_handler(lambda:int(time.monotonic()>deadline),1000)
        db.execute('PRAGMA query_only=ON');connections.append(db)
        check(path.name+' SQLite integrity',db.execute('PRAGMA integrity_check').fetchall()==[('ok',)])
        return db
    try:
        if any((root/name).exists() for name in ('migration-in-progress.json','portable-in-progress.json')):raise ValueError('Migration/portable restore is incomplete')
        db=connect(root/'soak.sqlite')
        check('bounded control history',db.execute('SELECT COUNT(*) FROM launches').fetchone()[0]<=1000 and
            db.execute('SELECT COALESCE(MAX(length(CAST(payload AS BLOB))),0) FROM launches').fetchone()[0]<=MIB)
        def row(table):
            length=db.execute('SELECT length(CAST(payload AS BLOB)) FROM '+table+' WHERE id=1').fetchone()[0]
            if length>32*MIB:raise ValueError('Control row exceeds read budget')
            return json.loads(db.execute('SELECT payload FROM '+table+' WHERE id=1').fetchone()[0])
        manifest=row('manifest');p=row('progress');identity=manifest['identity']
        check('identity checksum',digest(canonical(identity))==manifest['identity_sha256'])
        check('paper source/model/strategy',identity['mode']=='paper-market' and identity['model']==asdict(MODEL) and identity['strategy']==asdict(Config()))
        protocol=identity['protocol']
        from .soak_adapters import select_adapter
        transition=select_adapter(identity)
        if protocol=='durable-offline-soak-v1':
            check('legacy schema has no v2 seals',not db.execute("SELECT 1 FROM sqlite_master WHERE name IN ('audit','row_seals')").fetchone())
            if transition is None:raise Unsupported('No registered adapter for these durable-v1 source hashes')
            compatible=False;adapter=transition['adapter'];audit=None
        elif protocol=='durable-offline-soak-v2':
            compatible=identity['source_sha256']==hashes()
            if not compatible and transition is None:raise Unsupported('Durable-v2 source changed; a registered adapter is required')
            from .soak_seals import verify
            audit=verify(db);verify_receipt(root,manifest,deep);adapter=None if compatible else transition['adapter']
        else:raise Unsupported('Unknown durable protocol version')
        limits=SoakLimits(**manifest['limits']).validate()
        check('budget revision horizon',limits.hours==identity['hours'] and manifest['revisions'][-1]['limits']==manifest['limits'])
        prior=None
        for revision in manifest['revisions']:
            value=revision['limits'];SoakLimits(**value).validate()
            check('monotonic budget revision',prior is None or value['hours']==prior['hours'] and all(value[k]>=prior[k] for k in value if k!='hours'))
            prior=value
        market=DurableFixture(identity['hours']+100)
        check('fixture data fingerprint',digest(canonical(market.bars))==identity['fixture_sha256'])
        validator=Recovery.__new__(Recovery);validator.db=db;validator.market=market;validator.root=root
        validator.validate_progress(p);checks.append(dict(name='clock/cursor/frame/event plan',passed=True))
        launches=validator.launches();check('bounded launch count',len(launches)<=1000)
        wall=cpu=0;booked_wall=booked_cpu=0;prior_events=0
        for expected,(i,launch) in enumerate(launches,1):
            check('launch ancestry',i==expected and launch['parent']==(i-1 if i>1 else None))
            check('launch budget revision membership',launch['limits'] in [r['limits'] for r in manifest['revisions']])
            check('no renewed launch allowance',abs(launch['reserved_seconds']-max(0,launch['limits']['seconds']-booked_wall))<.000001 and abs(launch['reserved_cpu']-max(0,launch['limits']['cpu_seconds']-booked_cpu))<.000001)
            for used,reserved in (('charged_seconds','reserved_seconds'),('charged_cpu','reserved_cpu')):
                values=launch.get(used,0),launch[reserved]
                check('finite nonnegative budget charges',all(type(v) in (int,float) and math.isfinite(v) for v in values) and 0<=values[0]<=values[1])
            check('launch event ancestry',prior_events<=launch['events_before']<=launch.get('events_after',p['events'])<=p['events'])
            check('only terminal launch can be running',launch['status']!='running' or i==len(launches))
            prior_events=launch.get('events_after',p['events']);booked_wall+=launch.get('charged_seconds',0);booked_cpu+=launch.get('charged_cpu',0)
            wall+=launch['reserved_seconds'] if launch['status']=='running' else launch.get('charged_seconds',0)
            cpu+=launch['reserved_cpu'] if launch['status']=='running' else launch.get('charged_cpu',0)
        check('cumulative budget ceilings',wall<=limits.seconds+.000001 and cpu<=limits.cpu_seconds+.000001 and p['events']<=limits.events)
        result=dict(status='passed',protocol=protocol,resume_compatible=compatible,adapter=adapter,identity_sha256=manifest['identity_sha256'],
            lineage=identity['lineage'],cursor=p['cursor'],clock=p['fixture'],events=p['events'],complete=p['complete'],
            charged_wall_conservative=wall,charged_cpu_conservative=cpu,launches=len(launches),checks=checks,audit=audit,
            progress_sha256=digest(canonical(p)),launches_sha256=digest(canonical(launches)))
        session=root/'workload'/'session'
        if not p['engine_session']:
            # Only initial, pre-trading initialization can legitimately lack registration.
            check('unregistered initialization cursor',p['cursor']==0 and p['events']==0)
            for name,table in (('engine.sqlite','state'),('account.sqlite','paper_account')):
                if (session/name).exists():raise Unsupported('Partial unregistered databases require explicit initialization recovery before migration')
            result['account']=None;return result
        engine=connect(session/'engine.sqlite');account=connect(session/'account.sqlite');journal=connect(session/'journal.sqlite')
        for connection,table,maximum in ((account,'paper_account',1),(account,'paper_model',1),(account,'paper_orders',10000),
                (journal,'intents',10000),(journal,'fills',100000),(journal,'intent_fills',100000)):
            check('bounded '+table,connection.execute('SELECT COUNT(*) FROM '+table).fetchone()[0]<=maximum)
            columns=('params','result') if table=='intents' else ('payload',)
            for column in columns:check('bounded '+table+' '+column,connection.execute('SELECT COALESCE(MAX(length(CAST('+column+' AS BLOB))),0) FROM '+table).fetchone()[0]<=MIB)
        check('database namespaces',engine.execute("SELECT COUNT(*) FROM metadata WHERE key='mode' AND value='paper-market'").fetchone()==(1,) and journal.execute("SELECT COUNT(*),sum(mode='paper-market') FROM journal_metadata").fetchone()==(1,1))
        size=engine.execute('SELECT length(CAST(payload AS BLOB)) FROM state WHERE id=1').fetchone()[0]
        check('engine read budget',size<=limits.state_mb*MIB)
        data=json.loads(engine.execute('SELECT payload FROM state WHERE id=1').fetchone()[0]);s=data['state'];x=s['execution']
        check('engine session identity',x['session']==p['engine_session'] and x['mode']=='paper-market')
        after=p['pending']['after'] if p['pending'] else p['fixture']
        check('engine clock/candle cursor',s['cursor'] in {market.bars[i-1]['time'] for i in (p['fixture']['index'],after['index'])} and (not x['quote'] or x['quote']['time']<=after['time']))
        for key in ('pair','budget','loss','minimum_profit','fee','slippage','entry','exit','intrabar'):
            check('original strategy '+key,data['config'][key]==identity['strategy'][key])
        local=json.loads(account.execute('SELECT payload FROM paper_account WHERE id=1').fetchone()[0])
        model=json.loads(account.execute('SELECT payload FROM paper_model WHERE id=1').fetchone()[0])
        check('account model and initial funding',model==identity['model'] and local['settings']==dict(mode='paper-market',pair='BTCUSDT',initial_cash='600',assets=['BTC','USDT'],fee=identity['strategy']['fee'],slippage=identity['strategy']['slippage']))
        local_orders={};fills={};cash=D(600);qty=D(0);fees=D(0)
        order_ids=set()
        check('order history budget',account.execute('SELECT COUNT(*) FROM paper_orders').fetchone()[0]<=limits.orders)
        for cid,raw in account.execute('SELECT cid,payload FROM paper_orders'):
            saved=json.loads(raw);order=saved['order'];local_orders[cid]=saved
            check('local order identity',cid==order['clientOrderId'] and order['symbol']=='BTCUSDT' and order['side'] in ('BUY','SELL') and order['orderId'] not in order_ids)
            order_ids.add(order['orderId'])
            check('full local fill totals',sum(D(f['qty']) for f in saved['fills'])==D(order['executedQty']) and sum(D(f['quoteQty']) for f in saved['fills'])==D(order['cummulativeQuoteQty']))
            for fill in saved['fills']:
                tid=str(fill['id']);buy=order['side']=='BUY';amount=D(fill['quoteQty']);q=D(fill['qty']);fee=D(fill['commission'])
                check('local immutable fill accounting',tid not in fills and q>0 and D(fill['price'])>0 and amount==q*D(fill['price']) and fee==amount*D(identity['strategy']['fee']) and fill['commissionAsset']=='USDT' and fill['isBuyer'] is buy and fill['orderId']==order['orderId'] and fill['symbol']=='BTCUSDT')
                check('bounded fill history',len(fills)<100000)
                fills[tid]=fill;cash+=-amount-fee if buy else amount-fee;qty+=q if buy else -q;fees+=fee
        check('authoritative account ledger',cash==D(local['cash']) and qty==D(local['inventory']) and fees==D(local['fees']) and cash>=0 and qty>=0)
        engine_applied={};journal_fills={}
        intents={}
        for order in x['orders']:
            cid='bp-'+hashlib.sha256(f"paper-market:{order['cycle']}:{order['sequence']}".encode()).hexdigest()[:28]
            check('unique engine order identity',cid not in intents);intents[cid]=order
            if cid in local_orders:check('accepted parameters match outbox',local_orders[cid]['params']==dict(order['params'],newClientOrderId=cid))
            for tid,raw in order.get('fill_records',{}).items():
                check('engine applied fill is immutable',tid in fills and canonical(json.loads(raw))==canonical(fills[tid]) and tid not in engine_applied and cid in local_orders and fills[tid]['orderId']==local_orders[cid]['order']['orderId'])
                engine_applied[tid]=fills[tid]
            check('engine applied-ID ledger',set(order['applied'])==set(order.get('fill_records',{})))
        for cid,raw,status in journal.execute('SELECT cid,params,status FROM intents'):
            check('journal outbox identity',cid in intents and json.loads(raw)==dict(intents[cid]['params'],newClientOrderId=cid))
        for cid,tid,raw in journal.execute('SELECT * FROM intent_fills'):
            check('journal immutable fill history',cid in intents and tid in fills and cid in local_orders and canonical(json.loads(raw))==canonical(fills[tid]) and fills[tid]['orderId']==local_orders[cid]['order']['orderId'])
            journal_fills[tid]=fills[tid]
        global_fills={tid:json.loads(raw) for _,tid,raw in journal.execute('SELECT * FROM fills')}
        check('accepted orders all have outbox identities',set(local_orders)<=set(intents))
        check('journal fill indexes agree',global_fills==journal_fills and set(engine_applied)<=set(journal_fills))
        applied_cash=D(600);applied_qty=D(0);applied_fees=D(0)
        for f in engine_applied.values():
            q=D(f['qty']);amount=D(f['quoteQty']);fee=D(f['commission']);applied_cash+=-amount-fee if f['isBuyer'] else amount-fee;applied_qty+=q if f['isBuyer'] else -q;applied_fees+=fee
        attributed=D(s['cycle']['qty']) if s['cycle'] else D(0)
        basis=D(s['cycle']['cost']) if s['cycle'] else D(0)
        attributed+=sum(D(r['qty']) for r in s['residuals']);basis+=sum(D(r['cost']) for r in s['residuals'])
        check('engine inventory/fee/cost conservation',attributed==applied_qty and D(s['fees'])==applied_fees and basis>=0 and applied_cash+basis==D(600)+D(s['realized']))
        unapplied=set(fills)-set(engine_applied)
        check('unapplied fills require durable recovery',not unapplied or p['pending'] is not None and any(o['status'] not in ('FILLED','CANCELED','REJECTED','EXPIRED','EXPIRED_IN_MATCH') for o in x['orders']))
        result.update(account={k:local[k] for k in ('cash','inventory','fees')},engine_session=x['session'],unapplied_fills=len(unapplied),
            recovery_required=bool(unapplied or s['cycle'] or any(o['status'] not in ('FILLED','CANCELED','REJECTED','EXPIRED','EXPIRED_IN_MATCH') for o in x['orders'])),
            progress_sha256=digest(canonical(p)),launches_sha256=digest(canonical(launches)))
        return result
    finally:
        for db in connections:db.close()

def inspect_lineage(directory,max_mb=512):
    root=Path(directory).resolve()
    try:
        with ownership(root),tempfile.TemporaryDirectory(prefix='bandpilot-integrity-') as folder:
            copy=Path(folder)/'snapshot';copy.mkdir();items=copy_frozen(root,copy,max_mb)
            result=inspect_copy(copy,deep=True)
            result.update(artifact_inventory_sha256=digest(canonical(items)),artifacts=len(items),live_enabled=False)
            return result
    except Unsupported as exc:return dict(status='blocked',reason=str(exc),live_enabled=False)
    except (OSError,ValueError,sqlite3.Error,KeyError,TypeError,IndexError,ArithmeticError) as exc:
        return dict(status='failed',reason=str(exc),live_enabled=False)
