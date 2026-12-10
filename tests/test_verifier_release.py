import hashlib
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from bandpilot.verifier_release import build, check_release, extract_release, source_revision


class VerifierReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory()
        cls.root=Path(cls.temp.name)
        cls.release=build(cls.root/'build')
        cls.archive=Path(cls.release['archive'])

    @classmethod
    def tearDownClass(cls):cls.temp.cleanup()

    def install(self,root):
        return extract_release(self.archive,root/'installed',self.release['sha256'])

    def invoke(self,launcher,*args,isolated=True,cwd=None,env=None):
        return subprocess.run([sys.executable]+(['-I','-S'] if isolated else [])+[str(launcher),*args],
            capture_output=True,text=True,cwd=cwd,env=env,timeout=60)

    def test_reproducible_allowlisted_distribution(self):
        with tempfile.TemporaryDirectory() as d:
            other=build(d)
            self.assertEqual(other['sha256'],self.release['sha256'])
        with zipfile.ZipFile(self.archive) as z:
            manifest=json.loads(z.read('RELEASE.json'))
            self.assertEqual(manifest['capabilities'],['verify','restore'])
            self.assertTrue(manifest['development'])
            self.assertNotIn('bandpilot/__main__.py',z.namelist())
            self.assertNotIn('bandpilot/verifier_release.py',z.namelist())
            from bandpilot.soak_recovery import hashes
            self.assertEqual(manifest['lineage_source_sha256'],hashes())
            self.assertEqual(len(z.namelist()),29)

    def test_digest_and_bootstrap_rejected_before_execution(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);marker=root/'executed'
            with self.assertRaises(ValueError):extract_release(self.archive,root/'bad','0'*64)
            evil=root/'evil.zip'
            with zipfile.ZipFile(self.archive) as src,zipfile.ZipFile(evil,'w') as out:
                for name in src.namelist():
                    out.writestr(name,(f'open({str(marker)!r},"w").write("bad")').encode() if name=='verify.py' else src.read(name))
            digest=hashlib.sha256(evil.read_bytes()).hexdigest()
            with self.assertRaisesRegex(ValueError,'bootstrap'):check_release(evil,digest)
            self.assertFalse(marker.exists())

    def test_payload_tamper_and_extra_files_rejected_before_import(self):
        for extra in (False,True):
            with self.subTest(extra=extra),tempfile.TemporaryDirectory() as d:
                root=Path(d);launcher=self.install(root);marker=root/'executed'
                target=launcher.parent/('extra.py' if extra else 'bandpilot/trusted_verifier.py')
                target.write_text(f'open({str(marker)!r},"w").write("bad")')
                result=self.invoke(launcher,'--self-check')
                self.assertNotEqual(result.returncode,0)
                self.assertFalse(marker.exists())

    def test_isolation_and_narrow_commands(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);launcher=self.install(root);marker=root/'executed'
            (root/'sitecustomize.py').write_text(f'open({str(marker)!r},"w").write("bad")')
            (root/'json.py').write_text('raise RuntimeError("shadowed")')
            env=dict(os.environ,PYTHONPATH=str(root))
            result=self.invoke(launcher,'--self-check',cwd=root,env=env)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertFalse(marker.exists())
            self.assertFalse(json.loads(result.stdout)['live_enabled'])
            self.assertNotEqual(self.invoke(launcher,'--self-check',isolated=False).returncode,0)
            self.assertNotEqual(self.invoke(launcher,'--orders').returncode,0)

    def test_versions_immutable_outputs_and_clean_revision(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):build(d,version='9.9.9')
        with self.assertRaises(ValueError):build(self.archive.parent)
        with self.assertRaises(ValueError):source_revision('pretend')
        responses=[subprocess.CompletedProcess([],0,'a'*40+'\n',''),subprocess.CompletedProcess([],0,' M dirty.py\n','')]
        with patch('bandpilot.verifier_release.subprocess.run',side_effect=responses):
            with self.assertRaisesRegex(ValueError,'clean'):source_revision('a'*40)

    def test_offline_guards(self):
        script='from bandpilot.trusted_verifier import disable_side_effects; disable_side_effects(); import socket; socket.create_connection(("example.com",443))'
        result=subprocess.run([sys.executable,'-c',script],capture_output=True,text=True)
        self.assertNotEqual(result.returncode,0)
        self.assertIn('disables network',result.stderr)

    def test_distribution_verifies_and_restores_partial_lineage(self):
        from bandpilot.paper_soak import run_soak,SoakLimits,read_json
        from bandpilot.soak_portable import export_lineage
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);launcher=self.install(root)
            report=run_soak(root/'lineage',SoakLimits(hours=240,events=2,seconds=60,cpu_seconds=30))
            if report['status']!='resource_limited':
                destination=os.environ.get('BANDPILOT_FAILURE_ARTIFACTS')
                if destination:shutil.copytree(root,Path(destination)/self._testMethodName)
            self.assertEqual(report['status'],'resource_limited',dict(supervisor=report,workload=read_json(root/'lineage/workload/report.json')))
            bundle=root/'lineage.zip';export_lineage(root/'lineage',bundle)
            digest=hashlib.sha256(bundle.read_bytes()).hexdigest()
            result=self.invoke(launcher,'--archive',str(bundle),'--expected-sha256',digest,'--restore-directory',str(root/'restored'),cwd=root)
            self.assertEqual(result.returncode,0,result.stderr+result.stdout)
            data=json.loads(result.stdout)
            self.assertEqual(data['status'],'passed');self.assertFalse(data['live_enabled'])
            self.assertEqual(data['verifier_version'],'1.0.0')
            self.assertTrue((root/'restored'/'soak.sqlite').exists())
            bad=root/'empty.sha256';bad.write_text('')
            result=self.invoke(launcher,'--archive',str(bundle),'--expected-sha256-file',str(bad))
            self.assertIn('Digest file is empty',result.stderr)


if __name__=='__main__':unittest.main()
