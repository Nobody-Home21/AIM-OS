"""Run the actual Windows guest enrollment preflight against private path fixtures.

The extracted shell function cannot install packages, contact a coordinator or
change services. Its path arguments let these checks exercise live shell behavior
without a Windows host, a VM or root privileges.
"""
from __future__ import annotations
import subprocess
from pathlib import Path

import pytest

ROOT=Path(__file__).resolve().parents[1]
SOURCE=ROOT/'installers/windows-vm/provision-windows-vm.sh'


@pytest.fixture
def paths(tmp_path):
    return {'env':tmp_path/'etc/aim.env','default':tmp_path/'var/mesh',
            'legacy':tmp_path/'root/.aim-mesh','history':tmp_path/'roles/enrollment-history.json',
            'trust':tmp_path/'etc/coordinator-ca.crt'}


def write(path,text='retained credential'):
    path.parent.mkdir(parents=True,exist_ok=True);path.write_text(text)


def run_preflight(paths):
    source=SOURCE.read_text()
    script=source.split('# HF19_WORKER_ENROLLMENT_PREFLIGHT_BEGIN\n',1)[1].split('# HF19_WORKER_ENROLLMENT_PREFLIGHT_END',1)[0]
    return subprocess.run(['bash','-c','set -Eeuo pipefail\n'+script+'\nassert_fresh_worker_enrollment "$@"',
        'preflight',*[str(paths[k]) for k in ('env','default','legacy','history','trust')]],
        capture_output=True,text=True,timeout=5)


def test_pristine_worker_preflight_permits_first_enrollment_without_writes(paths):
    result=run_preflight(paths)
    assert result.returncode==0 and result.stdout=='' and result.stderr==''
    assert not any(path.exists() for path in paths.values())


@pytest.mark.parametrize('where,relative',[
    ('default','credentials.json'),('default','fabric/device-ed25519.pem'),
    ('default','fabric/device.crt'),('default','fabric/cluster-ca.crt'),
    ('default','fabric/lease-signing-public.pem'),('legacy','credentials.json'),
    ('legacy','fabric/device-ed25519.pem'),('legacy','fabric/ca'),
])
def test_existing_and_partial_identity_refuses_bootstrap_without_mutation(paths,where,relative):
    evidence=paths[where]/relative;write(evidence)
    before=evidence.read_bytes()
    result=run_preflight(paths)
    assert result.returncode==2
    assert 'worker enrollment portal' in result.stderr
    assert 'Repair-HF19-Enrollment.sh inside the guest' in result.stderr
    assert evidence.read_bytes()==before


@pytest.mark.parametrize('key',['history','trust'])
def test_history_or_pinned_ca_blocks_even_without_current_fabric(paths,key):
    write(paths[key],'')
    assert run_preflight(paths).returncode==2
    assert paths[key].read_bytes()==b''


def test_legacy_detach_backup_blocks_even_when_history_marker_did_not_exist(paths):
    backup=paths['history'].parent/'detached-older-release'
    backup.mkdir(parents=True)
    assert run_preflight(paths).returncode==2
    assert backup.is_dir()


def test_installed_custom_state_directory_is_inspected(paths,tmp_path):
    custom=tmp_path/'custom-mesh'
    write(paths['env'],'AIM_MESH_STATE_DIR="'+str(custom)+'"\n')
    write(custom/'credentials.json')
    assert run_preflight(paths).returncode==2
    assert (custom/'credentials.json').read_text()=='retained credential'


def test_broken_credential_symlink_is_protected(paths):
    paths['default'].mkdir(parents=True)
    link=paths['default']/'credentials.json';link.symlink_to(paths['default']/'lost.json')
    assert run_preflight(paths).returncode==2
    assert link.is_symlink()


def test_existing_coordinator_binding_blocks_a_missing_credential_set(paths):
    write(paths['env'],'AIM_COORDINATOR_URL=https://unresponsive.example:7845\n')
    before=paths['env'].read_bytes()
    assert run_preflight(paths).returncode==2
    assert paths['env'].read_bytes()==before


def test_environment_is_data_and_cannot_execute_shell_substitution(paths,tmp_path):
    marker=tmp_path/'should-never-exist'
    write(paths['env'],'AIM_MESH_STATE_DIR=$(touch '+str(marker)+')\n')
    assert run_preflight(paths).returncode==2
    assert not marker.exists()


def test_plain_node_identity_and_empty_fabric_directory_allow_first_enrollment(paths):
    write(paths['default']/'node.json','{"node_id":"first-node"}')
    (paths['default']/'fabric').mkdir()
    assert run_preflight(paths).returncode==0


def test_preflight_runs_before_package_mutation_and_legacy_core_enrollment():
    source=SOURCE.read_text()
    invocation=source.index('if [[ "$ROLE" == worker ]] && ! assert_fresh_worker_enrollment; then')
    main=source.index('case "$ROLE" in coordinator|worker)')
    assert main<invocation<source.index('\nensure_host_dependencies',main)
    assert invocation<source.index('\nwait_for_tcp "$COORDINATOR_HOST"',main)
    assert invocation<source.index('\nrun_core_provisioner --mode worker',main)


def test_both_guest_roles_start_enrollment_services_before_success_marker():
    source=SOURCE.read_text()
    coordinator=source.index('/usr/local/lib/aim-os/enrollment_setup_hf19.py orchestrator --start')
    worker=source.index('/usr/local/lib/aim-os/enrollment_setup_hf19.py collaborator --start')
    assert coordinator<source.index("log 'AIM_OS_V081_COORDINATOR_OK'")
    assert worker<source.index('log "AIM_OS_V081_WORKER_OK')
