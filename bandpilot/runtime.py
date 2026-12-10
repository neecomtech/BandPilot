"""Testnet-only monitor/worker. Secrets stay in environment and memory."""
import json
import os
import time
from pathlib import Path
from .engine import Config,HOUR
from .store import Store
from .feed import Feed
from .preflight import AccountPreflight,PreflightBlocked,Rules
from .testnet import TestnetClient,Journal,UnknownOutcome,MissingOrder,ExchangeRejected
from .rate import RateGate,Deferred
from .dispatcher import Dispatcher
from .valuation import TradeValuator
from .worker_lock import WorkerLock

def configuration(path=None,pair='BTCUSDT'):
    if path:
        data=json.loads(Path(path).read_text())
        c=Config(**data['strategy']);operator=data.get('operator',{})
    else:c=Config(pair=pair);operator={}
    c.validate()
    return c,operator

def summary(store):
    e=store.load();x=e.x
    health=store.db.execute('SELECT heartbeat,error FROM health WHERE id=1').fetchone()
    from .dashboard import fields
    return dict(mode=store.mode,pair=e.c.pair,live_enabled=False,running=e.s['running'],paused=e.s['paused'],
        orders_enabled=x.get('runtime',{}).get('orders_enabled',False),worker_active=x.get('runtime',{}).get('active',False),
        feed=x.get('feed',{}),preflight=x.get('preflight',dict(account='not checked')),blocker=x['blocker'],
        epoch_halted=x.get('account_epoch',{}).get('halted',False),retry_at=x.get('retry_at'),health=health,
        user_stream=fields(x.get('user_stream',{}),('required','connected','ready','recovering','state','reason','last_event_at','reconciled_at','retry_at')),
        position=e.s['cycle'],orders=[dict(sequence=o['sequence'],side=o['side'],status=o['status'],cancel=o['cancel']) for o in e.outstanding()])

