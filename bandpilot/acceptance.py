"""Bounded acceptance supervisor. Simulation is the default, never inferred from keys."""
import argparse
from contextvars import ContextVar
from dataclasses import asdict,dataclass
from datetime import datetime,timezone
import http.client
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time
from uuid import uuid4
from .engine import Config,D
from .rate import Deferred

_checkpoint=ContextVar('acceptance_checkpoint',default=None)

class LimitReached(Deferred):
    def __init__(self,name):self.bound=name;super().__init__(2**62,'Acceptance bound reached: '+name)

@dataclass
class Limits:
    seconds:float=30
    steps:int=100
    requests:int=250
    orders:int=6
    quote:str='600'
    def validate(self):
        if not 0<float(self.seconds)<=300:raise ValueError('Wall-time bound must be positive and at most 300 seconds')
        if not 1<=self.steps<=10000 or not 1<=self.requests<=10000 or not 0<=self.orders<=12:
            raise ValueError('Invalid step/request/order bound')
        if not D(self.quote).is_finite() or D(self.quote)<=0:raise ValueError('Quote cap must be finite and positive')

class Budget:
    def __init__(self,path,limits):
        self.limits=limits;self.started=time.monotonic()
        self.db=sqlite3.connect(path,isolation_level=None)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('CREATE TABLE IF NOT EXISTS budget (id INTEGER PRIMARY KEY,payload TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS reservations (cid TEXT PRIMARY KEY,quote TEXT)')
        self.db.execute('INSERT OR IGNORE INTO budget VALUES (1,?)',(json.dumps(dict(steps=0,requests=0,orders=0,cancels=0,reserved_quote='0',stopped=None)),))
    def state(self):return json.loads(self.db.execute('SELECT payload FROM budget').fetchone()[0])
    def update(self,action):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            s=self.state()
            if time.monotonic()-self.started>=self.limits.seconds:s['stopped']='wall_time'
            problem=s['stopped'] or action(s)
            if problem:s['stopped']=problem
            self.db.execute('UPDATE budget SET payload=?',(json.dumps(s),));self.db.execute('COMMIT')
        except BaseException:self.db.execute('ROLLBACK');raise
        if problem:raise LimitReached(problem)
    def step(self):
        def count(s):
            if s['steps']>=self.limits.steps:return 'steps'
            s['steps']+=1
        self.update(count)
    def request(self,label):
        def count(s):
            if s['requests']>=self.limits.requests:return 'requests'
            s['requests']+=1
        self.update(count)
    def mutation(self,p,fee=None):
        def reserve(s):
            cid=p['newClientOrderId']
            if self.db.execute('SELECT 1 FROM reservations WHERE cid=?',(cid,)).fetchone():return
            if s['orders']>=self.limits.orders:return 'orders'
            quote=D(p['quoteOrderQty'])*(1+D(fee if fee is not None else '.001')) if p['side']=='BUY' else D(0)
            if D(s['reserved_quote'])+quote>D(self.limits.quote):return 'quote'
            self.db.execute('INSERT INTO reservations VALUES (?,?)',(cid,str(quote)))
            s['orders']+=1;s['reserved_quote']=str(D(s['reserved_quote'])+quote)
        self.update(reserve)
    def cancel(self):self.update(lambda s:s.update(cancels=s['cancels']+1))

def atomic_json(path,value):
    temp=path.with_suffix(path.suffix+'.tmp')
    temp.write_text(json.dumps(value,indent=2),encoding='utf-8');temp.replace(path)

class Dashboard:
    def __init__(self,root,simulation):
        from .server import make_server
        self.server=make_server(port=0,testnet_directory=root/'session',session_mode='testnet-simulation' if simulation else 'testnet')
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.port=self.server.server_port;self.token=self.get()['csrf']
    def get(self):return self.call('GET','/api/state')[1]
    def action(self,action,confirmed=False):return self.call('POST','/api/action',dict(action=action,confirmed=confirmed))
    def call(self,method,path,data=None):
        c=http.client.HTTPConnection('127.0.0.1',self.port,timeout=2)
        try:
            headers={'Content-Type':'application/json','X-BandPilot-CSRF':getattr(self,'token','')}
            c.request(method,path,json.dumps(data) if data is not None else None,headers)
            r=c.getresponse();return r.status,json.loads(r.read())
        finally:c.close()
    def close(self):self.server.shutdown();self.thread.join(timeout=2);self.server.server_close()

