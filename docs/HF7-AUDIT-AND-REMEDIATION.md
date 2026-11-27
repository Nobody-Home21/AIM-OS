# AIM OS r49 RC1 HF7 — explicit universal role profiles

Date: 2026-10-16. Application packaging: **v59**. Product: AIM OS 0.8.1 / AIM Mesh 0.15.2.

## Release status

The requested two-role architecture is implemented in the installer and application source. This is a **source-qualified release candidate**, not a certified bootable ISO. The same builder produces role-neutral media; role selection happens on each installation.

The environment cannot assemble or boot-test the target ISO: effective Linux capabilities are zero, the production allocator rejects every candidate chroot workspace as nodev, xorriso/mmdebstrap/debootstrap/QEMU are unavailable, and no Debian source ISO is attached. These are recorded in qualification/HF7-iso-environment.json and HF7-iso-preflight.log. Build on a suitable native Linux/WSL2 host before deployment. No mount protections were changed or chroot preflight bypassed.

## Implemented profiles

| Responsibility | Orchestrator | Collaborator |
|---|---|---|
| Web UI, applications, agent workflows | Enabled | Prohibited managed services; no browser UI |
| Authoritative models, application data, Skills and MCP registry | Central owner | Only necessary execution data/cache |
| Chat and compatible GGUF embeddings | Dispatches remotely | Executes through the signed mTLS fabric |
| Human administration | CLI, SSH and Web UI | CLI and SSH |
| Model storage | Authoritative GGUF and daemonless Ollama-compatible library | SHA-256 cache, bounded by configured model-cache quota |
| New workloads while draining | Schedules other eligible nodes | Rejects new reservations and tool execution; existing inference renewals may finish |
| Automatic promotion/election | Explicitly configured Master | Never silently becomes Master |

Names master/coordinator map to orchestrator; slave/worker map to collaborator. `auto` and Solo are not new profiles. Shared code remains in the universal payload so explicit conversion does not require another ISO. Worker installation does not create the application Web UI or MCP gateway listener. It installs an execution-only MCP SDK environment for signed remote tool calls.

## Installation and first boot

The Debian late-stage installer asks for Orchestrator, Collaborator, or a deferred choice. Advanced unattended installations can pass `aim_node_role=orchestrator` or `aim_node_role=collaborator` on the installation kernel command line. The image itself stays role-neutral.

A deferred machine converges only common OS prerequisites and displays a console instruction to run `aim-os-setup`; it starts no application UI or inference engine. The root interactive login invokes the text setup wizard when no role has been selected. Installer-selected roles skip the redundant prompt. Setup choices persist under `/etc/aim-os`; the runtime's root-owned `/etc/aim-os/node.json` becomes authoritative after installation. Hardware detection only selects drivers/backends.

```bash
# On a fresh installed node; interactive when no arguments are provided:
aim-os-setup
# Or select a role explicitly:
aim-os-setup --role orchestrator
aim-os-setup --role collaborator
```

Unattended JSON seed files are root-owned regular files, mode 0600, at most 16 KiB. Once Python is available, use `aim-os-setup --seed /root/setup.json`. A seed uses this schema:

```json
{"schema":"aim.setup.v59","role":"collaborator","limits":{"cache_gib":100,"cpu_percent":75,"memory_gib":32},"scheduling":"independent"}
```

The standard data paths remain `/var/lib/aim-os` and `/var/lib/aim-mesh`; worker model cache is `/var/cache/aim-os/models`. Put these on the desired storage volumes through normal OS mount configuration. This release does not move an existing database/model library to another disk automatically. The model-cache limit covers staged GGUF artifacts; existing KV/RPC caches retain their own lifecycle policies.

A direct Linux package install supports `--role orchestrator` or `--role collaborator`, optionally `--enrollment-file /root/aim-enrollment.json`. A worker may be installed before the Master is reachable and remain CLI-only awaiting enrollment. Backend installation is on demand rather than an initial control-plane prerequisite.

