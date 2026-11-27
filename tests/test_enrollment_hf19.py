"""HF19 enrollment lifecycle regressions with real disposable Ed25519 identities.

All systemctl, account ownership and service activation operations are isolated;
no host service, appliance identity or external network is touched.
"""
from __future__ import annotations
import json
import os
import stat
import subprocess
import time
import types
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from aim_mesh import enrollment_v59 as enroll,role_policy_v59 as policy
from aim_mesh.fabric_identity import FabricCertificateAuthority
from test_v59 import node,root_owned_fixture_files
from test_hf18_progress_and_app_isolation import helper_module


@pytest.fixture
def appliance(node,monkeypatch):
    import pwd,grp
    root=node.root/'mesh'
    monkeypatch.setattr(enroll,'CA',node.root/'etc/coordinator-ca.crt')
    monkeypatch.setattr(enroll,'LEGACY_STATE',node.root/'root-home/.aim-mesh')
    monkeypatch.setattr(pwd,'getpwnam',lambda name:pwd.struct_passwd((name,'x',os.getuid(),os.getgid(),'','/tmp','/bin/false')))
    monkeypatch.setattr(grp,'getgrnam',lambda name:grp.struct_group((name,'x',os.getgid(),[])))
    ownership=[]
    monkeypatch.setattr(enroll.os,'chown',lambda path,uid,gid:ownership.append((Path(path),uid,gid)))
    policy.apply('collaborator',activate=False)
    env=policy.read_env();env.update(AIM_MESH_STATE_DIR=str(root),AIM_ADVERTISE_HOST='192.0.2.40')
    policy.atomic(policy.ENV,''.join(f'{k}={v}\n' for k,v in env.items()),0o640)
    ca=FabricCertificateAuthority(node.root/'coordinator/fabric/ca')
    lease=Ed25519PrivateKey.generate().public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    body={'schema':'aim.enrollment.v59','coordinator':'https://192.0.2.10:7845','tls_ca_pem':ca.ca_pem,
          'tls_ca_sha256':enroll.hashlib.sha256(ca.ca_pem.encode()).hexdigest(),'expires_at':time.time()+900,
          'token':'test-enrollment-'+'a'*32,'cluster_key':'test-cluster-'+'b'*32}
    path=node.root/'enrollment.json';policy.atomic(path,body,0o600)
    requests=[]
    def request(url,body=None,**kwargs):
        requests.append((url,body))
        return {'node_id':body['node_id'],'node_key':'test-node-'+'c'*32,
                'fabric_certificate_pem':ca.issue_csr(body['csr_pem'],node_id=body['node_id']),
                'fabric_ca_pem':ca.ca_pem,'fabric_lease_public_key_pem':lease}
    monkeypatch.setattr(enroll,'request',request)
    return types.SimpleNamespace(**vars(node),mesh=root,ca=ca,bundle=body,file=path,requests=requests,ownership=ownership)


def test_cli_identity_does_not_fall_back_to_root_home(appliance,monkeypatch):
    monkeypatch.delenv('AIM_MESH_STATE_DIR',raising=False)
    result=enroll.join(appliance.file)
    assert result['enrolled'] and policy.enrolled()
    assert (appliance.mesh/'fabric/device-ed25519.pem').is_file()
    assert not enroll.LEGACY_STATE.exists()
    credentials=json.loads((appliance.mesh/'credentials.json').read_text())
    assert credentials['fabric']['keyfile']==str(appliance.mesh/'fabric/device-ed25519.pem')
    assert policy.read_env()['AIM_MESH_STATE_DIR']==str(appliance.mesh)
    assert not enroll.can_auto_enroll()


def test_configured_state_root_overrides_process_and_home(appliance,monkeypatch):
    monkeypatch.setenv('AIM_MESH_STATE_DIR',str(appliance.root/'wrong'))
    assert policy.mesh_state_dir()==appliance.mesh
    assert enroll.status()['state']=='new'


def test_join_converges_private_identity_permissions_and_service_ownership(appliance):
    enroll.join(appliance.file)
    for p in (appliance.mesh/'fabric/device-ed25519.pem',appliance.mesh/'credentials.json'):
        assert stat.S_IMODE(p.stat().st_mode)==0o600
        assert any(item[0]==p for item in appliance.ownership)
    assert stat.S_IMODE(enroll._history_path().stat().st_mode)==0o600
    assert stat.S_IMODE(policy.STATE.stat().st_mode)==0o700
    assert not enroll._response_path().exists()


