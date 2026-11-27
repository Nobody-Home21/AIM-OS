# Control Center v48: SSH Troubleshooting Access

AIM OS v48 makes SSH role policy explicit and manageable without weakening the existing key path.

- Coordinator: root password SSH is enabled by default; root public-key SSH remains enabled.
- Solo and worker roles: root password SSH is disabled by default; root public-key SSH remains enabled.
- Settings -> SSH Troubleshooting Access reports the effective policy on the coordinator and approved workers.
- Administrators may temporarily enable or disable root/password SSH on an approved worker. Worker mutation travels over the existing AIM Fabric coordinator-to-worker mTLS channel. No SSH password is sent through the Control Center.
- Every AIM-managed policy writes `/etc/ssh/sshd_config.d/00-aim-os-root-access.conf`, explicitly preserves `PubkeyAuthentication yes`, validates the complete OpenSSH configuration with `sshd -t`, restores the previous file on validation failure, and only then reloads/restarts the OpenSSH service.
- Enabling password authentication does not create or change the root password. If the root account has no unlocked local password, the UI reports that password login is not usable while key access remains available.

The root-only interactive banner now prints the complete Control Center address as `http://<IP>:7800/control` (with IPv6 URL brackets when necessary).
