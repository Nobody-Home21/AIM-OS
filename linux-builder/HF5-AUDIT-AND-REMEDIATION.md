# AIM OS r49 RC1 HF5 — engineering audit and remediation

Audit date: 2026-10-16. Application packaging revision: v57. Base product: AIM OS 0.8.1 / AIM Mesh 0.15.2.

## Release decision

**Source-qualified release candidate; full ISO/boot qualification remains outstanding.** The pinned llama.cpp source compiled successfully on Ubuntu 24.04 with the actual builder CMake configuration and with the corrected portable CPU flags. A real GGUF completed HTTP inference through the OpenAI-compatible server, including a request carrying a tool schema. This is separate from proving a Debian-target ISO, a production model's autonomous tool decisions, GPU acceleration, or a multi-node deployment.

This execution environment has UID 0 but no effective Linux capabilities. All candidate chroot workspaces are mounted `nodev`; the production allocator rejects them. It also lacks xorriso and mmdebstrap, and no Debian source ISO was attached. No bootable ISO was produced here. Build and boot success must not be inferred from source tests or the native runtime compile. See `qualification/HF5.json` for machine-readable results.

## Scope and evidence

Reviewed the Windows launcher and dependency contract; embedded Linux builder; runtime source pin and CMake configuration; target-chroot workspace/device checks; wheelhouse creation; installer and first-boot orchestration; sealed Linux and Windows cores; the application overlays; MCP registry/gateway; privileged broker; model execution services; agent harness configuration; Control Center; regression tests; and release fingerprints.

Comparative sources were the current files `Brain_RC9_7_CONTEXT_MCP_FIXED.zip` and `AI_Brain_LoRA_Studio_Aligned_v1.5.13_AUTO_MULTI_CONFIG_CORPUS_FIX(1).zip`. Relevant Brain material included trusted host access, Skill Studio publication, and deferred MCP schema budgeting. Relevant LoRA code included dataset normalization, durable jobs, performance comparison, and artifact promotion. Those projects were inspected as references; they were not deployed or modified.

The scope is a substantial engineering pass over this release. It is not an exhaustive proof that every possible feature, dependency behavior, vulnerability, or hardware combination has been implemented or verified.

## Findings and disposition