def test_status_is_redacted_and_fresh_node_id_is_stable(appliance):
    initial=enroll.status();assert initial['automatic_enrollment_allowed']
    assert initial['node_id']==policy.load()['node_id']
    enroll.join(appliance.file)
    raw=json.dumps(enroll.status())
    assert appliance.bundle['token'] not in raw
    assert appliance.bundle['cluster_key'] not in raw
    assert 'test-node-' not in raw
    assert enroll.status()['ever_enrolled']


@pytest.mark.parametrize('kind',['private-key','certificate','credentials','ca','environment','history','legacy'])
def test_any_existing_or_partial_enrollment_blocks_automatic_takeover(appliance,kind):
    if kind=='private-key':path=appliance.mesh/'fabric/device-ed25519.pem'
    elif kind=='certificate':path=appliance.mesh/'fabric/device.crt'
    elif kind=='credentials':path=appliance.mesh/'credentials.json'
    elif kind=='ca':path=enroll.CA
    elif kind=='history':path=enroll._history_path()
    elif kind=='legacy':path=enroll.LEGACY_STATE/'credentials.json'
    else:
        env=policy.read_env();env['AIM_COORDINATOR_URL']='https://offline.example:7845'
        policy.atomic(policy.ENV,''.join(f'{k}={v}\n' for k,v in env.items()),0o640);path=None
    if path:policy.atomic(path,{'state':'detached','ever_enrolled':True} if kind=='history' else 'retained-identity',0o600)
    before=path.read_bytes() if path else policy.ENV.read_bytes()
    assert not enroll.can_auto_enroll()
    with pytest.raises(ValueError,match='never-enrolled'):enroll.join(appliance.file,automatic=True)
    assert not appliance.requests
    assert (path.read_bytes() if path else policy.ENV.read_bytes())==before


def test_active_enrollment_rejects_manual_join_without_explicit_replace(appliance):
    enroll.join(appliance.file);old=(appliance.mesh/'credentials.json').read_bytes()
    with pytest.raises(ValueError,match='protected'):enroll.join(appliance.file)
    assert (appliance.mesh/'credentials.json').read_bytes()==old
    assert len(appliance.requests)==1


def test_lost_enrollment_reply_preserves_identity_and_disables_discovery(appliance,monkeypatch):
    monkeypatch.setattr(enroll,'request',lambda *a,**k:(_ for _ in ()).throw(TimeoutError('reply lost')))
    with pytest.raises(TimeoutError):enroll.join(appliance.file,automatic=True)
    assert (appliance.mesh/'fabric/device-ed25519.pem').is_file()
    assert not enroll.can_auto_enroll()
    assert json.loads(enroll._history_path().read_text())['state']=='response_unknown'


def test_local_commit_failure_can_resume_without_reconsuming_remote_token(appliance,monkeypatch):
    original=enroll._runtime_permissions;attempts=0
    def fail_once(root):
        nonlocal attempts
        attempts+=1
        if attempts==2:raise OSError('injected permission update failure')
        return original(root)
    monkeypatch.setattr(enroll,'_runtime_permissions',fail_once)
    with pytest.raises(OSError):enroll.join(appliance.file)
    assert enroll._response_path().is_file()
    result=enroll.resume()
    assert result['enrolled'] and policy.enrolled()
    assert len(appliance.requests)==1
    assert not enroll._response_path().exists()


def test_resume_migrates_hf18_root_home_credentials_without_changing_identity(appliance):
    enroll.join(appliance.file)
    old_id=enroll.status()['node_id'];old_key=(appliance.mesh/'fabric/device-ed25519.pem').read_bytes()
    appliance.mesh.rename(enroll.LEGACY_STATE.parent.mkdir(parents=True,exist_ok=True) or enroll.LEGACY_STATE)
    enroll._history_path().unlink()
    assert enroll.status()['state']=='legacy_recovery_required'
    result=enroll.resume()
    assert result['recovered_legacy_identity'] and result['node_id']==old_id
    assert (appliance.mesh/'fabric/device-ed25519.pem').read_bytes()==old_key
    assert enroll.LEGACY_STATE.is_dir()
    assert Path(result['recovery_directory']).is_dir()
    assert len(appliance.requests)==1


