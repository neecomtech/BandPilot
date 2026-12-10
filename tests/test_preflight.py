import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
from bandpilot.engine import Config,D,HOUR,floor
from bandpilot.execution import ExecutionEngine
from bandpilot.preflight import AccountPreflight,PreflightBlocked,Rules,fee_bound,common_step
from bandpilot.rate import RateGate,Deferred
from bandpilot.testnet import TestnetClient,Journal,UnknownOutcome,ExchangeRejected
from bandpilot.feed import Feed
from bandpilot.store import Store
from bandpilot.valuation import TradeValuator
from bandpilot.runtime import Runtime,control,new_epoch

def symbol():
    return dict(symbol='BTCUSDT',status='TRADING',isSpotTradingAllowed=True,orderTypes=['MARKET'],
        quoteOrderQtyMarketAllowed=True,baseAsset='BTC',quoteAsset='USDT',baseAssetPrecision=5,quoteAssetPrecision=2,
        filters=[dict(filterType='PRICE_FILTER',tickSize='.01',minPrice='.01',maxPrice='1000000'),
                 dict(filterType='LOT_SIZE',stepSize='.001',minQty='.001',maxQty='10000'),
                 dict(filterType='MARKET_LOT_SIZE',stepSize='.002',minQty='0',maxQty='10000'),
                 dict(filterType='MIN_NOTIONAL',minNotional='5',applyToMarket=True,avgPriceMins=5)])