class Runtime:
    def __init__(self,directory,config=None,operator=None,orders=False,client=None,mode='testnet'):
        if mode not in ('testnet','testnet-simulation'):raise ValueError('Live execution is disabled')
        if mode=='testnet-simulation' and not getattr(client,'simulation',False):
            raise ValueError('Simulation runtime requires an explicit simulated client')
        root=Path(directory);root.mkdir(parents=True,exist_ok=True)
        self.lock=WorkerLock(root)
        try:self._initialize(root,config,operator,orders,client,mode)
        except BaseException:
            if hasattr(self,'journal'):self.journal.db.close()
            if hasattr(self,'store'):self.store.db.close()
            if getattr(self,'rate',None):self.rate.db.close()
            self.lock.close();raise

    def _initialize(self,root,config,operator,orders,client,mode):
        self.store=Store(root/'engine.sqlite',mode=mode)
        existing=self.store.load()
        if config is not None:
            if existing.s['cursor'] is None and not existing.x['orders']:
                self.store.update(lambda e:setattr(e,'c',config))
            elif existing.c.__dict__!=config.__dict__:
                # Dynamic filter fields legitimately differ from the original config.
                fields=('pair','budget','loss','minimum_profit','fee','slippage','entry','exit','intrabar')
                if any(getattr(existing.c,k)!=getattr(config,k) for k in fields):
                    raise ValueError('Cannot change active Testnet strategy settings; preserve this session')
        self.rate=None
        if client is None:
            self.rate=RateGate(root/'transport.sqlite')
            key=os.environ.get('BANDPILOT_TESTNET_KEY','');secret=os.environ.get('BANDPILOT_TESTNET_SECRET','')
            client=TestnetClient(key,secret,allow_orders=orders,rate=self.rate)
        self.client=client;self.orders=orders
        self.account_lock=None;self.account_identity=None
        self.journal=Journal(root/'journal.sqlite',client,mode=mode)
        self.feed=Feed(self.store,client)
        self.preflight=AccountPreflight(client,operator,self.journal,self.claim_account)
        self.dispatcher=None
        self.last_account_check=0
        # A restarted process must recover feed continuity even if old status said ready.
        self.feed.invalidate('Process started; clock sync and REST backfill required')
        self.store.update(lambda e:e.s.update(running=bool(orders)))
        self.store.update(lambda e:e.x.update(runtime=dict(orders_enabled=bool(orders),active=True)))
        from .user_stream import UserStream
        self.user_stream=UserStream(self)

    def claim_account(self,identity):
        if not self.orders or self.account_lock or self.store.mode=='testnet-simulation':return
        path=Path(__file__).resolve().parents[1]/'data'/'testnet-account-locks'/identity
        path.mkdir(parents=True,exist_ok=True)
        try:self.account_lock=WorkerLock(path)
        except ValueError:raise PreflightBlocked('Another Testnet worker owns this account') from None
        self.account_identity=identity

    def health(self,error=None):
        self.store.db.execute('INSERT OR REPLACE INTO health VALUES (1,?,?)',(time.time(),error))

    def refresh(self):
        def check(e):
            try:
                if not self.client.key or not self.client.secret:
                    e.x['preflight']=dict(account='blocked',reason='Testnet credentials unavailable; public monitoring only')
                    return False
                for intent in e.outstanding():
                    cid=self.journal.client_id(intent['cycle'],str(intent['sequence']))
                    record=self.journal.db.execute('SELECT status FROM intents WHERE cid=?',(cid,)).fetchone()
                    if record and record[0]!='DEFERRED':
                        e.x['preflight']=dict(account='blocked',reason='Order reconciliation must finish before account preflight')
                        return False
                self.preflight.refresh(e)
                return True
            except (PreflightBlocked,ExchangeRejected,UnknownOutcome,Deferred,ValueError) as exc:
                e.x['blocker']='Preflight: '+str(exc)
                e.x['preflight']=dict(account='blocked',reason=str(exc))
                if isinstance(exc,Deferred):e.x['retry_at']=exc.retry_at
                return False
        ok=self.store.update(check)
        self.last_account_check=self.client.clock()
        e=self.store.load()
        info=e.x.get('preflight',{})
        if info.get('base') and info.get('quote'):
            self.dispatcher=Dispatcher(self.store,self.journal,info['base'],info['quote'],self.preflight,TradeValuator(self.client))
        return ok

    def bootstrap(self):
        self.client.sync_clock()
        # Public symbol filters are useful even without credentials.
        e=self.store.load();info=self.client.exchange_info(e.c.pair)
        self.client.rate.configure(info.get('rateLimits',[]))
        symbol=next(s for s in info['symbols'] if s['symbol']==e.c.pair)
        rules=Rules(symbol)
        def configure(engine):
            engine.c.tick=str(rules.tick);engine.c.step=str(rules.step)
            engine.c.quote_step=str(rules.quote_step);engine.c.min_notional=str(rules.minimum)
            engine.c.min_qty=str(rules.min_qty);engine.c.max_qty=str(rules.max_qty)
            engine.x['public_symbol']=dict(base=rules.base,quote=rules.quote,checked_at=self.client.now())
        self.store.update(configure)
        self.dispatcher=Dispatcher(self.store,self.journal,rules.base,rules.quote,self.preflight,TradeValuator(self.client))
        # Previously uncertain outcomes reconcile before account balance comparisons.
        if self.client.key and self.client.secret and self.store.load().outstanding():
            self.dispatcher.pump(now=self.client.now(),reconcile_only=True)
        self.feed.backfill();self.refresh();self.health()

    def tick(self):
        now=self.client.now();e=self.store.load();feed=e.x.get('feed',{})
        if self.dispatcher and e.outstanding() and not feed.get('ready'):
            self.dispatcher.pump(now=now,reconcile_only=not self.orders)
        last=now//HOUR*HOUR-HOUR
        if e.s['cursor']!=last and now%HOUR<5000 and feed.get('ready'):
            self.health();return  # Allow normal closed-candle delivery ordering at an hour boundary.
        if e.s['cursor']!=last or not feed.get('ready'):
            self.feed.backfill()
        elif feed.get('four_check_due'):
            self.feed.verify_four(now)
            self.store.update(lambda engine:engine.x['feed'].update(four_check_due=False))
        # Never generate a synthetic fresh quote while a stream is silent.
        def stale(engine):
            q=engine.x['quote']
            if not q or now-q['time']>engine.x['max_quote_age_ms']:
                engine.x['market_ready']=False
                engine.x['feed']['quote_stale']=True
            else:engine.x['feed']['quote_stale']=False
        self.store.update(stale)
        if (self.client.key and self.client.secret and not self.store.load().outstanding() and
            self.client.clock()-self.last_account_check>=30000 and self.client.clock()>=(self.store.load().x.get('retry_at') or 0)):
            self.refresh()
        if self.orders and self.dispatcher:
            self.dispatcher.pump(now=now)
        self.health()

    def close(self):
        self.user_stream.disconnect('Worker stopped',backoff=False)
        self.feed.invalidate('Worker stopped; reconnect/backfill required')
        self.store.update(lambda e:e.x['runtime'].update(active=False))
        self.health('Worker stopped')
        self.journal.db.close();self.store.db.close()
        if self.rate:self.rate.db.close()
        if self.account_lock:self.account_lock.close()
        self.lock.close()

