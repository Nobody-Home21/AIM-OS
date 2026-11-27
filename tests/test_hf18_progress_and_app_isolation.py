"""HF18 regression tests: no root, VM, docker, hardware or network access."""
from __future__ import annotations
import base64
import importlib.machinery
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from aim_mesh import librechat_v63 as libre
from test_bootstrap_status_hf17 import run_case

ROOT=Path(__file__).resolve().parents[1]


def helper_module():
    source=ROOT/'core/aim-os-v05/bin/aim-os-node-helper-v05'
    loader=importlib.machinery.SourceFileLoader('hf18_agent_helper',str(source))
    spec=importlib.util.spec_from_loader(loader.name,loader)
    mod=importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_status_formats_independent_fields_and_displays_deferred_work(tmp_path):
    state=tmp_path/'state'
    state.mkdir()
    (state/'control-center.ready').write_text('http://192.0.2.1:7800/control\n')
    (state/'iso-bootstrap-v45.progress').write_text('2026-11-14T00:00:00|checking-control-center-readiness|Waiting for local HTTP readiness\n')
    (state/'slim-local-bootstrap.status').write_text('hardware-installing\n')
    (state/'optional-baseline.progress').write_text('2026-11-14T00:00:05|Installing optional hardware packages\n')
    output=run_case(tmp_path, '200')
    assert 'Control Center       : http://192.0.2.1:7800/control\nAIM payload integrity : OK' not in output
    assert 'Control Center       : http://192.0.2.1:7800/control\n' in output
    assert 'AIM payload integrity : OK' in output
    assert 'Post-install phase   : checking-control-center-readiness' in output
    assert 'Optional baseline    : hardware-installing' in output
    assert 'Baseline activity    : Installing optional hardware packages' in output
    assert 'Full local baseline  : pending' in output


def test_firstboot_has_nonfabricated_stage_and_heartbeat_without_leaking_install_args():
    source=(ROOT/'linux-builder/installer/aim-os-firstboot.sh').read_text()
    assert 'while sleep 25;' in source
    assert 'PROGRESS_PID' in source and 'trap stop_progress_heartbeat EXIT' in source
    assert 'checking-control-center-readiness' in source
    assert 'state complete \'Core ready; optional hardware/baseline installation continues' in source
    assert 'rm -f /etc/issue.d/88-aim-os-install-progress.issue' in source
    assert 'printf \'%s|%s|%s\\n\'' in source
    assert 'elapsed_seconds=$elapsed' in source
    assert 'percent=' not in source[source.index('PROGRESS_FILE='):source.index('ensure_apt_sources()')]


def test_optional_baseline_has_live_progress_and_no_fake_complete_marker():
    update=(ROOT/'linux-builder/installer/aim-os-update.sh').read_text()
    installer=(ROOT/'linux-builder/installer/install-slim-base.sh').read_text()
    assert 'while sleep 30;' in update
    assert 'baseline still pending' in update.lower()
    assert 'hardware-installing' not in update  # stage owned by actual package installer
    assert 'printf \'%s\\n\' "$name-installing" > "$STATUS_FILE"' in installer
    assert "'network-firmware-detection' > \"$STATUS_FILE\"" in installer
    assert 'if [ "$pending" -eq 0 ]; then' in installer


def test_iso_staging_explicitly_excludes_first_boot_and_uses_six_ordered_steps():
    source=(ROOT/'linux-builder/installer/late.sh').read_text()
    assert 'ISO payload staging [$1/6]' in source
    for n in range(1,7):
        assert f'stage {n} ' in source
    assert 'AIM OS installation is NOT finished' in source
    assert 'AIM OS: the ISO installer only stages the OS' in source
    assert 'WARNING: update-grub returned an error' in source
    preseed=(ROOT/'linux-builder/installer/preseed-early.sh').read_text()
    assert 'hardware detection, firmware scan, disk setup' in preseed