class BudgetSocket:
    """Adapt native socket timeouts for an injected UserStream transport."""
    def __init__(self,socket,budget,timeout_error):self.socket,self.budget,self.timeout_error=socket,budget,timeout_error
    def settimeout(self,t):self.socket.settimeout(t)
    def send(self,frame):self.budget.request('authenticated socket request');return self.socket.send(frame)
    def recv(self):
        try:return self.socket.recv()
        except self.timeout_error:raise TimeoutError() from None
    def close(self):return self.socket.close()

def check(report,name,condition,detail):
    report['checks'].append(dict(name=name,status='passed' if condition else 'failed',detail=detail))
    if _checkpoint.get():atomic_json(_checkpoint.get(),report)
    if not condition:raise AssertionError(name)

def simulate(root,config,budget,report):
    from .acceptance_fixture import AcceptanceExchange
    from .runtime import Runtime
    client=AcceptanceExchange(root/'exchange.sqlite',config,budget)
    runtime=None;dashboard=None
    operator=dict(testnet_access_confirmed=True,api_restrictions_confirmed=True,hosting_region='simulation fixture')
    def restart():
        r=Runtime(root/'session',config,operator,orders=True,client=client,mode='testnet-simulation')
        try:
            r.bootstrap();r.user_stream.factory=client.socket_factory;r.user_stream.service()
            return r
        except BaseException:r.close();raise
    def state():return runtime.store.load()
    def quote(price='100',tick=True):
        budget.step();client.advance(price)
        runtime.feed.handle(dict(e='24hrTicker',s=config.pair,E=client.now(),b=str(price),a=str(price)))
        if tick:runtime.tick()
    def recover():
        budget.step();client.advance();runtime.user_stream.service();runtime.user_stream.recover()
    try:
        budget.step();runtime=restart();dashboard=Dashboard(root,True)
        report['effective_settings']=runtime.store.load().c.__dict__
        report['stimulus']='Injected execution entry decision and scripted fixture prices; not a Bollinger signal/performance test'
        report['loopback_dashboard_http']=True
        view=dashboard.get()
        check(report,'simulation_isolation',view['mode']=='TESTNET SIMULATION' and not view['live_enabled'],'Mode-tagged fixture session; no environment keys or exchange transport used')
        check(report,'feed_and_subscription',state().x['feed']['ready'] and state().x['user_stream']['ready'],'Synthetic REST backfill, signature acknowledgement and REST recovery succeeded')
        budget.step();status,_=dashboard.action('pause')
        check(report,'dashboard_pause',status==200 and state().s['paused'],'Pause persisted through real loopback HTTP API')
        budget.step();status,_=dashboard.action('resume')
        check(report,'dashboard_resume',status==200 and not state().s['paused'],'Worker-only enablement stays intact; resume does not change mode')
        # Deliberate execution test stimulus, not a claim of a real Bollinger entry.
        runtime.store.update(lambda e:e.s.update(pending='entry'))
        quote()
        check(report,'accepted_timeout',len(state().outstanding())==1 and state().outstanding()[0]['status']=='UNKNOWN' and state().s['cycle'] is None,'Fixture accepted first buy but lost response; inventory awaits queries')
        budget.step();runtime.close();runtime=None
        runtime=restart()
        check(report,'restart_without_resubmit',budget.state()['orders']==1 and state().s['cycle'] is not None and not state().s['cycle']['ladder_ready'],'Restart queried persisted client ID and recovered partial fills without a second buy')
        budget.step();dashboard.action('pause');quote()
        recover()
        cy=state().s['cycle'];entry_qty=D(cy['qty'])
        check(report,'late_fill_cancel',cy['ladder_ready'] and cy['buys']==1 and not state().outstanding(),'Cancellation reconciled an additional late buy fill before anchoring VWAP')
        count=len(state().x['orders']);quote('96')
        check(report,'pause_blocks_adds',len(state().x['orders'])==count,'Paused worker did not buy at a crossed add level')
        budget.step();dashboard.action('resume');quote('100')
        # Reconnect with a duplicate event. Neither event quantity nor delivery count is inventory.
        first=state().x['orders'][0];cid=runtime.journal.client_id(first['cycle'],str(first['sequence']))
        event=dict(subscriptionId=0,event=dict(e='executionReport',E=client.now(),s=config.pair,c=cid,C='',I=1,t=1,z='999',X='CANCELED'))
        budget.step();runtime.user_stream.disconnect(backoff=False);client.advance()
        runtime.user_stream.service();runtime.user_stream.handle(event);runtime.user_stream.recover()
        runtime.user_stream.handle(event);runtime.user_stream.recover()
        check(report,'reconnect_deduplication',D(state().s['cycle']['qty'])==entry_qty and state().x['user_stream']['ready'],'Reconnected account stream/REST agreement; repeated misleading event did not add inventory')
        budget.step();status,_=dashboard.action('exit')
        check(report,'manual_confirmation',status==400 and state().x['exit'] is None,'Unconfirmed dashboard exit rejected')
        quote('98');budget.step();status,_=dashboard.action('exit',True)
        check(report,'confirmed_exit_request',status==200 and state().s['paused'],'Confirmed exit queued; buys stay blocked')
        # Worker handles terminal partial sells, re-sizes, and records unsellable dust.
        for _ in range(8):
            if state().s['cycle'] is None and not state().outstanding():break
            quote('98');recover()
        e=state();cycles=e.s['cycles']
        check(report,'cycle_closed',len(cycles)==1 and e.s['cycle'] is None and not e.outstanding(),'Exit resolved all intents before closing one cycle')
        fills=[json.loads(raw) for o in e.x['orders'] for raw in o.get('fill_records',{}).values()]
        check(report,'sell_path_exercised',any(not f['isBuyer'] for f in fills),'At least one sell fill observed; a dust-only closure is not a full lifecycle pass')
        fees=sum(D(f['commission']) for f in fills)
        cash=sum((-1 if f['isBuyer'] else 1)*D(f['quoteQty'])-D(f['commission']) for f in fills)
        residual=sum(D(r['qty']) for r in e.s['residuals']);residual_cost=sum(D(r['cost']) for r in e.s['residuals'])
        balances=client.state()
        check(report,'fee_accounting',D(e.s['fees'])==fees,'Recorded fees equal unique actual fixture commission debits')
        check(report,'original_inventory',D(balances['base'])==D(3)+residual,'Three pre-existing base units untouched; only cycle residual remains')
        check(report,'cash_and_realized_pnl',D(balances['quote'])==D(10000)+cash and abs(D(e.s['realized'])-(cash+residual_cost))<=D('1e-18'),'Quote cash, residual cost and realized net P&L reconcile')
        check(report,'bounds',budget.state()['orders']<=budget.limits.orders and D(budget.state()['reserved_quote'])<=D(budget.limits.quote),'Persisted order and fee-reserved quote caps respected')
        view=dashboard.get();encoded=json.dumps(view)
        check(report,'dashboard_private_projection',all(x not in encoded for x in ('apiKey','signature','account_epoch','baseline','fill_records',client.secret)),'Browser sees explicit public projection, not authenticated frames or account baseline')
        report['financials']=dict(completed_cycles=len(cycles),buy_fills=sum(f['isBuyer'] for f in fills),sell_fills=sum(not f['isBuyer'] for f in fills),
            fees=str(fees),realized_net_pnl=e.s['realized'],quote_cash_delta=str(cash),residual_base=str(residual),residual_cost=str(residual_cost),
            residual_mark=str(residual*D(98)),ending_base_above_original=str(D(balances['base'])-3))
        report['data']=dict(source='Synthetic constant OHLC history and scripted 100/96/98 quotes',
                            start=e.s['series'][0]['time'],end=e.s['cursor']+3600000,candles_1h=len(e.s['series']),gaps=0)
        report['status']='passed'
    finally:
        if dashboard:dashboard.close()
        if runtime:runtime.close()
        client.close()

