# AIM OS 0.8.1 v47 / AIM Mesh 0.15.2 synchronization

This packaging revision makes AIM Mesh 0.15.2 the only production-supported Mesh pairing for AIM OS 0.8.1.

Release invariants:

- All three embedded AIM Mesh archives are byte-identical to the standalone 0.15.2 release artifact.
- Production installation requires the canonical Mesh SHA-256; non-canonical sources require an explicit development override.
- Every source must declare `aim-mesh-release-v2`, version `0.15.2`, paired AIM OS `0.8.1`, architecture `commercial-symbiotic-secure-stack-fabric`, API contract `aim-os-mesh-extension-v05`, a valid build ID, and the required security capabilities.
- Nested `CHECKSUMS.sha256` is verified before installation.
- The AIM OS extension patcher rejects any installed Mesh version other than 0.15.2.
- The standalone Linux Mesh installer refuses to run on an AIM-OS-managed node; AIM OS owns environment, systemd, and firewall policy on those systems.
