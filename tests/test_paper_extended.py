import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from bandpilot.engine import Config,D
from bandpilot.paper_market import PaperRuntime
from bandpilot.paper_fills import FillModel
from bandpilot.paper_acceptance import FixtureMarket
from bandpilot.paper_extended import run_extended


class ExtendedPaperTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.market=FixtureMarket();self.r=None
        self.model=FillModel(latency_ms=1000,fraction='.4',interval_ms=1000,timeout_ms=10000)
    def tearDown(self):
        if self.r:self.r.close()
        self.tmp.cleanup()
    def start(self,model=None):
        self.r=PaperRuntime(self.root/'session',Config(),market=self.market,fill_model=model)
        return self.r
    def quote(self,ms=1000,price='100'):
        self.market.time+=ms;self.r.handle(self.market.quote(price))
    def entry(self):
        self.start(self.model);self.r.store.update(lambda e:e.s.update(pending='entry'));self.quote(0)

    def test_pending_partial_crash_recovery_and_model_immutability(self):
        self.entry()
        self.assertIsNone(self.r.store.load().s['cycle'])
        self.market.time+=1000;self.r.feed.handle(self.market.quote('100'))
        with patch.object(self.r.dispatcher,'apply',side_effect=RuntimeError('Crash after partial commit')):
            with self.assertRaises(RuntimeError):self.r.tick()
        state=self.r.account.balances()
        self.r.close();self.r=None;self.start()
        self.assertEqual(self.r.account.balances(),state)
        self.assertEqual(len(self.r.store.load().s['trades']),1)
        self.assertTrue(self.r.audit())
        self.market.status='BREAK';self.r.close();self.r=None;self.start()
        self.assertFalse(self.r.store.load().x['symbol_rules']['ready'])
        self.assertEqual(self.r.account.balances(),state)
        self.assertTrue(self.r.audit())
        self.r.close();self.r=None
        with self.assertRaises(ValueError):self.start(FillModel())

    def test_cancel_race_applies_due_slice_before_cancel_and_vwap(self):
        self.entry();self.quote()
        self.r.store.update(lambda e:e.pause(self.market.now()))
        self.quote(price='99')
        e=self.r.store.load();order=e.x['orders'][0]
        self.assertEqual(order['status'],'CANCELED')
        self.assertEqual(len(order['applied']),2)
        fills=[json.loads(raw) for raw in order['fill_records'].values()]
        expected=sum(D(f['qty'])*D(f['price']) for f in fills)/sum(D(f['qty']) for f in fills)
        self.assertEqual(D(e.s['cycle']['anchor']),expected)
        self.assertTrue(self.r.audit())

    def test_query_outage_does_not_mislabel_unreconciled_partial_as_balance_tampering(self):
        self.entry()
        with patch.object(self.r.account,'query',side_effect=ConnectionError('Query interrupted')):
            self.quote()
        self.assertFalse(self.r.store.load().s['paused'])
        self.assertIn('Order recovery:',self.r.store.load().x['blocker'])
        self.r.tick()
        self.assertTrue(self.r.audit())
        self.assertIsNone(self.r.store.load().x['blocker'])

    def test_stale_quotes_and_polling_do_not_fill_and_timeout_keeps_partial(self):
        self.entry();self.quote();before=self.r.account.balances()
        self.market.time+=6000;self.r.tick();self.r.tick()
        self.assertEqual(self.r.account.balances(),before)
        self.market.time+=4000;self.r.tick()
        self.assertEqual(self.r.store.load().x['orders'][0]['status'],'EXPIRED')
        self.assertEqual(self.r.account.balances(),before)
        self.assertTrue(self.r.store.load().s['cycle']['anchor'])

    def test_partial_sell_expiry_keeps_exit_latched_and_retries_remaining_inventory(self):
        self.entry()
        for _ in range(3):self.quote()
        self.r.store.update(lambda e:e.manual_exit(self.market.now(),'100',True));self.quote()
        self.quote();partial=self.r.store.load().s['cycle']['qty']
        self.market.time+=10000;self.r.tick()
        e=self.r.store.load()
        self.assertEqual(e.x['orders'][-1]['status'],'EXPIRED')
        self.assertEqual(e.s['cycle']['qty'],partial);self.assertTrue(e.x['exit'])
        self.quote()
        for _ in range(3):self.quote()
        self.assertIsNone(self.r.store.load().s['cycle']);self.assertTrue(self.r.audit())

    def test_refreshed_maximum_notional_blocks_unsent_order(self):
        self.start();original=self.market.exchange_info
        def restricted(symbol):
            info=original(symbol)
            info['symbols'][0]['filters'].append(dict(filterType='NOTIONAL',minNotional='5',maxNotional='25',
                applyMinToMarket=True,applyMaxToMarket=True,avgPriceMins=0))
            return info
        self.market.exchange_info=restricted
        self.r.store.update(lambda e:e.s.update(pending='entry'));self.quote(0)
        self.assertTrue(self.r.store.load().x['orders'][-1]['cancel'])
        self.assertEqual(self.r.account.balances()['cash'],'600')

    def test_accepted_order_uses_original_increment_after_refresh(self):
        self.entry();params=dict(self.r.store.load().x['orders'][0]['params'])
        self.market.step='.1';self.r.refresh_rules(force=True)
        for _ in range(3):self.quote()
        e=self.r.store.load()
        self.assertEqual(e.x['orders'][0]['status'],'FILLED')
        self.assertEqual(e.x['orders'][0]['params'],params)
        self.assertNotEqual(D(e.s['cycle']['qty'])%D('.1'),0)
        self.assertTrue(self.r.audit())

    def test_rule_minimum_increase_retains_loadable_history_and_fixed_ladder(self):
        self.start();self.r.store.update(lambda e:e.s.update(pending='entry'));self.quote(0)
        levels=[l['price'] for l in self.r.store.load().s['cycle']['levels']]
        self.market.minimum='200';self.market.tick='1'
        self.assertTrue(self.r.refresh_rules(force=True))
        e=self.r.store.load()
        self.assertEqual([l['price'] for l in e.s['cycle']['levels']],levels)
        self.assertTrue(all(l['status']=='unusable' for l in e.s['cycle']['levels']))
        self.r.close();self.r=None;self.start()
        self.assertTrue(self.r.audit())
        self.market.minimum='5';self.market.tick='.01';self.r.refresh_rules(force=True)
        self.assertTrue(all(l['status']=='waiting' for l in self.r.store.load().s['cycle']['levels']))

    def test_halted_symbol_blocks_new_orders_and_recovery_retains_identity(self):
        self.start();self.r.store.update(lambda e:e.s.update(pending='entry'))
        self.market.status='BREAK';self.quote(0)
        e=self.r.store.load();params=dict(e.x['orders'][0]['params'])
        self.assertEqual(e.x['orders'][0]['status'],'READY')
        self.assertEqual(self.r.account.balances()['cash'],'600')
        self.assertFalse(e.x['symbol_rules']['ready'])
        self.market.status='TRADING';self.r.refresh_rules(force=True);self.quote()
        self.assertEqual(self.r.store.load().x['orders'][0]['params'],params)
        self.assertTrue(self.r.audit())

    def test_invalid_models_and_acceptance_bounds_rejected(self):
        for model in (FillModel(fraction='0'),FillModel(fraction='NaN'),FillModel(latency_ms=10000,timeout_ms=10000),FillModel(interval_ms=0)):
            with self.assertRaises(ValueError):model.validate()
        with self.assertRaises(ValueError):run_extended(self.root/'bad',239)
        self.assertFalse((self.root/'bad').exists())

    def test_extended_bound_preserves_report_and_session(self):
        report=run_extended(self.root/'bounded',240,max_seconds=.00001)
        self.assertEqual(report['status'],'bounded')
        self.assertTrue(report['recovery_required'])
        self.assertEqual(json.loads((self.root/'bounded'/'report.json').read_text())['status'],'bounded')
        self.assertTrue((self.root/'bounded'/'session'/'account.sqlite').is_file())

    def test_extended_offline_acceptance(self):
        with patch.dict(os.environ,{'BANDPILOT_TESTNET_KEY':'unused','BANDPILOT_TESTNET_SECRET':'unused'}), \
            patch('urllib.request.urlopen',side_effect=AssertionError('External network forbidden')):
            result=run_extended(self.root/'acceptance',240)
        self.assertEqual(result['status'],'passed',result.get('error'))
        self.assertFalse(result['live_enabled']);self.assertEqual(result['external_requests'],0)
        self.assertGreaterEqual(result['strategy_cycles'],2)
        self.assertTrue(all(c['passed'] for c in result['checks']))
        with self.assertRaises(ValueError):run_extended(self.root/'acceptance',240)
