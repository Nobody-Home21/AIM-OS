# AIM OS v0.8.1 v65 — HF26-R2 Cumulative Full Source

This is the HF19–HF26 complete source release with the corrected **HF26-R2 role-aware upgrade installer integrated in-tree**. This integration changes installer/upgrade packaging, **not** the deployed HF26 runtime modules. The source-qualified baseline is **not production certified** until live validation is complete.

## Corrected coordinator upgrade

The previous HF26-R1 installer rejected an unmodified HF24 privileged helper on the coordinator (SHA-256 `375d292045b1436b0260c9f9922c88e785e54eb8f06772e2e64e13b0465051f5`), even though the normal HF21 coordinator workflow did not change that helper.

HF26-R2 uses a checksum-validated HF24 → HF25 transition patch as a compatibility proof. It accepts only the exact HF24, HF25, or HF26 helper baselines, and only the exact HF25/HF26 streaming-module baselines. It refuses unknown/modified installations. Full-state backup, role-bound rollback, payload verification and service restart recovery are retained.

## Safe upgrade of existing nodes

On the coordinator (after backing up and draining workloads):

```bash
sudo bash hotfixes/HF26-Surgical-Sanity/Apply-HF26-Sanity.sh --check --coordinator
sudo bash hotfixes/HF26-Surgical-Sanity/Apply-HF26-Sanity.sh --apply --coordinator
systemctl is-active aim-mesh-coordinator.service
```

On each worker (independently):

```bash
sudo bash hotfixes/HF26-Surgical-Sanity/Apply-HF26-Sanity.sh --check --worker
sudo bash hotfixes/HF26-Surgical-Sanity/Apply-HF26-Sanity.sh --apply --worker
systemctl is-active aim-mesh-agent.service
```

Run `--apply` **only if** the relevant `--check` passes. A service restart can interrupt active inference. Do not bypass the checksum gate, delete any model records, reset certificates or replace the Open WebUI data directory to address this installer issue.

For rollback, use the role-specific `--rollback <actual-backup-path> --coordinator|--worker` with the backup path printed by the installer.

## Complete rebuild and source verification

From the extracted source root:

```bash
python3 -m unittest discover -s hotfixes/HF26-Surgical-Sanity/tests -p 'test_hf26_r2.py' -v
python3 tools/rebuild-release.py
sha256sum -c CHECKSUMS.sha256
python3 linux-builder/tools/validate-aim-payload.py --zip payload/AIM-OS-0.8.1-v65-HF26-Cumulative.zip
```

The cumulative product includes Linux and Windows installers, ISO builder sources, AIM Mesh source archives, configuration templates, source tests, audit notes and the HF19–HF26 runtime patches. An audio.cpp executable or a ready-to-boot ISO is **not** included.

## Release qualification

The release is a **source/integrity validated release candidate**. Live Open WebUI browser/WebSocket soak, model execution, multi-node failure recovery, appliance security, deployment/rollback and fresh boot qualification must be performed before production certification.
