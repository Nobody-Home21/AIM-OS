"""HF26 targeted invariant tests. No privileged services, Docker daemon or network."""
from __future__ import annotations
import ast
import asyncio
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import types
from contextlib import asynccontextmanager
import pytest

ROOT=Path(__file__).resolve().parents[1]
STREAM=ROOT/'core/aim-os-v05/py/streaming_v56.py'
HELPER=ROOT/'core/aim-os-v05/bin/aim-os-node-helper-v05'


def streaming(monkeypatch):
    # The installed environment uses the aim_mesh package. Source tests load the
    # exact code without replacing or importing a system installation.
    package=types.ModuleType('aim_mesh');package.__path__=[]
    monkeypatch.setitem(sys.modules,'aim_mesh',package)
    spec=importlib.util.spec_from_file_location('aim_mesh.streaming_v56',STREAM)
    module=importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules,'aim_mesh.streaming_v56',module)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('index', [-1,32,10**7,'500',True,None])
def test_choice_index_cannot_exhaust_memory(monkeypatch,index):
    s=streaming(monkeypatch)
    with pytest.raises(ValueError,match='choice'):
        s.merge_chunk({'choices':[]},{'choices':[{'index':index,'delta':{'content':'x'}}]})


@pytest.mark.parametrize('index',[-1,64,10**7,'100',True,None])
def test_tool_delta_index_is_bounded(monkeypatch,index):
    s=streaming(monkeypatch)
    with pytest.raises(ValueError,match='tool call'):
        s.merge_chunk({'choices':[]},{'choices':[{'index':0,'delta':{'tool_calls':[{'index':index,'function':{'arguments':'{}'}}]}}]})


def test_large_function_delta_is_rejected(monkeypatch):
    s=streaming(monkeypatch)
    monkeypatch.setattr(s,'MAX_STREAM_TEXT_BYTES',10)
    with pytest.raises(ValueError,match='safety limit'):
        s.merge_chunk({'choices':[]},{'choices':[{'index':0,'delta':{'tool_calls':[{'index':0,'function':{'arguments':'x'*11}}]}}]})


def test_normal_streamed_choice_and_tools(monkeypatch):
    s=streaming(monkeypatch)
    data={'choices':[]}
    s.merge_chunk(data,{'choices':[{'index':0,'delta':{'content':'Hi','tool_calls':[{'index':0,'id':'abc','function':{'name':'get_time','arguments':'{'}}]}}]})
    s.merge_chunk(data,{'choices':[{'index':0,'delta':{'tool_calls':[{'index':0,'function':{'arguments':'"skip":0}'}}]},'finish_reason':'tool_calls'}]})
    assert data['choices'][0]['message']['tool_calls'][0]['function']=={'name':'get_time','arguments':'{"skip":0}'}


class FakeStream:
    def __init__(self,lines):self.lines=lines;self.is_success=True;self.status_code=200
    async def __aenter__(self):return self
    async def __aexit__(self,*args):return False
    async def aiter_lines(self):
        for line in self.lines:yield line

class FakeClient:
    def __init__(self,lines):self.lines=lines
    def stream(self,*args,**kwargs):return FakeStream(self.lines)

CHUNK={'choices':[{'index':0,'delta':{'content':'Hello'},'finish_reason':'stop'}]}

@pytest.mark.asyncio
async def test_missing_done_from_worker_rejected(monkeypatch):
    s=streaming(monkeypatch)
    seen=[]
    async def on_chunk(chunk):seen.append(chunk)
    with pytest.raises(s.HTTPException) as exc:
        await s.stream_worker(FakeClient(['data: '+json.dumps(CHUNK)]),'url',{}, {},on_chunk)
    assert exc.value.status_code==502
    assert seen

@pytest.mark.asyncio
async def test_missing_finish_reason_from_worker_rejected(monkeypatch):
    s=streaming(monkeypatch)
    with pytest.raises(s.HTTPException) as exc:
        await s.stream_worker(FakeClient(['data: '+json.dumps({'choices':[{'index':0,'delta':{'content':'x'}}]}),'data: [DONE]']), 'url',{}, {},lambda c:asyncio.sleep(0))
    assert exc.value.status_code==502

@pytest.mark.asyncio
async def test_completed_worker_stream_passes(monkeypatch):
    s=streaming(monkeypatch)
    async def on_chunk(c):pass
    response=await s.stream_worker(FakeClient(['data: '+json.dumps(CHUNK),'data: [DONE]']),'url',{}, {},on_chunk)
    assert response['choices'][0]['message']['content']=='Hello'

@pytest.mark.asyncio
async def test_public_stream_error_does_not_send_done(monkeypatch):
    s=streaming(monkeypatch)
    class Fabric:
        async def chat(self,*args,**kwargs):
            raise RuntimeError('synthetic worker loss')
    response=s.public_stream(Fabric(),'model',[], 'llama_cpp', 16,{})
    data=b''.join([part async for part in response.body_iterator])
    assert b'synthetic worker loss' in data
    assert b'[DONE]' not in data

