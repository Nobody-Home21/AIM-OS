"""Isolated LibreChat native/Docker method and runtime coexistence tests."""
import contextlib,importlib.machinery,importlib.util,json,shutil,stat,subprocess,types
from pathlib import Path
import pytest
from fastapi import HTTPException
from aim_mesh import librechat_v63 as libre,runtime_policy_v62 as policy,central_services_v05 as central

ROOT=Path(__file__).resolve().parents[1]

@pytest.fixture
def runtime(tmp_path,monkeypatch):
    monkeypatch.setattr(policy,'LLAMA_ROOT',tmp_path/'opt/llama.cpp')
    monkeypatch.setattr(policy,'OLLAMA_ROOT',tmp_path/'opt/aim-os/runtimes/ollama')
    monkeypatch.setattr(policy,'BIN_DIRS',(tmp_path/'bin',))
    monkeypatch.setattr(policy.shutil,'which',lambda name:None)
    def put(name):
        path=policy.LLAMA_ROOT/'build/bin/llama' if name=='llama_cpp' else policy.OLLAMA_ROOT/'bin/ollama' if name=='ollama' else policy.BIN_DIRS[0]/'docker'
        path.parent.mkdir(parents=True,exist_ok=True);path.write_text('#!/bin/sh\nexit 0\n');path.chmod(0o755);return path
    return types.SimpleNamespace(root=tmp_path,put=put)

@pytest.fixture
def chat(tmp_path,monkeypatch):
    monkeypatch.setattr(libre,'ROOT',tmp_path/'librechat-docker')
    monkeypatch.setattr(libre,'NATIVE_ROOT',tmp_path/'librechat-native')
    monkeypatch.setattr(libre,'AIM_ENV',tmp_path/'aim.env')
    monkeypatch.setattr(libre,'SYSTEMD_DIR',tmp_path/'systemd')
    monkeypatch.setattr(libre,'KEYRING_DIR',tmp_path/'keyrings')
    monkeypatch.setattr(libre,'APT_SOURCES',tmp_path/'apt-sources')
    monkeypatch.setattr(libre,'OS_RELEASE',tmp_path/'os-release')
    libre.AIM_ENV.write_text('AIM_INTERFACE_KEY=fixture-only-api-key\nAIM_COORDINATOR_PORT=17800\n')
    libre.OS_RELEASE.write_text('ID=debian\nVERSION_CODENAME=bookworm\n')
    monkeypatch.setattr(libre,'wait_ready',lambda:None)
    return []

def test_docker_coexists_with_inference_runtimes_and_llama_ollama_conflict(runtime):
    runtime.put('docker');runtime.put('llama_cpp')
    assert policy.conflicts('docker')==[]
    assert policy.conflicts('llama_cpp')==[]
    policy.require_exclusive('llama_cpp',require_installed=True)
    policy.require_exclusive('docker',require_installed=True)
    runtime.put('ollama')
    assert policy.conflicts('llama_cpp')==['ollama']
    with pytest.raises(ValueError,match='Uninstall ollama'):
        policy.require_exclusive('llama_cpp')
    policy.require_exclusive('docker',require_installed=True)

def test_only_llama_and_ollama_block_each_other(runtime):
    runtime.put('llama_cpp')
    with pytest.raises(ValueError,match='Uninstall llama_cpp'):
        policy.require_exclusive('ollama')
    assert policy.conflicts('docker')==[]

def test_librechat_requirement_uses_single_runtime_policy():
    present={'llama_cpp':True,'ollama':False,'docker':False}
    assert policy.librechat_requirement('native',present)=={'method':'native','runtime':'llama_cpp','present':True,'installed':True,'conflict':None}
    assert policy.librechat_requirement('docker',present)['present'] is False
    assert policy.librechat_requirement('docker',present)['conflict'] is None
    both={'llama_cpp':True,'ollama':True,'docker':False}
    native=policy.librechat_requirement('native',both);docker=policy.librechat_requirement('docker',both)
    assert native['installed'] is False and native['conflict']=='ollama'
    assert docker['installed'] is False and docker['conflict']=='llama_cpp'
    with pytest.raises(ValueError,match='native or docker'):
        policy.librechat_requirement('bogus',both)

def test_docker_method_config_unchanged_and_status_lists_method(chat):
    assert libre.configure('docker')
    stack=json.loads((libre.method_root('docker')/'compose.json').read_text())
    assert set(stack['services'])=={'api','mongodb'}
    assert stack['services']['api']['image']==libre.IMAGE
    assert stack['services']['mongodb']['image']==libre.MONGO_IMAGE
    assert 'latest' not in stack['services']['api']['image'] and 'latest' not in stack['services']['mongodb']['image']
    assert (libre.method_root('docker')/'.env').stat().st_mode&0o777==0o600
    assert '/aim/v06/openai/v1' in json.dumps(libre.config('docker'))

