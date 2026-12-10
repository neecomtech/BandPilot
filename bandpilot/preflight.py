"""Current Testnet account/filter preflight. Unexplained account changes halt an epoch."""
import hashlib
import math
from .testnet import MissingOrder
from .rate import Deferred
from decimal import ROUND_UP
from .engine import D,HOUR,floor,ladder

class PreflightBlocked(ValueError): pass

def number(value):
    n=D(value)
    if not n.is_finite() or n<0:raise PreflightBlocked('Invalid exchange numeric value')
    return n

def common_step(steps):
    values=[number(x) for x in steps if number(x)>0]
    if not values:raise PreflightBlocked('No enabled quantity increment')
    scale=max(0,max(-v.as_tuple().exponent for v in values))
    factor=10**scale
    return D(math.lcm(*(int(v*factor) for v in values)))/factor

class Rules:
    def __init__(self,symbol,account_filters=None):
        self.symbol=symbol
        if symbol['status']!='TRADING' or not symbol.get('isSpotTradingAllowed',False) or 'MARKET' not in symbol['orderTypes']:
            raise PreflightBlocked('Symbol is not available for Spot MARKET orders')
        if not symbol.get('quoteOrderQtyMarketAllowed',False):raise PreflightBlocked('Quote-budget market buys unsupported')
        self.base,self.quote=symbol['baseAsset'],symbol['quoteAsset']
        self.quote_step=D(1).scaleb(-int(symbol['quoteAssetPrecision']))
        self.filters=list(symbol['filters'])+list((account_filters or {}).get('symbolFilters',[]))
        self.asset_filters=list((account_filters or {}).get('assetFilters',[]))
        self.exchange_filters=list((account_filters or {}).get('exchangeFilters',[]))
        known={'PRICE_FILTER','PERCENT_PRICE','PERCENT_PRICE_BY_SIDE','LOT_SIZE','MARKET_LOT_SIZE','MIN_NOTIONAL','NOTIONAL',
               'MAX_NUM_ORDERS','MAX_NUM_ALGO_ORDERS','MAX_NUM_ICEBERG_ORDERS','ICEBERG_PARTS','MAX_POSITION',
               'TRAILING_DELTA','MAX_NUM_ORDER_AMENDS','MAX_NUM_ORDER_LISTS'}
        if any(f['filterType'] not in known for f in self.filters):raise PreflightBlocked('Unsupported symbol filter')
        if any(f['filterType']!='MAX_ASSET' for f in self.asset_filters):raise PreflightBlocked('Unsupported account asset filter')
        if any(f['filterType'] not in ('EXCHANGE_MAX_NUM_ORDERS','EXCHANGE_MAX_ORDERS','EXCHANGE_MAX_NUM_ALGO_ORDERS','EXCHANGE_MAX_NUM_ICEBERG_ORDERS','EXCHANGE_MAX_NUM_ORDER_LISTS') for f in self.exchange_filters):
            raise PreflightBlocked('Unsupported exchange filter')
        lots=[f for f in self.filters if f['filterType'] in ('LOT_SIZE','MARKET_LOT_SIZE')]
        self.min_qty=max([number(f['minQty']) for f in lots]+[D(0)])
        maxima=[number(f['maxQty']) for f in lots if number(f['maxQty'])>0]
        self.max_qty=min(maxima) if maxima else D(0)
        self.step=common_step([f['stepSize'] for f in lots]+[str(D(1).scaleb(-int(symbol['baseAssetPrecision'])))])
        ticks=[number(f['tickSize']) for f in self.filters if f['filterType']=='PRICE_FILTER' and number(f['tickSize'])>0]
        if not ticks:raise PreflightBlocked('Missing price tick')
        self.tick=common_step(ticks)
        mins=[number(f['minNotional']) for f in self.filters if f['filterType']=='MIN_NOTIONAL' and f.get('applyToMarket') is True]
        mins += [number(f['minNotional']) for f in self.filters if f['filterType']=='NOTIONAL' and f.get('applyMinToMarket') is True]
        self.minimum=max(mins+[self.quote_step])

    def price(self,p):
        p=number(p)
        for f in self.filters:
            if f['filterType']!='PRICE_FILTER':continue
            for key,fail in [('minPrice',lambda v:p<v),('maxPrice',lambda v:p>v)]:
                v=number(f[key])
                if v and fail(v):raise PreflightBlocked('Ladder price outside PRICE_FILTER')
            tick=number(f['tickSize'])
            if tick and p%tick:raise PreflightBlocked('Ladder price not on tick')

    def quantity(self,low,high):
        for f in self.filters:
            if f['filterType'] not in ('LOT_SIZE','MARKET_LOT_SIZE'):continue
            minimum,maximum,step=map(number,(f['minQty'],f['maxQty'],f['stepSize']))
            if minimum and low<minimum or maximum and high>maximum:raise PreflightBlocked('Quantity outside lot bounds')
            if step and (low%step or high%step):raise PreflightBlocked('Quantity not on exchange increment')

    def notional(self,low,high,average,reference):
        for f in self.filters:
            kind=f['filterType']
            if kind not in ('MIN_NOTIONAL','NOTIONAL'):continue
            use_min=f.get('applyToMarket',False) if kind=='MIN_NOTIONAL' else f.get('applyMinToMarket',False)
            use_max=kind=='NOTIONAL' and f.get('applyMaxToMarket',False)
            if not use_min and not use_max:continue
            price=reference.get('referencePrice')
            if price is None:
                if int(f['avgPriceMins'])==0:price=average.get('last_price')
                else:
                    if int(f['avgPriceMins'])!=int(average['mins']):raise PreflightBlocked('Required filter average window unavailable')
                    price=average['price']
                if price is None:raise PreflightBlocked('Last trade reference unavailable')
            p=number(price)
            if p<=0:raise PreflightBlocked('Notional reference price unavailable')
            if use_min and low*p<number(f['minNotional']):raise PreflightBlocked('Below market minimum notional')
            if use_max and high*p>number(f['maxNotional']):raise PreflightBlocked('Above market maximum notional')