## Enrollment and trust

On the Orchestrator, use Cluster or Settings → Download Enrollment Package, or:

```bash
aim-os-enroll export /root/aim-enrollment.json --ttl 900
```

Transfer the file privately to the intended Collaborator, protect it with `chmod 600`, then run:

```bash
aim-os-enroll join /root/aim-enrollment.json
```

The package contains a single-use native enrollment token, expiry, cluster execution credential, Orchestrator HTTPS endpoint and its pinned certificate. It contains no Master administrator key. The default package expires after 15 minutes. The worker validates HTTPS trust before submitting its CSR, creates its own device key, receives its mTLS certificate and workload-verification key, and waits for administrator membership approval. Remove the copied package after successful joining. Exported HTTP responses use no-store and attachment headers.

The Master supplies a TLS 1.2+ machine entry point on TCP 7845. The certificate is generated on the installed node, never baked into reusable ISO media. Its private key is mode 0600. The gateway forwards only `/aim/` machine APIs and `/health` to the existing loopback control backend; it does not serve `/control`. Worker machine control remains mTLS on TCP 7811. Raw llama.cpp RPC remains private to approved tunnels. Ensure required private-network ports are permitted in host/network firewalls; this release does not silently change firewall policy. Master management UI remains on its existing port 7800.

An Orchestrator advertise-address change requires deliberate TLS certificate renewal and redistribution of trust to its workers. Certificate renewal, fleet re-pairing, and PKI recovery are administrator operations; no silent trust-on-first-use fallback is added.

## Execution and role enforcement

The profile reconciler writes persistent systemd guards, stops/disables forbidden services, checks postconditions and journals a root-only conversion snapshot. It restores role configuration, environment ownership/modes, enablement and service states on ordinary failure, and recovers interrupted transactions on boot. It also handles AIM-managed application containers during demotion and refuses unrelated running containers. Source tests use an isolated service adapter; actual systemd/cgroup behavior needs target-machine qualification.

Orchestrators reject local llama.cpp/Ollama starts and inference diagnostics, and all central model/chat paths re-read the role manifest instead of trusting stale Solo environment/state. The Ollama-compatible library pulls public OCI model blobs directly, verifies sizes/SHA-256, resumes interrupted downloads, publishes a manifest only after compatible GGUF layers validate, and inventories/deletes models without starting Ollama. Shared blobs are preserved on deletion. Private authenticated Ollama registries are not implemented by the new downloader.

No workers means an explicit unavailable response; the Master never silently starts local inference. Independent job placement is the default. Distributed placement is explicit and uses a worker leader plus compatible peers through the existing leased mTLS tunnel fabric. It does not turn arbitrary pooled RAM/VRAM into a universally usable model device. CPU quota and optional memory ceiling are configured through an AIM compute slice. GPU readiness still depends on the existing functional hardware probes.

The worker cache supports checksum verification, bounded capacity, LRU eviction, active/pinned model protection and resumable coordinator-to-worker transfer. CLI pinning is explicit by artifact SHA-256.

```bash
aim-os-role status
aim-os-role verify
aim-os-role drain
aim-os-role drain --resume
aim-os-role pin ARTIFACT_SHA256
aim-os-role pin ARTIFACT_SHA256 --remove
aim-os-role apply collaborator --no-start --cache-gib 100 --cpu-percent 75 --memory-gib 32
aim-os-role apply orchestrator --scheduling independent
```

Root remains unrestricted, as requested. Role enforcement covers AIM-managed services, APIs and scheduling; it is not a sandbox against a root administrator or an unrestricted root program deliberately bypassing those paths. Third-party applications must use remote model providers. This release does not claim to sandbox arbitrary application internals or install every possible AI backend.

## Agents, Skills, MCP and embeddings

