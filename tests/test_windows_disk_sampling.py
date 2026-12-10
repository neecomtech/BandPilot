import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from bandpilot.paper_soak import disk_usage,run_soak,SoakLimits


class WindowsDiskSamplingTests(unittest.TestCase):
    def test_regular_file_sizes_do_not_use_locking_path_stat(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);(root/'nested').mkdir()
            (root/'report.json').write_bytes(b'a'*17);(root/'nested'/'account.sqlite').write_bytes(b'b'*4096)
            # On Windows the prohibited path stat opens an exclusive handle.
            # Cached DirEntry metadata must suffice for ordinary workload files.
            with patch.object(Path,'stat',side_effect=AssertionError('Locking Path.stat used')):
                self.assertEqual(disk_usage(root),4113)
            self.assertEqual(disk_usage(root/'missing'),0)

    def test_disappearing_entries_are_ignored_but_access_errors_fail_closed(self):
        class Entry:
            name='report.json'
            def stat(self):raise FileNotFoundError('Replaced during scan')
        class Entries:
            def __enter__(self):return iter([Entry()])
            def __exit__(self,*args):pass
        with patch('os.walk',return_value=[('synthetic',[],['report.json'])]),patch('os.scandir',return_value=Entries()):
            self.assertEqual(disk_usage(Path('synthetic')),0)
            with patch.object(Entry,'stat',side_effect=PermissionError('Denied metadata')):
                with self.assertRaises(PermissionError):disk_usage(Path('synthetic'))

    def test_pinned_post_linux_lineage_migrates_without_budget_reset(self):
        from bandpilot.soak_seals import write,canonical,digest
        from bandpilot.soak_integrity import inspect_lineage,inventory
        from bandpilot.soak_migration import migrate_lineage
        from bandpilot.soak_adapters import select_adapter
        c=json.loads((Path(__file__).resolve().parents[1]/'bandpilot/migrations/durable-v2-baseline.json').read_text())
        entry=next(e for e in c['adapters'] if e['adapter']=='durable-v2-windows-disk-sampling-preserve-state')
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);source=root/'prior';run_soak(source,SoakLimits(hours=240,events=2))
            db=sqlite3.connect(source/'soak.sqlite',isolation_level=None)
            try:
                manifest=json.loads(db.execute('SELECT payload FROM manifest').fetchone()[0])
                manifest['identity']['source_sha256']=entry['source_sha256']
                manifest['identity_sha256']=digest(canonical(manifest['identity']));write(db,'manifest',1,manifest)
            finally:db.close()
            before=inspect_lineage(source);original=inventory(source)
            self.assertEqual(before['adapter'],entry['adapter'])
            self.assertEqual(migrate_lineage(source,root/'copy')['status'],'passed')
            after=inspect_lineage(root/'copy');self.assertEqual(inventory(source),original)
            for name in ('account','clock','cursor','events','charged_wall_conservative','charged_cpu_conservative','progress_sha256','launches_sha256'):
                self.assertEqual(before[name],after[name],name)
            with patch('bandpilot.soak_adapters.file_digest',return_value='0'*64):
                self.assertIsNone(select_adapter(manifest['identity']))


if __name__=='__main__':unittest.main()
