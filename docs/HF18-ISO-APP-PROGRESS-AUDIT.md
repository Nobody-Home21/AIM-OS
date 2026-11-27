# HF18: cross-application isolation, ISO installer clarity and first-boot progress

**Release:** AIM OS 0.8.1 v65 / HF18 (release candidate)  
**Starting point:** HF17 Hermes/OpenClaw permissions release, including the earlier bootstrap guard correction.  
**Validation boundary:** isolated source/unit/packaging tests; no physical hardware, live Debian Installer, production agents or successful new VM boot has been proved in this environment.

## Scope and changes

| Area | Source-derived finding | HF18 correction | Limits |
|---|---|---|---|
| Hermes and OpenClaw application discovery | HF17 already catches inaccessible agent `stat`, allowing install jobs to complete without reading another agent's private state | Keep HF17 behavior; reject symlinked agent configs as nonauthoritative setup evidence | CLI install, onboarding, and gateway functionality still need target-VM tests |
| OpenClaw/Hermes model synchronization | `sync_model_consumers` directly called `Path.exists()`/`read_text()` on both private configs, so an access denial could abort the entire reconciliation job | Read or atomic-write errors become per-agent `configuration_error` without falsely reporting a successful scrub; agent remains flagged for explicit model reselection, and unrelated apps keep syncing; no secrets printed | Access-error recovery needs account/ACL inspection on the VM |
| LibreChat detection | On an inaccessible receipt, its error fallback performed an unguarded `.is_file()` on the Compose file | Guard the fallback and return explicit degraded status without leaking private paths | Docker, Mongo and LibreChat integration requires a live smoke test |
| Open WebUI | HF17 handles permission failure in native executable discovery, isolates native runtime data and preserves secrets during updates | Existing safeguards retained; no arbitrary recursive ownership reset added | Native and Docker variants require live installs |
| Shared managed agents | HF17 chown operation was restricted to the shared directory itself and the specific agent's state; the Hermes/OpenClaw full source packages remain isolated | Existing surgical state rules preserved; no recursive ownership change of unrelated agent state | Third-party fetched install scripts are still not hash-pinned |
| ISO Debian Installer | The early hook said its work was complete while the OS installer still had lengthy hardware/firmware and disk stages | Replace ambiguous completion message with explicit next-stage wording; GRUB and Syslinux boot text now disclose the two installation phases | Debian Installer owns its actual hardware scan UI and no truthful percentage is available |
| ISO late-command | Previously a single final `late stage complete` message could be mistaken for a ready OS | Six numbered steps explicitly scoped to *ISO payload staging only*, and a login progress message that is removed after core readiness | Does not replace the Debian Installer's own progress indicators |
| Bootloader diagnostics | `update-grub` failed silently by design | Persist diagnostics to `/var/log/aim-os-update-grub.log`, with a warning on nonzero return | Debian Installer remains responsible for GRUB installation; a real boot test is essential |
| First boot | Long dependency/package installation was redirected to logs and appeared idle; core ready could be mistaken for all optional firmware complete | Named phases, timestamps, heartbeat at 25 s, immediate stage messages, and clear core-ready/optional-pending distinction; status command shows progress | Phases are not percent progress; a heartbeat establishes activity, not success |
| Optional hardware and firmware baseline | Full local baseline may run under an update timer after Control Center readiness with little console visibility | Group-level `slim-local-bootstrap.status` values, 30-s maintenance heartbeat, next timer visibility and complete/pending messages | Deferred work remains pending until packages actually verify |
| Status CLI | Control Center URL lacked a newline, visually merging it with integrity status | Formatting repaired; show post-install phase, optional baseline stage and update service status | Service health still requires live HTTP and application-level checks |

## What remains to validate on a VM

