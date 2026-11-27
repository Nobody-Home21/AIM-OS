# AIM OS r49 RC1 HF6 — task lifecycle and recovery

Date: 2026-10-16. Application packaging revision: **v58**. Base product: AIM OS 0.8.1 / AIM Mesh 0.15.2. This release continues HF5; it retains its root execution profile, agent workbench, shared Skills, MCP tools/resources/prompts/templates, context budgeting, portable CPU fallback correction and verified ISO publication.

## Release status

**Source-qualified release candidate. A bootable ISO has not been built or boot-tested in this environment.** The current host still reports zero effective Linux capabilities, all candidate chroot workspaces are `nodev`, and xorriso/mmdebstrap are unavailable. The production workspace allocator rejects the environment before target chroot work. The concrete remaining requirement is an actual Debian-target build and BIOS/UEFI installation on a suitable Linux/WSL2 host.

HF6 application validation: **178 Python tests passed**, including the existing 150 HF5 tests; **17 Control Center DOM checks passed**. Syntax, builder-suite and final archive results are captured in `qualification/HF6.json` and its logs. The unchanged pinned native llama.cpp binary also passed another real CPU HTTP inference check. Native compilation evidence from HF5 is retained and explicitly identified as prior evidence; no new native source pin or compiler configuration is introduced here.

## Implemented changes

| Area | HF5 gap / observed defect | HF6 implementation and evidence |
|---|---|---|
| Task cancellation | No explicit cancellation control or command ownership marker. | Added a per-run cancellation request, CLI/API/UI controls, and propagation into the host command executor. A real MCP gateway test verifies the executing host process exits after cancellation. |
| Process cleanup | A timeout could spend another full timeout waiting for inherited pipes and lose partial output. | One monotonic timeout budget; bounded incremental capture; cleanup of the owned process group; retained stdout/stderr produced before timeout/cancellation. Tested with real child processes. |
| Restart recovery | A runner killed before its final write could leave a run permanently marked running. | Per-run flock ownership leases and a shared maintenance barrier. Startup/listing reconciles a released lease as interrupted, retains evidence, and sets cancellation for abandoned owned commands. No PID-based killing or automatic replay. |
| Job semantics | An operator cancellation was classified as a failed background job. | Added an explicit cancelled-job outcome without a false error message; tested through the real API/background-job routing with a helper fixture. |
| Memory lifecycle | SQLite connection context managers committed transactions without explicitly closing connections. | Explicit connection closure, coordinated memory access, and a SQLite backup-API snapshot. A WAL test proves recent committed facts are present. |
| Backups | No integrated memory/run backup workflow. | Root CLI and authenticated background jobs create unique, mode-0600 ZIP snapshots with checksums, a manifest and terminal-run evidence. Active runs are explicitly excluded. |
| Verification | No validation path for a saved workbench archive. | Schema, names, duplicate entries, symlinks, file inventory, expanded sizes, SHA-256 values, run identities/states and SQLite integrity/schema are checked before publication. |
| Restore | No reversible state restoration. | Validates into private staging, refuses active v58 runs before gateway stop, pauses an active gateway during the swap, preserves the previous tree, rolls back a failed directory publication and restarts the gateway when it was active. |
| Operator feedback | Successful storage job results were not visible on the workbench. | Recent backup/verify/restore receipts show paths, checksums, excluded runs and the preserved pre-restore state path. Receipt text is escaped. |
| State-path configuration | An invalid root/relative/symlink state directory could be adopted accidentally. | Dedicated state-directory validation, including normalized `/var/..` rejection. Host root command/file capabilities remain available. |
| File tool behavior | Reading a FIFO could block a worker thread; atomic replacement could replace a device or stream inode. | File reads use nonblocking open and require a regular file. Atomic writes refuse existing special files. Timed host execution remains available for intentional stream/device operations. |
| Packaging | New code must reach the installer-consumed sealed archives and embedded launcher. | Both sealed cores, installer fingerprints, v58 Windows transport, embedded Linux builder, Windows payload hash, release manifests, checksums and payload preflight are regenerated. |

The maintenance barrier is stored outside the replaceable workbench tree. This keeps cancellation/recovery and restore coordination consistent across a directory swap. Atomic run writes fsync both file contents and their containing directory.

## Root access and MCP behavior

