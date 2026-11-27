"""Explicit appliance profiles. No hardware discovery or membership event selects a role.

The root-owned manifest is authoritative; old installations remain identifiable as
legacy until an administrator explicitly adopts a profile. This module uses only
the standard library so it also runs before the application virtualenv exists.
"""
from __future__ import annotations
import argparse, contextlib, copy, fcntl, json, os, re, shutil, stat
import subprocess, sys, tempfile, time, uuid
from pathlib import Path

CONFIG = Path('/etc/aim-os/node.json')
STATE = Path('/var/lib/aim-os/roles')
SYSTEMD = Path('/etc/systemd/system')
ENV = Path('/etc/aim-mesh/aim.env')
ALIASES = {'master':'orchestrator','coordinator':'orchestrator',
           'slave':'collaborator','worker':'collaborator'}
CONTROL = {'aim-mesh-coordinator.service','aim-os-mcp-gateway.service',
           'aim-os-open-webui.service','aim-os-openclaw.service','aim-os-hermes.service','aim-os-hermes-dashboard.service',
           'aim-os-fabric-https.service','docker.service','docker.socket'}
COMPUTE = {'aim-mesh-agent.service','aim-os-execution-llama.service',
           'aim-os-compute-rpc.service'}
WORKER_MANAGEMENT = {'aim-os-worker-enrollment.service','aim-os-enrollment-discovery.service'}
LOCAL = {'aim-os-llama.service','ollama.service'}
SERVICES = CONTROL | COMPUTE | WORKER_MANAGEMENT | LOCAL
DEFAULT_LIMITS = {'cache_bytes':100*1024**3,'cpu_percent':100,'memory_bytes':0}

def canonical(value):
    value=str(value or '').strip().lower()
    value=ALIASES.get(value,value)
    if value not in {'orchestrator','collaborator','unconfigured'}:
        raise ValueError('Choose orchestrator or collaborator')
    return value

def atomic(path, value, mode=0o644):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(prefix='.'+path.name+'.',dir=path.parent)
    try:
        with os.fdopen(fd,'w') as stream:
            os.fchmod(stream.fileno(),mode)
            stream.write(json.dumps(value,sort_keys=True,indent=2)+'\n' if not isinstance(value,str) else value)
            stream.flush();os.fsync(stream.fileno())
        os.replace(name,path)
        d=os.open(path.parent,os.O_RDONLY)
        try:os.fsync(d)
        finally:os.close(d)
    finally:
        Path(name).unlink(missing_ok=True)

def read_env(path=None):
    result={}
    try:
        for line in (path or ENV).read_text().splitlines():
            if '=' in line and not line.lstrip().startswith('#'):
                k,v=line.split('=',1);result[k]=v.strip().strip('"').strip("'")
    except FileNotFoundError:pass
    return result

def validate(data):
    if not isinstance(data,dict) or data.get('schema')!='aim.node.v59':
        raise ValueError('Invalid node role manifest')
    out=copy.deepcopy(data);out['role']=canonical(out.get('role'))
    if not re.fullmatch(r'[0-9a-f]{32}',str(out.get('node_id',''))):raise ValueError('Invalid node identity')
    revision=out.get('revision')
    if type(revision) is not int or revision<1:raise ValueError('Invalid role revision')
    limits=out.get('limits',{})
    if not isinstance(limits,dict) or set(limits)-set(DEFAULT_LIMITS):raise ValueError('Invalid resource limits')
    limits={**DEFAULT_LIMITS,**limits}
    for key,low,high in [('cache_bytes',1024**2,1024**5),('cpu_percent',1,100),('memory_bytes',0,1024**5)]:
        if type(limits[key]) is not int or not low<=limits[key]<=high:raise ValueError('Invalid '+key)
    out['limits']=limits
    if type(out.get('draining',False)) is not bool:raise ValueError('Invalid draining state')
    if out.get('scheduling','independent') not in {'independent','distributed'}:raise ValueError('Invalid scheduling mode')
    if set(out)-{'schema','node_id','role','revision','limits','draining','scheduling','updated_at','previous_role','pinned_models'}:
        raise ValueError('Unknown role manifest fields; secrets do not belong in this file')
    pins=out.get('pinned_models',[])
    if not isinstance(pins,list) or len(pins)>1024 or not all(isinstance(x,str) and re.fullmatch('[0-9a-f]{64}',x) for x in pins):raise ValueError('Invalid pinned model digests')
    return out

