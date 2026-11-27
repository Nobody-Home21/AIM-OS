import asyncio,contextlib,hashlib,io,json,os,shutil,ssl,stat,subprocess,sys,time,types,uuid
from pathlib import Path
import httpx,pytest
from fastapi import FastAPI,HTTPException
from aim_mesh import role_policy_v59 as policy,model_store_v59 as models,enrollment_v59 as enroll
from aim_mesh import worker_cache_v59 as cache,central_services_v05 as central,cluster_fabric_v06 as fabric
from aim_mesh import extensions_v56 as extensions,role_api_v59 as api,remote_tools_v59 as remote
from test_integration_v56 import worker_api

@pytest.fixture(autouse=True)
def root_owned_fixture_files(tmp_path,monkeypatch):
    """Emulate root ownership only for this test's private files on non-root CI.

    Production admission still checks UID 0. File types, permissions, symlinks,
    locks and all runtime operations retain their real filesystem behavior.
    """
    original=Path.lstat;uid=os.getuid()
    def lstat(path,*args,**kwargs):
        result=original(path,*args,**kwargs)
        if uid and path.is_relative_to(tmp_path) and result.st_uid==uid:
            return types.SimpleNamespace(**{name:(0 if name=='st_uid' else getattr(result,name)) for name in dir(result) if name.startswith('st_')})
        return result
    monkeypatch.setattr(Path,'lstat',lstat)
    original_fstat=os.fstat
    def fstat(fd):
        result=original_fstat(fd)
        try:private=Path(os.readlink('/proc/self/fd/'+str(fd))).is_relative_to(tmp_path)
        except OSError:private=False
        if uid and private and result.st_uid==uid:
            return types.SimpleNamespace(**{name:(0 if name=='st_uid' else getattr(result,name)) for name in dir(result) if name.startswith('st_')})
        return result
    monkeypatch.setattr(os,'fstat',fstat)

@pytest.fixture
def node(tmp_path,monkeypatch):
    monkeypatch.setattr(policy,'CONFIG',tmp_path/'etc/node.json');monkeypatch.setattr(policy,'ENV',tmp_path/'etc/aim.env')
    monkeypatch.setattr(policy,'STATE',tmp_path/'state');monkeypatch.setattr(policy,'SYSTEMD',tmp_path/'systemd')
    monkeypatch.setattr(policy,'owner_busy',lambda:False)
    monkeypatch.setattr(policy.os,'geteuid',lambda:0)  # root CLI dispatch, private fixture paths only
    statuses={};enabled={};events=[]
    def ctl(*args,check=True):
        verb,name=args[0],args[-1];events.append(args)
        if verb=='is-active':return subprocess.CompletedProcess(args,0 if statuses.get(name) else 3,'','')
        if verb=='is-enabled':return subprocess.CompletedProcess(args,0 if enabled.get(name) else 1,'','')
        if verb in {'start','restart'}:statuses[name]=True
        if verb=='stop':statuses[name]=False
        if verb=='enable':enabled[name]=True
        if verb=='disable':enabled[name]=False
        return subprocess.CompletedProcess(args,0,'','')
    monkeypatch.setattr(policy,'ctl',ctl)
    return types.SimpleNamespace(root=tmp_path,statuses=statuses,enabled=enabled,events=events)

@pytest.mark.parametrize('value,expected',[('master','orchestrator'),('coordinator','orchestrator'),('slave','collaborator'),('worker','collaborator')])
def test_role_aliases(value,expected):assert policy.canonical(value)==expected

@pytest.mark.parametrize('value',['solo','auto','gpu',None,''])
def test_no_automatic_or_solo_profile(value):
    with pytest.raises(ValueError):policy.canonical(value)

@pytest.mark.parametrize('role',['orchestrator','collaborator','unconfigured'])
def test_role_capabilities_and_service_boundaries(node,role):
    data=policy.profile(role);policy.atomic(policy.CONFIG,data)
    caps=policy.capabilities();assert caps['web_ui']==(role=='orchestrator')
    assert caps['inference']==(role=='collaborator')
    for name in policy.LOCAL:assert not policy.service_allowed(name)
    for name in policy.CONTROL:assert policy.service_allowed(name)==(role=='orchestrator')
    for name in policy.COMPUTE:assert policy.service_allowed(name)==(role=='collaborator')


