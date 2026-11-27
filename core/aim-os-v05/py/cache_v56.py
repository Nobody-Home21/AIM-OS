"""Optional coordinator-backed saved-slot cache; no coordinator inference."""
from __future__ import annotations
import asyncio,hashlib,json,os,re,shutil,time,uuid
from pathlib import Path
import httpx
from fastapi import HTTPException,Request
from fastapi.responses import FileResponse
from .privileged_client_v14 import run_helper
from .worker_safety_v56 import atomic
CONFIG=Path('/var/lib/aim-os/kv-cache-v56.json')
WORKER=Path('/var/cache/aim-os/kv')
def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()
def config():
 defaults={'enabled':False,'path':'/var/cache/aim-os/coordinator-kv','max_bytes':8*1024**3,'ttl_seconds':86400}
 try:
  raw=json.loads(CONFIG.read_text())
  if not isinstance(raw,dict):raise ValueError('Invalid cache configuration')
  merged={**defaults,**raw};checked=validate_config(merged)
  uuid=merged.get('filesystem_uuid')
  if uuid is not None:
   if not isinstance(uuid,str) or not re.fullmatch('[A-Za-z0-9-]{1,128}',uuid):raise ValueError('Invalid filesystem identity')
   checked['filesystem_uuid']=uuid
  return checked
 except (OSError,ValueError,TypeError):return defaults
def validate_config(body):
 if not isinstance(body,dict):raise ValueError('Cache configuration must be a JSON object')
 if not isinstance(body.get('enabled'),bool):raise ValueError('enabled must be a boolean')
 p=Path(str(body.get('path') or ''))
 if not p.is_absolute() or str(p)!=str(p.resolve()) or not re.fullmatch(r'/[A-Za-z0-9_./-]+',str(p)):raise ValueError('Use an absolute, canonical path without symlinks or spaces')
 if '..' in p.parts or len(p.parts)<3 or any(p==root or root in p.parents for root in map(Path,['/etc','/usr','/bin','/sbin','/proc','/sys','/dev','/root','/home'])):raise ValueError('Choose a dedicated cache directory on a data drive')
 limit=int(body.get('max_bytes') or 0);ttl=int(body.get('ttl_seconds') or 0)
 if not 64*1024**2<=limit<=16*1024**4 or not 60<=ttl<=30*86400:raise ValueError('Cache quota must be 64 MiB–16 TiB; retention 1 minute–30 days')
 warm=int(body.get('warm_idle_seconds') or 0)
 if not 0<=warm<=300:raise ValueError('Warm worker retention must be 0–300 seconds')
 return {'enabled':body['enabled'],'path':str(p),'max_bytes':limit,'ttl_seconds':ttl,'warm_idle_seconds':warm}
def storage_ready(c):
 root=Path(c['path'])
 if not root.is_dir() or root.is_symlink():return False
 uuid=c.get('filesystem_uuid')
 if uuid:
  dev=Path('/dev/disk/by-uuid')/uuid
  try:return dev.stat().st_rdev==root.stat().st_dev
  except OSError:return False
 return True

class SnapshotCache:
 def __init__(self):self.guard=asyncio.Lock();self.stats={'hits':0,'misses':0,'stored':0,'errors':0,'skipped':0,'restored':0}
 def status(self):
  c=config();root=Path(c['path']);rows=[]
  if root.is_dir():
   for p in root.glob('*.bin'):
    if p.is_file() and not p.is_symlink():rows.append(p.stat().st_size)
  return {**c,'entries':len(rows),'bytes':sum(rows),'stats':dict(self.stats),'storage_only':True,'active_kv_location':'execution-worker','scope':'cluster llama.cpp saved slots','storage_ready':storage_ready(c),'qualification':'requires model/backend cache reuse benchmark','free_bytes':shutil.disk_usage(root).free if root.is_dir() else None}
 def prune(self):
  c=config();root=Path(c['path']);rows=[];total=0
  if not root.is_dir():return
  for p in root.glob('*.bin'):
   if p.is_symlink():continue
   st=p.stat()
   if time.time()-st.st_mtime>c['ttl_seconds']:p.unlink(missing_ok=True);p.with_suffix('.json').unlink(missing_ok=True);continue
   rows.append((st.st_mtime,p,st.st_size));total+=st.st_size
  for _,p,size in sorted(rows):
   if total<=c['max_bytes']:break
   p.unlink(missing_ok=True);p.with_suffix('.json').unlink(missing_ok=True);total-=size
 def lookup(self,scope,compat,messages,options):
  c=config()
  if not c['enabled'] or not storage_ready(c):return None
  self.prune();root=Path(c['path'])
  for end in range(len(messages),0,-1):
   key=digest([scope,compat,messages[:end],options]);path=root/(key+'.bin');meta=path.with_suffix('.json')
   if path.is_file() and not path.is_symlink() and meta.is_file() and not meta.is_symlink():
    try:
     record=json.loads(meta.read_text())
     if path.stat().st_size==record['size'] and re.fullmatch('[0-9a-f]{64}',record['sha256']):
      # Equal-size disk corruption must not be counted as a reusable snapshot.
      h=hashlib.sha256()
      with path.open('rb') as stream:
       for chunk in iter(lambda:stream.read(1024**2),b''):h.update(chunk)
      if h.hexdigest()==record['sha256']:
       os.utime(path,None);self.stats['hits']+=1;return path,record
     self.stats['errors']+=1
    except (OSError,ValueError,KeyError,TypeError):self.stats['errors']+=1
  self.stats['misses']+=1;return None
 async def receive(self,key,stream):
  c=config();root=Path(c['path'])
  if not c['enabled'] or not storage_ready(c):raise ValueError('Configured cache drive is unavailable')
  tmp=root/('.'+uuid.uuid4().hex+'.part');h=hashlib.sha256();size=0
  try:
   with tmp.open('xb') as f:
    tmp.chmod(0o600)
    async for chunk in stream:
     size+=len(chunk)
     if size>min(c['max_bytes'],4*1024**3):raise ValueError('Snapshot exceeds quota or 4 GiB transfer limit')
     await asyncio.to_thread(f.write,chunk);h.update(chunk)
   if not size:raise ValueError('Empty snapshot')
   path=root/(key+'.bin');await asyncio.to_thread(tmp.replace,path)
   await asyncio.to_thread(atomic,path.with_suffix('.json'),{'size':size,'sha256':h.hexdigest()})
   self.stats['stored']+=1;await asyncio.to_thread(self.prune)
  finally:tmp.unlink(missing_ok=True)
