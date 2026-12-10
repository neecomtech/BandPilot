"""Registered v1 -> v2 copy migration. Never execute or modify source state."""
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import time
import uuid
from .soak_integrity import ownership,copy_frozen,inventory,inspect_copy,read_json,REGISTRY
from .soak_seals import canonical,digest,initialize,write


def normalize(path,max_mb=512):
    """SQLite backup on the WORKING copy includes committed WAL transactions."""
    temporary=path.parent/(path.name+'.normalize-'+uuid.uuid4().hex)
    source=sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=2)
    target=sqlite3.connect(temporary)
    deadline=time.monotonic()+30;page_size=source.execute('PRAGMA page_size').fetchone()[0]
    def progress(status,remaining,total):
        if total*page_size>max_mb*1024*1024 or time.monotonic()>deadline:raise ValueError('SQLite backup exceeds migration bounds')
    try:source.backup(target,pages=128,progress=progress)
    finally:target.close();source.close()
    os.replace(temporary,path)
    for suffix in ('-wal','-shm'):
        sibling=Path(str(path)+suffix)
        if sibling.exists():sibling.unlink()


def migrate_lineage(source,destination,max_mb=512):
    source=Path(source).resolve();destination=Path(destination).resolve()
    if source==destination or destination.is_relative_to(source) or source.is_relative_to(destination):raise ValueError('Migration requires a separate, non-nested destination')
    if destination.exists():raise ValueError('Migration destination must not exist; no artifacts are overwritten')
    stage=destination.parent/(destination.name+'.partial-'+uuid.uuid4().hex[:10])
    # Resolved absolute paths are checked before the final directory move.
    if stage.parent!=destination.parent or not stage.name.startswith(destination.name+'.partial-'):raise ValueError('Invalid migration staging path')
    stage.mkdir(parents=True)
    (stage/'migration-in-progress.json').write_text(canonical(dict(source=str(source),destination=str(destination))),encoding='utf-8')
    try:
        with ownership(source):
            # Migrated v2 sources may already have origin/ and migration.json.
            # Keep those working artifacts and preserve the new parent separately.
            archive_relative='origin'
            if (source/'migration.json').exists() or (source/'origin').exists():archive_relative='migration-origins/'+uuid.uuid4().hex
            origin=stage/archive_relative;origin.mkdir(parents=True)
            original=copy_frozen(source,origin,max_mb)
            for relative in original:
                path=stage/relative;path.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(origin/relative,path)
            # Never open the preserved origin files with SQLite, even read-only:
            # WAL readers may update shared-memory bookkeeping.
            for relative in ('soak.sqlite','workload/session/engine.sqlite','workload/session/account.sqlite','workload/session/journal.sqlite'):
                if (stage/relative).is_file():normalize(stage/relative,max_mb)
            marker=stage/'migration-in-progress.json';marker.unlink()
            before=inspect_copy(stage,deep=True)
            marker.write_text('{}',encoding='utf-8')
            db=sqlite3.connect(stage/'soak.sqlite',isolation_level=None)
            try:
                manifest=json.loads(db.execute('SELECT payload FROM manifest WHERE id=1').fetchone()[0])
                from .soak_adapters import select_adapter
                registry=select_adapter(manifest['identity'])
                if registry is None or before['adapter']!=registry['adapter']:raise ValueError('No registered transition for this source protocol')
                parent_identity=manifest['identity_sha256']
                from .soak_recovery import hashes
                core=dict(adapter=registry['adapter'],from_protocol=registry['from_protocol'],to_protocol=registry['to_protocol'],
                    at_utc=datetime.now(timezone.utc).isoformat(),lineage=manifest['identity']['lineage'],origin_path=str(source),
                    origin_identity_sha256=parent_identity,origin_inventory_sha256=digest(canonical(original)),max_artifact_mb=max_mb,
                    archive_relative=archive_relative,origin_audit=before.get('audit'),
                    inherited=dict(limits=manifest['limits'],revisions=manifest['revisions'],events=before['events'],cursor=before['cursor'],
                        clock=before['clock'],charged_wall_conservative=before['charged_wall_conservative'],charged_cpu_conservative=before['charged_cpu_conservative'],
                        progress_sha256=before.get('progress_sha256'),launches_sha256=before.get('launches_sha256')),
                    target_source_sha256=hashes())
                core_sha=digest(canonical(core))
                manifest['identity'].update(protocol=registry['to_protocol'],source_sha256=hashes(),
                    migration=dict(parent_identity_sha256=parent_identity,receipt_sha256=core_sha,adapter=registry['adapter']))
                manifest['identity_sha256']=digest(canonical(manifest['identity']))
                receipt=dict(core=core,core_sha256=core_sha,target_identity_sha256=manifest['identity_sha256'],origin_inventory=original)
                if registry['from_protocol']=='durable-offline-soak-v2':write(db,'manifest',1,manifest)
                else:
                    db.execute('BEGIN IMMEDIATE')
                    try:
                        db.execute('UPDATE manifest SET payload=? WHERE id=1',(canonical(manifest),))
                        initialize(db);db.execute('COMMIT')
                    except BaseException:db.execute('ROLLBACK');raise
                (stage/'migration.json').write_text(json.dumps(receipt,indent=2),encoding='utf-8')
            finally:db.close()
            marker.unlink()
            after=inspect_copy(stage,deep=True)
            for key in ('lineage','cursor','clock','events','charged_wall_conservative','charged_cpu_conservative','account','progress_sha256','launches_sha256'):
                if before.get(key)!=after.get(key):raise ValueError('Migration changed inherited state: '+key)
            if inventory(source,max_mb)!=original:raise ValueError('Original artifacts changed during migration')
            proof=dict(status='passed',live_enabled=False,adapter=registry['adapter'],before=before,after=after,
                origin_bytes_preserved=True,source_inventory_sha256=digest(canonical(original)))
            (stage/'MIGRATION_REPORT.json').write_text(json.dumps(proof,indent=2),encoding='utf-8')
            (stage/'MIGRATION_REPORT.md').write_text('# Durable soak migration\n\nPassed registered '+registry['adapter']+'. Live disabled. No credentials, network calls, fills or clock advancement.\n\nOriginal artifacts are in '+archive_relative+'/. Budget charges, revision/launch ancestry, prior audit and pending state are unchanged. See migration.json and MIGRATION_REPORT.json.\n',encoding='utf-8')
            # Working ownership files are new coordination state, not copied locks.
            (stage/'worker.lock').write_bytes(b'0')
            if (stage/'workload'/'session').is_dir():(stage/'workload'/'session'/'worker.lock').write_bytes(b'0')
            if destination.exists():raise ValueError('Destination appeared during migration')
            os.rename(stage,destination)
            return dict(status='passed',destination=str(destination),lineage=after['lineage'],adapter=registry['adapter'],
                original_preserved=True,live_enabled=False,report=str(destination/'MIGRATION_REPORT.json'))
    except BaseException as exc:
        if stage.exists():
            (stage/'migration-in-progress.json').write_text(canonical(dict(status='failed',reason=type(exc).__name__+': '+str(exc))),encoding='utf-8')
        raise