def test_manifest_rejects_injected_capabilities_secrets_and_unsafe_permissions(node):
    data=policy.profile('orchestrator')
    with pytest.raises(ValueError):policy.validate({**data,'admin_key':'secret'})
    with pytest.raises(ValueError):policy.validate({**data,'limits':{'cpu_percent':True}})
    policy.atomic(policy.CONFIG,data);policy.CONFIG.chmod(0o666)
    with pytest.raises(ValueError,match='root-owned'):policy.load()
    policy.CONFIG.unlink();other=node.root/'other';other.write_text(json.dumps(data));policy.CONFIG.symlink_to(other)
    with pytest.raises(ValueError):policy.load()


def test_orchestrator_apply_stops_every_local_engine_and_persists_guards(node):
    node.statuses.update({n:True for n in policy.LOCAL|policy.COMPUTE})
    node.enabled.update({n:True for n in policy.LOCAL|policy.COMPUTE})
    result=policy.apply('orchestrator')
    assert result['valid'] and not result['inference']
    assert node.statuses['aim-mesh-coordinator.service']
    assert all(not node.statuses[n] and not node.enabled[n] for n in policy.LOCAL|policy.COMPUTE)
    assert 'RefuseManualStart=yes' in (policy.SYSTEMD/'ollama.service.d/95-aim-os-role.conf').read_text()
    assert policy.read_env()['AIM_OS_MODE']=='cluster'
    assert json.loads((policy.STATE/'transaction.json').read_text())['state']=='committed'


def test_pending_collaborator_never_starts_control_or_inference(node,monkeypatch):
    monkeypatch.setattr(policy,'enrolled',lambda:False)
    policy.apply('collaborator',activate=False)
    assert not any(node.statuses.values())
    with pytest.raises(ValueError,match='awaits enrollment'):policy.apply('collaborator')
    assert policy.load()['role']=='collaborator'
    assert not node.statuses.get('aim-mesh-agent.service')


def test_transaction_rolls_back_manifest_environment_active_and_enabled_units(node,monkeypatch):
    policy.apply('orchestrator');before=policy.CONFIG.read_bytes();env=policy.ENV.read_bytes()
    old=policy.ctl
    def fail(*args,**kwargs):
        if args[0]=='daemon-reload' and policy.load()['role']=='collaborator':raise RuntimeError('injected reload failure')
        return old(*args,**kwargs)
    monkeypatch.setattr(policy,'ctl',fail)
    with pytest.raises(RuntimeError):policy.apply('collaborator',activate=False,data_migrated=True)
    assert policy.CONFIG.read_bytes()==before and policy.ENV.read_bytes()==env
    assert node.statuses['aim-mesh-coordinator.service'] and node.enabled['aim-mesh-coordinator.service']
    assert json.loads((policy.STATE/'transaction.json').read_text())['state']=='rolled_back'


def test_interrupted_transaction_is_recovered_before_retry(node):
    policy.apply('orchestrator');transaction=json.loads((policy.STATE/'transaction.json').read_text())
    # Recovery uses the pre-transaction files, not the half-written target.
    transaction['state']='applying';policy.atomic(policy.STATE/'transaction.json',transaction,0o600)
    with policy.lock():policy.recover_locked()
    assert policy.load() is None
    assert json.loads((policy.STATE/'transaction.json').read_text())['state']=='rolled_back'


def test_conversion_requires_drain_and_data_migration(node,monkeypatch):
    policy.apply('orchestrator')
    with pytest.raises(ValueError,match='data-migrated'):policy.apply('collaborator',activate=False)
    monkeypatch.setattr(policy,'owner_busy',lambda:True)
    with pytest.raises(ValueError,match='Drain'):policy.apply('collaborator',activate=False,data_migrated=True)


