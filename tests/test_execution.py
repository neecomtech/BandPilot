import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from bandpilot.engine import Config, D, HOUR, Engine
from bandpilot.execution import ExecutionEngine
from bandpilot.store import Store
from bandpilot.testnet import Journal, TestnetClient, UnknownOutcome
from bandpilot.dispatcher import Dispatcher
from bandpilot.simulation import SimulatedExchange
from bandpilot.fixture import generate
from bandpilot.__main__ import report

def fill(tid,qty,price='100',buy=True,fee='0',asset='USDT',t=HOUR):
    return dict(id=tid,qty=qty,price=price,isBuyer=buy,commission=fee,commissionAsset=asset,time=t)

def snapshot(status,qty):return dict(status=status,executedQty=qty,updateTime=HOUR+100)

class ExecutionTests(unittest.TestCase):
    def engine(self):
        e=ExecutionEngine(Config(slippage='0'),session='fixed')
        e.s['running']=True
        return e

    def entry(self,e):
        e.buy(HOUR,'100',0)
        return e.x['orders'][-1]['sequence']

    def test_intent_reserves_without_inventory_and_unknown_blocks(self):
        e=self.engine(); seq=self.entry(e)
        self.assertIsNone(e.s['cycle'])
        self.assertEqual(D(e.x['orders'][0]['reservation']),D(100))
        e.buy(HOUR+1,'100',0)
        self.assertEqual(len(e.x['orders']),1)
        self.assertLessEqual(D(e.x['orders'][0]['params']['quoteOrderQty'])*(1+D(e.c.fee)),D(100))

    def test_terminal_partial_first_anchors_vwap_and_duplicate_is_noop(self):
        e=self.engine();seq=self.entry(e)
        fs=[fill(1,'.4','100',fee='.04')]
        e.apply_snapshot(seq,snapshot('PARTIALLY_FILLED','.4'),fs,'BTC','USDT')
        self.assertFalse(e.s['cycle']['ladder_ready'])
        e.buy(HOUR+1,'97',1)
        self.assertEqual(len(e.x['orders']),1)
        fs.append(fill(2,'.2','90',fee='.018'))
        e.apply_snapshot(seq,snapshot('CANCELED','.6'),fs,'BTC','USDT')
        cy=e.s['cycle']
        self.assertEqual(D(cy['anchor']),D(58)/D('.6'))
        self.assertEqual(cy['buys'],1)
        self.assertEqual(D(cy['cost']),D('58.058'))
        e.buy(HOUR+2,'93',1)
        nextseq=e.x['orders'][-1]['sequence']
        e.apply_snapshot(nextseq,snapshot('FILLED','.5'),[fill(3,'.5','93')],'BTC','USDT')
        before=json.dumps(e.s,sort_keys=True)
        e.apply_snapshot(seq,snapshot('CANCELED','.6'),fs,'BTC','USDT')
        self.assertEqual(json.dumps(e.s,sort_keys=True),before)
        self.assertEqual(e.s['cycle']['levels'][0]['status'],'filled')

    def test_late_buy_fill_cancel_then_partial_sell_then_residual(self):
        e=self.engine();seq=self.entry(e)
        fs=[fill(1,'.4')]
        e.apply_snapshot(seq,snapshot('PARTIALLY_FILLED','.4'),fs,'BTC','USDT')
        e.sell(HOUR+10,'80','loss')
        self.assertTrue(e.x['orders'][0]['cancel'])
        self.assertEqual(len(e.x['orders']),1)
        fs.append(fill(2,'.2'))
        e.apply_snapshot(seq,snapshot('CANCELED','.6'),fs,'BTC','USDT')
        e.prepare_exit(HOUR+20,'80')
        sell=e.x['orders'][-1]
        self.assertEqual(D(sell['params']['quantity']),D('.6'))
        sf=[fill(3,'.3','80',buy=False)]
        e.apply_snapshot(sell['sequence'],snapshot('PARTIALLY_FILLED','.3'),sf,'BTC','USDT')
        self.assertEqual(D(e.s['cycle']['qty']),D('.3'))
        e.prepare_exit(HOUR+30,'80')
        self.assertEqual(len(e.x['orders']),2)
        e.apply_snapshot(sell['sequence'],snapshot('CANCELED','.3'),sf,'BTC','USDT')
        e.prepare_exit(HOUR+40,'80')
        final=e.x['orders'][-1]
        self.assertEqual(D(final['params']['quantity']),D('.3'))
        e.apply_snapshot(final['sequence'],snapshot('FILLED','.29999'),[fill(4,'.29999','80',buy=False)],'BTC','USDT')
        e.prepare_exit(HOUR+50,'80')
        self.assertIsNone(e.s['cycle'])
        self.assertEqual(D(e.s['residuals'][0]['qty']),D('.00001'))
        self.assertEqual(len(e.s['cycles']),1)
        self.assertIsNone(e.s['armed'])

    def test_fee_valuation_atomic_and_fills_cannot_change(self):
        e=self.engine();seq=self.entry(e)
        fs=[fill(1,'.2'),fill(2,'.2',fee='.01',asset='BNB')]
        before=json.dumps(e.s,sort_keys=True)
        with self.assertRaises(ValueError):e.apply_snapshot(seq,snapshot('FILLED','.4'),fs,'BTC','USDT')
        self.assertEqual(json.dumps(e.s,sort_keys=True),before)
        e.apply_snapshot(seq,snapshot('FILLED','.4'),fs,'BTC','USDT',{'2':{'BNB':'200'}})
        self.assertEqual(D(e.s['cycle']['cost']),D(42))
        fs[0]['price']='101'
        with self.assertRaises(ValueError):e.apply_snapshot(seq,snapshot('FILLED','.4'),fs,'BTC','USDT')

    def test_pause_cancels_buys_and_risk_exit_stays_enabled(self):
        e=self.engine();seq=self.entry(e)
        e.apply_snapshot(seq,snapshot('FILLED','.5'),[fill(1,'.5')],'BTC','USDT')
        e.buy(HOUR+1,'97',1);e.pause(HOUR+2)
        self.assertTrue(e.x['orders'][-1]['cancel'])
        e.s['cursor']=0;e.x.update(market_ready=True,candle_ready=True)
        e.on_quote(HOUR+3,'70','71',HOUR+3)
        self.assertEqual(e.x['exit']['reason'],'loss')
        self.assertEqual(len(e.x['orders']),2)

    def test_manual_exit_confirmation_and_bounded_sell_retries(self):
        e=self.engine();seq=self.entry(e)
        e.apply_snapshot(seq,snapshot('FILLED','.5'),[fill(1,'.5')],'BTC','USDT')
        with self.assertRaises(ValueError):e.manual_exit(HOUR,'100')
        e.manual_exit(HOUR,'100',confirmed=True)
        for i in range(5):
            sell=e.outstanding()[0]
            e.apply_snapshot(sell['sequence'],snapshot('CANCELED','0'),[],'BTC','USDT')
            e.prepare_exit(HOUR+i+1,'100')
        self.assertEqual(D(e.s['cycle']['qty']),D('.5'))
        self.assertIn('retry limit',e.x['blocker'])
        self.assertEqual(len([o for o in e.x['orders'] if o['side']=='SELL']),5)

    def test_six_allocations_partial_level_never_rebuys(self):
        e=self.engine();seq=self.entry(e)
        e.apply_snapshot(seq,snapshot('FILLED','.9'),[fill(1,'.9',fee='.09')],'BTC','USDT')
        for i in range(1,6):
            price=e.s['cycle']['levels'][i-1]['price']
            e.buy(HOUR+i,price,i)
            o=e.outstanding()[0]
            e.apply_snapshot(o['sequence'],snapshot('CANCELED','.5'),[fill(i+1,'.5',price,fee='.05')],'BTC','USDT')
            e.buy(HOUR+i+10,price,i)
            self.assertEqual(len(e.x['orders']),i+1)
        self.assertEqual(e.s['cycle']['buys'],6)
        self.assertLessEqual(D(e.s['cycle']['spent']),D(e.c.budget))

    def test_candle_signals_equal_paper_replay_without_execution(self):
        paper=Engine();async_engine=self.engine()
        for b in generate():
            # Disable decisions in both, comparing shared indicator and alignment state.
            paper.s['running']=async_engine.s['running']=False
            paper.step(b)
            async_engine.on_candle(b,b['time']+HOUR)
        for key in ('cursor','hours','fours','group','series','armed','pending'):
            self.assertEqual(paper.s[key],async_engine.s[key])

    def test_existing_paper_reports_unchanged(self):
        runs=json.loads((Path(__file__).resolve().parents[1]/'data/backtest.json').read_text())['runs']
        bars=list(generate())
        for previous in runs:
            period=bars[:640] if previous['period']=='development' else bars[640:]
            actual=report(period,Config(**previous['settings']))
            for key in ('completed_cycles','fees','net_return','max_mark_to_market_drawdown',
                        'all_six_buys','committed_hours','cycle_hours','ending_equity','buy_hold_return','open_position'):
                self.assertEqual(actual[key],previous[key],(previous['period'],key,previous['settings']))

    def test_closed_boundaries_gap_staleness_and_no_replayed_entry(self):
        e=self.engine();b=dict(time=0,open='100',high='101',low='99',close='100')
        with self.assertRaises(ValueError):e.on_candle(b,HOUR-1)
        e.on_candle(b,HOUR)
        e.s['pending']='entry'
        self.assertFalse(e.on_quote(HOUR,'100','100',HOUR+6000))
        self.assertFalse(e.x['market_ready'])
        self.assertEqual(len(e.x['orders']),0)
        self.assertTrue(e.on_quote(HOUR+6001,'100','100',HOUR+6001))
        self.assertTrue(e.x['market_ready'])
        with self.assertRaises(ValueError):e.on_candle(dict(b,time=2*HOUR),3*HOUR)
        e.on_candle(dict(b,time=HOUR),10*HOUR)
        self.assertIsNone(e.s['pending'])
        with self.assertRaises(ValueError):e.step(b)

class DispatcherTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();root=Path(self.temp.name)
        self.store=Store(root/'engine.db',mode='testnet-simulation')
        self.exchange=SimulatedExchange(root/'exchange.db')
        self.journal=Journal(root/'journal.db',self.exchange,mode='testnet-simulation')
        self.dispatcher=Dispatcher(self.store,self.journal,'BTC','USDT')
        self.exchange.mark(HOUR,'100')
        def seed(e):
            e.s.update(running=True,cursor=0,pending='entry')
            e.x.update(market_ready=True,candle_ready=True)
            e.on_quote(HOUR,'100','100',HOUR)
        self.store.update(seed)

    def tearDown(self):
        self.store.db.close();self.journal.db.close();self.exchange.db.close();self.temp.cleanup()

    def test_timeout_after_acceptance_reconciles_without_resubmission(self):
        submit=self.exchange.submit
        def timeout(p):submit(p);raise TimeoutError('accepted but response lost')
        with patch.object(self.exchange,'submit',side_effect=timeout):
            self.assertFalse(self.dispatcher.pump(now=HOUR))
        self.assertIsNone(self.store.load().s['cycle'])
        self.assertEqual(self.store.load().outstanding()[0]['status'],'UNKNOWN')
        self.assertTrue(self.dispatcher.pump(now=HOUR+1))
        self.assertIsNotNone(self.store.load().s['cycle'])
        self.assertEqual(self.exchange.db.execute('SELECT COUNT(*) FROM exchange_orders').fetchone()[0],1)

    def test_crash_after_journal_commit_before_engine_commit(self):
        with patch.object(ExecutionEngine,'apply_snapshot',side_effect=RuntimeError('process crash')):
            with self.assertRaises(RuntimeError):self.dispatcher.pump(now=HOUR)
        self.assertIsNone(self.store.load().s['cycle'])
        self.assertEqual(self.store.load().outstanding()[0]['status'],'READY')
        root=Path(self.temp.name)
        self.store.db.close();self.journal.db.close()
        self.store=Store(root/'engine.db',mode='testnet-simulation')
        self.journal=Journal(root/'journal.db',self.exchange,mode='testnet-simulation')
        self.dispatcher=Dispatcher(self.store,self.journal,'BTC','USDT')
        self.assertTrue(self.dispatcher.pump(now=HOUR+1))
        self.assertEqual(self.exchange.db.execute('SELECT COUNT(*) FROM exchange_orders').fetchone()[0],1)
        self.assertEqual(len(self.store.load().s['trades']),1)

    def test_cancel_unsent_intent_never_contacts_exchange(self):
        self.store.update(lambda e:e.pause(HOUR+1))
        self.dispatcher.pump(now=HOUR+1)
        self.assertEqual(self.exchange.db.execute('SELECT COUNT(*) FROM exchange_orders').fetchone()[0],0)
        self.assertEqual(self.store.load().x['orders'][0]['status'],'CANCELED')

    def test_connected_partial_buy_late_cancel_fill_then_loss_sell(self):
        original_submit=self.exchange.submit
        def partial_buy(p):
            order=original_submit(p)
            data=json.loads(self.exchange.db.execute('SELECT payload FROM exchange_orders WHERE cid=?',(p['newClientOrderId'],)).fetchone()[0])
            data['order'].update(status='PARTIALLY_FILLED',executedQty='.4')
            data['fills']=[dict(fill(1,'.4',fee='.04'),orderId=order['orderId'],symbol='BTCUSDT')]
            self.exchange.db.execute('UPDATE exchange_orders SET payload=? WHERE cid=?',(json.dumps(data),p['newClientOrderId']))
            return data['order']
        with patch.object(self.exchange,'submit',side_effect=partial_buy):
            self.assertTrue(self.dispatcher.pump(now=HOUR))
        self.assertEqual(D(self.store.load().s['cycle']['qty']),D('.4'))
        self.store.update(lambda e:e.on_quote(HOUR+1,'80','80',HOUR+1))
        self.assertTrue(self.store.load().outstanding()[0]['cancel'])
        def late_fill(symbol,cid):
            data=json.loads(self.exchange.db.execute('SELECT payload FROM exchange_orders WHERE cid=?',(cid,)).fetchone()[0])
            data['order'].update(status='CANCELED',executedQty='.6')
            data['fills'].append(dict(fill(100,'.2',fee='.02',t=HOUR+2),orderId=data['order']['orderId'],symbol='BTCUSDT'))
            self.exchange.db.execute('UPDATE exchange_orders SET payload=? WHERE cid=?',(json.dumps(data),cid))
            return data['order']
        with patch.object(self.exchange,'cancel',side_effect=late_fill):
            self.assertTrue(self.dispatcher.pump(now=HOUR+2))
        self.assertEqual(D(self.store.load().s['cycle']['qty']),D('.6'))
        self.store.update(lambda e:e.on_quote(HOUR+3,'80','80',HOUR+3))
        self.assertEqual(D(self.store.load().outstanding()[0]['params']['quantity']),D('.6'))
        self.exchange.mark(HOUR+3,'80')
        self.assertTrue(self.dispatcher.pump(now=HOUR+3))
        final=self.store.load()
        self.assertIsNone(final.s['cycle'])
        self.assertEqual(final.s['cycles'][0]['reason'],'loss')
        self.assertLess(D(final.s['realized']),D(0))
        self.assertEqual(len(final.s['trades']),3)

    def test_stale_unsent_intent_blocked_until_fresh_quote(self):
        self.assertFalse(self.dispatcher.pump(now=HOUR+6000))
        self.assertEqual(self.exchange.db.execute('SELECT COUNT(*) FROM exchange_orders').fetchone()[0],0)
        self.store.update(lambda e:e.on_quote(HOUR+6001,'100','100',HOUR+6001))
        self.assertTrue(self.dispatcher.pump(now=HOUR+6001))

    def test_paper_testnet_live_and_journal_isolation(self):
        root=Path(self.temp.name)
        for mode in ('paper','testnet','live'):
            with self.assertRaises(ValueError):Store(root/'engine.db',mode=mode)
        with self.assertRaises(ValueError):Journal(root/'journal.db',self.exchange,mode='testnet')
        with self.assertRaises(ValueError):ExecutionEngine(mode='live')
        client=TestnetClient('placeholder','placeholder');client.base='https://api.binance.com'
        with self.assertRaises(ValueError):client.request('POST','/api/v3/order')
        with self.assertRaises(ValueError):Journal(root/'bad.db',client,mode='testnet-simulation')
        with self.assertRaises(ValueError):Store(root/'journal.db',mode='testnet-simulation')

    def test_overlapping_dispatchers_submit_only_once(self):
        root=Path(self.temp.name)
        def pump():
            store=Store(root/'engine.db',mode='testnet-simulation')
            exchange=SimulatedExchange(root/'exchange.db');exchange.mark(HOUR,'100')
            journal=Journal(root/'journal.db',exchange,mode='testnet-simulation')
            try:return Dispatcher(store,journal,'BTC','USDT').pump(now=HOUR)
            finally:store.db.close();journal.db.close();exchange.db.close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:pump(),range(2)))
        self.assertEqual(sorted(results),[False,True])
        self.assertEqual(self.exchange.db.execute('SELECT COUNT(*) FROM exchange_orders').fetchone()[0],1)

    def test_actual_testnet_requires_preflight_before_network(self):
        root=Path(self.temp.name)
        store=Store(root/'actual-engine.db',mode='testnet')
        journal=Journal(root/'actual-journal.db',self.exchange,mode='testnet')
        try:
            store.update(lambda e:(e.s.update(running=True,cursor=0),e.x.update(market_ready=True,quote=dict(time=HOUR,bid='100',ask='100')),e.buy(HOUR,'100',0)))
            d=Dispatcher(store,journal,'BTC','USDT')
            self.assertFalse(d.pump(now=HOUR))
            self.assertIn('gated',store.load().x['blocker'])
            self.assertEqual(self.exchange.db.execute('SELECT COUNT(*) FROM exchange_orders').fetchone()[0],0)
        finally:store.db.close();journal.db.close()

if __name__=='__main__':unittest.main()