def run(directory,config=None,operator=None,orders=False,once=False,seconds=None):
    if seconds is not None and seconds<=0:raise ValueError('--seconds must be positive')
    if not once:
        try:import websocket
        except ImportError:raise ValueError('Install optional transport: python -m pip install -r requirements-testnet.txt') from None
    runtime=Runtime(directory,config,operator,orders)
    deadline=time.monotonic()+seconds if seconds is not None else None
    failures=0
    try:
        while True:
            ws=None
            try:
                runtime.bootstrap()
                if once:
                    print(json.dumps(summary(runtime.store),indent=2));return
                try:ws=websocket.create_connection(runtime.feed.stream_url(),timeout=3)
                except websocket.WebSocketException:raise ConnectionError('WebSocket connection unavailable') from None
                ws.settimeout(1)
                # Connect first, then backfill again; buffered historical events are deduplicated.
                runtime.feed.backfill()
                runtime.user_stream.service()
                opened=time.monotonic();failures=0
                while deadline is None or time.monotonic()<deadline:
                    if time.monotonic()-opened>23*3600:raise ConnectionError('Scheduled stream rotation')
                    if runtime.client.clock()-runtime.client.synced_at>30000:runtime.client.sync_clock()
                    runtime.user_stream.service()
                    try:
                        message=ws.recv()
                        if not message:raise ConnectionError('Stream disconnected')
                        runtime.feed.handle(message)
                    except websocket.WebSocketTimeoutException:pass
                    except websocket.WebSocketException:raise ConnectionError('WebSocket disconnected; REST recovery required') from None
                    runtime.user_stream.service()
                    runtime.tick()
                print(json.dumps(summary(runtime.store),indent=2));return
            except KeyboardInterrupt:
                runtime.feed.invalidate('Worker stopped');return
            except (ValueError,RuntimeError,OSError,ConnectionError,StopIteration) as exc:
                # Sanitized exception types/messages only; never log requests, keys or raw account payloads.
                reason=str(exc) if isinstance(exc,(ValueError,Deferred,UnknownOutcome,ExchangeRejected)) else type(exc).__name__
                runtime.feed.invalidate(reason);runtime.health(reason)
                if once:
                    print(json.dumps(summary(runtime.store),indent=2));return
                if deadline is not None and time.monotonic()>=deadline:
                    print(json.dumps(summary(runtime.store),indent=2));return
                failures+=1
                wait=min(30,2**min(failures,5))
                if isinstance(exc,Deferred):wait=max(1,min(30,(exc.retry_at-runtime.client.clock())/1000))
                time.sleep(wait)
            finally:
                if ws is not None:ws.close()
                runtime.user_stream.disconnect('Market stream reconnect; authenticated recovery required')
    finally:runtime.close()

def control(directory,action,confirmed=False):
    store=Store(Path(directory)/'engine.sqlite',mode='testnet')
    try:
        def command(e):
            if action=='halt':
                if confirmed is not True:raise ValueError('Explicit account-epoch halt confirmation required')
                t=e.x['quote']['time'] if e.x['quote'] else int(time.time()*1000)
                e.pause(t);e.s['running']=False
                e.x.setdefault('account_epoch',{})['halted']=True
            else:dashboard_control(e,action,confirmed)
        store.update(command)
        return summary(store)
    finally:store.db.close()

def dashboard_control(e,action,confirmed=False):
    t=e.x['quote']['time'] if e.x['quote'] else int(time.time()*1000)
    if action=='pause':e.pause(t)
    elif action=='resume':
        if e.x.get('account_epoch',{}).get('halted'):raise ValueError('Account epoch halted')
        if not e.x.get('runtime',{}).get('orders_enabled'):raise ValueError('Read-only worker cannot resume buys; explicitly start with --orders')
        e.resume(t)
    elif action=='exit':
        if not e.x['quote']:raise ValueError('No quote available; exit cannot be sized')
        e.manual_exit(t,e.x['quote']['bid'],confirmed)
    else:raise ValueError('Unsupported Testnet dashboard control')

def new_epoch(directory,new_directory,config,confirmed=False):
    if confirmed is not True:raise ValueError('Explicit Testnet reset confirmation required')
    old_path=Path(directory).resolve();new_path=Path(new_directory).resolve()
    if old_path==new_path or new_path.exists():raise ValueError('New epoch requires a fresh directory; old history is preserved')
    if not (old_path/'engine.sqlite').is_file():raise ValueError('Old Testnet state does not exist')
    epoch_lock=WorkerLock(old_path)
    try:old=Store(old_path/'engine.sqlite',mode='testnet')
    except BaseException:epoch_lock.close();raise
    try:
        previous=old.load()
        if not previous.x.get('account_epoch',{}).get('halted'):
            raise ValueError('Investigate and halt the old account epoch before reset recovery')
        old.update(lambda e:e.s.update(running=False,paused=True))
        new_path.mkdir(parents=True)
        new=Store(new_path/'engine.sqlite',mode='testnet')
        try:
            def initialize(e):
                e.c=config
                e.x['supersedes']=dict(session=previous.x['session'],directory=str(old_path),reason='Operator-confirmed Testnet reset')
            new.update(initialize)
        finally:new.db.close()
    finally:old.db.close();epoch_lock.close()
    return dict(created=str(new_path),live_enabled=False,orders_enabled=False)
