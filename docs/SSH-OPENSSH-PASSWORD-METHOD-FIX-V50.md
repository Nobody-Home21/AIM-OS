# AIM OS v50 — OpenSSH effective root password authentication

## Defect

A Coordinator could contain `PasswordAuthentication yes` and `PermitRootLogin yes` yet PuTTY still report `server sent: publickey`. The previous policy did not include `AuthenticationMethods` or full `Match` precedence in its success criteria. OpenSSH only offers authentication methods that are currently eligible in the selected `AuthenticationMethods` chain.

## v50 policy

AIM OS now owns two explicit layers:

1. `/etc/ssh/sshd_config.d/00-aim-os-root-access.conf` is the global fail-closed baseline: password authentication is disabled and public-key authentication is enabled.
2. `/etc/ssh/sshd_config` contains a marked AIM OS `Match User root` block positioned before the first existing main-file Match block. Coordinator/root troubleshooting enablement sets `PermitRootLogin yes`, `PasswordAuthentication yes`, `PubkeyAuthentication yes`, `KbdInteractiveAuthentication no`, and `AuthenticationMethods any`. Key-only mode sets `AuthenticationMethods publickey` and disables password authentication.

The helper validates `sshd -t`, then evaluates the exact root context with `sshd -T -C user=root,host=localhost,addr=127.0.0.1`. It rolls back both files on any mismatch and never reports success if root public-key login is not effective.

The Control Center continues to transport only the enable/disable request over the existing AIM Fabric mTLS management path; it never sends or stores the root password.
