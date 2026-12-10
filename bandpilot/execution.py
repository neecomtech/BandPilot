"""Asynchronous execution for the shared closed-candle strategy.

Order intents are an outbox in engine state. Only reconciled exchange trades
change inventory. No network calls occur while producing a strategy decision.
"""
from copy import deepcopy
import json
from uuid import uuid4
from .engine import Engine, Config, D, HOUR, floor, ladder
from .testnet import account_fills

TERMINAL = frozenset(('FILLED', 'CANCELED', 'REJECTED', 'EXPIRED', 'EXPIRED_IN_MATCH'))

class ExecutionEngine(Engine):
    def __init__(self, config=None, state=None, mode='testnet-simulation', session=None):
        if mode not in ('paper-market', 'testnet-simulation', 'testnet'):
            raise ValueError('Live execution is disabled')
        super().__init__(config, state)
        self.s.setdefault('execution', dict(mode=mode, session=session or uuid4().hex,
            next_order=0, next_cycle=0, cycle_id=None, orders=[], exit=None,
            blocker=None, quote=None, market_ready=False, max_quote_age_ms=5000))
        if self.x['mode'] != mode:
            raise ValueError('Execution mode isolation violation')
        self.x.setdefault('candle_ready',self.x['market_ready'])

    def step(self, bar):
        raise ValueError('Asynchronous execution requires completed on_candle and fresh on_quote events')

    @property
    def x(self): return self.s['execution']

    def outstanding(self):
        return [o for o in self.x['orders'] if o['status'] not in TERMINAL]

    def _intent(self, t, side, params, level=None, reservation='0', reason=None):
        self.x['next_order'] += 1
        order = dict(sequence=self.x['next_order'], cycle=self.x['cycle_id'],
                     time=t, side=side, level=level, params=params, status='READY',
                     reservation=str(reservation), applied=[], reason=reason, cancel=False)
        order['exchange_attempted']=False
        self.x['orders'].append(order)
        self.log(t, f'Order intent {order["sequence"]}: {side} level {level}; reserved {reservation}')
        return order

    def buy(self, t, price, level):
        stream=self.x.get('user_stream',{})
        if stream.get('required') and (not stream.get('connected') or not stream.get('ready') or stream.get('recovering')):
            return
        if self.x['exit'] or self.x['blocker'] or self.outstanding() or self.s['paused'] or not self.s['running']:
            return
        cy = self.s['cycle']
        if level == 0 and cy:
            return
        if level and (not cy or not cy.get('ladder_ready') or cy['levels'][level-1]['status'] != 'waiting'):
            return
        allocation = D(self.c.budget)/6
        notional = floor(allocation/(1+D(self.c.fee)), self.c.quote_step)
        # Price/quantity checks are preflight estimates; exchange filters must also be refreshed.
        candidate = ladder(D(price)*(1+D(self.c.slippage)), self.c.tick) if level == 0 else [cy['levels'][level-1]]
        for item in candidate:
            if D(item['price']) <= 0:
                self.log(t, f'Buy blocked: level {level} rounds to zero price')
                return
            q = floor(notional/(D(item['price'])*(1+D(self.c.slippage))), self.c.step)
            if q <= 0 or q*D(item['price']) < D(self.c.min_notional):
                self.log(t, f'Buy blocked: level {level} below minimum after rounding')
                if level:
                    item.update(status='unusable',reason='Rounded allocation below minimum notional')
                return
        spent = D(cy['spent']) if cy else D(0)
        if spent + allocation > D(self.c.budget):
            self.x['blocker'] = 'Hard budget: spent plus reservation exceeds cycle cap'
            return
        if level == 0:
            self.x['next_cycle'] += 1
            self.x['cycle_id'] = f'{self.x["session"]}:{self.x["next_cycle"]}'
        params = dict(symbol=self.c.pair, side='BUY', type='MARKET', quoteOrderQty=str(notional))
        self._intent(t, 'BUY', params, level, allocation)
        if level:
            cy['levels'][level-1]['status'] = 'pending'
        self.s['armed'] = None

    def sell(self, t, price, reason):
        # Exit is a persistent latch: cancel/reconcile buys before sizing a sell.
        if not self.x['exit'] or reason == 'loss':
            self.x['exit'] = dict(time=t, reason=reason)
            self.log(t, f'Exit requested: {reason}; buys blocked pending reconciliation')
        self.s['pending'] = None
        for order in self.outstanding():
            if order['side'] == 'BUY':
                order['cancel'] = True
        self.prepare_exit(t, price)

    def pause(self, t):
        self.s['paused'] = True
        if self.s['pending'] == 'entry': self.s['pending'] = None
        for order in self.outstanding():
            if order['side'] == 'BUY': order['cancel'] = True
        self.log(t, 'Paused: cancel and reconcile buys; keep monitoring risk')

    def manual_exit(self, t, price, confirmed=False):
        if confirmed is not True:
            raise ValueError('Manual exit confirmation required')
        self.s['paused'] = True
        self.sell(t,price,'manual confirmed')

    def resume(self, t):
        if self.x['exit']:
            raise ValueError('Cannot resume buys while an exit is in progress')
        self.s.update(paused=False, running=True)
        self.log(t, 'Resumed: unused fixed ladder retained')

    def prepare_exit(self, t, price):
        if not self.x['exit'] or self.outstanding(): return
        cy = self.s['cycle']
        if not cy:
            self.x['exit'] = None
            self.x['cycle_id'] = None
            self.s.update(armed=None, pending=None)
            return
        qty = floor(cy['qty'], self.c.step)
        if D(self.c.max_qty)>0:qty=floor(min(qty,D(self.c.max_qty)),self.c.step)
        if qty <= 0 or qty<D(self.c.min_qty) or qty*D(price)*(1-D(self.c.slippage)) < D(self.c.min_notional):
            self._close(t, 'Residual below sell minimum')
            return
        attempts = sum(o['side']=='SELL' and o['cycle']==self.x['cycle_id'] and o.get('exchange_attempted',True) for o in self.x['orders'])
        if attempts >= 5:
            self.x['blocker'] = 'Exit retry limit reached; inventory retained for operator recovery'
            return
        self._intent(t, 'SELL', dict(symbol=self.c.pair, side='SELL', type='MARKET', quantity=str(qty)),
                     reason=self.x['exit']['reason'])

    def _close(self, t, note):
        cy = self.s['cycle']
        qty = D(cy['qty'])
        if qty:
            self.s['residuals'].append(dict(qty=str(qty), cost=cy['cost'], time=t, cycle=self.x['cycle_id']))
        cy.update(end=t, reason=self.x['exit']['reason'], residual=str(qty))
        self.s['cycles'].append(cy)
        self.s.update(cycle=None, armed=None, pending=None)
        self.x.update(exit=None, cycle_id=None)
        self.log(t, f'Cycle closed: {note}; realized net P&L {cy["pnl"]}; residual {qty}')

    def on_candle(self, bar, now, historical=False):
        """Closed 1H bars only. Decisions execute on a later fresh quote."""
        t = int(bar['time'])
        if t % HOUR or t+HOUR > now:
            raise ValueError('Incomplete candle or invalid UTC boundary')
        if self.s['cursor'] is not None:
            if t <= self.s['cursor']: return False
            if t != self.s['cursor']+HOUR:
                self.x['market_ready'] = False
                self.x['candle_ready'] = False
                raise ValueError('Market data gap: backfill required')
        o,h,l,c = (D(bar[k]) for k in ('open','high','low','close'))
        if not all(x.is_finite() and x>0 for x in (o,h,l,c)) or not l<=min(o,c)<=max(o,c)<=h:
            raise ValueError('Invalid OHLC')
        # Backfill updates indicators but may never create a historical order.
        ready = not historical and now-(t+HOUR) <= self.x['max_quote_age_ms']
        running = self.s['running']
        if not ready or self.x['exit'] or self.outstanding(): self.s['running'] = False
        try:
            result = self.observe(bar, exited=bool(self.x['exit']))
        finally:
            self.s['running'] = running
        if not ready:
            self.s['pending'] = None
            if self.s['cycle']: self.s['cycle']['tp'] = None
        self.x['market_ready'] = ready
        self.x['candle_ready'] = ready
        return result

    def on_quote(self, t, bid, ask, now):
        bid,ask = D(bid),D(ask)
        if not (bid.is_finite() and ask.is_finite() and 0<bid<=ask):
            raise ValueError('Invalid quote')
        if now-t < 0 or now-t>self.x['max_quote_age_ms']:
            self.x['market_ready'] = False
            return False
        if self.x['quote'] and t<=self.x['quote']['time']: return False
        self.x['quote'] = dict(time=t,bid=str(bid),ask=str(ask))
        # Candle continuity and quote freshness are independent blockers.
        cursor = self.s['cursor']
        if not self.x['candle_ready'] or cursor is None or now-(cursor+HOUR)>HOUR+self.x['max_quote_age_ms']:
            return False
        self.x['market_ready'] = True
        if (self.x['blocker'] or '').startswith('Submission blocked:'):
            self.x['blocker'] = None
        cy = self.s['cycle']
        if cy and self.net(bid) <= D(cy['cost'])*(1-D(self.c.loss)):
            self.sell(t,bid,'loss')
            return True
        if self.x['exit']:
            self.prepare_exit(t,bid)
            return True
        pending = self.s['pending']
        if self.outstanding() or self.x['blocker']: return False
        self.s['pending'] = None
        if pending == 'exit' and cy:
            if self.net(bid)-D(cy['cost']) >= D(self.c.minimum_profit):
                self.sell(t,bid,'take profit')
                return True
            cy['tp'] = None
            self.log(t,'Take profit skipped at execution: fresh touch required')
        if pending == 'entry' and not cy:
            self.buy(t,ask,0)
        elif cy and cy.get('ladder_ready'):
            for level,item in enumerate(cy['levels'],1):
                if ask<=D(item['price']) and item['status']=='waiting':
                    self.buy(t,ask,level)
                    break  # Reconcile this allocation before considering the next level.
        return True

    def apply_snapshot(self, sequence, order, fills, base, quote, valuations=None):
        """Atomic, idempotent cumulative order/trade reconciliation."""
        before = deepcopy(self.s)
        try:
            self._apply_snapshot(sequence,order,fills,base,quote,valuations or {})
        except BaseException:
            self.s = before
            raise

    def _apply_snapshot(self, sequence, snapshot, fills, base, quote, valuations):
        intent = next(o for o in self.x['orders'] if o['sequence']==sequence)
        status = snapshot['status']
        if not snapshot.get('localOnly'):intent['exchange_attempted']=True
        for key,expected in [('symbol',self.c.pair),('side',intent['side'])]:
            if key in snapshot and snapshot[key]!=expected:
                raise ValueError('Order identity mismatch')
        if status not in TERMINAL | {'NEW','PARTIALLY_FILLED','PENDING_NEW','PENDING_CANCEL'}:
            raise ValueError('Unrecognized exchange order state')
        if intent['status'] in TERMINAL and status != intent['status']:
            raise ValueError('Terminal order state regression')
        ids = [str(f['id']) for f in fills]
        if len(set(ids)) != len(ids) or not set(intent['applied']).issubset(ids):
            raise ValueError('Duplicate or regressing trade snapshot')
        if sum(D(f['qty']) for f in fills) != D(snapshot['executedQty']):
            raise ValueError('Incomplete trade snapshot')
        records = intent.setdefault('fill_records',{})
        if any(records.get(str(f['id']),json.dumps(f,sort_keys=True)) != json.dumps(f,sort_keys=True) for f in fills):
            raise ValueError('An already applied trade was changed')
        new = [f for f in fills if str(f['id']) not in intent['applied']]
        if intent['status'] in TERMINAL and not new: return
        if new and intent['cycle']!=self.x['cycle_id']:
            raise ValueError('Late fill belongs to a closed or different cycle; attributed inventory recovery required')
        for f in new:
            if bool(f['isBuyer']) != (intent['side']=='BUY'):
                raise ValueError('Fill side mismatch')
            if not isinstance(f['isBuyer'],bool): raise ValueError('Invalid fill side type')
            if 'orderId' in f and f['orderId']!=snapshot.get('orderId'):
                raise ValueError('Fill order identity mismatch')
            if 'symbol' in f and f['symbol']!=self.c.pair:
                raise ValueError('Fill symbol mismatch')
            if D(f['qty'])<=0 or D(f['price'])<=0 or D(f['commission'])<0:
                raise ValueError('Invalid fill amounts')
            # Validate third-asset valuation before applying any mutation.
            account_fills([f],base,quote,valuations.get(str(f['id'])))
        for f in new:
            accounting = account_fills([f],base,quote,valuations.get(str(f['id'])))
            inventory,cash,fee = map(D,(accounting['inventory'],accounting['cash'],accounting['fees']))
            t = int(f['time'])
            cy = self.s['cycle']
            if intent['side']=='BUY':
                if not cy:
                    if intent['level'] != 0: raise ValueError('Add fill without active cycle')
                    cy = dict(start=t,qty='0',cost='0',spent='0',fees='0',anchor=None,
                              levels=[],ladder_ready=False,tp=None,buys=0,pnl='0',proceeds='0')
                    self.s['cycle'] = cy
                if not intent['applied']: cy['buys'] += 1
                cy['qty'] = str(D(cy['qty'])+inventory)
                cy['cost'] = str(D(cy['cost'])-cash)
                cy['spent'] = str(D(cy['spent'])-cash)
                if D(cy['qty']) <= 0: raise ValueError('Buy commission consumed fill inventory')
                if D(cy['spent']) > D(self.c.budget):
                    self.x['blocker'] = 'Actual fill costs exceeded configured fee reserve; buys blocked'
            else:
                if not cy or -inventory>D(cy['qty']): raise ValueError('Sell exceeds attributed cycle inventory')
                removed = -inventory
                sold_cost = D(cy['cost'])*removed/D(cy['qty'])
                pnl = cash-sold_cost
                cy['qty'] = str(D(cy['qty'])-removed)
                cy['cost'] = str(D(cy['cost'])-sold_cost)
                cy['pnl'] = str(D(cy['pnl'])+pnl)
                cy['proceeds'] = str(D(cy['proceeds'])+cash)
                self.s['realized'] = str(D(self.s['realized'])+pnl)
            cy['fees'] = str(D(cy['fees'])+fee)
            self.s['fees'] = str(D(self.s['fees'])+fee)
            self.s['trades'].append(dict(time=t,side=intent['side'],price=f['price'],qty=f['qty'],
                                         trade_id=str(f['id']),order=sequence,level=intent['level']))
            intent['applied'].append(str(f['id']))
            records[str(f['id'])] = json.dumps(f,sort_keys=True)
            self.log(t,f'Reconciled {intent["side"]} trade {f["id"]}: {f["qty"]} at {f["price"]}; fee {fee}')
        if intent['status'] != status:
            self.log(int(snapshot.get('updateTime',intent['time'])),f'Order {sequence} reconciled: {status}')
        intent['status'] = status
        cy = self.s['cycle']
        if status in TERMINAL:
            if intent['side']=='BUY' and cy:
                if intent['level']==0 and fills:
                    anchor = sum(D(f['qty'])*D(f['price']) for f in fills)/sum(D(f['qty']) for f in fills)
                    cy.update(anchor=str(anchor),levels=ladder(anchor,self.c.tick),ladder_ready=True)
                    allocation = D(self.c.budget)/6/(1+D(self.c.fee))
                    for item in cy['levels']:
                        if D(item['price'])<=0:
                            item.update(status='unusable',reason='Actual first-fill anchor rounds level to zero')
                            continue
                        quantity = floor(allocation/(D(item['price'])*(1+D(self.c.slippage))),self.c.step)
                        if quantity<=0 or quantity*D(item['price'])<D(self.c.min_notional):
                            item.update(status='unusable',reason='Actual first-fill anchor leaves allocation below minimum')
                elif intent['level']:
                    cy['levels'][intent['level']-1]['status'] = 'filled' if fills else 'waiting'
                # Partial terminal fills consume the level; unused allocation is not redistributed.
            if intent['side']=='BUY' and not cy:
                self.s.update(armed=None,pending=None)
                self.x['cycle_id'] = None
            if intent['side']=='SELL' and cy and D(cy['qty'])==0:
                self._close(int(snapshot.get('updateTime',intent['time'])),'All attributed inventory sold')