def end_state(root,mode):
    from .store import Store
    path=root/'session'/'engine.sqlite'
    if not path.exists():return dict(session_created=False,position=None,unresolved_orders=[],recovery_required=False)
    store=None
    try:
        store=Store.existing(path,mode='testnet-simulation' if mode=='simulation' else 'testnet',readonly=True)
        e=store.load();cy=e.s['cycle']
        unresolved=[dict(sequence=o['sequence'],side=o['side'],status=o['status'],cancel=o['cancel']) for o in e.outstanding()]
        journal_states=[];journal=root/'session'/'journal.sqlite'
        if journal.exists():
            db=sqlite3.connect(journal.as_uri()+'?mode=ro',uri=True)
            try:journal_states=[r[0] for r in db.execute('SELECT status FROM intents')]
            finally:db.close()
        uncertain=any(s in ('UNKNOWN','NEW','PARTIALLY_FILLED','PENDING_NEW','PENDING_CANCEL') for s in journal_states)
        return dict(session_created=True,position=dict(qty=cy['qty'],cost=cy['cost']) if cy else None,
            completed_cycles=len(e.s['cycles']),fees=e.s['fees'],realized_net_pnl=e.s['realized'],
            residuals=[dict(qty=r['qty'],cost=r['cost']) for r in e.s['residuals']],unresolved_orders=unresolved,
            recovery_required=bool(cy or unresolved or uncertain),inventory_may_differ_from_last_reconciled=uncertain,
            unknown_exchange_outcomes=journal_states.count('UNKNOWN'),proven_unsent_intents=journal_states.count('DEFERRED'),
            pending_quote_reservations=str(sum(D(o['reservation']) for o in e.outstanding() if o['side']=='BUY')),
            epoch_halted=e.x.get('account_epoch',{}).get('halted',False))
    except (sqlite3.Error,ValueError,KeyError):
        return dict(session_created=True,snapshot_unavailable=True,position=None,unresolved_orders=[],recovery_required=True)
    finally:
        if store:store.db.close()

