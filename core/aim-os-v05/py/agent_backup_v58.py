"""Consistent workbench snapshots and validated, reversible state replacement."""
from __future__ import annotations
import contextlib, hashlib, json, os, re, shutil, sqlite3, tempfile, time, uuid, zipfile
from pathlib import Path, PurePosixPath
try:
    from .agent_state_v58 import RunStore, TERMINAL, barrier, atomic
except ImportError:
    from agent_state_v58 import RunStore, TERMINAL, barrier, atomic

SCHEMA='aim.agent-backup.v58'
MAX_BYTES=4*1024**3
MAX_FILES=100000
RUN_FILE=re.compile(r'runs/([0-9a-f]{32})(?:-step[0-9]+-[0-9a-f]{8})?\.json')


def digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024**2),b''):h.update(chunk)
    return h.hexdigest()


def outside_state(path,root):
    path=Path(path)
    if not path.is_absolute():raise ValueError('Use an absolute archive path')
    resolved=path.resolve();root=Path(root).resolve()
    if resolved==root or root in resolved.parents:raise ValueError('Archive path must be outside the workbench state directory')
    return path


def verify_db(path):
    with contextlib.closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
        if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('Memory database integrity check failed')
        columns=[r[1] for r in db.execute('PRAGMA table_info(facts)')]
        if columns!=['namespace','key','value','updated']:raise ValueError('Memory database has an unsupported schema')


def create(root,destination):
    root=Path(root);destination=outside_state(destination,root)
    destination.parent.mkdir(parents=True,exist_ok=True)
    if destination.exists():raise FileExistsError('Backup destination already exists')
    excluded=[]
    with tempfile.TemporaryDirectory(prefix='.aim-agent-backup-',dir=destination.parent) as temporary:
        stage=Path(temporary);data=stage/'data';data.mkdir(mode=0o700)
        with barrier(root):
            dbpath=root/'memory.sqlite3'
            if dbpath.exists():
                with contextlib.closing(sqlite3.connect(dbpath.as_uri()+'?mode=ro',uri=True)) as source:
                    with contextlib.closing(sqlite3.connect(data/'memory.sqlite3')) as target:
                        source.backup(target)
                        # Finalize snapshot as a standalone DB; no WAL sidecars required.
                        target.execute('PRAGMA journal_mode=DELETE')
                verify_db(data/'memory.sqlite3')
            store=RunStore(root)
            for record in sorted(store.runs.glob('*.json')) if store.runs.exists() else []:
                if not re.fullmatch('[0-9a-f]{32}',record.stem):continue
                row=store.reconcile(record.stem)
                if row.get('state') not in TERMINAL:excluded.append(record.stem);continue
                try:
                    with store.lease(record.stem):
                        row=json.loads(record.read_text())
                        if row.get('state') not in TERMINAL:excluded.append(record.stem);continue
                        for file in [record,*sorted(store.runs.glob(record.stem+'-step*.json'))]:
                            name='runs/'+file.name
                            if not RUN_FILE.fullmatch(name) or file.is_symlink():raise ValueError('Unsupported run evidence path')
                            target=data/name;target.parent.mkdir(exist_ok=True);shutil.copyfile(file,target);target.chmod(0o600)
                except ValueError as exc:
                    if str(exc)!='Run is active':raise
                    excluded.append(record.stem)
        files={};total=0
        for file in sorted(data.rglob('*')):
            if not file.is_file():continue
            total+=file.stat().st_size
            if total>MAX_BYTES or len(files)>=MAX_FILES:raise ValueError('Snapshot exceeds size/file limits')
            files[str(file.relative_to(data))]={'bytes':file.stat().st_size,'sha256':digest(file)}
        manifest={'schema':SCHEMA,'created':time.time(),'files':files,'excluded_active_runs':excluded,'scope':'host-local-workbench-memory-and-terminal-run-evidence'}
        archive=stage/'snapshot.zip'
        with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as z:
            z.writestr('backup-manifest.json',json.dumps(manifest,sort_keys=True))
            for name in files:z.write(data/name,name)
        archive.chmod(0o600)
        with archive.open('rb') as f:os.fsync(f.fileno())
        # A hard link publishes without replacing a concurrently-created target.
        os.link(archive,destination)
        parent=os.open(destination.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_CLOEXEC)
        try:os.fsync(parent)
        finally:os.close(parent)
    return {'path':str(destination),'sha256':digest(destination),'files':len(files),'bytes':total,'excluded_active_runs':excluded}


