import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from bandpilot.process_limits import ProcessLimits
from bandpilot.soak_adapters import select_adapter


class LinuxExitSamplingTests(unittest.TestCase):
    def sample(self,status,state='Z'):
        guard=ProcessLimits.__new__(ProcessLimits);guard.job=None;guard.process=SimpleNamespace(pid=123)
        fields=[state]+['0']*20;fields[11]='120';fields[12]='30'
        with patch.object(Path,'read_text',side_effect=[status,'123 (worker name) '+' '.join(fields)]*10),patch('os.sysconf',return_value=100,create=True):
            return guard.usage()

    def test_zombie_keeps_final_cpu_and_live_samples_keep_memory(self):
        for state in ('Z','X','x'):
            with self.subTest(state=state):
                self.assertEqual(self.sample('Name: python\nState: Z\n',state),dict(memory_peak_bytes=0,cpu_seconds=1.5))
        self.assertEqual(self.sample('VmPeak:\t512 kB\n','R'),dict(memory_peak_bytes=524288,cpu_seconds=1.5))

    def test_live_or_malformed_accounting_still_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError,'Live worker'):self.sample('State: R\n','R')
        with self.assertRaises(ValueError):self.sample('VmPeak: bad kB\n','R')
        guard=ProcessLimits.__new__(ProcessLimits);guard.job=None;guard.process=SimpleNamespace(pid=123)
        with patch.object(Path,'read_text',side_effect=FileNotFoundError):self.assertEqual(guard.usage(),{})

    def test_exit_transition_resamples_and_preserves_final_cpu(self):
        guard=ProcessLimits.__new__(ProcessLimits);guard.job=None;guard.process=SimpleNamespace(pid=123)
        fields=['R']+['0']*20;fields[11]='120';fields[12]='30'
        running='123 (worker) '+' '.join(fields)
        fields[0]='Z';fields[12]='31'
        terminal='123 (worker) '+' '.join(fields)
        with patch.object(Path,'read_text',side_effect=['State: R',running,'State: Z',terminal]),patch('os.sysconf',return_value=100,create=True),patch('time.sleep') as sleep:
            self.assertEqual(guard.usage(),dict(memory_peak_bytes=0,cpu_seconds=1.51))
            sleep.assert_called_once_with(.001)

    def test_previous_portable_v2_has_exact_adapter_and_unchanged_budget(self):
        from bandpilot.paper_soak import run_soak,SoakLimits
        from bandpilot.soak_recovery import Recovery
        from bandpilot.soak_seals import write,canonical,digest
        from bandpilot.soak_integrity import inspect_lineage,inventory
        from bandpilot.soak_migration import migrate_lineage
        catalog=json.loads((Path(__file__).resolve().parents[1]/'bandpilot/migrations/durable-v2-baseline.json').read_text())
        pins=next(e for e in catalog['adapters'] if e['adapter']=='durable-v2-linux-exit-sampling-preserve-state')['source_sha256']
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);source=root/'old';run_soak(source,SoakLimits(hours=240,events=2))
            db=sqlite3.connect(source/'soak.sqlite',isolation_level=None)
            try:
                manifest=json.loads(db.execute('SELECT payload FROM manifest').fetchone()[0])
                manifest['identity']['source_sha256']=pins
                manifest['identity_sha256']=digest(canonical(manifest['identity']))
                write(db,'manifest',1,manifest)
            finally:db.close()
            original=inventory(source);before=inspect_lineage(source)
            self.assertEqual(before['adapter'],'durable-v2-linux-exit-sampling-preserve-state')
            with patch('bandpilot.soak_adapters.file_digest',return_value='0'*64):self.assertIsNone(select_adapter(manifest['identity']))
            migrated=migrate_lineage(source,root/'new');self.assertEqual(migrated['status'],'passed')
            self.assertEqual(inventory(source),original)
            after=inspect_lineage(root/'new')
            for field in ('account','clock','cursor','events','charged_wall_conservative','charged_cpu_conservative','launches_sha256','progress_sha256'):
                self.assertEqual(before[field],after[field],field)
            with self.assertRaises(ValueError):Recovery(source)
            recovery=Recovery(root/'new');recovery.close()


if __name__=='__main__':unittest.main()
