# AIM-Nano commercial action plan — 0.8 status

| Action | 0.8 status | Remaining hardware/product work |
|---|---|---|
| Hardware root of trust | Implemented software policy, TPM2/Secure Boot/IMA/quote evidence, manufacturing identity/revocation | Bind device private keys to TPM/secure element; manufacturing provisioning/HSM workflow |
| Coordinator HA | Implemented quorum leases, voting, fencing, state/model replication, failover supervisor, promotion guard, and independent HTTPS witness | Deploy witness in a separate failure domain for 2-voter systems; long-duration power/network/split-brain chaos qualification |
| Native stack transport | Plugin contract implemented; IP-capable stack usable | Final PCIe/CXL/custom driver/backend from electrical/protocol spec |
| Secure compute transport | mTLS endpoint/manifest/lease/tunnel abstraction implemented | Replace/sandbox backend-specific RPC completely on production hardware |
| Measured scheduling | Implemented measurement store, real inference feedback, microbenchmark and measured leader weighting | Add accelerator-specific benchmark suite and energy/thermal calibration on AIM-Nano |
| Failure recovery | Implemented leases, expiry, worker-loss ledger, safe pre-response retry/cancel boundary | Runtime checkpoint/resume where supported; chaos testing |
| Commercial OTA | External release-public-key verification/stage + RAUC integration boundary implemented; device signing disabled by default | Build final A/B partition layout, bootloader hooks, HSM/offline signing pipeline and rollout service |
| Hardware qualification | Safe harness + destructive plan implemented | Execute/certify on production AIM-Nano revisions |

## Release gate philosophy

A capability is only reported as Ready when the platform provides it. For example, absence of TPM2 or RAUC is shown as a capability gap rather than emulated in software.
