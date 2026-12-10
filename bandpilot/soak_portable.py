"""Bounded portable lineage bundles. Archives contain data, never executable adapters."""
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sqlite3
import struct
import tempfile
import time
import unicodedata
import uuid
import zipfile
from .soak_integrity import ownership,copy_frozen,inventory,inspect_copy,file_hash,Unsupported,MIB
from .soak_seals import canonical,digest

FORMAT='bandpilot-lineage-bundle-v1'
FACTS=('protocol','identity_sha256','lineage','cursor','clock','events','complete',
    'charged_wall_conservative','charged_cpu_conservative','account','engine_session','unapplied_fills',
    'recovery_required','progress_sha256','launches_sha256','audit')

def facts(report):return {key:report.get(key) for key in FACTS}

def safe_name(name):
    if not isinstance(name,str) or not name or len(name.encode('utf-8'))>1024 or name.startswith('/') or '\\' in name or ':' in name or unicodedata.normalize('NFC',name)!=name:
        raise ValueError('Unsafe/nonportable archive name')
    parts=name.split('/')
    reserved={'CON','PRN','AUX','NUL'}|{f'{kind}{n}' for kind in ('COM','LPT') for n in range(1,10)}
    if any(p in ('','.','..') or p.endswith((' ','.')) or any(ord(c)<32 or c in '<>"|?*' for c in p) or unicodedata.normalize('NFKC',p.split('.')[0].rstrip(' .')).upper() in reserved for p in parts):
        raise ValueError('Unsafe/nonportable archive component')
    return name

def checked_bounds(max_mb):
    if type(max_mb) is not int or not 1<=max_mb<=8192:raise ValueError('Artifact MiB bound must be in 1..8192')

def central_directory_bounds(path):
    """Bound ZIP metadata before ZipFile allocates its member list."""
    size=path.stat().st_size
    with path.open('rb') as stream:
        stream.seek(max(0,size-65557));tail=stream.read(65557)
        at=tail.rfind(b'PK\x05\x06')
        if at<0 or len(tail)-at<22:raise ValueError('ZIP end record missing')
        _,disk,start,on_disk,total,cd_size,offset,comment=struct.unpack('<4s4H2LH',tail[at:at+22])
        if at+22+comment!=len(tail) or disk or start or on_disk!=total:raise ValueError('Split/trailing ZIP layout is unsupported')
        absolute=size-len(tail)+at
        locator=b''
        if absolute>=20:stream.seek(absolute-20);locator=stream.read(20)
        has_zip64=locator.startswith(b'PK\x06\x07')
        if total==65535 or cd_size==0xffffffff or offset==0xffffffff or has_zip64:
            if not has_zip64:raise ValueError('ZIP64 locator missing')
            magic,disk,record,total_disks=struct.unpack('<4sLQL',locator)
            if magic!=b'PK\x06\x07' or disk or total_disks!=1 or record+56!=absolute-20:raise ValueError('Invalid ZIP64 locator')
            stream.seek(record);header=stream.read(56)
            if len(header)!=56:raise ValueError('ZIP64 record truncated')
            magic,length,_,_,disk,start,on_disk,total,cd_size,offset=struct.unpack('<4sQ2H2L4Q',header)
            if magic!=b'PK\x06\x06' or length!=44 or disk or start or on_disk!=total:raise ValueError('Unsupported ZIP64 layout')
        if total>20001 or cd_size>32*MIB or offset+cd_size>absolute:raise ValueError('ZIP central directory exceeds bounds')
        # Do not trust the footer count: scan fixed-size headers without creating
        # ZipInfo objects, and bound the actual count before invoking ZipFile.
        stream.seek(offset);consumed=actual=0
        while consumed<cd_size:
            header=stream.read(46)
            if len(header)!=46 or header[:4]!=b'PK\x01\x02':raise ValueError('Unsupported central directory layout')
            name_size,extra_size,comment_size=struct.unpack('<3H',header[28:34])
            consumed+=46+name_size+extra_size+comment_size;actual+=1
            if actual>20001 or name_size>1024 or consumed>cd_size:raise ValueError('Actual ZIP central directory exceeds bounds')
            stream.seek(name_size+extra_size+comment_size,1)
        if actual!=total:raise ValueError('ZIP central directory count mismatch')