@pytest.mark.asyncio
async def test_public_stream_success_has_done(monkeypatch):
    s=streaming(monkeypatch)
    class Fabric:
        async def chat(self,*args,**kwargs):
            return {'execution_plane':'solo-local-compute','message':'Hi','request_id':'ok'}
    response=s.public_stream(Fabric(),'model',[], 'llama_cpp', 16,{})
    data=b''.join([part async for part in response.body_iterator])
    assert b'[DONE]' in data and b'Hi' in data


def helper_functions():
    tree=ast.parse(HELPER.read_text())
    names={'_app_install_locked','_openwebui_pypi_spec'}
    funcs=[v for v in tree.body if isinstance(v,ast.FunctionDef) and v.name in names]
    assert len(funcs)==2
    scope={'__builtins__':__builtins__,'Path':Path,'subprocess':subprocess,'re':__import__('re'),'secrets':__import__('secrets')}
    mod=ast.Module(body=funcs,type_ignores=[])
    exec(compile(mod,str(HELPER),'exec'),scope)
    return scope


def test_native_repair_reuses_installed_version(tmp_path):
    h=helper_functions()
    home=tmp_path/'webui';python=home/'venv/bin/python';python.parent.mkdir(parents=True);python.write_text('')
    h['aim_env']=lambda:{}
    class P: returncode=0;stdout='0.6.26\n'
    h['subprocess']=types.SimpleNamespace(run=lambda *args,**kwargs:P())
    assert h['_openwebui_pypi_spec'](home)=='open-webui==0.6.26'


def test_native_invalid_explicit_version_refused(tmp_path):
    h=helper_functions();h['aim_env']=lambda:{'AIM_OPENWEBUI_PYPI_VERSION':'latest;rm -rf /'}
    with pytest.raises(RuntimeError,match='Invalid'):
        h['_openwebui_pypi_spec'](tmp_path)


def docker_case(tmp_path, env=None, running=True, mount='/app/backend/data', network='host'):
    h=helper_functions()
    h['APP_ROOT']=tmp_path
    h['_docker_inspect']=lambda name:{'State':{'Running':running}, 'Mounts':[{'Destination':mount,'Source':str(tmp_path/'open-webui/data')}],
        'HostConfig':{'NetworkMode':network},'Config':{'Env':[f'{k}={v}' for k,v in (env or {}).items()]}}
    h['secrets']=__import__('secrets')
    h['_openwebui_docker_existing_secret']=lambda value:value['WEBUI_SECRET_KEY']
    return h


@pytest.mark.parametrize('running,mount,network,expected',[
    (False,'/app/backend/data','host','stopped'),
    (True,'/extra','host','mounts'),
    (True,'/app/backend/data','private-swarm','networking'),
])
def test_docker_unsafe_replacement_refused_before_changes(tmp_path,running,mount,network,expected):
    h=docker_case(tmp_path,{'WEBUI_SECRET_KEY':'old-secret'},running,mount,network)
    manifest={'id':'open-webui','env':{},'network_mode':'host'}
    with pytest.raises(RuntimeError,match=expected):
        h['_app_install_locked'](manifest,tmp_path)
    assert manifest['env']=={}


def test_docker_rotation_refused_before_changes(tmp_path):
    h=docker_case(tmp_path,{'WEBUI_SECRET_KEY':'old-secret'})
    manifest={'id':'open-webui','env':{'WEBUI_SECRET_KEY':'different'},'network_mode':'host'}
    with pytest.raises(RuntimeError,match='rotation'):
        h['_app_install_locked'](manifest,tmp_path)


def test_docker_implicit_secret_is_recovered_before_changes(tmp_path):
    h=docker_case(tmp_path,{'WEBUI_SECRET_KEY':'stable-secret'})
    manifest={'id':'open-webui','env':{},'network_mode':'host'}
    h['_snapshot_text_file']=lambda p: (_ for _ in ()).throw(RuntimeError('AFTER-SECURITY-PREFLIGHT'))
    with pytest.raises(RuntimeError,match='AFTER-SECURITY-PREFLIGHT'):
        h['_app_install_locked'](manifest,tmp_path)
    assert manifest['env']['WEBUI_SECRET_KEY']=='stable-secret'


def test_fresh_docker_install_gets_persistent_secret(tmp_path):
    h=helper_functions();h['APP_ROOT']=tmp_path;h['_docker_inspect']=lambda name:None
    manifest={'id':'open-webui','env':{},'network_mode':'host'}
    h['_snapshot_text_file']=lambda p: (_ for _ in ()).throw(RuntimeError('AFTER-SECURITY-PREFLIGHT'))
    with pytest.raises(RuntimeError,match='AFTER-SECURITY-PREFLIGHT'):
        h['_app_install_locked'](manifest,tmp_path)
    assert len(manifest['env']['WEBUI_SECRET_KEY'])>=48


def test_native_reinstall_does_not_reset_persistent_settings():
    source=HELPER.read_text()
    assert "'RESET_CONFIG_ON_START': 'True' if not env_file.exists()" in source
    assert "'--upgrade', 'open-webui'" not in source