def test_consumer_reconcile_permissions_do_not_poison_other_app_status(tmp_path,monkeypatch,capsys):
    helper=helper_module()
    agent=tmp_path/'agents'
    (agent/'.openclaw').mkdir(parents=True)
    (agent/'hermes').mkdir()
    private_openclaw=agent/'.openclaw/openclaw.json'
    private_hermes=agent/'hermes/config.yaml'
    private_openclaw.write_text('"SECRET_OPENCLAW"')
    private_hermes.write_text('SECRET_HERMES')
    monkeypatch.setattr(helper,'AGENT_ROOT',agent)
    monkeypatch.setattr(helper,'MODEL_ROOT',tmp_path/'models')
    monkeypatch.setattr(helper,'ACTIVE_MODELS_PATH',tmp_path/'models/active.json')
    monkeypatch.setattr(helper,'CONSUMER_SYNC_PATH',tmp_path/'sync.json')
    monkeypatch.setattr(helper,'require_role',lambda *a,**k:None)
    monkeypatch.setattr(helper,'_normalize_openwebui_to_broker',lambda:{})
    monkeypatch.setattr(helper,'_service_active',lambda *a,**k:False)
    monkeypatch.setattr(helper,'run',lambda *a,**k:None)
    monkeypatch.setattr(helper.shutil,'which',lambda n:'/bin/'+n if n in {'hermes','openclaw'} else None)
    monkeypatch.setattr(libre,'sync',lambda run: {'installed':False})
    orig=Path.read_text
    def private(self,*args,**kwargs):
        if self in {private_openclaw,private_hermes}:
            raise PermissionError(13,'Permission denied',str(self))
        return orig(self,*args,**kwargs)
    monkeypatch.setattr(Path,'read_text',private)
    payload=base64.b64encode(json.dumps({'active':[],'removed':{}}).encode()).decode()
    helper.sync_model_consumers(payload)
    report=json.loads((tmp_path/'sync.json').read_text())
    for agent_id in ('openclaw','hermes'):
        assert report[agent_id]['installed']
        assert report[agent_id]['needs_model_reselection']
        assert 'PermissionError' in report[agent_id]['configuration_error']
    output=capsys.readouterr().out
    assert 'SECRET_OPENCLAW' not in output and 'SECRET_HERMES' not in output


def test_librechat_unreadable_receipt_and_compose_returns_degraded_not_exception(tmp_path,monkeypatch):
    root=tmp_path/'librechat';root.mkdir()
    monkeypatch.setattr(libre,'ROOT',root)
    manifest=root/'manifest.installed.json'
    manifest.write_text('sensitive')
    compose=root/'compose.json'
    compose.write_text('{}')
    original_read=Path.read_text
    original_file=Path.is_file
    def denied_read(self,*a,**k):
        if self==manifest:raise PermissionError(13,'Permission denied',str(manifest))
        return original_read(self,*a,**k)
    def denied_is_file(self,*a,**k):
        if self==compose:raise PermissionError(13,'Permission denied',str(compose))
        return original_file(self,*a,**k)
    monkeypatch.setattr(Path,'read_text',denied_read)
    monkeypatch.setattr(Path,'is_file',denied_is_file)
    result=libre.status()
    assert not result['running'] and not result['installed']
    assert 'configuration metadata unavailable' in result['error']
    assert str(root) not in result['error']


def test_model_scrub_write_denied_is_per_agent_and_not_falsely_marked_complete(tmp_path,monkeypatch,capsys):
    helper=helper_module()
    agent=tmp_path/'agents'
    (agent/'.openclaw').mkdir(parents=True)
    (agent/'hermes').mkdir()
    openclaw=agent/'.openclaw/openclaw.json'
    hermes=agent/'hermes/config.yaml'
    openclaw.write_text(json.dumps({'model':'dead-local-model'}))
    hermes.write_text('model: dead-local-model\n')
    monkeypatch.setattr(helper,'AGENT_ROOT',agent)
    monkeypatch.setattr(helper,'MODEL_ROOT',tmp_path/'models')
    monkeypatch.setattr(helper,'ACTIVE_MODELS_PATH',tmp_path/'models/active.json')
    monkeypatch.setattr(helper,'CONSUMER_SYNC_PATH',tmp_path/'sync.json')
    monkeypatch.setattr(helper,'require_role',lambda *a,**k:None)
    monkeypatch.setattr(helper,'_normalize_openwebui_to_broker',lambda:{})
    monkeypatch.setattr(helper,'_service_active',lambda *a,**k:False)
    monkeypatch.setattr(helper,'run',lambda *a,**k:None)
    monkeypatch.setattr(helper.shutil,'which',lambda n:'/bin/'+n if n in {'hermes','openclaw'} else None)
    monkeypatch.setattr(libre,'sync',lambda run: {'installed':False})
    original_atomic=helper._atomic_text
    def deny_agent_writes(path,*args,**kwargs):
        if path in {openclaw,hermes}:
            raise PermissionError(13,'Permission denied')
        return original_atomic(path,*args,**kwargs)
    monkeypatch.setattr(helper,'_atomic_text',deny_agent_writes)
    payload=base64.b64encode(json.dumps({'active':[],'removed':{'name':'dead-local-model'}}).encode()).decode()
    helper.sync_model_consumers(payload)
    report=json.loads((tmp_path/'sync.json').read_text())
    for app in ('openclaw','hermes'):
        assert report[app]['installed']
        assert report[app]['deleted_references_scrubbed']==0
        assert report[app]['needs_model_reselection']
        assert 'PermissionError' in report[app]['configuration_error']
    assert 'dead-local-model' in openclaw.read_text()
    assert 'dead-local-model' in hermes.read_text()
    assert 'Permission denied' not in capsys.readouterr().out
