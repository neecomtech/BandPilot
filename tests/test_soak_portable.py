from dataclasses import replace
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import stat
import struct
import tempfile
import unittest
from unittest.mock import patch
import zipfile
from bandpilot.paper_soak import run_soak,SoakLimits
from bandpilot.soak_integrity import inspect_lineage,inventory,read_json,REGISTRY,file_hash
from bandpilot.soak_migration import migrate_lineage
from bandpilot.soak_portable import export_lineage,verify_package,safe_name
from bandpilot.soak_seals import canonical,digest,write
from bandpilot.soak_recovery import Recovery

V2=Path(__file__).resolve().parents[1]/'bandpilot/migrations/durable-v2-baseline.json'

class SoakPortableTests(unittest.TestCase):
    def setUp(self):self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
    def tearDown(self):self.tmp.cleanup()
    def current(self,name='source'):
        root=self.root/name;run_soak(root,SoakLimits(hours=240,events=2));return root
    def old_v2(self,migrated=False):
        source=self.current()
        if migrated:
            db=sqlite3.connect(source/'soak.sqlite')
            try:
                m=json.loads(db.execute('SELECT payload FROM manifest').fetchone()[0])
                m['identity'].update(protocol='durable-offline-soak-v1',source_sha256=read_json(REGISTRY)['source_sha256'])
                m['identity_sha256']=digest(canonical(m['identity']))
                db.execute('UPDATE manifest SET payload=?',(canonical(m),));db.execute('DROP TABLE row_seals');db.execute('DROP TABLE audit');db.commit()
            finally:db.close()
            target=self.root/'old-migrated';migrate_lineage(source,target);source=target
        db=sqlite3.connect(source/'soak.sqlite',isolation_level=None)
        try:
            m=json.loads(db.execute('SELECT payload FROM manifest').fetchone()[0]);pins=read_json(V2)['adapters'][0]['source_sha256']
            m['identity']['source_sha256']=pins
            if migrated:
                receipt=read_json(source/'migration.json');receipt['core']['target_source_sha256']=pins
                receipt['core_sha256']=digest(canonical(receipt['core']))
                m['identity']['migration']['receipt_sha256']=receipt['core_sha256']
            m['identity_sha256']=digest(canonical(m['identity']))
            if migrated:
                receipt['target_identity_sha256']=m['identity_sha256'];(source/'migration.json').write_text(canonical(receipt),encoding='utf-8')
            write(db,'manifest',1,m)
        finally:db.close()
        return source
    def package(self):
        source=self.current();(source/'notes café.txt').write_text('Portable UTF-8 evidence',encoding='utf-8')
        archive=self.root/'lineage.zip';report=export_lineage(source,archive);return source,archive,report
    def rewritten(self,archive,name,change):
        target=self.root/name
        with zipfile.ZipFile(archive) as original,zipfile.ZipFile(target,'w',compression=zipfile.ZIP_DEFLATED) as output:
            files={i.filename:original.read(i) for i in original.infolist()}
            change(files)
            for path,data in files.items():output.writestr(path,data)
        return target

    def test_plain_v2_adapter_preserves_audit_and_budget_prefix(self):
        source=self.old_v2();before=inspect_lineage(source);original=inventory(source)
        self.assertEqual(before['adapter'],'durable-v2-control-audit-preserve-state')
        target=self.root/'upgraded';migrate_lineage(source,target)
        after=inspect_lineage(target);self.assertEqual(after['status'],'passed',after)
        receipt=read_json(target/'migration.json');self.assertEqual(receipt['core']['origin_audit'],before['audit'])
        self.assertEqual(after['audit']['entries'],before['audit']['entries']+1)
        self.assertEqual(after['account'],before['account']);self.assertEqual(after['events'],2)
        self.assertEqual(inventory(source),original)
        resumed=run_soak(target,SoakLimits(hours=240,events=4),resume=True,extend_budget=True)
        self.assertEqual(resumed['lineage']['reserved_feed_events'],4);self.assertEqual(resumed['end_state']['submitted_orders'],1)

    def test_migrated_v2_adapter_keeps_old_archive_receipt_and_audit(self):
        source=self.old_v2(True);before=inspect_lineage(source);original=inventory(source)
        self.assertEqual(before['adapter'],'durable-v2-migration-chain-preserve-state')
        prior=(source/'migration.json').read_bytes();target=self.root/'twice-migrated';migrate_lineage(source,target)
        receipt=read_json(target/'migration.json');archive=target/receipt['core']['archive_relative']
        self.assertTrue(receipt['core']['archive_relative'].startswith('migration-origins/'))
        self.assertEqual((archive/'migration.json').read_bytes(),prior)
        self.assertEqual(inventory(target/'origin'),inventory(source/'origin'))
        self.assertEqual(inspect_lineage(target)['status'],'passed')
        self.assertEqual(inventory(source),original)

    def test_adapter_rejects_unreviewed_execution_change(self):
        source=self.old_v2()
        from bandpilot.soak_adapters import file_digest
        def changed(path):return '0'*64 if path.name=='engine.py' else file_digest(path)
        with patch('bandpilot.soak_adapters.file_digest',side_effect=changed):
            self.assertEqual(inspect_lineage(source)['status'],'blocked')
            with self.assertRaises(ValueError):migrate_lineage(source,self.root/'not-approved')

    def test_export_verify_restore_preserves_exact_artifacts_and_budget(self):
        source,archive,export=self.package();original=inventory(source)
        target=self.root/'elsewhere'/'restored'
        result=verify_package(archive,expected_sha256=export['package_sha256'],restore_directory=target)
        self.assertEqual(result['status'],'passed',result);self.assertTrue(result['external_digest_verified'])
        for name,entry in original.items():self.assertEqual(file_hash(target/name),entry['sha256'])
        self.assertEqual(inspect_lineage(target)['status'],'passed')
        resumed=run_soak(target,resume=True)
        self.assertEqual(resumed['lineage']['reserved_feed_events'],2)
        self.assertEqual(resumed['end_state']['local_account'],result['facts']['account'])
        self.assertEqual(inventory(source),original)
        self.assertEqual(Path(str(archive)+'.sha256').read_text().split()[0],export['package_sha256'])

    def test_old_v2_package_verifies_but_requires_explicit_migration(self):
        source=self.old_v2(True);archive=self.root/'old.zip';export_lineage(source,archive)
        target=self.root/'restored-old';result=verify_package(archive,restore_directory=target)
        self.assertEqual(result['status'],'passed',result);self.assertFalse(result['resume_compatible'])
        with self.assertRaises(ValueError):run_soak(target,resume=True)
        migrate_lineage(target,self.root/'restored-and-migrated')
        self.assertEqual(inspect_lineage(self.root/'restored-and-migrated')['status'],'passed')

    def test_digest_payload_and_manifest_corruption_fail_before_restore(self):
        _,archive,_=self.package()
        self.assertEqual(verify_package(archive,expected_sha256='0'*64)['status'],'failed')
        def corrupt(files):files['artifacts/soak.sqlite']=b'broken database'
        bad=self.rewritten(archive,'corrupt.zip',corrupt);target=self.root/'not-created'
        self.assertEqual(verify_package(bad,restore_directory=target)['status'],'failed');self.assertFalse(target.exists())
        def version(files):
            document=json.loads(files['bundle.json']);document['core']['format']='unknown-version'
            document['sha256']=digest(canonical(document['core']));files['bundle.json']=canonical(document).encode()
        self.assertEqual(verify_package(self.rewritten(archive,'unknown.zip',version))['status'],'failed')

    def test_unsafe_duplicate_linked_and_oversized_archives_are_rejected(self):
        _,archive,_=self.package()
        for path in ('../escape','artifacts/../../escape','artifacts/SOAK.SQLITE','artifacts/NUL.txt'):
            bad=self.rewritten(archive,'bad-'+str(abs(hash(path)))+'.zip',lambda files,p=path:files.update({p:b'bad'}))
            self.assertEqual(verify_package(bad)['status'],'failed',path)
        linked=self.root/'linked.zip'
        with zipfile.ZipFile(archive) as original,zipfile.ZipFile(linked,'w') as output:
            for info in original.infolist():output.writestr(info.filename,original.read(info))
            info=zipfile.ZipInfo('artifacts/link');info.external_attr=(stat.S_IFLNK|0o777)<<16;output.writestr(info,'../outside')
        self.assertEqual(verify_package(linked)['status'],'failed')
        def bomb(files):
            raw=b'x'*(2*1024*1024);files['artifacts/large.bin']=raw
            doc=json.loads(files['bundle.json']);items=doc['core']['artifact_inventory']
            items['large.bin']=dict(bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest())
            doc['core']['artifact_inventory_sha256']=digest(canonical(items));doc['sha256']=digest(canonical(doc['core']))
            files['bundle.json']=canonical(doc).encode()
        self.assertEqual(verify_package(self.rewritten(archive,'expanded.zip',bomb),max_mb=1)['status'],'failed')

    def test_names_existing_targets_and_interrupted_restore_fail_closed(self):
        for name in ('../x','/x','C:/x','a\\b','a/./b','a//b','a/NUL.txt','a/COM¹.txt','a/end.','a/what?'):
            with self.assertRaises(ValueError):safe_name(name)
        source,archive,_=self.package()
        with self.assertRaises(ValueError):export_lineage(source,archive)
        with self.assertRaises(ValueError):export_lineage(source,source/'self.zip')
        self.assertEqual(verify_package(archive,restore_directory=source)['status'],'failed')
        copy=shutil.copy2
        def fail_stage(src,dst,*args,**kwargs):
            if any('.partial-' in part for part in Path(dst).parts):raise OSError('Interrupted restore')
            return copy(src,dst,*args,**kwargs)
        target=self.root/'interrupted'
        with patch('bandpilot.soak_portable.shutil.copy2',side_effect=fail_stage):
            self.assertEqual(verify_package(archive,restore_directory=target)['status'],'failed')
        self.assertFalse(target.exists())
        stage=next(self.root.glob('interrupted.partial-*'))
        self.assertTrue((stage/'portable-in-progress.json').exists())
        with self.assertRaises(ValueError):Recovery(stage)

    def test_central_directory_is_bounded_before_zip_parser_allocates(self):
        _,archive,_=self.package();raw=bytearray(archive.read_bytes());at=raw.rfind(b'PK\x05\x06')
        struct.pack_into('<HH',raw,at+8,20002,20002)
        malicious=self.root/'metadata-bomb.zip';malicious.write_bytes(raw)
        with patch('bandpilot.soak_portable.zipfile.ZipFile',side_effect=AssertionError('Parser must not be reached')):
            result=verify_package(malicious)
        self.assertEqual(result['status'],'failed');self.assertIn('central directory',result['reason'])
        raw=archive.read_bytes();at=raw.rfind(b'PK\x05\x06')
        fields=struct.unpack('<4s4H2LH',raw[at:at+22])
        record=struct.pack('<4sQ2H2L4Q',b'PK\x06\x06',44,45,45,0,0,20002,20002,fields[5],fields[6])
        locator=struct.pack('<4sLQL',b'PK\x06\x07',0,at,1)
        malicious.write_bytes(raw[:at]+record+locator+raw[at:])
        with patch('bandpilot.soak_portable.zipfile.ZipFile',side_effect=AssertionError('ZIP64 parser must not be reached')):
            result=verify_package(malicious)
        self.assertEqual(result['status'],'failed');self.assertIn('central directory',result['reason'])
        redirected=struct.pack('<4sLQL',b'PK\x06\x07',0,0,1)
        malicious.write_bytes(raw[:at]+record+redirected+raw[at:])
        with patch('bandpilot.soak_portable.zipfile.ZipFile',side_effect=AssertionError('Redirected ZIP64 parser must not be reached')):
            result=verify_package(malicious)
        self.assertEqual(result['status'],'failed')
        understated=bytearray(archive.read_bytes());at=understated.rfind(b'PK\x05\x06')
        struct.pack_into('<HH',understated,at+8,0,0);malicious.write_bytes(understated)
        with patch('bandpilot.soak_portable.zipfile.ZipFile',side_effect=AssertionError('False footer count must fail before parser')):
            result=verify_package(malicious)
        self.assertEqual(result['status'],'failed');self.assertIn('count mismatch',result['reason'])