Agents, shared Skills, durable workflow memory and MCP definitions remain centrally managed. Agent model calls use the worker fabric. The built-in `aim_host_*` tools refer to the Orchestrator running the gateway. New `aim_worker_host` requires a named node and supports root host status/exec/read/write on that approved worker. Its payload is bound to a signed workload lease; worker requests are durably consumed once, with lifecycle records preventing unnoticed replay and allowing maintenance to detect live tool operations.

MCP definitions now carry `execution_location` (`orchestrator`, `collaborator`, `external`). Collaborator stdio definitions require `node_id`; HTTP servers use the external location. Only explicitly referenced environment values are transmitted to the selected worker over mTLS. Executables/packages must exist on the worker; AIM does not secretly install arbitrary MCP server packages there. Remote tools/resources/prompts/templates preserve their SDK schemas through the existing deferred gateway catalog and schema budget. Remote stdio sessions reconnect per operation, matching the existing gateway lifecycle; persistent interactive upstream sessions are not promised.

```json
{"id":"worker-files","transport":"stdio","command":"your-installed-mcp-server","args":[],"execution_location":"collaborator","node_id":"YOUR_WORKER_NODE_ID"}
```

The central OpenAI-compatible interface adds `/aim/v06/openai/v1/embeddings`, executed only on a compatible worker with a staged GGUF embedding model. Preparation and execution bind the workload kind to signed leases and the worker's selected engine. Open WebUI provider normalization uses the remote embedding interface rather than local SentenceTransformer embedding inference. An appropriate installed embedding model must be selected in its settings. Vision, speech, reranking and LoRA training frameworks are not newly installed by this role release; use remote integrations/worker tools for frameworks already available on your workers. The existing LoRA instruction/export workflow remains, without claiming a new training backend.

## Role changes and upgrades

Same-role installer/repair runs preserve the persisted profile, credentials, model library and draining state. Legacy Solo installations migrate to an explicitly requested Orchestrator profile and stop local inference. New role profiles refuse Solo switches and legacy pairing-based automatic conversion.

Drain and finish active inference/tools/agent runs before conversion. Demoting an Orchestrator requires `--data-migrated`, an explicit administrator acknowledgment that authoritative data was backed up/moved; the flag is not proof that an arbitrary external backup is restorable. Conversion never deletes application databases or model files. Detached credentials are retained in a root-only recovery directory and removed from active paths.

For a worker joining another cluster, first remove/revoke it on its old Orchestrator, then:

```bash
aim-os-role drain
aim-os-enroll detach --membership-revoked
# Install the new enrollment package and join; resume when ready:
aim-os-enroll join /root/new-enrollment.json
aim-os-role drain --resume
```

A detached worker can become an Orchestrator using `aim-os-role apply orchestrator`. An Orchestrator becomes an unenrolled worker with `aim-os-role apply collaborator --no-start --data-migrated`. The explicit activation path prepares the corresponding service components. Automatic promotion of ordinary Collaborators is disabled; a dedicated replicated standby Orchestrator profile is not shipped or claimed by HF7.

## Qualification

See qualification/HF7.json and the accompanying test logs for final counts. Coverage includes the previous regression suites, real stdio MCP execution, real pinned HTTPS verification, signed-payload tamper/replay rejection, profile rollback/recovery, stale Solo-state rejection, no-worker/no-fallback behavior, model-store integrity, cache eviction/resume, draining and worker embedding API ownership. DOM checks cover the new profile controls and preserve existing agent/extension/cache checks.

Pinned native llama.cpp CPU chat compilation/runtime evidence is retained from HF5/HF6. HF7 additionally exercised its actual HTTP embedding endpoint with two inputs and a tiny model; this proves protocol integration, not embedding quality. The native binary was built on Ubuntu, not inside the target Debian ISO. Remaining qualification: Debian-target ISO assembly, BIOS/UEFI and offline installation of both roles, installed-appliance systemd/cgroup rollback/reboot tests, physical GPU models/drivers, multi-machine distributed inference/fault tests, and Windows/WSL wizard execution. Do not interpret source checks or historical qualification logs as completed target hardware tests.
