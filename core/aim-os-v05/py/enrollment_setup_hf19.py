"""Install/converge enrollment support without changing a node's membership."""
from __future__ import annotations

import argparse
from pathlib import Path
import os
import shutil
import subprocess

try:
    from . import role_policy_v59 as policy
except ImportError:
    import role_policy_v59 as policy

UNITS = {
    'aim-os-worker-enrollment.service': ('AIM Worker Enrollment Portal', 'worker_portal_hf19.py serve'),
    'aim-os-enrollment-discovery.service': ('AIM Fresh Worker Enrollment Discovery', 'enrollment_discovery_hf19.py daemon'),
}


def install(role, start=False):
    role = policy.canonical(role)
    for name, (description, command) in UNITS.items():
        unit = ('[Unit]\nDescription=' + description + '\n'
            'After=network-online.target aim-os-role-recovery.service aim-os-privileged-broker.service\n'
            'Wants=network-online.target\n'
            '[Service]\nType=simple\nUser=root\nGroup=root\n'
            'EnvironmentFile=-/etc/aim-mesh/aim.env\n'
            'ExecCondition=/usr/local/sbin/aim-os-role-check ' + name + '\n'
            'ExecStart=/opt/aim-mesh/.venv/bin/python /usr/local/lib/aim-os/' + command + '\n'
            'Restart=on-failure\nRestartSec=10\nTimeoutStopSec=20\n'
            'NoNewPrivileges=yes\nPrivateTmp=yes\nUMask=0077\n'
            'ProtectKernelTunables=yes\nProtectKernelModules=yes\nProtectControlGroups=yes\n'
            '[Install]\nWantedBy=multi-user.target\n')
        policy.atomic(policy.SYSTEMD / name, unit)
    if role == 'orchestrator':
        state = Path('/var/lib/aim-os/enrollment-requests-hf19')
        state.mkdir(parents=True, exist_ok=True, mode=0o700)
        if state.is_symlink():
            raise ValueError('Enrollment request directory must not be a symlink')
        state.chmod(0o700)
        shutil.chown(state, user='aimmesh', group='aimmesh')
    data = policy.load()
    if data:
        policy.write_guards(data)
    policy.ctl('daemon-reload')
    if role != 'collaborator':
        for name in UNITS:
            policy.ctl('disable', '--now', name, check=False)
        if start and role == 'orchestrator':
            try:
                from . import enrollment_v59 as enrollment
            except ImportError:
                import enrollment_v59 as enrollment
            host = policy.read_env().get('AIM_ADVERTISE_HOST', '')
            if not host:
                raise ValueError('Configure the Orchestrator advertise address before enabling secure enrollment')
            enrollment.configure_tls(host)
        return
    # The installer calls start after it has persisted the final advertise address.
    if start:
        subprocess.run(['/opt/aim-mesh/.venv/bin/python',
            '/usr/local/lib/aim-os/worker_portal_hf19.py', 'setup'], check=True, timeout=60)
    for name in UNITS:
        policy.ctl('enable', name)
        if start:
            policy.ctl('restart', name)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('role', choices=['orchestrator', 'collaborator'])
    parser.add_argument('--start', action='store_true')
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        raise ValueError('Root administration required')
    install(args.role, start=args.start)


if __name__ == '__main__':
    main()
