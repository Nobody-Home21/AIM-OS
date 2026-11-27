import asyncio,base64,hashlib,io,json,os,sys,time,zipfile
from pathlib import Path
from types import SimpleNamespace as NS
import httpx,pytest
from fastapi import FastAPI
from aim_mesh import adaptive_fabric_v56 as fabric
from aim_mesh import cache_v56 as cache
from aim_mesh import extensions_v56 as ext
from aim_mesh import node_control_v05 as node
from aim_mesh import streaming_v56 as streaming
G=fabric.GIB
def worker(id,ram=8*G,gpu=0,shared=False,score=1):
 return {'node_id':id,'role':'worker','state':'online','approved':True,'score':score,'compute':{'reservation_protocol':fabric.PROTOCOL,'llama_worker':{'commit':'x'}},'native':{'operations':{'secure_rpc_tunnel':{'enabled':True}},'fabric_links':[{'kind':'stack','speed_mbps':10000}]},'activity':{'memory':{'available_bytes':ram},'accelerators':[{'functional_probe':True,'memory_total_mb':gpu/1024**2,'memory_used_mb':0,'shared_memory':shared}] if gpu else []}}
@pytest.mark.parametrize('value',[None,'x',float('inf'),float('nan'),-2])
def test_bad_telemetry(value):assert fabric.number(value)==0
@pytest.mark.parametrize('ram,gpu,shared',[(8*G,4*G,False),(8*G,4*G,True),(0,4*G,False),(G,0,False),(0,0,False)])
def test_capacity_never_double_counts(ram,gpu,shared):
 w=worker('a',ram,gpu,shared);usable=max(0,ram-min(G,ram*.2))*.85
 assert fabric.capacity(w)<=usable+gpu*.85
 if shared:assert fabric.capacity(w)<=max(usable,gpu*.85)
 if gpu:assert fabric.capacity(w,True)<=gpu*.85
 else:assert fabric.capacity(w,True)==usable
@pytest.mark.parametrize('role',['coordinator','solo'])
def test_control_roles_never_execute(role):
 w=worker('a',100*G);w['role']=role;assert fabric.choose([w],G)==(None,[])
def test_fit_prefers_one_worker():
 a,b=worker('a',32*G),worker('b',32*G);assert fabric.choose([a,b],G)[1]==[]
def test_minimum_shard_count():
 a=worker('a',2*G,score=100);b=worker('b',2*G,score=99);c=worker('c',12*G,score=1)
 leader,peers=fabric.choose([a,b,c],10*G);assert len(peers)<=1;assert fabric.capacity(leader)+sum(fabric.capacity(p,True) for p in peers)>=10*G
def test_protocol_required():
 a,b=worker('a',3*G),worker('b',3*G);b['compute']['reservation_protocol']='old';assert fabric.choose([a,b],5*G)[1]==[]
def test_rpc_capacity_uses_real_aperture():
 w=worker('a',64*G,24*G);w['compute']['rpc_capacity']={'verified':True,'available_bytes':2*G};assert fabric.capacity(w,True)==2*G*.85

def test_queue_request_owned_and_cancellation():
 async def run():
  pool=fabric.ReservationPool();w=[worker('a')];await pool.acquire('one',w,G)
  waiter=asyncio.create_task(pool.acquire('two',w,G));await asyncio.sleep(.01);assert pool.waiters==1
  await pool.release('unrelated');assert pool.owners=={'a':'one'}
  waiter.cancel();await asyncio.gather(waiter,return_exceptions=True);assert pool.waiters==0
  await pool.release('one');await pool.acquire('three',w,G);assert pool.owners=={'a':'three'}
 asyncio.run(run())
def test_busy_capable_worker_is_not_replaced_by_weak_idle():
 async def run():
  p=fabric.ReservationPool();strong,weak=worker('a',32*G),worker('b',G)
  await p.acquire('one',[strong],10*G)
  with pytest.raises(TimeoutError):await p.acquire('two',[strong,weak],10*G,timeout=.02)
 asyncio.run(run())
@pytest.mark.parametrize('id',['../evil','../','UPPER','a/b','a'*49,''])
def test_extension_ids(id):
 with pytest.raises(ValueError):ext.safe_id(id)