def load(path=None):
    path=path or CONFIG
    try:
        st=path.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o022 or st.st_uid!=0:
            raise ValueError('Node manifest must be a root-owned regular file without group/other write access')
        return validate(json.loads(path.read_text()))
    except FileNotFoundError:return None

def profile(role, previous=None, **options):
    previous=previous or {};role=canonical(role)
    return validate({'schema':'aim.node.v59','node_id':previous.get('node_id') or uuid.uuid4().hex,
                     'revision':previous.get('revision',0)+1,'role':role,
                     'previous_role':previous.get('role'),'pinned_models':previous.get('pinned_models',[]),'limits':previous.get('limits',DEFAULT_LIMITS),
                     'draining':previous.get('draining',False),'scheduling':previous.get('scheduling','independent'),
                     'updated_at':time.time(),**options})

def capabilities(data=None):
    data=data if data is not None else load()
    if data is None:
        env=read_env();role=env.get('AIM_OS_ROLE') or os.getenv('AIM_OS_ROLE','')
        role='legacy-solo' if (env.get('AIM_OS_MODE') or os.getenv('AIM_OS_MODE'))=='solo' else ALIASES.get(role,role or 'unconfigured')
        return {'role':role,'explicit':False,'migration_required':True}
    role=data['role'];master=role=='orchestrator';worker=role=='collaborator'
    return {'role':role,'explicit':True,'migration_required':False,'revision':data['revision'],
            'web_ui':master,'enrollment_portal':worker,'authoritative_storage':master,'agents':master,'skills_registry':master,
            'inference':worker,'compute':worker,'mcp_host_tools':master or worker,
            'cli':True,'ssh':True,'draining':data.get('draining',False),
            'scheduling':data.get('scheduling','independent'),'limits':data['limits']}

def service_allowed(name, data=None):
    data=data if data is not None else load()
    if data is None:return True  # Legacy services are migrated explicitly, never guessed.
    role=data['role']
    if name in LOCAL:return False
    if name in CONTROL or name.startswith(('aimapp-','aim-os-app-')):return role=='orchestrator'
    if name in COMPUTE or name in WORKER_MANAGEMENT:return role=='collaborator'
    return True

def require(capability):
    caps=capabilities()
    if caps.get('explicit') and not caps.get(capability):
        raise ValueError(f"{capability} is unavailable on role={caps['role']}")

def control_plane_mode(legacy='solo'):
    data=load()
    if data:
        if data['role']!='orchestrator':raise ValueError('This node is not an Orchestrator')
        return 'cluster'
    return legacy

def coordinator_verify():
    """Pass explicitly to httpx, including trust_env=False clients."""
    ca=Path('/etc/aim-os/coordinator-ca.crt')
    return str(ca) if ca.is_file() else True

def ctl(*args, check=True):
    timeout=3 if args and args[0] in {'is-active','is-enabled'} else 120
    return subprocess.run(['systemctl',*args],check=check,capture_output=True,text=True,timeout=timeout)

def active(name):
    try:return ctl('is-active','--quiet',name,check=False).returncode==0
    except (OSError,subprocess.TimeoutExpired):return False

def managed_services():
    found=set(SERVICES)
    for root in (SYSTEMD,Path('/usr/lib/systemd/system')):
        if root.is_dir():
            found.update(p.name for p in root.glob('aimapp-*.service'))
            found.update(p.name for p in root.glob('aim-os-app-*.service'))
    return found

