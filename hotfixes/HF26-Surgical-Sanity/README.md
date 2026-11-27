# AIM OS HF26-R2: Verified HF24/HF25 coordinator upgrade repair

## What was wrong

The original HF26 installer accepted only the **HF25** helper SHA-256 (`1dab0139...`). The production coordinator reported `375d292045b1436b0260c9f9922c88e785e54eb8f06772e2e64e13b0465051f5`, an **exact match to the archived HF24 helper**. HF26-R1 therefore refused to install before making changes.

HF26-R2 validates an HF24-to-HF25 patch in a temporary directory and requires the result to match the exact archived HF25 helper **before installing the unchanged HF26 payload**. The same checked package supports the already-HF25 baseline and compatible partially updated installations. Unknown or modified baselines remain blocked.

## Installation on coordinator

1. Back up the AIM OS coordinator and finish or drain active inference jobs.
2. Unzip this archive, enter `HF26-R2-Surgical-Sanity`.
3. Run `sudo bash Apply-HF26-Sanity.sh --check --coordinator`.
4. Only after `PASS`, run `sudo bash Apply-HF26-Sanity.sh --apply --coordinator`.
5. Verify `systemctl is-active aim-mesh-coordinator.service`; test the Open WebUI inference stream and preserved UI session.

This will restart **AIM Mesh coordinator** if already active. It does **not** directly restart Open WebUI and does not change GGUF files, identities, certificates, databases, or model selection.

## Installation on worker (if HF26 is not already installed)

1. `sudo bash Apply-HF26-Sanity.sh --check --worker`
2. Drain active jobs and run `sudo bash Apply-HF26-Sanity.sh --apply --worker` only if check passed.

The worker receives the same original HF26 streaming module and restarts `aim-mesh-agent.service` if active. Worker helpers are **not** modified.

## Rollback

The upgrade prints a secure backup directory under `/var/lib/aim-os/hf26-sanity-backups/`. To roll back, use the **new R2 script**:

```
sudo bash Apply-HF26-Sanity.sh --rollback /var/lib/aim-os/hf26-sanity-backups/PASTE-ACTUAL-BACKUP-DIRECTORY --coordinator
```

Replace the placeholder with the path printed on the appliance. Rollback validates the original and installed SHA-256 hashes and the role, then restores the exact HF24 or HF25 modules that were present before the upgrade. If another update has changed the files, rollback refuses to overwrite it.

## Integrity and testability

- The HF26 runtime modules are **byte-identical to HF26-R1**.
- The embedded HF25 transition patch is checksum-verified; the HF24 intermediary must hash to exact HF25 bytes.
- The installer maintains root-owned restrictive backups and refuses symlinked, missing, corrupted, or unknown module versions.
- The installer can reconcile a known partially updated HF26 state, with backup and rollback of the exact preexisting module versions.
- The installer includes a local standalone regression harness: `python3 tests/test_hf26_r2.py`. It uses temporary directories; production services and files are not modified by tests. Running installer in production still requires maintenance and live acceptance validation.

## Limits

This package fixes the **HF26 installer baseline mismatch**, not unreported runtime defects. On-host validation of actual AIM Mesh service health, Open WebUI session stability, and successful streaming inference is required. It is not a universal repair for unknown source trees and does not override existing checksum guards.