def compat_key(artifact,prepared,leader,peers):
 return {'model':artifact['sha256'],'context':prepared.get('context_size'),'runtime':((leader.get('compute') or {}).get('llama_worker') or {}).get('commit'),'topology':[(p.get('node_id'),((p.get('compute') or {}).get('llama_worker') or {}).get('backend'),((p.get('compute') or {}).get('llama_worker') or {}).get('build_fingerprint')) for p in [leader,*peers]],'slot_format':1}
def cache_options(options):return {k:options[k] for k in ('tools','tool_choice','response_format','chat_template_kwargs') if k in options}
async def restore_for_request(fabric,worker,rid,scope,compat,messages,options):
 cache=fabric.app.state.kv_cache_v56
 if not scope:return False
 try:
  async with cache.guard:hit=await asyncio.to_thread(cache.lookup,scope,compat,messages,cache_options(options))
 except (OSError,ValueError):cache.stats['errors']+=1;return False
 if not hit:return False
 from .cluster_fabric_v06 import _issue_fabric_lease,_worker_endpoint
 from .fabric_http import coordinator_worker_client
 path,record=hit;lease=_issue_fabric_lease(fabric.app,operation='kv-upload',target_node_id=str(worker['node_id']),request_id=rid,claims=record,ttl_seconds=3600)
 async def chunks():
  with path.open('rb') as f:
   while chunk:=await asyncio.to_thread(f.read,1024**2):yield chunk
 try:
  async with coordinator_worker_client(timeout=60) as client:
   r=await client.post(_worker_endpoint(worker)+'/aim/v56/node/kv/'+rid,headers={'Authorization':f"Bearer {fabric.app.state.cluster_key}",'X-AIM-Fabric-Lease':lease},content=chunks())
   restored=bool(r.is_success and r.json().get('restored'))
   if restored:cache.stats['restored']+=1
   return restored
 except Exception:cache.stats['errors']+=1;return False
async def collect_for_request(fabric,worker,rid,scope,compat,messages,options,data):
 cache=fabric.app.state.kv_cache_v56
 if not scope or not config()['enabled'] or not data.get('kv_snapshot'):return
 from .cluster_fabric_v06 import _issue_fabric_lease,_worker_endpoint
 from .fabric_http import coordinator_worker_client
 # A tool call or generated continuation is part of the saved prefix.
 choices=data.get('choices') or [];assistant=(choices[0].get('message') or {}) if choices else {}
 prefix=messages+[assistant] if assistant else messages
 key=digest([scope,compat,prefix,cache_options(options)])
 lease=_issue_fabric_lease(fabric.app,operation='kv-read',target_node_id=str(worker['node_id']),request_id=rid,ttl_seconds=3600)
 try:
  async with coordinator_worker_client(timeout=60) as client:
   async with client.stream('GET',_worker_endpoint(worker)+'/aim/v56/node/kv/'+rid,headers={'Authorization':f"Bearer {fabric.app.state.cluster_key}",'X-AIM-Fabric-Lease':lease}) as r:
    if not r.is_success:return
    async with cache.guard:await cache.receive(key,r.aiter_bytes(1024**2))
 except Exception:cache.stats['errors']+=1
