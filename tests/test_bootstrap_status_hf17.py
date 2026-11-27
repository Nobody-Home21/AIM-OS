"""Target-independent status health tests; no systemd or root required."""
import hashlib
import os
from pathlib import Path
import subprocess

SOURCE = Path(__file__).resolve().parents[1] / 'linux-builder/installer/aim-os-bootstrap-status.sh'


def run_case(tmp_path, code, rc=0, diagnose=False):
    state = tmp_path / 'state'
    boot = tmp_path / 'boot'
    state.mkdir(exist_ok=True)
    boot.mkdir(exist_ok=True)
    (state / 'iso-bootstrap-v45.state').write_text('installing-aim-os-offline-wheelhouse\n')
    (state / 'slim-local-bootstrap.critical-complete').touch()
    payload = boot / 'AIM-OS.zip'
    payload.write_bytes(b'test-bundle')
    (boot / 'AIM-OS.zip.sha256').write_text(hashlib.sha256(payload.read_bytes()).hexdigest() + '  ' + str(payload) + '\n')
    wheel = boot / 'wheelhouse'
    wheel.mkdir(exist_ok=True)
    (wheel / 'mock.whl').write_bytes(b'mock-wheel')
    (wheel / 'SHA256SUMS').write_text(hashlib.sha256((wheel / 'mock.whl').read_bytes()).hexdigest() + '  mock.whl\n')
    # For the standalone status test use a subprocess shell and isolated root
    # paths. No live /etc, /var or system service is ever touched.
    s = SOURCE.read_text().replace('STATE=/var/lib/aim-os', f'STATE={state}').replace('BOOT=/opt/aim-os/bootstrap', f'BOOT={boot}')
    stub = tmp_path / 'mock-bin'
    stub.mkdir(exist_ok=True)
    for name, contents in {
        'systemctl': '''#!/bin/sh
case "$1" in cat) exit 0;; is-active) echo active;; show) echo success;; esac
''',
        'ss': '''#!/bin/sh
printf 'State Local Address:Port\nLISTEN 127.0.0.1:7800 \n'
''',
        'curl': '''#!/bin/sh
case " $* " in *' --noproxy * '*) ;; *) echo 'Proxy bypass missing' >&2; exit 50;; esac
printf '%s' "$TEST_HTTP_CODE"
exit "$TEST_CURL_EXIT"
''',
    }.items():
        f = stub / name
        f.write_text(contents)
        f.chmod(0o755)
    env = {**os.environ, 'PATH': str(stub) + os.pathsep + os.environ.get('PATH', ''),
           'TEST_HTTP_CODE': str(code), 'TEST_CURL_EXIT': str(rc)}
    command = ['bash', '-c', s, '--', *(['--diagnose'] if diagnose else [])]
    return subprocess.run(command, env=env, capture_output=True, text=True, check=True).stdout


def test_bootstrap_status_http_200(tmp_path):
    out = run_case(tmp_path, '200')
    assert 'Portal /control      : OK (HTTP 200)' in out
    assert 'installing-aim-os-offline-wheelhouse' in out
    assert 'Python wheelhouse     : OK' in out
    assert 'AIM payload integrity : OK' in out


def test_bootstrap_status_reports_application_http_500(tmp_path):
    out = run_case(tmp_path, '500', diagnose=True)
    assert 'unavailable (curl exit 0, HTTP 500)' in out
    assert 'Bootstrap diagnostics (read-only)' in out
    assert 'aim-os-firstboot.service: active=active result=success' in out


def test_bootstrap_status_reports_connection_error(tmp_path):
    out = run_case(tmp_path, '000', rc=7)
    assert 'unavailable (curl exit 7, HTTP 000)' in out


def test_bootstrap_status_independent_of_marker(tmp_path):
    out = run_case(tmp_path, '200')
    assert 'Control Center       : not ready' in out
    assert 'Portal /control      : OK (HTTP 200)' in out


def test_bootstrap_error_hooks_and_ready_probe_present():
    firstboot = SOURCE.parent / 'aim-os-firstboot.sh'
    src = firstboot.read_text()
    assert "bootstrap_unexpected_error()" in src
    assert 'bootstrap-interrupted' in src
    assert 'iso-bootstrap-v45.last-error' in src
    assert 'trap \'bootstrap_interrupted TERM 143\' TERM' in src
    installer = SOURCE.parents[2] / 'installers/linux/Install-AIMOS-0.8-Linux.sh'
    installed = installer.read_text()
    assert 'AIM Control Center HTTP readiness failed: curl_rc=' in installed
    assert 'systemctl restart aim-mesh-coordinator.service' in installed
    assert 'systemctl enable --now aim-mesh-coordinator.service' not in installed