def test_docker_image_is_pinned_to_release_index_digest_and_config_schema(chat):
    assert libre.IMAGE_RELEASE=='v0.9.0-rc1'
    assert libre.IMAGE_DIGEST=='sha256:acf517c14d7270226167a2164ea722994bc9c5b616a17a9f16ae115e6420d78a'
    assert libre.IMAGE==f'registry.librechat.ai/librechat-ai/librechat:{libre.IMAGE_RELEASE}@{libre.IMAGE_DIGEST}'
    assert libre.MONGO_IMAGE_RELEASE=='8.0.20'
    assert libre.MONGO_IMAGE_DIGEST=='sha256:098862b1339f031900ca66cf8fef799e616d6324fa41b9a263f2ec899552c1ef'
    assert libre.MONGO_IMAGE==f'mongo:{libre.MONGO_IMAGE_RELEASE}@{libre.MONGO_IMAGE_DIGEST}'
    assert libre.CONFIG_VERSION=='1.3.20' and libre.config()['version']==libre.CONFIG_VERSION

def test_custom_endpoint_config_has_nonempty_default_models_for_current_schema(chat):
    assert libre.config()['version']=='1.3.20'
    for method,port in [('docker',None),('native',17800)]:
        custom=libre.config(method,port)['endpoints']['custom'][0]
        assert custom['models']['fetch'] is True
        assert isinstance(custom['models']['default'],list) and custom['models']['default']

def test_readiness_wait_polls_until_health_returns_200(monkeypatch):
    attempts=[]
    class Response:
        status=200
        def __enter__(self):return self
        def __exit__(self,*a):return False
    class Opener:
        def open(self,*a,**kw):
            attempts.append(1)
            if len(attempts)==1:raise OSError('starting')
            return Response()
    monkeypatch.setattr(libre.urllib.request,'build_opener',lambda *a,**kw:Opener())
    clock=iter([0,1,2])
    monkeypatch.setattr(libre.time,'monotonic',lambda:next(clock))
    monkeypatch.setattr(libre.time,'sleep',lambda s:None)
    libre.wait_ready()
    assert len(attempts)==2

def test_readiness_default_budget_exceeds_120_seconds(monkeypatch):
    attempts=[]
    class Opener:
        def open(self,*a,**kw):
            attempts.append(1);raise OSError('starting')
    monkeypatch.setattr(libre.urllib.request,'build_opener',lambda *a,**kw:Opener())
    clock=iter([0,100,130,200,301])
    monkeypatch.setattr(libre.time,'monotonic',lambda:next(clock))
    monkeypatch.setattr(libre.time,'sleep',lambda s:None)
    with pytest.raises(RuntimeError,match='did not become healthy'):
        libre.wait_ready()
    assert len(attempts)==3

def test_docker_install_requires_ollama(chat,runtime,monkeypatch):
    runtime.put('docker')
    run=lambda args:chat.append(args)
    with pytest.raises(ValueError,match='requires Ollama'):
        libre.action('install',run,method='docker')
    assert libre.status()['installed'] is False
    runtime.put('ollama')
    result=libre.action('install',run,method='docker')
    assert result['healthy'] and result['method']=='docker'
    assert all(cmd[:2]==['docker','compose'] for cmd in chat)
    assert libre.status()['installed_methods']==['docker']

def test_docker_action_requires_docker_runtime(chat,runtime):
    runtime.put('ollama')
    run=lambda args:chat.append(args)
    with pytest.raises(ValueError,match='Install docker'):
        libre.action('install',run,method='docker')
    assert not any(cmd[:2]==['docker','compose'] for cmd in chat)
    assert libre.status()['installed'] is False

def test_native_action_requires_llama_cpp(chat,runtime):
    runtime.put('ollama')
    run=lambda args:chat.append(args)
    with pytest.raises(ValueError,match='requires llama.cpp'):
        libre.action('install',run,method='native')
    assert libre.status()['installed'] is False

@pytest.mark.parametrize('verb',['install','start','restart'])
@pytest.mark.parametrize('method,conflict',[('native','Uninstall ollama'),('docker','Uninstall llama_cpp')])
def test_librechat_actions_reject_runtime_conflict(chat,runtime,verb,method,conflict):
    runtime.put('llama_cpp');runtime.put('ollama')
    if verb!='install':libre.receipt(True,False,method=method)
    run=lambda args:chat.append(args)
    with pytest.raises(ValueError,match=conflict):
        libre.action(verb,run,method=method)
    assert not chat

def test_librechat_rejects_both_methods_when_runtimes_conflict(runtime,chat,central_status):
    runtime.put('llama_cpp');runtime.put('ollama');jobs=_Jobs()
    service=types.SimpleNamespace(jobs=jobs)
    for action in ('install','start','restart'):
        for method,conflict in [('native','Uninstall ollama'),('docker','Uninstall llama_cpp')]:
            with pytest.raises(HTTPException) as exc:central.CentralServices.interface_agent_action(service,'librechat',action,method)
            assert exc.value.status_code==409 and conflict in exc.value.detail
    assert not jobs.calls

def test_librechat_status_reports_runtime_conflict_and_disables_both_methods(runtime,chat,central_status):
    runtime.put('llama_cpp');runtime.put('ollama')
    row=next(x for x in central.interface_agent_status() if x['id']=='librechat')
    assert row['runtime_conflict'] is True and row['prerequisites_ready'] is False
    assert row['recommended_method']=='native' and row['requires_runtime']=='llama_cpp'
    assert row['method_requirements']['native']['installed'] is False
    assert row['method_requirements']['native']['conflict']=='ollama'
    assert row['method_requirements']['docker']['installed'] is False
    assert row['method_requirements']['docker']['conflict']=='llama_cpp'

