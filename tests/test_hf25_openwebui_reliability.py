"""HF25 regression coverage: lifecycle idempotency, rollback and redaction."""
from __future__ import annotations
import ast
import contextlib
import json
import pathlib
import types
import os
import re
import subprocess
import sys
import pytest

ROOT=pathlib.Path(__file__).resolve().parents[1]
HELPER=ROOT/'core/aim-os-v05/bin/aim-os-node-helper-v05'
DIAG=ROOT/'core/aim-os-v05/bin/aim-os-openwebui-diagnose'


def load_helper_functions():
    tree=ast.parse(HELPER.read_text())
    needed={'_openwebui_env_read','_openwebui_env_write_if_changed',
            '_normalize_openwebui_to_broker','_openwebui_docker_existing_secret'}
    selected=[x for x in tree.body if isinstance(x,(ast.FunctionDef,ast.AsyncFunctionDef))
              and x.name in needed]
    assert len(selected)==4
    module=ast.Module(body=selected,type_ignores=[])
    scope={'__name__':'test-helper','__builtins__':__builtins__,'_KEY_OVERRIDE_UNSET':object(),'subprocess':subprocess}
    exec(compile(module,str(HELPER),'exec',flags=__import__('__future__').annotations.compiler_flag),scope)
    return scope


@pytest.fixture
def hub(tmp_path):
    h=load_helper_functions()
    env_file=tmp_path/'open-webui.env'
    binary=tmp_path/'interfaces/open-webui/venv/bin/open-webui'
    binary.parent.mkdir(parents=True)
    binary.write_text('')
    h['INTERFACE_ROOT']=tmp_path/'interfaces'
    h['APP_ROOT']=tmp_path/'apps'
    h['_KEY_OVERRIDE_UNSET']=None  # function was compiled with absent global; set correct sentinel below
    # Referenced sentinel is a module global looked up at call time.
    sentinel=object();h['_KEY_OVERRIDE_UNSET']=sentinel
    # Always explicitly pass override, since tests don't rely on call's compiled default.
    h['Path']=lambda name: env_file if name=='/etc/aim-os/open-webui.env' else pathlib.Path(name)
    h['_openwebui_convergence_lock']=contextlib.nullcontext
    h['_atomic_text']=lambda path,text,mode=None: pathlib.Path(path).write_text(text)
    h['_snapshot_text_file']=lambda p:(p.exists(),p.read_text() if p.exists() else '')
    def restore(p,snapshot,mode=None):
        present,content=snapshot
        if present:p.write_text(content)
        else:p.unlink(missing_ok=True)
    h['_restore_text_file']=restore
    h['os']=os
    h['command_exists']=lambda program:False
    h['aim_env']=lambda:{'AIM_INTERFACE_KEY':'test-secret'}
    h['_ensure_coordinator_unit']=lambda:None
    h['active']=True
    h['_service_active']=lambda name:h['active']
    h['calls']=[]
    h['run']=lambda args,check=True:h['calls'].append(args)
    h['wait_http']=lambda *args:True
    return h,env_file


def converge(h,key='test-secret'):
    return h['_normalize_openwebui_to_broker'](key)


def test_native_first_update_only_one_restart(hub):
    h,p=hub;p.write_text('WEBUI_SECRET_KEY=preserved\nOPENAI_API_BASE_URL=http://obsolete\n')
    res=converge(h)
    assert res['native_restarted'] is True
    assert h['calls']==[['systemctl','restart','aim-os-open-webui.service']]
    assert 'WEBUI_SECRET_KEY=preserved' in p.read_text()
    assert 'RESET_CONFIG_ON_START=False' in p.read_text()


def test_reconcile_does_not_restart_normalized_native(hub):
    h,p=hub;p.write_text('WEBUI_SECRET_KEY=preserved\n')
    converge(h)
    h['calls'].clear();before=p.read_bytes();mtime=p.stat().st_mtime_ns
    result=converge(h)
    assert result['native_restarted'] is False
    assert h['calls']==[]
    assert p.read_bytes()==before and p.stat().st_mtime_ns==mtime