| ID | Priority | Finding and effect | Remediation / remaining qualification |
|---|---|---|---|
| A01 | High | MCP and agent execution used aimagent; model/worker units imposed filesystem and privilege restrictions. This contradicted the requested host-root operating mode. | Added an explicit `trusted-full-access` execution policy for AIM-managed agents, MCP subprocesses, worker agent, llama.cpp server/RPC, and Ollama units. Base units remain compatible; late systemd overrides set root and reset sandbox constraints. Live target UID/capability verification remains required. |
| A02 | High | Linux and Windows worker validators required `NoNewPrivileges=yes`, so the new intended policy would fail installation. | Worker checks now require the new effective policy; Windows provisioning checks kernel NoNewPrivs=0 for the worker. Coordinator broker checks retain their own existing contract. |
| A03 | High | The gateway exposed upstream tools but omitted resources, resource templates, and prompts. | Added native list/read/get forwarding, namespaced URIs/prompts, and tool-accessible resource/prompt adapters. Tested through real stdio upstream and HTTP gateway sessions. |
| A04 | High | No explicit filesystem-root callback was available to upstream MCP servers. | Gateway clients now answer roots/list with `file:///`. Tested by an upstream tool requesting roots. |
| A05 | High | Every upstream schema was returned eagerly; a large catalog could overflow model context, matching the Brain incident. | Added a conservative 12,000-byte initial schema budget, full-schema search, and call-by-name routing. A zero budget restores eager exposure. Original tool metadata and callable definitions remain available. |
| A06 | Medium | Harness application restarted nonexistent `aim-os-agent-openclaw` / `aim-os-agent-hermes` unit names. | Corrected them to `aim-os-openclaw` / `aim-os-hermes`. Native third-party harness version compatibility still needs target validation. |
| A07 | High | Registry writers only used a process-local lock; a root provisioner and API process could overwrite each other's changes. | Added flock-protected commits, disk refresh, optimistic revision checks, and regression coverage with independent Registry instances. Seeded registry ownership is handed back to aimmesh. |
| A08 | High | The privileged broker sliced each output line at 8,192 characters, corrupting longer JSON responses. | Broker now transmits the full line as ordered bounded chunks. A real child process / Unix-socket regression verifies a 24,000-character JSON field survives intact. Closed child pipes are explicitly released. |
| A09 | Medium | Local models had tool plumbing but no generic integrated model→tool→model workbench in this release. | Added an authenticated Control Center workbench and operator CLI, using the existing model broker and shared MCP gateway. Deterministic model-response fixtures verify actual host-tool execution and the returned tool message; production model autonomy is a separate gate. |
| A10 | Medium | Agent execution lacked durable task evidence and explicitly stored cross-task facts. | Added atomic run/evidence records, bounded process output, timeout/process-group cleanup, and a SQLite WAL memory store. New workbench state is host-local, not automatically replicated in HA snapshots. |
| A11 | High | `GGML_NATIVE=OFF` still enabled SSE4.2, AVX, AVX2, FMA, F16C and BMI2. The claimed portable baseline could fail on older x86-64 CPUs. | Explicitly disabled these instruction switches for the offline CPU fallback; kept native/accelerator rebuild behavior for detected target hardware. Recompiled successfully and repeated real HTTP inference. Physical old-CPU testing remains outstanding. |
| A12 | High | The ISO output guard removed existing output artifacts before the lengthy build succeeded. | Build into a private directory on the output filesystem; verify first, then publish with rollback on ordinary rename failures. Tests inject a publication failure and verify the entire prior bundle is restored. Multi-file publication is not power-loss atomic; manifest commits last. |
| A13 | High | Editing only loose core files would leave installer-consumed sealed cores, nested fingerprints and embedded builder stale. | Regenerated both sealed cores, installer fingerprints, embedded Linux builder, Windows wrapper hash, payload preflight, manifests and all checksum inventories. The release contract checks validate actual bytes. |
| A14 | Medium | Invalid Skill content types and missing/invalid timeout values could escape useful input validation. | Added Skill expansion accounting before decompression, type checks, finite timeout bounds, absolute cwd validation, bounded JSON request parsing, and clearer client errors. |
| A15 | Medium | Root policy and gateway files could survive rollback into an earlier revision and invalidate its privilege checks. | Rollback retires the generated execution overrides and gateway, while preserving models, run data, memory, identities and credentials. Windows rollback cleans the v57 policy before provisioning an older revision. Live rollback remains unqualified. |
| A16 | Medium | Training handoff had no reviewed, reproducible corpus export. | Added explicit export of selected successful task prompt/answer pairs, duplicate elimination, a SHA-256 digest, mode-0600 output, and refusal to overwrite an existing corpus. No automatic model promotion or production reload. |
| A17 | Open | Target Debian assembly, boot, hardware and application qualification cannot run in this environment. | Required before promoting the release candidate to production; see the concrete acceptance plan below. |

## Integrated capability inventory

| Capability | HF5 behavior | Availability / limits |
|---|---|---|
| Root host execution | Arbitrary argv, explicit shell invocation, arbitrary filesystem paths and normal host networking. | Delivered policy for named AIM-managed services and their descendants; host/hypervisor restrictions still apply. |
| Local model routing | Workbench calls existing `/aim/v06/openai/v1/chat/completions`; existing llama.cpp/Ollama/fabric routing remains authoritative. | Requires an installed, active model and valid interface credential. |
| Host command tools | `aim_host_exec`, `aim_host_read`, `aim_host_write`, `aim_host_status`. | No command/path/network allowlist. Time/output limits are request controls; root commands can change the appliance. |
| Shared Skills | Existing create/edit/version/import UI; gateway list/get and Markdown resources; four default operational Skills. | Seeded only when absent; existing operator Skills are retained. Skill instructions are read on demand. |
| MCP tools | stdio + Streamable HTTP, pagination, original schemas/annotations, stable names, secret environment references. | Optional servers/packages/credentials must exist or be configured. Discovery errors are exposed rather than silently hidden. |
| MCP context | Resources, templates and prompts; `file:///` roots callback; tool adapters for tool-only clients. | SDK remains pinned to mcp 1.26.0. Negotiated versions: 2024-11-05, 2025-03-26, 2025-06-18, 2025-11-25. No claim of 2026-07-28 protocol support. |
| Deferred discovery | `aim_tools_search` returns full selected schemas; `aim_tools_call` invokes discovered names with original arguments. | Initial exposure is bounded; a single enormous schema may still require selective reading and model-context planning. |
| Agent task loop | Configurable model, step count, context/output budgets and timeout; complete tool results saved as evidence; tool round compaction. | Sequential tools and one active extension job through the existing job manager. No distributed agent scheduler or automatic interrupted-run resumption. |
| Durable memory | Namespace/key upsert and literal search; SQLite WAL; explicit storage only. | Host-local. No embedding/vector search or automatic personal-data ingestion. |
| Run history | Root-only run/evidence files plus authenticated recent-run summaries. | Run records retain task/tool content. Retention/archival and HA replication are future work. |
| Training export | Reviewed run IDs → deduplicated chat JSONL + digest. | Does not install PyTorch/Axolotl, train adapters, evaluate quality or promote models. |
| Harnesses | Existing OpenClaw/Hermes native merge actions and Open WebUI/LibreChat export shapes; corrected restart targets. | Native onboarding is still required. Container clients need a reachable gateway address through an explicitly configured authenticated path. |
| ISO publication | Staged compose, existing verification, then rollback-capable artifact replacement. | Actual ISO assembly/boot not executed here. |
| CPU runtime | Exact upstream source pin, relocatable shared libraries, CPU/RPC/HTTPS and explicit baseline x86-64 flags. | Native Ubuntu compile verified; Debian ABI and physical CPU/GPU matrices remain qualification work. |

