"""Persistent acceptance exchange and authenticated socket: no external network."""
import hashlib
import hmac
import json
import sqlite3
from .engine import D,HOUR,floor
from .rate import RateGate
from .user_stream import ENDPOINT

class AcceptanceExchange:
    simulation=True
    base='https://testnet.binance.vision'
    key='acceptance-fixture-key'
    secret='acceptance-fixture-secret'

    def __init__(self,path,config,budget):
        if not config.pair.endswith('USDT') or len(config.pair)<=4:
            raise ValueError('Acceptance fixture supports configurable USDT pairs only')
        self.config=config;self.budget=budget;self.asset=config.pair[:-4];self.socket=None
        self.db=sqlite3.connect(path,isolation_level=None)
        self.db.execute('CREATE TABLE IF NOT EXISTS fixture_state (id INTEGER PRIMARY KEY,payload TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS fixture_orders (cid TEXT PRIMARY KEY,params TEXT,order_json TEXT,fills TEXT)')
        self.db.execute('INSERT OR IGNORE INTO fixture_state VALUES (1,?)',(json.dumps(dict(time=1704067200000+88*HOUR+1000,price='100',base='3',quote='10000',next_trade=0)),))
        self.rate=RateGate(clock=self.clock);self.synced_at=self.clock();self.priority=False

    def state(self):return json.loads(self.db.execute('SELECT payload FROM fixture_state').fetchone()[0])
    def save(self,s):self.db.execute('UPDATE fixture_state SET payload=? WHERE id=1',(json.dumps(s),))
    def clock(self):return self.state()['time']
    def now(self):return self.clock()
    def sync_clock(self):self.budget.request('clock');self.synced_at=self.clock()
    def advance(self,price=None):
        s=self.state();s['time']+=1000
        if price is not None:s['price']=str(price)
        self.save(s)

    def exchange_info(self,symbol):
        self.budget.request('exchangeInfo')
        return dict(symbols=[dict(symbol=self.config.pair,status='TRADING',isSpotTradingAllowed=True,orderTypes=['MARKET'],
            quoteOrderQtyMarketAllowed=True,baseAsset=self.asset,quoteAsset='USDT',baseAssetPrecision=5,quoteAssetPrecision=2,
            filters=[dict(filterType='PRICE_FILTER',tickSize='.01',minPrice='.01',maxPrice='1000000'),
                     dict(filterType='LOT_SIZE',stepSize='.001',minQty='.001',maxQty='10000'),
                     dict(filterType='MARKET_LOT_SIZE',stepSize='0',minQty='0',maxQty='10000'),
                     dict(filterType='MIN_NOTIONAL',minNotional='5',applyToMarket=True,avgPriceMins=5)])],
            rateLimits=[dict(rateLimitType='REQUEST_WEIGHT',interval='MINUTE',intervalNum=1,limit=6000)])

    def account(self):
        self.budget.request('account');s=self.state()
        return dict(uid='acceptance-simulated-account',canTrade=True,accountType='SPOT',permissions=['SPOT'],
                    balances=[dict(asset=self.asset,free=s['base'],locked='0'),dict(asset='USDT',free=s['quote'],locked='0')])
    def account_filters(self,symbol):self.budget.request('myFilters');return dict(symbolFilters=[],assetFilters=[],exchangeFilters=[])
    def order_limits(self):self.budget.request('order limits');return []
    def commissions(self,symbol):
        self.budget.request('commission')
        return dict(symbol=symbol,standardCommission=dict(taker=self.config.fee,buyer='0',seller='0'),
                    specialCommission=dict(taker='0',buyer='0',seller='0'),taxCommission=dict(taker='0',buyer='0',seller='0'))
    def open_orders(self,symbol):
        self.budget.request('open orders')
        return [json.loads(o) for o, in self.db.execute('SELECT order_json FROM fixture_orders') if json.loads(o)['status'] not in ('FILLED','CANCELED','EXPIRED','REJECTED')]
    def average(self,symbol):self.budget.request('average');return dict(price=self.state()['price'],mins=5)
    def reference(self,symbol):self.budget.request('reference');return dict(referencePrice=None)
    def quote(self,symbol):
        self.budget.request('quote');s=self.state()
        return dict(symbol=symbol,closeTime=s['time'],bidPrice=s['price'],askPrice=s['price'],lastPrice=s['price'])
    def klines(self,symbol,interval,start,end):
        self.budget.request('klines');width={'1h':HOUR,'4h':4*HOUR,'1s':1000}[interval]
        return [[t,'100','101','99','100','0',t+width-1] for t in range(start,min(end+1,self.clock()//width*width),width)][:1000]

    def submit(self,p):
        self.budget.request('submit');self.budget.mutation(p,self.config.fee)
        cid=p['newClientOrderId']
        if self.db.execute('SELECT 1 FROM fixture_orders WHERE cid=?',(cid,)).fetchone():raise ValueError('Duplicate fixture submission')
        oid=self.db.execute('SELECT COUNT(*)+1 FROM fixture_orders').fetchone()[0]
        buy=p['side']=='BUY';price=D(self.state()['price'])
        requested=floor(D(p['quoteOrderQty'])/price,'.001') if buy else D(p['quantity'])
        qty=floor(requested*D('.4'),'.001') if buy else floor(requested/2,'.001') if oid==2 else max(D(0),requested-D('.001'))
        order=dict(symbol=p['symbol'],clientOrderId=cid,side=p['side'],orderId=oid,status='PARTIALLY_FILLED' if buy else 'CANCELED',executedQty='0',updateTime=self.clock())
        self.db.execute('INSERT INTO fixture_orders VALUES (?,?,?,?)',(cid,json.dumps(p),json.dumps(order),'[]'))
        self.fill(cid,qty,price)
        # First buy is accepted but its HTTP response is lost; it must NEVER be resent.
        if buy:raise TimeoutError('Simulated accepted-order response timeout')
        return self.query(p['symbol'],cid)

    def fill(self,cid,qty,price):
        raw,rows=self.db.execute('SELECT order_json,fills FROM fixture_orders WHERE cid=?',(cid,)).fetchone()
        order,fills=json.loads(raw),json.loads(rows);s=self.state();s['next_trade']+=1
        buy=order['side']=='BUY';cash=qty*price;fee=cash*D(self.config.fee)
        fill=dict(symbol=order['symbol'],orderId=order['orderId'],id=s['next_trade'],qty=str(qty),price=str(price),quoteQty=str(cash),
                  commission=str(fee),commissionAsset='USDT',isBuyer=buy,time=s['time'])
        fills.append(fill);s['base']=str(D(s['base'])+(qty if buy else -qty));s['quote']=str(D(s['quote'])+(-cash if buy else cash)-fee)
        order.update(executedQty=str(sum(D(f['qty']) for f in fills)),updateTime=s['time'])
        self.db.execute('BEGIN IMMEDIATE')
        try:
            self.save(s);self.db.execute('UPDATE fixture_orders SET order_json=?,fills=? WHERE cid=?',(json.dumps(order),json.dumps(fills),cid));self.db.execute('COMMIT')
        except BaseException:self.db.execute('ROLLBACK');raise
        if self.socket:self.socket.queue.append(dict(subscriptionId=0,event=dict(e='executionReport',E=s['time'],s=order['symbol'],c=cid,C='',I=s['next_trade'],t=fill['id'],z=order['executedQty'],X=order['status'])))

    def cancel(self,symbol,cid):
        self.budget.request('cancel');self.budget.cancel()
        raw,p=self.db.execute('SELECT order_json,params FROM fixture_orders WHERE cid=?',(cid,)).fetchone()
        order,params=json.loads(raw),json.loads(p)
        if order['side']=='BUY' and order['status']=='PARTIALLY_FILLED':
            self.fill(cid,floor(D(params['quoteOrderQty'])/100*D('.2'),'.001'),D(100))
        order=self.query(symbol,cid);order['status']='CANCELED'
        self.db.execute('UPDATE fixture_orders SET order_json=? WHERE cid=?',(json.dumps(order),cid))
        return order
    def query(self,symbol,cid):
        self.budget.request('order query')
        return json.loads(self.db.execute('SELECT order_json FROM fixture_orders WHERE cid=?',(cid,)).fetchone()[0])
    def trades(self,symbol,oid):
        self.budget.request('trade query')
        return next(json.loads(f) for o,f in self.db.execute('SELECT order_json,fills FROM fixture_orders') if json.loads(o)['orderId']==oid)
    def socket_factory(self,url,**options):
        if url!=ENDPOINT:raise ValueError('Only the fixed Testnet namespace is accepted')
        self.budget.request('simulated socket connect');self.socket=MemorySocket(self);return self.socket
    def close(self):self.rate.db.close();self.db.close()

class MemorySocket:
    def __init__(self,client):self.client=client;self.queue=[];self.closed=False
    def settimeout(self,t):pass
    def send(self,raw):
        self.client.budget.request('simulated socket request');frame=json.loads(raw)
        if frame['method']=='userDataStream.subscribe.signature':
            p=frame['params'];message='&'.join(f'{k}={p[k]}' for k in sorted(p) if k!='signature')
            expected=hmac.new(self.client.secret.encode(),message.encode(),hashlib.sha256).hexdigest()
            if p['signature']!=expected:raise ValueError('Fixture rejected subscription signature')
            result=dict(subscriptionId=0)
        elif frame['method']=='session.subscriptions':result=[dict(subscriptionId=0)]
        else:raise ValueError('Fixture received unsupported socket method')
        self.queue.append(dict(id=frame['id'],status=200,result=result))
    def recv(self):
        if not self.queue:raise TimeoutError()
        return json.dumps(self.queue.pop(0))
    def close(self):self.closed=True
