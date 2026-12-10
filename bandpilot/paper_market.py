"""Continuous public-market paper trading. Execution never leaves local SQLite."""
import json
import time
import sqlite3
import urllib.request
import urllib.parse
import urllib.error
from pathlib import Path
from .engine import Config, D, HOUR, floor
from .store import Store
from .feed import Feed
from .testnet import Journal, MissingOrder, TestnetClient
from .dispatcher import Dispatcher
from .preflight import Rules, PreflightBlocked
from .rate import RateGate
from .worker_lock import WorkerLock


class PublicMarket:
    """No key, signing, private routes, order methods or configurable origin."""
    origin = 'https://data-api.binance.vision'
    paths = ('time', 'exchangeInfo', 'klines')

    def __init__(self, rate=None):
        self.rate = rate or RateGate()
        self.offset = None
        self.synced = 0

    def request(self, route, params=None):
        if route not in self.paths or self.origin != 'https://data-api.binance.vision':
            raise ValueError('Only fixed-origin public market GETs are allowed')
        self.rate.acquire(100 if route == 'exchangeInfo' else 5, priority=route == 'time')
        url = self.origin+'/api/v3/'+route+'?'+urllib.parse.urlencode(params or {})
        try:
            with urllib.request.urlopen(urllib.request.Request(url, method='GET'), timeout=12) as response:
                if urllib.parse.urlsplit(response.url).netloc != 'data-api.binance.vision':
                    raise ValueError('Public market redirect rejected')
                self.rate.observe(response.headers)
                return json.load(response)
        except urllib.error.HTTPError as exc:
            self.rate.observe(exc.headers,exc.code)
            raise ConnectionError(f'Public market HTTP {exc.code}; retry budget retained') from None
        except (urllib.error.URLError,TimeoutError):
            self.rate.observe({},503)
            raise ConnectionError('Public market transport interrupted') from None

    def sync_clock(self):
        before = int(time.time()*1000)
        server = int(self.request('time')['serverTime'])
        after = int(time.time()*1000)
        if after-before > 2000: raise ValueError('Public server clock round trip too slow')
        self.offset = server-(before+after)//2
        self.synced = after

    def now(self):
        current = int(time.time()*1000)
        if self.offset is None or current-self.synced > 60000:
            raise ValueError('Public server clock synchronization expired')
        return current+self.offset

    def exchange_info(self, symbol): return self.request('exchangeInfo', dict(symbol=symbol))
    def klines(self, symbol, interval, start, end):
        return self.request('klines', dict(symbol=symbol, interval=interval, startTime=start, endTime=end, limit=1000))