The operator-requested `trusted-full-access` policy remains enabled for the named AIM-managed agent, MCP, model and worker execution services. It uses root and resets their application-level systemd restrictions. Authentication remains the existing administrator boundary and loopback MCP bearer token. A host or hypervisor can still impose capabilities outside the application's control; source configuration is not proof of effective target access.

HF6 does not add a command/path/network allowlist. Normal host commands, explicit shell commands, filesystem operations and installed network tools remain available. The host file helpers now distinguish regular files from streams/devices to preserve their expected semantics; intentional special-file work can use the timed command tool.

MCP remains pinned to SDK 1.26.0 and its supported negotiated versions through 2025-11-25. The gateway still supports stdio and Streamable HTTP servers, paginated tool discovery, deferred search/call routing, resources/templates/prompts, shared Skill retrieval and `file:///` roots. Newer protocol sampling/elicitation features remain separate work.

## Cancellation and restart semantics

- **Cancel task** writes a request for a specific validated run ID. The active runner stops its model/tool loop, and the owned local host process group is terminated. Output already produced remains available where the tool operation completes normally; interrupted transport calls retain their existing run/evidence record.
- Cancellation stops ongoing work; it does not reverse writes or external effects already completed. Remote MCP servers and intentionally detached programs have their own lifecycle behavior. A transport close is not proof that a remote system reversed or stopped its operation.
- Ownership uses an advisory file lock, not a stored PID. A process restart releases the lock automatically, so a stale PID cannot cause an unrelated process to be killed.
- A released v58 ownership lease becomes **interrupted**, without replaying commands. Legacy v57 running records are labelled **legacy-unverified** and preserved for operator inspection. They are not silently treated as safely resumable.
- The gateway performs reconciliation at startup; listing runs also reconciles abandoned work. Cancellation markers persist for failed/cancelled/interrupted runs so cleanup is not lost in a short race after the runner exits.
- The existing coordinator job store already marks its queued/running jobs interrupted after restart. HF6 adds corresponding workbench run ownership and explicit cancelled outcomes.

## Backup contents and limits

A workbench backup contains:

1. A standalone, integrity-checked SQLite memory database produced through the SQLite backup API, including committed WAL data.
2. Completed/failed/cancelled/interrupted run manifests and their matching tool-evidence files.
3. A manifest with creation time, per-file sizes/checksums and an explicit list of excluded active runs.

Ownership leases, transient cancellation flags and live WAL/SHM sidecars are not restored. The memory snapshot and terminal run evidence are individually consistent; they are not a global transaction across arbitrary host processes or external services.

Limits are 4 GiB of expanded data and 100,000 data files. A destination must be absolute, outside the live workbench tree, and unused. Archive publication will not overwrite a file that appears concurrently. Backup and restore use streaming file transfers; they do not read the complete archive into memory.

These backups cover **workbench memory and run evidence**, not models, agent credentials, the extension registry, the complete OS, or automatic cluster replication. Existing AIM backup/HA behavior retains its prior scope. Archives are not encrypted or digitally signed; access control and checksum validation are provided. Automated retention, encrypted archives and cross-node replication remain follow-up work.

## Restore behavior

Restore validates the whole archive before touching the current state. It refuses an active v58 run through the maintenance lock and also refuses a legacy record still marked running. The root helper pauses the MCP gateway only if it was active, swaps the validated state into place, and retains the previous tree under:

`/var/lib/aim-os/agent-workbench.pre-restore-<unique-id>`

The exact recovery path is included in the result receipt. An ordinary failure of the directory publication restores the previous tree; the test suite injects this failure. A directory fsync failure after a successful swap can still require operator inspection, and power-loss recovery is not certified by the failure-injection test. Gateway startup failure after a completed data swap likewise requires a service check; the prior state remains preserved.

Old recovery trees are retained until explicitly managed by the operator. No background retention job deletes them in this release.

## Using HF6

Build entry points remain **Build-Image.cmd** on Windows and **linux-builder/build-image.sh** on Linux/WSL2. The launcher selects the v58 payload. Use the current install/repair workflow to deploy it; use a suitable root-capable build host for ISO generation.

In **Control Center → Agent Workbench**:

- Submit a task with an exact active model ID.
- Use **Cancel task** on an active run. Cancelling tasks display that state while cleanup completes.
- Enter an absolute archive path on the appliance, then choose **Create backup**, **Verify backup**, or **Restore backup**.
- Read the recent storage receipts for the archive digest, excluded tasks and recovery location. Polling preserves the task and archive path drafts.

