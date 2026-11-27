# AIM OS v52 Universal Role Automation

AIM OS v52 ships one role-neutral appliance image. The ISO does not encode Solo, Coordinator, or Worker as a deployment choice.

## Runtime role resolution

1. A fresh node boots as **Solo bootstrap**. This provides the local Control Center and a safe standalone operating mode.
2. If it remains standalone, it remains **Solo**.
3. When its first worker is securely discovered, paired, approved, and admitted, the local control plane commits the existing Solo -> **Coordinator** transaction automatically.
4. When a Solo node is paired and admitted by an existing Coordinator, the node commits the secure Solo -> **Worker** transaction automatically.
5. HA/runtime role transitions continue to use the same transactional role engine.

This avoids unauthenticated LAN leader election and split-brain bootstrap. Cluster membership is still protected by the existing pairing code, operator approval, enrollment token, cluster credential and mTLS identity workflow.

## SSH policy

- Solo: root password + public key by default.
- Coordinator: root password + public key by default.
- Worker: public key only by default.
- Control Center Disable: persistent key-only override.
- Control Center Enable: persistent troubleshooting override, including Worker when explicitly requested.
- `PubkeyAuthentication yes` is never removed by AIM OS SSH controls.
- Every role transition reconverges and verifies effective OpenSSH policy.

## Universal media security

Because fresh media starts in Solo mode and password SSH is intentionally available, the builder rejects the historical default appliance password and requires a unique root password.
