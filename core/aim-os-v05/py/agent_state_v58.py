"""Run ownership and maintenance locks. Never infer liveness from a reusable PID."""
from __future__ import annotations
import contextlib, fcntl, json, os, re, tempfile, time
from pathlib import Path

TERMINAL = {'succeeded','failed','cancelled','interrupted'}


def state_root(value):
    path=Path(value)
    if not path.is_absolute() or path.resolve()==Path('/') or path.is_symlink():
        raise ValueError('Workbench state must use an absolute, dedicated, nonsymlink directory')
    return path.resolve()


def run_id(value):
    if not isinstance(value,str) or not re.fullmatch('[0-9a-f]{32}',value):
        raise ValueError('Invalid run ID')
    return value


def atomic(path, value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix='.'+path.name+'.',dir=path.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf8') as stream:
            json.dump(value,stream,ensure_ascii=False);stream.flush();os.fsync(stream.fileno())
        os.replace(tmp,path)
        directory=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_CLOEXEC)
        try:os.fsync(directory)
        finally:os.close(directory)
    finally:Path(tmp).unlink(missing_ok=True)


@contextlib.contextmanager
def barrier(root,exclusive=False,blocking=True):
    """Stable lock outside the replaceable state tree; safe across restore."""
    root=state_root(root);root.parent.mkdir(parents=True,exist_ok=True)
    path=root.parent/(root.name+'.state.lock')
    fd=os.open(path,os.O_CREAT|os.O_RDWR|os.O_CLOEXEC,0o600)
    try:
        try:fcntl.flock(fd,(fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)|(0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:raise ValueError('Workbench maintenance or an active run prevents this operation')
        yield
    finally:os.close(fd)


class RunStore:
    def __init__(self,root):self.root=state_root(root);self.runs=self.root/'runs'
    def path(self,id):return self.runs/(run_id(id)+'.json')
    def cancelled(self,id):return (self.runs/(run_id(id)+'.cancel')).exists()
    @contextlib.contextmanager
    def lease(self,id,blocking=False):
        self.runs.mkdir(parents=True,exist_ok=True);self.root.chmod(0o700);self.runs.chmod(0o700)
        fd=os.open(self.runs/(run_id(id)+'.lease'),os.O_CREAT|os.O_RDWR|os.O_CLOEXEC,0o600)
        try:
            try:fcntl.flock(fd,fcntl.LOCK_EX|(0 if blocking else fcntl.LOCK_NB))
            except BlockingIOError:raise ValueError('Run is active')
            yield
        finally:os.close(fd)
    def reconcile(self,id):
        """Mark only v58-owned orphan records; legacy running tasks stay explicit."""
        path=self.path(id);row=json.loads(path.read_text())
        if row.get('state')!='running':return row
        if row.get('lifecycle_version',0)<58:
            return {**row,'liveness':'legacy-unverified'}
        try:
            with self.lease(id):
                row=json.loads(path.read_text())
                if row.get('state')=='running':
                    row.update(state='interrupted',updated=time.time(),error='Runner ownership lease was released before completion; no automatic replay performed')
                    atomic(path,row)
                    atomic(self.runs/(run_id(id)+'.cancel'),{'id':id,'reason':'orphaned-run','requested':time.time()})
        except ValueError as exc:
            if str(exc)!='Run is active':raise
        return row
    def cancel(self,id):
        with barrier(self.root):
            row=self.reconcile(id)
            if row.get('state')!='running':return {'id':id,'requested':False,'state':row.get('state')}
            atomic(self.runs/(run_id(id)+'.cancel'),{'id':id,'requested':time.time()})
            return {'id':id,'requested':True,'state':'cancelling'}
    def reconcile_all(self):
        result={'interrupted':0,'active':0,'legacy_unverified':0,'corrupt':0}
        if not self.runs.exists():return result
        with barrier(self.root):
            for path in self.runs.glob('*.json'):
                if not re.fullmatch('[0-9a-f]{32}',path.stem):continue
                try:
                    before=json.loads(path.read_text())
                    if before.get('state')!='running':continue
                    row=self.reconcile(path.stem)
                    key='interrupted' if row.get('state')=='interrupted' else 'legacy_unverified' if row.get('liveness')=='legacy-unverified' else 'active'
                    result[key]+=1
                except (OSError,ValueError):result['corrupt']+=1
        return result
    def list(self,limit=50):
        if not self.runs.exists():return []
        with barrier(self.root):
            result=[]
            for path in sorted(self.runs.glob('*.json'),key=lambda p:p.stat().st_mtime,reverse=True):
                if not re.fullmatch('[0-9a-f]{32}',path.stem):continue
                try:
                    row=self.reconcile(path.stem)
                    if self.cancelled(path.stem) and row.get('state')=='running':row={**row,'state':'cancelling'}
                    result.append({k:v for k,v in row.items() if k!='messages'})
                except (OSError,ValueError) as exc:
                    result.append({'id':path.stem,'state':'corrupt','error':str(exc)[:400]})
                if len(result)>=limit:break
            return result
