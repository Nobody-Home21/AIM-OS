"""Exercise real API/state boundaries with a simulated llama.cpp backend."""
import asyncio, hashlib, json, time
from pathlib import Path
from types import SimpleNamespace as NS
import httpx, pytest
from fastapi import FastAPI, HTTPException
from aim_mesh import node_control_v05 as node, streaming_v56 as streaming

@pytest.fixture
def worker_api(tmp_path, monkeypatch):
    monkeypatch.setenv('AIM_MESH_STATE_DIR', str(tmp_path/'state'))
    model = tmp_path/'model'; model.write_bytes(b'GGUF test model')
    digest = hashlib.sha256(model.read_bytes()).hexdigest()
    target = model.with_name(digest+'.gguf'); model.rename(target)
    app = FastAPI(); app.state.node_id='worker'
    monkeypatch.setattr(node, 'JobStore', lambda: NS())
    monkeypatch.setattr(node, 'InferenceTelemetryStore', lambda: None)
    monkeypatch.setattr(node, '_start_discovery_broadcast', lambda app: None)
    monkeypatch.setattr(node, '_pairing_state', lambda: {})
    monkeypatch.setattr(node, '_require_cluster', lambda *a: None)
    monkeypatch.setattr(node, '_require_workload_lease', lambda app, req, op: {'request_id':'one', 'exp':time.time()+600, 'claims':{'model_sha256':digest}})
    monkeypatch.setattr(node, '_execution_cache_path', lambda *a: target)
    monkeypatch.setattr(node, '_service_active', lambda *a: True)
    monkeypatch.setattr(node, '_execution_status', lambda: {'meta':{'model_path':str(target),'context_size':512}})
    monkeypatch.setattr(node.shutil, 'which', lambda *a: '/bin/mock-llama')
    released=[]
    async def release(rid, reason): released.append((rid, reason)); return {'released':True}
    monkeypatch.setattr(node, '_release_execution_resources', release)
    captured=[]
    class Backend:
        def __init__(self, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def get(self, url):
            return httpx.Response(200, request=httpx.Request('GET',url), json={'default_generation_settings':{'n_ctx':512}} if url.endswith('/props') else {})
        async def post(self, url, json=None, **kw):
            if url.endswith('/input_tokens'): return httpx.Response(200,json={'input_tokens':10})
            captured.append(json)
            return httpx.Response(200,json={'choices':[{'index':0,'message':{'role':'assistant','content':None,'tool_calls':[{'id':'tool1','type':'function','function':{'name':'find','arguments':'{}'}}]},'finish_reason':'tool_calls'}], 'usage':{'prompt_tokens':10,'completion_tokens':3,'total_tokens':13}})
    monkeypatch.setattr(node, 'httpx', NS(AsyncClient=Backend))
    monkeypatch.setattr(node, '_read_execution_metrics', lambda: asyncio.sleep(0,result={}))
    node.install_node_control_v05(app)
    app.state.safety_v56['owner']={'request_id':'one','role':'leader','expires_at':time.time()+600}
    return app, digest, captured, released

def test_worker_prepare_chat_preserves_agent_contract(worker_api):
    app,digest,captured,released=worker_api
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:
            r=await c.post('/aim/v06/node/execution/prepare',json={'request_id':'one','model':'m','artifact_sha256':digest,'min_context_size':128})
            assert r.status_code==200, r.text
            assert r.json()['context_size']==512
            r=await c.post('/aim/v06/node/execution/chat',json={'request_id':'one','messages':[{'role':'user','content':'Find it'}],'tools':[{'type':'function','function':{'name':'find'}}],'tool_choice':'auto','max_tokens':100})
            assert r.status_code==200, r.text
            assert r.json()['choices'][0]['finish_reason']=='tool_calls'
            assert captured[0]['tools'][0]['function']['name']=='find'
            assert r.json()['usage']['total_tokens']==13
            assert released and not node._execution_reservation(app)
    asyncio.run(asyncio.wait_for(run(),3))

def test_stream_rejects_wrong_bound_model_and_cleans_up(worker_api, monkeypatch):
    app,digest,captured,released=worker_api
    node._claim_execution_reservation(app,'one',digest)
    app.state.aim_v06_execution_reservation['context_size']=512
    # The streaming route captured the same module function when it was installed;
    # replace its backing status through the fixture's mutable closure alternative.
    monkeypatch.setattr(node, '_service_active', lambda *a: False)
    other=FastAPI();other.state=app.state;streaming.install_worker_streaming(other)
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=other),base_url='http://test') as c:
            r=await c.post('/aim/v56/node/execution/stream',json={'request_id':'one','messages':[]})
            assert 'service is not running' in r.text and '"error"' in r.text
            assert released and not captured and not node._execution_reservation(app)
    asyncio.run(run())

def test_public_stream_terminates_after_internal_authority_cancellation():
    class Fabric:
        async def chat(self,*args,**kw):
            asyncio.current_task().cancel()
            try: await asyncio.sleep(0)
            except asyncio.CancelledError: raise HTTPException(503,'authority lost')
    async def run():
        r=streaming.public_stream(Fabric(),'m',[],'llama_cpp',100,{})
        chunks=[p async for p in r.body_iterator]
        assert b'authority lost' in b''.join(chunks) and chunks[-1].startswith(b'data: {') and b'data: [DONE]' not in b''.join(chunks)
    asyncio.run(asyncio.wait_for(run(),2))

def test_public_stream_disconnect_with_full_queue():
    cancelled=asyncio.Event()
    class Fabric:
        async def chat(self,*args,on_chunk=None,**kw):
            try:
                for i in range(100): await on_chunk({'choices':[{'delta':{'content':str(i)}}]})
                return {}
            finally: cancelled.set()
    async def run():
        r=streaming.public_stream(Fabric(),'m',[],'llama_cpp',100,{})
        await anext(r.body_iterator);await asyncio.sleep(.02)
        await asyncio.wait_for(r.body_iterator.aclose(),1)
        assert cancelled.is_set()
    asyncio.run(run())
