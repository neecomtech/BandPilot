"""Explicit browser projection; private execution/account state never leaves the server."""
import time
from .engine import D

def fields(value,names):return {k:value[k] for k in names if k in value}

def cycle(value):
    if not value:return None
    result=fields(value,('start','end','qty','cost','spent','fees','anchor','tp','buys','pnl','proceeds','reason','residual'))
    result['levels']=[fields(v,('price','status','reason')) for v in value.get('levels',[])]
    return result

def payload(store):
    e=store.load();s=e.s;testnet=store.mode != 'paper'
    health=store.db.execute('SELECT heartbeat,error FROM health WHERE id=1').fetchone()
    state=fields(s,('cursor','armed','pending','paused','running','realized','fees'))
    state.update(cycle=cycle(s['cycle']),cycles=[cycle(c) for c in s['cycles']],
        residuals=[fields(r,('qty','cost','time')) for r in s['residuals']],
        series=[fields(b,('time','open','high','low','close','bb1','bb4')) for b in s['series'][-2000:]],
        trades=[fields(t,('time','side','price','qty','level','reason')) for t in s['trades'][-1000:]],
        events=[fields(v,('time','text')) for v in s['events'][-200:]])
    result=dict(mode='PAPER / PUBLIC MARKET' if store.mode=='paper-market' else 'TESTNET SIMULATION' if store.mode=='testnet-simulation' else 'TESTNET' if testnet else 'PAPER · SYNTHETIC REPLAY',testnet=store.mode in ('testnet','testnet-simulation'),
                live_enabled=False,paper_market=store.mode=='paper-market',config=e.c.__dict__,state=state,health=health,now=time.time())
    cy=s['cycle'];qty=D(cy['qty']) if cy else D(0)
    quote=e.x['quote'] if testnet else None
    price=D(quote['bid']) if quote else D(s['series'][-1]['close']) if s['series'] else D(0)
    cost=D(cy['cost']) if cy else D(0)
    unrealized=qty*price*(1-D(e.c.slippage))*(1-D(e.c.fee))-cost
    residual=sum(D(r['qty'])*price-D(r['cost']) for r in s['residuals'])
    buys=[t for t in s['trades'] if cy and t['side']=='BUY' and t['time']>=cy['start']]
    gross=sum(D(t['qty']) for t in buys)
    average=sum(D(t['qty'])*D(t['price']) for t in buys)/gross if gross else None
    pending=sum(D(o['reservation']) for o in e.outstanding() if o['side']=='BUY') if testnet else D(0)
    committed=(D(cy.get('spent',cy['cost'])) if cy else D(0))+pending
    result['metrics']=dict(qty=str(qty),cost=str(cost),committed=str(committed),fees=s['fees'],
        net_pnl=str(D(s['realized'])+unrealized+residual),average_entry=str(average) if average is not None else None,
        break_even=str(cost/qty/(1-D(e.c.fee))) if qty else None,mark=str(price))
    if testnet:
        x=e.x
        result['paper_account']=fields(x.get('paper_account',{}),('cash','inventory','fees','initial_cash','reconciled'))
        result['symbol_rules']=fields(x.get('symbol_rules',{}),('ready','checked_at','reason','tick','step','min_qty','max_qty','min_notional'))
        result['paper_execution']=fields(x.get('paper_execution',{}),('latency_ms','interval_ms','fraction','timeout_ms'))
        result['status']=dict(
            runtime=fields(x.get('runtime',{}),('orders_enabled','active')),
            feed=fields(x.get('feed',{}),('ready','connected','reason','verified_four','backfill_at','latest_closed','stream_event_at','quote_stale','source')),
            preflight=fields(x.get('preflight',{}),('account','reason','checked_at','commission_bound','base','quote')),
            user_stream=fields(x.get('user_stream',{}),('required','connected','ready','recovering','state','reason','last_event_at','last_message_at','reconciled_at','retry_at')),
            epoch_halted=x.get('account_epoch',{}).get('halted',False),blocker=x['blocker'],retry_at=x.get('retry_at'),
            quote=fields(x['quote'] or {},('time','bid','ask')),
            orders=[fields(o,('sequence','time','side','level','status','reservation','cancel')) for o in x['orders'][-30:]])
    return result