The root profile makes the existing administrator and MCP bearer credentials administrative host credentials. It does not remove authentication or publish the gateway to the LAN. No login secrets, cloud tokens, model weights or credentials are included in the release package.

## Brain and LoRA ideas applied

1. **Brain deferred tool discovery:** keep capability registration and execution intact while limiting initial schema exposure. AIM implements its own search/call tools instead of patching LibreChat source.
2. **Brain trusted host access:** explicit host-root authority with real UID reporting, argv preservation and a documented administrative credential boundary.
3. **Brain shared Skill publication:** immutable Skill versions, safe text bundles, inspectable instructions, and on-demand retrieval.
4. **LoRA durable job/evidence pattern:** keep actual task evidence rather than treating a model's answer as execution proof.
5. **LoRA corpus provenance and deduplication:** export successful reviewed examples deterministically, record hashes, and separate candidate data from production model replacement.
6. **LoRA evaluation/promotion separation:** ship a Skill explaining comparable baseline/candidate evaluation and explicit rollback-preserving promotion; do not silently deploy a training stack or claim quality improvement from speed alone.

## Operating the changes

The ISO entry points remain `Build-Image.cmd` on Windows and `linux-builder/build-image.sh` on Linux/WSL2. The bundle automatically selects the updated v57 application payload. Use the existing unique-root-password and target-disk settings. Preserve the original HF4 ZIP as your prior release copy.

Gateway installation is now part of coordinator installation and remains available as **MCP & Skills → Install / repair gateway**. It uses the target wheelhouse on ISO installations. Existing appliances require their normal install/repair workflow from the new package; they are not modified merely by extracting this ZIP.

After installing or repairing, open **Agent Workbench** in Control Center. Select an exact active model ID, enter a concrete task, and run it. Recent runs show actual completion/failure state. Use **Check service access** to inspect effective unit configuration. A service being configured as root is distinct from a successful end-to-end tool invocation.

Operator CLI examples:

```bash
sudo aim-os-agent capabilities
sudo aim-os-agent run --model YOUR_ACTIVE_MODEL_ID --prompt 'Report the current UID and available disk space using host tools; make no configuration changes.'
sudo aim-os-agent list
sudo aim-os-agent export-training --run COMPLETED_RUN_ID --output /var/lib/aim-os/training/reviewed.jsonl
```

Review task content before training export. Only explicitly selected successful user/assistant pairs are exported; private tool traces are not automatically included. The CLI refuses to overwrite an existing corpus.

Existing extension management stays on `/aim/v56/extensions`. New read routes are `/aim/v57/agents/runs` and `/aim/v57/agents/capabilities`, using the existing administrator guard. Task submission uses `/aim/v56/extensions/actions/agent-run` and the existing job manager. The local MCP endpoint stays `http://127.0.0.1:18090/mcp/` with its bearer token.

## Validation and interpretation

- Existing baseline: 122 Python tests passed before changes.
- Updated application suite: **150 tests passed**; Control Center: **11 DOM checks passed**; builder: **7 suites passed**, comprising 28 unittest cases plus two standalone regression scripts. Final package checks are recorded in `qualification/HF5.json` and adjacent logs.
- Source parsing: 42 Python files/entrypoints, 31 shell scripts and nine PowerShell scripts passed. PowerShell parsing used PowerShell 7.5.4; this does not certify Windows/WSL execution.
- The native llama.cpp compile uses commit `7e4c0a96880dae4fc4268ad441f8a6446bd5460a` / release `b10434`. Both normal and baseline-instruction builds completed. Shared-library resolution and real HTTP inference were exercised.
- The tiny GGUF smoke model generated tokens and accepted an OpenAI tool schema. It is not an agent-quality benchmark. The tool-loop regression uses deterministic model replies and real host/MCP execution, clearly separating software integration from model reasoning quality.
- FastAPI's existing `on_event` deprecation warnings remain. They do not fail the suite; a lifespan migration should be a dedicated change with restart/resource-cleanup tests.
- Build pipeline failure-injection tests use mocked git/mmdebstrap/chroot. They verify cleanup, diagnostic retention and source pin behavior; they do not replace a target Debian build.

