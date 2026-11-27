# AIM OS 0.8.1 support matrix

| Deployment | Status |
|---|---|
| Windows 10/11 + Vagrant/VirtualBox Linux cluster | First-class |
| Debian 12/13 systemd | First-class native Linux |
| Ubuntu 22.04/24.04/26.04 systemd | First-class native Linux |
| Other systemd Linux | Existing-core extension supported; runtime package installation may require manual adaptation |

AIM Mesh 0.15.2 is the qualified bundled mesh core for this Universal release.

## Architecture support boundary

Supported invariant on every deployment target:

- coordinator owns persistent runtimes, models, applications and user state;
- workers are compute-only;
- worker persistent mutation is blocked at API and privileged-helper layers;
- worker cache is disposable;
- legacy worker Docker service/socket is disabled by migration unless unrelated running containers make automatic migration unsafe;
- AIM secure-fabric worker execution uses mTLS identities plus signed workload leases;
- raw llama.cpp RPC network exposure is laboratory-only and disabled by default; secure multi-worker sharding terminates RPC on loopback behind AIM-managed authenticated tunnels.

## Fresh native Linux core

A fresh native Linux installation uses the bundled, release-qualified AIM Mesh v0.15.2 payload by default. `--aim-mesh-source` is fingerprint-gated to the canonical 0.15.2 archive. A non-canonical development source requires `--allow-development-mesh-source` and must still pass the AIM OS compatibility manifest and nested checksum validation.

## Windows installer source errors

Run the package-root `Install-Windows.ps1`. If PowerShell is already in a directory containing the actual Vagrant `Vagrantfile`, the launcher can use that directory as its target. Do not use the Universal package's own `installers\windows-vm` directory as the Vagrant target.

## Optional third-party interfaces and agents

AIM OS manages installation and service lifecycle, but Open WebUI, OpenClaw, and Hermes retain their own upstream configuration and security models. Interactive OAuth/API-key/provider onboarding is intentionally not auto-filled. If an upstream installer or CLI changes, inspect the AIM OS job log and compare it with the current upstream installation documentation.


## Compute transport security

Raw llama.cpp RPC is disabled by default in commercial AIM-Nano deployments. It is a lab-only compatibility backend. Production single-request multi-node aggregation is reserved for AIM Compute Transport with authenticated encrypted device-to-device transport.
