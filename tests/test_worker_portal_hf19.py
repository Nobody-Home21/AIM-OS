"""Exercise the real portal HTTP boundary, upload safeguards and service staging."""
import socket
import ssl
import subprocess
import threading
from pathlib import Path

import httpx
import pytest
from aim_mesh import worker_portal_hf19 as portal, enrollment_setup_hf19 as setup
from test_v59 import root_owned_fixture_files

KEY = 'x' * 43


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setattr(portal, 'portal_status', lambda: {
        'state': 'new', 'node_id': 'a' * 32, 'automatic_enrollment_allowed': True,
        'pairing_code': 'A' * 26, 'discovery': {'state': 'pending'}})
    instance = portal.Server(('127.0.0.1', 0), portal.Handler, KEY)
    thread = threading.Thread(target=instance.serve_forever, daemon=True)
    thread.start()
    with httpx.Client(base_url='http://127.0.0.1:' + str(instance.server_port),
                      trust_env=False, timeout=5) as client:
        yield client, instance
    instance.shutdown()
    instance.server_close()
    thread.join(5)


def auth():
    return {'Authorization': 'Bearer ' + KEY}


def test_static_page_is_public_but_pairing_and_membership_are_private(server):
    client, _ = server
    page = client.get('/')
    assert page.status_code == 200 and 'Worker enrollment' in page.text
    assert 'A' * 26 not in page.text and KEY not in page.text
    assert client.get('/api/status').status_code == 401
    assert client.get('/api/status?key=' + KEY).status_code == 404
    result = client.get('/api/status', headers=auth())
    assert result.status_code == 200 and result.json()['pairing_code'] == 'A' * 26
    assert result.headers['cache-control'] == 'no-store'
    assert "frame-ancestors 'none'" in result.headers['content-security-policy']
    assert 'access-control-allow-origin' not in result.headers


def test_portal_does_not_expose_general_shell_or_file_routes(server):
    client, _ = server
    for path in ['/etc/passwd', '/../etc/passwd', '/api/exec', '/api/upload/../../file']:
        assert client.get(path, headers=auth()).status_code == 404
    assert client.post('/api/exec', headers=auth(), json={'command': 'id'}).status_code == 404


def test_cross_origin_and_form_post_cannot_change_enrollment(server):
    client, _ = server
    assert client.post('/api/resume', headers={**auth(), 'Origin': 'https://attacker.invalid'}, json={}).status_code == 403
    assert client.post('/api/resume', headers=auth(), data={'x': 'y'}).status_code == 415
    assert client.post('/api/resume', headers=auth(), json=[]).status_code == 409


def test_invalid_key_requests_are_rate_limited(server):
    client, _ = server
    for _ in range(10):
        assert client.get('/api/status').status_code == 401
    assert client.get('/api/status').status_code == 429


def test_request_size_checked_before_body_read(server):
    client, _ = server
    result = client.post('/api/enroll', headers=auth(), json={'bundle': 'x' * (portal.MAX_BODY + 1)})
    assert result.status_code == 413


def test_concurrent_mutation_returns_busy_without_duplicate_action(server):
    client, _ = server
    with portal.ACTION_LOCK:
        result = client.post('/api/resume', headers=auth(), json={})
    assert result.status_code == 409 and 'already running' in result.json()['error']


def test_known_membership_cannot_trigger_discovery_actions(server, monkeypatch):
    client, _ = server
    monkeypatch.setattr(portal.enrollment, 'status', lambda: {'automatic_enrollment_allowed': False})
    monkeypatch.setattr(portal.discovery, 'run_once', lambda **kw: pytest.fail('must not discover'))
    for path in ['/api/discovery/check', '/api/discovery/reset', '/api/discovery/select']:
        result = client.post(path, headers=auth(), json={'url': 'http://192.0.2.1:7800'})
        assert result.status_code == 409 and 'history' in result.json()['error']


def test_resume_uses_only_fixed_helper_command(server, monkeypatch):
    client, _ = server
    calls = []
    monkeypatch.setattr(portal, 'helper', lambda *args: calls.append(args) or {'enrolled': True})
    result = client.post('/api/resume', headers=auth(), json={'path': '/untrusted', 'command': 'ignored'})
    assert result.status_code == 200 and calls == [('resume',)]


@pytest.fixture
def upload(tmp_path, monkeypatch, root_owned_fixture_files):
    monkeypatch.setattr(portal, 'ROOT', tmp_path / 'portal')
    calls = []
    monkeypatch.setattr(portal.enrollment, 'status', lambda: {
        'state': 'new', 'automatic_enrollment_allowed': True, 'node_id': 'a' * 32})
    monkeypatch.setattr(portal.enrollment, 'read_bundle', lambda path: calls.append(('validate', Path(path).read_bytes())))
    monkeypatch.setattr(portal, 'helper', lambda *args: calls.append(args) or {'enrolled': True})
    return calls


def test_uploaded_file_is_private_ephemeral_and_path_never_comes_from_client(upload):
    portal.upload({'bundle': {'schema': 'fixture'}, 'path': '/etc/passwd'})
    assert upload[0][0] == 'validate' and upload[1][0] == 'join'
    path = Path(upload[1][1])
    assert path.parent == portal.ROOT and not path.exists()


