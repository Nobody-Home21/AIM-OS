"""Worker-owned durable reservations shared by leaders and shards."""
from __future__ import annotations
import asyncio,json,time,os,uuid
from pathlib import Path
from fastapi import HTTPException,Request
PROTOCOL='v56-request-owned-shards'
def atomic(path,data):
 path.parent.mkdir(parents=True,exist_ok=True);tmp=path.with_name('.'+path.name+uuid.uuid4().hex)
 try:
  with tmp.open('x',encoding='utf8') as f:json.dump(data,f);f.flush();os.fsync(f.fileno())
  tmp.chmod(0o600);tmp.replace(path)
 finally:tmp.unlink(missing_ok=True)
def install_worker_safety(app):
 if getattr(app.state,'safety_v56',None):return
 from .node_control_v05 import _require_workload_lease,_execution_reservation,_release_execution_resources,_finalize_execution_reservation
 path=Path(os.getenv('AIM_MESH_STATE_DIR') or '/var/lib/aim-mesh')/'execution-owner-v56.json'
 try:owner=json.loads(path.read_text())
 except (OSError,ValueError):owner={}
 state={'owner':owner,'guard':asyncio.Lock(),'path':path,'task':None};app.state.safety_v56=state
 legacy={'/aim/v1/distributed/rpc/start','/aim/v1/distributed/rpc/stop','/aim/v1/fabric/tunnels/open','/aim/v1/fabric/tunnels/{key}/close'}
 app.router.routes[:]=[r for r in app.router.routes if not (getattr(r,'path','') in legacy and 'POST' in (getattr(r,'methods',None) or set()))]
 async def disabled_legacy(request:Request):raise HTTPException(409,'Legacy unowned RPC/tunnel mutations are disabled; use signed v56 request-owned endpoints')
 for endpoint in sorted(legacy):app.add_api_route(endpoint,disabled_legacy,methods=['POST'])
 async def persist():await asyncio.to_thread(atomic,path,state['owner'])
 async def cleanup():
  owner=state['owner'];rid=str(owner.get('request_id') or '')
  report=await _release_execution_resources(rid,'reservation-expired-or-restart')
  manager=getattr(app.state,'rpc_worker',None)
  if manager:await asyncio.to_thread(manager.stop)
  tunnels=getattr(app.state,'secure_tunnels',None)
  if tunnels:await tunnels.close_all()
  server=getattr(app.state,'fabric_tunnel_server',None)
  if server:await server.close_connections()
  if not report.get('released'):owner['cleanup_failed']=True;await persist();raise HTTPException(503,'Residual execution resources quarantined')
  _finalize_execution_reservation(app,rid,report);state['owner']={};await persist()
 def authorized(request,op):return _require_workload_lease(app,request,op)
 def deadline(lease):return min(float(lease.get('exp') or 0),float((lease.get('claims') or {}).get('authority_deadline') or lease.get('exp') or 0))
 @app.post('/aim/v56/node/tunnels/open')
 async def tunnel_open(request:Request):
  lease=authorized(request,'tunnel-open');body=await request.json();rid=lease.get('request_id');key=str(body.get('key') or '')
  async with state['guard']:
   owner=state['owner']
   if owner.get('request_id')!=rid or owner.get('role')!='leader' or body.get('request_id')!=rid or not key.startswith(str(rid)+'-') or key!=(lease.get('claims') or {}).get('key'):raise HTTPException(409,'Tunnel operation does not own the leader reservation')
   endpoint=await app.state.secure_tunnels.open(key=key,remote_url=str(body.get('remote_url') or ''),lease=str(body.get('lease') or ''))
   return {'key':key,'endpoint':endpoint,'transport':'aim-mtls-rpc-tunnel'}
 @app.post('/aim/v56/node/tunnels/{key}/close')
 async def tunnel_close(key:str,request:Request):
  lease=authorized(request,'tunnel-close');rid=lease.get('request_id')
  async with state['guard']:
   if state['owner'].get('request_id')!=rid or not key.startswith(str(rid)+'-') or key!=(lease.get('claims') or {}).get('key'):raise HTTPException(409,'Stale tunnel cleanup cannot affect a different owner')
   await app.state.secure_tunnels.close(key);return {'closed':True,'key':key}
 @app.post('/aim/v56/node/reservation/{action}')
 async def reservation_action(action:str,request:Request):
  if action not in {'reserve','renew','release'}:raise HTTPException(404,'Unknown reservation action')
  lease=authorized(request,'reservation-'+action);body=await request.json();rid=str(lease.get('request_id') or '')
  if not rid or body.get('request_id')!=rid:raise HTTPException(409,'Reservation owner mismatch')
  async with state['guard']:
   current=state['owner'];ownerid=str(current.get('request_id') or '')
   if action=='release':
    if ownerid and ownerid!=rid:raise HTTPException(409,'Stale release cannot stop another owner')
    warm=max(0,min(int(body.get('warm_idle_seconds') or 0),300))
    if warm and current.get('role')=='leader' and not current.get('cleanup_failed'):
     from .node_control_v05 import _release_execution_reservation
     _release_execution_reservation(app,rid)
     state['owner']={'role':'warm','expires_at':time.time()+warm,'request_id':''}
     await persist();return {'released':True,'retained_model':True,'idle_seconds':warm}
    await cleanup();return {'released':True,'request_id':rid}
   if current and deadline({'exp':current.get('expires_at')})<=time.time():await cleanup();current={};ownerid=''
   if ownerid and ownerid!=rid:raise HTTPException(409,'Worker already reserved by another request')
   if action=='renew' and ownerid!=rid:raise HTTPException(409,'No matching owner to renew')
   claims=lease.get('claims') or {};epoch=claims.get('ha_term');ha=getattr(app.state,'ha',None)
   if epoch is not None and ha is not None and int(epoch)<int(ha.data.get('term') or 0):raise HTTPException(409,'Stale HA term')
   role=body.get('role') or current.get('role') or 'leader'
   if role not in {'leader','shard'}:raise HTTPException(400,'Reservation role must be leader or shard')
   if current.get('role')=='warm':
    if role!='leader':await cleanup()
    current={};ownerid=''
   if current and current.get('role')!=role:raise HTTPException(409,'Cannot change an active reservation role')
   state['owner']={**current,'request_id':rid,'role':role,'expires_at':deadline(lease),'ha_term':epoch,'claimed_at':current.get('claimed_at') or time.time()}
   await persist();return {**state['owner'],'protocol':PROTOCOL}
 @app.post('/aim/v56/node/rpc/{action}')
 async def rpc_action(action:str,request:Request):
  if action not in {'start','stop'}:raise HTTPException(404,'Unknown RPC action')
  lease=authorized(request,'rpc-'+action);body=await request.json();rid=str(lease.get('request_id') or '')
  async with state['guard']:
   owner=state['owner']
   if owner.get('request_id')!=rid or owner.get('role')!='shard' or body.get('request_id')!=rid:raise HTTPException(409,'RPC operation does not own the shard reservation')
   manager=getattr(app.state,'rpc_worker',None)
   if not manager:raise HTTPException(503,'RPC manager unavailable')
   if action=='stop':return await asyncio.to_thread(manager.stop)
   if _execution_reservation(app):raise HTTPException(409,'Leader execution still owns this worker')
   task=asyncio.create_task(asyncio.to_thread(manager.start,host='127.0.0.1',port=50052,cache=True))
   try:return await asyncio.shield(task)
   except BaseException:
    try:await task
    finally:await asyncio.to_thread(manager.stop)
    raise
 @app.on_event('startup')
 async def start():
  server=getattr(app.state,'fabric_tunnel_server',None)
  if server:
   def authorize(lease):
    o=state['owner'];term=(lease.get('claims') or {}).get('ha_term')
    return bool(o.get('role')=='shard' and o.get('request_id')==lease.get('request_id') and float(o.get('expires_at') or 0)>time.time() and not o.get('cleanup_failed') and (term is None or term==o.get('ha_term')))
   server.workload_authorizer=authorize
  async with state['guard']:
   # Service restart loses live ownership. Empty the cgroup before admission.
   await cleanup()
  async def watch():
   while True:
    await asyncio.sleep(2)
    try:
     from .cache_v56 import WORKER
     for snapshot in WORKER.glob('*.bin'):
      if not snapshot.is_symlink() and time.time()-snapshot.stat().st_mtime>900:await asyncio.to_thread(snapshot.unlink,missing_ok=True)
    except OSError:pass
    try:
     async with state['guard']:
      if state['owner'] and float(state['owner'].get('expires_at') or 0)<=time.time():await cleanup()
    except Exception as exc:state['last_error']=str(exc)[:600]
  state['task']=asyncio.create_task(watch())
 @app.on_event('shutdown')
 async def stop():
  if state['task']:state['task'].cancel();await asyncio.gather(state['task'],return_exceptions=True)
  async with state['guard']:await cleanup()
