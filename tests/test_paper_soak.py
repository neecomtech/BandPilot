import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from bandpilot.paper_soak import SoakLimits,run_soak,snapshot
from bandpilot.process_limits import ProcessLimits


class PaperSoakTests(unittest.TestCase):
    def setUp(self):self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
    def tearDown(self):self.tmp.cleanup()

    def test_hard_deadline_stops_a_noncooperative_worker(self):
        original=subprocess.Popen;spawned=[]
        def blocked(*args,**kwargs):
            process=original([sys.executable,'-c','import time; time.sleep(60)'],**kwargs)
            spawned.append(process);return process
        started=time.monotonic()
        with patch('bandpilot.paper_soak.subprocess.Popen',side_effect=blocked):
            report=run_soak(self.root/'deadline',SoakLimits(seconds=.25))
        self.assertEqual(report['status'],'timed_out')
        self.assertTrue(report['worker_stopped']);self.assertIsNotNone(spawned[0].poll())
        self.assertLess(time.monotonic()-started,4)
        self.assertTrue((self.root/'deadline'/'REPORT.md').is_file())

    def test_event_cap_preserves_partial_inventory_and_pending_order(self):
        report=run_soak(self.root/'events',SoakLimits(hours=240,events=2))
        self.assertEqual(report['status'],'resource_limited',report)
        self.assertEqual(report['usage']['events'],2)
        self.assertEqual(report['usage']['orders'],1)
        self.assertTrue(report['end_state']['position'])
        self.assertEqual(report['end_state']['outstanding'][0]['status'],'PARTIALLY_FILLED')
        self.assertTrue(report['end_state']['account_reconciled'])
        self.assertTrue(report['end_state']['recovery_required'])
        first=snapshot(self.root/'events');time.sleep(.05);second=snapshot(self.root/'events')
        self.assertEqual(first,second)
        with self.assertRaises(ValueError):run_soak(self.root/'events')

    def test_zero_submission_cap_is_exact_and_ignores_environment_credentials(self):
        with patch.dict(os.environ,{'BANDPILOT_TESTNET_KEY':'must-not-inherit','BANDPILOT_TESTNET_SECRET':'must-not-inherit'}):
            original=subprocess.Popen;environments=[]
            def start(*args,**kwargs):environments.append(kwargs['env']);return original(*args,**kwargs)
            with patch('bandpilot.paper_soak.subprocess.Popen',side_effect=start):
                report=run_soak(self.root/'orders',SoakLimits(hours=240,orders=0))
        self.assertEqual(report['status'],'resource_limited')
        self.assertEqual(report['usage']['orders'],0)
        self.assertNotIn('BANDPILOT_TESTNET_KEY',environments[0])
        self.assertFalse(report['credentials_used']);self.assertFalse(report['external_network_used'])
        self.assertEqual(report['end_state']['local_account']['cash'],'600')

    def test_history_cap_stops_without_pruning_accounting(self):
        report=run_soak(self.root/'history',SoakLimits(hours=240,history=84))
        self.assertEqual(report['status'],'resource_limited',report)
        self.assertEqual(report['usage']['stopped'],'history')
        self.assertGreater(report['usage']['history_peak'],84)
        self.assertTrue(report['end_state']['account_reconciled'])
        self.assertTrue(report['end_state']['residuals'])
        from bandpilot.paper_soak import WorkloadGuard,MIB
        from bandpilot.paper_market import PaperRuntime
        from bandpilot.paper_acceptance import FixtureMarket
        from bandpilot.paper_extended import ExtendedBound
        root=self.root/'state';root.mkdir()
        runtime=PaperRuntime(root/'workload'/'session',market=FixtureMarket())
        try:
            runtime.store.update(lambda e:e.s.update(resource_probe='x'*MIB))
            with self.assertRaises(ExtendedBound):WorkloadGuard(root,SoakLimits(state_mb=1))(runtime,0,'setup')
            self.assertEqual(json.loads((root/'resources.json').read_text())['stopped'],'state_bytes')
            self.assertTrue(snapshot(root,state_mb=1)['snapshot_unavailable'])
        finally:runtime.close()

    def test_disk_cap_stops_and_keeps_report_outside_workload_budget(self):
        report=run_soak(self.root/'disk',SoakLimits(hours=240,disk_mb=1))
        self.assertEqual(report['status'],'resource_limited',report)
        self.assertTrue(report['worker_stopped'])
        self.assertTrue((self.root/'disk'/'report.json').is_file())
        self.assertTrue((self.root/'disk'/'REPORT.md').is_file())

    def test_invalid_limits_are_rejected_before_creation(self):
        for kwargs in ({'hours':239},{'seconds':float('nan')},{'memory_mb':1},{'cpu_seconds':0},{'orders':-1},{'state_mb':0}):
            with self.assertRaises(ValueError):run_soak(self.root/'bad',SoakLimits(**kwargs))
        self.assertFalse((self.root/'bad').exists())

    def test_partial_or_wrong_mode_snapshot_is_unknown_not_empty_success(self):
        session=self.root/'partial'/'workload'/'session';session.mkdir(parents=True)
        sqlite3.connect(session/'engine.sqlite').close()
        result=snapshot(self.root/'partial')
        self.assertTrue(result['snapshot_unavailable']);self.assertTrue(result['recovery_required'])
        self.assertFalse((session/'account.sqlite').exists())

    def test_start_guard_failure_and_interrupt_still_report_and_stop(self):
        with patch('bandpilot.paper_soak.subprocess.Popen',side_effect=OSError('Cannot start')):
            report=run_soak(self.root/'start')
        self.assertEqual(report['status'],'failed')
        with patch('bandpilot.paper_soak.ProcessLimits',side_effect=OSError('Cannot enforce limits')):
            report=run_soak(self.root/'guard')
        self.assertEqual(report['status'],'failed');self.assertTrue(report['worker_stopped'])
        original=time.sleep;raised=False
        def interrupt_once(seconds):
            nonlocal raised
            if not raised:raised=True;raise KeyboardInterrupt()
            original(seconds)
        with patch('bandpilot.paper_soak.time.sleep',side_effect=interrupt_once):report=run_soak(self.root/'interrupt')
        self.assertEqual(report['status'],'interrupted');self.assertTrue(report['worker_stopped'])

    def test_os_memory_and_cpu_guards_enforce_noncooperative_code(self):
        for kind in ('memory','cpu'):
            root=self.root/kind;root.mkdir();gate=root/'gate';marker=root/'marker'
            script=('import os,time\nfrom pathlib import Path\nfrom bandpilot.process_limits import child_limits\n'
                f'child_limits(64*1024*1024,{.15 if kind=="cpu" else 5}, {os.getpid()})\n'
                f'while not Path({str(gate)!r}).exists(): time.sleep(.01)\n')
            script+=('while True: pass\n' if kind=='cpu' else f'try:\n data=bytearray(128*1024*1024)\nexcept MemoryError:\n Path({str(marker)!r}).write_text("limited")\n')
            options=dict(stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            if os.name=='nt':options['creationflags']=subprocess.CREATE_NO_WINDOW
            else:options['start_new_session']=True
            process=subprocess.Popen([sys.executable,'-c',script],**options);guard=None
            try:
                guard=ProcessLimits(process,64*1024*1024,.15 if kind=='cpu' else 5)
                # Windows checks job CPU limits at native accounting intervals;
                # the soak parent's 100-ms total-CPU monitor is stricter.
                gate.write_text('armed');process.wait(timeout=15)
                if kind=='cpu':self.assertNotEqual(process.returncode,0)
                else:self.assertTrue(marker.is_file(),'OS memory allocation cap did not reject allocation')
            finally:
                if process.poll() is None:
                    if guard:guard.stop()
                    else:process.kill()
                    process.wait(timeout=2)
                if guard:guard.close()
        report=run_soak(self.root/'sampled-cpu',SoakLimits(cpu_seconds=.03))
        self.assertEqual(report['status'],'resource_limited',report)
        self.assertIn('CPU',report['reason'].upper());self.assertTrue(report['worker_stopped'])

    def test_supervised_lifecycle_success(self):
        report=run_soak(self.root/'success',SoakLimits(hours=240,seconds=180,cpu_seconds=150))
        self.assertEqual(report['status'],'passed',report.get('reason'))
        self.assertTrue(report['worker_stopped']);self.assertTrue(report['end_state']['account_reconciled'])
        self.assertFalse(report['end_state']['recovery_required'])
        self.assertGreaterEqual(report['end_state']['completed_cycles'],3)
        self.assertEqual(len(report['checks']),20)
        self.assertLess(report['usage']['memory_peak_bytes'],256*1024*1024)
