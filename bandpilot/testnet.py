"""Isolated Testnet transport and durable intent journal.

Connected through execution.Dispatcher; existing paper replay stays isolated.
"""
import hashlib
import hmac
import json
import sqlite3
import time
import urllib.request
import urllib.parse
import urllib.error
from .engine import D
from .rate import RateGate,Deferred

class UnknownOutcome(RuntimeError): pass
class MissingOrder(UnknownOutcome): pass

class ExchangeRejected(RuntimeError):
    def __init__(self,status,code=None):
        self.status,self.code=status,code
        super().__init__(f'Testnet request rejected: HTTP {status}, code {code}')

class TestnetClient:
    base='https://testnet.binance.vision'
    def __init__(self, key='', secret='', mode='testnet', allow_orders=False, rate=None, clock=None):
        if mode!='testnet': raise ValueError('Only Testnet is supported; live execution is disabled')
        self.key=key;self.secret=secret;self.offset=None
        self.allow_orders=allow_orders
        self.clock=clock or (lambda:int(time.time()*1000))
        self._rate=rate
        self.synced_at=None
        self.priority=False

    @property
    def rate(self):
        if self._rate is None:self._rate=RateGate(clock=self.clock)
        return self._rate

    def now(self):
        if self.offset is None or self.synced_at is None or self.clock()-self.synced_at>60000:
            raise ValueError('Server clock synchronization expired')
        return self.clock()+self.offset

    def request(self, method, path, params=None, signed=True):
        if self.base!='https://testnet.binance.vision':
            raise ValueError('Live execution is disabled; endpoint override rejected')
        if method!='GET' and not self.allow_orders:
            raise ValueError('Testnet order mutations disabled in read-only mode')
        params=dict(params or {})
        if signed:
            if not self.key or not self.secret:raise ValueError('Testnet credentials unavailable; account checks blocked')
            if self.offset is None: self.sync_clock()
            params.update(timestamp=self.now(),recvWindow=5000)
        # Deliberately over-reserve weights until every route is profiled. No automatic retries.
        weight=100 if path in ('/api/v3/exchangeInfo','/api/v3/account','/api/v3/myFilters','/api/v3/account/commission','/api/v3/openOrders','/api/v3/rateLimit/order') else 5
        recovery=path in ('/api/v3/order','/api/v3/myTrades') and (method in ('GET','DELETE') or params.get('side')=='SELL')
        self.rate.acquire(weight,priority=self.priority or recovery or path=='/api/v3/time')
        query=urllib.parse.urlencode(params)
        if signed:
            query+='&signature='+hmac.new(self.secret.encode(),query.encode(),hashlib.sha256).hexdigest()
        url=self.base+path
        if method=='GET':url+='?'+query
        req=urllib.request.Request(url,data=query.encode() if method!='GET' else None,method=method,
                                   headers={'X-MBX-APIKEY':self.key,'Content-Type':'application/x-www-form-urlencoded'})
        try:
            with urllib.request.urlopen(req,timeout=12) as response:
                self.rate.observe(response.headers)
                return json.load(response)
        except urllib.error.HTTPError as exc:
            self.rate.observe(exc.headers,exc.code)
            # Never emit the request URL: it contains a signature.
            if exc.code>=500 or exc.code in (408,429,418):
                raise UnknownOutcome(f'HTTP {exc.code}; reconcile before mutation; obey Retry-After {exc.headers.get("Retry-After","unspecified")}') from None
            try:code=json.load(exc).get('code')
            except (ValueError,AttributeError):code=None
            raise ExchangeRejected(exc.code,code) from None
        except (TimeoutError,urllib.error.URLError):
            self.rate.observe({},503)
            raise UnknownOutcome('Transport interrupted; outcome unknown; reconciliation required') from None

    def sync_clock(self):
        before=self.clock()
        server=self.request('GET','/api/v3/time',signed=False)['serverTime']
        after=self.clock()
        if after-before>2000:raise RuntimeError('Clock synchronization latency too high')
        self.offset=int(server)-(before+after)//2
        self.synced_at=after

    def submit(self,p):return self.request('POST','/api/v3/order',p)
    def query(self,symbol,cid):return self.request('GET','/api/v3/order',dict(symbol=symbol,origClientOrderId=cid))
    def cancel(self,symbol,cid):return self.request('DELETE','/api/v3/order',dict(symbol=symbol,origClientOrderId=cid))
    def trades(self,symbol,order_id):
        fills=[];start=0
        while True:
            p=dict(symbol=symbol,orderId=order_id,limit=1000)
            p['fromId']=start
            batch=self.request('GET','/api/v3/myTrades',p)
            if not batch:break
            if min(int(f['id']) for f in batch)<start:
                raise UnknownOutcome('Trade pagination did not advance')
            fills.extend(batch)
            if len(batch)<1000:break
            start=max(int(f['id']) for f in batch)+1
        return fills
    def account(self):return self.request('GET','/api/v3/account')
    def exchange_info(self,symbol):return self.request('GET','/api/v3/exchangeInfo',dict(symbol=symbol),signed=False)
    def account_filters(self,symbol):return self.request('GET','/api/v3/myFilters',dict(symbol=symbol))
    def order_limits(self):return self.request('GET','/api/v3/rateLimit/order')
    def commissions(self,symbol):return self.request('GET','/api/v3/account/commission',dict(symbol=symbol))
    def open_orders(self,symbol=None):return self.request('GET','/api/v3/openOrders',dict(symbol=symbol) if symbol else {})
    def klines(self,symbol,interval,start,end):return self.request('GET','/api/v3/klines',dict(symbol=symbol,interval=interval,startTime=start,endTime=end,limit=1000),signed=False)
    def average(self,symbol):return self.request('GET','/api/v3/avgPrice',dict(symbol=symbol),signed=False)
    def quote(self,symbol):return self.request('GET','/api/v3/ticker/24hr',dict(symbol=symbol),signed=False)
    def reference(self,symbol):
        try:return self.request('GET','/api/v3/referencePrice',dict(symbol=symbol),signed=False)
        except ExchangeRejected as exc:
            if exc.code==-2043:return dict(referencePrice=None)
            raise