class FakeSystem:
    def __init__(self):
        self.calls=[]
        self.available={'apt-get':'/usr/bin/apt-get','git':'/usr/bin/git','curl':'/usr/bin/curl'}
        self.fail=None
        self.head=''
        self.nodes={}
    def which(self,name):
        return self.available.get(name)
    def run(self,args):
        self.calls.append(list(args))
        if self.fail and self.fail(args):raise RuntimeError('injected failure')
        if args[:2]==['apt-get','install'] and 'nodejs' in args:
            self.available.update(node='/usr/bin/node',npm='/usr/bin/npm')
        if args[:2]==['apt-get','install'] and 'mongodb-org-server' in args:
            self.available['mongod']='/usr/bin/mongod'
        if args[:1]==['node'] and '-e' in args:
            return subprocess.CompletedProcess(args,0)
        if args[:1]==['git']:
            repo=Path(args[args.index('-C')+1]) if '-C' in args else Path(args[2]) if len(args)>2 and args[1]=='init' else None
            if 'init' in args:
                repo.mkdir(parents=True,exist_ok=True);(repo/'.git').mkdir(exist_ok=True);self.head=''
            elif 'checkout' in args:
                self.head=args[args.index('--detach')+1] if '--detach' in args else args[-1]
                (repo/'package.json').write_text('{}\n')
        return subprocess.CompletedProcess(args,0)

@pytest.fixture
def native(chat,monkeypatch):
    fake=FakeSystem()
    monkeypatch.setattr(libre.shutil,'which',fake.which)
    monkeypatch.setattr(libre,'_git_head',lambda src:fake.head)
    return fake

def test_native_install_auto_installs_prerequisites_and_never_uses_docker(chat,native,runtime,monkeypatch):
    monkeypatch.setattr(libre.shutil,'which',native.which)
    runtime.put('llama_cpp')
    result=libre.action('install',native.run,method='native')
    assert result['healthy'] and result['method']=='native'
    calls=native.calls
    assert not any(call and call[0]=='docker' for call in calls)
    def index(predicate):
        return next(i for i,call in enumerate(calls) if predicate(call))
    apt_updates=[i for i,c in enumerate(calls) if c[:2]==['apt-get','update']]
    base_install=index(lambda c:c[:2]==['apt-get','install'] and 'build-essential' in c and 'ca-certificates' in c)
    node_setup=index(lambda c:any('deb.nodesource.com/setup_24.x' in str(x) for x in c))
    node_install=index(lambda c:c[:3]==['apt-get','install','-y'] and 'nodejs' in c)
    mongo_key=index(lambda c:any('server-8.0.asc' in str(x) for x in c))
    mongo_install=index(lambda c:'mongodb-org-server' in c)
    init=index(lambda c:'init' in c and 'git' in c)
    fetch=index(lambda c:'fetch' in c and libre.NATIVE_COMMIT in c and libre.NATIVE_REPO in c)
    checkout=index(lambda c:'checkout' in c and '--detach' in c and libre.NATIVE_COMMIT in c)
    npm_ci=index(lambda c:'ci' in c and any('npm' in str(x) for x in c))
    npm_build=index(lambda c:'frontend' in c)
    assert apt_updates and apt_updates[0]<base_install<node_setup<node_install<mongo_key<mongo_install<init<fetch<checkout<npm_ci<npm_build
    assert any(node_setup<i<node_install for i in apt_updates)
    setup_path=Path(calls[node_setup][calls[node_setup].index('-o')+1])
    assert setup_path.name.startswith('aim-os-nodesource-setup-') and setup_path.name!='aim-os-nodesource-setup.sh'
    assert not setup_path.exists()
    assert len(libre.NATIVE_COMMIT)==40 and all(c in '0123456789abcdef' for c in libre.NATIVE_COMMIT)
    assert not any(call[:1]==['git'] and ('main' in call or '--branch' in call) for call in calls)
    root=libre.method_root('native')
    yaml_text=(root/'librechat.yaml').read_text()
    assert 'http://127.0.0.1:17800/aim/v06/openai/v1' in yaml_text
    assert '${AIM_INTERFACE_KEY}' in yaml_text
    env=libre.read_env(root/'.env')
    assert env['AIM_INTERFACE_KEY']=='fixture-only-api-key'
    assert env['MONGO_URI']=='mongodb://127.0.0.1:27017/LibreChat'
    assert env['SCHEDULES_SINGLE_PROCESS']=='true'
    assert (libre.SYSTEMD_DIR/'aim-os-librechat.service').is_file()
    mongo_unit=(libre.SYSTEMD_DIR/'aim-os-librechat-mongodb.service').read_text()
    assert '127.0.0.1' in mongo_unit and '--dbpath' in mongo_unit
    assert any('enable' in c and 'aim-os-librechat.service' in c for c in calls)
    assert any('restart' in c and 'aim-os-librechat.service' in c for c in calls)
    assert any('mongodb-org/8.0' in str(p.read_text()) for p in libre.APT_SOURCES.iterdir())
    assert libre.status()['installed_methods']==['native']
    assert libre.status()['running'] is True