The pinned interactive llama-cli did not exit cleanly with closed stdin during a batch-style probe. Unattended runtime checks therefore use the HTTP server and llama-bench; those checks passed. Do not treat the interactive CLI as a batch health-check command without a timeout. This upstream behavior remains a target compatibility item.

## Required target acceptance plan

1. On a normal root-capable WSL2/Linux host with a device-capable ext4 workspace, run the provided builder. Confirm target Debian wheel resolution, chroot device/toolchain checks, baseline runtime compile, loader closure, ISO composition and `verify-iso.sh` all complete. Retain actual build logs and the generated ISO manifest/checksum.
2. Boot and install the resulting image in both BIOS and UEFI VMs using a disposable target disk. Verify the selected-disk behavior, first-boot networking, one-time administrator setup, offline wheelhouse and `/control` availability.
3. Confirm `aim-os-agent capabilities` and an MCP `aim_host_status` / `id -u` call report UID 0 where expected. Verify ordinary unauthenticated HTTP requests still fail.
4. Use the production GGUF/chat template to perform a complete local-model→MCP→local-model task. Repeat with Ollama if used. Check tool errors, timeout, long output, missing model and context-budget failure paths.
5. On real CUDA/Vulkan/HIP/SYCL hardware, verify vendor drivers, backend enumeration, model loading, inference and resource reclamation. No physical accelerator was available in this session.
6. Exercise Solo→Coordinator/Worker promotion, worker reconnection, signed leases, active-request failure and HA recovery. Verify the explicitly host-local new memory/run data is handled by your backup process.
7. Test native OpenClaw/Hermes onboarding and MCP merging against the installed upstream versions; test Open WebUI/LibreChat configuration through their native interfaces. Their remote installers are still unpinned and are not covered by this source qualification.
8. Exercise install, repair and rollback from both Linux and the Windows VM workflow, preserving the prior source release and appliance backup.

## Prioritized next engineering work

| Order | Work | Acceptance condition |
|---|---|---|
| P0 | Dedicated reproducible Debian ISO/VM qualification runner | Archive a real ISO, source/target package inventories, BIOS/UEFI install logs and offline first-boot results for every release. |
| P1 | Pin and verify native agent/interface installers | Tested exact upstream versions, checksummed source artifacts, compatibility fixtures and a supported upgrade/rollback matrix. |
| P1 | Production model/tool evaluation set | Repeatable tasks measuring correct tool selection, argument validity, result grounding and failures across the actual deployed models. |
| P1 | Task cancellation, retention and restart reconciliation | Explicit cancellation kills owned subprocess groups; orphaned runs are marked interrupted; records have configurable retention. |
| P1 | Durable memory/run backup integration | Use SQLite backup/snapshots and consistent evidence inventories, then prove restore/HA behavior with actual fault injection. |
| P2 | Optional LoRA training appliance component | Explicit installation, GPU scheduling separate from inference, reviewed datasets, fixed evaluation splits, candidate quality/performance gates and reversible promotion. |
| P2 | MCP sampling/elicitation and newer protocol revision | Upgrade SDK in isolation with real compatibility fixtures; implement callbacks rather than advertising unsupported capabilities. |
| P2 | Agent scheduling and collaboration | Durable task ownership, resource-aware admission, cancellation and recovery before enabling parallel autonomous workers. |
| P2 | Observability and lifecycle modernization | Bounded retained logs, per-run metrics, OpenTelemetry integration where useful, and FastAPI lifespan migration with resource cleanup tests. |

## Primary technical references

- llama.cpp pinned source: https://github.com/ggml-org/llama.cpp/tree/7e4c0a96880dae4fc4268ad441f8a6446bd5460a
- llama.cpp server interface: https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md
- MCP tools, 2025-11-25: https://modelcontextprotocol.io/specification/2025-11-25/server/tools
- MCP resources, 2025-11-25: https://modelcontextprotocol.io/specification/2025-11-25/server/resources
- Newer MCP reference, intentionally not claimed by this SDK: https://modelcontextprotocol.io/specification/2026-07-28/server/resources