1. Build a new ISO from the HF18 builder and a verified Debian source ISO. Do not infer that this ZIP is a bootable ISO.
2. Boot in VirtualBox and VMware, then with representative real hardware. Confirm firmware and disk detection is working without obscured/false completion messages.
3. Verify 6 ISO staging steps, firstboot 25-second heartbeats, `aim-os-bootstrap-status --diagnose`, HTTP `/control` 200, first-boot phase `complete`, and eventual local baseline completion.
4. Install **Hermes, OpenClaw, native Open WebUI, Docker Open WebUI, LibreChat, Ollama, llama.cpp and Docker** individually. Confirm identity, data preservation, install rollback, postcondition health, and start/stop/restart/uninstall behavior.
5. Run controlled fault injections: unreadable app data, missing Python module, stalled apt/dpkg, blocked port, interrupted reboot, and stale client binary. Restore from VM snapshot after each experiment.
6. Confirm agent gateway authorization and that root-execution MCP access is restricted to trusted clients.

## Remaining risks / intentionally unchanged policies

- **Privileged MCP Gateway:** `90-aim-full-access.conf` requests unrestricted root access. This is an operator-selected trust/security tradeoff and was *not* silently modified by HF18. Exposure to an untrusted client can compromise the VM.
- **External scripts:** OpenClaw/Hermes still fetch and execute upstream installers without immutable content hashes. For repeatable production deployment, vendor-version pinning, verified SHA-256/artifact signatures, and an offline package mirror should be specified first.
- **Unpinned container tags:** current Docker application definitions include floating image tags. Pin digests for deterministic production upgrades after verifying the supported versions.
- **Destructive partitioning:** unattended ISO installation can wipe the selected target disk. HF18 does not change disk-selection policy. Ensure VM snapshots/data backups and explicit disk verification before deploying the new ISO.
- **Offline baseline completion:** an independently healthy Control Center is *not* proof of completed optional firmware, management packages or hardware validation.
- **Actual installer UI behavior:** no source-only test can certify how Debian Installer renders hardware detection in every BIOS/UEFI, GPU or firmware environment.

## Operator verification on the installed system

```bash
sudo aim-os-bootstrap-status --diagnose
sudo journalctl -u aim-os-firstboot.service -b -n 80 --no-pager
sudo journalctl -u aim-os-update.service -b -n 80 --no-pager
sudo systemctl status aim-os-update.timer --no-pager
sudo cat /var/lib/aim-os/slim-local-bootstrap.status
curl --noproxy '*' -fsS -o /dev/null -w 'HTTP %{http_code}\n' http://127.0.0.1:7800/control
```

Review and redact sensitive logs before sharing. Never set all agent state directories to mode 777 and never recursively chown `/var/lib/aim-os/agents` as a workaround.

## HF18 offline verification record (2026-11-14)

- General Python regression run: **296 passed, 1 skipped, 2 deselected, and 2 subtests passed**. The skipped test requires PowerShell/WSL behavior absent from this Linux environment. The two deselected tests require the unavailable `mcp` Python package. The MCP, tunneling, and live integration suites were excluded from the bounded offline run; these are **not passing results** and must be executed in a full release qualification environment.
- HF18-focused regression run alongside prior application and bootstrap cases: **59 passed**, including read-only and atomic-write permission denial coverage for OpenClaw/Hermes and LibreChat degraded status.
- Linux builder `selftest-builder.sh`: PASS. ISO late-command startup suite: **7 passed**. Eleven further standalone builder test scripts passed, including release payload validation, boot policy, role selection, target chroot safety, storage and publication tests.
- Shell parsing and Python syntax checks: PASS. Outer manifest SHA-256 verification: PASS. Embedded application ZIP, builder ZIP, Windows sealed ZIP and Linux shared core TAR archive integrity: PASS.
- **Not verified:** actual Debian ISO creation, firmware/hardware device detection, desktop installer presentation, installer reboot, on-target app install and model/MCP runtime behavior. Real-world production-readiness certification is withheld pending those tests.