@pytest.mark.parametrize('url',['file:///etc/passwd','https://u:p@example.com/mcp','https://example.com/#secret','javascript:alert(1)'])
def test_endpoint_validation(url):
 with pytest.raises(ValueError):ext.server_definition({'id':'a','transport':'http','url':url})
def test_registry_guard_and_immutable_skills(tmp_path):
 r=ext.Registry(tmp_path);r.skill('a',{'markdown':'# one'},0);path=Path(r.data['skills']['a']['path'])/'SKILL.md';before=path.stat().st_mtime_ns;r.skill('a',{'markdown':'# one'},1);assert path.stat().st_mtime_ns==before
 with pytest.raises(ValueError):r.commit('servers','b',{},0)
 assert r.data['revision']==2
@pytest.mark.parametrize('name',['../SKILL.md','/SKILL.md','a/../SKILL.md','a\\SKILL.md'])
def test_skill_zip_traversal(name):
 b=io.BytesIO()
 with zipfile.ZipFile(b,'w') as z:z.writestr(name,'bad');z.writestr('SKILL.md','# safe')
 with pytest.raises(ValueError):ext.skill_files({'zip_base64':base64.b64encode(b.getvalue()).decode()})
def test_registry_write_failure_preserves_memory(tmp_path,monkeypatch):
 r=ext.Registry(tmp_path);monkeypatch.setattr(ext,'atomic',lambda *a:(_ for _ in ()).throw(OSError('disk full')))
 with pytest.raises(OSError):r.commit('servers','one',{},0)
 assert r.data['revision']==0 and not r.data['servers']
def test_corrupt_registry_survives(tmp_path):
 (tmp_path/'registry.json').write_text('{broken');r=ext.Registry(tmp_path);assert r.snapshot()['registry_error']
 with pytest.raises(ValueError):r.commit('servers','a',{},0)
@pytest.mark.parametrize('harness,key',[('openclaw','mcp'),('hermes','mcp_servers'),('librechat','mcpServers'),('open-webui','type')])
def test_export_harness_shape(tmp_path,harness,key):assert key in ext.Registry(tmp_path).export(harness)['configuration']
@pytest.mark.parametrize('path',['/etc/aim-cache','/root/aim/cache','../cache','/var/../tmp/cache','/usr/local/cache'])
def test_cache_locations(path):
 with pytest.raises(ValueError):cache.validate_config({'enabled':True,'path':path,'max_bytes':G,'ttl_seconds':3600})
def test_cache_scope_model_topology_and_lru(tmp_path,monkeypatch):
 c={'enabled':True,'path':str(tmp_path),'max_bytes':64,'ttl_seconds':60};monkeypatch.setattr(cache,'config',lambda:c);store=cache.SnapshotCache();messages=[{'role':'user','content':'private'}];compat={'model':'x','context':100}
 key=cache.digest(['tenant-a',compat,messages,{}]);p=tmp_path/(key+'.bin');p.write_bytes(b'snapshot');p.with_suffix('.json').write_text(json.dumps({'size':8,'sha256':hashlib.sha256(b'snapshot').hexdigest()}))
 assert store.lookup('tenant-a',compat,messages+[{'role':'user','content':'next'}],{})
 assert not store.lookup('tenant-b',compat,messages,{})
 assert not store.lookup('tenant-a',{'model':'y','context':100},messages,{})
 p.with_suffix('.json').write_text('{corrupt');assert not store.lookup('tenant-a',compat,messages,{}) and store.stats['errors']>=1
 old=time.time()-120;os.utime(p,(old,old));store.prune();assert not p.exists()
def test_cache_quota_partial_cleanup(tmp_path,monkeypatch):
 monkeypatch.setattr(cache,'config',lambda:{'enabled':True,'path':str(tmp_path),'max_bytes':4,'ttl_seconds':60});store=cache.SnapshotCache()
 async def chunks():yield b'12345'
 with pytest.raises(ValueError):asyncio.run(store.receive('a'*64,chunks()))
 assert not list(tmp_path.iterdir())
def test_generation_tools_preserved():
 b={'tools':[{'type':'function'}],'tool_choice':'auto','response_format':{'type':'json_object'},'temperature':.5,'_cache_scope':'secret','request_id':'evil'}
 o=streaming.generation_options(b);assert o['tools']==b['tools'];assert '_cache_scope' not in o and 'request_id' not in o