def write_guards(data):
    for name in managed_services():
        dest=SYSTEMD/(name+'.d')/'95-aim-os-role.conf'
        allowed=service_allowed(name,data)
        text=('[Unit]\nAfter=aim-os-role-recovery.service\nRefuseManualStart='+('no' if allowed else 'yes')+'\n'
              '[Service]\nExecCondition=/usr/local/sbin/aim-os-role-check '+name+'\n')
        if name.endswith('.socket'):
            text='[Unit]\nRefuseManualStart='+('no' if allowed else 'yes')+'\n'+('' if allowed else 'ConditionPathExists=!/etc/aim-os/node.json\n')
        if name in COMPUTE:text+='Slice=aim-os-compute.slice\n'
        atomic(dest,text)
    limits=data['limits']
    # Percentage is a share of all logical CPUs, matching the setup UI wording.
    quota=limits['cpu_percent']*(os.cpu_count() or 1)
    atomic(SYSTEMD/'aim-os-compute.slice','[Unit]\nDescription=AIM worker compute limits\n[Slice]\n'
           f'CPUQuota={quota}%\nMemoryMax='+ (str(limits['memory_bytes']) if limits['memory_bytes'] else 'infinity')+'\n')

def set_role_env(data):
    env=read_env();env['AIM_OS_ROLE']={'orchestrator':'coordinator','collaborator':'worker','unconfigured':'unconfigured'}[data['role']]
    env['AIM_OS_MODE']='cluster';env['AIM_SECURE_MULTIWORKER']='1' if data.get('scheduling')=='distributed' else '0'
    env['AIM_HA_AUTO_FAILOVER']='0';env['AIM_HA_ENABLED']='0'
    atomic(ENV,''.join(f'{k}={v}\n' for k,v in env.items()),0o640)
    try:shutil.chown(ENV,user='root',group='aimmesh')
    except LookupError:pass

def docker_inventory():
    if not shutil.which('docker'):return []
    result=subprocess.run(['docker','ps','--format','{{.Names}}'],capture_output=True,text=True)
    if result.returncode:
        if active('docker.service'):raise ValueError('Cannot inspect Docker workloads before role conversion')
        return []
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]

def owner_busy():
    try:
        owner=json.loads(Path('/var/lib/aim-mesh/execution-owner-v56.json').read_text())
        if owner.get('request_id') and float(owner.get('expires_at',0))>time.time():return True
    except FileNotFoundError:pass
    except (ValueError,TypeError):raise ValueError('Cannot determine worker ownership; inspect its reservation state')
    # Agent workflow state is durable; never cut off active root tools on conversion.
    try:
        try:from .agent_state_v58 import RunStore
        except ImportError:from agent_state_v58 import RunStore
        for root in (Path('/var/lib/aim-os/agent-workbench'),Path('/var/lib/aim-os/worker-tool-workbench')):
            if root.exists() and any(r.get('state') in {'running','corrupt'} for r in RunStore(root).list(1000)):return True
    except (OSError,ValueError):raise ValueError('Cannot verify active agent runs')
    return False

@contextlib.contextmanager
def lock():
    STATE.mkdir(parents=True,exist_ok=True);STATE.chmod(0o700)
    with (STATE/'role.lock').open('a') as stream:
        fcntl.flock(stream,fcntl.LOCK_EX)
        yield

def verify(data=None):
    data=data or load()
    if not data:raise ValueError('Select an explicit role first')
    bad=[name for name in managed_services() if not service_allowed(name,data) and active(name)]
    if bad:raise ValueError('Role violation: prohibited services active: '+', '.join(sorted(bad)))
    return {'valid':True,**capabilities(data)}

def _restore_record(record, deferred=False):
    # Restore only files owned by this engine; never restore application data.
    for raw,value in record['files'].items():
        p=Path(raw)
        if value is None:p.unlink(missing_ok=True)
        else:
            atomic(p,value['text'],value['mode'])
            if 'uid' in value:os.chown(p,value['uid'],value['gid'])
    ctl('daemon-reload')
    for name,was_enabled in record.get('enabled',{}).items():
        ctl('enable' if was_enabled else 'disable',name,check=False)
    for name,was_active in record['active'].items():
        if was_active:ctl('start',*(['--no-block'] if deferred else []),name)
        elif active(name):ctl('stop',name)
    if record.get('containers'):
        if deferred:
            # Starting an After=recovery unit synchronously from recovery itself
            # deadlocks the boot transaction. Queue restoration after this unit exits.
            subprocess.run(['systemd-run','--unit=aim-role-app-recovery-'+record['id'][:12],
                '--property=After=aim-os-role-recovery.service docker.service','--property=Requires=docker.service',
                '--no-block','/usr/bin/docker','start',*record['containers']],check=True,capture_output=True)
        else:subprocess.run(['docker','start',*record['containers']],check=True,capture_output=True)
    record['state']='rolled_back';record['finished_at']=time.time()
    atomic(STATE/'transaction.json',record,0o600)

