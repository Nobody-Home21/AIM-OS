"""HF14 behavior regressions. No real power, package, Docker, or compiler commands."""
import importlib.machinery,importlib.util,json,os,stat,subprocess,types
from pathlib import Path
import pytest
from fastapi import FastAPI,HTTPException
from fastapi.testclient import TestClient
from aim_mesh import librechat_v63 as libre,system_power_v63 as power,runtime_policy_v62 as policy,central_services_v05 as central
ROOT=Path(__file__).resolve().parents[1]

def load_helper():
    loader=importlib.machinery.SourceFileLoader('hf14_helper',str(ROOT/'core/aim-os-v05/bin/aim-os-node-helper-v05'))
    spec=importlib.util.spec_from_loader(loader.name,loader);module=importlib.util.module_from_spec(spec);loader.exec_module(module);return module

@pytest.fixture
def chat(tmp_path,monkeypatch):
    monkeypatch.setattr(libre,'ROOT',tmp_path/'librechat');monkeypatch.setattr(libre,'AIM_ENV',tmp_path/'aim.env')
    libre.AIM_ENV.write_text('AIM_INTERFACE_KEY=fixture-only-api-key\nAIM_COORDINATOR_PORT=17800\n')
    monkeypatch.setattr(policy,'require_exclusive',lambda *a,**kw:None)
    monkeypatch.setattr(libre,'wait_ready',lambda:None)
    return []

def test_librechat_config_credentials_permissions_and_idempotence(chat):
    assert libre.configure();first=(libre.ROOT/'.env').read_text();assert not libre.configure()
    assert (libre.ROOT/'.env').read_text()==first
    assert stat.S_IMODE((libre.ROOT/'.env').stat().st_mode)==0o600
    assert stat.S_IMODE(libre.ROOT.stat().st_mode)==0o755
    stack=json.loads((libre.ROOT/'compose.json').read_text())
    assert set(stack['services'])=={'api','mongodb'}
    assert stack['networks']['data']['internal']
    assert 'ports' not in stack['services']['mongodb']
    assert '17800' in first and 'AIM_INTERFACE_KEY=fixture-only-api-key' in first
    assert stack['services']['api']['image']==libre.IMAGE
    assert stack['services']['api']['environment']['SEARCH']=='false'
    assert '/aim/v06/openai/v1' in json.dumps(libre.config())

def test_librechat_env_dollar_remains_stable(chat):
    libre.configure();p=libre.ROOT/'.env';p.write_text(p.read_text()+'CUSTOM=cost$$value\n')
    libre.configure();assert not libre.configure();assert 'CUSTOM=cost$$value' in p.read_text()

def test_librechat_lifecycle_preserves_data_and_never_installs_engine(chat):
    run=lambda args:chat.append(args)
    assert libre.action('install',run)['healthy']
    before=(libre.ROOT/'.env').read_text()
    assert libre.action('stop',run)['data_preserved']
    libre.action('start',run);libre.action('restart',run)
    assert libre.action('uninstall',run)['removed']
    assert not libre.status()['installed']
    assert (libre.ROOT/'.env').read_text()==before
    assert all(cmd[:2]==['docker','compose'] for cmd in chat)
    assert not any('--volumes' in cmd or '-v' in cmd for cmd in chat)
    assert not any('fixture-only-api-key' in str(cmd) for cmd in chat)

def test_librechat_failed_pull_still_removable(chat):
    def run(args):
        chat.append(args)
        if args[-1]=='pull':raise RuntimeError('offline')
    with pytest.raises(RuntimeError,match='offline'):libre.action('install',run)
    assert libre.status()['installed'] and not libre.status()['running']
    assert libre.action('uninstall',lambda a:chat.append(a))['removed']

def test_librechat_guard_before_deployment(chat,monkeypatch):
    def deny(*a,**kw):raise ValueError('Uninstall llama_cpp')
    monkeypatch.setattr(policy,'require_exclusive',deny)
    with pytest.raises(ValueError,match='llama_cpp'):libre.action('install',lambda a:chat.append(a))
    assert chat==[]

