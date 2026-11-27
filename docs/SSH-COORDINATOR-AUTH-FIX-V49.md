# AIM OS v49 Coordinator SSH Authentication Fix

## Problem

AIM OS v48 Coordinator ISO bootstrap intentionally installed the control plane as Solo first, then converted it to Cluster Coordinator. The Solo phase correctly applied key-only root SSH. The subsequent role conversion changed AIM OS role/service state but did not reapply SSH role defaults, so the managed `00-aim-os-root-access.conf` could remain `PasswordAuthentication no` even though the final host was a Coordinator. PuTTY therefore reported `No supported authentication methods available (server sent: publickey)`.

## Fix

SSH convergence is now part of every AIM OS role conversion transaction. Coordinator converges to root password + public-key SSH. Solo and Worker converge to public-key-only. Explicit Control Center troubleshooting overrides are preserved. `PubkeyAuthentication yes` is mandatory in every state.

ISO Builder r39 additionally verifies the final Coordinator SSH postcondition after deferred role conversion before marking first boot complete.

## Field recovery for an already-installed v48 Coordinator

From the local console or an existing key-authenticated session, run:

```bash
sudo /usr/local/sbin/aim-os-node-helper-v05 security ssh-root-password enable
sudo /usr/local/sbin/aim-os-node-helper-v05 security ssh-status
```

The status must show `root_password_login_enabled: true`, `password_login_usable: true`, and `root_key_login_enabled: true`.
