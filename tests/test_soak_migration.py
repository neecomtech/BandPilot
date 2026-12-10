from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from bandpilot.paper_soak import SoakLimits,run_soak
from bandpilot.soak_integrity import inspect_lineage,inventory,read_json,REGISTRY
from bandpilot.soak_migration import migrate_lineage
from bandpilot.soak_recovery import Recovery
from bandpilot.soak_seals import canonical,digest
from bandpilot.worker_lock import WorkerLock


class SoakMigrationTests(unittest.TestCase):
    def setUp(self):self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
    def tearDown(self):self.tmp.cleanup()
    def legacy(self,name='source',events=2,orders=200):
        """Known v1 schema fixture, with unchanged fixture/account semantics."""
        root=self.root/name;run_soak(root,SoakLimits(hours=240,events=events,orders=orders))
        self.retag(root)
        return root
    def retag(self,root):
        db=sqlite3.connect(root/'soak.sqlite')
        try:
            manifest=json.loads(db.execute('SELECT payload FROM manifest').fetchone()[0])
            manifest['identity'].update(protocol='durable-offline-soak-v1',source_sha256=read_json(REGISTRY)['source_sha256'])
            manifest['identity_sha256']=digest(canonical(manifest['identity']))
            db.execute('UPDATE manifest SET payload=?',(canonical(manifest),));db.execute('DROP TABLE audit');db.execute('DROP TABLE row_seals');db.commit()
        finally:db.close()

    def test_registered_copy_migration_preserves_every_original_byte_and_budget(self):
        source=self.legacy();before=inventory(source);original=inspect_lineage(source)
        self.assertEqual(original['status'],'passed',original)
        self.assertFalse(original['resume_compatible'])
        target=self.root/'migrated';result=migrate_lineage(source,target)
        self.assertEqual(result['status'],'passed');self.assertEqual(before,inventory(source))
        self.assertEqual(before,inventory(target/'origin'))
        proof=inspect_lineage(target);self.assertEqual(proof['status'],'passed',proof)
        for key in ('lineage','cursor','clock','events','account','charged_wall_conservative','charged_cpu_conservative','progress_sha256','launches_sha256'):
            self.assertEqual(original[key],proof[key],key)
        self.assertTrue(proof['resume_compatible'])
        resumed=run_soak(target,resume=True)
        self.assertEqual(resumed['status'],'resource_limited')
        self.assertEqual(resumed['lineage']['reserved_feed_events'],2)
        self.assertEqual(resumed['end_state']['local_account'],original['account'])
        self.assertEqual(inventory(source),before)

    def test_partial_order_migration_resumes_same_identity_after_explicit_extension(self):
        source=self.legacy(orders=0);target=self.root/'target';migrate_lineage(source,target)
        recovery=Recovery(target)
        try:limits=SoakLimits(**recovery.manifest()['limits'])
        finally:recovery.close()
        result=run_soak(target,replace(limits,orders=1),resume=True,extend_budget=True)
        self.assertEqual(result['end_state']['submitted_orders'],1)
        self.assertEqual(result['end_state']['trades'],1)
        self.assertEqual(result['end_state']['local_account']['cash'],'560.00012008000')
        self.assertEqual(inspect_lineage(target)['status'],'passed')

    def test_control_row_chain_and_balance_tampering_are_detected(self):
        source=self.legacy();target=self.root/'target';migrate_lineage(source,target)
        db=sqlite3.connect(target/'soak.sqlite')
        try:db.execute("UPDATE launches SET payload=replace(payload,'resource_limited','passed')");db.commit()
        finally:db.close()
        self.assertEqual(inspect_lineage(target)['status'],'failed')
        with self.assertRaises(ValueError):run_soak(target,resume=True)
        chain=self.root/'chain';migrate_lineage(source,chain)
        db=sqlite3.connect(chain/'soak.sqlite')
        try:db.execute("UPDATE audit SET previous='broken' WHERE seq=1");db.commit()
        finally:db.close()
        self.assertEqual(inspect_lineage(chain)['status'],'failed')
        refund=self.root/'refund';migrate_lineage(source,refund)
        from bandpilot.soak_seals import write
        db=sqlite3.connect(refund/'soak.sqlite',isolation_level=None)
        try:
            row=json.loads(db.execute('SELECT payload FROM launches WHERE id=1').fetchone()[0])
            row.update(charged_seconds=0,charged_cpu=0);write(db,'launches',1,row)
        finally:db.close()
        self.assertEqual(inspect_lineage(refund)['status'],'failed')
        fresh=self.root/'balance';run_soak(fresh,SoakLimits(hours=240,events=2))
        db=sqlite3.connect(fresh/'workload/session/account.sqlite')
        try:
            value=json.loads(db.execute('SELECT payload FROM paper_account').fetchone()[0]);value['cash']='600'
            db.execute('UPDATE paper_account SET payload=?',(canonical(value),));db.commit()
        finally:db.close()
        self.assertEqual(inspect_lineage(fresh)['status'],'failed')
        db=sqlite3.connect(fresh/'workload/session/account.sqlite')
        try:
            value['padding']='x'*(1024*1024)
            db.execute('UPDATE paper_account SET payload=?',(canonical(value),));db.commit()
        finally:db.close()
        self.assertIn('bounded paper_account payload',inspect_lineage(fresh)['reason'])

    def test_receipt_and_archived_artifacts_are_enforced_on_resume(self):
        source=self.legacy();target=self.root/'target';migrate_lineage(source,target)
        original=target/'origin'/'report.json';original.write_text('{}')
        self.assertEqual(inspect_lineage(target)['status'],'failed')
        with self.assertRaises(ValueError):run_soak(target,resume=True)
        other=self.root/'receipt';migrate_lineage(source,other)
        receipt=read_json(other/'migration.json');receipt['core']['inherited']['events']=0
        (other/'migration.json').write_text(canonical(receipt))
        self.assertEqual(inspect_lineage(other)['status'],'failed')

    def test_unknown_adapter_bad_namespace_and_nested_or_existing_targets_reject(self):
        source=self.legacy();before=inventory(source)
        for target in (source,source/'nested'):
            with self.assertRaises(ValueError):migrate_lineage(source,target)
        occupied=self.root/'occupied';occupied.mkdir()
        with self.assertRaises(ValueError):migrate_lineage(source,occupied)
        db=sqlite3.connect(source/'soak.sqlite')
        try:
            m=json.loads(db.execute('SELECT payload FROM manifest').fetchone()[0]);m['identity']['source_sha256']['engine.py']='0'*64
            m['identity_sha256']=digest(canonical(m['identity']));db.execute('UPDATE manifest SET payload=?',(canonical(m),));db.commit()
        finally:db.close()
        self.assertEqual(inspect_lineage(source)['status'],'blocked')
        with self.assertRaises(ValueError):migrate_lineage(source,self.root/'unknown')
        self.assertFalse((self.root/'unknown').exists())
        wrong=self.legacy('wrong-mode')
        db=sqlite3.connect(wrong/'workload/session/engine.sqlite')
        try:db.execute("UPDATE metadata SET value='testnet' WHERE key='mode'");db.commit()
        finally:db.close()
        self.assertEqual(inspect_lineage(wrong)['status'],'failed')

    def test_active_owner_and_interrupted_copy_preserve_original(self):
        source=self.legacy();before=inventory(source);lock=WorkerLock(source)
        try:
            self.assertEqual(inspect_lineage(source)['status'],'failed')
            with self.assertRaises(ValueError):migrate_lineage(source,self.root/'busy')
        finally:lock.close()
        with patch('bandpilot.soak_migration.normalize',side_effect=RuntimeError('Simulated interruption')):
            with self.assertRaises(RuntimeError):migrate_lineage(source,self.root/'interrupted')
        self.assertEqual(before,inventory(source));self.assertFalse((self.root/'interrupted').exists())
        partial=next(self.root.glob('interrupted.partial-*'))
        self.assertTrue((partial/'migration-in-progress.json').is_file())
        with self.assertRaises(ValueError):Recovery(partial)

    def test_frozen_wal_snapshot_and_inventory_bounds(self):
        source=self.legacy();db=sqlite3.connect(source/'soak.sqlite',isolation_level=None)
        try:
            db.execute('PRAGMA journal_mode=WAL');db.execute('PRAGMA wal_autocheckpoint=0')
            # Same logical row, deliberately leave a committed WAL frame.
            db.execute('UPDATE progress SET payload=payload||char(10)')
            self.assertGreater(Path(str(source/'soak.sqlite')+'-wal').stat().st_size,0)
            before=inventory(source);migrate_lineage(source,self.root/'wal-target')
            self.assertEqual(before,inventory(source))
            self.assertEqual(inspect_lineage(self.root/'wal-target')['status'],'passed')
        finally:db.close()
        (source/'large-artifact.bin').write_bytes(b'x'*(1024*1024))
        self.assertEqual(inspect_lineage(source,max_mb=1)['status'],'failed')
        with self.assertRaises(ValueError):inventory(source,max_files=1)

    def test_committed_unapplied_fill_is_recoverable_not_rewritten_during_migration(self):
        source=self.root/'crash';original=subprocess.Popen
        def crash(command,**options):
            script=('import os,sys,runpy\nfrom bandpilot.dispatcher import Dispatcher\noriginal=Dispatcher.apply\n'
                'def apply(self,e,intent,snapshot,fills,valuations):\n'
                ' if fills: os._exit(91)\n'
                ' return original(self,e,intent,snapshot,fills,valuations)\nDispatcher.apply=apply\n'
                f'sys.argv={["bandpilot.paper_soak"]+command[3:]!r}\nrunpy.run_module("bandpilot.paper_soak",run_name="__main__")\n')
            return original([sys.executable,'-c',script],**options)
        with patch('bandpilot.paper_soak.subprocess.Popen',side_effect=crash):run_soak(source,SoakLimits(hours=240,events=2))
        self.retag(source);before=inventory(source)
        proof=inspect_lineage(source);self.assertEqual(proof['status'],'passed',proof)
        self.assertEqual(proof['unapplied_fills'],1)
        target=self.root/'recoverable';migrate_lineage(source,target)
        self.assertEqual(inspect_lineage(target)['unapplied_fills'],1)
        result=run_soak(target,resume=True)
        self.assertEqual(result['end_state']['trades'],1)
        self.assertEqual(result['end_state']['local_account'],proof['account'])
        self.assertEqual(inventory(source),before)

    def test_abandoned_allowance_is_inherited_without_refund(self):
        source=self.root/'orphan';source.mkdir();(source/'worker.lock').write_bytes(b'0')
        recovery=Recovery(source,SoakLimits(hours=240,seconds=1,cpu_seconds=1),create=True)
        recovery.begin();recovery.close();self.retag(source)
        target=self.root/'inherited';migrate_lineage(source,target)
        result=run_soak(target,resume=True)
        self.assertEqual(result['lineage']['charged_seconds'],1)
        self.assertEqual(result['lineage']['charged_cpu_seconds'],1)
        self.assertNotIn('worker_pid',result)