class PaperAccount:
    base = 'local://paper-account'
    paper_account = True

    def __init__(self, path, config, cash, assets):
        cash = D(cash)
        if not cash.is_finite() or cash <= 0: raise ValueError('Positive simulated starting cash required')
        self.c, self.assets = config, assets
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('CREATE TABLE IF NOT EXISTS paper_account (id INTEGER PRIMARY KEY, payload TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS paper_orders (cid TEXT PRIMARY KEY, payload TEXT)')
        saved = self.db.execute('SELECT payload FROM paper_account WHERE id=1').fetchone()
        settings = dict(mode='paper-market', pair=config.pair, initial_cash=str(cash), assets=list(assets),
                        fee=config.fee, slippage=config.slippage)
        if saved:
            self.state = json.loads(saved[0])
            if self.state['settings'] != settings:
                self.db.close(); raise ValueError('Cannot change simulated account settings; use a fresh session')
        else:
            self.state = dict(settings=settings, cash=str(cash), inventory='0', fees='0')
            self.save()
        self.mark = None

    def save(self): self.db.execute('INSERT OR REPLACE INTO paper_account VALUES(1,?)', (json.dumps(self.state),))
    def balances(self):
        self.state = json.loads(self.db.execute('SELECT payload FROM paper_account WHERE id=1').fetchone()[0])
        return dict(self.state)

    def submit(self, params):
        cid = params['newClientOrderId']
        self.db.execute('BEGIN IMMEDIATE')
        try:
            if self.db.execute('SELECT 1 FROM paper_orders WHERE cid=?', (cid,)).fetchone():
                raise ValueError('Duplicate local submission; query the persisted order')
            if params['symbol'] != self.c.pair or params['type'] != 'MARKET': raise ValueError('Invalid paper order')
            if not self.mark: raise ValueError('No fresh simulated execution mark')
            self.balances()
            buy = params['side'] == 'BUY'
            if params['side'] not in ('BUY', 'SELL'): raise ValueError('Invalid paper side')
            t, bid, ask = self.mark
            price = D(ask)*(1+D(self.c.slippage)) if buy else D(bid)*(1-D(self.c.slippage))
            qty = floor(D(params['quoteOrderQty'])/price, self.c.step) if buy else D(params['quantity'])
            notional = qty*price
            fee = notional*D(self.c.fee)
            if qty <= 0 or qty%D(self.c.step) or qty<D(self.c.min_qty) or (D(self.c.max_qty)>0 and qty>D(self.c.max_qty)) or notional<D(self.c.min_notional):
                raise ValueError('Paper fill outside modeled size rules')
            cash, inventory = D(self.state['cash']), D(self.state['inventory'])
            if buy and cash < notional+fee or not buy and inventory < qty: raise ValueError('Insufficient simulated balance')
            oid = self.db.execute('SELECT COUNT(*)+1 FROM paper_orders').fetchone()[0]
            order = dict(symbol=self.c.pair, orderId=oid, clientOrderId=cid, side=params['side'],
                         status='FILLED', executedQty=str(qty), cummulativeQuoteQty=str(notional), updateTime=t)
            fill = dict(symbol=self.c.pair, orderId=oid, id=oid, qty=str(qty), price=str(price), quoteQty=str(notional),
                        commission=str(fee), commissionAsset=self.assets[1], isBuyer=buy, time=t)
            self.state.update(cash=str(cash-notional-fee if buy else cash+notional-fee),
                              inventory=str(inventory+qty if buy else inventory-qty), fees=str(D(self.state['fees'])+fee))
            self.save()
            self.db.execute('INSERT INTO paper_orders VALUES(?,?)', (cid, json.dumps(dict(order=order, fills=[fill]))))
            self.db.execute('COMMIT')
            return order
        except BaseException:
            self.db.execute('ROLLBACK'); raise

    def query(self, symbol, cid):
        row = self.db.execute('SELECT payload FROM paper_orders WHERE cid=?', (cid,)).fetchone()
        if not row: raise MissingOrder('Local paper order missing; preserve session for recovery')
        result = json.loads(row[0])['order']
        if result['symbol'] != symbol: raise ValueError('Paper symbol mismatch')
        return result

    def trades(self, symbol, order_id):
        for row in self.db.execute('SELECT payload FROM paper_orders'):
            saved = json.loads(row[0])
            if saved['order']['orderId'] == order_id and saved['order']['symbol'] == symbol: return saved['fills']
        return []

    def cancel(self, symbol, cid): return self.query(symbol, cid)  # Atomic modeled fills.