def test_librechat_key_rotation_restarts_only_running_stack(chat):
    run=lambda a:chat.append(a)
    libre.action('install',run);chat.clear()
    assert not libre.sync(run)['updated'];assert chat==[]
    libre.AIM_ENV.write_text('AIM_INTERFACE_KEY=rotated-fixture-only-api-key\n')
    assert libre.sync(run)['updated'];assert '--force-recreate' in chat[-1]
    assert libre.read_env(libre.ROOT/'.env')['AIM_INTERFACE_KEY']=='rotated-fixture-only-api-key'

@pytest.fixture
def power_api(monkeypatch):
    from aim_mesh import privileged_client_v14 as client
    app=FastAPI();jobs=[];calls=[]
    app.state.central_services_v05=types.SimpleNamespace(jobs=types.SimpleNamespace(list=lambda:jobs))
    def admin(app,request):
        if request.headers.get('Authorization')!='Bearer fixture':raise HTTPException(403,'admin required')
    monkeypatch.setattr(client,'run_helper',lambda args,**kw:(calls.append(args) or subprocess.CompletedProcess(args,0,json.dumps({'accepted':True})+'\n','')))
    power.install_api(app,admin);power.install_api(app,admin)
    return TestClient(app),jobs,calls,app

def test_power_requires_admin_confirmation_valid_json_and_enum(power_api):
    c,jobs,calls,app=power_api
    assert c.post('/aim/v63/system/power/restart',json={'confirmation':'RESTART'}).status_code==403
    h={'Authorization':'Bearer fixture'}
    assert c.post('/aim/v63/system/power/erase',headers=h,json={'confirmation':'ERASE'}).status_code==400
    assert c.post('/aim/v63/system/power/restart',headers=h,json={}).status_code==400
    assert c.post('/aim/v63/system/power/restart',headers=h,content='bad-json').status_code==400
    assert not calls
    assert sum(getattr(r,'path','')=='/aim/v63/system/power/{action}' for r in app.routes)==1

@pytest.mark.parametrize('action',['restart','shutdown'])
def test_power_busy_then_exact_helper_dispatch(power_api,action):
    c,jobs,calls,_=power_api;h={'Authorization':'Bearer fixture'};body={'confirmation':action.upper()}
    jobs.append({'state':'running'})
    assert c.post('/aim/v63/system/power/'+action,headers=h,json=body).status_code==409
    assert not calls;jobs.clear()
    assert c.post('/aim/v63/system/power/'+action,headers=h,json=body).status_code==202
    assert calls==[['system','power-'+action]]

def test_root_power_is_delayed_and_blocks_active_work(monkeypatch,tmp_path):
    monkeypatch.setattr(power,'FIRSTBOOT_LOCK',tmp_path/'firstboot.lock')
    calls=[];monkeypatch.setattr(power.os,'geteuid',lambda:0)
    monkeypatch.setattr(power.subprocess,'run',lambda *a,**k:types.SimpleNamespace(returncode=3))
    with pytest.raises(ValueError,match='Active workloads'):power.schedule('restart',calls.append,busy=lambda:True)
    assert not calls
    result=power.schedule('shutdown',calls.append)
    assert result['delay_seconds']==8 and result['scope']=='this-node'
    assert calls[0][-2:]==['/usr/bin/systemctl','poweroff']
    assert '--on-active=8s' in calls[0]

def test_atomic_link_replaces_broken_destination_without_following(tmp_path):
    helper=load_helper();target=tmp_path/'llama';target.symlink_to(tmp_path/'private/missing')
    binary=tmp_path/'real-llama';binary.write_text('code');helper._atomic_binary_link(binary,target)
    assert target.resolve()==binary and target.read_text()=='code'
    assert not list(tmp_path.glob('.llama-*'))

