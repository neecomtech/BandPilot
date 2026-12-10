"""Narrow, offline release entry point. Not part of lineage implementation identity."""
import argparse
import json
from pathlib import Path

def disable_side_effects():
    import socket
    import subprocess
    import urllib.request
    def forbidden(*args,**kwargs):raise RuntimeError('Trusted verifier disables network, workers and subprocesses')
    socket.create_connection=socket.getaddrinfo=forbidden
    socket.socket.connect=socket.socket.connect_ex=forbidden
    subprocess.Popen=forbidden;urllib.request.urlopen=forbidden
    from .paper_market import PaperRuntime,PublicMarket
    from .testnet import TestnetClient
    PaperRuntime.__init__=forbidden;PublicMarket.request=forbidden
    TestnetClient.__init__=TestnetClient.request=forbidden

def main(manifest):
    parser=argparse.ArgumentParser(description='BandPilot trusted offline verifier '+manifest['version'])
    parser.add_argument('--version',action='version',version=manifest['version'])
    parser.add_argument('--self-check',action='store_true')
    parser.add_argument('--archive');parser.add_argument('--expected-sha256')
    parser.add_argument('--expected-sha256-file');parser.add_argument('--restore-directory')
    parser.add_argument('--max-artifact-mb',type=int,default=512)
    args=parser.parse_args()
    disable_side_effects()
    if args.self_check:
        if args.archive or args.restore_directory:parser.error('--self-check does not process data')
        print(json.dumps(dict(status='passed',version=manifest['version'],source_revision=manifest['source_revision'],
            development=manifest['development'],capabilities=manifest['capabilities'],offline=True,live_enabled=False)))
        return 0
    if not args.archive:parser.error('--archive is required unless --self-check is used')
    expected=args.expected_sha256
    if args.expected_sha256_file:
        if expected:parser.error('Choose one expected digest input')
        path=Path(args.expected_sha256_file)
        if path.stat().st_size>4096:parser.error('Digest file too large')
        tokens=path.read_text(encoding='ascii').split()
        if not tokens:parser.error('Digest file is empty')
        expected=tokens[0]
    from .soak_portable import verify_package
    result=verify_package(args.archive,args.max_artifact_mb,expected,args.restore_directory)
    result.update(verifier_version=manifest['version'],verifier_source_revision=manifest['source_revision'],
        verifier_development=manifest['development'],offline=True)
    print(json.dumps(result,indent=2))
    return 0 if result['status']=='passed' else 2
