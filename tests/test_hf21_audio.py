import asyncio, base64, importlib.util, json, struct, sys, types
from pathlib import Path
import pytest
import httpx
from fastapi import FastAPI, HTTPException

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('aim_mesh.audio_bridge_v21',ROOT/'core/aim-os-v05/py/audio_bridge_v21.py')
if 'aim_mesh' not in sys.modules:
    pkg=types.ModuleType('aim_mesh');pkg.__path__=[];sys.modules['aim_mesh']=pkg
mod=importlib.util.module_from_spec(spec)
sys.modules[spec.name]=mod
spec.loader.exec_module(mod)


def gguf(path, values):
    header=b'GGUF'+struct.pack('<IQQ',3,0,len(values))
    for key,val in values.items():
        kb=key.encode();vb=str(val).encode()
        header+=struct.pack('<Q',len(kb))+kb+struct.pack('<I',8)+struct.pack('<Q',len(vb))+vb
    path.write_bytes(header)
    return path


def test_gguf_parser_and_guard(tmp_path):
    good=gguf(tmp_path/'audio.gguf',{'general.architecture':'audiocpp','audiocpp.family':'kokoro_tts'})
    assert mod.gguf_metadata(good)['general.architecture']=='audiocpp'
    assert mod.architecture(good)=='audiocpp'
    with pytest.raises(HTTPException) as exc:mod.refuse_audio_in_chat(good)
    assert exc.value.status_code==409 and 'audio.cpp' in exc.value.detail
    text=gguf(tmp_path/'text.gguf',{'general.architecture':'qwen2'})
    mod.refuse_audio_in_chat(text)
    assert mod.architecture(tmp_path/'absent.gguf')==''
    bad=tmp_path/'bad.gguf';bad.write_bytes(b'GGUF'+struct.pack('<IQQ',3,0,1))
    with pytest.raises(ValueError):mod.gguf_metadata(bad)


def test_registered_model_whitelist(tmp_path):
    good=gguf(tmp_path/'audio.gguf',{'general.architecture':'audiocpp','audiocpp.family':'qwen3_asr'})
    wrong=gguf(tmp_path/'text.gguf',{'general.architecture':'llama'})
    data={'models':[{'id':'asr-1','family':'qwen3_asr','task':'asr','path':str(good)},
                    {'id':'bad-family','family':'kokoro_tts','task':'asr','path':str(good)},
                    {'id':'chat','family':'qwen3_asr','task':'asr','path':str(wrong)},
                    {'id':'mal/formed','family':'qwen3_asr','task':'asr','path':str(good)}]}
    assert [x['id'] for x in mod.registered_models(data)]==['asr-1']
    assert mod._matched(data,'asr-1','asr')['id']=='asr-1'
    with pytest.raises(HTTPException):mod._matched(data,'asr-1','tts')


def test_multipart_parser():
    wav=b'RIFF'+(4).to_bytes(4,'little')+b'WAVE'
    boundary='test-boundary'
    body=(f'--{boundary}\r\nContent-Disposition: form-data; name="model"\r\n\r\nasr-1\r\n'
          f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="x.wav"\r\nContent-Type: audio/wav\r\n\r\n').encode()+wav+f'\r\n--{boundary}--\r\n'.encode()
    assert mod.parse_multipart_upload(body,f'multipart/form-data; boundary={boundary}')[:2]==('asr-1',wav)
    with pytest.raises(HTTPException):mod.parse_multipart_upload(body.replace(wav,b'exe!'),'multipart/form-data; boundary=test-boundary')
    with pytest.raises(HTTPException):mod.parse_multipart_upload(b'x','application/json')

class LocalClient:
    called=[]
    async def __aenter__(self):return self
    async def __aexit__(self,*a):pass
    async def get(self,url,**kw):
        if url.endswith('/v1/models'):return httpx.Response(200,json={'data':[{'id':'t1'},{'id':'asr'}]})
        return httpx.Response(200,json={'status':'ok'})
    async def post(self,url,**kw):
        self.called.append((url,kw))
        if url.endswith('/speech'):return httpx.Response(200,content=b'RIFF'+(4).to_bytes(4,'little')+b'WAVE')
        if url.endswith('/transcriptions'):return httpx.Response(200,json={'text':'Hello world','timing':{}})
        return httpx.Response(404)

async def request(app, method, path, **kwargs):
    transport=httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport,base_url='http://localhost') as client:
        return await client.request(method,path,**kwargs)

