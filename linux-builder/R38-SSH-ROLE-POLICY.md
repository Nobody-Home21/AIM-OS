# r38 SSH Role Policy

- Coordinator ISO images enable root/password SSH by default for appliance recovery.
- Builds that enable root/password SSH fail closed if the legacy default appliance password is still selected; supply a unique root password.
- Solo images remain root key-only by default.
- `PubkeyAuthentication yes` is explicit in the staged OpenSSH drop-in for every role.
- `--allow-root-password-ssh` remains available as an explicit non-coordinator build override.
- AIM OS v48 subsequently owns runtime per-host troubleshooting toggles and validates every SSH policy mutation before reload.
