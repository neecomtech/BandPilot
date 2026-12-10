"""Only explicit, pinned, semantically audited migration transitions."""
from pathlib import Path
import json
import hashlib
import inspect

def file_digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()

def select_adapter(identity):
    directory=Path(__file__).parent/'migrations'
    old=json.loads((directory/'durable-v1-baseline.json').read_text(encoding='utf-8'))
    catalog=json.loads((directory/'durable-v2-baseline.json').read_text(encoding='utf-8'))
    targets=catalog.get('audited_runtime_target_sha256',{})
    if any(file_digest(directory.parent/name)!=value for name,value in targets.items()):return None
    from .soak_recovery import plan
    if hashlib.sha256(inspect.getsource(plan).encode()).hexdigest()!=catalog['plan_contract_sha256']:return None
    candidates=[old]+catalog['adapters']
    for entry in candidates:
        if identity['protocol']!=entry['from_protocol'] or identity['source_sha256']!=entry['source_sha256']:continue
        if 'requires_migration_receipt' in entry and bool(identity.get('migration'))!=entry['requires_migration_receipt']:continue
        if any(file_digest(directory.parent/name)!=value for name,value in entry['source_sha256'].items() if name not in catalog['audited_metadata_changes'] and name not in targets):continue
        return entry
    return None
