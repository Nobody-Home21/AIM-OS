import importlib.machinery,importlib.util,json,os,stat,subprocess,sys,types
from pathlib import Path
import pytest
from fastapi import HTTPException
from aim_mesh import runtime_policy_v62 as policy,central_services_v05 as central
ROOT=Path(__file__).resolve().parents[1]

@pytest.fixture
def runtime(tmp_path,monkeypatch):
    monkeypatch.setattr(policy,'LLAMA_ROOT',tmp_path/'opt/llama.cpp')
    monkeypatch.setattr(policy,'OLLAMA_ROOT',tmp_path/'opt/aim-os/runtimes/ollama')
    monkeypatch.setattr(policy,'BIN_DIRS',(tmp_path/'bin',))
    monkeypatch.setattr(policy,'LOCK',tmp_path/'run/runtime.lock')
    monkeypatch.setattr(policy.shutil,'which',lambda name:None)
    monkeypatch.setattr(central.node_policy,'load',lambda:{'role':'orchestrator'})
    monkeypatch.setattr(central,'_service_active',lambda name:False)
    monkeypatch.setattr(central,'_http_ok',lambda url:False)
    monkeypatch.setattr(central,'_command_version',lambda args:'test-client')
    def put(name):
        path=policy.LLAMA_ROOT/'build/bin/llama' if name=='llama_cpp' else policy.OLLAMA_ROOT/'bin/ollama' if name=='ollama' else policy.BIN_DIRS[0]/'docker'
        path.parent.mkdir(parents=True,exist_ok=True);path.write_text('#!/bin/sh\nexit 0\n');path.chmod(0o755);return path
    return types.SimpleNamespace(root=tmp_path,put=put)

@pytest.fixture
def helper(monkeypatch):
    loader=importlib.machinery.SourceFileLoader('helper_lifecycle',str(ROOT/'core/aim-os-v05/bin/aim-os-node-helper-v05'))
    spec=importlib.util.spec_from_loader(loader.name,loader);module=importlib.util.module_from_spec(spec);loader.exec_module(module)
    monkeypatch.setattr(module,'require_role',lambda *a:None)
    monkeypatch.setattr(module,'_confirm_runtime_stopped',lambda *a:None)
    return module

def test_fresh_node_does_not_fake_ollama_or_any_installed_runtime(runtime):
    items=central.runtime_status()
    assert all(not row['installed'] and not row['healthy'] for row in items)
    assert all(row['optional'] and not row['install_blocked'] for row in items)
    # Retained models and staged ISO assets do not count as deployed runtimes.
    (runtime.root/'models/ollama').mkdir(parents=True)
    assert not policy.installed()['ollama']

@pytest.mark.parametrize('installed',policy.RUNTIMES)
@pytest.mark.parametrize('requested',policy.RUNTIMES)
def test_all_nine_runtime_install_pairs(runtime,installed,requested):
    runtime.put(installed)
    if requested==installed:policy.require_exclusive(requested)
    else:
        with pytest.raises(ValueError,match='Uninstall '+installed):policy.require_exclusive(requested)
    rows={x['id']:x for x in central.runtime_status()}
    assert rows[requested]['install_blocked']==(requested!=installed)
    assert rows[installed]['installed']

def test_broken_runtime_still_blocks_different_runtime(runtime):
    path=runtime.put('ollama');path.chmod(0o600)
    with pytest.raises(ValueError,match='Uninstall ollama'):policy.require_exclusive('llama_cpp')

def test_runtime_lock_covers_separate_helper_processes(runtime):
    code='from pathlib import Path;from aim_mesh import runtime_policy_v62 as p;p.LOCK=Path('+repr(str(policy.LOCK))+');\nwith p.lock():pass'
    with policy.lock():
        p=subprocess.run([sys.executable,'-c',code],capture_output=True,text=True)
    assert p.returncode!=0 and 'Another runtime or model operation' in p.stderr
    with policy.lock():pass

def test_umask_077_reproduction_and_public_code_repair(runtime):
    root=policy.LLAMA_ROOT;before=os.umask(0o077)
    try:
        binary=runtime.put('llama_cpp');binary.chmod(0o700)
        lib=root/'build/bin/libfake.so';lib.write_bytes(b'public ELF fixture')
        secret=runtime.root/'credentials/token';secret.parent.mkdir(parents=True);secret.write_text('secret')
    finally:os.umask(before)
    assert stat.S_IMODE(root.stat().st_mode)==0o700
    assert stat.S_IMODE(lib.stat().st_mode)==0o600
    policy.publish_llama(root)
    assert stat.S_IMODE(root.stat().st_mode)==0o755
    assert stat.S_IMODE(binary.stat().st_mode)==0o755
    assert stat.S_IMODE(lib.stat().st_mode)==0o644
    assert stat.S_IMODE(secret.stat().st_mode)==0o600