def recover_locked(deferred=False):
    path=STATE/'transaction.json'
    if not path.exists():return
    record=json.loads(path.read_text())
    if record.get('state') in {'preparing','applying','rollback_failed'}:_restore_record(record,deferred=deferred)

def apply(target, *, activate=True, data_migrated=False, options=None):
    """Crash-recoverable profile convergence; conversion never deletes user data."""
    target=canonical(target)
    with lock():
        recover_locked();prior=load()
        changing=prior and prior['role']!=target
        if changing and target=='orchestrator' and enrolled():raise ValueError('Detach the Collaborator from its current cluster before creating an Orchestrator')
        if changing and owner_busy():raise ValueError('Drain active jobs and agent runs before changing role')
        if changing and prior['role']=='orchestrator' and target!='orchestrator' and not data_migrated:
            raise ValueError('Orchestrator conversion requires --data-migrated after backup/migration of authoritative data')
        containers=docker_inventory() if target=='collaborator' else []
        if any(not n.startswith('aimapp-') for n in containers):raise ValueError('Move unrelated running containers before selecting Collaborator')
        desired=profile(target,prior,**(options or {}));names=managed_services()
        if prior and desired['limits']!=prior['limits'] and owner_busy():raise ValueError('Drain active workloads before changing compute limits')
        paths=[CONFIG,ENV,SYSTEMD/'aim-os-compute.slice']+[SYSTEMD/(n+'.d')/'95-aim-os-role.conf' for n in names]
        files={}
        for p in paths:
            files[str(p)]={'text':p.read_text(),'mode':stat.S_IMODE(p.stat().st_mode),'uid':p.stat().st_uid,'gid':p.stat().st_gid} if p.is_file() else None
        record={'schema':'aim.role.transaction.v59','id':uuid.uuid4().hex,'target':target,
                'state':'preparing','files':files,'containers':containers,'active':{n:active(n) for n in names},'enabled':{n:ctl('is-enabled','--quiet',n,check=False).returncode==0 for n in names},'started_at':time.time()}
        atomic(STATE/'transaction.json',record,0o600)
        try:
            # Publish restrictive policy before touching services, so concurrent API
            # calls cannot restart an engine while convergence is in progress.
            atomic(CONFIG,desired);set_role_env(desired);write_guards(desired)
            record['state']='applying';atomic(STATE/'transaction.json',record,0o600)
            ctl('daemon-reload')
            if containers:subprocess.run(['docker','stop',*containers],check=True,capture_output=True)
            for name in names:
                if not service_allowed(name,desired):
                    ctl('stop',name,check=False);ctl('disable',name,check=False)
            if activate:
                if changing:
                    subprocess.run(['/usr/local/sbin/aim-os-node-helper-v05','unit','prepare-profile',target],check=True)
                service={'orchestrator':'aim-mesh-coordinator.service','collaborator':'aim-mesh-agent.service'}.get(target)
                if service:
                    if target=='collaborator' and not enrolled():raise ValueError('Collaborator awaits enrollment; use --no-start until joined')
                    ctl('enable',service)
                    if not active(service):ctl('start',service)
                    if not active(service):raise ValueError('Role service did not become active: '+service)
            result=verify(desired)
            record['state']='committed';record['finished_at']=time.time()
            atomic(STATE/'transaction.json',record,0o600)
            return result
        except BaseException:
            try:_restore_record(record)
            except BaseException as exc:
                record['state']='rollback_failed';record['rollback_error']=str(exc)[:1000]
                atomic(STATE/'transaction.json',record,0o600)
            raise

def mesh_state_dir():
    """Use the same durable identity root from CLI, service and recovery paths.

    AIM Mesh's upstream default is ~/.aim-mesh. Appliance administration must
    never depend on the caller's HOME; the installed environment is authoritative.
    """
    value=read_env().get('AIM_MESH_STATE_DIR') or os.getenv('AIM_MESH_STATE_DIR') or '/var/lib/aim-mesh'
    path=Path(value)
    if not path.is_absolute() or not re.fullmatch(r'/[A-Za-z0-9_./-]+',str(path)) or '..' in path.parts:
        raise ValueError('AIM_MESH_STATE_DIR must be an absolute systemd-safe path without whitespace or parent traversal')
    return path


