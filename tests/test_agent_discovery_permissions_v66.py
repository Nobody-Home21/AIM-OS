"""Regression gates for private OpenClaw/Hermes status and installation isolation."""
import os
import importlib.machinery
import importlib.util
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
from aim_mesh import central_services_v05 as central

ROOT = Path(__file__).resolve().parents[1]


def load_helper():
    source = ROOT / 'core/aim-os-v05/bin/aim-os-node-helper-v05'
    loader = importlib.machinery.SourceFileLoader('agent_v66_helper', str(source))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def test_agent_config_missing_present_private_and_nonregular(tmp_path, monkeypatch):
    file = tmp_path / 'config.json'
    assert central._agent_config_metadata(file) == (False, None)
    file.write_text('{"do_not_read": "private"}')
    assert central._agent_config_metadata(file) == (True, None)
    file.unlink()
    file.mkdir()
    assert central._agent_config_metadata(file)[0] is None

    original = Path.stat
    def deny(self, *args, **kwargs):
        if self == file:
            raise PermissionError(13, 'Permission denied', str(file))
        return original(self, *args, **kwargs)
    monkeypatch.setattr(Path, 'stat', deny)
    present, error = central._agent_config_metadata(file)
    assert present is None
    assert 'PermissionError' in error
    assert str(file) not in error


def test_other_agent_private_config_cannot_fail_hermes_install_job(tmp_path, monkeypatch):
    agent_root = tmp_path / 'agents'
    (agent_root / '.openclaw').mkdir(parents=True)
    (agent_root / 'hermes').mkdir(parents=True)
    (agent_root / 'hermes/config.yaml').write_text('model: fixture')
    hidden = agent_root / '.openclaw/openclaw.json'
    hidden.write_text('{"sensitive": "not-for-coordinator"}')
    monkeypatch.setattr(central, 'AGENT_ROOT', agent_root)
    original_stat = Path.stat
    def deny(self, *a, **k):
        if self == hidden:
            raise PermissionError(13, 'Permission denied', str(hidden))
        return original_stat(self, *a, **k)
    monkeypatch.setattr(Path, 'stat', deny)
    monkeypatch.setattr(central.shutil, 'which', lambda name: '/usr/local/bin/' + name if name in {'openclaw', 'hermes'} else None)
    monkeypatch.setattr(central, '_command_version', lambda command: 'fixture')
    monkeypatch.setattr(central, '_service_active', lambda name: False)
    monkeypatch.setattr(central.librechat_v63, 'status', lambda: {'installed': False})
    monkeypatch.setattr(central, 'consumer_sync_status', lambda: {})
    rows = central.interface_agent_status()
    openclaw = next(x for x in rows if x['id'] == 'openclaw')
    hermes = next(x for x in rows if x['id'] == 'hermes')
    assert openclaw['installed'] is True
    assert openclaw['requires_setup'] is False
    assert openclaw['setup_status'] == 'unknown'
    assert 'PermissionError' in openclaw['discovery_error']
    assert hermes['installed'] is True
    assert hermes['requires_setup'] is False
    assert hermes['setup_status'] == 'complete'
    assert 'not-for-coordinator' not in str(rows)

    class Jobs:
        def create(self, *args): return {'id': 'job'}
        def update(self, *args, **kwargs): pass
        def background(self, job, work): self.work = work
    jobs = Jobs()
    monkeypatch.setattr(central, '_run_stream', lambda *args, **kwargs: {'exit_code': 0})
    service = SimpleNamespace(jobs=jobs)
    central.CentralServices.interface_agent_action(service, 'hermes', 'install')
    result = jobs.work('job')
    assert result['component']['id'] == 'hermes'
    assert result['component']['installed'] is True


def test_ensure_agent_user_does_not_recursively_chown_unrelated_config(tmp_path, monkeypatch):
    helper = load_helper()
    monkeypatch.setattr(helper, 'AGENT_ROOT', tmp_path/'agents')
    monkeypatch.setattr(helper, 'ensure_system_user', lambda *args: None)
    calls = []
    monkeypatch.setattr(helper, 'run', lambda args, **kwargs: calls.append(args))
    helper.ensure_agent_user()
    chowns = [x for x in calls if x and x[0] == 'chown']
    assert chowns
    assert all('-R' not in x for x in chowns)
    assert str(helper.AGENT_ROOT) in chowns[0]
    assert (helper.AGENT_ROOT/'hermes').exists()
