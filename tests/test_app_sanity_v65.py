"""Application lifecycle failure injection. Never installs host packages or runs Docker."""
import importlib.machinery,importlib.util,json,subprocess,types
from pathlib import Path
import pytest
from fastapi import HTTPException
from aim_mesh import librechat_v63 as libre,central_services_v05 as central,runtime_policy_v62 as runtime
ROOT=Path(__file__).resolve().parents[1]

def load_helper():
    loader=importlib.machinery.SourceFileLoader('app_sanity_helper',str(ROOT/'core/aim-os-v05/bin/aim-os-node-helper-v05'))
    spec=importlib.util.spec_from_loader(loader.name,loader);module=importlib.util.module_from_spec(spec);loader.exec_module(module);return module

@pytest.fixture
def chat(tmp_path,monkeypatch):
    monkeypatch.setattr(libre,'ROOT',tmp_path/'libre');monkeypatch.setattr(libre,'AIM_ENV',tmp_path/'aim.env')
    libre.AIM_ENV.write_text('AIM_INTERFACE_KEY=fixture-1234567890\n')
    monkeypatch.setattr(runtime,'require_exclusive',lambda *a,**kw:None)
    monkeypatch.setattr(libre,'wait_ready',lambda:None)

@pytest.mark.parametrize('verb,failed_command',[('start','up'),('restart','restart'),('install','config')])
def test_libre_command_failure_clears_stale_running_receipt(chat,verb,failed_command):
    libre.action('install',lambda a:None)
    def run(args):
        if failed_command in args:raise RuntimeError('fixture command failed')
    with pytest.raises(RuntimeError):libre.action(verb,run)
    assert libre.status()['running'] is False
    assert libre.status().get('health_error')

def test_libre_configuration_changes_trigger_recreation(chat):
    libre.configure();(libre.ROOT/'librechat.yaml').write_text('{}')
    assert libre.configure()

@pytest.mark.parametrize('field',['CREDS_KEY','CREDS_IV','JWT_SECRET','JWT_REFRESH_SECRET'])
def test_libre_never_silently_accepts_damaged_existing_secrets(chat,field):
    libre.configure();path=libre.ROOT/'.env';before=path.read_text()
    path.write_text('\n'.join(field+'=' if line.startswith(field+'=') else line for line in before.splitlines())+'\n')
    damaged=path.read_bytes()
    with pytest.raises(ValueError,match=field):libre.configure()
    assert path.read_bytes()==damaged

def test_libre_enables_agents_as_well_as_custom_models():
    assert set(libre.compose()['services']['api']['environment']['ENDPOINTS'].split(','))=={'custom','agents'}

@pytest.mark.parametrize('code',[404,401,500,503])
def test_http_health_never_accepts_error_response(monkeypatch,code):
    seen=[]
    monkeypatch.setattr(central.httpx,'get',lambda *a,**k:(seen.append(k) or types.SimpleNamespace(status_code=code)))
    assert not central._http_ok('http://127.0.0.1:3080/health')
    assert seen[0]['trust_env'] is False

class Jobs:
    def __init__(self):self.calls=[]
    def create(self,*a):self.calls.append(a);return {'id':'job'}
    def background(self,*a):pass

@pytest.mark.parametrize('action',['install','start','restart'])
def test_docker_openwebui_requires_docker_before_queuing(monkeypatch,action):
    monkeypatch.setattr(central,'interface_agent_status',lambda:[])
    def deny(*a,**kw):raise ValueError('Install Docker explicitly')
    monkeypatch.setattr(runtime,'require_exclusive',deny)
    jobs=Jobs();service=types.SimpleNamespace(jobs=jobs)
    with pytest.raises(HTTPException) as exc:central.CentralServices.interface_agent_action(service,'open-webui',action,'docker')
    assert exc.value.status_code==409 and not jobs.calls

def test_librechat_is_listed_in_static_catalog():
    catalog=json.loads((ROOT/'core/aim-os-v05/catalog/catalog.json').read_text())
    assert any(row['id']=='librechat' for row in catalog['interfaces_agents'])