CLI examples:

```bash
sudo aim-os-agent run --model YOUR_MODEL_ID --prompt 'Report UID and free disk space using host tools; make no configuration changes.'
sudo aim-os-agent list
sudo aim-os-agent cancel RUN_ID
sudo aim-os-agent backup --output /var/backups/aim-os/workbench-20261016.zip
sudo aim-os-agent verify-backup --source /var/backups/aim-os/workbench-20261016.zip
sudo aim-os-agent restore --source /var/backups/aim-os/workbench-20261016.zip
```

Existing model/task/Skill APIs stay compatible. New administrator-protected routes are:

| Method | Route | Behavior |
|---|---|---|
| POST | `/aim/v58/agents/runs/{id}/cancel` | Request cancellation of an existing run. |
| POST | `/aim/v58/agents/storage/backup` | Queue backup with `destination`. |
| POST | `/aim/v58/agents/storage/verify-backup` | Queue verification with `source`. |
| POST | `/aim/v58/agents/storage/restore` | Queue a reversible restore with `source`. |
| GET | `/aim/v58/agents/storage-jobs` | Return recent workbench storage jobs and their receipts. |

The optional `AIM_MCP_GATEWAY_URL` runtime setting supports an explicitly configured gateway endpoint; its default is the existing authenticated loopback URL. The workbench uses the existing model broker and interface credential.

## Validation evidence

- Full Mesh + AIM application suite: **178 passed**, with the same 12 existing FastAPI `on_event` deprecation warnings.
- UI: **17 checks passed**, including task/receipt escaping, draft preservation, cancellation, backup, verify, restore and receipts.
- New tests include an actual child-process ownership lease; restart interruption; a real MCP HTTP gateway cancelling an executing host process; one timeout budget with partial stdout; WAL-backed memory recovery; refusal of active restore; no-overwrite publication; corrupt/traversal backup rejection; restore rollback; API administrator checks; cancelled job classification; invalid state roots; and special-file handling.
- The model reply used in the cancellation integration test is deterministic. This verifies model-loop/MCP/host integration without claiming that a production model autonomously selected the correct command.
- The unchanged pinned native llama.cpp runtime passed real CPU OpenAI-compatible HTTP inference again. Its tiny smoke model is not an agent-quality test. The exact source pin remains `7e4c0a96880dae4fc4268ad441f8a6446bd5460a` (`b10434`).
- Source parsing and final package checks are recorded in `qualification/HF6.json`. PowerShell parsing is not Windows/WSL execution certification.

## Remaining acceptance work

1. **Build and boot a real ISO.** Run the provided builder on normal WSL2/Linux with a device-capable ext4 workspace, required tools and an official Debian source ISO. Retain target Debian compile/wheelhouse logs, ISO checksum and manifest. Test BIOS and UEFI installation plus offline first boot on disposable disks.
2. **Qualify the target systemd lifecycle.** Verify actual root UID/capabilities, cancel an ordinary host task, restart the runner/gateway, and verify no unexpected task replay. Test gateway stop/start and data restore on the installed appliance; these systemd transitions are not executed by the container tests.
3. **Qualify actual production models and harnesses.** Measure correct tool selection, argument validity, grounding and cancellation behavior with the deployed GGUF/chat template, Ollama if used, and the installed OpenClaw/Hermes/WebUI/LibreChat versions.
4. **Qualify physical GPUs and cluster failure cases.** CUDA/Vulkan/HIP/SYCL, multi-node ownership, signed leases, GPU resource reclamation and HA fault injection remain untested here.
5. **Complete backup operations.** Add selected encryption/signing, retention and consistent HA replication only with restore/fault tests. Prove compatibility with the actual system's filesystem, storage size and backup procedures.
6. **Continue the broader HF5 roadmap.** Pin third-party installers, add an optional isolated LoRA training/evaluation component, qualify newer MCP callbacks/protocol versions and migrate existing FastAPI lifecycle handlers in a dedicated change.

Earlier implementation analysis and the Brain/LoRA feature comparison are retained in `HF5-AUDIT-AND-REMEDIATION.md` as historical context. This HF6 report and `qualification/HF6.json` describe the current release.