def test_inventory_permission_error_is_diagnostic_not_http500(tmp_path,monkeypatch):
    target=tmp_path/'llama';original=Path.stat
    target.symlink_to(tmp_path/'private/bin/llama')
    def denied(self,*a,**kw):
        if self==target and kw.get('follow_symlinks',True):raise PermissionError(13,'Permission denied',str(self))
        return original(self,*a,**kw)
    monkeypatch.setattr(policy,'candidates',lambda name:[target] if name=='llama_cpp' else [])
    monkeypatch.setattr(Path,'stat',denied)
    monkeypatch.setattr(central.node_policy,'load',lambda:{'role':'orchestrator'})
    monkeypatch.setattr(central,'_service_active',lambda *a:False);monkeypatch.setattr(central,'_http_ok',lambda *a:False)
    rows={x['id']:x for x in central.runtime_status()}
    assert rows['llama_cpp']['installed'] and rows['llama_cpp']['inventory_errors'][0]['errno']==13
    assert policy.binary('llama_cpp') is None
    with pytest.raises(ValueError,match='Uninstall llama_cpp'):policy.require_exclusive('docker')

@pytest.mark.parametrize('rollback',[False,True])
def test_fresh_build_publishes_before_linking_and_rolls_back(tmp_path,monkeypatch,rollback):
    h=load_helper();root=tmp_path/'llama.cpp';root.mkdir(mode=0o700)
    live=root/'build';(live/'bin').mkdir(parents=True)
    for n in ('llama','llama-cli','llama-server','llama-bench'):
        p=live/'bin'/n;p.write_text('old');p.chmod(0o755)
    links=[];events=[]
    monkeypatch.setattr(h,'_check_llama_link_directory',lambda:events.append('preflight'))
    monkeypatch.setattr(h,'command_exists',lambda x:True);monkeypatch.setattr(h,'pkg_install',lambda p:events.append('packages'))
    monkeypatch.setattr(h,'update_llama_tree',lambda p:None);monkeypatch.setattr(h,'_llama_accelerator_backend',lambda:'cpu')
    monkeypatch.setattr(h,'_llama_build_parallelism',lambda x:(1,0,1))
    monkeypatch.setattr(h,'_verify_llama_https_build',lambda b,u,m:m.write_text('https'))
    monkeypatch.setattr(h,'_llama_runtime_closure',lambda paths:(True,[]))
    monkeypatch.setattr(h,'_write_llama_runtime_layout',lambda root:None)
    def run(args,**kwargs):
        if '--build' in args:
            build=Path(args[args.index('--build')+1]);(build/'bin').mkdir(parents=True,mode=0o700)
            for n in ('llama','llama-cli','llama-server','llama-bench'):
                p=build/'bin'/n;p.write_text('new');p.chmod(0o700)
            lib=build/'bin/libllama.so';lib.write_text('public-code');lib.chmod(0o600)
    monkeypatch.setattr(h,'run',run)
    def link(build,**kwargs):
        assert stat.S_IMODE(root.stat().st_mode)==0o755
        assert stat.S_IMODE((build/'bin').stat().st_mode)==0o755
        assert stat.S_IMODE((build/'bin/llama').stat().st_mode)==0o755
        if (build/'bin/llama').read_text()=='new':
            assert stat.S_IMODE((build/'bin/libllama.so').stat().st_mode)==0o644
            if rollback:raise PermissionError(13,'injected activation error')
        links.append((build/'bin/llama').read_text())
    monkeypatch.setattr(h,'_link_llama_binaries',link)
    if rollback:
        with pytest.raises(PermissionError):h.build_llama(root,rpc=False,install_client=True,install_rpc_server=False)
        assert (live/'bin/llama').read_text()=='old' and links==['old']
    else:
        h.build_llama(root,rpc=False,install_client=True,install_rpc_server=False)
        assert links==['new'] and (live/'bin/llama').read_text()=='new'
    assert events[:2]==['preflight','packages']
    assert not [p for p in root.glob('.aim-os-build-*') if p.is_dir()]

def test_preflight_failure_prevents_package_or_compile(monkeypatch,tmp_path):
    h=load_helper();calls=[]
    def denied():raise PermissionError('publication unavailable')
    monkeypatch.setattr(h,'_check_llama_link_directory',denied)
    monkeypatch.setattr(h,'pkg_install',lambda a:calls.append(a));monkeypatch.setattr(h,'run',lambda a:calls.append(a))
    with pytest.raises(PermissionError):h.build_llama(tmp_path,rpc=False,install_client=True,install_rpc_server=False)
    assert not calls