@pytest.mark.parametrize('app_id',['librechat','librechat-mongodb'])
def test_generic_apps_cannot_remove_compose_members(monkeypatch,app_id):
    helper=load_helper();monkeypatch.setattr(helper,'require_role',lambda *a:None)
    monkeypatch.setattr(helper,'command_exists',lambda a:True)
    calls=[];monkeypatch.setattr(helper,'run',lambda args,**kw:calls.append(args))
    with pytest.raises((ValueError,SystemExit)):helper.app_remove(app_id)
    assert calls==[]

@pytest.fixture
def docker_app(tmp_path,monkeypatch):
    import copy
    helper=load_helper();calls=[];containers={'aimapp-fixture':{'State':{'Running':True},'Image':'old-image'}}
    monkeypatch.setattr(helper,'APP_ROOT',tmp_path/'apps');monkeypatch.setattr(helper,'INTERFACE_ROOT',tmp_path/'interfaces')
    monkeypatch.setattr(helper,'require_role',lambda *a:None)
    monkeypatch.setattr(helper,'docker_available',lambda:True)
    monkeypatch.setattr(runtime,'require_exclusive',lambda *a,**k:None)
    monkeypatch.setattr(helper,'_docker_inspect',lambda n:copy.deepcopy(containers.get(n)))
    monkeypatch.setattr(helper,'command_exists',lambda n:True)
    env=tmp_path/'private.env'
    def private(values):env.write_text('SECRET=fixture\n');return env
    monkeypatch.setattr(helper,'_private_docker_env_file',private)
    failure={'verb':None}
    def run(args,check=True,**kw):
        calls.append(args)
        verb=args[1]
        if verb==failure['verb']:
            failure['verb']=None;raise subprocess.CalledProcessError(1,args)
        if verb=='create':containers[args[args.index('--name')+1]]={'State':{'Running':False},'Image':args[-1]}
        elif verb=='rename':containers[args[3]]=containers.pop(args[2])
        elif verb=='stop':containers[args[2]]['State']['Running']=False
        elif verb=='start':containers[args[2]]['State']['Running']=True
        elif verb=='rm':containers.pop(args[-1],None)
        return subprocess.CompletedProcess(args,0)
    monkeypatch.setattr(helper,'run',run)
    path=helper.APP_ROOT/'fixture';path.mkdir(parents=True)
    (path/'manifest.installed.json').write_text('{"image":"old-image"}')
    (path/'data').mkdir();(path/'data'/'preserve').write_text('user data')
    manifest={'id':'fixture','image':'new-image','env':{'SECRET':'fixture'},'volumes':[{'name':'data','target':'/data'}]}
    return types.SimpleNamespace(helper=helper,calls=calls,containers=containers,manifest=manifest,path=path,failure=failure,env=env)

@pytest.mark.parametrize('verb',['pull','create','stop','rename','start'])
def test_docker_failed_update_restores_previous_container(docker_app,verb):
    d=docker_app;d.failure['verb']=verb
    with pytest.raises(subprocess.CalledProcessError):d.helper.app_install(d.manifest)
    assert list(d.containers)==['aimapp-fixture']
    assert d.containers['aimapp-fixture']=={'State':{'Running':True},'Image':'old-image'}
    assert json.loads((d.path/'manifest.installed.json').read_text())['image']=='old-image'
    assert (d.path/'data/preserve').read_text()=='user data'
    assert not d.env.exists()

def test_docker_success_commits_after_health_and_preserves_data(docker_app):
    d=docker_app;d.helper.app_install(d.manifest)
    assert list(d.containers)==['aimapp-fixture']
    assert d.containers['aimapp-fixture']['Image']=='new-image'
    assert json.loads((d.path/'manifest.installed.json').read_text())['image']=='new-image'
    assert (d.path/'data/preserve').read_text()=='user data' and not d.env.exists()
    verbs=[a[1] for a in d.calls];assert verbs.index('pull')<verbs.index('create')<verbs.index('stop')

