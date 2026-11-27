import os, subprocess, sys, tempfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]/'hotfixes/HF21-AudioCpp'
BASE=ROOT/'original'

def test_install_check_apply_rollback_roles(tmp_path):
    for role, modules in [('coordinator',['cluster_fabric_v06.py','central_services_v05.py']),('worker',['node_control_v05.py'])]:
        env=tmp_path/role; env.mkdir()
        target=env/'aim_mesh';target.mkdir();backups=env/'backups';unit=env/'aim-os-audio-cpp.service'
        for module in modules:(target/module).write_bytes((BASE/module).read_bytes())
        stub=env/'systemctl'; stub.write_text('#!/bin/sh\nexit 0\n'); stub.chmod(0o755)
        installer=env/'Apply-HF21-Audio.sh'
        raw=(ROOT/'Apply-HF21-Audio.sh').read_text()
        raw=raw.replace('TARGET=/opt/aim-mesh/.venv/lib/python3.13/site-packages/aim_mesh',f'TARGET={target}')
        raw=raw.replace('PYTHON=/opt/aim-mesh/.venv/bin/python',f'PYTHON={sys.executable}')
        raw=raw.replace('BACKUPS=/var/lib/aim-os/hf21-audio-backups',f'BACKUPS={backups}')
        raw=raw.replace('UNIT=/etc/systemd/system/aim-os-audio-cpp.service',f'UNIT={unit}')
        raw=raw.replace('HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"',f'HERE={ROOT}')
        installer.write_text(raw);installer.chmod(0o755)
        environ={**os.environ,'PATH':str(env)+':'+os.environ['PATH']}
        def run(*args):return subprocess.run(['bash',str(installer),*args],text=True,capture_output=True,env=environ)
        check=run('--check','--'+role)
        assert check.returncode==0,check.stderr
        assert not (target/'audio_bridge_v21.py').exists()
        result=run('--apply','--'+role)
        assert result.returncode==0,result.stderr
        assert (target/'audio_bridge_v21.py').exists()
        for module in modules:assert (target/module).read_bytes()!=(BASE/module).read_bytes()
        saved=list(backups.iterdir());assert len(saved)==1
        assert (unit.exists()) == (role=='worker')
        rollback=run('--rollback',str(saved[0]));assert rollback.returncode==0,rollback.stderr
        for module in modules:assert (target/module).read_bytes()==(BASE/module).read_bytes()
        assert not (target/'audio_bridge_v21.py').exists()
        assert not unit.exists()