class FakeClient:
    base='https://testnet.binance.vision'
    def __init__(self):
        self.time=88*HOUR+1000;self.key='fixture';self.secret='fixture';self.offset=0;self.synced_at=self.time
        self.rate=RateGate(clock=self.clock);self.spec=symbol();self.missing=None;self.four_bad=False;self.open=[]
        self.balances=[dict(asset='BTC',free='3',locked='0'),dict(asset='USDT',free='10000',locked='0'),dict(asset='BNB',free='5',locked='0')]
        self.identity=1;self.can_trade=True;self.tax='0';self.asset_filters=[];self.reference_price=None
    def clock(self):return self.time
    def now(self):return self.time
    def sync_clock(self):self.synced_at=self.time
    def exchange_info(self,s):return dict(symbols=[deepcopy(self.spec)],rateLimits=[dict(rateLimitType='REQUEST_WEIGHT',interval='MINUTE',intervalNum=1,limit=6000)])
    def account(self):return dict(uid=self.identity,canTrade=self.can_trade,accountType='SPOT',permissions=['SPOT'],balances=deepcopy(self.balances))
    def account_filters(self,s):return dict(symbolFilters=[],exchangeFilters=[],assetFilters=self.asset_filters)
    def order_limits(self):return []
    def commissions(self,s):
        return dict(symbol=s,standardCommission=dict(taker='.001',buyer='0',seller='0'),
                    specialCommission=dict(taker='0',buyer='0',seller='0'),taxCommission=dict(taker=self.tax,buyer='0',seller='0'))
    def open_orders(self,s):return self.open
    def average(self,s):return dict(price='100',mins=5)
    def reference(self,s):return dict(referencePrice=self.reference_price)
    def quote(self,s):return dict(symbol=s,closeTime=self.time,bidPrice='100',askPrice='100',lastPrice='100')
    def klines(self,s,interval,start,end):
        width={'1h':HOUR,'4h':4*HOUR,'1s':1000}[interval]
        return [[t,'100','101','99','102' if self.four_bad and interval=='4h' else '100','0',t+width-1]
                for t in range(start,min(end+1,self.time//width*width),width) if t!=self.missing][:1000]

class AccountTests(unittest.TestCase):
    def setUp(self):
        self.client=FakeClient();self.e=ExecutionEngine(Config(),mode='testnet')
        self.e.s.update(running=True,cursor=87*HOUR)
        self.e.x.update(market_ready=True,candle_ready=True,feed=dict(ready=True),
                        quote=dict(time=self.client.now()-1,bid='100',ask='100'))
        self.p=AccountPreflight(self.client,dict(testnet_access_confirmed=True,api_restrictions_confirmed=True,hosting_region='fixture'))
    def tearDown(self):self.client.rate.db.close()
    def entry(self):
        self.p.refresh(self.e);self.e.buy(self.client.time,'100',0)
        return self.e.outstanding()[0]

    def test_dynamic_steps_precision_fees_and_full_preflight(self):
        intent=self.entry();self.client.time+=1;self.p(self.e,intent)
        self.assertEqual(D(self.e.c.step),D('.002'))
        self.assertEqual(D(self.e.c.quote_step),D('.01'))
        self.assertEqual(D(intent['params']['quoteOrderQty']),D('99.90'))
        self.assertEqual(self.e.x['preflight']['account'],'verified')
        self.assertEqual(common_step(['.002','.003','0']),D('.006'))

    def test_permissions_open_orders_and_operator_gate(self):
        self.client.can_trade=False
        with self.assertRaises(PreflightBlocked):self.p.refresh(self.e)
        self.client.can_trade=True;self.client.open=[dict(orderId=2)]
        with self.assertRaises(PreflightBlocked):self.p.refresh(self.e)
        self.client.open=[];intent=self.entry();self.p.operator={}
        with self.assertRaisesRegex(PreflightBlocked,'Operator'):self.p(self.e,intent)
        self.p.operator=dict(testnet_access_confirmed='false',api_restrictions_confirmed=True,hosting_region='fixture')
        with self.assertRaisesRegex(PreflightBlocked,'Operator'):self.p(self.e,intent)

    def test_commission_tax_and_special_reserve(self):
        self.client.tax='.001'
        self.assertEqual(fee_bound(self.client.commissions('BTCUSDT')),D('.002'))
        with self.assertRaisesRegex(PreflightBlocked,'fee reserve'):self.p.refresh(self.e)

    def test_balance_conflict_latches_and_cannot_auto_rebase(self):
        self.p.refresh(self.e);self.client.balances[1]['free']='9999'
        with self.assertRaisesRegex(PreflightBlocked,'Balance conflict'):self.p.refresh(self.e)
        self.assertTrue(self.e.x['account_epoch']['halted'])
        self.client.balances[1]['free']='10000'
        with self.assertRaisesRegex(PreflightBlocked,'halted'):self.p.refresh(self.e)

    def test_account_identity_reset(self):
        self.p.refresh(self.e);self.client.identity=2
        with self.assertRaisesRegex(PreflightBlocked,'identity changed'):self.p.refresh(self.e)
        self.assertTrue(self.e.x['account_epoch']['halted'])

    def test_actual_commission_assets_reconcile_balances(self):
        intent=self.entry();f=dict(id=1,qty='.5',price='100',quoteQty='50',commission='.01',commissionAsset='BNB',isBuyer=True,time=self.client.time)
        self.e.apply_snapshot(intent['sequence'],dict(status='FILLED',executedQty='.5'),[f],'BTC','USDT',{'1':{'BNB':'200'}})
        self.client.balances[0]['free']='3.5';self.client.balances[1]['free']='9950';self.client.balances[2]['free']='4.99'
        self.p.refresh(self.e)
        self.assertFalse(self.e.x['account_epoch']['halted'])
        self.assertEqual(D(self.e.s['cycle']['cost']),D(52))

    def test_notional_reference_window_and_max_position(self):
        r=Rules(symbol())
        with self.assertRaisesRegex(PreflightBlocked,'minimum'):r.notional(D('.01'),D('.01'),dict(mins=5,price='100'),dict(referencePrice=None))
        with self.assertRaisesRegex(PreflightBlocked,'window'):r.notional(D(1),D(1),dict(mins=1,price='100'),dict(referencePrice=None))
        r.notional(D(1),D(1),dict(mins=1,price='100'),dict(referencePrice='100'))
        self.client.spec['filters'].append(dict(filterType='MAX_POSITION',maxPosition='3.5'))
        intent=self.entry();self.client.time+=1
        with self.assertRaisesRegex(PreflightBlocked,'Maximum base'):self.p(self.e,intent)

    def test_market_notional_flags_and_market_lot_zero_fields(self):
        s=symbol();s['filters'][2].update(stepSize='0',maxQty='0')
        s['filters'].append(dict(filterType='NOTIONAL',minNotional='500',maxNotional='1',applyMinToMarket=False,applyMaxToMarket=False,avgPriceMins=5))
        r=Rules(s);self.assertEqual(r.step,D('.001'))
        r.notional(D(1),D(1),dict(mins=5,price='100'),dict(referencePrice=None))

    def test_max_asset_is_per_order_not_total_holdings(self):
        self.client.asset_filters=[dict(filterType='MAX_ASSET',asset='BTC',limit='1')]
        intent=self.entry();self.client.time+=1;self.p(self.e,intent)  # Existing three BTC do not consume this cap.
        self.client.asset_filters=[dict(filterType='MAX_ASSET',asset='USDT',limit='50')]
        self.client.time+=1
        with self.assertRaisesRegex(PreflightBlocked,'MAX_ASSET notional'):self.p(self.e,intent)

    def test_quote_precision_unknown_filter_and_free_budget(self):
        intent=self.entry();intent['params']['quoteOrderQty']='99.901';self.client.time+=1
        with self.assertRaisesRegex(PreflightBlocked,'precision'):self.p(self.e,intent)
        s=symbol();s['filters'].append(dict(filterType='FUTURE_RULE'))
        with self.assertRaisesRegex(PreflightBlocked,'Unsupported'):Rules(s)
        self.client.balances[1]['free']='500';self.e.x.pop('account_epoch')
        self.e.x['orders']=[];self.e.x['cycle_id']=None
        intent=self.entry();self.client.time+=1
        with self.assertRaisesRegex(PreflightBlocked,'Insufficient'):self.p(self.e,intent)

    def test_minimum_residual_and_market_max_sell_chunk(self):
        self.e.c.max_qty='.2';self.e.c.min_qty='.01'
        self.e.buy(self.client.time,'100',0);intent=self.e.outstanding()[0]
        f=dict(id=1,qty='.5',price='100',commission='0',commissionAsset='USDT',isBuyer=True,time=self.client.time)
        self.e.apply_snapshot(intent['sequence'],dict(status='FILLED',executedQty='.5'),[f],'BTC','USDT')
        self.e.sell(self.client.time,'100','loss')
        self.assertEqual(D(self.e.outstanding()[0]['params']['quantity']),D('.2'))

    def test_order_rate_counter_blocks_before_submission(self):
        intent=self.entry();self.client.time+=1
        with patch.object(self.client,'order_limits',return_value=[dict(rateLimitType='ORDERS',interval='SECOND',intervalNum=10,limit=1,count=1)]):
            with self.assertRaises(Deferred):self.p(self.e,intent)

    def test_take_profit_rechecked_after_account_quote_refresh(self):
        intent=self.entry()
        f=dict(id=1,qty='.5',price='100',quoteQty='50',commission='0',commissionAsset='USDT',isBuyer=True,time=self.client.time)
        self.e.apply_snapshot(intent['sequence'],dict(status='FILLED',executedQty='.5'),[f],'BTC','USDT')
        self.client.balances[0]['free']='3.5';self.client.balances[1]['free']='9950'
        self.e.sell(self.client.time,'110','take profit')
        sell=self.e.outstanding()[0];self.client.time+=1
        with self.assertRaisesRegex(PreflightBlocked,'threshold missed'):self.p(self.e,sell)
        self.assertTrue(sell['cancel']);self.assertIsNone(self.e.x['exit'])
        self.assertIsNone(self.e.s['cycle']['tp'])

class FeedTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.store=Store(Path(self.temp.name)/'engine.db',mode='testnet')
        self.client=FakeClient();self.feed=Feed(self.store,self.client)
    def tearDown(self):self.store.db.close();self.client.rate.db.close();self.temp.cleanup()

    def test_backfill_closed_alignment_no_historical_orders_and_duplicate(self):
        self.store.update(lambda e:e.s.update(running=True))
        self.assertEqual(self.feed.backfill(),84)
        e=self.store.load();self.assertEqual(len(e.s['fours']),21)
        self.assertTrue(e.x['feed']['ready']);self.assertEqual(e.x['orders'],[])
        self.assertEqual(self.feed.backfill(),0)
        self.assertIn('stream.testnet.binance.vision',self.feed.stream_url())

    def test_missing_history_and_four_mismatch_stay_blocked(self):
        self.client.missing=10*HOUR
        with self.assertRaisesRegex(ValueError,'Gap'):self.feed.backfill()
        self.assertFalse(self.store.load().x['feed']['ready'])
        self.client.missing=None;self.client.four_bad=True
        with self.assertRaisesRegex(ValueError,'mismatch'):self.feed.backfill()
        self.assertFalse(self.store.load().x['feed']['ready'])

    def test_quote_uses_exchange_timestamp_and_stale_does_not_trade(self):
        self.feed.backfill()
        self.store.update(lambda e:e.s.update(running=True,pending='entry'))
        self.feed.handle(dict(e='24hrTicker',s='BTCUSDT',E=self.client.time-6000,b='100',a='100'))
        self.assertEqual(self.store.load().x['orders'],[])
        self.feed.handle(dict(e='24hrTicker',s='BTCUSDT',E=self.client.time,b='100',a='100'))
        self.assertEqual(len(self.store.load().outstanding()),1)

    def test_disconnect_invalidates_and_restart_backfills_without_duplicate(self):
        self.feed.backfill();cursor=self.store.load().s['cursor']
        with self.assertRaises(ConnectionError):self.feed.handle(dict(e='serverShutdown'))
        self.assertFalse(self.store.load().x['feed']['ready'])
        self.client.time+=2*HOUR
        self.assertEqual(self.feed.backfill(),2)
        self.assertEqual(self.store.load().s['cursor'],cursor+2*HOUR)

    def test_open_kline_is_ignored_and_symbol_rejected(self):
        self.feed.backfill()
        self.assertFalse(self.feed.handle(dict(e='kline',s='BTCUSDT',k=dict(x=False))))
        with self.assertRaises(ValueError):self.feed.handle(dict(e='24hrTicker',s='OTHER',E=self.client.time,b='1',a='1'))

class RateTests(unittest.TestCase):
    def test_persistent_budget_retry_after_and_minute_rollover(self):
        with tempfile.TemporaryDirectory() as d:
            t=[1000];path=str(Path(d)/'transport.db');r=RateGate(path,lambda:t[0])
            r.acquire(450)
            with self.assertRaises(Deferred):r.acquire(1)
            r.acquire(150,priority=True)  # Recovery capacity remains after normal traffic is stopped.
            with self.assertRaises(Deferred):r.acquire(1,priority=True)
            r.observe({'Retry-After':'120'},429);r.db.close()
            r=RateGate(path,lambda:t[0])
            with self.assertRaises(Deferred) as ctx:r.acquire(1)
            self.assertEqual(ctx.exception.retry_at,121000)
            t[0]=122000;r.acquire(1);r.db.close()

    def test_read_only_transport_rejects_mutation_before_network(self):
        c=TestnetClient()
        try:
            with patch('urllib.request.urlopen') as network:
                with self.assertRaises(ValueError):c.request('POST','/api/v3/order',{})
                with self.assertRaises(ValueError):c.request('GET','/api/v3/account')
                network.assert_not_called()
        finally:c.rate.db.close()

    def test_proven_pretransport_deferral_can_retry_same_intent(self):
        with tempfile.TemporaryDirectory() as d:
            class Client:
                def submit(self,p):raise Deferred(5000)
            c=Client();j=Journal(Path(d)/'journal.db',c)
            try:
                with self.assertRaises(Deferred):j.submit('cycle','1',dict(symbol='BTCUSDT',side='BUY',type='MARKET',quoteOrderQty='10'))
                self.assertEqual(j.db.execute('SELECT status FROM intents').fetchone()[0],'DEFERRED')
                self.assertEqual(j.db.execute('SELECT COUNT(*) FROM intents').fetchone()[0],1)
            finally:j.db.close()

class ValuationTests(unittest.TestCase):
    def test_prior_second_only(self):
        c=FakeClient()
        try:
            f=dict(time=10001,commissionAsset='BNB',commission='.01')
            price,source=TradeValuator(c)(f,'BTC','USDT')
            self.assertEqual(price,{'BNB':'100'});self.assertLess(source['close_time'],f['time'])
        finally:c.rate.db.close()

class RuntimeTests(unittest.TestCase):
    def test_one_order_enabled_worker_per_account_across_directories(self):
        with tempfile.TemporaryDirectory() as d:
            a,b=FakeClient(),FakeClient()
            first=Runtime(Path(d)/'first',client=a,orders=True)
            second=Runtime(Path(d)/'second',client=b,orders=True)
            try:
                first.bootstrap();second.bootstrap()
                self.assertEqual(first.store.load().x['preflight']['account'],'verified')
                self.assertIn('owns this account',second.store.load().x['preflight']['reason'])
            finally:first.close();second.close();a.rate.db.close();b.rate.db.close()

    def test_single_worker_lock_and_release(self):
        with tempfile.TemporaryDirectory() as d:
            c=FakeClient();r=Runtime(d,client=c)
            try:
                with self.assertRaisesRegex(ValueError,'Another Testnet worker'):Runtime(d,client=c)
            finally:r.close()
            r=Runtime(d,client=c);r.close();c.rate.db.close()
    def test_connected_worker_preflight_buy_risk_sell_and_reset_detection(self):
        class Exchange(FakeClient):
            def __init__(self):super().__init__();self.records={};self.price=D(100);self.missing_order=False
            def quote(self,s):return dict(symbol=s,closeTime=self.time,bidPrice=str(self.price),askPrice=str(self.price),lastPrice=str(self.price))
            def submit(self,p):
                self.assertion=p['newClientOrderId']
                buy=p['side']=='BUY';q=floor(D(p['quoteOrderQty'])/self.price,'.002') if buy else D(p['quantity'])
                amount=q*self.price;fee=amount*D('.001');oid=len(self.records)+1
                order=dict(symbol='BTCUSDT',clientOrderId=p['newClientOrderId'],side=p['side'],orderId=oid,status='FILLED',executedQty=str(q),updateTime=self.time)
                f=dict(symbol='BTCUSDT',orderId=oid,id=oid,qty=str(q),price=str(self.price),quoteQty=str(amount),commission=str(fee),commissionAsset='USDT',isBuyer=buy,time=self.time)
                self.records[p['newClientOrderId']]=(order,[f])
                self.balances[0]['free']=str(D(self.balances[0]['free'])+(q if buy else -q))
                self.balances[1]['free']=str(D(self.balances[1]['free'])+(-amount if buy else amount)-fee)
                return order
            def query(self,s,cid):
                if self.missing_order:raise ExchangeRejected(400,-2013)
                return self.records[cid][0]
            def trades(self,s,oid):return next(fs for o,fs in self.records.values() if o['orderId']==oid)
            def cancel(self,s,cid):return self.query(s,cid)
        with tempfile.TemporaryDirectory() as d:
            c=Exchange();r=Runtime(d,orders=True,client=c,operator=dict(testnet_access_confirmed=True,api_restrictions_confirmed=True,hosting_region='fixture'))
            try:
                r.bootstrap();r.store.update(lambda e:(e.x['user_stream'].update(connected=True,ready=True,recovering=False),e.s.update(pending='entry')))
                c.time+=1;r.feed.handle(dict(e='24hrTicker',s='BTCUSDT',E=c.time,b='100',a='100'));r.tick()
                self.assertIsNotNone(r.store.load().s['cycle'])
                self.assertEqual(len(c.records),1)
                c.price=D(70);c.time+=1
                r.feed.handle(dict(e='24hrTicker',s='BTCUSDT',E=c.time,b='70',a='70'));r.tick()
                self.assertIsNone(r.store.load().s['cycle'])
                self.assertEqual(len(c.records),2)
                self.assertEqual(r.store.load().s['cycles'][0]['reason'],'loss')
                self.assertEqual(D(c.balances[0]['free']),D(3))  # Original inventory untouched.
                c.missing_order=True
                self.assertFalse(r.refresh())
                self.assertTrue(r.store.load().x['account_epoch']['halted'])
            finally:r.close();c.rate.db.close()

    def test_no_credentials_bootstrap_still_monitors_and_restarts(self):
        with tempfile.TemporaryDirectory() as d:
            c=FakeClient();c.key=c.secret=''
            try:
                r=Runtime(d,client=c);r.bootstrap()
                self.assertIn('credentials unavailable',r.store.load().x['preflight']['reason'])
                cursor=r.store.load().s['cursor'];r.close()
                r=Runtime(d,client=c);self.assertFalse(r.store.load().x['feed']['ready'])
                r.bootstrap();self.assertEqual(r.store.load().s['cursor'],cursor);r.close()
            finally:c.rate.db.close()

    def test_reset_recovery_preserves_old_epoch_and_requires_confirmation(self):
        with tempfile.TemporaryDirectory() as d:
            old=Path(d)/'old';new=Path(d)/'new';store=Store(old/'engine.sqlite',mode='testnet')
            store.db.close()
            with self.assertRaises(ValueError):new_epoch(old,new,Config())
            control(old,'halt',confirmed=True)
            new_epoch(old,new,Config(),confirmed=True)
            a=Store(old/'engine.sqlite',mode='testnet');b=Store(new/'engine.sqlite',mode='testnet')
            try:
                self.assertTrue(a.load().x['account_epoch']['halted'])
                self.assertNotEqual(a.load().x['session'],b.load().x['session'])
                self.assertEqual(b.load().x['supersedes']['session'],a.load().x['session'])
            finally:a.db.close();b.db.close()

if __name__=='__main__':unittest.main()