def test_native_lifecycle_stop_start_uninstall_preserves_data(chat,native,runtime,monkeypatch):
    runtime.put('llama_cpp')
    monkeypatch.setattr(libre.shutil,'which',native.which)
    libre.action('install',native.run,method='native')
    root=libre.method_root('native');data=root/'mongodb/user.db';data.write_text('conversation data')
    before=(root/'.env').read_text()
    assert libre.action('stop',native.run,method='native')['data_preserved'] and not libre.status()['running']
    assert any('stop' in c for c in native.calls)
    assert libre.action('start',native.run,method='native')['running'] and libre.status()['running']
    assert libre.action('uninstall',native.run,method='native')['data_preserved']
    assert not libre.status()['installed']
    assert data.read_text()=='conversation data' and (root/'.env').read_text()==before
    assert not (libre.SYSTEMD_DIR/'aim-os-librechat.service').exists()

def test_native_failure_clears_running_receipt(chat,native,runtime,monkeypatch):
    runtime.put('llama_cpp')
    monkeypatch.setattr(libre.shutil,'which',native.which)
    native.fail=lambda args:any('npm' in str(x) for x in args) and 'ci' in args
    with pytest.raises(RuntimeError,match='injected failure'):
        libre.action('install',native.run,method='native')
    state=libre.status()
    assert state['installed'] and not state['running'] and state.get('health_error')

def test_sync_locks_both_method_roots(chat,monkeypatch):
    seen=[];original=libre.lifecycle_lock
    @contextlib.contextmanager
    def spy(method='docker'):
        seen.append(method)
        with original(method):yield
    monkeypatch.setattr(libre,'lifecycle_lock',spy)
    assert libre.sync(lambda *a:None)=={'installed':False}
    assert seen==['docker','native']

@pytest.fixture
def central_status(tmp_path,monkeypatch):
    monkeypatch.setattr(central,'INTERFACE_ROOT',tmp_path/'interfaces')
    monkeypatch.setattr(central,'APP_ROOT',tmp_path/'apps')
    monkeypatch.setattr(central,'AGENT_ROOT',tmp_path/'agents')
    monkeypatch.setattr(central.shutil,'which',lambda name:None)
    monkeypatch.setattr(central,'_service_active',lambda name:False)
    monkeypatch.setattr(central,'_http_ok',lambda *a,**k:False)
    monkeypatch.setattr(central,'consumer_sync_status',lambda:{})
    monkeypatch.setattr(central,'_agent_config_metadata',lambda p:(None,None))
    return central

class _Jobs:
    def __init__(self):self.calls=[];self.work=None
    def create(self,kind,payload):self.calls.append((kind,payload));return {'id':'job','kind':kind,'payload':payload}
    def background(self,job,work):self.work=work
    def update(self,*a,**k):pass

def load_helper():
    loader=importlib.machinery.SourceFileLoader('librechat_helper_v67',str(ROOT/'core/aim-os-v05/bin/aim-os-node-helper-v05'))
    spec=importlib.util.spec_from_loader(loader.name,loader);module=importlib.util.module_from_spec(spec);loader.exec_module(module);return module

def test_librechat_status_recommends_native_for_llama_and_requires_it(runtime,chat,central_status):
    row=next(x for x in central.interface_agent_status() if x['id']=='librechat')
    assert row['available_methods']==['native','docker'] and row['recommended_method']=='native'
    assert row['requires_runtime']=='llama_cpp' and row['prerequisites_ready'] is False and row['runtime_conflict'] is False
    runtime.put('llama_cpp')
    row=next(x for x in central.interface_agent_status() if x['id']=='librechat')
    assert row['recommended_method']=='native' and row['requires_runtime']=='llama_cpp' and row['prerequisites_ready'] is True
    assert row['runtime_conflict'] is False
    assert row['method_requirements']['native']['installed'] is True and row['method_requirements']['native']['conflict'] is None
    assert row['method_requirements']['native']['docker_required'] is False
    assert row['method_requirements']['docker']['installed'] is False
    assert row['method_requirements']['docker']['docker_auto_install'] is True

def test_librechat_status_recommends_docker_for_ollama(runtime,chat,central_status):
    runtime.put('ollama')
    row=next(x for x in central.interface_agent_status() if x['id']=='librechat')
    assert row['recommended_method']=='docker' and row['requires_runtime']=='ollama' and row['prerequisites_ready'] is True
    assert row['runtime_conflict'] is False and row['method_requirements']['native']['installed'] is False
    assert row['method_requirements']['docker']['installed'] is True
    assert row['method_requirements']['docker']['conflict'] is None
    assert row['method_requirements']['docker']['docker_installed'] is False
    assert row['method_requirements']['docker']['docker_auto_install'] is True

def test_librechat_rejects_method_without_matching_inference_runtime(runtime,chat,central_status):
    jobs=_Jobs();service=types.SimpleNamespace(jobs=jobs)
    with pytest.raises(HTTPException) as exc:central.CentralServices.interface_agent_action(service,'librechat','install','native')
    assert exc.value.status_code==409 and 'llama.cpp' in exc.value.detail
    with pytest.raises(HTTPException) as exc:central.CentralServices.interface_agent_action(service,'librechat','install','docker')
    assert exc.value.status_code==409 and 'Ollama' in exc.value.detail
    assert not jobs.calls
    runtime.put('llama_cpp')
    assert central.CentralServices.interface_agent_action(service,'librechat','install','native')['id']=='job'
    assert jobs.calls[-1][1]['method']=='native'