def observe_testnet(root,config,operator,orders,budget,report):
    """Explicit virtual manual-cycle smoke test, not an alteration to the strategy."""
    from .runtime import Runtime
    from .testnet import TestnetClient
    from .rate import RateGate
    from .user_stream import ENDPOINT
    if not os.environ.get('BANDPILOT_TESTNET_KEY') or not os.environ.get('BANDPILOT_TESTNET_SECRET'):
        report.update(status='blocked',reason='Testnet environment credentials unavailable; no exchange requests attempted')
        report['checks'].append(dict(name='credentials',status='blocked',detail='No keys read into a client or transmitted'))
        report['unverified']=['Actual authenticated subscription, signed account endpoints and order lifecycle']
        return
    region=operator.get('hosting_region')
    if orders and (operator.get('testnet_access_confirmed') is not True or operator.get('api_restrictions_confirmed') is not True or not isinstance(region,str) or not region.strip()):
        report.update(status='blocked',reason='Testnet operator confirmations are incomplete');return
    if orders and budget.limits.orders<2:
        report.update(status='blocked',reason='A virtual manual cycle needs at least one buy and one sell reservation');return
    import websocket
    class Client(TestnetClient):
        def request(self,method,path,params=None,signed=True):
            budget.request(path)
            if method=='POST' and path=='/api/v3/order':budget.mutation(params,config.fee)
            if method=='DELETE':budget.cancel()
            report['external_network_used']=True
            if signed:report['credentials_used']=True
            atomic_json(root/'child-result.json',report)  # Preserve provenance before any external transmission.
            return super().request(method,path,params,signed)
    client=Client(os.environ['BANDPILOT_TESTNET_KEY'],os.environ['BANDPILOT_TESTNET_SECRET'],allow_orders=orders,
                  rate=RateGate(root/'transport.sqlite'))
    runtime=None;dashboard=None;market=None
    def factory(url,**options):
        if url!=ENDPOINT:raise ValueError('Only Testnet authenticated endpoint is supported')
        budget.request('authenticated socket connection')
        return BudgetSocket(websocket.create_connection(url,**options),budget,websocket.WebSocketTimeoutException)
    try:
        budget.step();runtime=Runtime(root/'session',config,operator,orders,client)
        runtime.bootstrap();runtime.user_stream.factory=factory
        report['effective_settings']=runtime.store.load().c.__dict__
        check(report,'public_feed',runtime.store.load().x['feed']['ready'],'Observed Testnet REST history and native 4H verification')
        if runtime.store.load().x.get('preflight',{}).get('account')!='verified':
            report.update(status='blocked',reason='Signed account preflight blocked; see retained session status');return
        check(report,'signed_account_preflight',True,'Observed signed account/filter/commission queries and attributed baseline')
        dashboard=Dashboard(root,False)
        check(report,'dashboard_read',dashboard.get()['mode']=='TESTNET','Actual Testnet session exposed through allowlisted loopback API')
        budget.request('market socket connection')
        market=websocket.create_connection(runtime.feed.stream_url(),timeout=3);market.settimeout(.1)
        runtime.feed.backfill();entry_requested=False;exit_requested=False;auth_observed=False
        while True:
            if client.clock()-client.synced_at>30000:client.sync_clock()
            budget.step();runtime.user_stream.service()
            try:
                raw=market.recv()
                if not raw:raise ConnectionError('Market socket disconnected')
                runtime.feed.handle(raw)
            except websocket.WebSocketTimeoutException:pass
            runtime.user_stream.service();runtime.tick()
            e=runtime.store.load();stream=e.x['user_stream']
            if stream.get('connected') and stream.get('ready') and not auth_observed:
                check(report,'authenticated_subscription',True,'Observed signature subscription and REST agreement');auth_observed=True
                report['authenticated_exchange_observed']=True
                if not orders:
                    report.update(status='blocked',reason='Read-only probes passed; virtual order lifecycle requires explicit --testnet-orders')
                    report['unverified']=['Actual virtual order placement, fills, commissions and completed lifecycle'];return
            if orders and auth_observed and not entry_requested and e.x['market_ready']:
                remaining=budget.limits.seconds-(time.monotonic()-budget.started)
                if remaining<max(5,min(10,budget.limits.seconds/3)):
                    report.update(status='bounded',reason='Insufficient time remaining to begin a virtual manual cycle');return
                runtime.store.update(lambda engine:engine.s.update(pending='entry'))
                entry_requested=True
                report['stimulus']='Explicit virtual manual entry decision, followed by confirmed dashboard exit; not a Bollinger performance run'
            if e.s['cycle'] and not exit_requested:
                dashboard.action('pause')
                status,_=dashboard.action('exit',True)
                check(report,'dashboard_exit',status==200,'Confirmed virtual exit requested through the dashboard; buys blocked')
                exit_requested=True
            if exit_requested and e.s['cycle'] is None and not e.outstanding():
                runtime.user_stream.recover()
                if not runtime.refresh():
                    report.update(status='blocked',reason='Final signed account/ledger verification did not pass');return
                check(report,'actual_cycle_complete',len(e.s['cycles'])==1,'Observed one closed cycle with no unresolved intents')
                check(report,'actual_sell_observed',any(t['side']=='SELL' and D(t['qty'])>0 for t in e.s['trades']),'Observed actual sell fills rather than only a residual closure')
                report['financials']=dict(completed_cycles=len(e.s['cycles']),fees=e.s['fees'],realized_net_pnl=e.s['realized'],
                    residuals=[dict(qty=r['qty'],cost=r['cost']) for r in e.s['residuals']])
                report.update(status='passed',unverified=['Actual adverse timeout/cancel-race/reset cases remain simulated, not induced on Binance'])
                return
    finally:
        if market:market.close()
        if dashboard:dashboard.close()
        if runtime:runtime.close()
        client.rate.db.close()