def test_inactive_native_deferred_no_forced_start(hub):
    h,p=hub;p.write_text('WEBUI_SECRET_KEY=preserved\n');h['active']=False
    result=converge(h)
    assert result['native_change_deferred'] is True
    assert h['calls']==[]
    assert 'RESET_CONFIG_ON_START=True' in p.read_text()
    h['active']=True
    res=converge(h)
    assert not res['native_restarted']
    assert 'RESET_CONFIG_ON_START=False' in p.read_text()
    assert h['calls']==[]


def test_native_restart_failure_restores_config(hub):
    h,p=hub;p.write_text('WEBUI_SECRET_KEY=stable\nOLD=yes\n')
    def badrun(args,check=True):
        h['calls'].append(args)
        if check:raise RuntimeError('restart refused')
    h['run']=badrun
    with pytest.raises(RuntimeError):converge(h)
    assert p.read_text()=='WEBUI_SECRET_KEY=stable\nOLD=yes\n'
    assert len(h['calls'])==2


def docker_case(h,env):
    h['command_exists']=lambda program:program=='docker'
    h['docker_available']=lambda:True
    h['_docker_inspect']=lambda name:{
        'Image':'sha256:stable-image','Config':{'Env':[k+'='+v for k,v in env.items()]},
        'Mounts':[{'Destination':'/app/backend/data','Source':str(h['APP_ROOT']/'open-webui/data')}],
        'State':{'Running':True}}
    h['app_calls']=[]
    h['app_install']=lambda manifest,local_image=False:h['app_calls'].append((manifest,local_image))


def test_docker_noop_does_not_recreate(hub):
    h,p=hub
    h['INTERFACE_ROOT']=pathlib.Path('/does-not-exist-hf25')
    values={'ENABLE_OLLAMA_API':'False','OLLAMA_BASE_URL':'','ENABLE_OPENAI_API':'True',
            'OPENAI_API_BASE_URL':'http://127.0.0.1:7800/aim/v06/openai/v1',
            'OPENAI_API_KEY':'test-secret','ENABLE_BASE_MODELS_CACHE':'False',
            'MODELS_CACHE_TTL':'5','RESET_CONFIG_ON_START':'False'}
    docker_case(h,values)
    result=converge(h)
    assert result['docker'] and not result['docker_recreated']
    assert h['app_calls']==[]


def test_docker_migration_once_then_skip(hub):
    h,p=hub
    h['INTERFACE_ROOT']=pathlib.Path('/does-not-exist-hf25')
    values={'OPENAI_API_BASE_URL':'http://wrong','OPENAI_API_KEY':'test-secret','WEBUI_SECRET_KEY':'preserved-signing-and-encryption-key'}
    docker_case(h,values)
    res=converge(h)
    assert res['docker_recreated'] is True
    assert len(h['app_calls'])==2
    assert [row[0]['env']['RESET_CONFIG_ON_START'] for row in h['app_calls']]==['True','False']
    assert all(row[1] for row in h['app_calls'])


def test_no_browser_restarts_in_model_reconcile_block():
    src=HELPER.read_text()
    start=src.index('    # Open WebUI discovers AIM model changes through its broker.')
    stop=src.index('    # Detect unreadable private agent configuration',start)
    block=src[start:stop]
    assert "'restart','aim-os-open-webui.service'" not in block
    assert "'docker', 'restart'" not in block
    assert 'broker-on-demand-no-cache' in block
    assert 'restarted_for_reconcile' in block