@pytest.mark.asyncio
async def test_worker_authorization_and_audio_endpoints(monkeypatch,tmp_path):
    model=gguf(tmp_path/'a.gguf',{'general.architecture':'audiocpp','audiocpp.family':'kokoro_tts'})
    data={'host':'127.0.0.1','port':18082,'models':[{'id':'t1','family':'kokoro_tts','task':'tts','path':str(model)}]}
    monkeypatch.setattr(mod,'audio_config',lambda :data)
    node=types.ModuleType('aim_mesh.node_control_v05')
    def auth(app,request,op):
        if request.headers.get('authorization')!='Bearer test':raise HTTPException(403,'Missing auth')
        if request.headers.get('x-aim-fabric-lease')!='valid':raise HTTPException(403,'Missing lease')
        return {'request_id':'rid-1','claims':{'model':'t1'}}
    node._require_workload_lease=auth
    monkeypatch.setitem(sys.modules,'aim_mesh.node_control_v05',node)
    real_client=mod.httpx.AsyncClient
    monkeypatch.setattr(mod,'httpx',types.SimpleNamespace(AsyncClient=lambda *a,**kw:LocalClient(), HTTPError=httpx.HTTPError))
    app=FastAPI();app.state.safety_v56={'owner':{'request_id':'rid-1','role':'leader','expires_at':9999999999}}
    mod.install_worker_audio(app)
    headers={'authorization':'Bearer test','X-AIM-Fabric-Lease':'valid'}
    r=await request(app,'POST','/aim/v21/node/audio/speech',json={'model':'t1','input':'Hi'})
    assert r.status_code==403
    r=await request(app,'GET','/aim/v21/node/audio/models',headers=headers)
    assert r.status_code==200 and r.json()['models'][0]['id']=='t1' and 'path' not in r.json()['models'][0]
    r=await request(app,'POST','/aim/v21/node/audio/speech',headers=headers,json={'model':'t1','input':'Hi'})
    assert r.status_code==200 and r.content.startswith(b'RIFF')
    assert mod._require_claimed_model({'claims':{'model':'t1'}},'t1') is None
    with pytest.raises(HTTPException):mod._require_claimed_model({'claims':{'model':'other'}},'t1')
    app.state.safety_v56['owner']={'request_id':'wrong','expires_at':9999999999}
    r=await request(app,'POST','/aim/v21/node/audio/speech',headers=headers,json={'model':'t1','input':'Hi'})
    assert r.status_code==409

@pytest.mark.asyncio
async def test_worker_asr_forward(monkeypatch,tmp_path):
    wav= b'RIFF'+(4).to_bytes(4,'little')+b'WAVE'
    model=gguf(tmp_path/'a.gguf',{'general.architecture':'audiocpp','audiocpp.family':'qwen3_asr'})
    monkeypatch.setattr(mod,'audio_config',lambda :{'models':[{'id':'asr','family':'qwen3_asr','task':'asr','path':str(model)}]})
    node=types.ModuleType('aim_mesh.node_control_v05');node._require_workload_lease=lambda app,request,op:{'request_id':'rid','claims':{'model':'asr'}}
    monkeypatch.setitem(sys.modules,'aim_mesh.node_control_v05',node)
    real_client=mod.httpx.AsyncClient
    monkeypatch.setattr(mod,'httpx',types.SimpleNamespace(AsyncClient=lambda *a,**kw:LocalClient(), HTTPError=httpx.HTTPError))
    app=FastAPI();app.state.safety_v56={'owner':{'request_id':'rid','role':'leader','expires_at':9999999999}}
    mod.install_worker_audio(app)
    r=await request(app,'POST','/aim/v21/node/audio/transcriptions',json={'model':'asr','audio_base64':base64.b64encode(wav).decode()})
    assert r.status_code==200 and r.json()['text']=='Hello world'
    r=await request(app,'POST','/aim/v21/node/audio/transcriptions',json={'model':'asr','audio_base64':base64.b64encode(b'bad').decode()})
    assert r.status_code==415