def child(root,mode,limits,config_path,orders):
    limits.validate()
    report=dict(schema=1,mode=mode,source='deterministic exchange/account/stream fixtures' if mode=='simulation' else 'Binance Spot Testnet',
        checked_at_utc=datetime.now(timezone.utc).isoformat(),
        live_enabled=False,credentials_used=False,external_network_used=False,status='running',checks=[],limits=asdict(limits),
        order_execution='simulated' if mode=='simulation' else 'testnet-virtual-enabled' if orders else 'testnet-read-only',
        unverified=['Actual Binance authenticated subscription, orders and fills'])
    report['implementation_sha256']=hashlib.sha256(Path(__file__).read_bytes()+Path(__file__).with_name('acceptance_fixture.py').read_bytes()).hexdigest()
    if mode=='simulation':report['fixture']='timeout-cancel-partial-exit-v1'
    budget=Budget(root/'budget.sqlite',limits)
    token=_checkpoint.set(root/'child-result.json')
    atomic_json(root/'child-result.json',report)
    try:
        from .runtime import configuration
        config,operator=configuration(config_path)
        report['settings']=config.__dict__
        if D(config.budget)>D(limits.quote):raise ValueError('Cycle budget exceeds acceptance quote cap')
        if mode=='simulation':simulate(root,config,budget,report)
        elif not config_path:report.update(status='blocked',reason='Actual Testnet mode requires an explicit strategy/operator config')
        else:observe_testnet(root,config,operator,orders,budget,report)
    except LimitReached as exc:report.update(status='bounded',reason='Acceptance '+exc.bound+' bound reached')
    except (ValueError,AssertionError) as exc:report.update(status='failed',reason=str(exc))
    except Exception as exc:report.update(status='failed',reason='Acceptance stopped: '+type(exc).__name__)
    finally:
        report['usage']=budget.state();budget.db.close()
        if report['usage']['stopped']:
            report.update(status='bounded',reason='Acceptance '+report['usage']['stopped']+' bound reached')
            for c in report['checks']:
                if c['status']=='failed':c.update(status='blocked',detail='Bound prevented completion: '+c['detail'])
        report['end_state']=end_state(root,mode)
        report['operator_action']='Investigate/reconcile the retained session; no automatic mutation is run after the bound' if report['end_state']['recovery_required'] else 'No unresolved cycle inventory/orders; recorded residuals remain attributable'
        atomic_json(root/'child-result.json',report)
        _checkpoint.reset(token)
    return 0 if report['status']=='passed' else 2