def export_lineage(directory,output,max_mb=512):
    checked_bounds(max_mb);source=Path(directory).resolve();output=Path(output).resolve()
    checksum=Path(str(output)+'.sha256')
    if output.is_relative_to(source) or output.exists() or checksum.exists():raise ValueError('Export requires a fresh file outside the source lineage')
    output.parent.mkdir(parents=True,exist_ok=True)
    temporary=output.parent/(output.name+'.partial-'+uuid.uuid4().hex[:10])
    with ownership(source),tempfile.TemporaryDirectory(prefix='bandpilot-export-') as folder:
        root=Path(folder);raw=root/'raw';raw.mkdir();items=copy_frozen(source,raw,max_mb)
        analysis=root/'analysis';analysis.mkdir();copy_frozen(raw,analysis,max_mb)
        proof=inspect_copy(analysis,deep=True)
        names=set()
        for relative in items:
            name=safe_name('artifacts/'+relative)
            if name.casefold() in names:raise ValueError('Case-ambiguous artifact names are not portable')
            names.add(name.casefold())
        core=dict(format=FORMAT,created_at_utc=datetime.now(timezone.utc).isoformat(),
            artifact_inventory=items,artifact_inventory_sha256=digest(canonical(items)),facts=facts(proof))
        envelope=dict(core=core,sha256=digest(canonical(core)))
        manifest=canonical(envelope).encode('utf-8')
        if len(manifest)>32*MIB:raise ValueError('Bundle manifest exceeds read budget')
        with zipfile.ZipFile(temporary,'w',compression=zipfile.ZIP_DEFLATED,allowZip64=True) as archive:
            archive.writestr('bundle.json',manifest)
            for relative in sorted(items):
                info=zipfile.ZipInfo('artifacts/'+relative,date_time=(1980,1,1,0,0,0))
                info.compress_type=zipfile.ZIP_DEFLATED;info.external_attr=(stat.S_IFREG|0o600)<<16
                with (raw/relative).open('rb') as stream,archive.open(info,'w',force_zip64=True) as target:
                    shutil.copyfileobj(stream,target,65536)
        result=verify_package(temporary,max_mb=max_mb)
        if result['status']!='passed':raise ValueError('Export round-trip verification failed: '+result.get('reason',''))
        if inventory(source,max_mb)!=items:raise ValueError('Source changed during export')
        package_sha=file_hash(temporary)
        if output.exists() or checksum.exists():raise ValueError('Export destination appeared during packaging')
        os.rename(temporary,output)
        with checksum.open('x',encoding='ascii') as stream:stream.write(package_sha+'  '+output.name+'\n')
    return dict(status='passed',format=FORMAT,package=str(output),package_sha256=package_sha,
        manifest_sha256=envelope['sha256'],artifacts=len(items),lineage=proof['lineage'],live_enabled=False)

