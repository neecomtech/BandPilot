import json
import os
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch
from bandpilot.engine import Config, D
from bandpilot.paper_market import PaperRuntime, PublicMarket
from bandpilot.paper_acceptance import FixtureMarket, run_acceptance
from bandpilot.store import Store
from bandpilot.server import make_server
from bandpilot.testnet import TestnetClient, Journal


class PaperMarketTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.market=FixtureMarket();self.runtime=None
    def tearDown(self):
        if self.runtime:self.runtime.close()
        self.tmp.cleanup()
    def start(self,cash='600'):
        self.runtime=PaperRuntime(self.root/'session',Config(),cash,self.market)
        return self.runtime
    def entry(self,r):
        r.store.update(lambda e:e.s.update(pending='entry'))
        r.handle(self.market.quote())

    def test_offline_acceptance_ignores_environment_credentials(self):
        with patch.dict(os.environ,{'BANDPILOT_TESTNET_KEY':'unused','BANDPILOT_TESTNET_SECRET':'unused'}), \
             patch('urllib.request.urlopen',side_effect=AssertionError('Network forbidden')), \
             patch.object(TestnetClient,'request',side_effect=AssertionError('Testnet forbidden')):
            report=run_acceptance(self.root/'acceptance')
        self.assertEqual(report['status'],'passed',report)
        self.assertEqual(len(report['checks']),13)
        self.assertEqual(report['external_requests'],0)

    def test_crash_after_local_fill_recovers_once(self):
        r=self.start()
        r.store.update(lambda e:e.s.update(pending='entry'))
        r.feed.handle(self.market.quote())
        with patch.object(r.dispatcher,'apply',side_effect=RuntimeError('crash after account commit')):
            with self.assertRaises(RuntimeError):r.dispatcher.pump(now=self.market.now())
        cash=r.account.balances()['cash']
        self.assertLess(D(cash),D(600))
        self.assertIsNone(r.store.load().s['cycle'])
        r.close();self.runtime=None
        r=self.start()
        self.assertEqual(r.account.balances()['cash'],cash)
        self.assertTrue(r.store.load().s['cycle'])
        self.assertTrue(r.audit())
        self.assertEqual(r.account.db.execute('SELECT COUNT(*) FROM paper_orders').fetchone()[0],1)

    def test_loss_exit_uses_simulated_inventory_and_fee_cash(self):
        r=self.start();self.entry(r)
        self.assertTrue(r.store.load().s['cycle'])
        r.handle(self.market.quote('70'))
        self.assertIsNone(r.store.load().s['cycle'])
        self.assertEqual(r.store.load().s['cycles'][-1]['reason'],'loss')
        self.assertLess(D(r.account.balances()['cash']),D(600))
        self.assertTrue(r.audit())

    def test_insufficient_cash_blocks_without_mutation(self):
        r=self.start('10');self.entry(r)
        self.assertIsNone(r.store.load().s['cycle'])
        self.assertEqual(r.account.balances()['cash'],'10')
        self.assertIn('Insufficient simulated cash',r.store.load().x['blocker'])

    def test_mode_isolation_and_live_rejection(self):
        r=self.start()
        with self.assertRaises(ValueError):PaperRuntime(self.root/'bad-market',market=TestnetClient())
        for mode in ('paper','testnet','testnet-simulation','live'):
            with self.assertRaises(ValueError):Store(self.root/'session'/'engine.sqlite',mode=mode)
        with self.assertRaises(ValueError):Journal(self.root/'wrong.sqlite',TestnetClient('key','secret'),mode='paper-market')
        with self.assertRaises(ValueError):Journal(self.root/'session'/'journal.sqlite',r.account,mode='testnet')

    def test_public_transport_has_no_private_routes_or_mutations(self):
        client=PublicMarket()
        try:
            with patch('urllib.request.urlopen',side_effect=AssertionError('Must not reach network')):
                for route in ('order','account','myTrades','https://api.binance.com/api/v3/order'):
                    with self.assertRaises(ValueError):client.request(route)
                client.origin='https://api.binance.com'
                with self.assertRaises(ValueError):client.request('time')
            self.assertFalse(hasattr(client,'submit'));self.assertFalse(hasattr(client,'key'))
        finally:client.rate.db.close()

    def test_dashboard_local_controls_and_simulated_balance_projection(self):
        r=self.start();self.entry(r)
        server=make_server(port=0,testnet_directory=self.root/'session',session_mode='paper-market')
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        url=f'http://127.0.0.1:{server.server_port}'
        try:
            with urllib.request.urlopen(url+'/api/state') as response:state=json.load(response)
            self.assertTrue(state['paper_market']);self.assertFalse(state['live_enabled'])
            self.assertFalse(state['testnet'])
            self.assertTrue(state['paper_account']['reconciled'])
            headers={'Content-Type':'application/json','X-BandPilot-CSRF':state['csrf']}
            request=urllib.request.Request(url+'/api/action',json.dumps(dict(action='exit',confirmed=True)).encode(),headers)
            with urllib.request.urlopen(request) as response:self.assertTrue(json.load(response)['ok'])
            r.tick()
            self.assertIsNone(r.store.load().s['cycle'])
            self.assertTrue(r.store.load().s['paused'])
            self.assertTrue(r.audit())
        finally:server.shutdown();server.server_close();thread.join()

    def test_balance_tampering_blocks_buys_and_is_not_overwritten(self):
        r=self.start();r.account.state['cash']='500';r.account.save()
        self.assertFalse(r.audit())
        self.entry(r)
        self.assertIsNone(r.store.load().s['cycle'])
        self.assertEqual(r.account.balances()['cash'],'500')