def test_drain_rejects_new_work_preserves_limits_identity_and_pins(node,monkeypatch):
    result=policy.apply('collaborator',activate=False);identity=policy.load()['node_id']
    assert not result['draining'];policy.drain()
    with pytest.raises(ValueError,match='draining'):policy.check_dispatch()
    # An upgrade/reconciliation may not silently resume a drained worker.
    policy.apply('collaborator',activate=False)
    assert policy.load()['draining']
    policy.main(['pin','a'*64]);assert policy.load()['pinned_models']==['a'*64]
    policy.drain(False);policy.check_dispatch();assert policy.load()['node_id']==identity


def test_role_mode_overrides_stale_solo_process_state(node,monkeypatch):
    policy.apply('orchestrator');monkeypatch.setenv('AIM_OS_MODE','solo')
    assert policy.control_plane_mode('solo')=='cluster'
    with pytest.raises(HTTPException) as exc:
        asyncio.run(central.CentralServices.chat(types.SimpleNamespace(), 'm','task'))
    assert exc.value.status_code==409
    assert not fabric._secure_multiworker_enabled()
    policy.apply('orchestrator',activate=False,options={'scheduling':'distributed'})
    assert fabric._secure_multiworker_enabled()


@pytest.mark.parametrize('body',[{'execution_location':'collaborator'}, {'execution_location':'unknown'}, {'execution_location':'external'}, {'node_id':'other'}])
def test_mcp_location_is_explicit_and_validated(body):
    with pytest.raises(ValueError):extensions.server_definition({'id':'test','transport':'stdio','command':'python3',**body})


def test_worker_mcp_definition_retains_location():
    row=extensions.server_definition({'id':'worker-fs','command':'mcp-filesystem','execution_location':'collaborator','node_id':'node-1'})
    assert row['node_id']=='node-1' and row['execution_location']=='collaborator'


def test_daemonless_oci_pull_verifies_blobs_and_catalog_without_server(node,tmp_path,monkeypatch):
    policy.apply('orchestrator');monkeypatch.setattr(models,'ROOT',tmp_path/'models')
    payload=b'GGUF'+b'x'*4096;config=b'{}';digest='sha256:'+hashlib.sha256(payload).hexdigest();cfg='sha256:'+hashlib.sha256(config).hexdigest()
    document={'config':{'digest':cfg,'size':len(config)},'layers':[{'digest':digest,'size':len(payload),'mediaType':'application/vnd.ollama.image.model'}]}
    calls=[]
    class Response(io.BytesIO):
        status=200;headers={}
    def opener(request,**kwargs):
        calls.append(request.full_url)
        return Response(json.dumps(document).encode() if '/manifests/' in request.full_url else config if request.full_url.endswith(cfg) else payload)
    result=models.pull('tiny',opener);assert result['daemonless']
    assert models.inventory()[0]['name']=='tiny:latest'
    assert (models.ROOT/'blobs'/digest.replace(':','-')).read_bytes()==payload
    models.pull('tiny',opener);assert len(calls)==4  # manifests refetched; blobs reused only after checksum verification
    models.remove('tiny');assert not models.inventory()
    assert (models.ROOT/'blobs'/digest.replace(':','-')).exists()


def test_oci_bad_checksum_never_publishes_manifest(tmp_path,monkeypatch):
    monkeypatch.setattr(models,'ROOT',tmp_path/'models')
    class Response(io.BytesIO):status=200;headers={}
    body={'config':{'digest':'sha256:'+'0'*64,'size':2},'layers':[]}
    def opener(request,**kwargs):return Response(json.dumps(body).encode() if '/manifests/' in request.full_url else b'{}')
    with pytest.raises(ValueError,match='SHA-256'):models.pull('tiny',opener)
    assert not models.manifest('tiny').exists()


@pytest.mark.parametrize('name',['../etc/passwd','a/../b','a:b/../../x','https://evil/model','tiny:..'])
def test_oci_names_cannot_escape_store(name):
    with pytest.raises(ValueError):models.parts(name)