def write_operator_report(root,report):
    lines=['# BandPilot acceptance report','',f"Status: **{report['status']}**. Mode: **{report['mode']}**. Live execution disabled.",'',
        'All simulation prices, fees and fills are fixtures, not exchange observations.' if report['mode']=='simulation' else 'Only checks explicitly marked passed were observed; missing gates are not a successful lifecycle.',
        '',f"Reason: {report.get('reason','All required acceptance assertions passed')}",'',
        '| Check | Status | Evidence |','|---|---|---|']
    for c in report.get('checks',[]):lines.append(f"| {c['name']} | {c['status']} | {c['detail']} |")
    lines+=['','## Bounds and outcome','','```json',json.dumps(dict(limits=report['limits'],usage=report.get('usage'),financials=report.get('financials'),end_state=report.get('end_state')),indent=2),'```',
            '',report.get('operator_action','Review retained session state'),'', 'Unverified: '+('; '.join(report.get('unverified',[])) or 'See check-level evidence and mode/source above')]
    (root/'REPORT.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')

def run_acceptance(directory=None,mode='simulation',limits=None,config_path=None,orders=False):
    limits=limits or Limits();limits.validate()
    if mode not in ('simulation','testnet'):raise ValueError('Live execution is disabled')
    if orders and mode!='testnet':raise ValueError('--testnet-orders is valid only with explicit --mode testnet')
    root=Path(directory) if directory else Path('data/acceptance')/(datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'-'+uuid4().hex[:8])
    if root.exists() and any(root.iterdir()):raise ValueError('Acceptance requires a fresh output directory; existing sessions are never overwritten')
    root.mkdir(parents=True,exist_ok=True);root=root.resolve()
    from .worker_lock import WorkerLock
    lock=WorkerLock(root)
    try:return supervise(root,mode,limits,config_path,orders)
    finally:lock.close()