class Journal:
    def __init__(self,path,client,mode='testnet'):
        if mode not in ('paper-market','testnet','testnet-simulation'):raise ValueError('Live execution is disabled')
        if mode=='paper-market' and (getattr(client,'base',None)!='local://paper-account' or not getattr(client,'paper_account',False)):
            raise ValueError('Paper execution requires a local simulated account')
        if mode!='paper-market' and getattr(client,'base','https://testnet.binance.vision')!='https://testnet.binance.vision':
            raise ValueError('Endpoint isolation violation')
        if isinstance(client,TestnetClient) and mode!='testnet':
            raise ValueError('A simulated session cannot use exchange credentials')
        self.mode=mode
        self.path=str(path)
        self.client=client
        self.db=sqlite3.connect(path,isolation_level=None)
        self.db.execute('PRAGMA journal_mode=WAL')
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE name='state' AND type='table'").fetchone():
            self.db.close();raise ValueError('Order journal must be separate from engine database')
        self.db.execute('CREATE TABLE IF NOT EXISTS journal_metadata (mode TEXT NOT NULL)')
        saved=self.db.execute('SELECT mode FROM journal_metadata').fetchone()
        if not saved:
            legacy=self.db.execute("SELECT 1 FROM sqlite_master WHERE name='intents' AND type='table'").fetchone()
            self.db.execute('INSERT INTO journal_metadata VALUES (?)',('testnet' if legacy else mode,))
            saved=self.db.execute('SELECT mode FROM journal_metadata').fetchone()
        if saved[0]!=mode:
            self.db.close();raise ValueError('Journal mode isolation violation')
        self.db.execute('CREATE TABLE IF NOT EXISTS intents (cid TEXT PRIMARY KEY, params TEXT, status TEXT, result TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS fills (symbol TEXT, trade_id TEXT, payload TEXT, PRIMARY KEY(symbol,trade_id))')
        self.db.execute('CREATE TABLE IF NOT EXISTS intent_fills (cid TEXT, trade_id TEXT, payload TEXT, PRIMARY KEY(cid,trade_id))')

    def client_id(self,cycle,level):
        return 'bp-'+hashlib.sha256(f'{self.mode}:{cycle}:{level}'.encode()).hexdigest()[:28]

    def submit(self,cycle,level,params):
        cid=self.client_id(cycle,level)
        p=dict(params,newClientOrderId=cid)
        if p.get('type')!='MARKET' or p.get('side') not in ('BUY','SELL'):
            raise ValueError('Only explicit Spot market buy/sell intents supported')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            old=self.db.execute('SELECT params FROM intents WHERE cid=?',(cid,)).fetchone()
            if old:
                if json.loads(old[0])!=p:raise ValueError('Cannot change persisted intent')
                status=self.db.execute('SELECT status FROM intents WHERE cid=?',(cid,)).fetchone()[0]
                self.db.execute('COMMIT')
                if status=='DEFERRED':return self._send(cid,p)
                return self.reconcile(cid)
            if self.db.execute("SELECT 1 FROM intents WHERE status NOT IN ('FILLED','CANCELED','REJECTED','EXPIRED','EXPIRED_IN_MATCH')").fetchone():
                raise UnknownOutcome('Resolve outstanding intent before submitting another')
            self.db.execute('INSERT INTO intents VALUES(?,?,?,NULL)',(cid,json.dumps(p),'UNKNOWN'))
            self.db.execute('COMMIT')
        except BaseException:
            if self.db.in_transaction:self.db.execute('ROLLBACK')
            raise
        return self._send(cid,p)

    def _send(self,cid,p):
        # DEFERRED certifies the rate gate refused BEFORE transport; crash otherwise stays UNKNOWN.
        self.db.execute("UPDATE intents SET status='UNKNOWN' WHERE cid=?",(cid,))
        try:
            result=self.client.submit(p)
            self.db.execute('UPDATE intents SET result=? WHERE cid=?',(json.dumps(result),cid))
        except Deferred:
            self.db.execute("UPDATE intents SET status='DEFERRED' WHERE cid=?",(cid,))
            raise
        except Exception:
            raise UnknownOutcome(f'Intent {cid} requires reconciliation') from None
        return self.reconcile(cid)

    def reconcile(self,cid):
        row=self.db.execute('SELECT params FROM intents WHERE cid=?',(cid,)).fetchone()
        if not row:raise ValueError('Unknown local intent')
        p=json.loads(row[0])
        try:
            order=self.client.query(p['symbol'],cid)
            fills=self.client.trades(p['symbol'],order['orderId'])
        except ExchangeRejected as exc:
            if exc.code==-2013:raise MissingOrder(f'Intent {cid} missing on Testnet; reset or uncertain submission requires investigation') from None
            raise UnknownOutcome(f'Intent {cid} remains blocked; do not retry submission') from None
        except Deferred:raise
        except Exception:raise UnknownOutcome(f'Intent {cid} remains blocked; do not retry submission') from None
        # Validate the full trade sum before marking a terminal order reconciled.
        qty=sum(D(x['qty']) for x in fills)
        ids=[str(x['id']) for x in fills]
        valid=(len(ids)==len(set(ids)) and qty==D(order['executedQty']))
        if 'cummulativeQuoteQty' in order and all('quoteQty' in f for f in fills):
            if sum(D(f['quoteQty']) for f in fills)!=D(order['cummulativeQuoteQty']):valid=False
        for key,expected in [('symbol',p['symbol']),('clientOrderId',cid),('side',p['side'])]:
            if key in order and order[key]!=expected:valid=False
        for fill in fills:
            if 'orderId' in fill and fill['orderId']!=order['orderId']:valid=False
            if 'symbol' in fill and fill['symbol']!=p['symbol']:valid=False
            prior=self.db.execute('SELECT payload FROM fills WHERE symbol=? AND trade_id=?',(p['symbol'],str(fill['id']))).fetchone()
            if prior and json.dumps(json.loads(prior[0]),sort_keys=True)!=json.dumps(fill,sort_keys=True):
                valid=False
        previous=self.db.execute('SELECT trade_id,payload FROM intent_fills WHERE cid=?',(cid,)).fetchall()
        incoming={str(f['id']):json.dumps(f,sort_keys=True) for f in fills}
        if any(tid not in incoming or incoming[tid]!=json.dumps(json.loads(payload),sort_keys=True) for tid,payload in previous):
            valid=False
        status=order['status'] if valid else 'UNKNOWN'
        old_status=self.db.execute('SELECT status FROM intents WHERE cid=?',(cid,)).fetchone()[0]
        if old_status in ('FILLED','CANCELED','REJECTED','EXPIRED','EXPIRED_IN_MATCH') and status!=old_status:
            status='UNKNOWN'
        self.db.execute('BEGIN IMMEDIATE')
        try:
            for fill in fills if valid else []:
                self.db.execute('INSERT OR IGNORE INTO fills VALUES(?,?,?)',(p['symbol'],str(fill['id']),json.dumps(fill)))
                self.db.execute('INSERT OR IGNORE INTO intent_fills VALUES(?,?,?)',(cid,str(fill['id']),json.dumps(fill)))
            self.db.execute('UPDATE intents SET status=?, result=? WHERE cid=?',(status,json.dumps(order),cid))
            self.db.execute('COMMIT')
        except BaseException:
            self.db.execute('ROLLBACK');raise
        if status=='UNKNOWN':raise UnknownOutcome('Trades incomplete; terminal state not yet reconciled')
        return order

    def snapshot(self,cid):
        status,result=self.db.execute('SELECT status,result FROM intents WHERE cid=?',(cid,)).fetchone()
        if status=='UNKNOWN':raise UnknownOutcome('Unresolved journal snapshot')
        fills=[json.loads(r[0]) for r in self.db.execute('SELECT payload FROM intent_fills WHERE cid=?',(cid,))]
        return json.loads(result),fills

    def cancel(self,cid):
        row=self.db.execute('SELECT params FROM intents WHERE cid=?',(cid,)).fetchone()
        if not row:raise ValueError('Unknown intent')
        p=json.loads(row[0])
        self.db.execute("UPDATE intents SET status='UNKNOWN' WHERE cid=?",(cid,))
        try:self.client.cancel(p['symbol'],cid)
        except Exception:pass  # Reconciliation determines actual outcome, including timeout.
        # Late fills may have arrived during cancellation.
        return self.reconcile(cid)

def account_fills(fills,base,quote,third_asset_prices=None):
    """Accounting for buy/sell fills; third-asset quote valuation is mandatory."""
    prices=third_asset_prices or {}
    inventory=D(0);cash=D(0);fees=D(0)
    for f in fills:
        q,p,commission=map(D,(f['qty'],f['price'],f['commission']))
        notional=D(f.get('quoteQty',q*p))
        if not notional.is_finite() or notional<0:raise ValueError('Invalid trade quote amount')
        buy=f['isBuyer'];asset=f['commissionAsset']
        inventory+=q if buy else -q
        cash+=-notional if buy else notional
        if asset==base:
            inventory-=commission;fees+=commission*p
        elif asset==quote:
            cash-=commission;fees+=commission
        else:
            if commission and asset not in prices:raise ValueError('Third-asset commission valuation unavailable')
            cost=commission*D(prices.get(asset,'0'));cash-=cost;fees+=cost
    return dict(inventory=str(inventory),cash=str(cash),fees=str(fees))
