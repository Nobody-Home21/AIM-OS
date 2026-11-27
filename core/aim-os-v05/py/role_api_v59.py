"""Authenticated profile status, enrollment export and worker maintenance APIs."""
from __future__ import annotations
import asyncio, json, uuid
from pathlib import Path
WORKER_TOOL_STATE=Path('/var/lib/aim-os/worker-tool-workbench')
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse
from . import role_policy_v59 as policy
from .privileged_client_v14 import run_helper

def install_role_api(app):
    if getattr(app.state,'roles_v59',False):return
    app.state.roles_v59=True
    from .enrollment_discovery_hf19 import install_api as install_enrollment_discovery
    install_enrollment_discovery(app)
    @app.get('/aim/v59/node/profile')
    async def profile(request:Request):
        from .cluster_fabric_v06 import _require_admin
        _require_admin(app,request);return policy.capabilities()

    @app.post('/aim/v59/node/profile/scheduling')
    async def scheduling(request:Request):
        from .cluster_fabric_v06 import _require_admin
        _require_admin(app,request);body=await request.json()
        if body.get('scheduling') not in {'independent','distributed'}:raise HTTPException(400,'Invalid scheduling policy')
        result=await asyncio.to_thread(run_helper,['role','apply','orchestrator','--no-start','--scheduling',body['scheduling']],timeout=45)
        if result.returncode:raise HTTPException(409,'Scheduling policy could not be applied')
        return json.loads(result.stdout.splitlines()[-1])

    @app.post('/aim/v59/enrollment/export')
    async def enrollment(request:Request):
        from .cluster_fabric_v06 import _require_admin
        _require_admin(app,request)
        result=await asyncio.to_thread(run_helper,['enrollment','export-stdout'],timeout=45)
        if result.returncode:raise HTTPException(409,'Enrollment package could not be generated; inspect node diagnostics')
        from fastapi.responses import Response
        body=json.loads(result.stdout)
        return Response(json.dumps(body),media_type='application/json',headers={'Cache-Control':'no-store','Content-Disposition':'attachment; filename="aim-enrollment.json"'})

    @app.post('/aim/v59/cluster/workers/{node_id}/drain/{action}')
    async def drain(node_id:str,action:str,request:Request):
        from .cluster_fabric_v06 import _require_admin,_issue_fabric_lease,_worker_endpoint
        from .fabric_http import coordinator_worker_client
        _require_admin(app,request)
        if action not in {'drain','resume'}:raise HTTPException(400,'Use drain or resume')
        workers=await app.state.fabric_v06.refresh_workers()
        worker=next((w for w in workers if w.get('node_id')==node_id and w.get('approved')),None)
        if not worker:raise HTTPException(404,'Approved worker not found')
        lease=_issue_fabric_lease(app,operation='worker-maintenance',target_node_id=node_id,
                                  request_id='maintenance-'+uuid.uuid4().hex,claims={'action':action},ttl_seconds=60)
        async with coordinator_worker_client(timeout=30) as client:
            result=await client.post(_worker_endpoint(worker)+'/aim/v59/node/drain/'+action,
                headers={'Authorization':'Bearer '+str(app.state.cluster_key),'X-AIM-Fabric-Lease':lease})
        if not result.is_success:raise HTTPException(result.status_code,'Worker maintenance request failed')
        return result.json()


    @app.post('/aim/v59/cluster/workers/{node_id}/tools')
    async def worker_tools(node_id:str,request:Request):
        from .cluster_fabric_v06 import _require_admin,_issue_fabric_lease,_worker_endpoint
        from .fabric_http import coordinator_worker_client
        from .remote_tools_v59 import encoded
        import hashlib,os
        _require_admin(app,request)
        raw=await request.body()
        if len(raw)>384*1024:raise HTTPException(413,'Worker tool request exceeds limit')
        body=json.loads(raw)
        if not isinstance(body,dict):raise HTTPException(400,'Request must be an object')
        if body.get('kind')=='mcp':
            from .extensions_v56 import Registry
            registry=Registry();row=registry.data['servers'].get(body.get('server_id'))
            if not row or not row.get('enabled',True) or row.get('execution_location')!='collaborator' or row.get('node_id')!=node_id:
                raise HTTPException(409,'MCP server is not assigned to this Collaborator')
            values=body.get('resolved_env') or {};allowed=set((row.get('env_refs') or {}).keys())
            if not isinstance(values,dict) or set(values)-allowed or not all(isinstance(v,str) and len(v)<=16384 and '\0' not in v for v in values.values()):raise HTTPException(400,'Invalid declared MCP environment')
            resolved={k:values[k] if k in values else os.environ[v] for k,v in (row.get('env_refs') or {}).items()}
            body={'kind':'mcp','server':{**row,'resolved_env':resolved},'method':body.get('method'),'params':body.get('params') or {}}
        elif body.get('kind')=='host':
            if body.get('tool') not in {'aim_host_status','aim_host_exec','aim_host_read','aim_host_write'}:raise HTTPException(400,'Unsupported worker tool')
            args=body.get('arguments') or {}
            if not isinstance(args,dict):raise HTTPException(400,'Tool arguments must be an object')
            if body['tool']=='aim_host_exec':args={**args,'timeout_seconds':min(120,int(args.get('timeout_seconds',120)))}
            body={'kind':'host','tool':body['tool'],'arguments':args}
        else:raise HTTPException(400,'Use a host or MCP operation')
        workers=await app.state.fabric_v06.refresh_workers()
        worker=next((w for w in workers if w.get('node_id')==node_id and w.get('approved') and w.get('state')=='online'),None)
        if not worker or (worker.get('node_profile') or {}).get('draining'):raise HTTPException(409,'Worker is unavailable or draining')
        lease=_issue_fabric_lease(app,operation='worker-tool',target_node_id=node_id,request_id='tool-'+uuid.uuid4().hex,
                                  claims={'payload_sha256':hashlib.sha256(encoded(body)).hexdigest()},ttl_seconds=150)
        async with coordinator_worker_client(timeout=150) as client:
            result=await client.post(_worker_endpoint(worker)+'/aim/v59/node/tools',json=body,
                headers={'Authorization':'Bearer '+str(app.state.cluster_key),'X-AIM-Fabric-Lease':lease})
        if not result.is_success:raise HTTPException(result.status_code,'Worker tool failed; inspect node diagnostics')
        return result.json()