def test_replacement_requires_exact_current_identity_confirmation(upload, monkeypatch):
    monkeypatch.setattr(portal.enrollment, 'status', lambda: {
        'automatic_enrollment_allowed': False, 'ever_enrolled': True, 'node_id': 'node-one'})
    with pytest.raises(ValueError, match='REPLACE node-one'):
        portal.upload({'bundle': {'valid': True}, 'confirmation': 'REPLACE wrong'})
    assert not any(c[0] == 'join' for c in upload)
    with pytest.raises(ValueError, match='previous membership'):
        portal.upload({'bundle': {'valid': True}, 'confirmation': 'REPLACE node-one'})


@pytest.mark.parametrize('reason,flag', [('revoked', '--membership-revoked'), ('unreachable', '--previous-coordinator-unreachable')])
def test_explicit_replacement_passes_acknowledgment_to_shared_engine(upload, monkeypatch, reason, flag):
    monkeypatch.setattr(portal.enrollment, 'status', lambda: {
        'automatic_enrollment_allowed': False, 'ever_enrolled': True, 'node_id': 'node-one'})
    portal.upload({'bundle': {'valid': True}, 'confirmation': 'REPLACE node-one', 'previous_membership': reason})
    assert upload[-1][0] == 'join' and upload[-1][-2:] == ('--replace-existing', flag)


def test_invalid_bundle_never_calls_replacement_engine(upload, monkeypatch):
    monkeypatch.setattr(portal.enrollment, 'read_bundle', lambda path: (_ for _ in ()).throw(ValueError('expired')))
    with pytest.raises(ValueError, match='expired'):
        portal.upload({'bundle': {'valid': False}})
    assert not upload and not list(portal.ROOT.glob('.upload-*'))


def test_helper_does_not_leak_stderr_secrets(monkeypatch):
    class Process:
        returncode = 2
        def communicate(self, **kw):
            return '', 'SECRET_TOKEN private PEM traceback'
    monkeypatch.setattr(portal.subprocess, 'Popen', lambda *a, **k: Process())
    with pytest.raises(ValueError) as error:
        portal.helper('resume')
    assert 'SECRET_TOKEN' not in str(error.value)


def test_portal_timeout_terminates_owned_enrollment_process_group(monkeypatch):
    killed = []
    class Process:
        pid = 12345
        calls = 0
        def communicate(self, timeout):
            self.calls += 1
            if self.calls == 1:
                raise subprocess.TimeoutExpired('fixture', timeout)
            return '', ''
    def launch(*args, **kwargs):
        assert kwargs['start_new_session'] is True
        return Process()
    monkeypatch.setattr(portal.subprocess, 'Popen', launch)
    monkeypatch.setattr(portal.os, 'killpg', lambda *a: killed.append(a))
    with pytest.raises(ValueError, match='timed out'):
        portal.helper('resume')
    assert killed == [(12345, portal.signal.SIGTERM)]


def test_portal_key_is_persistent_private_and_symlink_is_rejected(tmp_path, monkeypatch, root_owned_fixture_files):
    monkeypatch.setattr(portal, 'ROOT', tmp_path / 'portal')
    key = portal.access_key()
    assert len(key) == 43 and portal.access_key() == key
    path = portal.ROOT / 'access.key'
    assert path.stat().st_mode & 0o077 == 0
    path.unlink()
    outside = tmp_path / 'outside'
    outside.write_text('x' * 43)
    path.symlink_to(outside)
    with pytest.raises(ValueError, match='private regular'):
        portal.access_key()


def test_real_tls_portal_uses_verified_certificate(tmp_path, monkeypatch, root_owned_fixture_files):
    monkeypatch.setattr(portal, 'ROOT', tmp_path / 'portal')
    monkeypatch.setattr(portal.policy, 'read_env', lambda: {'AIM_ADVERTISE_HOST': '127.0.0.1'})
    cert, key = portal.certificate()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    server = portal.Server(('127.0.0.1', 0), portal.Handler, KEY, context)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    # A peer that never starts TLS must not block later TLS clients.
    stalled = socket.create_connection(('127.0.0.1', server.server_port))
    try:
        with httpx.Client(verify=ssl.create_default_context(cafile=str(cert)), trust_env=False, timeout=5) as client:
            result = client.get('https://127.0.0.1:' + str(server.server_port) + '/')
            assert result.status_code == 200
    finally:
        stalled.close()
        server.shutdown()
        server.server_close()
        thread.join(5)


def test_worker_service_staging_does_not_start_enrollment_until_requested(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(setup.policy, 'SYSTEMD', tmp_path / 'systemd')
    monkeypatch.setattr(setup.policy, 'load', lambda: None)
    monkeypatch.setattr(setup.policy, 'ctl', lambda *a, **k: calls.append(a))
    setup.install('collaborator', start=False)
    assert all(c[0] != 'restart' for c in calls)
    for name in setup.UNITS:
        unit = (setup.policy.SYSTEMD / name).read_text()
        assert 'ExecCondition=/usr/local/sbin/aim-os-role-check ' + name in unit
        assert 'UMask=0077' in unit and 'NoNewPrivileges=yes' in unit
        assert 'EnvironmentFile=-/etc/aim-mesh/aim.env' in unit


def test_new_modules_are_installed_in_both_import_locations():
    source = (Path(__file__).resolve().parents[1] / 'core/aim-os-v05/patch-aim-mesh-v05.py').read_text()
    for module in ['enrollment_discovery_hf19', 'worker_portal_hf19', 'enrollment_setup_hf19']:
        assert source.count("'" + module + "'") == 2