def test_docker_health_failure_rolls_back(docker_app,monkeypatch):
    d=docker_app
    monkeypatch.setattr(d.helper,'_wait_app_ready',lambda *a:(_ for _ in ()).throw(RuntimeError('unhealthy')))
    with pytest.raises(RuntimeError,match='unhealthy'):d.helper.app_install(d.manifest)
    assert d.containers['aimapp-fixture']['Image']=='old-image'
    assert d.containers['aimapp-fixture']['State']['Running']

def test_docker_manifest_write_failure_rolls_back(docker_app,monkeypatch):
    d=docker_app;original=d.helper._atomic_text;failed=[]
    def atomic(path,text,**kw):
        if not failed:failed.append(True);raise OSError('disk full')
        return original(path,text,**kw)
    monkeypatch.setattr(d.helper,'_atomic_text',atomic)
    with pytest.raises(OSError,match='disk full'):d.helper.app_install(d.manifest)
    assert d.containers['aimapp-fixture']['Image']=='old-image'
    assert json.loads((d.path/'manifest.installed.json').read_text())['image']=='old-image'

def test_docker_remove_checks_failure_and_retains_user_data(docker_app):
    d=docker_app;d.failure['verb']='rm'
    with pytest.raises(subprocess.CalledProcessError):d.helper.app_remove('fixture')
    assert (d.path/'manifest.installed.json').exists()
    d.helper.app_remove('fixture')
    assert not (d.path/'manifest.installed.json').exists()
    assert (d.path/'data/preserve').exists() and not d.containers

@pytest.mark.parametrize('failure',['health','unit'])
def test_native_webui_activation_restores_code_env_and_unit(tmp_path,monkeypatch,failure):
    helper=load_helper();root=tmp_path/'webui';old=root/'venv';old.mkdir(parents=True)
    (old/'proof').write_text('old code');candidate=root/'releases/new/venv';candidate.mkdir(parents=True)
    env=tmp_path/'webui.env';env.write_text('WEBUI_SECRET_KEY=preserved\n')
    unit=tmp_path/'webui.service';unit.write_text('old unit\n')
    monkeypatch.setattr(helper,'_service_active',lambda name:True)
    monkeypatch.setattr(helper.subprocess,'run',lambda *a,**k:types.SimpleNamespace(returncode=0))
    calls=[];monkeypatch.setattr(helper,'run',lambda args,**k:calls.append(args))
    monkeypatch.setattr(helper,'wait_http',lambda *a:False)
    if failure=='unit':
        original=helper._atomic_text
        def atomic(path,text,**kw):
            if path==unit and text=='new unit':raise OSError('write denied')
            return original(path,text,**kw)
        monkeypatch.setattr(helper,'_atomic_text',atomic)
    with pytest.raises((RuntimeError,OSError)):
        helper._activate_openwebui_native(root,candidate,env,{'WEBUI_SECRET_KEY':'preserved'},unit,'new unit')
    assert not old.is_symlink() and (old/'proof').read_text()=='old code'
    assert env.read_text()=='WEBUI_SECRET_KEY=preserved\n' and unit.read_text()=='old unit\n'
    assert ['systemctl','start','aim-os-open-webui.service'] in calls

def test_native_dependency_failure_leaves_previous_environment_untouched(tmp_path,monkeypatch):
    helper=load_helper();monkeypatch.setattr(helper,'INTERFACE_ROOT',tmp_path)
    monkeypatch.setattr(helper,'require_role',lambda *a:None)
    old=tmp_path/'open-webui/venv';old.mkdir(parents=True);(old/'proof').write_text('old')
    def stage(candidate):
        candidate.mkdir(parents=True);raise RuntimeError('dependency unavailable')
    monkeypatch.setattr(helper,'_install_open_webui_native_staged',stage)
    with pytest.raises(RuntimeError):helper.install_open_webui_native()
    assert (old/'proof').read_text()=='old' and not list((tmp_path/'open-webui/releases').iterdir())