def install_worker_role_api(app):
    from .node_control_v05 import _require_cluster,_require_workload_lease
    @app.get('/aim/v59/node/profile')
    async def profile(request:Request):
        _require_cluster(app,request);return policy.capabilities()
    @app.post('/aim/v59/node/drain/{action}')
    async def drain(action:str,request:Request):
        lease=_require_workload_lease(app,request,'worker-maintenance')
        if action not in {'drain','resume'} or (lease.get('claims') or {}).get('action')!=action:raise HTTPException(409,'Maintenance lease action mismatch')
        args=['role','drain']+(['--resume'] if action=='resume' else [])
        result=await asyncio.to_thread(run_helper,args,timeout=30)
        if result.returncode:raise HTTPException(409,'Worker could not change maintenance state')
        return json.loads(result.stdout.splitlines()[-1])

    @app.post('/aim/v59/node/tools')
    async def tools(request:Request):
        from .remote_tools_v59 import encoded
        import contextlib,hashlib,os,sqlite3,time
        lease=_require_workload_lease(app,request,'worker-tool')
        raw=await request.body()
        if len(raw)>384*1024:raise HTTPException(413,'Worker tool request exceeds limit')
        body=json.loads(raw)
        if (lease.get('claims') or {}).get('payload_sha256')!=hashlib.sha256(encoded(body)).hexdigest():raise HTTPException(409,'Tool request does not match its signed lease')
        from pathlib import Path
        WORKER_TOOL_STATE.mkdir(parents=True,exist_ok=True);WORKER_TOOL_STATE.chmod(0o700)
        path=WORKER_TOOL_STATE/'requests.sqlite3'
        rid=str(lease.get('request_id') or '')
        if not rid:raise HTTPException(409,'Tool lease has no request identity')
        with contextlib.closing(sqlite3.connect(path)) as db,db:
            os.chmod(path,0o600)
            db.execute('CREATE TABLE IF NOT EXISTS requests (id TEXT PRIMARY KEY, created REAL NOT NULL)')
            db.execute('DELETE FROM requests WHERE created < ?', (time.time()-86400,))
            try:db.execute('INSERT INTO requests VALUES (?,?)',(rid,time.time()))
            except sqlite3.IntegrityError:raise HTTPException(409,'Tool request has already been consumed; it will not be replayed')
        from .agent_state_v58 import RunStore,atomic
        import hashlib
        store=RunStore(WORKER_TOOL_STATE);id=hashlib.sha256(rid.encode()).hexdigest()[:32]
        record={'id':id,'request_id':rid,'state':'running','lifecycle_version':58,'created':time.time()}
        with store.lease(id):
            atomic(store.path(id),record)
            try:
                result=await asyncio.to_thread(run_helper,['worker-tools','execute'],stdin_text=json.dumps(body),timeout=140)
                if result.returncode:raise HTTPException(409,'Worker tool execution failed; inspect local diagnostics')
                response=json.loads(result.stdout.splitlines()[-1]);record['state']='succeeded';return response
            except BaseException:
                record['state']='failed';raise
            finally:
                record['updated']=time.time();atomic(store.path(id),record)
