"""Deterministic local latency/liquidity model. No exchange transport."""
from dataclasses import dataclass, asdict
import json
from .engine import D, floor
from .paper_market import PaperAccount


@dataclass(frozen=True)
class FillModel:
    latency_ms: int = 0
    interval_ms: int = 1000
    fraction: str = '1'
    timeout_ms: int = 30000

    def validate(self):
        if any(type(v) is not int for v in (self.latency_ms,self.interval_ms,self.timeout_ms)):
            raise ValueError('Fill timing must use integer milliseconds')
        if not 0<=self.latency_ms<self.timeout_ms<=3600000 or not 1<=self.interval_ms<=3600000:
            raise ValueError('Invalid simulated fill timing')
        if not D(self.fraction).is_finite() or not 0<D(self.fraction)<=1:
            raise ValueError('Fill fraction must be in (0, 1]')
        return self


class LiquidityAccount(PaperAccount):
    def __init__(self,path,config,cash,assets,model=None):
        if model is not None:model.validate()
        super().__init__(path,config,cash,assets)
        try:
            self.db.execute('CREATE TABLE IF NOT EXISTS paper_model (id INTEGER PRIMARY KEY,payload TEXT)')
            old=self.db.execute('SELECT payload FROM paper_model WHERE id=1').fetchone()
            if not old and model is not None and model!=FillModel() and self.db.execute('SELECT 1 FROM paper_orders LIMIT 1').fetchone():
                raise ValueError('Legacy paper history uses immediate fills; preserve its model')
            self.model=FillModel(**json.loads(old[0])) if old else (model or FillModel())
            self.model.validate()
            if model is not None and model!=self.model:raise ValueError('Cannot change an existing paper fill model')
            self.db.execute('INSERT OR IGNORE INTO paper_model VALUES(1,?)',(json.dumps(asdict(self.model)),))
        except BaseException:self.db.close();raise

    def submit(self,params):
        if self.model==FillModel():return super().submit(params)
        cid=params['newClientOrderId']
        if params['symbol']!=self.c.pair or params['type']!='MARKET' or params['side'] not in ('BUY','SELL'):
            raise ValueError('Invalid paper order')
        if not self.mark:raise ValueError('No simulated execution mark')
        t,bid,ask=self.mark;buy=params['side']=='BUY'
        price=D(ask)*(1+D(self.c.slippage)) if buy else D(bid)*(1-D(self.c.slippage))
        qty=floor(D(params['quoteOrderQty'])/price,self.c.step) if buy else D(params['quantity'])
        if qty<=0 or qty%D(self.c.step) or qty<D(self.c.min_qty) or (D(self.c.max_qty)>0 and qty>D(self.c.max_qty)) or qty*price<D(self.c.min_notional):
            raise ValueError('Paper order outside current modeled size rules')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            oid=self.db.execute('SELECT COUNT(*)+1 FROM paper_orders').fetchone()[0]
            order=dict(symbol=self.c.pair,orderId=oid,clientOrderId=cid,side=params['side'],status='NEW',
                executedQty='0',cummulativeQuoteQty='0',updateTime=t)
            saved=dict(order=order,fills=[],params=params,target=str(qty),step=self.c.step,
                next_due=t+self.model.latency_ms,expires=t+self.model.timeout_ms)
            self.db.execute('INSERT INTO paper_orders VALUES(?,?)',(cid,json.dumps(saved)))
            self.db.execute('COMMIT')
        except BaseException:self.db.execute('ROLLBACK');raise
        self.advance(t,self.mark)
        return self.query(self.c.pair,cid)

    def advance(self,now,mark=None):
        """At most one slice per new observed quote; never invent catch-up fills."""
        self.db.execute('BEGIN IMMEDIATE')
        try:
            self.balances()
            rows=self.db.execute('SELECT cid,payload FROM paper_orders').fetchall()
            trade_id=sum(len(json.loads(raw)['fills']) for _,raw in rows)
            for cid,raw in rows:
                saved=json.loads(raw);order=saved['order']
                if order['status'] not in ('NEW','PARTIALLY_FILLED'):continue
                if now>=saved['expires']:
                    order.update(status='EXPIRED',updateTime=now)
                elif mark and now>=saved['next_due'] and 0<=now-mark[0]<=5000 and mark[0]>saved.get('last_quote',-1):
                    t,bid,ask=mark;buy=order['side']=='BUY'
                    price=D(ask)*(1+D(self.c.slippage)) if buy else D(bid)*(1-D(self.c.slippage))
                    remaining=D(saved['target'])-D(order['executedQty'])
                    qty=min(remaining,max(D(saved['step']),floor(D(saved['target'])*D(self.model.fraction),saved['step'])))
                    if buy:
                        available=D(saved['params']['quoteOrderQty'])-D(order['cummulativeQuoteQty'])
                        qty=min(qty,floor(available/price,saved['step']),floor(D(self.state['cash'])/(price*(1+D(self.c.fee))),saved['step']))
                    else:qty=min(qty,floor(self.state['inventory'],saved['step']))
                    if qty<=0:order.update(status='EXPIRED',updateTime=t)
                    else:
                        amount=qty*price;fee=amount*D(self.c.fee);trade_id+=1
                        saved['fills'].append(dict(symbol=self.c.pair,orderId=order['orderId'],id=trade_id,
                            qty=str(qty),price=str(price),quoteQty=str(amount),commission=str(fee),
                            commissionAsset=self.assets[1],isBuyer=buy,time=t))
                        self.state.update(cash=str(D(self.state['cash'])-amount-fee if buy else D(self.state['cash'])+amount-fee),
                            inventory=str(D(self.state['inventory'])+qty if buy else D(self.state['inventory'])-qty),
                            fees=str(D(self.state['fees'])+fee))
                        total=D(order['executedQty'])+qty
                        order.update(executedQty=str(total),cummulativeQuoteQty=str(D(order['cummulativeQuoteQty'])+amount),
                            status='FILLED' if total==D(saved['target']) else 'PARTIALLY_FILLED',updateTime=t)
                    saved.update(last_quote=t,next_due=now+self.model.interval_ms)
                self.db.execute('UPDATE paper_orders SET payload=? WHERE cid=?',(json.dumps(saved),cid))
            self.save();self.db.execute('COMMIT')
        except BaseException:self.db.execute('ROLLBACK');raise

    def cancel(self,symbol,cid):
        order=self.query(symbol,cid)
        if order['status'] in ('NEW','PARTIALLY_FILLED'):
            saved=json.loads(self.db.execute('SELECT payload FROM paper_orders WHERE cid=?',(cid,)).fetchone()[0])
            saved['order'].update(status='CANCELED',updateTime=self.mark[0] if self.mark else order['updateTime'])
            self.db.execute('UPDATE paper_orders SET payload=? WHERE cid=?',(json.dumps(saved),cid))
        return self.query(symbol,cid)
