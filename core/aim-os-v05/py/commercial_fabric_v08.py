from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request

from .cluster_fabric_v06 import _artifact_for_model, _best_fabric_link, _member_eligible, _require_admin, _worker_endpoint
from .central_services_v05 import llama_models
from .fabric_http import coordinator_worker_client
from .privileged_client_v14 import run_helper

V08_VERSION='0.8.1'
STATE=Path(os.getenv('AIM_MESH_STATE_DIR') or '/var/lib/aim-mesh')
OS_STATE=Path('/var/lib/aim-os')


def _ha_enabled()->bool:
    return str(os.getenv('AIM_HA_ENABLED','0')).lower() in {'1','true','yes','on'}


def _replica_count()->int:
    try:return max(1,min(int(os.getenv('AIM_HA_REPLICA_COUNT','1')),3))
    except Exception:return 1


def _json_write(path:Path,value:Any)->None:
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,raw=tempfile.mkstemp(prefix=path.name+'.',suffix='.tmp',dir=str(path.parent));os.close(fd);tmp=Path(raw)
    try:
        tmp.write_text(json.dumps(value,indent=2),encoding='utf-8');os.chmod(tmp,0o600);os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)


class CommercialFabricSupervisor:
    def __init__(self,app):
        self.app=app;self.task=None;self.last_sync=None;self.last_error=None;self.last_benchmark=None
        self.sync_guard=asyncio.Lock()
        self.replica_path=OS_STATE/'ha-replicas-v08.json'

    def start(self):
        if self.task is None:self.task=asyncio.create_task(self.loop())
    def stop(self):
        if self.task:self.task.cancel();self.task=None

    async def loop(self):
        await asyncio.sleep(8)
        while True:
            try:
                if _ha_enabled(): await self.sync_replicas(models=True)
                self.last_error=None
            except Exception as exc:self.last_error=str(exc)[:1200]
            await asyncio.sleep(max(60,int(os.getenv('AIM_HA_REPLICA_INTERVAL','300'))))

    async def eligible(self)->list[dict[str,Any]]:
        workers=await self.app.state.fabric_v06.refresh_workers()
        out=[]
        for w in workers:
            if not w.get('approved') or w.get('state')!='online':continue
            if not _member_eligible(self.app,str(w.get('node_id') or ''),self.app.state.cluster_v06):continue
            out.append(w)
        return out

    async def replicate_metadata(self,targets:list[dict[str,Any]])->dict[str,Any]:
        ha=getattr(self.app.state,'ha',None)
        if ha is None:return {'committed':False,'reason':'AIM Mesh HA state unavailable'}
        root=Path(os.getenv('AIM_MESH_STATE_DIR') or '/var/lib/aim-mesh')
        allow=['security.json','membership-v014.json','models.json','rbac.json','vault.enc','vault.key','fabric/ca/ca-ed25519.pem','fabric/ca/ca.crt','fabric/ca/coordinator-client-ed25519.pem','fabric/ca/coordinator-client.crt','fabric/lease-signing-ed25519.pem','fabric/lease-signing-public.pem']
        import base64,hashlib
        files={}
        for rel in allow:
            fp=root/rel
            if fp.is_file() and fp.stat().st_size<=8*1024*1024:files[rel]=base64.b64encode(await asyncio.to_thread(fp.read_bytes)).decode()
        os_allow=['models/llama.cpp/registry.json','models/active-models.json','models/consumer-sync.json','models/artifacts-v06.json','autopilot-v05.json','model-usage-v05.json','extensions/registry.json','kv-cache-v56.json']
        for rel in os_allow:
            fp=OS_STATE/rel
            if fp.is_file() and fp.stat().st_size<=16*1024*1024:files['aim-os/'+rel]=base64.b64encode(await asyncio.to_thread(fp.read_bytes)).decode()
        extensions=OS_STATE/'extensions/skill-versions'
        for fp in extensions.rglob('*') if extensions.is_dir() else []:
            if fp.is_file() and not fp.is_symlink() and fp.stat().st_size<=1024*1024:
                files['aim-os/'+str(fp.relative_to(OS_STATE))]=base64.b64encode(await asyncio.to_thread(fp.read_bytes)).decode()
        secret=await asyncio.to_thread(run_helper,['extensions','export-ha'],stdin_text='{}',timeout=30)
        if secret.returncode==0:
            files.update(json.loads(secret.stdout).get('files_b64') or {})
        if sum(len(v) for v in files.values())>64*1024*1024:raise HTTPException(413,'HA metadata snapshot exceeds bounded 64 MiB; reduce archived Skill versions')
        snapshot={'membership':self.app.state.membership.snapshot() if getattr(self.app.state,'membership',None) else {},'registry':self.app.state.registry.all() if getattr(self.app.state,'registry',None) else {},'security_nodes':self.app.state.security.list_nodes() if getattr(self.app.state,'security',None) else [],'created_at':time.time(),'files_b64':files}
        entry=ha.journal.append('aim-os-authoritative-snapshot',{'sha256':hashlib.sha256(json.dumps(snapshot,sort_keys=True).encode()).hexdigest(),'files':len(files)},term=int(ha.data.get('term') or 0))
        headers={'Authorization':f"Bearer {getattr(self.app.state,'cluster_key','')}"};acks=1;errors={}
        async with coordinator_worker_client(timeout=15) as client:
            async def push(w):
                nid=str(w.get('node_id') or '');url=_worker_endpoint(w)
                try:
                    r=await client.post(url+'/aim/v15/ha/replicate',headers=headers,json={'source':'coordinator','journal_entry':entry,'snapshot':snapshot})
                    return nid,r.is_success,r.text[:500] if not r.is_success else ''
                except Exception as exc:return nid,False,str(exc)
            for nid,ok,error in await asyncio.gather(*(push(w) for w in targets)):
                if ok:acks+=1
                else:errors[nid]=error
        # Replicas are hot-standby copies, not independent authorities. A journal
        # entry is marked committed once all selected standby replicas acknowledged.
        if acks>=1+len(targets) and (not _ha_enabled() or ha.leader_valid()) and int(ha.data.get('term') or 0)==int(entry.get('term') or 0):ha.journal.commit(entry['index']);ha.data['last_commit_index']=entry['index'];ha.save();committed=True
        else:committed=False
        return {'committed':committed,'acks':acks,'targets':len(targets),'errors':errors,'entry_index':entry['index']}

    async def sync_replicas(self,models:bool=True)->dict[str,Any]:
        async with self.sync_guard:return await self._sync_replicas(models)

    async def _sync_replicas(self,models:bool=True)->dict[str,Any]:
        workers=await self.eligible();targets=workers[:_replica_count()]
        meta=await self.replicate_metadata(targets) if targets else {'committed':False,'reason':'no online standby candidate'}
        model_results=[]
        if models:
            for item in await asyncio.to_thread(llama_models):
                name=str(item.get('name') or '')
                if not name:continue
                try:art=await asyncio.to_thread(_artifact_for_model,name)
                except Exception as exc:model_results.append({'model':name,'error':str(exc)});continue
                for w in targets:
                    try:
                        result=await self.app.state.fabric_v06._stage_artifact_mtls(w,art,name,'ha-replica-'+uuid.uuid4().hex[:8])
                        model_results.append({'model':name,'node_id':w.get('node_id'),'sha256':art['sha256'],'cached':bool(result.get('cache_hit') or result.get('cached'))})
                    except Exception as exc:model_results.append({'model':name,'node_id':w.get('node_id'),'error':str(exc)})
        rec={'version':V08_VERSION,'updated_at':time.time(),'targets':[{'node_id':w.get('node_id'),'name':w.get('name'),'endpoint':_worker_endpoint(w),'fabric_link':_best_fabric_link(w)} for w in targets],'metadata':meta,'models':model_results}
        _json_write(self.replica_path,rec);self.last_sync=rec['updated_at'];return rec

    async def benchmark(self)->dict[str,Any]:
        workers=await self.eligible();headers={'Authorization':f"Bearer {getattr(self.app.state,'cluster_key','')}"};results=[]
        async with coordinator_worker_client(timeout=30) as client:
            for w in workers:
                nid=str(w.get('node_id') or '');url=_worker_endpoint(w)
                try:
                    r=await client.post(url+'/aim/v15/measurements/microbenchmark',headers=headers);r.raise_for_status();data=r.json()
                    results.append({'node_id':nid,'name':w.get('name'),'microbenchmark':data,'fabric_link':_best_fabric_link(w)})
                    store=getattr(self.app.state,'measurements_v15',None)
                    if store:store.observe(nid,'__hardware__',memory_bandwidth_mb_s=float(data.get('memory_copy_mb_s') or 0),fabric_mbps=float((_best_fabric_link(w).get('speed_mbps') or 0)))
                except Exception as exc:results.append({'node_id':nid,'name':w.get('name'),'error':str(exc)})
        self.last_benchmark=time.time();return {'created_at':self.last_benchmark,'workers':results}

    def status(self)->dict[str,Any]:
        try:replicas=json.loads(self.replica_path.read_text()) if self.replica_path.is_file() else None
        except Exception:replicas=None
        ha=getattr(self.app.state,'ha',None);rot=getattr(self.app.state,'root_of_trust',None);ota=getattr(self.app.state,'ota_v15',None);ota_keys=getattr(self.app.state,'ota_keys_v15',None)
        return {'version':V08_VERSION,'architecture':'commercial-symbiotic-fabric','ha_enabled':_ha_enabled(),'ha':ha.status() if ha else None,'trust':rot.status() if rot else None,'ota':{'capabilities':ota.capabilities(),'state':ota.data,'trust':ota_keys.status() if ota_keys else None} if ota else None,'replicas':replicas,'last_sync':self.last_sync,'last_error':self.last_error,'last_benchmark':self.last_benchmark}


