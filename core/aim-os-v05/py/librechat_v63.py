"""On-demand LibreChat Docker stack; no local LLM engine is deployed."""
from __future__ import annotations
import contextlib,fcntl,json,os,re,secrets,tempfile,time,urllib.request
from pathlib import Path
ROOT=Path('/var/lib/aim-os/apps/librechat')
AIM_ENV=Path('/etc/aim-mesh/aim.env')
# Release tag + OCI index digest; re-qualify with CONFIG_VERSION per docs/HF29-LIBRECHAT-NATIVE-VALIDATION.md.
IMAGE_RELEASE='v0.9.0-rc1'
IMAGE_DIGEST='sha256:acf517c14d7270226167a2164ea722994bc9c5b616a17a9f16ae115e6420d78a'
IMAGE=f'registry.librechat.ai/librechat-ai/librechat:{IMAGE_RELEASE}@{IMAGE_DIGEST}'
MONGO_IMAGE_RELEASE='8.0.20'
MONGO_IMAGE_DIGEST='sha256:098862b1339f031900ca66cf8fef799e616d6324fa41b9a263f2ec899552c1ef'
MONGO_IMAGE=f'mongo:{MONGO_IMAGE_RELEASE}@{MONGO_IMAGE_DIGEST}'
CONFIG_VERSION='1.3.20'
PROJECT='aim-librechat'
PORT=3080

def write(path,text,mode=0o600):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(prefix='.'+path.name,dir=path.parent)
    try:
        with os.fdopen(fd,'w') as f:os.fchmod(f.fileno(),mode);f.write(text);f.flush();os.fsync(f.fileno())
        os.replace(name,path)
    finally:Path(name).unlink(missing_ok=True)

def read_env(path):
    try:return dict(line.split('=',1) for line in path.read_text().splitlines() if '=' in line and not line.lstrip().startswith('#'))
    except FileNotFoundError:return {}