def test_ambiguous_canonical_and_legacy_identity_is_never_overwritten(appliance):
    enroll.join(appliance.file)
    appliance.mesh.rename(enroll.LEGACY_STATE.parent.mkdir(parents=True,exist_ok=True) or enroll.LEGACY_STATE)
    conflicting=appliance.mesh/'fabric/device-ed25519.pem';policy.atomic(conflicting,'other identity',0o600)
    with pytest.raises(ValueError,match='Both installed and legacy'):enroll.resume()
    assert conflicting.read_text()=='other identity'


def test_invalid_uploaded_bundle_does_not_detach_existing_worker(appliance):
    enroll.join(appliance.file);old=(appliance.mesh/'credentials.json').read_bytes()
    policy.atomic(appliance.file,{**appliance.bundle,'expires_at':0},0o600)
    before=list(appliance.events)
    with pytest.raises(ValueError,match='expired'):enroll.join(appliance.file,replace_existing=True,previous_coordinator_unreachable=True)
    assert appliance.events==before
    assert (appliance.mesh/'credentials.json').read_bytes()==old


def test_busy_worker_rejects_explicit_replacement_before_stopping_services(appliance,monkeypatch):
    enroll.join(appliance.file);old=(appliance.mesh/'credentials.json').read_bytes()
    monkeypatch.setattr(policy,'owner_busy',lambda:True);before=list(appliance.events)
    with pytest.raises(ValueError,match='Drain'):enroll.join(appliance.file,replace_existing=True,previous_coordinator_unreachable=True)
    assert all(event[0]=='is-active' for event in appliance.events[len(before):])
    assert (appliance.mesh/'credentials.json').read_bytes()==old


def test_explicit_unreachable_coordinator_replacement_preserves_backup(appliance):
    first=enroll.join(appliance.file);old_key=(appliance.mesh/'fabric/device-ed25519.pem').read_bytes()
    result=enroll.join(appliance.file,replace_existing=True,previous_coordinator_unreachable=True)
    assert result['enrolled'] and result['node_id']!=first['node_id']
    history=json.loads(enroll._history_path().read_text())
    backup=Path(history['recovery_directory'])
    assert (backup/'installed/fabric/device-ed25519.pem').read_bytes()==old_key
    assert history['previous_coordinator_unreachable'] and history['ever_enrolled']
    assert not enroll.can_auto_enroll()
    assert not policy.load()['draining']


def test_detach_does_not_reenable_automatic_discovery(appliance):
    enroll.join(appliance.file)
    result=enroll.detach(membership_revoked=True)
    assert result['detached']
    assert enroll.status()['state']=='detached'
    assert enroll.status()['ever_enrolled'] and not enroll.can_auto_enroll()
    assert not policy.enrolled()


def test_mismatched_issued_certificate_is_rejected_before_credentials_commit(appliance,monkeypatch):
    from aim_mesh.fabric_identity import DeviceIdentity
    other=DeviceIdentity(appliance.root/'other')
    def response(url,body,**kwargs):
        return {'node_id':body['node_id'],'node_key':'node-'+'x'*32,
            'fabric_certificate_pem':appliance.ca.issue_csr(other.csr_pem(body['node_id']),node_id=body['node_id']),
            'fabric_ca_pem':appliance.ca.ca_pem,
            'fabric_lease_public_key_pem':other.private_key.public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo).decode()}
    monkeypatch.setattr(enroll,'request',response)
    with pytest.raises(ValueError,match='does not match'):enroll.join(appliance.file)
    assert not (appliance.mesh/'credentials.json').exists()
    assert not policy.enrolled() and not enroll.can_auto_enroll()


@pytest.mark.parametrize('expires',[float('nan'),float('inf'),True,'2999999999',None])
def test_bundle_rejects_nonfinite_or_untyped_expiry(appliance,expires):
    policy.atomic(appliance.file,{**appliance.bundle,'expires_at':expires},0o600)
    with pytest.raises(ValueError,match='expired'):enroll.read_bundle(appliance.file)


def test_bundle_rejects_nonobject_and_symlink(appliance):
    policy.atomic(appliance.file,'[]',0o600)
    with pytest.raises(ValueError,match='JSON object'):enroll.read_bundle(appliance.file)
    alias=appliance.root/'bundle-link';alias.symlink_to(appliance.file)
    with pytest.raises(OSError):enroll.read_bundle(alias)


def test_activation_failure_reports_retained_credentials_and_is_resumable(appliance,monkeypatch):
    result=enroll.join(appliance.file)
    monkeypatch.setattr(enroll.subprocess,'run',lambda *a,**k:subprocess.CompletedProcess(a,1,'','injected service failure'))
    outcome=enroll.activate(result)
    assert outcome['enrolled'] and outcome['activation_required'] and not outcome['service_active']
    assert 'resume' in outcome['error'] and policy.enrolled()
    assert json.loads(enroll._history_path().read_text())['activation']=='failed'