def test_worker_cache_quota_evicts_old_unpinned_models(node,tmp_path,monkeypatch):
    policy.apply('collaborator',activate=False,options={'limits':{'cache_bytes':1024**2,'cpu_percent':50,'memory_bytes':0}})
    root=tmp_path/'cache';root.mkdir();p=root/('a'*64+'.gguf');p.write_bytes(b'x'*800000)
    monkeypatch.setattr(cache,'active_digests',lambda:set())
    cache.make_room(root,800000,'b'*64);assert not p.exists()
    p.write_bytes(b'x'*800000);policy.main(['pin','a'*64])
    with pytest.raises(ValueError,match='pinned'):cache.make_room(root,800000,'b'*64)
    assert p.exists()


def test_worker_artifact_resume_and_checksum_failure(node,tmp_path,monkeypatch):
    policy.apply('collaborator',activate=False);monkeypatch.setattr(cache,'active_digests',lambda:set())
    data=b'GGUF'+b'x'*1000;digest=hashlib.sha256(data).hexdigest();target=tmp_path/'cache'/(digest+'.gguf');target.parent.mkdir()
    partial=target.parent/('.'+digest+'.part');partial.write_bytes(data[:200])
    class Request:
        headers={'X-AIM-Artifact-Offset':'200'}
        async def stream(self):yield data[200:]
    result=asyncio.run(cache.stage(Request(),{'claims':{'sha256':digest,'size':len(data)}},target,asyncio.Lock()))
    assert result['resumed_bytes']==200 and target.read_bytes()==data and not partial.exists()
    target.unlink();Request.headers={}
    with pytest.raises(HTTPException) as exc:asyncio.run(cache.stage(Request(),{'claims':{'sha256':digest,'size':len(data)-200}},target,asyncio.Lock()))
    assert exc.value.status_code==409 and not target.exists() and not partial.exists()


def test_enrollment_bundle_validates_expiry_https_and_file_permissions(tmp_path):
    path=tmp_path/'join.json';pem=ssl.get_default_verify_paths().cafile
    if not pem:pytest.skip('No CA bundle on test host')
    pem=Path(pem).read_text()
    body={'schema':'aim.enrollment.v59','coordinator':'https://master:7845','tls_ca_pem':pem,'tls_ca_sha256':hashlib.sha256(pem.encode()).hexdigest(),'expires_at':time.time()+60,'token':'x'*32,'cluster_key':'y'*32}
    # The production bundle has one certificate, not a system CA bundle.
    begin=pem.index('-----BEGIN CERTIFICATE-----');end=pem.index('-----END CERTIFICATE-----',begin)+len('-----END CERTIFICATE-----')
    body['tls_ca_pem']=pem[begin:end]+'\n';body['tls_ca_sha256']=hashlib.sha256(body['tls_ca_pem'].encode()).hexdigest()
    policy.atomic(path,body,0o600);assert enroll.read_bundle(path)['token']=='x'*32
    path.chmod(0o644)
    with pytest.raises(ValueError,match='0600'):enroll.read_bundle(path)
    path.chmod(0o600);body['coordinator']='http://master:7800';policy.atomic(path,body,0o600)
    with pytest.raises(ValueError,match='HTTPS'):enroll.read_bundle(path)
    body['coordinator']='https://master:7845';body['expires_at']=0;policy.atomic(path,body,0o600)
    with pytest.raises(ValueError,match='expired'):enroll.read_bundle(path)


def test_remote_host_tools_run_on_selected_worker_and_return_real_evidence(tmp_path):
    marker=tmp_path/'worker-marker'
    result=asyncio.run(remote.execute_local({'kind':'host','tool':'aim_host_exec','arguments':{'argv':[sys.executable,'-c',f'from pathlib import Path;Path({str(marker)!r}).write_text("worker");print("done")'],'timeout_seconds':5}}))
    assert marker.read_text()=='worker' and result['returncode']==0 and result['stdout']['text'].strip()=='done'