@pytest.mark.parametrize('name',['openclaw','hermes'])
@pytest.mark.parametrize('broken',[False,True])
def test_managed_agent_install_validates_cli_and_removal_preserves_state(tmp_path,monkeypatch,name,broken):
    helper=load_helper();calls=[]
    monkeypatch.setattr(helper,'AGENT_ROOT',tmp_path/'private-state')
    monkeypatch.setattr(helper,'AGENT_CODE_ROOT',tmp_path/'opt/agent apps')
    monkeypatch.setattr(helper,'AGENT_BIN_ROOT',tmp_path/'bin')
    monkeypatch.setattr(helper,'AIM_PYTHON_ROOT',tmp_path/'python')
    monkeypatch.setattr(helper,'require_role',lambda *a:None)
    def user():helper.AGENT_ROOT.mkdir(exist_ok=True)
    monkeypatch.setattr(helper,'ensure_agent_user',user)
    monkeypatch.setattr(helper,'pkg_install',lambda a:None)
    monkeypatch.setattr(helper,'_service_active',lambda name:False)
    monkeypatch.setattr(helper.shutil,'which',lambda n:str(helper.AGENT_BIN_ROOT/n) if (helper.AGENT_BIN_ROOT/n).is_file() else None)
    def mapped(*parts):
        value=Path(*parts)
        return tmp_path/value.relative_to('/') if value.is_absolute() and value.is_relative_to('/etc') else value
    monkeypatch.setattr(helper,'Path',mapped)
    def run(args,**kwargs):
        calls.append(args)
        if args[0]=='bash':
            assert kwargs['env']['HOME']==str(helper.AGENT_ROOT)
            if name=='openclaw':binary=Path(args[args.index('--prefix')+1])/'bin/openclaw'
            else:
                assert '--hermes-home' in args
                binary=Path(args[args.index('--dir')+1])/'.hermes/bin/hermes'
            binary.parent.mkdir(parents=True);binary.write_text('#!/bin/sh\necho fixture-agent\n');binary.chmod(0o755)
        if broken and args[0]=='runuser':raise RuntimeError('CLI dependencies missing')
        return subprocess.CompletedProcess(args,0)
    monkeypatch.setattr(helper,'run',run)
    user();(helper.AGENT_ROOT/'preserved').write_text('credentials and conversations')
    if broken:
        with pytest.raises(RuntimeError,match='dependencies'):helper.install_agent(name)
        assert not (helper.AGENT_BIN_ROOT/name).exists()
        assert not list((helper.AGENT_CODE_ROOT/name).glob('code-*'))
    else:
        helper.install_agent(name)
        wrapper=helper.AGENT_BIN_ROOT/name
        assert '# AIM_OS_MANAGED_AGENT_V65' in wrapper.read_text()
        assert subprocess.check_output(['sh',str(wrapper)],text=True).strip()=='fixture-agent'
        helper.uninstall_agent(name)
        assert not wrapper.exists() and not (helper.AGENT_CODE_ROOT/name).exists()
        assert not any('uninstall' in a and '--yes' in a for a in calls)
    assert (helper.AGENT_ROOT/'preserved').read_text()=='credentials and conversations'

@pytest.mark.parametrize('action,component',[('install',{'installed':False}),('start',{'installed':True,'running':False}),('stop',{'installed':True,'running':True}),('uninstall',{'installed':True})])
def test_failed_app_postcondition_cannot_mark_job_success(monkeypatch,action,component):
    jobs=Jobs();jobs.update=lambda *a,**k:None
    def background(job,work):jobs.work=work
    jobs.background=background
    monkeypatch.setattr(central,'interface_agent_status',lambda:[{'id':'hermes',**component}])
    monkeypatch.setattr(central,'_run_stream',lambda *a,**k:{'exit_code':0})
    service=types.SimpleNamespace(jobs=jobs)
    central.CentralServices.interface_agent_action(service,'hermes',action)
    with pytest.raises(RuntimeError):jobs.work('job')

