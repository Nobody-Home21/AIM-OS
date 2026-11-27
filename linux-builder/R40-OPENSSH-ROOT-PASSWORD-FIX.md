# r40 OpenSSH root password authentication fix

r40 fixes a deeper OpenSSH policy-precedence defect exposed by PuTTY reporting `server sent: publickey` on an AIM OS Coordinator.

The previous v49/r39 policy verified `PasswordAuthentication` and `PermitRootLogin`, but did not prove that `AuthenticationMethods` actually offered `password` at the first authentication stage or that an earlier `Match` rule was not winning.

r40 changes the policy model:

- every image boots with a global key-only SSH baseline;
- the signed AIM OS helper writes the final role policy after installation;
- Coordinator and explicit troubleshooting access use a root-specific `Match User root` exception in `/etc/ssh/sshd_config` before the first existing Match block;
- that root exception explicitly sets `AuthenticationMethods any`, `PasswordAuthentication yes`, `PermitRootLogin yes`, and `PubkeyAuthentication yes`;
- Solo and Worker use `AuthenticationMethods publickey`, password disabled, with public-key login preserved;
- `sshd -t` validates syntax before reload;
- `sshd -T -C user=root,host=localhost,addr=127.0.0.1` validates the exact root connection context;
- Coordinator first boot refuses completion unless password is immediately offered, the root password is usable, and root key authentication remains available.

No password material is transported through the Control Center. Existing public-key authentication is never removed.
