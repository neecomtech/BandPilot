from dataclasses import replace
import json
import os
from pathlib import Path
import sqlite3
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from bandpilot.paper_soak import SoakLimits,run_soak
from bandpilot.soak_recovery import Recovery


class SoakRecoveryTests(unittest.TestCase):
    def setUp(self):self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
    def tearDown(self):
        try:
            destination=os.environ.get('BANDPILOT_FAILURE_ARTIFACTS')
            result=self._outcome.result
            if destination and any(test is self for test,_ in result.failures+result.errors):
                target=Path(destination)/self._testMethodName
                shutil.copytree(self.root,target)
        finally:self.tmp.cleanup()

    def assert_workload_passed(self,report,root):
        detail=None
        if report['status']!='passed':
            path=root/'workload'/'report.json'
            detail=json.loads(path.read_text()) if path.exists() else 'No workload report'
        self.assertEqual(report['status'],'passed',dict(supervisor=report,workload=detail))

    def test_partial_resume_keeps_clock_events_and_prior_reports(self):
        root=self.root/'partial';limits=SoakLimits(hours=240,events=2)
        first=run_soak(root,limits)
        self.assertEqual(first['status'],'resource_limited')
        clock=first['lineage']['fixture']['time'];cash=first['end_state']['local_account']['cash']
        original=(root/'attempts'/'0001'/'report.json').read_bytes()
        second=run_soak(root,resume=True)
        self.assertEqual(second['status'],'resource_limited')
        self.assertEqual(second['lineage']['fixture']['time'],clock)
        self.assertEqual(second['end_state']['local_account']['cash'],cash)
        self.assertEqual(second['lineage']['reserved_feed_events'],2)
        self.assertGreater(second['lineage']['charged_seconds'],first['lineage']['charged_seconds'])
        self.assertEqual((root/'attempts'/'0001'/'report.json').read_bytes(),original)
        with self.assertRaises(ValueError):run_soak(root,replace(limits,events=4),resume=True)
        third=run_soak(root,replace(limits,events=4),resume=True,extend_budget=True)
        self.assertEqual(third['lineage']['id'],first['lineage']['id'])
        self.assertEqual(third['lineage']['reserved_feed_events'],4)
        self.assertEqual(third['lineage']['parent_attempt'],2)
        self.assertEqual(third['end_state']['submitted_orders'],1)
        self.assertEqual(len(third['lineage']['revisions']),2)

    def test_hard_crash_after_local_fill_replays_one_reserved_frame(self):
        root=self.root/'crash';limits=SoakLimits(hours=240,events=2)
        original=subprocess.Popen
        def crash_worker(command,**options):
            script=('import os,sys,runpy\nfrom bandpilot.dispatcher import Dispatcher\noriginal=Dispatcher.apply\n'
                'def apply(self,e,intent,snapshot,fills,valuations):\n'
                ' if fills: os._exit(91)\n'
                ' return original(self,e,intent,snapshot,fills,valuations)\n'
                'Dispatcher.apply=apply\n'
                f'sys.argv={["bandpilot.paper_soak"]+command[3:]!r}\n'
                'runpy.run_module("bandpilot.paper_soak",run_name="__main__")\n')
            return original([sys.executable,'-c',script],**options)
        with patch('bandpilot.paper_soak.subprocess.Popen',side_effect=crash_worker):first=run_soak(root,limits)
        self.assertEqual(first['worker_returncode'],91,first)
        self.assertTrue(first['fixture_checkpoint']['pending'])
        self.assertTrue(first['end_state']['inventory_may_differ_from_engine'])
        cash=first['end_state']['local_account']['cash']
        resumed=run_soak(root,resume=True)
        self.assertEqual(resumed['status'],'resource_limited',resumed)
        self.assertFalse(resumed['end_state']['inventory_may_differ_from_engine'])
        self.assertEqual(resumed['end_state']['local_account']['cash'],cash)
        self.assertEqual(resumed['end_state']['submitted_orders'],1)
        self.assertEqual(resumed['end_state']['trades'],1)
        self.assertEqual(resumed['lineage']['reserved_feed_events'],2)
        self.assertIsNone(resumed['fixture_checkpoint']['pending'])

    def test_zero_order_cap_requires_explicit_extension_and_keeps_client_identity(self):
        root=self.root/'orders';limits=SoakLimits(hours=240,orders=0,events=2)
        first=run_soak(root,limits)
        self.assertEqual(first['usage']['orders'],0)
        pending=first['fixture_checkpoint']['pending']
        self.assertIsNotNone(pending)
        resumed=run_soak(root,replace(limits,orders=1),resume=True,extend_budget=True)
        self.assertEqual(resumed['end_state']['submitted_orders'],1)
        self.assertEqual(resumed['end_state']['trades'],1)
        self.assertEqual(resumed['end_state']['local_account']['cash'],'560.00012008000')
        db=sqlite3.connect(root/'workload'/'session'/'journal.sqlite')
        try:self.assertEqual(db.execute('SELECT COUNT(*) FROM intents').fetchone()[0],1)
        finally:db.close()

    def test_hard_stop_after_candle_decision_keeps_signal_and_matches_same_event_baseline(self):
        limits=SoakLimits(hours=240,events=90);baseline=run_soak(self.root/'candle-baseline',limits)
        original=subprocess.Popen
        def crash_worker(command,**options):
            script=('import os,sys,runpy\nfrom bandpilot.paper_market import PaperRuntime\noriginal=PaperRuntime.handle\n'
                'def handle(self,frame):\n'
                ' result=original(self,frame)\n'
                ' if frame.get("e")=="kline" and self.store.load().s["pending"]=="entry": os._exit(92)\n'
                ' return result\nPaperRuntime.handle=handle\n'
                f'sys.argv={["bandpilot.paper_soak"]+command[3:]!r}\n'
                'runpy.run_module("bandpilot.paper_soak",run_name="__main__")\n')
            return original([sys.executable,'-c',script],**options)
        root=self.root/'candle-crash'
        with patch('bandpilot.paper_soak.subprocess.Popen',side_effect=crash_worker):first=run_soak(root,limits)
        self.assertEqual(first['worker_returncode'],92,first)
        self.assertEqual(first['fixture_checkpoint']['pending']['operation'],['candle'])
        resumed=run_soak(root,resume=True)
        for key in ('local_account','position','fees','trades','submitted_orders'):
            self.assertEqual(resumed['end_state'][key],baseline['end_state'][key],key)
        self.assertEqual(resumed['lineage']['fixture'],baseline['lineage']['fixture'])

    def test_wall_deadline_requires_cumulative_extension_to_resume_initialization(self):
        root=self.root/'wall';limits=SoakLimits(hours=240,seconds=.01,cpu_seconds=100,events=2)
        first=run_soak(root,limits)
        self.assertEqual(first['status'],'timed_out')
        exhausted=run_soak(root,resume=True)
        self.assertEqual(exhausted['status'],'resource_limited');self.assertNotIn('worker_pid',exhausted)
        resumed=run_soak(root,replace(limits,seconds=100),resume=True,extend_budget=True)
        self.assertEqual(resumed['lineage']['reserved_feed_events'],2)
        self.assertEqual(resumed['end_state']['trades'],1)
        self.assertGreaterEqual(resumed['lineage']['charged_seconds'],.01)

    def test_concurrent_owner_and_changed_engine_session_cannot_resume(self):
        from bandpilot.worker_lock import WorkerLock
        root=self.root/'ownership';first=run_soak(root,SoakLimits(hours=240,events=2))
        lock=WorkerLock(root)
        try:
            with self.assertRaises(ValueError):run_soak(root,resume=True)
        finally:lock.close()
        db=sqlite3.connect(root/'workload'/'session'/'engine.sqlite')
        try:
            value=json.loads(db.execute('SELECT payload FROM state').fetchone()[0]);value['state']['execution']['session']='changed'
            db.execute('UPDATE state SET payload=?',(json.dumps(value),));db.commit()
        finally:db.close()
        result=run_soak(root,resume=True)
        self.assertEqual(result['status'],'failed')
        self.assertEqual(result['end_state']['local_account'],first['end_state']['local_account'])

    def test_orphaned_supervisor_is_charged_its_reserved_allowance(self):
        root=self.root/'orphan';root.mkdir();limits=SoakLimits(hours=240,seconds=1,cpu_seconds=1)
        recovery=Recovery(root,limits,create=True);seq,_=recovery.begin();recovery.close()
        result=run_soak(root,resume=True)
        self.assertEqual(result['status'],'resource_limited')
        self.assertNotIn('worker_pid',result)
        self.assertEqual(result['lineage']['charged_seconds'],1)
        self.assertEqual(result['lineage']['charged_cpu_seconds'],1)
        self.assertEqual(json.loads((root/'attempts'/'0001'/'abandoned.json').read_text())['status'],'abandoned')
        recovery=Recovery(root)
        try:self.assertEqual(recovery.launches()[0][1]['status'],'abandoned')
        finally:recovery.close()

    def test_legacy_different_source_and_corrupt_budget_cannot_resume(self):
        legacy=self.root/'legacy';legacy.mkdir();(legacy/'report.json').write_text('{}')
        with self.assertRaises(ValueError):run_soak(legacy,resume=True)
        root=self.root/'mismatch';run_soak(root,SoakLimits(hours=240,events=1))
        with patch('bandpilot.soak_recovery.hashes',return_value={}):
            with self.assertRaises(ValueError):run_soak(root,resume=True)
        db=sqlite3.connect(root/'soak.sqlite')
        try:
            progress=json.loads(db.execute('SELECT payload FROM progress').fetchone()[0]);progress['events']=0
            db.execute('UPDATE progress SET payload=?',(json.dumps(progress),));db.commit()
        finally:db.close()
        with self.assertRaises(ValueError):run_soak(root,resume=True)

    def test_resumed_financials_equal_uninterrupted_and_completed_resume_is_read_only(self):
        limits=SoakLimits(hours=240,seconds=180,cpu_seconds=150)
        baseline=run_soak(self.root/'baseline',limits)
        self.assert_workload_passed(baseline,self.root/'baseline')
        root=self.root/'resumed';first=run_soak(root,replace(limits,events=2))
        final=run_soak(root,limits,resume=True,extend_budget=True)
        self.assert_workload_passed(final,root)
        for key in ('local_account','fees','realized','completed_cycles','residuals','submitted_orders','trades'):
            self.assertEqual(final['end_state'][key],baseline['end_state'][key],key)
        clock=final['lineage']['fixture'];usage=final['lineage']['reserved_feed_events']
        done=run_soak(root,resume=True)
        self.assertEqual(done['status'],'passed');self.assertNotIn('worker_pid',done)
        self.assertEqual(done['lineage']['fixture'],clock)
        self.assertEqual(done['lineage']['reserved_feed_events'],usage)
