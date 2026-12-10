BandPilot trusted verifier distribution

Authenticate the entire release ZIP using its expected SHA256 and the publisher's
GitHub attestation BEFORE extracting or running it. A sidecar from the same
untrusted download is not authentication. Trust the repository, release tag,
workflow identity and source commit, not just the artifact name.

Run with a trusted CPython 3.11-3.14 installation:
  python -I -S verify.py --self-check
  python -I -S verify.py --archive lineage.zip --expected-sha256 HEX_DIGEST
  python -I -S verify.py --archive lineage.zip --expected-sha256 HEX_DIGEST --restore-directory NEW_DIRECTORY

Isolation and no-site flags are mandatory. Keep this installation immutable;
write reports and restored data outside it. No third-party packages are needed.
The launcher verifies every payload file before importing the verifier. It does
not execute code from lineage bundles or offer worker, trading, export, migration
or budget-extension commands. Network and new subprocess calls are disabled.

Failed/blocked verification returns 2. Release/self-check failure returns nonzero.
Restoration is explicit and never resumes a worker. A supported historical
lineage may require an audited migration before use with the full application.
Local development builds have no publisher attestation and are not official releases.
