"""On-demand LibreChat Docker stack; no local LLM engine is deployed."""
from __future__ import annotations
import contextlib,fcntl,json,os,re,secrets,tempfile,time,urllib.request
from pathlib import Path
ROOT=Path('/var/lib/aim-os/apps/librechat')
AIM_ENV=Path('/etc/aim-mesh/aim.env')
IMAGE='registry.librechat.ai/librechat-ai/librechat:latest'
MONGO_IMAGE='mongo:8.0.20'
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

def config():
    return {'version':'1.3.17','cache':False,'endpoints':{'custom':[{'name':'AIM','apiKey':'${AIM_INTERFACE_KEY}',
        'baseURL':'http://host.docker.internal:${AIM_BROKER_PORT}/aim/v06/openai/v1','models':{'default':[],'fetch':True},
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

def status():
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

def configure():
    ROOT.mkdir(parents=True,exist_ok=True);ROOT.chmod(0o755)
    old={k:v.replace('$$','$') for k,v in read_env(ROOT/'.env').items()};aim=read_env(AIM_ENV);key=aim.get('AIM_INTERFACE_KEY','')
    if not key:raise ValueError('AIM client API key is missing; configure the coordinator first')
    port=aim.get('AIM_COORDINATOR_PORT','7800')
    if not port.isdigit() or not 1024<=int(port)<=65535:raise ValueError('Invalid AIM broker port')
    env={**old,'AIM_INTERFACE_KEY':key,'AIM_BROKER_PORT':port,'ALLOW_REGISTRATION':old.get('ALLOW_REGISTRATION','true'),
         'ALLOW_EMAIL_LOGIN':'true','ALLOW_SOCIAL_LOGIN':'false','SEARCH':'false'}
    for name,size in [('JWT_SECRET',32),('JWT_REFRESH_SECRET',32),('CREDS_KEY',32),('CREDS_IV',16)]:
        if name in old:
            valid=bool(re.fullmatch('[0-9a-fA-F]{'+str(size*2)+'}',old[name])) if name.startswith('CREDS_') else len(old[name])>=32
            if not valid:raise ValueError('Existing LibreChat '+name+' is invalid; restore the original secret before retrying')
        else:env[name]=secrets.token_hex(size)
    if any(any(c in str(v) for c in '\n\r\0') for v in env.values()):raise ValueError('Invalid LibreChat environment value')
    # Compose interpolates dollar signs in env files. API keys use AIM's existing URL-safe syntax.
    text=''.join(k+'='+str(v).replace('$','$$')+'\n' for k,v in sorted(env.items()))
    desired={'.env':(text,0o600),'librechat.yaml':(json.dumps(config(),indent=2)+'\n',0o644),'compose.json':(json.dumps(compose(),indent=2)+'\n',0o644)}
    changed=any(not (ROOT/name).is_file() or (ROOT/name).read_text()!=value for name,(value,_) in desired.items())
    for name,(value,mode) in desired.items():write(ROOT/name,value,mode)
    return changed

def wait_ready(seconds=120):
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
            if verb!='install' and not status().get('installed'):raise ValueError('Install LibreChat first')
            try:from . import runtime_policy_v62 as runtime
            except ImportError:import runtime_policy_v62 as runtime
            runtime.require_exclusive('docker',require_installed=True)
            receipt(True,False)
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
            if (ROOT/'compose.json').is_file():run(command('stop'))
            receipt(status().get('installed',False),False);return {'stopped':True,'data_preserved':True}
        else:
            if (ROOT/'compose.json').is_file():run(command('down','--remove-orphans'))
            receipt(False,False);return {'removed':True,'data_preserved':True}

def sync(run):
    with lifecycle_lock():
        current=status()
        if not current.get('installed'):return {'installed':False}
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
