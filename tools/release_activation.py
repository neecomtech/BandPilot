"""Read-only release dispatch/environment checks; never creates remote resources."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess


def validate_dispatch(version, declared, ref, ref_type):
    if not re.fullmatch(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)',version):
        raise ValueError('Release version must be X.Y.Z')
    if version!=declared or ref_type!='tag' or ref!='refs/tags/verifier-v'+version:
        raise ValueError('Dispatch must target the exact verifier/VERSION release tag')
    return 'verifier-v'+version


def validate_environment(environment, policies):
    if environment.get('name')!='verifier-release':raise ValueError('Missing release environment')
    reviews=[rule for rule in environment.get('protection_rules',[]) if rule.get('type')=='required_reviewers']
    if len(reviews)!=1 or not reviews[0].get('reviewers') or reviews[0].get('prevent_self_review') is not True:
        raise ValueError('Release environment requires reviewers and prevention of self-review')
    policy=environment.get('deployment_branch_policy') or {}
    if policy.get('custom_branch_policies') is not True or policy.get('protected_branches') is not False:
        raise ValueError('Release environment requires explicit tag-only deployment policy')
    actual=policies.get('branch_policies',[])
    if len(actual)!=1 or actual[0].get('type')!='tag' or actual[0].get('name')!='verifier-v*':
        raise ValueError('Release deployment policy must allow only verifier-v* tags')
    if environment.get('can_admins_bypass') is True:raise ValueError('Disable administrator protection bypass')
    return dict(status='passed',required_reviewers=len(reviews[0]['reviewers']),prevent_self_review=True,tag_pattern='verifier-v*')


def gh_json(endpoint):
    result=subprocess.run(['gh','api','--method','GET',endpoint],capture_output=True,text=True,timeout=60)
    if result.returncode:raise ValueError('GitHub read-only preflight failed; check repository access and Actions read permission')
    return json.loads(result.stdout)


def preflight(version):
    declared=Path('verifier/VERSION').read_text().strip()
    tag=validate_dispatch(version,declared,os.environ.get('GITHUB_REF',''),os.environ.get('GITHUB_REF_TYPE',''))
    revision=subprocess.run(['git','rev-parse','HEAD'],capture_output=True,text=True,check=True).stdout.strip()
    target=subprocess.run(['git','rev-parse',tag+'^{commit}'],capture_output=True,text=True,check=True).stdout.strip()
    if revision!=target or revision!=os.environ.get('GITHUB_SHA'):raise ValueError('Tag, checked-out commit and dispatch SHA differ')
    repo=os.environ.get('GITHUB_REPOSITORY','')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',repo):raise ValueError('Missing repository identity')
    base=f'repos/{repo}/environments/verifier-release'
    result=validate_environment(gh_json(base),gh_json(base+'/deployment-branch-policies?per_page=100'))
    result.update(source_revision=revision,tag=tag,repository=repo,live_enabled=False)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--version',required=True)
    args=parser.parse_args()
    print(json.dumps(preflight(args.version),indent=2))


if __name__=='__main__':
    try:main()
    except (ValueError,OSError,subprocess.SubprocessError) as exc:raise SystemExit('Release activation blocked: '+str(exc)) from None