def enrolled():
    root=mesh_state_dir()
    paths=[root/'fabric'/n for n in ('device.crt','device-ed25519.pem','cluster-ca.crt','lease-signing-public.pem')]
    paths.extend((root/'credentials.json',root/'node.json'))
    try:
        if not all(stat.S_ISREG(p.lstat().st_mode) and p.stat().st_size for p in paths):return False
        credentials=json.loads((root/'credentials.json').read_text())
        node=json.loads((root/'node.json').read_text())
        return (isinstance(credentials,dict) and isinstance(node,dict)
                and bool(credentials.get('node_key') and credentials.get('coordinator') and node.get('node_id')))
    except (FileNotFoundError,ValueError,TypeError,OSError):return False

def drain(enabled=True):
    with lock():
        data=load()
        if not data or data['role']!='collaborator':raise ValueError('Drain is a Collaborator operation')
        data=profile(data['role'],data,draining=bool(enabled));atomic(CONFIG,data)
        return {'draining':enabled,'busy':owner_busy(),**capabilities(data)}

def check_dispatch():
    data=load()
    if data and (data['role']!='collaborator' or data.get('draining')):
        raise ValueError('Worker is draining or not a Collaborator')

def main(argv=None):
    parser=argparse.ArgumentParser(description='AIM OS explicit role policy')
    sub=parser.add_subparsers(dest='action',required=True)
    sub.add_parser('status');sub.add_parser('verify');sub.add_parser('recover')
    p=sub.add_parser('check');p.add_argument('service')
    p=sub.add_parser('apply');p.add_argument('role');p.add_argument('--no-start',action='store_true');p.add_argument('--data-migrated',action='store_true')
    p.add_argument('--cache-gib',type=int);p.add_argument('--cpu-percent',type=int);p.add_argument('--memory-gib',type=int)
    p.add_argument('--scheduling',choices=['independent','distributed'])
    p=sub.add_parser('drain');p.add_argument('--resume',action='store_true')
    p=sub.add_parser('pin');p.add_argument('digest');p.add_argument('--remove',action='store_true')
    args=parser.parse_args(argv)
    if args.action=='status':print(json.dumps(capabilities()));return
    if args.action=='check':raise SystemExit(0 if service_allowed(args.service) else 1)
    if os.geteuid()!=0:raise ValueError('Root administration required')
    if args.action=='verify':result=verify()
    elif args.action=='recover':
        with lock():recover_locked(deferred=True)
        result={'recovered':True}
    elif args.action=='drain':result=drain(not args.resume)
    elif args.action=='pin':
        if not re.fullmatch('[0-9a-f]{64}',args.digest):raise ValueError('Invalid model SHA-256')
        with lock():
            prior=load()
            if not prior or prior['role']!='collaborator':raise ValueError('Pinning requires a Collaborator')
            pins=set(prior.get('pinned_models',[]))
            if args.remove:pins.discard(args.digest)
            else:pins.add(args.digest)
            data=profile(prior['role'],prior,draining=prior.get('draining',False),pinned_models=sorted(pins));atomic(CONFIG,data)
            result={'pinned_models':sorted(pins)}
    else:
        options={};prior=load() or {};limits=dict(prior.get('limits',DEFAULT_LIMITS))
        for name,key,factor in [('cache_gib','cache_bytes',1024**3),('cpu_percent','cpu_percent',1),('memory_gib','memory_bytes',1024**3)]:
            value=getattr(args,name)
            if value is not None:limits[key]=value*factor
        options['limits']=limits
        if args.scheduling:options['scheduling']=args.scheduling
        result=apply(args.role,activate=not args.no_start,data_migrated=args.data_migrated,options=options)
    print(json.dumps(result))

if __name__=='__main__':
    try:main()
    except (ValueError,OSError,subprocess.SubprocessError) as exc:
        print('Role operation failed: '+str(exc),file=sys.stderr);raise SystemExit(2)