def test_librechat_default_method_follows_installed_runtime(runtime,chat,central_status):
    runtime.put('ollama')
    jobs=_Jobs();service=types.SimpleNamespace(jobs=jobs)
    result=central.CentralServices.interface_agent_action(service,'librechat','install')
    assert result['id']=='job' and jobs.calls[-1][1]['method']=='docker'

def test_librechat_default_method_without_runtime_requires_llama(runtime,chat,central_status):
    service=types.SimpleNamespace(jobs=_Jobs())
    with pytest.raises(HTTPException) as exc:
        central.CentralServices.interface_agent_action(service,'librechat','install')
    assert exc.value.status_code==409 and 'llama.cpp' in exc.value.detail

def test_librechat_helper_dispatch_passes_method_and_checks_native_prerequisite(runtime,chat,central_status,monkeypatch):
    runtime.put('llama_cpp');jobs=_Jobs();service=types.SimpleNamespace(jobs=jobs);seen=[]
    monkeypatch.setattr(central,'_run_stream',lambda store,job_id,args,**kw:(seen.append(args) or {'exit_code':0}))
    monkeypatch.setattr(central,'interface_agent_status',lambda:[{'id':'librechat','installed':True,'installed_methods':['native'],'method_status':{'native':{'installed':True,'running':True}},'healthy':True}])
    central.CentralServices.interface_agent_action(service,'librechat','install','native')
    result=jobs.work('job')
    assert seen==[[central.HELPER,'interface','install','librechat','native']]
    assert result['component']['id']=='librechat'

def test_helper_auto_installs_docker_runtime(monkeypatch):
    helper=load_helper();state={'docker':False};installed_calls=[]
    monkeypatch.setattr(helper,'command_exists',lambda n:state['docker'] if n=='docker' else True)
    monkeypatch.setattr(helper,'docker_available',lambda:state['docker'])
    monkeypatch.setattr(helper.runtime_policy,'installed',lambda:{'docker':state['docker'],'llama_cpp':True,'ollama':False})
    def install_docker():
        installed_calls.append('docker');state['docker']=True
    monkeypatch.setattr(helper,'install_docker_official',install_docker)
    helper._ensure_docker_runtime();assert installed_calls==['docker'] and state['docker']
    helper._ensure_docker_runtime();assert installed_calls==['docker']

def test_librechat_helper_dispatch_checks_method_and_runtime_conflict(monkeypatch,capsys):
    helper=load_helper();recorded=[];events=[]
    from aim_mesh import librechat_v63 as libre_module
    monkeypatch.setattr(helper,'require_role',lambda *a:None)
    monkeypatch.setattr(helper,'run',lambda *a,**k:None)
    monkeypatch.setattr(libre_module,'action',lambda action,run,method='docker':(recorded.append((action,method)) or {'ok':True}))
    monkeypatch.setattr(helper,'_ensure_docker_runtime',lambda:events.append('docker'))
    monkeypatch.setattr(helper.runtime_policy,'installed',lambda:{'llama_cpp':True,'ollama':False,'docker':False})
    helper._librechat_interface_action('install','native');assert recorded[-1]==('install','native') and events==[]
    monkeypatch.setattr(helper.runtime_policy,'installed',lambda:{'llama_cpp':False,'ollama':True,'docker':False})
    helper._librechat_interface_action('install','docker');assert recorded[-1]==('install','docker') and events==['docker']
    with pytest.raises(SystemExit):helper._librechat_interface_action('install','bogus')
    capsys.readouterr()
    monkeypatch.setattr(helper.runtime_policy,'installed',lambda:{'llama_cpp':True,'ollama':True,'docker':False})
    for verb in ('install','start','restart'):
        for action_method,conflict in [('native','Uninstall ollama'),('docker','Uninstall llama_cpp')]:
            with pytest.raises(SystemExit):helper._librechat_interface_action(verb,action_method)
            assert conflict in capsys.readouterr().err
    assert events==['docker']
    monkeypatch.setattr(helper.runtime_policy,'installed',lambda:{'llama_cpp':False,'ollama':True,'docker':False})
    with pytest.raises(SystemExit):helper._librechat_interface_action('install','native')
    assert 'requires llama.cpp' in capsys.readouterr().err

def test_app_install_rejects_native_open_webui_before_docker_install(tmp_path,monkeypatch):
    helper=load_helper()
    native=tmp_path/'interfaces/open-webui/venv/bin/open-webui'
    native.parent.mkdir(parents=True);native.write_text('#!/bin/sh\n')
    monkeypatch.setattr(helper,'INTERFACE_ROOT',tmp_path/'interfaces')
    monkeypatch.setattr(helper,'APP_ROOT',tmp_path/'apps')
    monkeypatch.setattr(helper,'require_role',lambda *a:None)
    events=[];monkeypatch.setattr(helper,'_ensure_docker_runtime',lambda:events.append('docker'))
    manifest={'id':'open-webui','image':'ghcr.io/open-webui/open-webui:main','env':{},'volumes':[]}
    with pytest.raises(SystemExit):helper.app_install(manifest)
    assert events==[]