class PaperRuntime:
    def __init__(self, directory, config=None, cash='600', market=None, fill_model=None, offline_recovery=None):
        if offline_recovery is not None and not getattr(market,'durable_offline',False):
            raise ValueError('Offline recovery requires a persisted synthetic fixture')
        if isinstance(market,TestnetClient) or getattr(market,'key',None) or getattr(market,'secret',None):
            raise ValueError('Paper market data cannot use a credential-backed or Testnet client')
        root = Path(directory); root.mkdir(parents=True, exist_ok=True)
        self.lock = WorkerLock(root)
        self.market = market or PublicMarket(RateGate(root/'public-rate.sqlite'))
        self.owns_market = market is None
        try:
            self.store = Store(root/'engine.sqlite', mode='paper-market')
            saved = self.store.load()
            if config:
                config.validate()
                core = ('pair','budget','loss','minimum_profit','fee','slippage','entry','exit','intrabar')
                if saved.s['cursor'] is not None and any(getattr(saved.c,k)!=getattr(config,k) for k in core):
                    raise ValueError('Cannot change active paper strategy; use a fresh session')
                if saved.s['cursor'] is None: self.store.update(lambda e:setattr(e,'c',config))
            c = self.store.load().c
            self.market.sync_clock()
            try:self.rules=self.fetch_rules(c.pair)
            except Exception:
                cached=saved.x.get('paper_symbol')
                if not cached:raise
                # Last valid rules permit loading/reconciling accepted local
                # orders. Every new mutation still requires a fresh fetch.
                self.rules=Rules(cached)
            def configure(e):
                for key, value in dict(tick=self.rules.tick,step=self.rules.step,min_qty=self.rules.min_qty,
                    max_qty=self.rules.max_qty,min_notional=self.rules.minimum,quote_step=self.rules.quote_step).items():
                    setattr(e.c,key,str(value))
                e.c.validate(check_funding=False)
                e.s['running'] = True
                e.x.update(runtime=dict(active=True,orders_enabled=True),user_stream=dict(required=False,state='local_simulation'))
            self.store.update(configure)
            from .paper_fills import LiquidityAccount
            self.account = LiquidityAccount(root/'account.sqlite', self.store.load().c, cash, (self.rules.base,self.rules.quote),fill_model)
            from dataclasses import asdict
            self.store.update(lambda e:e.x.update(paper_execution=asdict(self.account.model)))
            self.journal = Journal(root/'journal.sqlite', self.account, mode='paper-market')
            self.dispatcher = Dispatcher(self.store,self.journal,*self.account.assets,preflight=self.preflight)
            self.feed = Feed(self.store,self.market)
            if offline_recovery is None:self.feed.invalidate('Paper startup; public backfill required')
            # Recover committed local fills before inspecting simulated balances or accepting market events.
            self.dispatcher.pump(now=self.market.now(),reconcile_only=True)
            if offline_recovery is None:self.feed.backfill()
            else:
                def restore(e):
                    if e.s['cursor'] is None or len(e.s['fours'])<20:raise ValueError('Offline history is incomplete')
                    ready=bool(offline_recovery['feed_ready']);q=e.x['quote'];now=self.market.now()
                    e.x.setdefault('feed',{}).update(ready=ready,connected=False,reason=None if ready else 'Persisted fixture disconnect')
                    e.x['candle_ready']=ready
                    e.x['market_ready']=bool(ready and q and 0<=now-q['time']<=e.x['max_quote_age_ms'] and now-(e.s['cursor']+HOUR)<=HOUR+5000)
                self.store.update(restore)
            self.refresh_rules(force=True)
            self.audit()
        except BaseException:
            self.close(); raise

    def preflight(self,e,intent):
        try:
            rules=self.fetch_rules(e.c.pair)
            self.install_rules(e,rules,self.market.now())
            self.rules=rules;self.account.c=e.c
        except Exception as exc:
            e.x['symbol_rules']=dict(ready=False,checked_at=self.market.now(),reason=str(exc))
            raise PreflightBlocked('Paper symbol rules unavailable: '+str(exc)) from None
        quote = e.x['quote']; now = self.market.now()
        if not quote or not 0<=now-quote['time']<=e.x['max_quote_age_ms']: raise PreflightBlocked('Paper quote stale')
        balances = self.account.balances()
        if not self.reconciled(e,balances): raise PreflightBlocked('Paper account reconciliation mismatch')
        buy=intent['side']=='BUY'
        price=D(quote['ask'])*(1+D(e.c.slippage)) if buy else D(quote['bid'])*(1-D(e.c.slippage))
        qty=floor(D(intent['params']['quoteOrderQty'])/price,e.c.step) if buy else D(intent['params']['quantity'])
        invalid=(qty<=0 or qty%D(e.c.step) or qty<D(e.c.min_qty) or
            (D(e.c.max_qty)>0 and qty>D(e.c.max_qty)) or qty*price<D(e.c.min_notional) or
            (buy and D(intent['params']['quoteOrderQty'])%D(e.c.quote_step)))
        invalid=invalid or any(f['filterType']=='NOTIONAL' and f.get('applyMaxToMarket') is True and
            qty*price>D(f['maxNotional']) for f in rules.filters)
        if invalid:
            intent['cancel']=True
            raise PreflightBlocked('Unsent paper intent invalid under refreshed symbol rules; cancel and replan')
        if intent['side']=='BUY':
            required = D(intent['params']['quoteOrderQty'])*(1+D(e.c.fee))
            if D(balances['cash'])<required: raise PreflightBlocked('Insufficient simulated cash')
        elif D(balances['inventory'])<D(intent['params']['quantity']): raise PreflightBlocked('Insufficient simulated inventory')
        self.account.mark = (quote['time'],quote['bid'],quote['ask'])
        e.x['preflight'] = dict(account='simulated',base=self.rules.base,quote=self.rules.quote,checked_at=now)

    def fetch_rules(self,pair):
        symbols=self.market.exchange_info(pair)['symbols']
        if len(symbols)!=1 or symbols[0]['symbol']!=pair:raise ValueError('Public symbol mismatch')
        rules=Rules(symbols[0])
        if hasattr(self,'account') and (rules.base,rules.quote)!=self.account.assets:
            raise ValueError('Paper symbol assets changed')
        return rules

    @staticmethod
    def clear_rule_blocker(e):
        if e.x.get('symbol_rules',{}).get('ready') and not e.outstanding() and (e.x['blocker'] or '').startswith(('Preflight: Unsent paper intent','Preflight: Paper symbol rules unavailable')):
            e.x['blocker']=None

    @staticmethod
    def install_rules(e,rules,now):
        for key,value in dict(tick=rules.tick,step=rules.step,min_qty=rules.min_qty,max_qty=rules.max_qty,
                min_notional=rules.minimum,quote_step=rules.quote_step).items():setattr(e.c,key,str(value))
        cy=e.s['cycle']
        if cy and cy.get('ladder_ready'):
            for item in cy['levels']:
                if item['status'] not in ('waiting','unusable'):continue
                if item['status']=='unusable' and not item.get('reason','').startswith('Paper rule refresh:'):continue
                try:
                    rules.price(item['price'])
                    qty=floor((D(e.c.budget)/6/(1+D(e.c.fee)))/(D(item['price'])*(1+D(e.c.slippage))),e.c.step)
                    rules.quantity(qty,qty)
                    if qty*D(item['price'])<rules.minimum:raise ValueError('Below minimum notional')
                    item.update(status='waiting');item.pop('reason',None)
                except (ValueError,ArithmeticError) as exc:item.update(status='unusable',reason='Paper rule refresh: '+str(exc))
        e.x['symbol_rules']=dict(ready=True,checked_at=now,tick=e.c.tick,step=e.c.step,
            min_qty=e.c.min_qty,max_qty=e.c.max_qty,min_notional=e.c.min_notional,reason=None)
        e.x['paper_symbol']=rules.symbol
        PaperRuntime.clear_rule_blocker(e)

    def refresh_rules(self,force=False):
        e=self.store.load();now=self.market.now();status=e.x.get('symbol_rules',{})
        if not force and now-status.get('checked_at',0)<(60000 if status.get('ready') else 5000):return status.get('ready',False)
        try:
            rules=self.fetch_rules(e.c.pair)
            self.store.update(lambda v:self.install_rules(v,rules,now))
            self.rules=rules;self.account.c=self.store.load().c
            return True
        except Exception as exc:
            self.store.update(lambda v:v.x.update(symbol_rules=dict(ready=False,checked_at=now,reason=str(exc))))
            return False

    @staticmethod
    def reconciled(e,balances):
        inventory = D(e.s['cycle']['qty']) if e.s['cycle'] else D(0)
        inventory += sum(D(r['qty']) for r in e.s['residuals'])
        expected_cash = D(balances['settings']['initial_cash'])
        for intent in e.x['orders']:
            for encoded in intent.get('fill_records',{}).values():
                fill = json.loads(encoded) if isinstance(encoded,str) else encoded
                amount = D(fill['quoteQty']); fee = D(fill['commission'])
                expected_cash += -amount-fee if intent['side']=='BUY' else amount-fee
        return inventory==D(balances['inventory']) and expected_cash==D(balances['cash']) and D(e.s['fees'])==D(balances['fees'])

    def audit(self):
        e = self.store.load(); balances = self.account.balances()
        okay = self.reconciled(e,balances)
        recovering=any(o['status']=='UNKNOWN' or self.journal.db.execute('SELECT 1 FROM intents WHERE cid=? AND status=?',
            (self.journal.client_id(o['cycle'],str(o['sequence'])),'UNKNOWN')).fetchone() for o in e.outstanding())
        def record(engine):
            engine.x['paper_account'] = dict(cash=balances['cash'],inventory=balances['inventory'],fees=balances['fees'],
                initial_cash=balances['settings']['initial_cash'],reconciled=okay)
            engine.x['preflight']=dict(account='simulated' if okay else 'blocked',base=self.rules.base,
                quote=self.rules.quote,checked_at=self.market.now(),reason=None if okay else 'Local balance mismatch')
            if not okay and not recovering: engine.x['blocker']='Paper account reconciliation mismatch'; engine.s['paused']=True
        self.store.update(record)
        return okay

    def tick(self):
        self.refresh_rules()
        now = self.market.now(); e = self.store.load()
        if e.s['cursor'] is None or now-(e.s['cursor']+HOUR)>HOUR+5000: self.feed.backfill()
        if e.x.get('feed',{}).get('four_check_due'):
            self.feed.verify_four(now)
            self.store.update(lambda v:v.x['feed'].update(four_check_due=False))
        def stale(v):
            q=v.x['quote']; old=not q or not 0<=now-q['time']<=v.x['max_quote_age_ms']
            v.x['feed']['quote_stale']=old
            if old: v.x['market_ready']=False
        self.store.update(stale)
        e=self.store.load();q=e.x['quote']
        mark=(q['time'],q['bid'],q['ask']) if q and e.x['market_ready'] and e.x['feed'].get('ready') else None
        self.account.mark=mark
        self.account.advance(now,mark)
        self.dispatcher.pump(now=now)
        self.store.update(self.clear_rule_blocker)
        self.audit()
        self.store.db.execute('INSERT OR REPLACE INTO health VALUES(1,?,NULL)',(time.time(),))

    def handle(self,message):
        self.refresh_rules()
        self.feed.handle(message)
        self.tick()

    def close(self):
        if hasattr(self,'store'):
            try:
                if hasattr(self,'feed'):
                    if getattr(self.market,'durable_offline',False):
                        def stopped(e):
                            e.x.setdefault('feed',{}).update(ready=False,connected=False,reason='Offline paper worker stopped')
                            e.x.update(market_ready=False,candle_ready=False)
                        self.store.update(stopped)  # Pending candle decisions survive atomically.
                    else:self.feed.invalidate('Paper worker stopped')
                self.store.update(lambda e:e.x.setdefault('runtime',{}).update(active=False))
            finally: self.store.db.close()
        for name in ('journal','account'):
            obj=getattr(self,name,None)
            if obj: obj.db.close()
        if self.owns_market: self.market.rate.db.close()
        self.lock.close()