def unpack(source,stage):
    """Validate all names and sizes before extraction; verify bytes before swap."""
    with zipfile.ZipFile(source) as z:
        entries=z.infolist();names=[e.filename for e in entries]
        if len(entries)>MAX_FILES+1 or len(names)!=len(set(names)):raise ValueError('Backup has too many files or duplicate paths')
        if names.count('backup-manifest.json')!=1:raise ValueError('Backup manifest is missing')
        manifest_info=z.getinfo('backup-manifest.json')
        if manifest_info.file_size>32*1024**2:raise ValueError('Backup manifest is oversized')
        manifest=json.loads(z.read(manifest_info))
        if not isinstance(manifest,dict) or manifest.get('schema')!=SCHEMA or not isinstance(manifest.get('files'),dict):raise ValueError('Unsupported backup schema')
        if isinstance(manifest.get('created'),bool) or not isinstance(manifest.get('created'),(int,float)) or not 0<=manifest['created']<10**12:raise ValueError('Invalid backup creation time')
        files=manifest['files']
        if set(names)!=set(files)|{'backup-manifest.json'}:raise ValueError('Backup contains undeclared or missing files')
        total=0
        for entry in entries:
            name=entry.filename;p=PurePosixPath(name)
            if p.is_absolute() or '..' in p.parts or str(p)!=name or '\\' in name or entry.is_dir() or ((entry.external_attr>>16)&0o170000)==0o120000:
                raise ValueError('Backup contains an unsafe path or symlink')
            if name=='backup-manifest.json':continue
            if name!='memory.sqlite3' and not RUN_FILE.fullmatch(name):raise ValueError('Backup contains an unsupported file')
            meta=files[name]
            if not isinstance(meta,dict) or isinstance(meta.get('bytes'),bool) or not isinstance(meta.get('bytes'),int) or meta['bytes']<0 or meta['bytes']!=entry.file_size or not re.fullmatch('[0-9a-f]{64}',str(meta.get('sha256',''))):
                raise ValueError('Backup file metadata is invalid')
            total+=entry.file_size
            if total>MAX_BYTES:raise ValueError('Backup expands beyond the size limit')
        for name,meta in files.items():
            target=stage/name;target.parent.mkdir(parents=True,exist_ok=True)
            with z.open(name) as src,target.open('xb') as dst:
                shutil.copyfileobj(src,dst,1024**2);dst.flush();os.fsync(dst.fileno())
            target.chmod(0o600)
            if digest(target)!=meta['sha256']:raise ValueError('Backup checksum mismatch: '+name)
            if name.startswith('runs/') and re.fullmatch(r'[0-9a-f]{32}\.json',target.name):
                row=json.loads(target.read_text())
                if row.get('id')!=target.stem or row.get('state') not in TERMINAL:raise ValueError('Backup contains a nonterminal or inconsistent run')
        if (stage/'memory.sqlite3').exists():verify_db(stage/'memory.sqlite3')
        return manifest


def verify(root,source):
    root=Path(root);source=outside_state(source,root)
    root.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.aim-agent-verify-',dir=root.parent) as temporary:
        manifest=unpack(source,Path(temporary))
    return {'valid':True,'files':len(manifest['files']),'created':manifest['created'],'sha256':digest(source)}


def restore(root,source,pause=None):
    root=Path(root);source=outside_state(source,root);root.parent.mkdir(parents=True,exist_ok=True)
    previous=root.with_name(root.name+'.pre-restore-'+uuid.uuid4().hex)
    temporary=Path(tempfile.mkdtemp(prefix='.'+root.name+'-restore-',dir=root.parent));temporary.chmod(0o700)
    try:
        manifest=unpack(source,temporary)
        # No waiting on active runs; refuse before stopping the gateway or moving data.
        with barrier(root,exclusive=True,blocking=False):
            store=RunStore(root)
            for path in store.runs.glob('*.json') if store.runs.exists() else []:
                if not re.fullmatch('[0-9a-f]{32}',path.stem):continue
                try:row=store.reconcile(path.stem)
                except (ValueError,OSError):continue  # preserve corrupt old evidence in the recovery tree
                if row.get('state') in {'running','cancelling'}:raise ValueError('Active runs prevent restore')
            receipt={'restored':time.time(),'source_sha256':digest(source),'previous_state':str(previous),'files':len(manifest['files'])}
            atomic(temporary/'restore-receipt.json',receipt)
            for directory in [*sorted((p for p in temporary.rglob('*') if p.is_dir()),reverse=True),temporary]:
                fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_CLOEXEC)
                try:os.fsync(fd)
                finally:os.close(fd)
            guard=pause() if pause else contextlib.nullcontext()
            with guard:
                moved=False
                if root.exists():os.replace(root,previous);moved=True
                try:
                    os.replace(temporary,root)
                    parent=os.open(root.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_CLOEXEC)
                    try:os.fsync(parent)
                    finally:os.close(parent)
                except OSError:
                    if moved and not root.exists():os.replace(previous,root)
                    raise
        return {**receipt,'state_root':str(root)}
    finally:
        if temporary.exists():shutil.rmtree(temporary)
