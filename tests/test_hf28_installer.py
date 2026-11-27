"""HF28 guarded installer check/apply/rollback with an isolated filesystem."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

import pytest

ROOT=Path(__file__).resolve().parents[1]
HOTFIX=ROOT/'hotfixes/HF28-Scoped-Capabilities'
HF27WEB=ROOT/'core/aim-os-v05/py/web_mcp_v27.py'

@pytest.fixture
def stage(tmp_path):
    if os.geteuid()!=0:pytest.skip('Installer test requires an isolated root runner')
    repo=tmp_path/'HF28-Scoped-Capabilities'
    shutil.copytree(HOTFIX,repo)
    dest=tmp_path/'installed'
    unit=tmp_path/'systemd/aim-os-capabilities-mcp.service'
    data=tmp_path/'var/capabilities'
    config=tmp_path/'etc/capabilities'
    state=tmp_path/'backup'
    venv=tmp_path/'cap-venv'
    dest.mkdir(parents=True)
    (dest/'web_mcp_v27.py').write_bytes(HF27WEB.read_bytes())
    script=repo/'Apply-HF28-Capabilities.sh'
    source=script.read_text()
    for old,new in (
        ('DEST=/usr/local/lib/aim-os','DEST='+str(dest)),
        ('UNIT=/etc/systemd/system/aim-os-capabilities-mcp.service','UNIT='+str(unit)),
        ('STATE=/var/lib/aim-os/hf28-capability-backups','STATE='+str(state)),
        ('DATA=/var/lib/aim-os/capabilities','DATA='+str(data)),
        ('CONFIG=/etc/aim-os/capabilities','CONFIG='+str(config)),
        ('VENV=/opt/aim-os/extensions/cap-venv','VENV='+str(venv)),
    ):
        assert old in source
        source=source.replace(old,new,1)
    script.write_text(source)
    binpath=tmp_path/'fake-bin';binpath.mkdir()
    fake=binpath/'systemctl';fake.write_text('#!/bin/sh\nexit 0\n');fake.chmod(0o755)
    env={**os.environ,'PATH':str(binpath)+':'+os.environ['PATH']}
    return repo,dest,unit,state,env

def run(stage,*args):
    repo,*_,env=stage
    return subprocess.run(['bash',str(repo/'Apply-HF28-Capabilities.sh'),*args,'--coordinator'],
                          capture_output=True,text=True,env=env,timeout=30)

def test_check_apply_idempotent_rollback(stage):
    repo,dest,unit,state,_=stage
    before={p.name:p.read_bytes() for p in dest.iterdir()}
    check=run(stage,'--check');assert check.returncode==0,check.stderr
    assert not unit.exists()
    first=run(stage,'--apply');assert first.returncode==0,first.stderr
    assert unit.exists()
    assert all((dest/p).exists() for p in ['capability_core_v28.py','capability_mcp_v28.py','capability_admin_v28.py'])
    second=run(stage,'--check');assert second.returncode==0,second.stderr
    backups=list(state.iterdir());assert len(backups)==1
    rollback=run(stage,'--rollback',str(backups[0]));assert rollback.returncode==0,rollback.stderr
    assert not unit.exists()
    assert sorted(p.name for p in dest.iterdir())==sorted(before)
    assert (dest/'web_mcp_v27.py').read_bytes()==before['web_mcp_v27.py']

def test_unknown_hf27_baseline_refused(stage):
    _,dest,_,_,_=stage
    (dest/'web_mcp_v27.py').write_text('unknown-modification')
    attempt=run(stage,'--apply')
    assert attempt.returncode!=0 and 'baseline unexpected' in attempt.stderr
    assert not (dest/'capability_core_v28.py').exists()

def test_corrupted_hotfix_payload_refused(stage):
    repo,dest,unit,_,_=stage
    (repo/'files/capability_core_v28.py').write_text('# maliciously modified\n')
    attempt=run(stage,'--apply')
    assert attempt.returncode!=0 and not unit.exists()
    assert not (dest/'capability_core_v28.py').exists()

def test_unknown_existing_hf28_refused(stage):
    _,dest,unit,_,_=stage
    (dest/'capability_core_v28.py').write_text('unknown code')
    attempt=run(stage,'--apply')
    assert attempt.returncode!=0
    assert not unit.exists()