def run(directory,config=None,cash='600',once=False,seconds=None,fill_model=None):
    if seconds is not None and (not seconds>0 or seconds>86400): raise ValueError('Seconds must be in (0, 86400]')
    runtime=PaperRuntime(directory,config,cash,fill_model=fill_model)
    started=time.monotonic(); delay=1
    try:
        if once: runtime.tick(); return
        import websocket
        while seconds is None or time.monotonic()-started<seconds:
            socket=None
            try:
                runtime.market.sync_clock(); runtime.feed.backfill()
                socket=websocket.create_connection(runtime.feed.stream_url(),timeout=1)
                connected=time.monotonic(); synced=connected
                while (seconds is None or time.monotonic()-started<seconds) and time.monotonic()-connected<23*3600:
                    if time.monotonic()-synced>30: runtime.market.sync_clock();synced=time.monotonic()
                    try:
                        message=socket.recv()
                        if not message: raise ConnectionError('Public socket closed')
                        runtime.handle(message); delay=1
                    except websocket.WebSocketTimeoutException: runtime.tick()
            except KeyboardInterrupt: break
            except Exception as exc:
                runtime.feed.invalidate('Public connection interrupted; reconnect/backfill required')
                runtime.store.db.execute('INSERT OR REPLACE INTO health VALUES(1,?,?)',(time.time(),type(exc).__name__))
                remaining=seconds-(time.monotonic()-started) if seconds is not None else delay
                time.sleep(max(0,min(delay,remaining))); delay=min(30,delay*2)
            finally:
                if socket: socket.close()
    finally: runtime.close()