def test_native_ollama_tool_loop():
 from aim_mesh.central_services_v05 import _ollama_chat_payload
 messages=[{'role':'assistant','content':None,'tool_calls':[{'id':'call-1','function':{'name':'lookup','arguments':'{"q":"x"}'}}]},{'role':'tool','tool_call_id':'call-1','content':'value'}]
 p=_ollama_chat_payload('m',messages,{'tools':[{}]},100);assert p['messages'][0]['tool_calls'][0]['function']['arguments']=={'q':'x'};assert p['messages'][1]['tool_name']=='lookup';assert isinstance(messages[0]['tool_calls'][0]['function']['arguments'],str)
def test_streaming_reassembles_tool_arguments():
 d={};streaming.merge_chunk(d,{'choices':[{'delta':{'tool_calls':[{'index':0,'id':'call1','function':{'name':'lookup','arguments':'{"q":'}}]}}]});streaming.merge_chunk(d,{'choices':[{'delta':{'tool_calls':[{'index':0,'function':{'arguments':'"x"}'}}]},'finish_reason':'tool_calls'}],'usage':{'completion_tokens':3}})
 assert d['choices'][0]['message']['tool_calls'][0]['function']['arguments']=='{"q":"x"}';assert d['choices'][0]['finish_reason']=='tool_calls'
def test_live_stream_emits_before_completion_and_cancels():
 async def run():
  finished=asyncio.Event();cancelled=asyncio.Event()
  class F:
   async def chat(self,*args,on_chunk=None,**kwargs):
    try:await on_chunk({'choices':[{'delta':{'content':'first'}}]});await finished.wait()
    finally:cancelled.set()
  response=streaming.public_stream(F(),'m',[], 'llama_cpp',None,{})
  first=await anext(response.body_iterator);assert b'first' in first and not finished.is_set()
  await response.body_iterator.aclose();assert cancelled.is_set()
 asyncio.run(run())

def test_durable_worker_ownership_stale_release_and_warm(tmp_path,monkeypatch):
 from aim_mesh.worker_safety_v56 import install_worker_safety
 monkeypatch.setenv('AIM_MESH_STATE_DIR',str(tmp_path));app=FastAPI();app.state.node_id='n';app.state.rpc_worker=NS(stop=lambda:{'running':False});app.state.secure_tunnels=NS(close_all=lambda:asyncio.sleep(0))
 async def release(*a):return {'released':True}
 monkeypatch.setattr(node,'_release_execution_resources',release)
 def lease(app,request,operation):return {'request_id':request.headers['owner'],'exp':time.time()+60,'claims':{}}
 monkeypatch.setattr(node,'_require_workload_lease',lease);install_worker_safety(app)
 async def run():
  async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
   a=await client.post('/aim/v56/node/reservation/reserve',headers={'owner':'one'},json={'request_id':'one','role':'leader'});assert a.status_code==200
   assert json.loads((tmp_path/'execution-owner-v56.json').read_text())['request_id']=='one'
   a=await client.post('/aim/v56/node/reservation/reserve',headers={'owner':'two'},json={'request_id':'two','role':'shard'});assert a.status_code==409
   a=await client.post('/aim/v56/node/reservation/release',headers={'owner':'two'},json={'request_id':'two'});assert a.status_code==409
   a=await client.post('/aim/v56/node/reservation/release',headers={'owner':'one'},json={'request_id':'one','warm_idle_seconds':30});assert a.status_code==200 and a.json()['retained_model']
   a=await client.post('/aim/v56/node/reservation/reserve',headers={'owner':'two'},json={'request_id':'two','role':'leader'});assert a.status_code==200
 asyncio.run(run())

def test_active_execution_owner_not_expired_blindly():
 a=NS(state=NS(aim_v06_execution_reservation={'request_id':'one','expires_at':0,'chat_active':True}));assert node._execution_reservation(a)['request_id']=='one'
def test_verified_file_cache_invalidates_same_size_change(tmp_path):
 p=tmp_path/'model';p.write_bytes(b'one');a=node._verified_digest(p);p.write_bytes(b'two');assert node._verified_digest(p)!=a
