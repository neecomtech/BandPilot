from decimal import Decimal, ROUND_DOWN
from dataclasses import dataclass, asdict

D = Decimal
HOUR = 3600000

def floor(value, step):
    return (D(value) / D(step)).to_integral_value(rounding=ROUND_DOWN) * D(step)

def bands(closes):
    if len(closes) < 20:
        return None
    xs = list(map(D, closes[-20:]))
    mean = sum(xs) / 20
    sd = (sum((x - mean) ** 2 for x in xs) / 20).sqrt()
    return [str(mean - 2 * sd), str(mean), str(mean + 2 * sd)]

def ladder(anchor, tick):
    return [dict(price=str(floor(D(anchor) * D('.97')**n, tick)), status='waiting')
            for n in range(1, 6)]

@dataclass
class Config:
    pair: str = 'BTCUSDT'
    budget: str = '600'
    loss: str = '0.12'
    minimum_profit: str = '1'
    fee: str = '0.001'
    slippage: str = '0.001'
    tick: str = '0.01'
    step: str = '0.00001'
    min_notional: str = '5'
    entry: str = 'recovery'
    exit: str = 'reentry'
    intrabar: str = 'loss_first'
    quote_step: str = '0.00000001'
    min_qty: str = '0'
    max_qty: str = '0'

    def validate(self, check_funding=True):
        for name in ('min_qty','max_qty'):
            if not D(getattr(self,name)).is_finite() or D(getattr(self,name))<0:
                raise ValueError(f'Invalid {name}')
        if not self.pair.isalnum() or not self.pair.isupper():
            raise ValueError('Use an uppercase Spot symbol')
        for name in ('budget', 'tick', 'step', 'min_notional', 'quote_step'):
            if not D(getattr(self, name)).is_finite() or D(getattr(self, name)) <= 0:
                raise ValueError(f'{name} must be positive and finite')
        for name in ('loss', 'fee', 'slippage'):
            x = D(getattr(self, name))
            if not x.is_finite() or not 0 <= x < 1 or (name == 'loss' and x == 0):
                raise ValueError(f'Invalid {name}')
        if not D(self.minimum_profit).is_finite() or D(self.minimum_profit) < 0:
            raise ValueError('Invalid minimum profit')
        if check_funding and D(self.budget) / 6 / (1 + D(self.fee)) < D(self.min_notional):
            raise ValueError('Each of six fee-reserved tranches must meet minimum notional')
        if self.entry not in ('recovery', 'immediate') or self.exit not in ('reentry', 'touch'):
            raise ValueError('Invalid variant')
        if self.intrabar not in ('loss_first','adds_first'):
            raise ValueError('Invalid intrabar assumption')