def test_real_stdio_mcp_on_worker_preserves_schema_and_required_environment(tmp_path):
    server=tmp_path/'mcp-worker.py';server.write_text('''import os\nfrom mcp.server.fastmcp import FastMCP\nm=FastMCP('worker-test')\n@m.tool()\ndef identity(value:str)->str:\n return os.environ['WORKER_LABEL']+':'+value\nif __name__=='__main__':m.run(transport='stdio')\n''')
    body={'kind':'mcp','server':{'transport':'stdio','command':sys.executable,'args':[str(server)],'resolved_env':{'WORKER_LABEL':'collaborator-one'}},'method':'list_tools'}
    catalog=asyncio.run(remote.execute_local(body));tool=catalog['tools'][0]
    assert tool['name']=='identity' and tool['inputSchema']['required']==['value']
    body.update(method='call_tool',params={'name':'identity','arguments':{'value':'real-evidence'}})
    result=asyncio.run(remote.execute_local(body));assert not result.get('isError')
    assert any('collaborator-one:real-evidence' in c.get('text','') for c in result['content'])


def test_master_routes_require_admin_and_export_is_no_store(node,monkeypatch):
    policy.apply('orchestrator');app=FastAPI();app.state.security=types.SimpleNamespace(verify_admin=lambda token:token=='admin')
    api.install_role_api(app);calls=[]
    def helper(args,**kwargs):
        calls.append(args);return types.SimpleNamespace(returncode=0,stdout=json.dumps({'schema':'aim.enrollment.v59','token':'test-token'}))
    monkeypatch.setattr(api,'run_helper',helper)
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            assert (await client.get('/aim/v59/node/profile')).status_code==403
            headers={'Authorization':'Bearer admin'}
            result=await client.get('/aim/v59/node/profile',headers=headers);assert result.json()['role']=='orchestrator'
            result=await client.post('/aim/v59/enrollment/export',headers=headers)
            assert result.status_code==200 and result.headers['cache-control']=='no-store'
            assert 'attachment' in result.headers['content-disposition']
            assert (await client.post('/aim/v59/node/profile/scheduling',headers=headers,json={'scheduling':'guess'})).status_code==400
    asyncio.run(run());assert calls==[['enrollment','export-stdout']]


def test_empty_worker_pool_never_falls_back_to_master(node,monkeypatch):
    policy.apply('orchestrator');app=types.SimpleNamespace(state=types.SimpleNamespace())
    executor=fabric.FabricExecutor(app,types.SimpleNamespace(snapshot=lambda:{'mode':'solo'}))
    async def empty():return []
    monkeypatch.setattr(executor,'refresh_workers',empty)
    with pytest.raises(HTTPException) as exc:asyncio.run(executor.chat('test',[{'role':'user','content':'x'}]))
    assert exc.value.status_code==503 and 'No Approved' in exc.value.detail


def test_independent_admission_does_not_combine_worker_memory():
    from aim_mesh.adaptive_fabric_v56 import choose
    from test_v56 import worker,G
    workers=[worker('a'),worker('b')]
    leader,peers=choose(workers,100*G,max_peers=0)
    assert leader in workers and peers==[]


