"""Bounded, resumable content-addressed worker model cache."""
from __future__ import annotations
import asyncio, fcntl, hashlib, json, os, re, shutil, time
from pathlib import Path
from fastapi import HTTPException
from . import role_policy_v59 as policy

def active_digests():
    result=set()
    for p in (Path('/var/lib/aim-mesh/execution-owner-v56.json'),Path('/var/cache/aim-os/execution-v06.json')):
        try:
            data=json.loads(p.read_text())
            if p.name=='execution-v06.json' or float(data.get('expires_at',0))>time.time() or data.get('running'):
                digest=str(data.get('artifact_sha256','')) or Path(str(data.get('model_path',''))).stem
                if re.fullmatch('[0-9a-f]{64}',digest):result.add(digest)
        except FileNotFoundError:pass
        except (OSError,ValueError,TypeError):raise ValueError('Cache ownership is unreadable; eviction refused')
    return result

def make_room(root, expected, digest):
    data=policy.load()
    if not data:return
    limit=data['limits']['cache_bytes'];root.mkdir(parents=True,exist_ok=True)
    if expected>limit:raise ValueError('Model exceeds configured worker cache limit')
    pinned=set(data.get('pinned_models',[]))|active_digests()|{digest}
    with (root/'.cache.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        entries=[p for p in root.iterdir() if p.is_file() and not p.is_symlink() and (p.suffix=='.gguf' or p.name.endswith('.part'))]
        # The target's partial bytes will be reused, not added to a second copy.
        total=sum(p.stat().st_size for p in entries if p.name not in {digest+'.gguf','.'+digest+'.part'})
        candidates=sorted((p for p in entries if p.stem not in pinned and p.name.lstrip('.').removesuffix('.part') not in pinned),key=lambda p:p.stat().st_mtime)
        for p in candidates:
            if total+expected<=limit:break
            size=p.stat().st_size;p.unlink();total-=size
        if total+expected>limit:raise ValueError('Cache capacity is pinned or in use; unpin models or increase the limit')
        partial=root/('.'+digest+'.part');offset=partial.stat().st_size if partial.is_file() else 0
        if shutil.disk_usage(root).free<max(0,expected-offset)+64*1024**2:raise ValueError('Insufficient free disk space for staged model')

async def stage(request,lease,target,guard):
    digest=target.stem;claims=lease.get('claims') or {};expected=claims.get('size')
    if claims.get('sha256')!=digest or type(expected) is not int or expected<=0:raise HTTPException(409,'Invalid signed artifact identity/size')
    async with guard:
        if target.is_symlink():raise HTTPException(409,'Invalid cache target symlink')
        if target.is_file() and target.stat().st_size==expected:
            from .node_control_v05 import _verified_digest
            if await asyncio.to_thread(_verified_digest,target)==digest:
                os.utime(target,None);return {'staged':True,'cached':True,'sha256':digest,'size':expected,'path':str(target)}
            target.unlink()
        partial=target.parent/('.'+digest+'.part')
        if partial.is_symlink():raise HTTPException(409,'Invalid cache partial file')
        try:offset=int(request.headers.get('X-AIM-Artifact-Offset','0'))
        except ValueError:raise HTTPException(400,'Invalid artifact offset')
        if offset<0 or offset>=expected:raise HTTPException(400,'Artifact offset is out of range')
        actual=partial.stat().st_size if partial.is_file() else 0
        if offset and actual!=offset:raise HTTPException(409,'Partial cache changed; retry from reported offset')
        # Reject a bad resume before evicting unrelated usable model files.
        try:await asyncio.to_thread(make_room,target.parent,expected,digest)
        except ValueError as exc:raise HTTPException(507,str(exc))
        h=hashlib.sha256();total=offset
        if offset:
            def prefix_hash():
                value=hashlib.sha256()
                with partial.open('rb') as stream:
                    for chunk in iter(lambda:stream.read(8*1024**2),b''):value.update(chunk)
                return value
            h=await asyncio.to_thread(prefix_hash)
        try:
            flags=os.O_WRONLY|os.O_CREAT|os.O_NOFOLLOW|(os.O_APPEND if offset else os.O_TRUNC)
            with os.fdopen(os.open(partial,flags,0o600),'ab' if offset else 'wb') as stream:
                async for chunk in request.stream():
                    total+=len(chunk)
                    if total>expected:
                        stream.close();partial.unlink(missing_ok=True)
                        raise HTTPException(413,'Model exceeded signed size')
                    await asyncio.to_thread(stream.write,chunk);h.update(chunk)
                await asyncio.to_thread(stream.flush);await asyncio.to_thread(os.fsync,stream.fileno())
            if total!=expected:raise HTTPException(409,'Incomplete model; retry from cached partial offset')
            if h.hexdigest()!=digest:
                partial.unlink(missing_ok=True);raise HTTPException(409,'Model failed SHA-256 verification')
            partial.replace(target);target.chmod(0o644)
            return {'staged':True,'cached':False,'sha256':digest,'size':total,'path':str(target),'resumed_bytes':offset,'transport':'coordinator-worker-mtls'}
        except (OSError,HTTPException,asyncio.CancelledError):
            # Retain bounded partials for retry; final objects require full verification.
            raise