def test_scheduler_single_process_setting_is_set_for_both_methods_and_repairs_old_value(chat):
    assert libre.configure('native')
    env_path=libre.method_root('native')/'.env'
    assert libre.read_env(env_path)['SCHEDULES_SINGLE_PROCESS']=='true'
    assert stat.S_IMODE(env_path.stat().st_mode)==0o600
    env_path.write_text(env_path.read_text().replace('SCHEDULES_SINGLE_PROCESS=true','SCHEDULES_SINGLE_PROCESS=false'))
    assert libre.configure('native')
    assert libre.read_env(env_path)['SCHEDULES_SINGLE_PROCESS']=='true'
    libre.configure('docker')
    assert 'SCHEDULES_SINGLE_PROCESS' not in json.loads((libre.method_root('docker')/'compose.json').read_text())['services']['api'].get('environment',{})
    assert libre.read_env(libre.method_root('docker')/'.env')['SCHEDULES_SINGLE_PROCESS']=='true'

def test_write_native_units_creates_then_reuses_unchanged_units(chat):
    mongo_unit=libre.SYSTEMD_DIR/'aim-os-librechat-mongodb.service'
    app_unit=libre.SYSTEMD_DIR/'aim-os-librechat.service'
    assert libre._write_native_units()==['aim-os-librechat-mongodb.service','aim-os-librechat.service']
    assert mongo_unit.is_file() and app_unit.is_file()
    assert libre._write_native_units()==[]
    mongo_unit.write_text(mongo_unit.read_text()+'# stale\n')
    assert libre._write_native_units()==['aim-os-librechat-mongodb.service']
    assert '# stale' not in mongo_unit.read_text() and libre._write_native_units()==[]

def test_docker_sync_recreates_mongodb_when_pinned_image_changes(chat,monkeypatch):
    assert libre.configure('docker')
    root=libre.method_root('docker');libre.receipt(True,True,method='docker')
    calls=[];monkeypatch.setattr(libre,'wait_ready',lambda:None)
    assert libre.sync(lambda args:calls.append(args))=={'installed':True,'updated':False}
    assert calls==[]
    stack=json.loads((root/'compose.json').read_text())
    stack['services']['mongodb']['image']='mongo:8.0.20@sha256:'+'0'*64
    (root/'compose.json').write_text(json.dumps(stack,indent=2)+'\n')
    assert libre.sync(lambda args:calls.append(args))=={'installed':True,'updated':True}
    assert calls==[libre.command('up','-d','--force-recreate','api','mongodb')]
    assert json.loads((root/'compose.json').read_text())['services']['mongodb']['image']==libre.MONGO_IMAGE
    assert libre.status()['running'] is True

def test_native_sync_repairs_unit_only_drift_without_config_change(chat,monkeypatch):
    assert libre.configure('native')
    root=libre.method_root('native');libre.receipt(True,True,method='native')
    assert libre._write_native_units()==['aim-os-librechat-mongodb.service','aim-os-librechat.service']
    mongo_unit=libre.SYSTEMD_DIR/'aim-os-librechat-mongodb.service'
    app_unit=libre.SYSTEMD_DIR/'aim-os-librechat.service'
    calls=[];monkeypatch.setattr(libre,'wait_ready',lambda:None)
    mongo_unit.write_text(mongo_unit.read_text()+'# stale\n')
    assert libre.sync(lambda args:calls.append(args))=={'installed':True,'updated':True}
    assert '# stale' not in mongo_unit.read_text()
    assert calls==[['systemctl','daemon-reload'],['systemctl','restart','aim-os-librechat-mongodb.service'],['systemctl','restart','aim-os-librechat.service']]
    calls.clear();app_unit.unlink()
    assert libre.sync(lambda args:calls.append(args))=={'installed':True,'updated':True}
    assert app_unit.is_file()
    assert calls==[['systemctl','daemon-reload'],['systemctl','restart','aim-os-librechat.service']]
    assert libre.read_env(root/'.env')['AIM_BROKER_PORT']=='17800' and libre.status()['running'] is True
    calls.clear()
    env_mtime=(root/'.env').stat().st_mtime_ns;config_mtime=(root/'librechat.yaml').stat().st_mtime_ns
    assert libre.sync(lambda args:calls.append(args))=={'installed':True,'updated':False}
    assert calls==[]
    assert (root/'.env').stat().st_mtime_ns==env_mtime
    assert (root/'librechat.yaml').stat().st_mtime_ns==config_mtime

def test_native_sync_reloads_systemd_and_restarts_only_changed_units(chat,monkeypatch):
    assert libre.configure('native')
    root=libre.method_root('native')
    libre.receipt(True,True,method='native')
    env_path=root/'.env';calls=[]
    monkeypatch.setattr(libre,'wait_ready',lambda:None)
    def bump_port(new_port):
        env_path.write_text(env_path.read_text().replace('AIM_BROKER_PORT=17800',f'AIM_BROKER_PORT={new_port}'))
    bump_port(17801)
    assert libre.sync(lambda args:calls.append(args))=={'installed':True,'updated':True}
    assert calls==[['systemctl','daemon-reload'],['systemctl','restart','aim-os-librechat-mongodb.service'],['systemctl','restart','aim-os-librechat.service']]
    assert libre.read_env(env_path)['AIM_BROKER_PORT']=='17800' and libre.status()['running'] is True
    calls.clear();bump_port(17802)
    assert libre.sync(lambda args:calls.append(args))=={'installed':True,'updated':True}
    assert calls==[['systemctl','restart','aim-os-librechat.service']]
    calls.clear();mongo_unit=libre.SYSTEMD_DIR/'aim-os-librechat-mongodb.service'
    mongo_unit.write_text(mongo_unit.read_text()+'# changed\n');bump_port(17803)
    assert libre.sync(lambda args:calls.append(args))=={'installed':True,'updated':True}
    assert calls==[['systemctl','daemon-reload'],['systemctl','restart','aim-os-librechat-mongodb.service'],['systemctl','restart','aim-os-librechat.service']]
    assert '# changed' not in mongo_unit.read_text()

