"""Persistent deterministic exchange simulator. No credentials or network calls."""
import json
import sqlite3
from .engine import D, floor, HOUR
from .fixture import generate
from .store import Store
from .testnet import Journal
from .dispatcher import Dispatcher

class SimulatedExchange:
    base = 'https://testnet.binance.vision'  # Namespace only; no HTTP implementation.
    def __init__(self, path, fee='0.001', slippage='0.001', step='0.00001'):
        self.db = sqlite3.connect(path,isolation_level=None)
        self.db.execute('CREATE TABLE IF NOT EXISTS exchange_orders (cid TEXT PRIMARY KEY, payload TEXT)')
        self.fee,self.slippage,self.step = D(fee),D(slippage),step
        self.time=0; self.price=D(100)

    def mark(self,t,price): self.time,self.price = t,D(price)

    def submit(self,params):
        cid=params['newClientOrderId']
        old=self.db.execute('SELECT payload FROM exchange_orders WHERE cid=?',(cid,)).fetchone()
        if old: raise ValueError('Simulator refuses duplicate order submission')
        buy=params['side']=='BUY'
        price=self.price*(1+self.slippage if buy else 1-self.slippage)
        qty=floor(D(params['quoteOrderQty'])/price,self.step) if buy else D(params['quantity'])
        next_id=self.db.execute('SELECT COUNT(*)+1 FROM exchange_orders').fetchone()[0]
        trade=dict(symbol=params['symbol'],orderId=next_id,id=next_id,qty=str(qty),price=str(price),
                   commission=str(qty*price*self.fee),commissionAsset='USDT',isBuyer=buy,time=self.time)
        order=dict(symbol=params['symbol'],orderId=next_id,clientOrderId=cid,side=params['side'],status='FILLED',
                   executedQty=str(qty),updateTime=self.time)
        self.db.execute('INSERT INTO exchange_orders VALUES (?,?)',(cid,json.dumps(dict(order=order,fills=[trade]))))
        return order

    def query(self,symbol,cid):
        row=self.db.execute('SELECT payload FROM exchange_orders WHERE cid=?',(cid,)).fetchone()
        if not row: raise ValueError('Order not found; outcome must remain unknown')
        return json.loads(row[0])['order']

    def trades(self,symbol,order_id):
        for row in self.db.execute('SELECT payload FROM exchange_orders'):
            data=json.loads(row[0])
            if data['order']['orderId']==order_id:return data['fills']
        return []

    def cancel(self,symbol,cid):return self.query(symbol,cid)  # Atomic fills already terminal.

def demo(directory):
    from pathlib import Path
    root=Path(directory);root.mkdir(parents=True,exist_ok=True)
    store=Store(root/'engine.sqlite',mode='testnet-simulation')
    config=store.load().c
    exchange=SimulatedExchange(root/'exchange.sqlite',config.fee,config.slippage,config.step)
    journal=Journal(root/'journal.sqlite',exchange,mode='testnet-simulation')
    dispatcher=Dispatcher(store,journal,'BTC','USDT')
    store.update(lambda e:e.s.update(running=True))
    try:
        # Completed fixture candles decide; next open is the next observable quote.
        # No hourly lows/highs are sent as intrabar quotes: path is unknown.
        for bar in generate():
            if store.load().s['cursor'] is not None and bar['time']<=store.load().s['cursor']:continue
            t=bar['time'];exchange.mark(t,bar['open'])
            if store.load().outstanding():dispatcher.pump(now=t)
            store.update(lambda e:e.on_quote(t,bar['open'],bar['open'],t))
            dispatcher.pump(now=t)
            store.update(lambda e:e.on_candle(bar,t+HOUR))
        def finish(e):
            e.s['running']=False
            if not e.x.get('fixture_complete'):
                e.log(e.s['cursor']+HOUR,'Integration fixture complete; final open inventory retained')
                e.x['fixture_complete']=True
        store.update(finish)
        result=store.load().s
        output=dict(mode='testnet-simulation',source='synthetic hourly fixture; next-open quotes only',
                    settings=store.load().c.__dict__,start=result['series'][0]['time'],end=result['cursor']+HOUR,
                    gaps=0,latest_quote=result['execution']['quote'],blocker=result['execution']['blocker'],
                    completed_cycles=len(result['cycles']),realized=result['realized'],fees=result['fees'],
                    open_position=result['cycle'],orders=result['execution']['orders'],events=result['events'])
        (root/'report.json').write_text(json.dumps(output,indent=2))
        print(f'Simulated Testnet integration: {len(result["cycles"])} closed cycles; report {root/"report.json"}')
    finally:
        store.db.close();journal.db.close();exchange.db.close()