class FakePool:
    def __init__(self):self.owners={};self.releases=[]
    async def acquire(self,rid,workers,size,**kw):
        assert kw['allow_sharding'] is False and size==0
        w=workers[0]
        if w['node_id'] in self.owners:raise TimeoutError('busy')
        self.owners[w['node_id']]=rid
        return w,[]
    async def release(self,rid):
        self.releases.append(rid)
        self.owners={k:v for k,v in self.owners.items() if v!=rid}

class FakeFabric:
    def __init__(self):
        self.state=object();self.pool=FakePool();self.calls=[];self._resource_quarantine=set()
    async def refresh_workers(self):
        return [{'node_id':'worker-1','name':'testworker','approved':True,'state':'online','node_profile':{'role':'collaborator'},
                 'compute':{'reservation_protocol':'v56-request-owned-shards'},'fabric_endpoint':'https://worker:7811'}]
    async def _reservation(self,worker,rid,action,role):
        self.calls.append((action,rid))
        return {'ok':True}

class RemoteClient:
    async def __aenter__(self):return self
    async def __aexit__(self,*a):pass
    async def get(self,url,**kw):
        assert url.endswith('/aim/v21/node/audio/models')
        return httpx.Response(200,json={'ready':True,'models':[
            {'id':'speech1','task':'tts','family':'kokoro_tts'},
            {'id':'asr1','task':'asr','family':'qwen3_asr'}]})
    async def post(self,url,**kw):
        assert kw['headers']['X-AIM-Fabric-Lease']=='signed'
        if url.endswith('/speech'):
            assert kw['json']['model']=='speech1'
            return httpx.Response(200,content=b'RIFF'+(4).to_bytes(4,'little')+b'WAVE')
        if url.endswith('/transcriptions'):
            assert kw['json']['model']=='asr1'
            assert base64.b64decode(kw['json']['audio_base64']).startswith(b'RIFF')
            return httpx.Response(200,json={'text':'Transcribed correctly'})
        return httpx.Response(404)

@pytest.mark.asyncio
async def test_coordinator_audio_integration_and_release(monkeypatch):
    from fastapi.responses import Response
    cluster=types.ModuleType('aim_mesh.cluster_fabric_v06')
    def auth(app,request):
        if request.headers.get('authorization')!='Bearer admin':raise HTTPException(403,'Unauthorized')
    cluster._require_admin=auth
    cluster._require_interface_or_admin=auth
    cluster._member_eligible=lambda app,node_id,state:True
    cluster._worker_endpoint=lambda w:w['fabric_endpoint']
    cluster._issue_fabric_lease=lambda app,**kwargs:'signed'
    monkeypatch.setitem(sys.modules,'aim_mesh.cluster_fabric_v06',cluster)
    net=types.ModuleType('aim_mesh.fabric_http');net.coordinator_worker_client=lambda **kw:RemoteClient()
    monkeypatch.setitem(sys.modules,'aim_mesh.fabric_http',net)
    app=FastAPI();fabric=FakeFabric();app.state.fabric_v06=fabric;app.state.cluster_key='test'
    mod.install_coordinator_audio(app)
    unauthorized=await request(app,'GET','/aim/v21/audio/models')
    assert unauthorized.status_code==403
    headers={'authorization':'Bearer admin'}
    models=await request(app,'GET','/aim/v21/audio/models',headers=headers)
    assert models.status_code==200 and len(models.json()['items'])==2
    result=await request(app,'POST','/aim/v21/openai/v1/audio/speech',headers=headers,json={'model':'speech1','input':'Hello'})
    assert result.status_code==200 and result.content.startswith(b'RIFF')
    alias=await request(app,'POST','/aim/v06/openai/v1/audio/speech',headers=headers,json={'model':'speech1','input':'Hello'})
    assert alias.status_code==200
    assert [x[0] for x in fabric.calls][:2]==['reserve','release']
    assert fabric.pool.owners=={}
    audio=b'RIFF'+(4).to_bytes(4,'little')+b'WAVE'
    result=await request(app,'POST','/aim/v21/openai/v1/audio/transcriptions',headers=headers,
                         files={'file':('input.wav',audio,'audio/wav')},data={'model':'asr1'})
    assert result.status_code==200 and result.json()['text']=='Transcribed correctly'
    assert len(fabric.pool.releases)==3 and fabric.pool.owners=={}
    missing=await request(app,'POST','/aim/v21/openai/v1/audio/speech',headers=headers,json={'model':'missing','input':'Hello'})
    assert missing.status_code==409