def test_helper_dispatch_passes_installed_environment_to_enrollment(appliance,monkeypatch):
    helper=helper_module();helper.node_policy=policy;monkeypatch.setattr(helper,'require_root',lambda:None)
    calls=[]
    monkeypatch.setattr(helper.subprocess,'run',lambda args,**kwargs:calls.append((args,kwargs)) or subprocess.CompletedProcess(args,0))
    with pytest.raises(SystemExit) as exc:helper._dispatch(['enrollment','status'])
    assert exc.value.code==0
    assert calls[0][1]['env']['AIM_MESH_STATE_DIR']==str(appliance.mesh)


def test_worker_management_units_are_role_bound_without_compute_throttling(appliance):
    for unit in policy.WORKER_MANAGEMENT:
        assert policy.service_allowed(unit)
        guard=(policy.SYSTEMD/(unit+'.d')/'95-aim-os-role.conf').read_text()
        assert 'Slice=aim-os-compute.slice' not in guard
    assert policy.capabilities()['enrollment_portal']
    assert not policy.capabilities()['web_ui']
    orchestrator=policy.profile('orchestrator')
    assert not any(policy.service_allowed(unit,orchestrator) for unit in policy.WORKER_MANAGEMENT)


def test_even_empty_history_marker_prevents_automatic_reenrollment(appliance):
    policy.atomic(enroll._history_path(),{},0o600)
    result=enroll.status()
    assert result['ever_enrolled'] and not result['automatic_enrollment_allowed']


def test_enrollment_status_reports_actual_agent_service_state(appliance):
    enroll.join(appliance.file)
    assert enroll.status()['activation_required'] and not enroll.status()['service_active']
    appliance.statuses['aim-mesh-agent.service']=True
    assert enroll.status()['service_active'] and not enroll.status()['activation_required']


def test_successful_activation_uses_existing_identity_and_never_reenrolls(appliance,monkeypatch):
    result=enroll.join(appliance.file);calls=[]
    def activate(args,**kwargs):
        calls.append(args)
        appliance.statuses['aim-mesh-agent.service']=True
        return subprocess.CompletedProcess(args,0,'{}','')
    monkeypatch.setattr(enroll.subprocess,'run',activate)
    outcome=enroll.activate(result)
    assert outcome['service_active'] and not outcome['activation_required']
    assert calls==[[enroll.HELPER,'unit','prepare-profile','collaborator'],[enroll.HELPER,'unit','convert','worker']]
    assert len(appliance.requests)==1 and outcome['node_id']==result['node_id']


def test_worker_unit_uses_canonical_identity_root_and_tls(appliance,monkeypatch):
    enroll.join(appliance.file)
    helper=helper_module();helper.node_policy=policy;captured=[]
    monkeypatch.setattr(helper,'_ensure_service_runtime_roots',lambda:None)
    monkeypatch.setattr(helper,'aim_env',policy.read_env)
    monkeypatch.setattr(helper,'_set_env_key',lambda *a:None)
    monkeypatch.setattr(helper,'_atomic_text',lambda path,text,**kwargs:captured.append(text))
    helper._write_worker_unit(appliance.bundle['coordinator'])
    assert len(captured)==1
    assert 'User=aimmesh' in captured[0]
    assert '--ssl-cert-reqs 2' in captured[0]
    assert str(appliance.mesh/'fabric/device-ed25519.pem') in captured[0]
    assert 'ReadWritePaths='+str(appliance.mesh) in captured[0]


def test_service_status_timeout_remains_unknown_and_preserves_identity(appliance,monkeypatch):
    enroll.join(appliance.file)
    monkeypatch.setattr(policy,'ctl',lambda *a,**k:(_ for _ in ()).throw(subprocess.TimeoutExpired('systemctl',3)))
    status=enroll.status()
    assert status['enrolled'] and status['service_active'] is None
    assert status['service_status']=='unknown' and status['activation_required']
    assert policy.active('aim-mesh-agent.service') is False


def test_pre_hf19_detach_recovery_directory_also_protects_history(appliance):
    (policy.STATE/'detached-old-version').mkdir()
    state=enroll.status()
    assert state['ever_enrolled'] and state['state']=='detached'
    assert not state['automatic_enrollment_allowed']
