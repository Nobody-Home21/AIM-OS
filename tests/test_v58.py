import asyncio, contextlib, hashlib, json, os, signal, socket, sqlite3, subprocess, sys, time, zipfile
from pathlib import Path
import httpx
import pytest
from aim_mesh import agent_state_v58 as state, agent_backup_v58 as backup
from aim_mesh import host_tools_v57 as host, agent_runner_v57 as runner

ID='a'*32

def terminal(root,id=ID):
    store=state.RunStore(root)
    state.atomic(store.path(id),{'id':id,'state':'succeeded','prompt':'task','response':'done','lifecycle_version':58})
    state.atomic(store.runs/(id+'-step1-12345678.json'),{'evidence':'actual tool result'})
    return store


def test_real_lease_owner_and_restart_reconciliation(tmp_path):
    code='''import json,os,sys\nfrom pathlib import Path\nfrom aim_mesh.agent_state_v58 import RunStore,barrier,atomic\nr=Path(sys.argv[1]);s=RunStore(r)\nwith barrier(r),s.lease(sys.argv[2]):\n atomic(s.path(sys.argv[2]),{'id':sys.argv[2],'state':'running','lifecycle_version':58})\n print('ready',flush=True)\n sys.stdin.read(1)\n os._exit(9)\n'''
    p=subprocess.Popen([sys.executable,'-c',code,str(tmp_path),ID],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
    try:
        assert p.stdout.readline().strip()=='ready'
        store=state.RunStore(tmp_path)
        assert store.list()[0]['state']=='running'
        with pytest.raises(ValueError,match='active run'): 
            with state.barrier(tmp_path,exclusive=True,blocking=False):pass
        p.stdin.write('x');p.stdin.flush();p.wait(timeout=5)
        assert store.list()[0]['state']=='interrupted'
        assert store.cancelled(ID)
        assert store.cancel(ID)['requested'] is False
    finally:
        if p.poll() is None:p.kill();p.wait()
        p.stdin.close();p.stdout.close()


def test_legacy_liveness_and_corrupt_records_are_explicit(tmp_path):
    store=state.RunStore(tmp_path)
    state.atomic(store.path(ID),{'id':ID,'state':'running'})
    assert store.list()[0]['liveness']=='legacy-unverified'
    store.path(ID).write_text('{bad')
    assert store.list()[0]['state']=='corrupt'


@pytest.mark.parametrize('id',['../x','a'*31,'A'*32,'/etc/passwd',None])
def test_invalid_run_identity(id):
    with pytest.raises(ValueError):state.run_id(id)


def test_cancel_owned_command_keeps_partial_output_and_kills_child(tmp_path,monkeypatch):
    monkeypatch.setattr(host,'STATE',tmp_path)
    async def run():
        store=state.RunStore(tmp_path)
        with store.lease(ID):
            state.atomic(store.path(ID),{'id':ID,'state':'running','lifecycle_version':58})
            marker=tmp_path/'child.pid'
            code='import os,time;from pathlib import Path;print("evidence-before-cancel",flush=True);Path('+repr(str(marker))+').write_text(str(os.getpid()));time.sleep(30)'
            task=asyncio.create_task(host.execute({'argv':[sys.executable,'-c',code],'_aim_run_id':ID,'timeout_seconds':20}))
            deadline=time.monotonic()+5
            while not marker.exists() and time.monotonic()<deadline:await asyncio.sleep(.02)
            assert marker.exists()
            assert store.cancel(ID)['requested']
            result=await asyncio.wait_for(task,3)
            assert result['cancelled'] and not result['timed_out']
            assert 'evidence-before-cancel' in result['stdout']['text']
            with pytest.raises(ProcessLookupError):os.kill(int(marker.read_text()),0)
    asyncio.run(run())


def test_one_timeout_budget_and_partial_stdout():
    start=time.monotonic()
    result=asyncio.run(host.execute({'argv':[sys.executable,'-c','import time;print("before-timeout",flush=True);time.sleep(20)'],'timeout_seconds':1}))
    assert result['timed_out'] and 'before-timeout' in result['stdout']['text']
    assert time.monotonic()-start<3


def test_cancellable_model_wait_and_cleanup(tmp_path):
    store=state.RunStore(tmp_path);clean=[]
    async def work():
        try:await asyncio.Event().wait()
        finally:clean.append(True)
    async def run():
        task=asyncio.create_task(runner.cancellable(work(),store,ID))
        await asyncio.sleep(.02)
        state.atomic(store.runs/(ID+'.cancel'),{'id':ID})
        with pytest.raises(runner.RunCancelled):await asyncio.wait_for(task,2)
    asyncio.run(run());assert clean==[True]


def test_sqlite_wal_backup_restore_and_recovery_tree(tmp_path,monkeypatch):
    root=tmp_path/'state';monkeypatch.setattr(host,'STATE',root)
    host.memory('aim_memory_put',{'namespace':'n','key':'one','value':'from WAL'})
    store=terminal(root)
    # Keep a writer connection alive so the latest commit remains in WAL.
    with contextlib.closing(sqlite3.connect(root/'memory.sqlite3')) as writer:
        writer.execute('PRAGMA journal_mode=WAL')
        host.memory('aim_memory_put',{'namespace':'n','key':'two','value':'also WAL'})
        assert (root/'memory.sqlite3-wal').stat().st_size>0
        archive=tmp_path/'backup.zip';result=backup.create(root,archive)
    assert result['files']==3
    assert backup.verify(root,archive)['valid']
    with zipfile.ZipFile(archive) as z:
        assert 'memory.sqlite3' in z.namelist()
        assert not any(n.endswith(('-wal','-shm','.lease','.cancel')) for n in z.namelist())
    host.memory('aim_memory_put',{'namespace':'n','key':'later','value':'preserve me in prior state'})
    events=[]
    @contextlib.contextmanager
    def pause():
        events.append('stop')
        try:yield
        finally:events.append('start')
    restored=backup.restore(root,archive,pause=pause)
    assert events==['stop','start']
    rows=host.memory('aim_memory_search',{'namespace':'n','query':''})
    assert {r['key'] for r in rows}=={'one','two'}
    previous=Path(restored['previous_state']);assert previous.is_dir()
    with contextlib.closing(sqlite3.connect(previous/'memory.sqlite3')) as db:
        assert db.execute('SELECT value FROM facts WHERE key=?',('later',)).fetchone()
    assert state.RunStore(root).list()[0]['id']==ID
    assert (archive.stat().st_mode & 0o777)==0o600
    assert (root.stat().st_mode & 0o777)==0o700


def test_backup_excludes_live_runs_and_restore_refuses_before_pause(tmp_path):
    root=tmp_path/'state';store=state.RunStore(root);archive=tmp_path/'snapshot.zip'
    with state.barrier(root),store.lease(ID):
        state.atomic(store.path(ID),{'id':ID,'state':'running','lifecycle_version':58})
        result=backup.create(root,archive)
        assert result['excluded_active_runs']==[ID]
        @contextlib.contextmanager
        def pause():raise AssertionError('Must refuse before stopping gateway');yield
        with pytest.raises(ValueError,match='active run'):backup.restore(root,archive,pause=pause)
        assert store.path(ID).exists()


def test_backup_never_overwrites_existing_file(tmp_path):
    archive=tmp_path/'existing.zip';archive.write_bytes(b'keep')
    with pytest.raises(FileExistsError):backup.create(tmp_path/'state',archive)
    assert archive.read_bytes()==b'keep'


def test_corrupt_backup_keeps_current_state(tmp_path):
    root=tmp_path/'state';store=terminal(root);archive=tmp_path/'backup.zip';backup.create(root,archive)
    damaged=tmp_path/'damaged.zip'
    with zipfile.ZipFile(archive) as source,zipfile.ZipFile(damaged,'w') as target:
        for item in source.infolist():target.writestr(item,source.read(item.filename) if item.filename!='runs/'+ID+'.json' else b'corrupt')
    with pytest.raises(ValueError):backup.restore(root,damaged)
    assert json.loads(store.path(ID).read_text())['state']=='succeeded'
    assert not list(tmp_path.glob('state.pre-restore-*'))


@pytest.mark.parametrize('name',['../outside','/absolute','runs/../outside','runs\\bad.json'])
def test_backup_unsafe_paths_rejected(tmp_path,name):
    source=tmp_path/'bad.zip';data=b'x'
    manifest={'schema':backup.SCHEMA,'created':1,'files':{name:{'bytes':1,'sha256':hashlib.sha256(data).hexdigest()}}}
    with zipfile.ZipFile(source,'w') as z:
        z.writestr('backup-manifest.json',json.dumps(manifest));z.writestr(name,data)
    with pytest.raises(ValueError):backup.restore(tmp_path/'state',source)
    assert not (tmp_path/'outside').exists()


def test_restore_rename_failure_rolls_back_data(tmp_path,monkeypatch):
    root=tmp_path/'state';store=terminal(root);archive=tmp_path/'backup.zip';backup.create(root,archive)
    original=backup.os.replace;failed=[]
    def replace(source,target):
        if Path(target)==root and '-restore-' in Path(source).name and not failed:
            failed.append(True);raise PermissionError('injected rename failure')
        return original(source,target)
    monkeypatch.setattr(backup.os,'replace',replace)
    with pytest.raises(PermissionError):backup.restore(root,archive)
    assert json.loads(store.path(ID).read_text())['response']=='done'


def test_full_gateway_cancellation_roundtrip(tmp_path,monkeypatch):
    root=tmp_path/'state';monkeypatch.setattr(runner,'STATE',root)
    with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
    gateway=Path(__file__).parents[1]/'core/aim-os-v05/py/mcp_gateway_v56.py'
    env={**os.environ,'AIM_AGENT_STATE_ROOT':str(root),'AIM_EXTENSIONS_ROOT':str(tmp_path/'registry'),'AIM_MCP_GATEWAY_TOKEN':'mcp-test','AIM_MCP_PORT':str(port)}
    state.atomic(state.RunStore(root).path('c'*32),{'id':'c'*32,'state':'running','lifecycle_version':58})
    marker=tmp_path/'exec.pid';log=(tmp_path/'gateway.log').open('wb')
    proc=subprocess.Popen([sys.executable,str(gateway)],env=env,stdout=log,stderr=log)
    real_client=httpx.AsyncClient
    def client(*args,**kwargs):
        if kwargs.get('headers',{}).get('Authorization')=='Bearer model-test':
            def reply(request):
                code='import os,time;from pathlib import Path;Path('+repr(str(marker))+').write_text(str(os.getpid()));print("started",flush=True);time.sleep(30)'
                return httpx.Response(200,json={'choices':[{'finish_reason':'tool_calls','message':{'tool_calls':[{'id':'call1','type':'function','function':{'name':'aim_host_exec','arguments':json.dumps({'argv':[sys.executable,'-c',code]})}}]}}]})
            kwargs['transport']=httpx.MockTransport(reply)
        return real_client(*args,**kwargs)
    monkeypatch.setattr(runner.httpx,'AsyncClient',client)
    monkeypatch.setenv('OPENAI_API_KEY','model-test');monkeypatch.setenv('AIM_MCP_GATEWAY_TOKEN','mcp-test')
    monkeypatch.setenv('AIM_MCP_GATEWAY_URL',f'http://127.0.0.1:{port}/mcp/')
    try:
        deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            if proc.poll() is not None:raise AssertionError((tmp_path/'gateway.log').read_text())
            try:httpx.get(f'http://127.0.0.1:{port}/mcp/',timeout=.2,trust_env=False);break
            except httpx.TransportError:time.sleep(.05)
        assert json.loads(state.RunStore(root).path('c'*32).read_text())['state']=='interrupted'
        async def run():
            task=asyncio.create_task(runner.run_task({'model':'fixture-local','prompt':'Run host command','timeout_seconds':20}))
            deadline=time.monotonic()+10
            while not marker.exists() and time.monotonic()<deadline:
                if task.done():raise AssertionError(await task)
                await asyncio.sleep(.05)
            assert marker.exists()
            store=state.RunStore(root);id=store.list()[0]['id'];assert store.cancel(id)['requested']
            result=await asyncio.wait_for(task,5);assert result['state']=='cancelled'
            deadline=time.monotonic()+3
            while time.monotonic()<deadline:
                try:os.kill(int(marker.read_text()),0)
                except ProcessLookupError:break
                await asyncio.sleep(.05)
            else:raise AssertionError('Owned process survived cancellation')
        asyncio.run(run())
    finally:
        proc.terminate()
        try:proc.wait(timeout=5)
        except subprocess.TimeoutExpired:proc.kill();proc.wait()
        log.close()


def test_workbench_api_permissions_validation_and_job_routing(tmp_path,monkeypatch):
    from types import SimpleNamespace as NS
    from fastapi import FastAPI
    from aim_mesh import extensions_v56 as extensions
    from aim_mesh.central_services_v05 import JobStore
    from aim_mesh.privileged_client_v14 import HelperResult
    app=FastAPI();calls=[]
    app.state.security=NS(verify_admin=lambda raw:raw=='admin')
    app.state.rbac=NS(verify=lambda raw:{'name':'viewer','role':'viewer'} if raw=='viewer' else None,
                      allowed=lambda principal,permission:principal.get('role')=='admin')
    app.state.jobs_v05=JobStore(tmp_path/'jobs.json')
    original_registry=extensions.Registry
    monkeypatch.setattr(extensions,'Registry',lambda:original_registry(tmp_path/'extensions'))
    def helper(argv,**kwargs):
        calls.append((argv,json.loads(kwargs['stdin_text'])))
        if argv==['extensions','agent-run']:return HelperResult(1,json.dumps({'state':'cancelled','id':ID})+'\n')
        return HelperResult(0,json.dumps({'requested':True,'path':'/var/backups/state.zip'})+'\n')
    monkeypatch.setattr(extensions,'run_helper',helper)
    extensions.install_extensions(app)
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            for token in ('','viewer'):
                headers={'Authorization':'Bearer '+token}
                for path in ['/aim/v58/agents/runs/'+ID+'/cancel','/aim/v58/agents/storage/backup']:
                    result=await client.post(path,headers=headers,json={'destination':'/var/backups/state.zip'})
                    assert result.status_code==403
            assert not calls
            headers={'Authorization':'Bearer admin'}
            result=await client.post('/aim/v58/agents/storage/backup',headers=headers,json={'destination':'relative.zip'})
            assert result.status_code==400 and not calls
            result=await client.post('/aim/v58/agents/runs/invalid/cancel',headers=headers,json={})
            assert result.status_code==400 and not calls
            result=await client.post('/aim/v58/agents/runs/'+ID+'/cancel',headers=headers,json={})
            assert result.status_code==200 and calls[-1]==(['extensions','agent-cancel'],{'id':ID})
            result=await client.post('/aim/v58/agents/storage/backup',headers=headers,json={'destination':'/var/backups/state.zip'})
            assert result.status_code==200;job=result.json()
            deadline=time.monotonic()+3
            while time.monotonic()<deadline:
                current=next(j for j in app.state.jobs_v05.list() if j['id']==job['id'])
                if current['state'] in {'succeeded','failed'}:break
                await asyncio.sleep(.02)
            assert current['state']=='succeeded'
            assert calls[-1]==(['extensions','agent-backup'],{'destination':'/var/backups/state.zip'})
            receipts=await client.get('/aim/v58/agents/storage-jobs',headers=headers)
            assert receipts.status_code==200 and receipts.json()[0]['result']['path']=='/var/backups/state.zip'
            result=await client.post('/aim/v56/extensions/actions/agent-run',headers=headers,json={'model':'local','prompt':'cancel fixture'})
            assert result.status_code==200;job=result.json();deadline=time.monotonic()+3
            while time.monotonic()<deadline:
                current=app.state.jobs_v05.get(job['id'])
                if current['state']=='cancelled':break
                await asyncio.sleep(.02)
            assert current['state']=='cancelled' and current['error'] is None

    asyncio.run(run())


def test_cancelled_job_is_not_recorded_as_failure(tmp_path):
    from aim_mesh.central_services_v05 import JobStore,JobCancelled
    jobs=JobStore(tmp_path/'jobs.json');job=jobs.create('extensions.agent-run')
    def cancelled(id):raise JobCancelled()
    jobs.background(job,cancelled)
    deadline=time.monotonic()+3
    while time.monotonic()<deadline:
        row=jobs.get(job['id'])
        if row['state']=='cancelled':break
        time.sleep(.02)
    assert row['state']=='cancelled' and row['error'] is None
    assert not any('ERROR:' in str(line) for line in row['logs'])

@pytest.mark.parametrize('root',['/','/var/..','relative-state'])
def test_state_configuration_cannot_adopt_root_or_relative_path(root):
    with pytest.raises(ValueError):state.RunStore(root)

def test_state_configuration_refuses_symlink(tmp_path):
    target=tmp_path/'target';target.mkdir();mode=target.stat().st_mode;link=tmp_path/'link';link.symlink_to(target,target_is_directory=True)
    with pytest.raises(ValueError):state.RunStore(link)
    assert target.stat().st_mode==mode


def test_host_file_read_does_not_block_on_fifo(tmp_path):
    fifo=tmp_path/'stream';os.mkfifo(fifo)
    code='import asyncio,sys;from aim_mesh.host_tools_v57 import call;asyncio.run(call("aim_host_read",{"path":sys.argv[1]}))'
    result=subprocess.run([sys.executable,'-c',code,str(fifo)],capture_output=True,text=True,timeout=3)
    assert result.returncode!=0 and 'regular file' in result.stderr


def test_atomic_file_write_preserves_special_file(tmp_path):
    import stat
    fifo=tmp_path/'stream';os.mkfifo(fifo)
    with pytest.raises(ValueError,match='regular file'):
        asyncio.run(host.call('aim_host_write',{'path':str(fifo),'text':'do not replace a stream inode'}))
    assert stat.S_ISFIFO(fifo.stat().st_mode)
