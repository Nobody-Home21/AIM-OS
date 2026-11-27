import asyncio,importlib.machinery,importlib.util,json,time
from pathlib import Path
from types import SimpleNamespace as NS
import httpx,pytest
from fastapi import FastAPI,HTTPException
from aim_mesh import cluster_fabric_v06 as cluster
from test_v56 import worker,G

def test_renewal_failure_stops_dispatch_and_releases_exact_owner(monkeypatch):
 app=NS(state=NS());state=NS(snapshot=lambda:{'mode':'cluster'});executor=cluster.FabricExecutor(app,state);w=worker('a')
 events=[]
 async def refresh():return [w]
 async def reserve(worker,rid,action,*a):
  events.append((rid,action))
  if action=='renew':raise HTTPException(409,'authority expired')
 async def build(*a):await asyncio.Event().wait()
 async def close(*a):pass
 monkeypatch.setattr(executor,'refresh_workers',refresh);monkeypatch.setattr(executor,'_reservation',reserve);monkeypatch.setattr(executor,'_ensure_backend',build);monkeypatch.setattr(executor,'_close_secure_tunnels',close)
 monkeypatch.setattr(cluster,'_member_eligible',lambda *a:True)
 monkeypatch.setattr(cluster,'_artifact_for_model',lambda *a:{'sha256':'a'*64,'size':G})
 async def run():
  with pytest.raises(HTTPException) as result:await asyncio.wait_for(executor.chat('m',[{'role':'user','content':'x'}]),6)
  assert result.value.status_code==503
  assert [a for rid,a in events]==['reserve','renew','release']
  assert len({rid for rid,a in events})==1 and not executor.pool.owners
 asyncio.run(run())

def test_compile_owner_expiry_and_reassignment_fail_closed(tmp_path,monkeypatch):
 source=Path(__file__).parents[1]/'core/aim-os-v05/bin/aim-os-node-helper-v05'
 loader=importlib.machinery.SourceFileLoader('helper_under_test',str(source));spec=importlib.util.spec_from_loader(loader.name,loader);helper=importlib.util.module_from_spec(spec);loader.exec_module(helper)
 path=tmp_path/'owner.json';path.write_text(json.dumps({'request_id':'one','expires_at':time.time()+60}))
 helper.COMPUTE_BUILD_OWNER='one';monkeypatch.setattr(helper,'Path',lambda *a:path)
 helper._check_build_owner()
 for owner in [{'request_id':'two','expires_at':time.time()+60},{'request_id':'one','expires_at':0}]:
  path.write_text(json.dumps(owner))
  with pytest.raises(RuntimeError):helper._check_build_owner()

def test_tunnel_mutations_are_owned_and_legacy_routes_cannot_bypass(tmp_path,monkeypatch):
 from aim_mesh import node_control_v05 as node
 from aim_mesh.worker_safety_v56 import install_worker_safety
 monkeypatch.setenv('AIM_MESH_STATE_DIR',str(tmp_path));app=FastAPI();closed=[]
 async def opened(**kw):return '127.0.0.1:6000'
 async def close(key):closed.append(key)
 app.state.secure_tunnels=NS(open=opened,close=close)
 monkeypatch.setattr(node,'_require_workload_lease',lambda app,request,op:{'request_id':request.headers['owner'],'claims':{'key':'current-peer'},'exp':time.time()+60})
 install_worker_safety(app);app.state.safety_v56['owner']={'request_id':'current','role':'leader','expires_at':time.time()+60}
 async def run():
  async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:
   for path in ['/aim/v1/distributed/rpc/start','/aim/v1/distributed/rpc/stop','/aim/v1/fabric/tunnels/open','/aim/v1/fabric/tunnels/current-peer/close']:
    assert (await c.post(path)).status_code==409
   body={'request_id':'current','key':'current-peer','remote_url':'https://peer','lease':'signed'}
   assert (await c.post('/aim/v56/node/tunnels/open',headers={'owner':'current'},json=body)).status_code==200
   assert (await c.post('/aim/v56/node/tunnels/current-peer/close',headers={'owner':'stale'})).status_code==409 and not closed
   assert (await c.post('/aim/v56/node/tunnels/current-peer/close',headers={'owner':'current'})).status_code==200 and closed==['current-peer']
 asyncio.run(run())