def test_absolute_binary_discovery_works_with_restricted_path(runtime,monkeypatch):
    binary=runtime.put('llama_cpp');monkeypatch.setenv('PATH','/nonexistent')
    assert policy.binary('llama_cpp')==str(binary)

class Jobs:
    def __init__(self,items=None):self.items=items or [];self.callback=None
    def list(self):return self.items
    def create(self,kind,payload):
        job={'id':'job','kind':kind,'payload':payload,'state':'queued'};self.items.append(job);return job
    def background(self,job,work):self.callback=work
    def update(self,*args,**kwargs):pass

@pytest.mark.parametrize('action',['install','start','restart'])
def test_api_rejects_conflicting_runtime_before_queue(runtime,action):
    runtime.put('docker');service=types.SimpleNamespace(jobs=Jobs())
    with pytest.raises(HTTPException) as exc:central.CentralServices.runtime_action(service,'llama_cpp',action)
    assert exc.value.status_code==409
    assert not service.jobs.items

def test_api_serializes_different_runtime_jobs(runtime):
    service=types.SimpleNamespace(jobs=Jobs([{'id':'docker-job','kind':'runtime.uninstall','payload':{'runtime':'docker'},'state':'running'}]))
    with pytest.raises(HTTPException,match='Another runtime operation'):central.CentralServices.runtime_action(service,'ollama','install')

def test_api_allows_explicit_ollama_cli_install_but_not_serving(runtime):
    service=types.SimpleNamespace(jobs=Jobs());assert central.CentralServices.runtime_action(service,'ollama','install')['kind']=='runtime.install'
    for action in ('start','restart'):
        with pytest.raises(HTTPException) as exc:central.CentralServices.runtime_action(types.SimpleNamespace(jobs=Jobs()),'ollama',action)
        assert exc.value.status_code==409

def test_model_pull_never_installs_a_runtime(runtime):
    with pytest.raises(HTTPException,match='Install ollama explicitly'):central.CentralServices.model_pull(types.SimpleNamespace(),'tiny','ollama')
    runtime.put('docker')
    with pytest.raises(HTTPException,match='Uninstall docker'):central.CentralServices.model_pull(types.SimpleNamespace(),'tiny','ollama')

def test_install_postcheck_and_uninstall_verify_actual_inventory(runtime,monkeypatch):
    monkeypatch.setattr(central,'_run_stream',lambda *a,**k:{})
    runtime.put('ollama');service=types.SimpleNamespace(jobs=Jobs())
    central.CentralServices.runtime_action(service,'ollama','install')
    assert service.jobs.callback('job')['runtime']['installed']
    service=types.SimpleNamespace(jobs=Jobs());central.CentralServices.runtime_action(service,'ollama','uninstall')
    with pytest.raises(RuntimeError,match='removal incomplete'):service.jobs.callback('job')

def test_helper_checks_exclusivity_before_package_or_build_work(runtime,helper,monkeypatch):
    runtime.put('docker');events=[];monkeypatch.setattr(helper,'build_llama',lambda *a,**k:events.append('build'))
    with pytest.raises(ValueError,match='Uninstall docker'):helper.runtime_install('llama_cpp')
    assert not events

def test_docker_uninstall_removes_socket_and_debian_variant(runtime,helper,monkeypatch):
    calls=[];packages=[];monkeypatch.setattr(helper,'run',lambda args,**kw:calls.append(args))
    monkeypatch.setattr(helper,'_remove_runtime_packages',lambda names:packages.extend(names))
    helper.runtime_uninstall('docker')
    assert calls[0]==['systemctl','disable','--now','docker.socket','docker.service']
    assert 'docker.io' in packages and 'docker-ce' in packages and 'containerd.io' in packages

def test_ollama_install_on_orchestrator_never_runs_upstream_autostart_script(runtime,helper,monkeypatch):
    calls=[];monkeypatch.setattr(helper,'node_policy',types.SimpleNamespace(load=lambda:{'role':'orchestrator'}))
    monkeypatch.setattr(helper,'_install_ollama_cli_only',lambda:calls.append('cli-only'))
    helper.runtime_install('ollama');assert calls==['cli-only']