def supervise(root,mode,limits,config_path,orders):
    started=time.monotonic()
    args=[sys.executable,'-m','bandpilot.acceptance','--child',str(root),'--mode',mode,'--limits',json.dumps(asdict(limits))]
    if config_path:args+=['--config',str(Path(config_path).resolve())]
    if orders:args+=['--testnet-orders']
    # Separate process provides a hard wall-time bound even during blocking HTTP/socket work.
    try:process=subprocess.Popen(args,cwd=Path(__file__).resolve().parents[1],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    except OSError:
        report=dict(schema=1,mode=mode,live_enabled=False,status='failed',reason='Acceptance worker could not start',checks=[],
                    limits=asdict(limits),usage=None,end_state=end_state(root,mode),unverified=['No lifecycle ran'])
        atomic_json(root/'report.json',report);write_operator_report(root,report);return report,root
    timed_out=False;interrupted=False
    try:process.wait(timeout=max(.001,limits.seconds-(time.monotonic()-started)))
    except (subprocess.TimeoutExpired,KeyboardInterrupt) as exc:
        timed_out=isinstance(exc,subprocess.TimeoutExpired);interrupted=not timed_out
        process.terminate()
        try:process.wait(timeout=2)
        except subprocess.TimeoutExpired:process.kill();process.wait(timeout=2)
    result=root/'child-result.json'
    try:report=json.loads(result.read_text(encoding='utf-8'))
    except (FileNotFoundError,ValueError):
        report=dict(schema=1,mode=mode,live_enabled=False,credentials_used=False,external_network_used=False,status='failed',
                    reason='Child ended without a complete report',checks=[],limits=asdict(limits),unverified=['Lifecycle did not complete'])
    if timed_out:report.update(status='timed_out',reason='Hard wall-time bound reached; worker process stopped')
    elif interrupted:report.update(status='interrupted',reason='Operator interrupted acceptance; worker process stopped')
    elif report['status']=='running':report.update(status='failed',reason='Worker ended before lifecycle completion')
    elif process.returncode!=0 and report['status']=='passed':report.update(status='failed',reason='Worker did not exit cleanly after assertions')
    report['duration_seconds']=round(time.monotonic()-started,3)
    report['completed_at_utc']=datetime.now(timezone.utc).isoformat()
    report['end_state']=end_state(root,mode)
    if (root/'budget.sqlite').exists():
        db=sqlite3.connect((root/'budget.sqlite').as_uri()+'?mode=ro',uri=True)
        try:report['usage']=json.loads(db.execute('SELECT payload FROM budget').fetchone()[0])
        except (sqlite3.Error,TypeError,ValueError,IndexError):report['usage']=None
        finally:db.close()
    report['operator_action']='Investigate/reconcile the retained session; no automatic mutation is run after the bound' if report['end_state']['recovery_required'] else 'No unresolved cycle inventory/orders; recorded residuals remain attributable'
    atomic_json(root/'report.json',report);write_operator_report(root,report)
    return report,root

def main():
    p=argparse.ArgumentParser();p.add_argument('--child',required=True);p.add_argument('--mode',choices=['simulation','testnet'],required=True)
    p.add_argument('--limits',required=True);p.add_argument('--config');p.add_argument('--testnet-orders',action='store_true');a=p.parse_args()
    raise SystemExit(child(Path(a.child),a.mode,Limits(**json.loads(a.limits)),a.config,a.testnet_orders))

if __name__=='__main__':main()