def test_docker_inventory_hides_compose_services_and_transaction_candidates(monkeypatch):
    rows=[{'Names':n,'State':'running'} for n in ['aimapp-fixture','aimapp-librechat','aimapp-librechat-mongodb','aimapp-fixture-pending-'+'a'*12,'aimapp-fixture-previous-'+'b'*12]]
    monkeypatch.setattr(central.shutil,'which',lambda name:'/fixture/docker')
    monkeypatch.setattr(central.subprocess,'run',lambda *a,**k:types.SimpleNamespace(stdout='\n'.join(json.dumps(x) for x in rows),returncode=0))
    assert [a['id'] for a in central.app_list()]==['fixture']

def test_docker_install_receipt_survives_missing_cli(tmp_path,monkeypatch):
    monkeypatch.setattr(central,'APP_ROOT',tmp_path)
    monkeypatch.setattr(central,'INTERFACE_ROOT',tmp_path/'interfaces')
    monkeypatch.setattr(central,'AGENT_ROOT',tmp_path/'agents')
    monkeypatch.setattr(central.shutil,'which',lambda name:None)
    monkeypatch.setattr(central,'_http_ok',lambda *a:False)
    monkeypatch.setattr(central,'consumer_sync_status',lambda:{})
    path=tmp_path/'open-webui/manifest.installed.json';path.parent.mkdir();path.write_text('{"id":"open-webui","installed":true}')
    row=next(x for x in central.interface_agent_status() if x['id']=='open-webui')
    assert row['installed_methods']==['docker'] and not row['running'] and not row['healthy']

def test_native_activation_success_publishes_stable_link_and_retains_secret(tmp_path,monkeypatch):
    helper=load_helper();root=tmp_path/'webui';old=root/'venv';old.mkdir(parents=True)
    candidate=root/'releases/new/venv';candidate.mkdir(parents=True)
    env=tmp_path/'webui.env';env.write_text('WEBUI_SECRET_KEY=unchanged\n')
    unit=tmp_path/'webui.service';unit.write_text('old unit')
    monkeypatch.setattr(helper,'_service_active',lambda name:True)
    monkeypatch.setattr(helper.subprocess,'run',lambda *a,**k:types.SimpleNamespace(returncode=0))
    monkeypatch.setattr(helper,'run',lambda args,**k:None)
    monkeypatch.setattr(helper,'wait_http',lambda *a:True)
    helper._activate_openwebui_native(root,candidate,env,{'WEBUI_SECRET_KEY':'unchanged'},unit,'new unit')
    assert old.is_symlink() and old.resolve()==candidate
    assert 'WEBUI_SECRET_KEY=unchanged' in env.read_text()
    assert unit.read_text()=='new unit' and not list(root.glob('previous-*'))
    assert env.stat().st_mode&0o777==0o600

def test_docker_failed_update_preserves_previously_stopped_state(docker_app):
    d=docker_app;d.containers['aimapp-fixture']['State']['Running']=False;d.failure['verb']='start'
    with pytest.raises(subprocess.CalledProcessError):d.helper.app_install(d.manifest)
    assert d.containers['aimapp-fixture']['State']['Running'] is False

def test_broken_native_install_stays_visible_for_removal(tmp_path,monkeypatch):
    monkeypatch.setattr(central,'APP_ROOT',tmp_path/'apps')
    monkeypatch.setattr(central,'INTERFACE_ROOT',tmp_path/'interfaces')
    monkeypatch.setattr(central,'AGENT_ROOT',tmp_path/'agents')
    monkeypatch.setattr(central.shutil,'which',lambda name:None)
    monkeypatch.setattr(central,'_service_active',lambda name:False)
    monkeypatch.setattr(central,'consumer_sync_status',lambda:{})
    link=central.INTERFACE_ROOT/'open-webui/venv';link.parent.mkdir(parents=True);link.symlink_to(tmp_path/'missing-code')
    row=next(x for x in central.interface_agent_status() if x['id']=='open-webui')
    assert row['installed_methods']==['native'] and not row['healthy']
    assert row['requires_setup'] and 'missing' in row['discovery_error']