def test_native_install_reuses_checkout_at_pinned_commit(chat,native,runtime,monkeypatch):
    runtime.put('llama_cpp')
    monkeypatch.setattr(libre.shutil,'which',native.which)
    libre.action('install',native.run,method='native')
    native.calls.clear()
    libre.action('install',native.run,method='native')
    assert not any('fetch' in c or 'checkout' in c for c in native.calls)
    assert any('ci' in c for c in native.calls) and any('frontend' in c for c in native.calls)

def test_native_install_updates_existing_checkout_to_pinned_commit(chat,native,runtime,monkeypatch):
    runtime.put('llama_cpp')
    monkeypatch.setattr(libre.shutil,'which',native.which)
    src=libre.method_root('native')/'src';(src/'.git').mkdir(parents=True);(src/'package.json').write_text('{}\n')
    native.head='a'*40
    libre.action('install',native.run,method='native')
    assert native.head==libre.NATIVE_COMMIT
    assert any('fetch' in c and libre.NATIVE_COMMIT in c for c in native.calls)
    assert any('checkout' in c and libre.NATIVE_COMMIT in c for c in native.calls)

def test_git_head_probe_reads_real_repo_and_tolerates_empty_or_missing(tmp_path):
    if not shutil.which('git'):pytest.skip('git is required')
    repo=tmp_path/'repo'
    subprocess.run(['git','init','-q',str(repo)],check=True)
    assert libre._git_head(repo)==''
    subprocess.run(['git','-C',str(repo),'-c','user.email=fixture@example.invalid','-c','user.name=Fixture',
                    'commit','-q','--allow-empty','-m','pin'],check=True)
    expected=subprocess.run(['git','-C',str(repo),'rev-parse','HEAD'],capture_output=True,text=True,check=True).stdout.strip()
    assert libre._git_head(repo)==expected and len(expected)==40
    assert libre._git_head(tmp_path/'missing')==''

def test_native_install_rejects_non_git_existing_source(chat,native,runtime,monkeypatch):
    runtime.put('llama_cpp')
    monkeypatch.setattr(libre.shutil,'which',native.which)
    src=libre.method_root('native')/'src';src.mkdir(parents=True);(src/'package.json').write_text('{}\n')
    with pytest.raises(RuntimeError,match='not a git checkout'):
        libre.action('install',native.run,method='native')
    assert not any('docker' in c[0:1] for c in native.calls)

def _prereq_tools(monkeypatch,**extra):
    tools={name:'/usr/bin/'+name for name in ('apt-get','git','curl','gcc','g++','make','python3')}
    tools.update(extra)
    monkeypatch.setattr(libre.shutil,'which',lambda name:tools.get(name))
    return tools

def test_node_setup_temp_file_is_private_and_removed_on_bash_failure(chat,monkeypatch):
    _prereq_tools(monkeypatch)
    calls=[];seen=[]
    def run(args):
        calls.append(args)
        if args[:1]==['curl'] and any('nodesource' in str(a) for a in args):
            path=Path(args[args.index('-o')+1]);seen.append((path,stat.S_IMODE(path.stat().st_mode)));path.write_text('#!/bin/sh\nexit 1\n');return subprocess.CompletedProcess(args,0)
        if args[:1]==['bash']:raise RuntimeError('setup script failed')
        return subprocess.CompletedProcess(args,0)
    with pytest.raises(RuntimeError,match='setup script failed'):
        libre.ensure_native_prerequisites(run)
    assert len(seen)==1 and seen[0][1]==0o600 and not seen[0][0].exists()
    assert not any(c[:1]==['apt-get'] for c in calls)

def test_node_setup_temp_file_is_removed_on_curl_failure(chat,monkeypatch):
    _prereq_tools(monkeypatch)
    seen=[]
    def run(args):
        if args[:1]==['curl'] and any('nodesource' in str(a) for a in args):
            path=Path(args[args.index('-o')+1]);seen.append((path,stat.S_IMODE(path.stat().st_mode)));raise RuntimeError('download failed')
        return subprocess.CompletedProcess(args,0)
    with pytest.raises(RuntimeError,match='download failed'):
        libre.ensure_native_prerequisites(run)
    assert len(seen)==1 and seen[0][1]==0o600 and not seen[0][0].exists()

def test_node_install_failure_after_bootstrap_is_reported(chat,monkeypatch):
    _prereq_tools(monkeypatch,node='/usr/bin/node')
    calls=[]
    def run(args):
        calls.append(args)
        if args[:1]==['node'] and '-e' in args:return subprocess.CompletedProcess(args,1)
        return subprocess.CompletedProcess(args,0)
    with pytest.raises(RuntimeError,match=r'Node.js 24\+ and npm installation failed'):
        libre.ensure_native_prerequisites(run)
    assert any(c[:2]==['apt-get','update'] for c in calls)
    assert any(c[:3]==['apt-get','install','-y'] and 'nodejs' in c for c in calls)