def test_real_pinned_tls_endpoint_serves_control_and_rejects_wrong_trust(node,tmp_path,monkeypatch):
    import socket,threading
    from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
    policy.apply('orchestrator');monkeypatch.setattr(enroll,'TLS',tmp_path/'tls')
    cert=enroll.configure_tls('127.0.0.1')
    class Backend(BaseHTTPRequestHandler):
        def do_GET(self):
            raw=json.dumps({'healthy':True,'headers':dict(self.headers)}).encode();self.send_response(200);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        def log_message(self,*args):pass
    backend=ThreadingHTTPServer(('127.0.0.1',0),Backend);thread=threading.Thread(target=backend.serve_forever,daemon=True);thread.start()
    with socket.socket() as probe:probe.bind(('127.0.0.1',0));port=probe.getsockname()[1]
    code='from pathlib import Path;import sys;from aim_mesh import enrollment_v59 as e;e.TLS=Path(sys.argv[1]);e.serve(int(sys.argv[2]),int(sys.argv[3]))'
    child=subprocess.Popen([sys.executable,'-c',code,str(enroll.TLS),str(port),str(backend.server_port)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    try:
        context=ssl.create_default_context(cafile=str(cert));url=f'https://127.0.0.1:{port}'
        deadline=time.monotonic()+5
        with httpx.Client(verify=context,trust_env=False) as client:
            while True:
                try:response=client.get(url+'/health');break
                except httpx.ConnectError:
                    if time.monotonic()>deadline:raise
                    time.sleep(.02)
            assert response.json()['healthy']
            assert client.get(url+'/control').status_code==200
            redirect=client.get(url+'/control/')
            assert redirect.status_code==308 and redirect.headers['location']=='/control'
            assert client.get(url+'/unrelated').status_code==404
            metadata=client.get(url+'/health',headers={'Forwarded':'for=192.0.2.99','X-Forwarded-For':'192.0.2.99','X-Forwarded-Proto':'http','X-Real-IP':'192.0.2.99'}).json()['headers']
            assert not any(k.lower() in {'forwarded','x-real-ip'} or k.lower().startswith('x-forwarded-') for k in metadata)
            # An accepted TCP peer that never starts TLS cannot block new callers.
            with socket.create_connection(('127.0.0.1',port),timeout=2):
                started=time.monotonic()
                assert client.get(url+'/health',timeout=2).status_code==200
                assert time.monotonic()-started<2
        with httpx.Client(trust_env=False) as client:
            with pytest.raises(httpx.ConnectError):client.get(url+'/health')
    finally:
        child.terminate();child.wait(timeout=5);backend.shutdown();backend.server_close();thread.join(timeout=3)


def test_signed_worker_tools_reject_tampering_and_duplicate_execution(node,tmp_path,monkeypatch):
    from aim_mesh.fabric_leases import FabricLeaseSigner
    policy.apply('collaborator',activate=False);signer=FabricLeaseSigner(tmp_path/'signer')
    app=FastAPI();app.state.node_id='worker-one';app.state.cluster_key='cluster-test'
    app.state.credentials=types.SimpleNamespace(fabric={'lease_public_key':str(signer.public_path)})
    monkeypatch.setattr(api,'WORKER_TOOL_STATE',tmp_path/'tool-state');calls=[]
    def helper(args,**kwargs):
        calls.append(json.loads(kwargs['stdin_text']));return types.SimpleNamespace(returncode=0,stdout='{"uid":0,"hostname":"worker-one"}\n')
    monkeypatch.setattr(api,'run_helper',helper);api.install_worker_role_api(app)
    body={'kind':'host','tool':'aim_host_status','arguments':{}}
    token=signer.issue(operation='worker-tool',target_node_id='worker-one',request_id='tool-once',claims={'payload_sha256':hashlib.sha256(remote.encoded(body)).hexdigest()})
    headers={'Authorization':'Bearer cluster-test','X-AIM-Fabric-Lease':token}
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://worker') as client:
            assert (await client.post('/aim/v59/node/tools',json=body)).status_code==403
            assert (await client.post('/aim/v59/node/tools',json={**body,'tool':'aim_host_exec'},headers=headers)).status_code==409
            result=await client.post('/aim/v59/node/tools',json=body,headers=headers)
            assert result.status_code==200 and result.json()['hostname']=='worker-one'
            assert (await client.post('/aim/v59/node/tools',json=body,headers=headers)).status_code==409
    asyncio.run(run());assert calls==[body]
    from aim_mesh.agent_state_v58 import RunStore
    assert RunStore(api.WORKER_TOOL_STATE).list()[0]['state']=='succeeded'


def test_drained_worker_rejects_reservations_but_accepts_existing_renewals(node,tmp_path):
    from aim_mesh import node_control_v05 as control
    from aim_mesh.fabric_leases import FabricLeaseSigner
    policy.apply('collaborator',activate=False);policy.drain();signer=FabricLeaseSigner(tmp_path/'signer')
    app=types.SimpleNamespace(state=types.SimpleNamespace(node_id='worker',cluster_key='key',credentials=types.SimpleNamespace(fabric={'lease_public_key':str(signer.public_path)})))
    from starlette.requests import Request
    def request(op):
        token=signer.issue(operation=op,target_node_id='worker',request_id='in-flight')
        return Request({'type':'http','headers':[(b'authorization',b'Bearer key'),(b'x-aim-fabric-lease',token.encode())]})
    with pytest.raises(HTTPException) as exc:control._require_workload_lease(app,request('reservation-reserve'),'reservation-reserve')
    assert exc.value.status_code==409
    assert control._require_workload_lease(app,request('reservation-renew'),'reservation-renew')['request_id']=='in-flight'


def test_worker_embeddings_use_only_reserved_worker_backend(worker_api,monkeypatch):
    from aim_mesh import node_control_v05 as control
    app,digest,captured,released=worker_api;model=control._execution_cache_path(digest)
    monkeypatch.setattr(control,'_require_workload_lease',lambda app,req,op:{'request_id':'one','exp':time.time()+600,'claims':{'model_sha256':digest,'workload':'embeddings'}})
    monkeypatch.setattr(control,'_execution_status',lambda:{'meta':{'model_path':str(model),'context_size':512,'workload':'embeddings'}})
    prepares=[]
    def helper(args,**kwargs):
        prepares.append(args);return types.SimpleNamespace(returncode=0,stdout='')
    monkeypatch.setattr(control,'run_helper',helper)
    class Backend:
        def __init__(self,**kwargs):pass
        async def __aenter__(self):return self
        async def __aexit__(self,*args):pass
        async def get(self,url):return httpx.Response(200,request=httpx.Request('GET',url),json={'default_generation_settings':{'n_ctx':512}})
        async def post(self,url,json=None,**kwargs):
            assert url=='http://127.0.0.1:18081/v1/embeddings'
            captured.append(json);return httpx.Response(200,json={'object':'list','data':[{'index':0,'embedding':[.1,.2]}],'usage':{'prompt_tokens':2}})
    monkeypatch.setattr(control,'httpx',types.SimpleNamespace(AsyncClient=Backend))
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://worker') as client:
            result=await client.post('/aim/v06/node/execution/prepare',json={'request_id':'one','artifact_sha256':digest,'workload':'embeddings','min_context_size':128})
            assert result.status_code==200,result.text
            result=await client.post('/aim/v06/node/execution/chat',json={'request_id':'one','workload':'embeddings','input':'worker only'})
            assert result.status_code==200,result.text
            assert result.json()['data'][0]['embedding']==[.1,.2]
            assert result.json()['worker']['node_id']=='worker'
            assert (await client.get('/docs')).status_code==404
    asyncio.run(run());assert captured==[{'input':'worker only','encoding_format':'float'}] and released
    assert prepares[0][-1]=='embeddings'


def test_corrupt_stale_solo_state_is_overridden_by_explicit_master(node,tmp_path,monkeypatch):
    policy.apply('orchestrator');path=tmp_path/'cluster.json';policy.atomic(path,{'mode':'solo','workers':{}})
    monkeypatch.setattr(fabric,'CLUSTER_STATE_PATH',path)
    state=fabric.ClusterState();assert state.data['mode']=='cluster' and state.snapshot()['local_role']=='coordinator'


def test_boot_recovery_queues_after_ordered_services_without_deadlock(node):
    policy.apply('orchestrator')
    policy.apply('collaborator',activate=False,data_migrated=True)
    record=json.loads((policy.STATE/'transaction.json').read_text());record['state']='applying'
    policy.atomic(policy.STATE/'transaction.json',record,0o600);node.events.clear()
    with policy.lock():policy.recover_locked(deferred=True)
    assert policy.load()['role']=='orchestrator'
    assert ('start','--no-block','aim-mesh-coordinator.service') in node.events
    assert ('start','aim-mesh-coordinator.service') not in node.events