async def save_worker_snapshot(client,rid):
 try:
  def budget():
   if not WORKER.is_dir() or WORKER.is_symlink():return False
   rows=[p for p in WORKER.glob('*.bin') if p.is_file() and not p.is_symlink()]
   for p in rows:
    if time.time()-p.stat().st_mtime>900:p.unlink(missing_ok=True)
   total=sum(p.stat().st_size for p in rows if p.exists())
   return total<8*1024**3 and shutil.disk_usage(WORKER).free>4*1024**3+256*1024**2
  if not await asyncio.to_thread(budget):return False
  r=await client.post('http://127.0.0.1:18081/slots/0?action=save',json={'filename':digest(rid)+'.bin'},timeout=20)
  path=WORKER/(digest(rid)+'.bin')
  if path.is_file() and path.stat().st_size>4*1024**3:
   await asyncio.to_thread(path.unlink,missing_ok=True);return False
  return bool(r.is_success and int(r.json().get('n_saved') or 0)>0 and path.is_file())
 except Exception:return False
def install_worker_cache(app):
 from .node_control_v05 import _require_workload_lease
 @app.post('/aim/v56/node/kv/{rid}')
 async def upload(rid:str,request:Request):
  lease=_require_workload_lease(app,request,'kv-upload');owner=(getattr(app.state,'safety_v56',{}) or {}).get('owner') or {}
  if lease.get('request_id')!=rid or owner.get('request_id')!=rid or owner.get('role')!='leader':raise HTTPException(409,'Snapshot upload does not own the execution leader')
  claims=lease.get('claims') or {};expected=claims.get('size');checksum=claims.get('sha256')
  if type(expected) is not int or not 0<expected<=4*1024**3 or not isinstance(checksum,str) or not re.fullmatch('[0-9a-f]{64}',checksum):raise HTTPException(400,'Invalid signed snapshot size or SHA-256')
  WORKER.mkdir(parents=True,exist_ok=True);path=WORKER/(digest(rid)+'.bin');tmp=WORKER/('.'+uuid.uuid4().hex+'.part');size=0;h=hashlib.sha256()
  if expected+256*1024**2>shutil.disk_usage(WORKER).free:raise HTTPException(507,'Worker snapshot storage is full')
  try:
   with tmp.open('xb') as f:
    tmp.chmod(0o600)
    async for chunk in request.stream():
     size+=len(chunk)
     if size>expected:raise HTTPException(413,'Snapshot exceeds signed size')
     await asyncio.to_thread(f.write,chunk);h.update(chunk)
   if size!=expected or h.hexdigest()!=checksum:raise HTTPException(409,'Snapshot integrity check failed')
   state=app.state.safety_v56
   async with state['guard']:
    current=state['owner']
    if current.get('request_id')!=rid or current.get('role')!='leader' or float(current.get('expires_at') or 0)<=time.time() or current.get('cleanup_failed'):raise HTTPException(409,'Snapshot owner expired during transfer')
    # Publish and restore one verified upload while retaining its ownership lock.
    tmp.replace(path)
    async with httpx.AsyncClient(timeout=30,trust_env=False) as client:
     r=await client.post('http://127.0.0.1:18081/slots/0?action=restore',json={'filename':path.name})
     if not r.is_success:return {'restored':False,'reason':'backend rejected saved slot'}
     return {'restored':int(r.json().get('n_restored') or 0)>0}
  finally:tmp.unlink(missing_ok=True)
 @app.get('/aim/v56/node/kv/{rid}')
 async def download(rid:str,request:Request):
  lease=_require_workload_lease(app,request,'kv-read')
  if lease.get('request_id')!=rid:raise HTTPException(409,'Snapshot request mismatch')
  path=WORKER/(digest(rid)+'.bin')
  if not path.is_file() or path.is_symlink():raise HTTPException(404,'Snapshot absent')
  return FileResponse(path,media_type='application/octet-stream',headers={'Cache-Control':'no-store'})
def install_coordinator_cache(app):
 from .control_plane_v05 import _require_admin
 cache=SnapshotCache();app.state.kv_cache_v56=cache
 @app.get('/aim/v56/cache')
 async def status(request:Request):_require_admin(app,request);return await asyncio.to_thread(cache.status)
 @app.get('/aim/v56/cache/drives')
 async def drives(request:Request):
  _require_admin(app,request);p=await asyncio.to_thread(run_helper,['cache','drives'],timeout=15)
  if p.returncode:raise HTTPException(500,p.stdout[-1000:])
  return json.loads(p.stdout)
 @app.put('/aim/v56/cache')
 async def configure(request:Request):
  _require_admin(app,request)
  try:body=validate_config(await request.json())
  except (ValueError,TypeError) as e:raise HTTPException(400,str(e))
  async with cache.guard:
   p=await asyncio.to_thread(run_helper,['cache','configure'],stdin_text=json.dumps(body),timeout=30)
   if p.returncode:raise HTTPException(400,p.stdout[-1000:])
  return await asyncio.to_thread(cache.status)
 @app.post('/aim/v56/cache/purge')
 async def purge(request:Request):
  _require_admin(app,request)
  async with cache.guard:
   root=Path(config()['path'])
   for pattern in ('*.bin','*.json'):
    for p in root.glob(pattern):
     if re.fullmatch('[0-9a-f]{64}\\.(bin|json)',p.name) and not p.is_symlink():await asyncio.to_thread(p.unlink,missing_ok=True)
  return await asyncio.to_thread(cache.status)