def test_diagnostics_does_not_include_raw_logs_or_credentials(tmp_path):
    scope={'__name__':'unit_test'}
    exec(compile(DIAG.read_text(),str(DIAG),'exec'),scope)
    secret='token-SUPER-SECRET-VALUE'
    log=json.dumps({'MESSAGE':f'WebSocket error Bearer {secret}',
                    '__REALTIME_TIMESTAMP':'1764190000000000'})+'\n'
    scope['cmd']=lambda args,seconds=8:(0,log)
    res=scope['classify_journal']('aim-os-open-webui.service','-2 hours')
    assert res['categories']['websocket']==1
    assert secret not in json.dumps(res)
    p=tmp_path/'env';p.write_text('WEBUI_SECRET_KEY='+secret+'\nREDIS_URL=redis://secret@server\nUVICORN_WORKERS=1\n')
    scope['ENV_FILE']=p
    result=scope['env_flags']()
    assert result['stable_secret_configured']
    assert result['redis_url_configured']
    assert result['flags']['UVICORN_WORKERS']=='1'
    assert secret not in json.dumps(result)


def test_packaging_patcher_installs_diagnostics():
    patcher=(ROOT/'core/aim-os-v05/patch-aim-mesh-v05.py').read_text()
    assert "copy_file(binroot/'aim-os-openwebui-diagnose'" in patcher


def test_stopped_docker_not_started_by_reconcile(hub):
    h,p=hub
    h['INTERFACE_ROOT']=pathlib.Path('/does-not-exist-hf25')
    docker_case(h,{'OPENAI_API_KEY':'old'})
    old_inspect=h['_docker_inspect']
    def inspect(name):
        d=old_inspect(name)
        d['State']={'Running':False}
        return d
    h['_docker_inspect']=inspect
    res=converge(h)
    assert res['docker_change_deferred']
    assert not res['docker_recreated']
    assert h['app_calls']==[]


def test_custom_docker_mount_rejected_without_mutation(hub):
    h,p=hub
    h['INTERFACE_ROOT']=pathlib.Path('/does-not-exist-hf25')
    docker_case(h,{'OPENAI_API_KEY':'old'})
    original=h['_docker_inspect']
    def custom(name):
        d=original(name)
        d['Mounts'].append({'Destination':'/custom/config','Source':'/host/config'})
        return d
    h['_docker_inspect']=custom
    with pytest.raises(RuntimeError,match='nonstandard mounts'):
        converge(h)
    assert h['app_calls']==[]


def test_docker_missing_daemon_is_not_an_install_failure(hub):
    h,p=hub
    h['command_exists']=lambda name:name=='docker'
    h['docker_available']=lambda:False
    h['_docker_inspect']=lambda name:pytest.fail('Docker inspect must not run')
    result=converge(h)
    assert not result['docker']


def test_docker_recovery_reuses_existing_secret_without_logging(hub,monkeypatch):
    h,p=hub
    captured=[]
    class Proc:
        returncode=0
        stdout='existing-random-secret-key-with-adequate-length\n'
    def mockrun(args,**kwargs):
        captured.append(args)
        return Proc()
    monkeypatch.setattr(subprocess,'run',mockrun)
    result=h['_openwebui_docker_existing_secret']({})
    assert result=='existing-random-secret-key-with-adequate-length'
    assert captured==[['docker','exec','aimapp-open-webui','cat','/app/backend/.webui_secret_key']]
    assert result not in str(captured)


def test_docker_missing_signing_secret_denies_container_replacement(hub,monkeypatch):
    h,p=hub
    h['INTERFACE_ROOT']=pathlib.Path('/does-not-exist-hf25')
    docker_case(h,{'OPENAI_API_BASE_URL':'http://wrong'})
    class Proc:
        returncode=1
        stdout=''
    monkeypatch.setattr(subprocess,'run',lambda *a,**kw:Proc())
    with pytest.raises(RuntimeError,match='secret unavailable'):
        converge(h)
    assert h['app_calls']==[]


def test_docker_legacy_signing_key_reused(hub):
    h,p=hub
    result=h['_openwebui_docker_existing_secret']({'WEBUI_JWT_SECRET_KEY':'known-legacy-key'})
    assert result=='known-legacy-key'


def test_docker_rejects_unsafe_secret_file_path(hub):
    h,p=hub
    with pytest.raises(RuntimeError,match='secret file is outside'):
        h['_openwebui_docker_existing_secret']({'WEBUI_SECRET_KEY_FILE':'../../etc/shadow'})