def _verify(archive_path,max_mb,expected_sha256,restore_directory):
    checked_bounds(max_mb);archive_path=Path(archive_path).resolve()
    if archive_path.stat().st_size>(max_mb+32)*MIB:raise ValueError('Compressed archive exceeds input bound')
    central_directory_bounds(archive_path)
    package_sha=file_hash(archive_path)
    if expected_sha256 is not None:
        if not re.fullmatch('[0-9a-fA-F]{64}',expected_sha256) or package_sha!=expected_sha256.lower():raise ValueError('External package SHA256 mismatch')
    destination=Path(restore_directory).resolve() if restore_directory is not None else None
    if destination is not None and (destination.exists() or archive_path.is_relative_to(destination)):
        raise ValueError('Restore requires a fresh directory separate from the package')
    deadline=time.monotonic()+60
    with tempfile.TemporaryDirectory(prefix='bandpilot-verify-') as folder,zipfile.ZipFile(archive_path) as archive:
        infos=archive.infolist()
        if len(infos)>20001:raise ValueError('Archive member limit exceeded')
        names={};total=0
        for info in infos:
            safe_name(info.filename);folded=info.filename.casefold()
            kind=stat.S_IFMT(info.external_attr>>16)
            if folded in names or info.is_dir() or kind not in (0,stat.S_IFREG) or info.flag_bits&1:
                raise ValueError('Duplicate, linked, directory or encrypted archive member')
            if info.compress_type not in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED):raise ValueError('Unsupported archive compression')
            if info.filename!='bundle.json' and not info.filename.startswith('artifacts/'):raise ValueError('Unknown archive member')
            if info.filename=='bundle.json' and info.file_size>32*MIB:raise ValueError('Bundle manifest exceeds read budget')
            total+=info.file_size
            if total>(max_mb+32)*MIB:raise ValueError('Expanded archive exceeds bounds')
            names[folded]=info
        manifest_info=next((i for i in infos if i.filename=='bundle.json'),None)
        if manifest_info is None:raise ValueError('Bundle manifest missing')
        document=json.loads(archive.read(manifest_info))
        if set(document)!= {'core','sha256'} or document['sha256']!=digest(canonical(document['core'])):raise ValueError('Bundle manifest checksum mismatch')
        core=document['core']
        if core['format']!=FORMAT:raise ValueError('Unknown portable bundle version')
        items=core['artifact_inventory']
        if not isinstance(items,dict) or len(items)>20000 or digest(canonical(items))!=core['artifact_inventory_sha256']:
            raise ValueError('Bundle artifact inventory mismatch')
        expected={'bundle.json'};size=0
        for relative,entry in items.items():
            safe_name(relative)
            if Path(relative).name=='worker.lock':raise ValueError('Ownership locks must not be packaged')
            expected.add('artifacts/'+relative)
            if type(entry['bytes']) is not int or entry['bytes']<0 or not re.fullmatch('[0-9a-f]{64}',entry['sha256']):raise ValueError('Invalid artifact digest/size')
            size+=entry['bytes']
        if size>max_mb*MIB or expected!={i.filename for i in infos}:raise ValueError('Archive inventory/member set mismatch or size bound exceeded')
        raw=(Path(folder)/'raw').resolve();raw.mkdir()
        for relative,entry in items.items():
            path=raw/relative
            if not path.resolve().is_relative_to(raw):raise ValueError('Extraction escapes snapshot')
            path.parent.mkdir(parents=True,exist_ok=True);written=0
            import hashlib
            checksum=hashlib.sha256()
            info=names[('artifacts/'+relative).casefold()]
            if info.file_size!=entry['bytes']:raise ValueError('Declared artifact size mismatch')
            with archive.open(info) as stream,path.open('xb') as target:
                while True:
                    if time.monotonic()>deadline:raise ValueError('Portable verification progress deadline exceeded')
                    block=stream.read(65536)
                    if not block:break
                    written+=len(block)
                    if written>entry['bytes']:raise ValueError('Expanded artifact exceeds declared size')
                    checksum.update(block);target.write(block)
            if written!=entry['bytes'] or checksum.hexdigest()!=entry['sha256']:raise ValueError('Artifact SHA256 mismatch: '+relative)
        analysis=Path(folder)/'analysis';analysis.mkdir();copy_frozen(raw,analysis,max_mb)
        proof=inspect_copy(analysis,deep=True)
        if facts(proof)!=core['facts']:raise ValueError('Portable semantic/budget facts changed')
        if file_hash(archive_path)!=package_sha:raise ValueError('Archive changed during verification')
        restored=None
        if destination is not None:
            stage=destination.parent/(destination.name+'.partial-'+uuid.uuid4().hex[:10])
            if stage.parent!=destination.parent or destination.exists():raise ValueError('Unsafe restore staging path')
            stage.mkdir(parents=True)
            marker=stage/'portable-in-progress.json';marker.write_text('{}',encoding='utf-8')
            try:
                for relative in items:
                    path=stage/relative;path.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(raw/relative,path)
                (stage/'worker.lock').write_bytes(b'0')
                if (stage/'workload/session').is_dir():(stage/'workload/session/worker.lock').write_bytes(b'0')
                receipt=stage/'.portable-imports'/(uuid.uuid4().hex+'.json');receipt.parent.mkdir(exist_ok=True)
                receipt.write_text(canonical(dict(format=FORMAT,package_sha256=package_sha,manifest_sha256=document['sha256'],facts=core['facts'])),encoding='utf-8')
                if any(file_hash(stage/relative)!=entry['sha256'] for relative,entry in items.items()):raise ValueError('Restored artifact copy changed')
                marker.unlink()
                if destination.exists():raise ValueError('Restore destination appeared during verification')
                os.rename(stage,destination);restored=str(destination)
            except BaseException:
                marker.write_text('{"status":"failed"}',encoding='utf-8');raise
    return dict(status='passed',format=FORMAT,package_sha256=package_sha,external_digest_verified=expected_sha256 is not None,
        manifest_sha256=document['sha256'],artifacts=len(items),facts=core['facts'],resume_compatible=proof['resume_compatible'],
        adapter=proof['adapter'],restored_directory=restored,live_enabled=False)

def verify_package(archive,max_mb=512,expected_sha256=None,restore_directory=None):
    try:return _verify(archive,max_mb,expected_sha256,restore_directory)
    except Unsupported as exc:return dict(status='blocked',reason=str(exc),live_enabled=False)
    except (OSError,ValueError,KeyError,TypeError,IndexError,zipfile.BadZipFile,RuntimeError,sqlite3.Error,ArithmeticError,struct.error) as exc:
        return dict(status='failed',reason=str(exc),live_enabled=False)
