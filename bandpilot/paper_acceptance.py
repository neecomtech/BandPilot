"""Finite, credential-free acceptance using the continuous paper driver."""
import json
import time
from pathlib import Path
from .engine import Config, D, HOUR
from .fixture import generate
from .paper_market import PaperRuntime


class FixtureMarket:
    """Only public feed methods; no account, credentials or order transport."""
    def __init__(self,count=400):
        self.bars=list(generate(count));self.index=84;self.time=self.bars[84]['time']+1000
        self.tick='.01';self.step='.00001';self.minimum='5';self.status='TRADING';self.rules_error=False
    def sync_clock(self): pass
    def now(self): return self.time
    def exchange_info(self,symbol):
        if self.rules_error:raise ConnectionError('Scripted public rules outage')
        if symbol!='BTCUSDT': raise ValueError('Fixture pair is BTCUSDT')
        return dict(symbols=[dict(symbol=symbol,status=self.status,isSpotTradingAllowed=True,orderTypes=['MARKET'],
            quoteOrderQtyMarketAllowed=True,baseAsset='BTC',quoteAsset='USDT',baseAssetPrecision=5,quoteAssetPrecision=8,
            filters=[dict(filterType='PRICE_FILTER',tickSize=self.tick,minPrice='.01',maxPrice='1000000'),
                dict(filterType='LOT_SIZE',stepSize=self.step,minQty=self.step,maxQty='10000'),
                dict(filterType='MIN_NOTIONAL',minNotional=self.minimum,applyToMarket=True,avgPriceMins=0)])])
    def klines(self,symbol,interval,start,end):
        width={'1h':1,'4h':4}[interval];rows=[]
        for i in range(0,len(self.bars),width):
            group=self.bars[i:i+width]; t=group[0]['time']
            if len(group)!=width or t<start or t>end or t+width*HOUR>self.time:continue
            rows.append([t,group[0]['open'],str(max(D(b['high']) for b in group)),
                str(min(D(b['low']) for b in group)),group[-1]['close'],'0',t+width*HOUR-1])
        return rows[:1000]
    def quote(self,price=None):
        self.time+=1
        value=price or self.bars[self.index]['open']
        return dict(e='24hrTicker',s='BTCUSDT',E=self.time,b=str(value),a=str(value))
    def advance(self):
        bar=self.bars[self.index];self.index+=1;self.time=self.bars[self.index]['time']+1000
        return dict(e='kline',s='BTCUSDT',k=dict(x=True,i='1h',t=bar['time'],T=bar['time']+HOUR-1,
            o=bar['open'],h=bar['high'],l=bar['low'],c=bar['close']))


def run_acceptance(directory):
    root=Path(directory)
    if root.exists() and any(root.iterdir()):raise ValueError('Acceptance output must be fresh')
    root.mkdir(parents=True,exist_ok=True)
    market=FixtureMarket();runtime=None;started=time.monotonic()
    report=dict(status='failed',mode='paper-market',live_enabled=False,external_requests=0,
        source='Synthetic 1H OHLC and timestamped quotes through public-feed interface; local simulated account',
        checks=[],settings=Config().__dict__,unverified=['Actual public-feed profitability','Real exchange fills, liquidity and commissions'])
    def check(name,condition):
        report['checks'].append(dict(name=name,passed=bool(condition)))
        if not condition:raise AssertionError(name)
    try:
        runtime=PaperRuntime(root/'session',Config(),market=market)
        check('Historical warmup creates no orders',not runtime.store.load().x['orders'])
        runtime.handle(market.quote())
        initial=runtime.store.load().s['cursor']
        runtime.handle(market.advance());runtime.handle(market.quote())
        runtime.handle(dict(e='kline',s='BTCUSDT',k=dict(x=True,i='1h',t=initial,T=initial+HOUR-1,o='100',h='101',l='99',c='100')))
        check('Duplicate completed candles are ignored',runtime.store.load().s['cursor']==initial+HOUR)
        runtime.store.update(lambda e:e.pause(market.now()))
        runtime.handle(market.quote())
        check('Pause persists and suppresses new buys',runtime.store.load().s['paused'] and not runtime.store.load().x['orders'])
        runtime.store.update(lambda e:e.resume(market.now()))
        for _ in range(35): runtime.handle(market.advance());runtime.handle(market.quote())
        e=runtime.store.load()
        check('Closed-candle strategy creates modeled fills',bool(e.x['orders']) and bool(e.s['trades']))
        before=json.dumps(e.s,sort_keys=True);balances=runtime.account.balances()
        runtime.close();runtime=None
        runtime=PaperRuntime(root/'session',Config(),market=market)
        check('Restart preserves attributed account and order identities',runtime.account.balances()==balances and
            runtime.store.load().x['orders']==json.loads(before)['execution']['orders'])
        market.time+=6000;runtime.tick()
        check('Stale quotes disable submissions',not runtime.store.load().x['market_ready'])
        runtime.feed.invalidate('Acceptance disconnect')
        orders=len(runtime.store.load().x['orders']);runtime.handle(market.quote())
        check('Disconnected feed blocks decisions',len(runtime.store.load().x['orders'])==orders and not runtime.store.load().x['market_ready'])
        runtime.feed.backfill();runtime.handle(market.quote())
        check('Backfill and fresh quote recover continuity',runtime.store.load().x['market_ready'])
        # A missed hour is recovered through REST, suppressing any historical signal.
        market.advance();runtime.handle(market.advance());runtime.handle(market.quote())
        check('Hourly gap backfills contiguously',runtime.store.load().s['cursor']==market.bars[market.index-1]['time'])
        for _ in range(200): runtime.handle(market.advance());runtime.handle(market.quote())
        e=runtime.store.load()
        check('Continuous strategy completes cycles',len(e.s['cycles'])>0)
        check('Simulated cash, inventory and fees reconcile',runtime.audit())
        check('Fee-inclusive cycle spending stays within budget',all(D(c['spent'])<=D(e.c.budget) for c in e.s['cycles']+([e.s['cycle']] if e.s['cycle'] else [])))
        check('Local fills have no unresolved outcomes',not e.outstanding())
        report.update(status='passed',completed_cycles=len(e.s['cycles']),fees=e.s['fees'],realized=e.s['realized'],
            account=runtime.account.balances(),position=e.s['cycle'],residuals=e.s['residuals'],orders=len(e.x['orders']),
            start=market.bars[0]['time'],end=market.now(),steps=238)
    except Exception as exc:report['error']=str(exc)
    finally:
        if runtime:runtime.close()
        report['elapsed_seconds']=time.monotonic()-started
        (root/'report.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
        lines=['# Continuous paper acceptance','',f"Status: {report['status']}. Live disabled. Zero external requests; no credentials.",'',report['source'],'']
        lines += [f"- {'PASS' if c['passed'] else 'FAIL'}: {c['name']}" for c in report['checks']]
        lines += ['',f"Cycles: {report.get('completed_cycles',0)}; fees: {report.get('fees','unknown')}; realized P&L: {report.get('realized','unknown')}.",
            '','Simulated fills assume immediate full execution at bid/ask plus configured slippage and quote-asset fees. No liquidity or latency model.']
        if report.get('error'):lines+=['',report['error']]
        (root/'REPORT.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    return report