def fee_bound(commission):
    # Do not rely on a BNB discount staying available. Include special and tax rates.
    bounds=[]
    for side in ('buyer','seller'):
        total=D(0)
        for kind in ('standardCommission','specialCommission','taxCommission'):
            if kind not in commission:raise PreflightBlocked('Incomplete account commission schedule')
            total+=number(commission[kind]['taker'])+number(commission[kind][side])
        bounds.append(total)
    if max(bounds)>=1:raise PreflightBlocked('Invalid commission bound')
    return max(bounds)

def ledger_balances(e,baseline):
    expected={asset:D(value) for asset,value in baseline.items()}
    for order in e.x['orders']:
        for raw in order.get('fill_records',{}).values():
            import json
            f=json.loads(raw);q=number(f['qty']);cash=number(f.get('quoteQty',q*number(f['price'])))
            base,quote=e.x['account_epoch']['base'],e.x['account_epoch']['quote']
            expected[base]=expected.get(base,D(0))+(q if f['isBuyer'] else -q)
            expected[quote]=expected.get(quote,D(0))+(-cash if f['isBuyer'] else cash)
            asset=f['commissionAsset']
            expected[asset]=expected.get(asset,D(0))-number(f['commission'])
    return expected

class AccountPreflight:
    def __init__(self,client,operator=None,journal=None,claim=None):
        self.client=client;self.operator=operator or {};self.snapshot=None
        self.journal=journal
        self.claim=claim

    def refresh(self,e):
        now=self.client.now()
        if e.x.get('account_epoch',{}).get('halted'):
            raise PreflightBlocked('Account epoch halted; preserve old state and investigate reset/transfer')
        if self.journal is not None:
            last=self.journal.db.execute("SELECT cid FROM intents WHERE status IN ('FILLED','CANCELED','EXPIRED') ORDER BY rowid DESC LIMIT 1").fetchone()
            if last:
                try:self.journal.reconcile(last[0])
                except MissingOrder:
                    e.x.setdefault('account_epoch',{})['halted']=True
                    raise PreflightBlocked('Known Testnet order disappeared; possible reset, epoch halted') from None
        info=self.client.exchange_info(e.c.pair)
        self.client.rate.configure(info.get('rateLimits',[]))
        symbol=next((s for s in info['symbols'] if s['symbol']==e.c.pair),None)
        if symbol is None:raise PreflightBlocked('Symbol missing from exchangeInfo')
        account=self.client.account()
        filters=self.client.account_filters(e.c.pair)
        commission=self.client.commissions(e.c.pair)
        orders=self.client.open_orders(None)
        counts=self.client.order_limits()
        if any(l['rateLimitType']=='ORDERS' for l in info.get('rateLimits',[])) and not counts:
            raise PreflightBlocked('Account order-rate counters unavailable')
        units={'SECOND':1000,'MINUTE':60000,'HOUR':3600000,'DAY':86400000}
        for limit in counts:
            if limit['rateLimitType']=='ORDERS' and int(limit['count'])>=int(limit['limit']):
                width=units[limit['interval']]*int(limit['intervalNum'])
                delay=(now//width+1)*width-now+250
                raise Deferred(self.client.clock()+delay,'Account order-rate limit exhausted')
        average=self.client.average(e.c.pair);reference=self.client.reference(e.c.pair)
        rules=Rules(symbol,filters)
        if account.get('canTrade') is not True or account.get('accountType')!='SPOT' or 'SPOT' not in account.get('permissions',[]):
            raise PreflightBlocked('Account lacks Spot trading permission')
        if account.get('requireSelfTradePrevention') is True:
            raise PreflightBlocked('Required account self-trade-prevention mode needs explicit support')
        if any(o.get('symbol',e.c.pair)==e.c.pair for o in orders):raise PreflightBlocked('Open exchange orders must reconcile before a new submission')
        if commission.get('symbol')!=e.c.pair:raise PreflightBlocked('Commission symbol mismatch')
        fee=fee_bound(commission)
        balances={b['asset']:number(b['free'])+number(b['locked']) for b in account['balances']}
        free={b['asset']:number(b['free']) for b in account['balances']}
        if not account.get('uid'):raise PreflightBlocked('Account identity unavailable')
        identity=hashlib.sha256(str(account['uid']).encode()).hexdigest()
        epoch=e.x.get('account_epoch')
        if epoch and epoch.get('identity')!=identity:
            epoch['halted']=True
            raise PreflightBlocked('Account identity changed; epoch halted')
        if self.claim:self.claim(identity)
        if epoch is None:
            if e.s['cycle'] or any(o['applied'] or o['status'] not in ('READY','CANCELED') for o in e.x['orders']):
                raise PreflightBlocked('Cannot establish baseline over existing inventory/history')
            epoch=dict(identity=identity,base=rules.base,quote=rules.quote,created=now,
                       baseline={a:str(b) for a,b in balances.items()},halted=False)
            e.x['account_epoch']=epoch
        if epoch['identity']!=identity or (epoch['base'],epoch['quote'])!=(rules.base,rules.quote):
            epoch['halted']=True
            raise PreflightBlocked('Account identity changed; epoch halted')
        expected=ledger_balances(e,epoch['baseline'])
        assets={rules.base,rules.quote}
        assets.update(f['asset'] for f in rules.asset_filters)
        for o in e.x['orders']:
            for raw in o.get('fill_records',{}).values():
                import json
                assets.add(json.loads(raw)['commissionAsset'])
        if any(balances.get(a,D(0))!=expected.get(a,D(0)) for a in assets):
            epoch['halted']=True
            raise PreflightBlocked('Balance conflict: possible reset, deposit, withdrawal or external trading; epoch halted')
        if any(number(b['locked'])>0 for b in account['balances'] if b['asset'] in assets):
            raise PreflightBlocked('Attributed assets locked outside reconciled bot orders')
        if fee>D(e.c.fee):raise PreflightBlocked('Configured fee reserve below verified commission bound')
        # Never move existing levels when exchange filters change.
        e.c.tick=str(rules.tick);e.c.step=str(rules.step);e.c.quote_step=str(rules.quote_step);e.c.min_notional=str(rules.minimum)
        e.c.min_qty=str(rules.min_qty);e.c.max_qty=str(rules.max_qty)
        e.c.validate()
        if e.s['cycle']:
            for level in e.s['cycle']['levels']:
                if level['status']=='waiting':
                    try:rules.price(level['price'])
                    except PreflightBlocked as exc:level.update(status='unusable',reason=str(exc))
        self.snapshot=dict(at=now,rules=rules,free=free,balances=balances,fee=fee,average=average,reference=reference,open_order_count=len(orders))
        e.x['preflight']=dict(account='verified',checked_at=self.snapshot['at'],commission_bound=str(fee),reason=None,
                              base=rules.base,quote=rules.quote)
        if (e.x['blocker'] or '').startswith('Preflight:'):e.x['blocker']=None
        return self.snapshot

    def __call__(self,e,intent):
        previous=getattr(self.client,'priority',False)
        self.client.priority=intent['side']=='SELL'
        try:return self.check(e,intent)
        finally:self.client.priority=previous

    def check(self,e,intent):
        stream=e.x.get('user_stream',{})
        if stream.get('required'):
            if stream.get('recovering') or not stream.get('ready'):
                raise PreflightBlocked('Authenticated stream REST recovery incomplete')
            if intent['side']=='BUY' and not stream.get('connected'):
                raise PreflightBlocked('Authenticated stream offline; new buys blocked')
        region=self.operator.get('hosting_region')
        if (self.operator.get('testnet_access_confirmed') is not True or
            self.operator.get('api_restrictions_confirmed') is not True or not isinstance(region,str) or not region.strip()):
            raise PreflightBlocked('Operator Testnet access, API restrictions and hosting region confirmation missing')
        # Refresh on every NEW mutation, even if cached status looked healthy.
        data=self.refresh(e)
        # Refresh quote after potentially slow account reads, using the exchange timestamp.
        before=self.client.now();latest=self.client.quote(e.c.pair);now=self.client.now()
        if now-before>2000:raise PreflightBlocked('Quote request round-trip exceeded two seconds')
        if latest.get('symbol')!=e.c.pair:raise PreflightBlocked('Quote symbol mismatch')
        if not 0<=now-int(latest['closeTime'])<=5000:raise PreflightBlocked('Post-account exchange quote is stale')
        e.on_quote(int(latest['closeTime']),latest['bidPrice'],latest['askPrice'],now)
        q=e.x['quote'];rules=data['rules']
        data['average']['last_price']=latest.get('lastPrice')
        if not e.x.get('feed',{}).get('ready') or not q or not 0<=now-q['time']<=e.x['max_quote_age_ms']:
            raise PreflightBlocked('Market feed not fresh after account refresh')
        if now-data['at']>5000:raise PreflightBlocked('Account snapshot expired')
        p=intent['params'];buy=p['side']=='BUY';bid,ask=D(q['bid']),D(q['ask'])
        if buy and (e.x['exit'] or e.s['paused'] or intent['cancel']):raise PreflightBlocked('Buy canceled by pause or higher-priority risk exit')
        if buy and intent['level'] and ask>D(e.s['cycle']['levels'][intent['level']-1]['price']):
            raise PreflightBlocked('Price recovered above add level before execution')
        if p['symbol']!=e.c.pair or p['type']!='MARKET':raise PreflightBlocked('Intent is not the configured Spot market order')
        if buy:
            cash=number(p['quoteOrderQty'])
            if floor(cash,rules.quote_step)!=cash:
                intent['cancel']=True
                raise PreflightBlocked('Intent quote precision changed; cancel and re-plan')
            if cash*(1+D(e.c.fee))>D(intent['reservation']):raise PreflightBlocked('Fee-inclusive allocation exceeded')
            spent=D(e.s['cycle']['spent']) if e.s['cycle'] else D(0)
            if spent+D(intent['reservation'])>D(e.c.budget):raise PreflightBlocked('Hard cycle budget exceeded')
            required=D(e.c.budget) if intent['level']==0 else D(intent['reservation'])
            if data['free'].get(rules.quote,D(0))<required:raise PreflightBlocked('Insufficient free quote balance for cycle/allocation')
            low=floor(cash/(ask*(1+D(e.c.slippage))),rules.step)
            high=(cash/(bid*(1-D(e.c.slippage)))/rules.step).to_integral_value(rounding=ROUND_UP)*rules.step
        else:
            low=high=number(p['quantity'])
            cy=e.s['cycle']
            if not cy or low>D(cy['qty']) or low>data['free'].get(rules.base,D(0)):
                raise PreflightBlocked('Sell exceeds attributed or free base inventory')
            sold_before=any(o['side']=='SELL' and o['cycle']==intent['cycle'] and o['applied'] for o in e.x['orders'])
            if (intent['reason']=='take profit' and (e.x['exit'] or {}).get('reason')!='loss' and
                not sold_before and e.net(bid)-D(cy['cost'])<D(e.c.minimum_profit)):
                intent['cancel']=True;e.x['exit']=None;cy['tp']=None
                e.log(now,'Take profit canceled before submission: minimum net profit missed; fresh touch required')
                raise PreflightBlocked('Take-profit threshold missed before submission')
        if low<=0:raise PreflightBlocked('Zero executable quantity')
        try:rules.quantity(low,high)
        except PreflightBlocked:
            intent['cancel']=True  # Never mutate a durable order's sizing; cancel unsent intent and re-plan.
            raise
        rules.notional(low,high,data['average'],data['reference'])
        for f in rules.filters:
            if buy and f['filterType']=='MAX_POSITION' and data['balances'].get(rules.base,D(0))+high>number(f['maxPosition']):
                raise PreflightBlocked('Maximum base position exceeded')
            if f['filterType']=='MAX_NUM_ORDERS' and int(f['maxNumOrders'])<1:raise PreflightBlocked('Symbol order limit exhausted')
        for f in rules.asset_filters:
            if f['asset']==rules.base and high>number(f['limit']):raise PreflightBlocked('Account MAX_ASSET quantity exceeded')
            if f['asset']==rules.quote:
                notional=number(p['quoteOrderQty']) if buy else high*ask*(1+D(e.c.slippage))
                if notional>number(f['limit']):raise PreflightBlocked('Account MAX_ASSET notional exceeded')
        for f in rules.exchange_filters:
            if f['filterType'] in ('EXCHANGE_MAX_NUM_ORDERS','EXCHANGE_MAX_ORDERS') and data['open_order_count']+1>int(f['maxNumOrders']):
                raise PreflightBlocked('Exchange open-order limit exhausted')
        if buy and intent['level']==0:
            for level in ladder(ask*(1+D(e.c.slippage)),rules.tick):
                rules.price(level['price'])
                qty=floor(cash/(D(level['price'])*(1+D(e.c.slippage))),rules.step)
                rules.quantity(qty,qty)
                if qty*D(level['price'])<rules.minimum:raise PreflightBlocked('An initial ladder tranche is unusable')