class Engine:
    def __init__(self, config=None, state=None):
        self.c = config or Config()
        # Refreshed paper rules may make future tranches infeasible; existing
        # inventory/orders must still load for reconciliation and risk exits.
        self.c.validate(check_funding=not (state and state.get('execution',{}).get('mode')=='paper-market'))
        self.s = state or dict(cursor=None, hours=[], fours=[], group=[], armed=None,
                               pending=None, cycle=None, cycles=[], events=[], paused=False,
                               running=False, realized='0', fees='0', series=[], trades=[], residuals=[])

    def log(self, t, text):
        self.s['events'].append(dict(time=t, text=text))

    def net(self, price):
        cy = self.s['cycle']
        return D(cy['qty']) * D(price) * (1-D(self.c.slippage)) * (1-D(self.c.fee))

    def buy(self, t, price, level):
        s, c = self.s, self.c
        price = D(price) * (1 + D(c.slippage))
        allocation = D(c.budget) / 6
        qty = floor(allocation / (1+D(c.fee)) / price, c.step)
        notional = qty * price
        if notional < D(c.min_notional):
            self.log(t, f'Level {level} unusable: rounded notional below minimum')
            if s['cycle']:
                s['cycle']['levels'][level-1]['status'] = 'unusable'
            return
        if level == 0:
            levels = ladder(price, c.tick)
            # Validate every level before committing the first fill.
            for l in levels:
                q = floor(allocation/(1+D(c.fee))/(D(l['price'])*(1+D(c.slippage))), c.step)
                if q * D(l['price']) < D(c.min_notional):
                    self.log(t, 'Entry blocked: ladder tranche below minimum after rounding')
                    return
            s['cycle'] = dict(start=t, qty='0', cost='0', fees='0', anchor=str(price), levels=levels, tp=None, buys=0)
        cy = s['cycle']
        fee = notional * D(c.fee)
        cost = notional + fee
        if D(cy['cost']) + cost > D(c.budget):
            raise ValueError('Hard budget exceeded')
        for key, value in [('qty', qty), ('cost', cost), ('fees', fee)]:
            cy[key] = str(D(cy[key])+value)
        cy['buys'] += 1
        s['fees'] = str(D(s['fees'])+fee)
        if level:
            cy['levels'][level-1]['status'] = 'filled'
        s['trades'].append(dict(time=t, side='BUY', price=str(price), qty=str(qty), level=level))
        self.log(t, f'BUY level {level}: {qty} at {price}; fee {fee}')

    def sell(self, t, price, reason):
        s, c, cy = self.s, self.c, self.s['cycle']
        if not cy:
            return
        execution = D(price)*(1-D(c.slippage))
        qty = floor(cy['qty'], c.step)
        if qty*execution < D(c.min_notional):
            qty = D(0)
        remainder = D(cy['qty'])-qty
        proceeds = qty*execution*(1-D(c.fee))
        fee = qty*execution*D(c.fee)
        residual_cost = D(cy['cost'])*remainder/D(cy['qty'])
        pnl = proceeds-(D(cy['cost'])-residual_cost)
        cy.update(end=t, reason=reason, proceeds=str(proceeds), pnl=str(pnl), residual=str(remainder))
        if remainder:
            s['residuals'].append(dict(qty=str(remainder), time=t, cost=str(residual_cost)))
        cy['fees'] = str(D(cy['fees'])+fee)
        s['realized'] = str(D(s['realized'])+pnl)
        s['fees'] = str(D(s['fees'])+fee)
        s['cycles'].append(cy)
        s['trades'].append(dict(time=t, side='SELL', price=str(execution), qty=str(qty), reason=reason))
        s.update(cycle=None, armed=None, pending=None)
        self.log(t, f'EXIT {reason}: net cash P&L {pnl}; residual {remainder}')

    def step(self, bar):
        s, c = self.s, self.c
        t = int(bar['time'])
        if t % HOUR:
            raise ValueError('Candle must start at a UTC hourly boundary')
        if s['cursor'] is not None and t <= s['cursor']:
            return False
        if s['cursor'] is not None and t != s['cursor']+HOUR:
            raise ValueError('Market data gap: orders blocked until backfill')
        o, h, l, close = [D(bar[k]) for k in ('open','high','low','close')]
        if not all(x.is_finite() and x > 0 for x in (o,h,l,close)) or not l <= min(o,close) <= max(o,close) <= h:
            raise ValueError('Invalid OHLC')
        cy = s['cycle']
        exited = False
        if cy:
            threshold = D(cy['cost'])*(1-D(c.loss))/D(cy['qty'])/(1-D(c.slippage))/(1-D(c.fee))
            if o <= threshold:
                self.sell(t, min(o,threshold), 'loss')
                exited = True
        pending = s['pending']
        s['pending'] = None
        if not exited and pending:
            if pending == 'entry' and s['running'] and not s['paused'] and not s['cycle']:
                self.buy(t,o,0)
                s['armed'] = None
            elif pending == 'exit' and s['cycle']:
                if self.net(o)-D(s['cycle']['cost']) >= D(c.minimum_profit):
                    self.sell(t,o,'take profit')
                    exited = True
                else:
                    s['cycle']['tp'] = None
                    self.log(t,'Take profit skipped at execution: minimum net profit missed; fresh touch required')
        cy = s['cycle']
        # Sensitivity scenario only: unknown intrabar path visits levels before low.
        if cy and c.intrabar == 'adds_first' and not s['paused'] and s['running']:
            for n, level in enumerate(cy['levels'],1):
                if level['status']=='waiting' and l <= D(level['price']):
                    self.buy(t,max(o,D(level['price'])),n)
        # Recheck newly opened exposure conservatively against this hour's low.
        if cy and not exited:
            threshold = D(cy['cost'])*(1-D(c.loss))/D(cy['qty'])/(1-D(c.slippage))/(1-D(c.fee))
            if l <= threshold:
                self.sell(t,min(o,threshold),'loss')
                exited = True
        cy = s['cycle']
        if cy and not s['paused'] and s['running']:
            for n, level in enumerate(cy['levels'],1):
                if level['status']=='waiting' and l <= D(level['price']):
                    self.buy(t,max(o,D(level['price'])),n)
        return self.observe(bar, exited)

    def observe(self, bar, exited=False):
        """Shared closed-candle signals, independent of order execution."""
        s, c = self.s, self.c
        t, h, close = int(bar['time']), D(bar['high']), D(bar['close'])
        s['hours'].append(str(close))
        b1 = bands(s['hours'])
        # Full post-fill hours only; current candle starts at fill time or later.
        cy = s['cycle']
        if cy and b1 and t >= cy['start'] and not exited:
            upper = D(b1[2])
            if cy['tp'] is not None and t > cy['tp'] and close < upper:
                cy['tp'] = None
                if self.net(close)-D(cy['cost']) >= D(c.minimum_profit):
                    s['pending'] = 'exit'
                else:
                    self.log(t+HOUR,'Take profit skipped: minimum net profit missed; fresh touch required')
            elif h >= upper:
                if c.exit == 'touch':
                    if self.net(close)-D(cy['cost']) >= D(c.minimum_profit):
                        s['pending'] = 'exit'
                elif cy['tp'] is None:
                    cy['tp'] = t
                    self.log(t+HOUR,'1H upper-band touch: exit armed')
        if t % (4*HOUR)==0:
            s['group'] = []
        s['group'].append(bar)
        b4 = None
        if (t+HOUR) % (4*HOUR)==0 and len(s['group'])==4:
            s['fours'].append(str(close))
            b4 = bands(s['fours'])
            if b4 and not s['cycle'] and s['running'] and not s['paused'] and not exited:
                index = len(s['fours'])
                if s['armed'] is not None and index-s['armed'] >= 6:
                    s['armed'] = None
                    self.log(t+HOUR,'4H setup expired')
                if close < D(b4[0]):
                    if c.entry == 'immediate':
                        s['pending'] = 'entry'
                    elif s['armed'] is None:
                        s['armed'] = index
                        self.log(t+HOUR,'4H below lower band: entry armed')
                elif s['armed'] is not None and index > s['armed']:
                    s['pending'] = 'entry'
        s['series'].append(dict(**bar, bb1=b1, bb4=b4))
        s['cursor'] = t
        return True