def test_hardware_cannot_install_missing_runtime(runtime,monkeypatch):
    from aim_mesh import hardware_converger_v41 as hardware
    monkeypatch.setattr(hardware,'role',lambda:'worker')
    monkeypatch.setattr(hardware,'HELPER',str(__file__))
    assert not hardware.rebuild_runtime_if_needed({'gpus':[{'vendor':'nvidia'}]}, {})

@pytest.mark.parametrize('previous,next_runtime',[(a,b) for a in policy.RUNTIMES for b in policy.RUNTIMES if a!=b])
def test_all_six_switches_require_uninstall_and_preserve_models(runtime,helper,monkeypatch,previous,next_runtime):
    bindir=runtime.root/'usr/local/bin';bindir.mkdir(parents=True)
    monkeypatch.setattr(policy,'BIN_DIRS',(bindir,))
    monkeypatch.setattr(helper,'LLAMA_ROOT',policy.LLAMA_ROOT)
    monkeypatch.setattr(helper,'LLAMA_HTTPS_MARKER',policy.LLAMA_ROOT/'.aim-os-https-enabled')
    monkeypatch.setattr(helper,'MODEL_ROOT',runtime.root/'models')
    monkeypatch.setattr(helper,'LLAMA_MODEL_ROOT',runtime.root/'models/llama.cpp')
    monkeypatch.setattr(helper,'APP_ROOT',runtime.root/'apps')
    def mapped(raw):
        value=str(raw)
        return runtime.root/value.lstrip('/') if value.startswith(('/usr/','/etc/')) else Path(raw)
    monkeypatch.setattr(helper,'Path',mapped)
    monkeypatch.setattr(helper,'run',lambda args,**kw:subprocess.CompletedProcess(args,0))
    monkeypatch.setattr(helper,'_disable_unit_if_present',lambda *a,**k:None)
    def remove_packages(names):
        if 'docker.io' in names:(bindir/'docker').unlink(missing_ok=True)
    monkeypatch.setattr(helper,'_remove_runtime_packages',remove_packages)
    runtime.put(previous)
    data=runtime.root/'models/preserved.gguf';data.parent.mkdir(parents=True);data.write_bytes(b'GGUF user-owned model data')
    with pytest.raises(ValueError):policy.require_exclusive(next_runtime)
    helper.runtime_uninstall(previous)
    assert not policy.installed()[previous]
    policy.require_exclusive(next_runtime);runtime.put(next_runtime)
    assert sum(policy.installed().values())==1
    assert data.read_bytes()==b'GGUF user-owned model data'

def test_inventory_recognizes_repaired_llama_management_tree(runtime):
    runtime.put('llama_cpp')
    (policy.LLAMA_ROOT/'.aim-os-runtime-layout.json').write_text(json.dumps({'build_tree_relocatable':True,'loader_contract':'$ORIGIN'}))
    (policy.LLAMA_ROOT/'.aim-os-https-enabled').write_text('verified')
    status=next(row for row in central.runtime_status() if row['id']=='llama_cpp')
    assert status['installed'] and status['management_tooling_ready']
    assert status['execution_state']=='disabled-by-cluster-policy'

@pytest.mark.parametrize('unsafe',[False,True])
def test_ollama_archive_is_extracted_without_running_installer(runtime,helper,monkeypatch,unsafe):
    import io,tarfile
    data=io.BytesIO()
    with tarfile.open(fileobj=data,mode='w') as tar:
        name='../escape' if unsafe else 'bin/ollama'
        value=b'#!/bin/sh\nexit 0\n';member=tarfile.TarInfo(name);member.size=len(value);member.mode=0o755;tar.addfile(member,io.BytesIO(value))
    data.seek(0)
    class Process:
        stdout=data
        def poll(self):return 0
        def wait(self):return 0
    monkeypatch.setattr(helper.subprocess,'Popen',lambda *a,**k:Process())
    tree=runtime.root/'extracted';tree.mkdir()
    if unsafe:
        with pytest.raises(ValueError):helper._extract_ollama_archive('fixture.zst',tree)
        assert not (runtime.root/'escape').exists()
    else:
        helper._extract_ollama_archive('fixture.zst',tree)
        assert (tree/'bin/ollama').is_file()