def install_commercial_fabric_v08(app)->None:
    if getattr(app.state,'aim_v08_installed',False):return
    app.state.aim_v08_installed=True
    sup=CommercialFabricSupervisor(app);app.state.commercial_v08=sup

    # Wrap the worker-only executor with commercial HA fencing, measured scheduling
    # feedback and one safe pre-response retry on a different worker.
    original_chat=app.state.fabric_v06.chat
    async def resilient_chat(model,messages,runtime='llama_cpp',max_tokens=None,trace=None,**kwargs):
        mode=app.state.cluster_v06.snapshot().get('mode') or 'solo'
        ha=getattr(app.state,'ha',None)
        if mode=='cluster' and _ha_enabled() and ha is not None and not ha.leader_valid():
            raise HTTPException(503,'Coordinator is HA-fenced because it does not currently hold a valid quorum leader lease.')
        last=None
        avoid_nodes:set[str]=set()
        for attempt in range(2):
            try:
                result=await original_chat(model,messages,runtime,max_tokens,trace,avoid_node_ids=avoid_nodes,**kwargs)
                if isinstance(result,dict) and mode=='cluster':
                    leader=(result.get('leader') or {}).get('node_id');metrics=result.get('metrics') or {};ctx=result.get('context') or {};store=getattr(app.state,'measurements_v15',None)
                    if store and leader:
                        store.observe(str(leader),str(result.get('topology_profile_key') or model),prompt_tps=metrics.get('prompt_tps') or (metrics.get('timings') or {}).get('prompt_per_second'),generation_tps=metrics.get('generation_tps') or (metrics.get('timings') or {}).get('predicted_per_second'),usable_context=ctx.get('allocated_context'),fabric_mbps=float((((result.get('leader') or {}).get('fabric_link') or {}).get('speed_mbps') or 0)))
                return result
            except HTTPException as exc:
                last=exc
                failed_node=str(getattr(exc,'aim_worker_node_id','') or '')
                # Retry only before a response token exists, only when the failed
                # worker is known, and only when a different Approved + Online worker
                # is actually available. Do not mark an arbitrary membership entry
                # offline: scheduler order and membership order are not equivalent.
                if not kwargs.get('on_chunk') and attempt==0 and mode=='cluster' and failed_node and exc.status_code in {409,413,502,503,504}:
                    workers=await app.state.fabric_v06.refresh_workers()
                    alternatives=[w for w in workers if str(w.get('node_id') or w.get('name') or '') != failed_node and w.get('approved') and w.get('state')=='online']
                    if alternatives:
                        avoid_nodes.add(failed_node)
                        await asyncio.sleep(.15);continue
                raise
        raise last or HTTPException(503,'No worker execution route')
    app.state.fabric_v06.chat=resilient_chat

    @app.on_event('startup')
    async def _v08_start():sup.start()
    @app.on_event('shutdown')
    async def _v08_stop():sup.stop()

    @app.get('/aim/v08/commercial/status')
    async def v08_status(request:Request):_require_admin(app,request);return sup.status()
    @app.post('/aim/v08/ha/sync')
    async def v08_ha_sync(request:Request):_require_admin(app,request);return await sup.sync_replicas(models=True)
    @app.post('/aim/v08/ha/configure')
    async def v08_ha_configure(request:Request):
        _require_admin(app,request);body=await request.json();enabled=bool(body.get('enabled'));witness=str(body.get('witness') or '').strip();witness_token=str(body.get('witness_token') or '').strip()
        workers=await sup.eligible(); voter_count=1+len(workers)
        if witness and not witness.startswith('https://'):
            raise HTTPException(400,'Commercial HA witness URL must use HTTPS.')
        if witness and len(witness_token)<16:
            raise HTTPException(400,'Commercial HA witness requires a separate credential of at least 16 characters.')
        if enabled and voter_count==2 and not witness:
            raise HTTPException(409,'Two-node automatic failover requires an independent witness. Add a witness or a third approved online coordinator-capable AIM-Nano.')
        if enabled and voter_count<2:
            raise HTTPException(409,'Automatic HA requires at least one approved online standby worker.')
        replica_result=None
        if enabled:
            replica_result=await sup.sync_replicas(models=True)
            meta=(replica_result or {}).get('metadata') or {}
            if not (replica_result or {}).get('targets') or not meta.get('committed'):
                raise HTTPException(503,'HA activation refused because a verified hot-standby snapshot could not be committed.')
        headers={'Authorization':f"Bearer {getattr(app.state,'cluster_key','')}"}; errors={}
        async with coordinator_worker_client(timeout=10) as client:
            for w in workers:
                nid=str(w.get('node_id') or '');url=_worker_endpoint(w)
                try:
                    r=await client.post(url+'/aim/v15/node/ha/configure',headers=headers,json={'enabled':enabled,'auto_failover':enabled,'witness':witness or None,'witness_token':witness_token or None})
                    if not r.is_success:errors[nid]=r.text[:500]
                except Exception as exc:errors[nid]=str(exc)
        if errors: raise HTTPException(502,'Could not apply HA policy to all eligible standbys: '+json.dumps(errors))
        proc=run_helper(['unit','ha-configure','1' if enabled else '0','1' if enabled else '0',witness or '-',witness_token or '-'], timeout=20)
        if proc.returncode!=0: raise HTTPException(500,(proc.stderr or proc.stdout or 'local HA policy failed')[:1600])
        mode='standalone' if not enabled else ('two-node-witness' if voter_count==2 else 'quorum')
        try: app.state.ha.configure(mode=mode,witness=witness or None)
        except Exception: pass
        return {'configured':True,'enabled':enabled,'voters':voter_count,'witness':witness or None,'standbys':[w.get('node_id') for w in workers],'restart_scheduled':True,'replica_sync':replica_result}
    @app.get('/aim/v08/ha/replicas')
    async def v08_ha_replicas(request:Request):_require_admin(app,request);return sup.status().get('replicas') or {'targets':[]}
    @app.post('/aim/v08/benchmarks/run')
    async def v08_bench(request:Request):_require_admin(app,request);return await sup.benchmark()
    @app.post('/aim/v08/qualification/run-safe')
    async def v08_qual(request:Request):_require_admin(app,request);q=getattr(app.state,'qualification_v15',None);return q.run_safe() if q else {'error':'qualification unavailable'}
