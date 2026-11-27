# r39 Coordinator SSH authentication fix

r39 fixes the v48/r38 Solo-first Coordinator bootstrap edge case that could leave the final Coordinator advertising only `publickey`.

- AIM OS v49 makes SSH-policy convergence part of every role transition.
- First boot explicitly re-converges and verifies Coordinator SSH after deferred Solo -> Coordinator conversion.
- Coordinator completion requires effective root password authentication, a usable configured root password, and effective public-key authentication.
- Solo and Worker remain key-only by default.
- Explicit Control Center troubleshooting overrides remain supported.
- Public-key authentication is never disabled.