<<<<<<< Updated upstream
def config():
    return {'version':'1.3.17','cache':False,'endpoints':{'custom':[{'name':'AIM','apiKey':'${AIM_INTERFACE_KEY}',
        'baseURL':'http://host.docker.internal:${AIM_BROKER_PORT}/aim/v06/openai/v1','models':{'default':[],'fetch':True},
=======
def _aim_port():
    aim=read_env(AIM_ENV)
    key=aim.get('AIM_INTERFACE_KEY','')
    if not key:raise ValueError('AIM client API key is missing; configure the coordinator first')
    port=aim.get('AIM_COORDINATOR_PORT','7800')
    if not port.isdigit() or not 1024<=int(port)<=65535:raise ValueError('Invalid AIM broker port')
    return key,int(port)

def config(method='docker',port=None):
    if method=='native':
        broker=int(port or _aim_port()[1])
        base=f'http://127.0.0.1:{broker}/aim/v06/openai/v1'
    else:
        base='http://host.docker.internal:${AIM_BROKER_PORT}/aim/v06/openai/v1'
    return {'version':CONFIG_VERSION,'cache':False,'endpoints':{'custom':[{'name':'AIM','apiKey':'${AIM_INTERFACE_KEY}',
        'baseURL':base,'models':{'default':['AIM'],'fetch':True},
>>>>>>> Stashed changes
        'titleConvo':False,'modelDisplayLabel':'AIM worker fabric'}]}}

def compose():
    # JSON is a YAML subset accepted by Docker Compose and LibreChat's YAML loader.
    return {'services':{
        'mongodb':{'image':MONGO_IMAGE,'container_name':'aimapp-librechat-mongodb','restart':'unless-stopped',
          'volumes':['database:/data/db'],'networks':['data'],'command':['mongod','--bind_ip_all'],
          'healthcheck':{'test':['CMD','mongosh','--quiet','--eval','db.adminCommand({ping:1}).ok'], 'interval':'5s','timeout':'5s','retries':30}},
        'api':{'image':IMAGE,'container_name':'aimapp-librechat','restart':'unless-stopped','user':'0:0',
          'ports':[f'{PORT}:3080'],'depends_on':{'mongodb':{'condition':'service_healthy'}},'networks':['data','broker'],
          'extra_hosts':['host.docker.internal:host-gateway'],'env_file':['.env'],
          'environment':{'HOST':'0.0.0.0','PORT':'3080','NODE_ENV':'production','MONGO_URI':'mongodb://mongodb:27017/LibreChat','SEARCH':'false','ENDPOINTS':'custom,agents'},
          'volumes':['./librechat.yaml:/app/librechat.yaml:ro','uploads:/app/uploads','images:/app/client/public/images','logs:/app/logs','data:/app/data']}},
      'networks':{'data':{'internal':True},'broker':{}},'volumes':{n:{} for n in ['database','uploads','images','logs','data']}}

def command(*args):return ['docker','compose','--project-name',PROJECT,'--project-directory',str(ROOT),'-f',str(ROOT/'compose.json'),*args]

<<<<<<< Updated upstream
def status():
=======
def _compose_images():
    try:
        stack=json.loads((Path(ROOT)/'compose.json').read_text())
        services=stack.get('services')
        if not isinstance(services,dict):return {}
        return {name:value.get('image') for name,value in services.items() if isinstance(value,dict)}
    except (OSError,ValueError,AttributeError):return {}

def _read_receipt(method):
    root=method_root(method);receipt_file=root/'manifest.installed.json'
>>>>>>> Stashed changes
    try:
        value=json.loads((ROOT/'manifest.installed.json').read_text())
        if not isinstance(value,dict) or any(type(value.get(k)) is not bool for k in ('installed','running')):
            raise ValueError('Invalid LibreChat installation receipt')
        return value
    except FileNotFoundError:return {'installed':False,'running':False}
    except (OSError,ValueError) as exc:
        try:installed=(ROOT/'compose.json').is_file()
        except OSError:installed=False
        return {'installed':installed,'running':False,'error':type(exc).__name__+': configuration metadata unavailable'}

def receipt(installed,running,health_error=None):
    write(ROOT/'manifest.installed.json',json.dumps({'id':'librechat','name':'LibreChat','installed':installed,'running':running,
        'install_method':'docker','port':PORT,'owner':'coordinator','container':'aimapp-librechat','updated_at':time.time(),
        'health_error':health_error,
        'data_policy':'Compose named volumes and credentials survive removal'},indent=2)+'\n',0o644)

@contextlib.contextmanager
def lifecycle_lock():
    ROOT.mkdir(parents=True,exist_ok=True);ROOT.chmod(0o755)
    with (ROOT/'.lifecycle.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        yield

<<<<<<< Updated upstream
def configure():
    ROOT.mkdir(parents=True,exist_ok=True);ROOT.chmod(0o755)
    old={k:v.replace('$$','$') for k,v in read_env(ROOT/'.env').items()};aim=read_env(AIM_ENV);key=aim.get('AIM_INTERFACE_KEY','')
    if not key:raise ValueError('AIM client API key is missing; configure the coordinator first')
    port=aim.get('AIM_COORDINATOR_PORT','7800')
    if not port.isdigit() or not 1024<=int(port)<=65535:raise ValueError('Invalid AIM broker port')
    env={**old,'AIM_INTERFACE_KEY':key,'AIM_BROKER_PORT':port,'ALLOW_REGISTRATION':old.get('ALLOW_REGISTRATION','true'),
         'ALLOW_EMAIL_LOGIN':'true','ALLOW_SOCIAL_LOGIN':'false','SEARCH':'false'}
=======
def _build_env(root,method):
    old={k:v.replace('$$','$') for k,v in read_env(root/'.env').items()}
    key,port=_aim_port()
    env={**old,'AIM_INTERFACE_KEY':key,'AIM_BROKER_PORT':str(port),'ALLOW_REGISTRATION':old.get('ALLOW_REGISTRATION','true'),
         'ALLOW_EMAIL_LOGIN':'true','ALLOW_SOCIAL_LOGIN':'false','SEARCH':'false','SCHEDULES_SINGLE_PROCESS':'true'}
>>>>>>> Stashed changes
    for name,size in [('JWT_SECRET',32),('JWT_REFRESH_SECRET',32),('CREDS_KEY',32),('CREDS_IV',16)]:
        if name in old:
            valid=bool(re.fullmatch('[0-9a-fA-F]{'+str(size*2)+'}',old[name])) if name.startswith('CREDS_') else len(old[name])>=32
            if not valid:raise ValueError('Existing LibreChat '+name+' is invalid; restore the original secret before retrying')
        else:env[name]=secrets.token_hex(size)
    if any(any(c in str(v) for c in '\n\r\0') for v in env.values()):raise ValueError('Invalid LibreChat environment value')
<<<<<<< Updated upstream
    # Compose interpolates dollar signs in env files. API keys use AIM's existing URL-safe syntax.
    text=''.join(k+'='+str(v).replace('$','$$')+'\n' for k,v in sorted(env.items()))
    desired={'.env':(text,0o600),'librechat.yaml':(json.dumps(config(),indent=2)+'\n',0o644),'compose.json':(json.dumps(compose(),indent=2)+'\n',0o644)}
    changed=any(not (ROOT/name).is_file() or (ROOT/name).read_text()!=value for name,(value,_) in desired.items())
    for name,(value,mode) in desired.items():write(ROOT/name,value,mode)
    return changed

def wait_ready(seconds=120):
=======
    if method=='native':
        # Both packaged methods run one LibreChat Node process and no Redis.
        # Assert single replica so LibreChat starts its scheduler and event reconcilers.
        env.update({'HOST':'0.0.0.0','PORT':'3080','NODE_ENV':'production','CONFIG_PATH':str(root/'librechat.yaml'),
                    'MONGO_URI':f'mongodb://127.0.0.1:{MONGO_PORT}/LibreChat','ENDPOINTS':'custom,agents'})
        return env,{k:str(v) for k,v in env.items()}
    # Compose interpolates dollar signs in env files. API keys use AIM's existing URL-safe syntax.
    escaped={k:str(v).replace('$','$$') for k,v in env.items()}
    return env,escaped

def configure(method='docker'):
    root=method_root(method);root.mkdir(parents=True,exist_ok=True);root.chmod(0o755)
    env,escaped=_build_env(root,method)
    text=''.join(k+'='+v+'\n' for k,v in sorted(escaped.items()))
    if method=='native':
        config_text=json.dumps(config('native',int(env['AIM_BROKER_PORT'])),indent=2)+'\n'
        desired={'.env':(text,0o600),'librechat.yaml':(config_text,0o644)}
    else:
        desired={'.env':(text,0o600),'librechat.yaml':(json.dumps(config(),indent=2)+'\n',0o644),'compose.json':(json.dumps(compose(),indent=2)+'\n',0o644)}
    changed=False
    for name,(value,mode) in desired.items():
        path=root/name
        if path.is_file() and path.read_text()==value and (path.stat().st_mode&0o777)==mode:continue
        write(path,value,mode);changed=True
    return changed

def _os_release():
    info={}
    try:
        for line in Path(OS_RELEASE).read_text(encoding='utf-8',errors='replace').splitlines():
            if '=' in line and not line.lstrip().startswith('#'):
                key,value=line.split('=',1);info[key.strip()]=value.strip().strip('"\'')
    except OSError:pass
    return info

def _mongo_repo():
    info=_os_release();distro=(info.get('ID') or 'debian').lower()
    base='ubuntu' if distro in {'ubuntu','linuxmint','pop'} else 'debian'
    codename=info.get('VERSION_CODENAME') or info.get('UBUNTU_CODENAME') or 'bookworm'
    return f'https://repo.mongodb.org/apt/{base}',codename

def _node_version_ok(run):
    if not shutil.which('node'):return False
    code=f'process.exit(Number(process.versions.node.split(".")[0]) >= {NODE_MIN_MAJOR} ? 0 : 1)'
    try:
        proc=run(['node','-e',code])
        return getattr(proc,'returncode',0)==0
    except Exception:
        return False

def _node_ready(run):
    return _node_version_ok(run) and bool(shutil.which('npm'))

def _mongo_repo_candidates():
    base,codename=_mongo_repo()
    candidates=[(base,codename)]
    fallbacks=['bookworm','bullseye'] if base.rstrip('/').endswith('/debian') else ['noble','jammy']
    for fallback in fallbacks:
        if fallback!=codename:candidates.append((base,fallback))
    return candidates

def ensure_native_prerequisites(run):
    """Install git, build tools, Node.js 24 LTS and MongoDB 8.0 before cloning/building LibreChat."""
    if not shutil.which('apt-get'):
        raise RuntimeError('Native LibreChat requires Debian/Ubuntu apt and systemd')
    base_missing=[]
    if not shutil.which('git'):base_missing.append('git')
    if not shutil.which('curl'):base_missing.append('curl')
    if not all(shutil.which(cmd) for cmd in ('gcc','g++','make')):base_missing.append('build-essential')
    if not shutil.which('python3'):base_missing.append('python3')
    if base_missing:
        # Fresh minimal images can have empty apt lists; refresh before the first install.
        run(['apt-get','update'])
        run(['apt-get','install','-y',*base_missing,'ca-certificates'])
    if not _node_ready(run):
        with tempfile.NamedTemporaryFile(prefix='aim-os-nodesource-setup-',suffix='.sh',delete=False) as handle:
            setup=Path(handle.name)
        try:
            run(['curl','--proto','=https','--tlsv1.2','-fsSL',f'https://deb.nodesource.com/setup_{NODE_SETUP_SERIES}','-o',str(setup)])
            run(['bash',str(setup)])
        finally:setup.unlink(missing_ok=True)
        run(['apt-get','update'])
        run(['apt-get','install','-y','nodejs'])
        if not _node_ready(run):
            raise RuntimeError(f'Node.js {NODE_MIN_MAJOR}+ and npm installation failed; install Node.js {NODE_SETUP_SERIES} and retry')
    if not shutil.which('mongod'):
        keyring=Path(KEYRING_DIR);sources=Path(APT_SOURCES)
        keyring.mkdir(parents=True,exist_ok=True);sources.mkdir(parents=True,exist_ok=True)
        key=keyring/'mongodb-server-8.0.asc'
        run(['curl','--proto','=https','--tlsv1.2','-fsSL','https://www.mongodb.org/static/pgp/server-8.0.asc','-o',str(key)])
        last_error=None
        for base,codename in _mongo_repo_candidates():
            write(sources/'mongodb-org-8.0.list',f'deb [signed-by={key}] {base} {codename}/mongodb-org/8.0 main\n',0o644)
            try:
                run(['apt-get','update'])
                run(['apt-get','install','-y','mongodb-org-server'])
            except Exception as exc:
                last_error=exc
                if shutil.which('mongod'):break
                continue
            if shutil.which('mongod'):break
        if not shutil.which('mongod'):
            raise RuntimeError('MongoDB 8.0 installation failed for this distribution; install mongodb-org-server and retry: '+str(last_error or 'package not found'))

def _runtime_policy():
    try:from . import runtime_policy_v62 as runtime
    except ImportError:
        try:import runtime_policy_v62 as runtime
        except ImportError:from aim_mesh import runtime_policy_v62 as runtime
    return runtime

def _git_head(src):
    try:
        proc=subprocess.run(['git','-C',str(src),'rev-parse','--verify','HEAD'],capture_output=True,text=True)
    except OSError:
        return ''
    return proc.stdout.strip() if proc.returncode==0 else ''

def _ensure_native_source(run):
    src=method_root('native')/'src'
    if src.exists() and not (src/'.git').is_dir():
        raise RuntimeError('Existing native LibreChat source directory is not a git checkout: '+str(src))
    if not (src/'.git').is_dir():
        src.mkdir(parents=True,exist_ok=True)
        run(['git','init',str(src)])
    if _git_head(src)!=NATIVE_COMMIT:
        run(['git','-C',str(src),'fetch','--depth','1',NATIVE_REPO,NATIVE_COMMIT])
        run(['git','-C',str(src),'-c','advice.detachedHead=false','checkout','--detach',NATIVE_COMMIT])
    if not (src/'package.json').is_file():
        # Fake runners or interrupted clones may leave an empty tree; never pretend it is built.
        raise RuntimeError('LibreChat source checkout is incomplete: '+str(src))
    npm=shutil.which('npm') or 'npm'
    run([npm,'--prefix',str(src),'ci'])
    run([npm,'--prefix',str(src),'run','frontend'])

def _write_native_units():
    root=method_root('native');systemd=Path(SYSTEMD_DIR);systemd.mkdir(parents=True,exist_ok=True)
    (root/'mongodb').mkdir(parents=True,exist_ok=True);(root/'logs').mkdir(parents=True,exist_ok=True)
    mongod=shutil.which('mongod') or '/usr/bin/mongod'
    node=shutil.which('node') or '/usr/bin/node'
    mongo_unit=('[Unit]\nDescription=AIM OS LibreChat MongoDB\nAfter=network.target\n\n[Service]\nType=simple\n'
        f'ExecStart={mongod} --dbpath {root}/mongodb --bind_ip 127.0.0.1 --port {MONGO_PORT}\n'
        'Restart=on-failure\nRestartSec=3\n\n[Install]\nWantedBy=multi-user.target\n')
    app_unit=('[Unit]\nDescription=AIM OS Native LibreChat\nAfter=network-online.target aim-os-librechat-mongodb.service\n'
        'Requires=aim-os-librechat-mongodb.service\n\n[Service]\nType=simple\n'
        f'WorkingDirectory={root}/src\nEnvironmentFile={root}/.env\n'
        f'ExecStart={node} {root}/src/api/server/index.js\n'
        'Restart=on-failure\nRestartSec=3\n\n[Install]\nWantedBy=multi-user.target\n')
    units={'aim-os-librechat-mongodb.service':mongo_unit,'aim-os-librechat.service':app_unit}
    changed=[]
    for name,text in units.items():
        path=systemd/name
        if path.is_file() and path.read_text()==text:continue
        write(path,text,0o644);changed.append(name)
    return changed

def wait_ready(seconds=300):
>>>>>>> Stashed changes
    deadline=time.monotonic()+seconds;client=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    while time.monotonic()<deadline:
        try:
            with client.open(f'http://127.0.0.1:{PORT}/health',timeout=2) as r:
                if r.status==200:return
        except OSError:pass
        time.sleep(1)
    raise RuntimeError('LibreChat did not become healthy on port 3080; inspect docker compose logs in '+str(ROOT))

def action(verb,run):
    if verb not in {'install','start','stop','restart','uninstall'}:raise ValueError('Unsupported LibreChat action')
    ROOT.mkdir(parents=True,exist_ok=True);ROOT.chmod(0o755)
    with lifecycle_lock():
        if verb in {'install','start','restart'}:
<<<<<<< Updated upstream
            if verb!='install' and not status().get('installed'):raise ValueError('Install LibreChat first')
            try:from . import runtime_policy_v62 as runtime
            except ImportError:import runtime_policy_v62 as runtime
            runtime.require_exclusive('docker',require_installed=True)
            receipt(True,False)
=======
            if verb!='install' and not _read_receipt(method).get('installed'):raise ValueError('Install LibreChat first')
            runtime=_runtime_policy();installed=runtime.installed();req=runtime.librechat_requirement(method,installed)
            if not req['present']:
                if method=='docker':raise ValueError('LibreChat Docker method requires Ollama')
                raise ValueError('LibreChat native method requires llama.cpp')
            runtime.require_exclusive(req['runtime'],require_installed=True)
            if method=='docker':runtime.require_exclusive('docker',require_installed=True)
            receipt(True,False,method=method)
>>>>>>> Stashed changes
            try:
                configure();run(command('config','--quiet'))
                if verb=='install':run(command('pull'))
                run(command('up','-d'))
                if verb=='restart':run(command('restart'))
                wait_ready()
            except BaseException:
                receipt(True,False,'LibreChat '+verb+' failed; inspect the job/container logs and retry')
                raise
            receipt(True,True)
            return {'installed':True,'running':True,'healthy':True,'port':PORT,'data_preserved':True}
        elif verb=='stop':
<<<<<<< Updated upstream
            if (ROOT/'compose.json').is_file():run(command('stop'))
            receipt(status().get('installed',False),False);return {'stopped':True,'data_preserved':True}
=======
            installed=bool(_read_receipt(method).get('installed'))
            if method=='docker':
                if (root/'compose.json').is_file():run(command('stop'))
            else:
                units=['aim-os-librechat.service','aim-os-librechat-mongodb.service']
                present=[u for u in units if (Path(SYSTEMD_DIR)/u).exists()]
                if present:run(['systemctl','stop',*present])
            receipt(installed,False,method=method);return {'stopped':True,'method':method,'data_preserved':True}
>>>>>>> Stashed changes
        else:
            if (ROOT/'compose.json').is_file():run(command('down','--remove-orphans'))
            receipt(False,False);return {'removed':True,'data_preserved':True}

def sync(run):
    with lifecycle_lock():
        current=status()
        if not current.get('installed'):return {'installed':False}
<<<<<<< Updated upstream
        changed=configure()
        if changed and current.get('running'):
            try:
                run(command('up','-d','--force-recreate','api'))
                wait_ready()
            except BaseException:
                receipt(True,False,'LibreChat readiness failed after configuration change')
                raise
            receipt(True,True)
        return {'installed':True,'updated':changed}
=======
        updated=False
        docker_state=methods.get('docker') or {}
        if docker_state.get('installed'):
            previous_images=_compose_images()
            changed=configure('docker')
            if changed and docker_state.get('running'):
                try:
                    services=['api']
                    if _compose_images().get('mongodb')!=previous_images.get('mongodb'):
                        services.append('mongodb')
                    run(command('up','-d','--force-recreate',*services));wait_ready()
                except BaseException:
                    receipt(True,False,'LibreChat readiness failed after configuration change',method='docker');raise
                receipt(True,True,method='docker')
            elif changed:receipt(True,False,method='docker')
            updated=updated or changed
        native_state=methods.get('native') or {}
        if native_state.get('installed'):
            changed_files=configure('native')
            changed_units=_write_native_units()
            changed=bool(changed_files or changed_units)
            if changed and native_state.get('running'):
                try:
                    if changed_units:
                        run(['systemctl','daemon-reload'])
                        if 'aim-os-librechat-mongodb.service' in changed_units:
                            run(['systemctl','restart','aim-os-librechat-mongodb.service'])
                    run(['systemctl','restart','aim-os-librechat.service']);wait_ready()
                except BaseException:
                    receipt(True,False,'Native LibreChat readiness failed after configuration or unit change',method='native');raise
                receipt(True,True,method='native')
            elif changed:receipt(True,False,method='native')
            updated=updated or changed
        return {'installed':True,'updated':updated}
>>>>>>> Stashed changes
