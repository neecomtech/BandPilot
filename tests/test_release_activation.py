import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.prepare_github import ROOT,inventory,prepare,command_environment
from tools.release_activation import validate_dispatch,validate_environment,gh_json,preflight


class ReleaseActivationTests(unittest.TestCase):
    def environment(self):
        return dict(name='verifier-release',can_admins_bypass=False,
            protection_rules=[dict(type='required_reviewers',prevent_self_review=True,reviewers=[dict(type='User',reviewer=dict(id=1))])],
            deployment_branch_policy=dict(custom_branch_policies=True,protected_branches=False))

    def policies(self):return dict(branch_policies=[dict(name='verifier-v*',type='tag')])

    def test_dispatch_rejects_branch_wrong_tag_and_version_injection(self):
        self.assertEqual(validate_dispatch('1.0.0','1.0.0','refs/tags/verifier-v1.0.0','tag'),'verifier-v1.0.0')
        for version,declared,ref,kind in [('1.0.0','1.0.0','refs/heads/main','branch'),
                ('1.0.1','1.0.0','refs/tags/verifier-v1.0.1','tag'),
                ('1.0.0','1.0.0','refs/tags/other','tag'),('1.0.0;echo bad','1.0.0','anything','tag')]:
            with self.subTest(version=version,ref=ref),self.assertRaises(ValueError):validate_dispatch(version,declared,ref,kind)

    def test_environment_is_fail_closed(self):
        self.assertEqual(validate_environment(self.environment(),self.policies())['status'],'passed')
        for field,value in [('protection_rules',[]),('name','other'),('deployment_branch_policy',None),('can_admins_bypass',True)]:
            env=self.environment();env[field]=value
            with self.subTest(field=field),self.assertRaises(ValueError):validate_environment(env,self.policies())
        env=self.environment();env['protection_rules'][0]['prevent_self_review']=False
        with self.assertRaises(ValueError):validate_environment(env,self.policies())
        for policies in [dict(branch_policies=[]),dict(branch_policies=[dict(name='*',type='branch')]),
                dict(branch_policies=self.policies()['branch_policies']+[dict(name='main',type='branch')])]:
            with self.assertRaises(ValueError):validate_environment(self.environment(),policies)

    def test_remote_preflight_only_reads_and_sanitizes_errors(self):
        from subprocess import CompletedProcess
        with patch('tools.release_activation.subprocess.run',return_value=CompletedProcess([],1,'','secret-token')) as run:
            with self.assertRaisesRegex(ValueError,'read-only') as error:gh_json('repos/owner/repo/environments/verifier-release')
            self.assertNotIn('secret-token',str(error.exception))
            self.assertEqual(run.call_args.args[0][1:4],['api','--method','GET'])
        revision='a'*40
        env=dict(GITHUB_REF='refs/tags/verifier-v1.0.0',GITHUB_REF_TYPE='tag',GITHUB_SHA=revision,GITHUB_REPOSITORY='owner/repo')
        with patch.dict('os.environ',env),patch('tools.release_activation.subprocess.run',return_value=CompletedProcess([],0,revision+'\n','')),patch('tools.release_activation.gh_json',side_effect=[self.environment(),self.policies()]) as reads:
            self.assertEqual(preflight('1.0.0')['source_revision'],revision)
            self.assertEqual(reads.call_count,2)
        with patch.dict('os.environ',dict(env,GITHUB_SHA='b'*40)),patch('tools.release_activation.subprocess.run',return_value=CompletedProcess([],0,revision+'\n','')),patch('tools.release_activation.gh_json') as reads:
            with self.assertRaisesRegex(ValueError,'differ'):preflight('1.0.0')
            reads.assert_not_called()

    def test_source_handoff_excludes_generated_data_and_preserves_bytes(self):
        before=inventory()
        with tempfile.TemporaryDirectory() as d:
            output=Path(d)/'handoff';result=prepare(output)
            self.assertEqual(inventory(output/'source'),before)
            self.assertTrue((output/'source/data/backtest.json').exists())
            self.assertEqual(list((output/'source/data').iterdir()),[output/'source/data/backtest.json'])
            self.assertFalse((output/'source/.git').exists());self.assertFalse(result['published'])
            with self.assertRaises(ValueError):prepare(output)
            (output/'source/tools/.env').write_text('not a real secret')
            with self.assertRaisesRegex(ValueError,'Unreviewed'):inventory(output/'source')
        self.assertEqual(inventory(),before)

    def test_clean_tagged_build_and_autocrlf_recheckout_rehearsal(self):
        with tempfile.TemporaryDirectory() as d:
            with patch.dict('os.environ',{'GIT_CONFIG_COUNT':'999','GIT_DIR':'nonexistent','BANDPILOT_TESTNET_SECRET':'must-not-inherit'}):
                env=command_environment()
                self.assertNotIn('GIT_CONFIG_COUNT',env);self.assertNotIn('GIT_DIR',env)
                self.assertNotIn('BANDPILOT_TESTNET_SECRET',env)
                result=prepare(Path(d)/'handoff',rehearse=True)
            proof=result['rehearsal']
            self.assertEqual(proof['status'],'passed');self.assertEqual(proof['frozen_source_files'],23)
            self.assertTrue(proof['source_clean']);self.assertFalse(proof['publisher_authenticated'])
            self.assertTrue(proof['tag'].startswith('rehearsal/'))
            import subprocess,sys
            checkout=Path(d)/'handoff/rehearsal'
            (checkout/'README.md').write_text('Deliberately dirty rehearsal checkout')
            process=subprocess.run([sys.executable,'-m','bandpilot.verifier_release','build','--output','dist-dirty','--revision',proof['commit']],
                cwd=checkout,capture_output=True,text=True,env=command_environment())
            self.assertNotEqual(process.returncode,0)
            self.assertIn('exact clean Git revision',process.stderr)


if __name__=='__main__':unittest.main()
