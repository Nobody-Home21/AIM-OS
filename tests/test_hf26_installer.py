"""Exercise guarded HF26 deployment in a disposable fake filesystem."""
from __future__ import annotations
import os,shutil,subprocess,sys
from pathlib import Path
import pytest

ROOT=Path(__file__).resolve().parents[1]
HOTFIX=ROOT/'hotfixes/HF26-Surgical-Sanity'
BASE=HOTFIX/'original'

@pytest.fixture(params=['worker','coordinator'])
def fake_node(tmp_path,request):
    mode=request.param
    fake=tmp_path/'install';fake.mkdir()
    module=fake/'pythonlib/aim_mesh';module.mkdir(parents=True)
    (module/'__init__.py').write_text('')
    stream=module/'streaming_v56.py';shutil.copy2(BASE/'py/streaming_v56.py',stream)
    helper=fake/'aim-os-node-helper-v05';shutil.copy2(BASE/'bin/aim-os-node-helper-v05',helper)
    script=fake/'hotfix/Apply-HF26-Sanity.sh';script.parent.mkdir()
    shutil.copytree(HOTFIX/'bin',script.parent/'bin')
    shutil.copytree(HOTFIX/'py',script.parent/'py')
    shutil.copytree(HOTFIX/'patches',script.parent/'patches')
    text=(HOTFIX/'Apply-HF26-Sanity.sh').read_text()
    text=text.replace('/opt/aim-mesh/.venv/bin/python',sys.executable)
    text=text.replace('/usr/local/sbin/aim-os-node-helper-v05',str(helper))
    text=text.replace('/var/lib/aim-os/hf26-sanity-backups',str(fake/'backups'))
    script.write_text(text);script.chmod(0o755)
    cmds=fake/'fakebin';cmds.mkdir()
    systemctl=cmds/'systemctl';systemctl.write_text('#!/bin/sh\nexit 3\n');systemctl.chmod(0o755)
    env={**os.environ,'PYTHONPATH':str(fake/'pythonlib'),'PATH':str(cmds)+':'+os.environ['PATH']}
    return mode,script,stream,helper,env,fake

def run(fake_node,action,*args):
    role,script,stream,helper,env,fake=fake_node
    return subprocess.run(['bash',str(script),action,*args,'--'+role],text=True,stderr=subprocess.PIPE,stdout=subprocess.PIPE,env=env)

def test_check_apply_idempotent_rollback(fake_node):
    mode,script,stream,helper,env,fake=fake_node
    before=stream.read_bytes();old_helper=helper.read_bytes()
    check=run(fake_node,'--check'); assert check.returncode==0,(check.stdout,check.stderr)
    apply=run(fake_node,'--apply'); assert apply.returncode==0,(apply.stdout,apply.stderr)
    assert stream.read_bytes()==(HOTFIX/'py/streaming_v56.py').read_bytes()
    if mode=='coordinator':assert helper.read_bytes()==(HOTFIX/'bin/aim-os-node-helper-v05').read_bytes()
    else:assert helper.read_bytes()==old_helper
    again=run(fake_node,'--apply');assert again.returncode==0,(again.stdout,again.stderr)
    backups=list((fake/'backups').iterdir());assert len(backups)==1
    rollback=run(fake_node,'--rollback',str(backups[0]));assert rollback.returncode==0,(rollback.stdout,rollback.stderr)
    assert stream.read_bytes()==before
    assert helper.read_bytes()==old_helper

def test_unknown_installed_version_rejected_without_changes(fake_node):
    mode,script,stream,helper,env,fake=fake_node
    stream.write_bytes(b'unrecognized module\n')
    result=run(fake_node,'--check')
    assert result.returncode!=0 and 'unexpected checksum' in result.stderr
    assert not (fake/'backups').exists()

def test_corrupted_release_rejected(fake_node):
    mode,script,stream,helper,env,fake=fake_node
    (script.parent/'py/streaming_v56.py').write_text('corrupt')
    result=run(fake_node,'--apply')
    assert result.returncode!=0 and 'payload checksum mismatch' in result.stderr
    assert not (fake/'backups').exists()