def test_node_ready_requires_both_version_and_npm(monkeypatch):
    monkeypatch.setattr(libre.shutil,'which',lambda name:'/usr/bin/node' if name=='node' else None)
    assert not libre._node_ready(lambda args:subprocess.CompletedProcess(args,0))
    monkeypatch.setattr(libre.shutil,'which',lambda name:'/usr/bin/'+name)
    assert libre._node_ready(lambda args:subprocess.CompletedProcess(args,0))
    assert not libre._node_ready(lambda args:subprocess.CompletedProcess(args,1))

def test_node_version_probe_honors_nonzero_exit(monkeypatch):
    monkeypatch.setattr(libre.shutil,'which',lambda name:'/usr/bin/node')
    assert not libre._node_version_ok(lambda args:subprocess.CompletedProcess(args,1))
    assert libre._node_version_ok(lambda args:subprocess.CompletedProcess(args,0))

def test_node_policy_requires_node_24_lts(monkeypatch):
    seen=[]
    monkeypatch.setattr(libre.shutil,'which',lambda name:'/usr/bin/node')
    assert libre.NODE_MIN_MAJOR==24 and libre.NODE_SETUP_SERIES=='24.x'
    assert libre._node_version_ok(lambda args:(seen.append(args) or subprocess.CompletedProcess(args,0)))
    assert '>= 24' in seen[0][2]

def test_broker_openai_model_list_for_librechat_fetch(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from aim_mesh import audio_bridge_v21 as audio,cluster_fabric_v06 as cluster
    async def models():
        return [{'name':'qwen','runtime':'llama_cpp'},{'name':'qwen','runtime':'ollama'},
                {'name':'llama-small','runtime':'llama_cpp'},{'name':'embed','runtime':'ollama'},
                {'name':'docker-only','runtime':'docker'},{'runtime':'llama_cpp'}]
    monkeypatch.setattr(cluster,'all_models',models)
    monkeypatch.setattr(cluster,'_env_value',lambda key:'fixture-interface-key')
    monkeypatch.setattr(cluster,'ClusterState',lambda:types.SimpleNamespace(bind_mesh_membership=lambda membership:None))
    monkeypatch.setattr(cluster,'FabricExecutor',lambda app,state:types.SimpleNamespace(state=state))
    monkeypatch.setattr(cluster,'DiscoveryService',lambda state:types.SimpleNamespace())
    monkeypatch.setattr(audio,'install_coordinator_audio',lambda app:None)
    app=FastAPI();cluster.install_cluster_fabric_v06(app)
    client=TestClient(app)
    assert client.get('/aim/v06/openai/v1/models').status_code==403
    assert client.get('/aim/v06/openai/v1/models',headers={'Authorization':'Bearer wrong-key'}).status_code==403
    response=client.get('/aim/v06/openai/v1/models',headers={'Authorization':'Bearer fixture-interface-key'})
    assert response.status_code==200
    assert response.json()=={'object':'list','data':[
        {'id':'llama_cpp/qwen','object':'model','owned_by':'aim-os','aim_runtime':'llama_cpp','aim_source_name':'qwen'},
        {'id':'ollama/qwen','object':'model','owned_by':'aim-os','aim_runtime':'ollama','aim_source_name':'qwen'},
        {'id':'llama-small','object':'model','owned_by':'aim-os','aim_runtime':'llama_cpp','aim_source_name':'llama-small'},
        {'id':'embed','object':'model','owned_by':'aim-os','aim_runtime':'ollama','aim_source_name':'embed'}]}
    yaml=libre.config('native',17800)['endpoints']['custom'][0]
    assert yaml['baseURL']=='http://127.0.0.1:17800/aim/v06/openai/v1' and yaml['models']['fetch'] is True

def test_mongo_repo_candidates_include_supported_fallback_for_newer_debian(chat):
    libre.OS_RELEASE.write_text('ID=debian\nVERSION_CODENAME=trixie\n')
    candidates=libre._mongo_repo_candidates()
    assert candidates[0]==('https://repo.mongodb.org/apt/debian','trixie')
    assert ('https://repo.mongodb.org/apt/debian','bookworm') in candidates

def test_helper_llama_model_store_permissions_are_normalized(monkeypatch,tmp_path):
    helper=load_helper();state=tmp_path/'aim-os';models=state/'models';root=models/'llama.cpp';cache=root/'cache';cache.mkdir(parents=True)
    for path in (state,models,root,cache):path.chmod(0o700)
    monkeypatch.setattr(helper,'MODEL_ROOT',models);monkeypatch.setattr(helper,'LLAMA_MODEL_ROOT',root)
    calls=[];monkeypatch.setattr(helper,'run',lambda args,**kw:calls.append(args))
    helper._ensure_llama_model_store_access()
    assert stat.S_IMODE(state.stat().st_mode)==0o755
    assert stat.S_IMODE(models.stat().st_mode)==0o755
    assert stat.S_IMODE(root.stat().st_mode)==0o755
    assert stat.S_IMODE(cache.stat().st_mode)==0o750
    assert calls and calls[0][:3]==['chown','-R','aimmesh:aimmesh']
