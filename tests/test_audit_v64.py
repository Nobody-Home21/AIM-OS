"""Failure injection for the v64 source audit; no host installs or power actions."""
import asyncio
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import signal
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
import pytest
from aim_mesh import cache_v56 as cache, librechat_v63 as libre, model_store_v59 as models

ROOT = Path(__file__).resolve().parents[1]

def broker():
    loader = importlib.machinery.SourceFileLoader('audit_broker', str(ROOT/'core/aim-os-v05/bin/aim-os-privileged-broker-v14'))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec);loader.exec_module(module)
    return module

@pytest.fixture
def chat(tmp_path, monkeypatch):
    monkeypatch.setattr(libre, 'ROOT', tmp_path/'chat')
    monkeypatch.setattr(libre, 'AIM_ENV', tmp_path/'aim.env')
    libre.AIM_ENV.write_text('AIM_INTERFACE_KEY=fixture-key-123456789\n')
    from aim_mesh import runtime_policy_v62 as runtime
    monkeypatch.setattr(runtime, 'require_exclusive', lambda *a, **k: None)
    monkeypatch.setattr(libre, 'wait_ready', lambda: None)

def test_linux_wrapper_works_after_windows_extraction():
    result = subprocess.run(['bash', str(ROOT/'Install-Linux.sh'), '--help'], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr

@pytest.mark.parametrize('verb', ['install', 'start', 'restart'])
def test_chat_health_failure_does_not_report_running(chat, monkeypatch, verb):
    if verb != 'install':libre.configure();libre.receipt(True, True)
    monkeypatch.setattr(libre, 'wait_ready', lambda: (_ for _ in ()).throw(RuntimeError('not ready')))
    with pytest.raises(RuntimeError, match='not ready'):libre.action(verb, lambda a: None)
    assert libre.status()['installed'] and not libre.status()['running']
    assert libre.status().get('health_error')

def test_chat_sync_waits_for_readiness(chat, monkeypatch):
    libre.action('install', lambda a: None)
    libre.AIM_ENV.write_text('AIM_INTERFACE_KEY=rotated-key-123456789\n')
    monkeypatch.setattr(libre, 'wait_ready', lambda: (_ for _ in ()).throw(RuntimeError('new credentials failed')))
    with pytest.raises(RuntimeError, match='new credentials failed'):libre.sync(lambda a: None)

def test_chat_sync_and_lifecycle_share_lock(chat):
    libre.action('install', lambda a: None)
    libre.AIM_ENV.write_text('AIM_INTERFACE_KEY=rotated-key-123456789\n')
    import fcntl
    entered=threading.Event();errors=[]
    def sync():
        try:libre.sync(lambda a: entered.set())
        except BaseException as exc:errors.append(exc)
    with (libre.ROOT/'.lifecycle.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        thread=threading.Thread(target=sync);thread.start()
        try:assert not entered.wait(.1)
        finally:fcntl.flock(lock, fcntl.LOCK_UN)
    thread.join(5)
    assert not thread.is_alive() and not errors and entered.is_set()

@pytest.mark.parametrize('bad', ['[]', 'null', '42'])
def test_chat_malformed_receipt_is_diagnostic(chat, bad):
    libre.ROOT.mkdir();(libre.ROOT/'manifest.installed.json').write_text(bad)
    status=libre.status()
    assert isinstance(status, dict) and not status['running'] and status.get('error')

def test_broker_kills_descendant_group_after_leader_exits(monkeypatch):
    module=broker();calls=[]
    monkeypatch.setattr(module.os, 'killpg', lambda *args: calls.append(args))
    module._kill_group(SimpleNamespace(pid=12345,poll=lambda:0), signal.SIGKILL)
    assert calls == [(12345, signal.SIGKILL)]

def test_broker_sets_client_io_deadline(monkeypatch):
    module=broker();timeouts=[]
    class Connection:
        def settimeout(self, value):timeouts.append(value)
        def recv(self, size):raise TimeoutError('idle')
        def sendall(self, value):pass
        def close(self):pass
    monkeypatch.setattr(module, '_peer_uid', lambda c: 1000)
    module._handle(Connection(),1000)
    assert timeouts and 0 < timeouts[0] <= 30

@pytest.mark.parametrize('raw', ['[]', 'null', '"wrong"'])
def test_cache_corrupt_configuration_fails_closed(tmp_path, monkeypatch, raw):
    path=tmp_path/'cache.json';path.write_text(raw);monkeypatch.setattr(cache,'CONFIG',path)
    assert not cache.config()['enabled']

def test_cache_rejects_unsafe_persisted_path(tmp_path, monkeypatch):
    path=tmp_path/'cache.json';path.write_text(json.dumps({'enabled':True,'path':'/etc'}));monkeypatch.setattr(cache,'CONFIG',path)
    assert not cache.config()['enabled']

def test_cache_lookup_rejects_equal_length_corruption(tmp_path, monkeypatch):
    monkeypatch.setattr(cache, 'config', lambda:{'enabled':True,'path':str(tmp_path),'max_bytes':1024,'ttl_seconds':60})
    key=cache.digest(['scope',{},[{'role':'user','content':'hello'}],{}]);path=tmp_path/(key+'.bin')
    path.write_bytes(b'corrupt!');path.with_suffix('.json').write_text(json.dumps({'size':8,'sha256':hashlib.sha256(b'original').hexdigest()}))
    assert cache.SnapshotCache().lookup('scope',{},[{'role':'user','content':'hello'}],{}) is None

@pytest.mark.parametrize('raw',['[]','null','{"layers":[null]}'])
def test_model_inventory_skips_malformed_manifest(tmp_path, monkeypatch, raw):
    monkeypatch.setattr(models,'ROOT',tmp_path)
    path=models.manifest('fixture');path.parent.mkdir(parents=True);path.write_text(raw)
    assert models.inventory()==[]

def test_broker_reaps_real_descendant_and_reports_timeout(tmp_path, monkeypatch):
    import socket,sys
    module=broker();helper=tmp_path/'helper'
    helper.write_text('#!'+sys.executable+'\nimport os,time\nif os.fork()==0: time.sleep(30)\nelse: os._exit(0)\n')
    helper.chmod(0o755);monkeypatch.setattr(module,'HELPER',str(helper))
    original=threading.Timer
    monkeypatch.setattr(module.threading,'Timer',lambda interval, fn:original(.1,fn))
    server,client=socket.socketpair();client.settimeout(3)
    thread=threading.Thread(target=module._handle,args=(server,os.getuid()),daemon=True);thread.start()
    try:
        client.sendall(b'{"argv":["system","status"],"timeout":5}\n')
        with client.makefile('r') as stream:events=[json.loads(line) for line in stream]
        assert events[-1]=={'type':'exit','returncode':124}
    finally:client.close();thread.join(3)
    assert not thread.is_alive()

def test_broker_real_idle_connection_expires(monkeypatch):
    import socket
    module=broker();monkeypatch.setattr(module,'CLIENT_IO_TIMEOUT',.05)
    server,client=socket.socketpair();client.settimeout(1)
    thread=threading.Thread(target=module._handle,args=(server,os.getuid()),daemon=True);thread.start()
    try:assert json.loads(client.recv(4096))['type']=='error'
    finally:client.close();thread.join(2)
    assert not thread.is_alive()

def test_invalid_worker_resume_does_not_evict_existing_models(tmp_path,monkeypatch):
    from aim_mesh import worker_cache_v59 as worker
    evictions=[];monkeypatch.setattr(worker,'make_room',lambda *a:evictions.append(a))
    digest='a'*64;target=tmp_path/(digest+'.gguf')
    class Request:
        headers={'X-AIM-Artifact-Offset':'999'}
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        asyncio.run(worker.stage(Request(),{'claims':{'sha256':digest,'size':100}},target,asyncio.Lock()))
    assert exc.value.status_code==400 and not evictions

def test_oversized_worker_upload_removes_poisoned_partial(tmp_path,monkeypatch):
    from aim_mesh import worker_cache_v59 as worker
    from fastapi import HTTPException
    monkeypatch.setattr(worker,'make_room',lambda *a:None)
    digest='a'*64;target=tmp_path/(digest+'.gguf')
    class Request:
        headers={}
        async def stream(self):yield b'larger than three'
    with pytest.raises(HTTPException) as exc:
        asyncio.run(worker.stage(Request(),{'claims':{'sha256':digest,'size':3}},target,asyncio.Lock()))
    assert exc.value.status_code==413 and not target.exists() and not list(tmp_path.glob('*.part'))

def test_daily_maintenance_checks_without_installing_packages():
    # Execute the actual routine update branch with a command-recording timeout.
    source=(ROOT/'linux-builder/installer/aim-os-update.sh').read_text()
    begin=source.index('if [[ -x /usr/local/sbin/aim-os-node-helper-v05 ]]')
    script='set -eu\ntimeout(){ printf "%s\\n" "$*"; }\n'+source[begin:]
    script=script.replace('>/var/log/aim-os-background-update.log 2>&1','')
    result=subprocess.run(['bash','-c',script],text=True,capture_output=True,timeout=5)
    assert result.returncode==0 and ('updates-check' in result.stdout or ' update' in result.stdout)
    assert ' upgrade' not in result.stdout and ' install' not in result.stdout

def test_power_keeps_firstboot_lock_until_schedule_returns(tmp_path,monkeypatch):
    from aim_mesh import system_power_v63 as power
    import fcntl
    monkeypatch.setattr(power,'FIRSTBOOT_LOCK',tmp_path/'firstboot.lock')
    monkeypatch.setattr(power.os,'geteuid',lambda:0)
    monkeypatch.setattr(power.subprocess,'run',lambda *a,**k:SimpleNamespace(returncode=3))
    def run(args):
        with power.FIRSTBOOT_LOCK.open('a') as lock:
            with pytest.raises(BlockingIOError):fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    assert power.schedule('restart',run)['accepted']

def test_broker_queued_request_respects_deadline():
    module=broker();lock=module.RESOURCE_LOCKS['configuration'];lock.acquire()
    try:
        with pytest.raises(RuntimeError,match='maintenance lock'):
            with module.execution_locks(['model','pull'],timeout=.01):pytest.fail('Must not execute')
    finally:lock.release()

@pytest.mark.parametrize('event',[{'type':'exit'}, {'type':'exit','returncode':False}, []])
def test_client_rejects_malformed_broker_exit(monkeypatch,event):
    from aim_mesh import privileged_client_v14 as client
    import io
    class FakeSocket:
        def __enter__(self):return self
        def __exit__(self,*a):pass
        def settimeout(self,*a):pass
        def connect(self,*a):pass
        def sendall(self,*a):pass
        def makefile(self,*a,**k):return io.StringIO(json.dumps(event)+'\n')
    monkeypatch.setattr(client.socket,'socket',lambda *a:FakeSocket())
    with pytest.raises(RuntimeError):client.run_helper(['system','status'])

@pytest.mark.parametrize('path',['/aim/v05/overview','/aim/v1/enrollment-tokens','/aim/v63/system/power/shutdown'])
def test_bootstrap_key_cannot_call_management_or_native_mesh_routes(path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from aim_mesh.bootstrap_guard_v64 import install_bootstrap_guard
    app=FastAPI();executions=[]
    @app.post(path)
    def operation():executions.append(True);return {'accepted':True}
    install_bootstrap_guard(app);install_bootstrap_guard(app)
    with TestClient(app) as client:
        result=client.post(path,headers={'Authorization':'Bearer aim-bootstrap-'+'a'*32})
        assert result.status_code==403 and not executions
        assert client.post(path,headers={'Authorization':'Bearer permanent-test-key'}).status_code==200

@pytest.mark.parametrize('path',['/aim/v53/bootstrap/verify','/aim/v53/bootstrap/complete'])
def test_bootstrap_guard_allows_setup_to_authenticate_itself(path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from aim_mesh.bootstrap_guard_v64 import install_bootstrap_guard
    app=FastAPI()
    @app.post(path)
    def setup():return {'delegated_to_setup_authentication':True}
    install_bootstrap_guard(app)
    with TestClient(app) as client:
        assert client.post(path,headers={'Authorization':'Bearer aim-bootstrap-'+'a'*32}).json()['delegated_to_setup_authentication']

@pytest.mark.parametrize('size',[0,-1,True,'4',4*1024**3+1])
def test_worker_snapshot_rejects_invalid_signed_size(tmp_path,monkeypatch,size):
    import httpx
    from fastapi import FastAPI
    from aim_mesh import node_control_v05 as node
    monkeypatch.setattr(cache,'WORKER',tmp_path/'kv')
    monkeypatch.setattr(node,'_require_workload_lease',lambda *a:{'request_id':'owner','claims':{'size':size,'sha256':'a'*64}})
    async def run():
        app=FastAPI();app.state.safety_v56={'owner':{'request_id':'owner','role':'leader'},'guard':asyncio.Lock()}
        cache.install_worker_cache(app)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://fixture') as client:
            result=await client.post('/aim/v56/node/kv/owner',content=b'data')
            assert result.status_code==400 and not cache.WORKER.exists()
    asyncio.run(run())

def test_concurrent_worker_snapshots_restore_their_own_verified_bytes(tmp_path,monkeypatch):
    import httpx,time
    from fastapi import FastAPI
    from aim_mesh import node_control_v05 as node
    monkeypatch.setattr(cache,'WORKER',tmp_path/'kv');restored=[]
    def lease(app,request,operation):
        return {'request_id':'owner','claims':{'size':5,'sha256':request.headers['X-Fixture-Checksum']}}
    monkeypatch.setattr(node,'_require_workload_lease',lease)
    class Backend:
        def __init__(self,**kwargs):assert kwargs['trust_env'] is False
        async def __aenter__(self):return self
        async def __aexit__(self,*a):pass
        async def post(self,url,json):
            await asyncio.sleep(.01)
            restored.append((cache.WORKER/json['filename']).read_bytes())
            return SimpleNamespace(is_success=True,json=lambda:{'n_restored':5})
    monkeypatch.setattr(cache,'httpx',SimpleNamespace(AsyncClient=Backend))
    async def run():
        app=FastAPI();app.state.safety_v56={'owner':{'request_id':'owner','role':'leader','expires_at':time.time()+60},'guard':asyncio.Lock()}
        cache.install_worker_cache(app)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://fixture') as client:
            responses=await asyncio.gather(*(client.post('/aim/v56/node/kv/owner',content=data,headers={'X-Fixture-Checksum':hashlib.sha256(data).hexdigest()}) for data in [b'alpha',b'bravo']))
            assert all(r.status_code==200 and r.json()['restored'] for r in responses)
        assert sorted(restored)==[b'alpha',b'bravo']
        assert not list(cache.WORKER.glob('*.part'))
    asyncio.run(run())
