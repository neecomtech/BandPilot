import json
import os
from pathlib import Path
import socket
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
from bandpilot.acceptance import Budget,Limits,LimitReached,child,run_acceptance,end_state,BudgetSocket
from bandpilot.engine import D
from bandpilot.runtime import Runtime
from bandpilot.store import Store
from bandpilot.testnet import TestnetClient

class AcceptanceTests(unittest.TestCase):
    def test_default_end_to_end_is_isolated_even_with_real_environment_keys(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);original=socket.create_connection
            def loopback_only(address,*args,**kwargs):
                self.assertIn(address[0],('127.0.0.1','localhost'))
                return original(address,*args,**kwargs)
            with (patch.dict(os.environ,{'BANDPILOT_TESTNET_KEY':'POISON-KEY','BANDPILOT_TESTNET_SECRET':'POISON-SECRET'}),
                 patch.object(TestnetClient,'request',side_effect=AssertionError('No exchange transport in simulation')),
                 patch('socket.create_connection',side_effect=loopback_only)):
                code=child(root,'simulation',Limits(),None,False)
            self.assertEqual(code,0)
            report=json.loads((root/'child-result.json').read_text())
            self.assertEqual(report['status'],'passed');self.assertFalse(report['credentials_used']);self.assertFalse(report['external_network_used'])
            self.assertEqual(report['financials']['completed_cycles'],1)
            self.assertEqual(report['financials']['buy_fills'],2);self.assertEqual(report['financials']['sell_fills'],2)
            self.assertEqual(report['financials']['fees'],'0.118306')
            self.assertEqual(report['financials']['realized_net_pnl'],'-1.312206')
            self.assertEqual(report['usage']['orders'],3);self.assertEqual(report['usage']['cancels'],1)
            self.assertFalse(report['end_state']['recovery_required']);self.assertEqual(report['end_state']['position'],None)
            self.assertNotIn('POISON',json.dumps(report))
            with self.assertRaises(ValueError):Store(root/'session'/'engine.sqlite',mode='testnet')

    def test_step_bound_reports_retained_exposure_without_cleanup_mutations(self):
        with tempfile.TemporaryDirectory() as d:
            code=child(Path(d),'simulation',Limits(steps=8),None,False)
            report=json.loads((Path(d)/'child-result.json').read_text())
            self.assertNotEqual(code,0);self.assertEqual(report['status'],'bounded')
            self.assertEqual(report['usage']['steps'],8);self.assertEqual(report['usage']['orders'],1)
            self.assertTrue(report['end_state']['recovery_required'])
            self.assertGreater(D(report['end_state']['position']['qty']),0)

    def test_request_and_order_caps_cannot_be_exceeded(self):
        for limits,field,cap in [(Limits(requests=10),'requests',10),(Limits(orders=1),'orders',1),(Limits(orders=0),'orders',0)]:
            with self.subTest(field=field,cap=cap),tempfile.TemporaryDirectory() as d:
                child(Path(d),'simulation',limits,None,False)
                report=json.loads((Path(d)/'child-result.json').read_text())
                self.assertEqual(report['status'],'bounded');self.assertLessEqual(report['usage'][field],cap)
                self.assertLessEqual(D(report['usage']['reserved_quote']),D(limits.quote))

    def test_budget_quote_reserves_include_fees_and_unknown_reservations_survive(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'budget.db';budget=Budget(path,Limits(quote='100'))
            p=dict(newClientOrderId='id1',side='BUY',quoteOrderQty='99')
            budget.mutation(p,'.01');budget.mutation(p,'.01')
            self.assertEqual(budget.state()['orders'],1);self.assertEqual(D(budget.state()['reserved_quote']),D('99.99'))
            budget.db.close();budget=Budget(path,Limits(quote='100'))
            with self.assertRaises(LimitReached):budget.mutation(dict(p,newClientOrderId='id2'),'.01')
            self.assertEqual(budget.state()['orders'],1);self.assertEqual(budget.state()['stopped'],'quote')
            budget.db.close()

    def test_hard_wall_bound_always_writes_report_and_rejects_directory_reuse(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'run';started=time.monotonic()
            report,out=run_acceptance(root,limits=Limits(seconds=.05))
            self.assertEqual(report['status'],'timed_out');self.assertLess(time.monotonic()-started,4)
            self.assertTrue((out/'REPORT.md').is_file());self.assertTrue((out/'report.json').is_file())
            with self.assertRaises(ValueError):run_acceptance(root)

    def test_fresh_supervised_default_writes_operator_report(self):
        with tempfile.TemporaryDirectory() as d:
            report,root=run_acceptance(Path(d)/'run')
            self.assertEqual(report['status'],'passed')
            text=(root/'REPORT.md').read_text(encoding='utf-8')
            self.assertIn('not exchange observations',text);self.assertIn('-1.312206',text)
            self.assertFalse(report['live_enabled'])

    def test_explicit_testnet_mode_without_credentials_is_blocked_before_network(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{'BANDPILOT_TESTNET_KEY':'','BANDPILOT_TESTNET_SECRET':''}):
            config=Path(d)/'config.json'
            config.write_text(json.dumps(dict(strategy=dict(pair='BTCUSDT',budget='600',loss='.12'),operator={})))
            root=Path(d)/'run';root.mkdir()
            with patch.object(TestnetClient,'request',side_effect=AssertionError('Credentials gate must precede network')):
                code=child(root,'testnet',Limits(),str(config),True)
            report=json.loads((root/'child-result.json').read_text())
            self.assertNotEqual(code,0);self.assertEqual(report['status'],'blocked')
            self.assertEqual(report['usage']['requests'],0);self.assertEqual(report['usage']['orders'],0)
            self.assertFalse(report['external_network_used'])

    def test_live_and_implicit_mutation_modes_are_rejected(self):
        with self.assertRaises(ValueError):run_acceptance(mode='live')
        with self.assertRaises(ValueError):run_acceptance(orders=True)
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):Runtime(d,mode='testnet-simulation',client=TestnetClient())

    def test_start_failure_and_operator_interruption_still_produce_reports(self):
        with tempfile.TemporaryDirectory() as d:
            with patch('subprocess.Popen',side_effect=OSError('Fixture start failure')):
                report,root=run_acceptance(Path(d)/'start-failure')
            self.assertEqual(report['status'],'failed');self.assertTrue((root/'REPORT.md').exists())
            with patch('subprocess.Popen') as spawn:
                process=spawn.return_value;process.wait.side_effect=[KeyboardInterrupt(),0]
                report,root=run_acceptance(Path(d)/'interrupted')
                process.terminate.assert_called_once()
            self.assertEqual(report['status'],'interrupted');self.assertTrue((root/'report.json').exists())

    def test_invalid_limits_and_config_quote_cap_fail_before_any_order(self):
        for limits in (Limits(seconds=0),Limits(seconds=float('nan')),Limits(orders=13),Limits(quote='NaN')):
            with self.assertRaises(ValueError):limits.validate()
        with tempfile.TemporaryDirectory() as d:
            child(Path(d),'simulation',Limits(quote='50'),None,False)
            report=json.loads((Path(d)/'child-result.json').read_text())
            self.assertEqual(report['status'],'failed');self.assertEqual(report['usage']['orders'],0)
            self.assertEqual(report['usage']['requests'],0)

    def test_partial_database_snapshot_is_reported_as_unknown_not_clean(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'session';path.mkdir();db=sqlite3.connect(path/'engine.sqlite');db.close()
            state=end_state(Path(d),'simulation')
            self.assertTrue(state['recovery_required']);self.assertTrue(state['snapshot_unavailable'])

    def test_injected_real_socket_timeout_is_not_a_disconnect(self):
        class NativeTimeout(Exception):pass
        class NativeSocket:
            def recv(self):raise NativeTimeout()
        adapter=BudgetSocket(NativeSocket(),None,NativeTimeout)
        with self.assertRaises(TimeoutError):adapter.recv()

if __name__=='__main__':unittest.main()
