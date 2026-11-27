"""Daemonless public Ollama/OCI storage. Downloading never starts an inference engine."""
from __future__ import annotations
import fcntl, hashlib, json, os, re, shutil, tempfile, urllib.request
from pathlib import Path
try:from .role_policy_v59 import atomic
except ImportError:from role_policy_v59 import atomic
ROOT=Path('/var/lib/aim-os/models/ollama')

def parts(name):
    if not isinstance(name,str) or not re.fullmatch(r'(?:[A-Za-z0-9_-]+/)?[A-Za-z0-9_.-]+(?::[A-Za-z0-9_.-]+)?',name):
        raise ValueError('Use a public Ollama model name: [namespace/]model[:tag]')
    base,tag=name.rsplit(':',1) if ':' in name else (name,'latest')
    namespace,model=base.split('/',1) if '/' in base else ('library',base)
    if any(x in {'.','..'} for x in (namespace,model,tag)):raise ValueError('Invalid model name')
    return namespace,model,tag

def manifest(name):return ROOT/'manifests'/'registry.ollama.ai'/Path(*parts(name))

def digest_file(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda:stream.read(8*1024**2),b''):h.update(chunk)
    return h.hexdigest()

def pull(name, opener=None):
    opener=opener or urllib.request.urlopen
    namespace,model,tag=parts(name);url=f'https://registry.ollama.ai/v2/{namespace}/{model}'
    ROOT.mkdir(parents=True,exist_ok=True);ROOT.chmod(0o755)
    with (ROOT/'.store.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        request=urllib.request.Request(url+'/manifests/'+tag,headers={'Accept':'application/vnd.docker.distribution.manifest.v2+json'})
        with opener(request,timeout=60) as response:
            raw=response.read(2*1024**2+1)
        if len(raw)>2*1024**2:raise ValueError('Registry manifest exceeds limit')
        data=json.loads(raw);layers=[data.get('config',{}),*data.get('layers',[])]
        if not layers or len(layers)>128:raise ValueError('Invalid model manifest')
        blobs=ROOT/'blobs';blobs.mkdir(exist_ok=True);blobs.chmod(0o755)
        for layer in layers:
            digest=layer.get('digest','');size=layer.get('size')
            if not re.fullmatch(r'sha256:[0-9a-f]{64}',digest) or type(size) is not int or size<=0:
                raise ValueError('Manifest requires SHA-256 and positive size for every blob')
            target=blobs/digest.replace(':','-')
            if target.is_file() and target.stat().st_size==size and digest_file(target)==digest[7:]:continue
            if shutil.disk_usage(blobs).free<size+256*1024**2:raise ValueError('Insufficient space for model blob')
            # A deterministic partial file allows an interrupted transfer to resume.
            partial=blobs/('.'+target.name+'.part')
            if partial.is_symlink():raise ValueError('Invalid model-store partial symlink')
            offset=partial.stat().st_size if partial.is_file() else 0
            if offset>=size:partial.unlink(missing_ok=True);offset=0
            headers={'Range':f'bytes={offset}-'} if offset else {}
            with opener(urllib.request.Request(url+'/blobs/'+digest,headers=headers),timeout=120) as response:
                resume=offset and response.status==206 and response.headers.get('Content-Range','').startswith(f'bytes {offset}-')
                total=offset if resume else 0
                flags=os.O_WRONLY|os.O_CREAT|os.O_NOFOLLOW|(os.O_APPEND if resume else os.O_TRUNC)
                with os.fdopen(os.open(partial,flags,0o644),'ab' if resume else 'wb') as stream:
                    while True:
                        chunk=response.read(8*1024**2)
                        if not chunk:break
                        total+=len(chunk)
                        if total>size:raise ValueError('Registry blob exceeds declared size')
                        stream.write(chunk)
                    stream.flush();os.fsync(stream.fileno())
            if total!=size or digest_file(partial)!=digest[7:]:
                partial.unlink(missing_ok=True);raise ValueError('Model blob failed size/SHA-256 verification')
            partial.replace(target);target.chmod(0o644)
        primary=[blobs/l['digest'].replace(':','-') for l in data.get('layers',[]) if 'image.model' in str(l.get('mediaType'))]
        def gguf(path):
            with path.open('rb') as stream:return stream.read(4)==b'GGUF'
        if not primary or any(not gguf(p) for p in primary):
            raise ValueError('This model has no compatible GGUF model layer')
        destination=manifest(name);destination.parent.mkdir(parents=True,exist_ok=True)
        for directory in [destination.parent,*destination.parent.parents]:
            directory.chmod(0o755)
            if directory==ROOT:break
        atomic(destination,data)
    return {'installed':True,'model':name,'runtime':'ollama','daemonless':True,'cluster_bridge_ready':True}

def remove(name):
    # Blobs are content addressed and may be shared; keep them until explicit GC.
    path=manifest(name);existed=path.is_file();path.unlink(missing_ok=True)
    return {'deleted':True,'existed':existed,'model':name,'shared_blobs_preserved':True}

def inventory():
    out=[];base=ROOT/'manifests'/'registry.ollama.ai'
    for path in base.glob('*/*/*'):
        try:
            if not path.is_file() or path.is_symlink():continue
            ns,model,tag=path.relative_to(base).parts
            raw=path.read_bytes();data=json.loads(raw);layers=data.get('layers')
            if not isinstance(layers,list) or not layers or any(not isinstance(x,dict) or type(x.get('size')) is not int or x['size']<=0 for x in layers):continue
            size=sum(x['size'] for x in layers)
            out.append({'name':('' if ns=='library' else ns+'/')+model+':'+tag,'size':size,
                        'digest':hashlib.sha256(raw).hexdigest(),'modified_at':path.stat().st_mtime,'details':{}})
        except (ValueError,OSError,TypeError,AttributeError):continue
    return out
