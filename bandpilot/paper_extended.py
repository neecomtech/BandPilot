"""Extended offline operational acceptance, followed by multi-day strategy replay."""
from dataclasses import asdict
import hashlib
import json
import time
from pathlib import Path
from .engine import Config,D
from .paper_fills import FillModel
from .paper_market import PaperRuntime
from .paper_acceptance import FixtureMarket


class ExtendedBound(RuntimeError):pass


def run_extended(directory,hours=480,max_seconds=300,observer=None):
    max_hours=20000 if observer else 2000
    if type(hours) is not int or not 240<=hours<=max_hours:raise ValueError(f'Extended hours must be between 240 and {max_hours}')
    if not 0<max_seconds<=(86400 if observer else 300):raise ValueError('Invalid extended wall limit')
    root=Path(directory)
    if root.exists() and any(root.iterdir()):raise ValueError('Acceptance output must be fresh')
    root.mkdir(parents=True,exist_ok=True)
    market=FixtureMarket(hours+100)
    model=FillModel(latency_ms=1000,interval_ms=1000,fraction='.4',timeout_ms=10000)
    runtime=None;started=time.monotonic();events=0
    source_files=('paper_extended.py','paper_fills.py','paper_market.py','paper_acceptance.py','feed.py','execution.py','engine.py','dispatcher.py','testnet.py')
    report=dict(status='failed',mode='paper-market',scenario='extended',live_enabled=False,external_requests=0,
        source='Synthetic public-feed interface; simulated latency/liquidity; operational injected entry then closed-candle strategy',
        fill_model=asdict(model),hours=hours,checks=[],recovery_required=True,bounds=dict(max_hours=max_hours,max_events=hours*6+200,wall_seconds=max_seconds),
        source_sha256={name:hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest() for name in source_files},
        unverified=['Real latency/liquidity','Exchange rule/account eligibility','Market profitability'])
    def checkpoint():
        target=root/'report.json';tmp=target.with_suffix('.tmp')
        tmp.write_text(json.dumps(report,indent=2),encoding='utf-8');tmp.replace(target)
    def check(name,condition):
        report['checks'].append(dict(name=name,passed=bool(condition)));checkpoint()
        if not condition:raise AssertionError(name)
    def deliver(frame):
        nonlocal events
        if time.monotonic()-started>max_seconds or events>=report['bounds']['max_events']:raise ExtendedBound('Extended acceptance bound reached')
        if observer:observer(runtime,events,'before')
        runtime.handle(frame);events+=1
        if observer:observer(runtime,events,'after')
    def quote(price=None,ms=1000):
        market.time+=ms;deliver(market.quote(price))
    def restart():
        nonlocal runtime
        runtime.close();runtime=None
        runtime=PaperRuntime(root/'session',Config(),market=market)
        if observer:observer(runtime,events,'setup')
    try:
        runtime=PaperRuntime(root/'session',Config(),market=market,fill_model=model)
        if observer:observer(runtime,events,'setup')
        runtime.store.update(lambda e:e.s.update(pending='entry'))
        quote('100',0)
        check('Latency accepts NEW without immediate cash or inventory mutation',runtime.store.load().x['orders'][-1]['status']=='NEW' and runtime.account.balances()['cash']=='600')
        quote('100');e=runtime.store.load();partial=e.s['cycle']['qty']
        check('Partial buy applies one fee-bearing slice and waits for terminal anchor',e.x['orders'][-1]['status']=='PARTIALLY_FILLED' and e.s['cycle']['anchor'] is None and runtime.audit())
        state=runtime.account.balances();frame=dict(e='24hrTicker',s='BTCUSDT',E=market.time,b='100',a='100')
        deliver(frame);runtime.tick()
        check('Duplicate quote and repeated polling cannot mint more fills',runtime.account.balances()==state)
        restart()
        check('Restart preserves pending schedule, partial inventory and model',runtime.account.model==model and runtime.store.load().s['cycle']['qty']==partial and runtime.account.balances()==state)
        runtime.feed.invalidate('Scripted disconnect');quote('100')
        check('Disconnected feed cannot advance liquidity',runtime.account.balances()==state)
        runtime.feed.backfill()
        runtime.store.update(lambda e:e.pause(market.now()));runtime.tick()
        e=runtime.store.load()
        check('Pause cancels the unfilled remainder and anchors terminal partial VWAP',e.x['orders'][-1]['status']=='CANCELED' and e.s['cycle']['qty']==partial and e.s['cycle']['anchor'] is not None and runtime.audit())
        quote('100',0)
        # Create an unsent sell under the old increment, then change the rules.
        runtime.store.update(lambda e:e.manual_exit(market.now(),'100',True))
        market.step='.1';runtime.tick()
        check('Refreshed increments invalidate an unsent sell before submission',runtime.store.load().x['orders'][-1]['cancel'] and runtime.account.db.execute('SELECT COUNT(*) FROM paper_orders').fetchone()[0]==1)
        runtime.tick();quote('100')
        check('Exit replans from attributed inventory at the refreshed increment',runtime.store.load().x['orders'][-1]['params'].get('quantity')=='0.3')
        for _ in range(4):quote('100')
        e=runtime.store.load()
        check('Partial sell completes and remaining dust keeps its cost basis',not e.s['cycle'] and bool(e.s['residuals']) and runtime.audit())
        market.step='.00001';runtime.refresh_rules(force=True)
        runtime.store.update(lambda e:e.resume(market.now()))
        market.rules_error=True
        runtime.store.update(lambda e:e.s.update(pending='entry'));quote('100')
        check('Rules fetch failure blocks new submissions without losing history',not runtime.store.load().x['symbol_rules']['ready'] and runtime.store.load().x['orders'][-1]['status']=='READY')
        market.rules_error=False;runtime.refresh_rules(force=True);quote('100')
        check('Rule refresh recovery submits the original unsent identity',runtime.store.load().x['orders'][-1]['status']=='NEW')
        # No quotes: expiry cancels the unfilled modeled order, without invented fills.
        market.time+=model.timeout_ms;runtime.tick()
        check('Unfilled latency order expires without charging cash',runtime.store.load().x['orders'][-1]['status']=='EXPIRED' and not runtime.store.load().s['cycle'] and runtime.audit())
        for index in range(hours):
            deliver(market.advance())
            if index in (60,180):
                market.tick='.1' if index==60 else '.01'
                runtime.refresh_rules(force=True)
                check(f'Periodic symbol refresh at hour {index}',D(runtime.store.load().c.tick)==D(market.tick))
            for _ in range(4):quote()
            if index in (120,240):
                before=runtime.account.balances();restart()
                check(f'Extended restart at hour {index} preserves cash and fills',runtime.account.balances()==before and runtime.audit())
        e=runtime.store.load()
        natural_cycles=len(e.s['cycles'])-1
        check('Multi-day closed-candle strategy completes multiple cycles',natural_cycles>=2)
        if e.s['cycle'] or e.outstanding():
            runtime.store.update(lambda v:v.manual_exit(market.now(),v.x['quote']['bid'],True))
            for _ in range(24):quote()
        e=runtime.store.load()
        check('Extended run finishes without unresolved local orders or active cycle',not e.outstanding() and not e.s['cycle'])
        check('Cash, inventory, fees and residuals reconcile exactly',runtime.audit())
        check('All cycle costs stay within fee-inclusive budgets',all(D(c['spent'])<=D(e.c.budget) for c in e.s['cycles']))
        check('Execution history contains multiple partial buy and sell trades',sum(o['side']=='BUY' and len(o['applied'])>1 for o in e.x['orders'])>=2 and sum(o['side']=='SELL' and len(o['applied'])>1 for o in e.x['orders'])>=2)
        report.update(status='passed',completed_cycles=len(e.s['cycles']),strategy_cycles=natural_cycles,
            fees=e.s['fees'],realized=e.s['realized'],account=runtime.account.balances(),residuals=e.s['residuals'],
            position=e.s['cycle'],outstanding=e.outstanding(),orders=len(e.x['orders']),trades=len(e.s['trades']),
            settings=e.c.__dict__,start=market.bars[84]['time'],end=market.time,recovery_required=False)
    except ExtendedBound as exc:report.update(status='bounded',error=str(exc),recovery_required=True)
    except KeyboardInterrupt:report.update(status='interrupted',error='Operator interrupted',recovery_required=True)
    except Exception as exc:report.update(error=type(exc).__name__+': '+str(exc),recovery_required=True)
    finally:
        if runtime:
            try:
                e=runtime.store.load()
                report.update(position=e.s['cycle'],outstanding=e.outstanding(),residuals=e.s['residuals'],
                    account=runtime.account.balances(),fees=e.s['fees'],realized=e.s['realized'])
            finally:runtime.close()
        report.update(events=events,elapsed_seconds=time.monotonic()-started);checkpoint()
        lines=['# Extended continuous-paper acceptance','',f"Status: {report['status']}. Live disabled. No credentials or external requests.",'',report['source'],'']
        lines += [f"- {'PASS' if c['passed'] else 'FAIL'}: {c['name']}" for c in report['checks']]
        lines += ['',f"Simulated hours: {hours}; events: {events}; cycles: {report.get('completed_cycles',0)}; trades: {report.get('trades',0)}.",
            f"Fees: {report.get('fees')}; realized P&L: {report.get('realized')}. Residual inventory/cost remains in report.json.",
            '',f'Execution model: {asdict(model)}. One slice per eligible fresh quote; no order-book or empirical latency calibration.']
        if report.get('error'):lines+=['',report['error']]
        (root/'REPORT.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    return report
