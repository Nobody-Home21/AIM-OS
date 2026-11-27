# HF7 / application v59 — explicit universal role profiles

One ISO: select **Orchestrator** (Web UI, data, models, apps and agents; no inference) or **Collaborator** (CLI-only compute) per installation. Read `HF7-AUDIT-AND-REMEDIATION.md` (under docs in the application payload) for setup, enrollment, conversion and qualification limits. This is a source-qualified release candidate; no target Debian ISO or BIOS/UEFI boot was produced here. Older guides below describe historical behavior, including superseded Solo auto-bootstrap.

# HF6 / application v58 — root agents, shared Skills and MCP

Read `HF6-AUDIT-AND-REMEDIATION.md` (under docs in the application payload) for changes and limits. Source-qualified release candidate: no Debian-target ISO or BIOS/UEFI boot was produced here. Native pinned llama.cpp compilation and CPU HTTP inference passed. Existing guides below describe earlier milestones.

# HF5 / application v57 — root agents, shared Skills and MCP

Read `HF5-AUDIT-AND-REMEDIATION.md` (under docs in the application payload) for changes and limits. Source-qualified release candidate: no Debian-target ISO or BIOS/UEFI boot was produced here. Native pinned llama.cpp compilation and CPU HTTP inference passed. Existing guides below describe earlier milestones.

## v55 - Automatic update checks and guided Solo-to-cluster onboarding

- Added a six-hour randomized systemd timer on every unit that refreshes native package metadata and records pending package, security, held-package, and reboot-required status without installing anything.
- Added administrator-only, job-backed Check and Install actions for the local Solo/Coordinator and approved mTLS Workers. Operations are single-flight per node, use `apt` or `dnf`, never request package removal, and never reboot automatically.
- Added a polished System Updates Control Center surface with cluster totals, per-node state, package detail, job progress, last-check age, security emphasis, and Check All Nodes.
- Corrected fresh-unit presentation from Coordinator to Solo in discovery, public discovery, cluster snapshots, and overview state.
- Added Pending-unit cards, local pairing-code reveal, and a single **Make Worker & Add to Cluster** action. The UI explains that the selected local Solo becomes Coordinator and the paired remote Solo becomes Worker, and warns against simultaneous cross-approval.

## v54 - Runtime install recovery and actionable job diagnostics

- Runtime jobs retain the failing helper exit code and the most actionable bounded output line; Control Center shows the runtime target, live progress, stored error, and recent job log instead of the generic `Failed` message.
- Privileged runtime builds use a bounded four-hour client/broker timeout and report a specific timeout diagnostic if that boundary is reached.
- llama.cpp source clone/fetch operations retry transient failures while preserving the exact pinned release and commit provenance.
- llama.cpp builds use Ninja when available, select parallelism from CPU count and available system memory, and compile only AIM-supported management or worker targets.
- Duplicate operations for the same runtime are rejected while one is queued or running.
- A runtime install succeeds only after refreshed inventory proves installed/readiness state, including llama.cpp HTTPS-management tooling and loader closure.

## v53 - One-time administrator bootstrap key lifecycle

- Universal ISO installs generate a unique per-install temporary administrator key before first boot and show it on the local console login screen.
- The temporary key is accepted only by the Control Center first-run bootstrap endpoints and cannot authorize normal administrator APIs.
- First bootstrap login forces a permanent administrator-key replacement; completion updates `AIM_ADMIN_KEY` and AIM Mesh security state, removes the temporary key and console issue, clears browser bootstrap state, and requires a fresh login with the new key.
- Root welcome no longer displays persistent AIM Admin, Cluster, or Interface keys. After bootstrap completion it displays no credential at all.
- A completion marker prevents repair/reboot from regenerating or redisplaying the retired temporary credential.
- Sealed Linux/Windows shared-core archives are normalized to the installer-consumed root layout (`aim-os-v05/` + `patches/`) and validated before packaging.

# v52 — Universal Single-ISO Role Automation

- Removed ISO/build-time Solo vs Coordinator selection from the intended release workflow.
- Universal media now stages `role=auto`; first boot starts as Solo and runtime topology/pairing transitions determine Coordinator or Worker.
- Solo and Coordinator default to root password + SSH key authentication.
- Worker defaults to root SSH key-only.
- Explicit Control Center SSH enable/disable remains persistent across repair and role transitions.
- Worker pairing now reconverges the SSH policy immediately after admission.
- Public-key authentication remains an invariant in every state.
- Unique root password is mandatory for the universal image.

## 0.8.1 packaging v51 — Control Center Runtimes surface

- Adds the missing **Runtimes** navigation page to Control Center.
- Exposes coordinator-owned llama.cpp, Ollama and Docker runtime status and management actions already provided by `/aim/v05/runtimes`.
- Adds **llama.cpp -> Install / Update** for recovery/convergence of the pinned HTTPS-enabled GGUF downloader/management toolchain.
- Shows llama.cpp management-tooling readiness, HTTPS capability, runtime-loader readiness and Cluster execution scope.
- Shows active runtime jobs while install/update/start/stop/restart work is running.
- Adds an inline Models-page warning and **Open Runtimes** action when coordinator llama.cpp management tooling is not ready.
- Keeps Cluster Coordinator local llama.cpp inference disabled; inference remains worker-only.

## 0.8.1 packaging v50 — OpenSSH effective password-method fix

- Fixes Coordinator PuTTY sessions receiving only `publickey` even when password directives appeared enabled.
- Validates `AuthenticationMethods` and the root-specific `Match` context with `sshd -T -C`.
- Keeps the global/non-root SSH baseline key-only.
- Inserts a root-only policy before the first existing main-config `Match`; Coordinator uses `AuthenticationMethods any`.
- Preserves root public-key authentication in every role and troubleshooting state.
- SSH configuration changes are atomic and roll back if syntax/effective-policy validation fails.

## 0.8.1 v49

- Fixed Coordinator ISO bootstrap retaining the temporary Solo key-only SSH policy after the deferred Solo -> Coordinator role conversion.
- Role conversion now re-converges SSH authentication as part of the transaction: Coordinator defaults to root password + public-key SSH; Solo/Worker default to public-key-only.
- Explicit Control Center SSH troubleshooting overrides remain persistent across role convergence, and public-key login remains mandatory in every state.
- Added a first-boot Coordinator postcondition in ISO Builder r39 that verifies password SSH is usable and public-key SSH remains enabled before declaring bootstrap complete.

## 0.8.1 v48

- Show the complete `http://<IP>:7800/control` URL in the root-only login banner.
- Default coordinator SSH to root password + public key; retain key-only defaults for solo/worker.
- Add key-preserving, `sshd -t`-validated SSH troubleshooting controls for coordinator/approved workers in Control Center Settings over the existing mTLS management plane.

# AIM OS 0.8.1 v47 — AIM Mesh 0.15.2 synchronization

- Promotes AIM Mesh 0.15.2 as the exact supported Mesh release and embeds one canonical byte-identical archive in Linux, Windows-VM, and top-level payload locations.
- Replaces broad `0.15.*` acceptance with an exact 0.15.2 runtime gate and a machine-readable compatibility contract covering AIM OS pairing, architecture, API contract, build identity, and required security capabilities.
- Standard `--aim-mesh-source` now accepts only the canonical 0.15.2 archive SHA-256. Non-canonical development sources require the explicit `--allow-development-mesh-source` flag and still must pass the full release-manifest/checksum contract.
- Carries forward the RFC 5280 SKI/AKI and strict-runtime private-PKI fixes required by Python 3.13/OpenSSL.
- Builder preflight now validates the nested AIM Mesh release manifest/checksums and confirms all embedded Mesh copies are identical.

## v46 - Full topology and Network Configuration action fixes

- Made **View Full Topology** a functional navigation action that awaits Cluster-page rendering, scrolls to the full-topology anchor, and displays the coordinator plus every enrolled worker rather than reusing the bounded dashboard preview.
- Replaced decorative Network Configuration tags with real accessible buttons for DHCP, Static IP, DNS, Gateway, VLAN, Hostname and Cluster Sync on Overview and Network surfaces.
- Wired each network tag to the corresponding editor action: mode selection for DHCP/Static, field focus for DNS/Gateway/VLAN/Hostname, and live-state reload for Cluster Sync.
- Preserved transactional safety: selecting a network action does not apply configuration, existing edits remain dirty until explicitly applied, and destructive refresh/sync/node-switch operations require confirmation before discarding unsaved values.
- Disabled static-only fields while DHCP is selected without deleting their staged values, and kept selected network/model filters in session state across Control Center repaint/navigation.
- Added Linux/Windows release checks and manifest qualification flags for the v46 topology/network interaction contract.

## v45 - Root welcome and Control Center interaction fixes

- Added a root-only interactive login banner with current IP, hostname, AIM Admin Key, AIM Cluster Key and AIM Interface Key; non-root sessions never run the credential banner helper.
- Renamed the first-class reduced-refusal model category to **Unrestricted** and added `unhinged` synonyms while retaining `uncensored` as a backward-compatible API alias.
- Made **Ollama Library** selectable before Ollama is installed; public catalog browsing is runtime-independent and model installation auto-installs/starts the optional loopback Ollama runtime as needed.
- Made **GGUF only** an actual Hugging Face discovery toggle. Strict mode requires the GGUF repository tag; off mode broadens repository search but still admits only repositories containing real deployable GGUF artifacts.
- Preserved dirty Network/Hostname form state across the 5-second Control Center heartbeat so typed changes are not erased before Apply.
- Added permanent redirects from `/ControlAIM`, `/controlaim` and `/Control` aliases to canonical `/control`.

## v44 - Pentest and Unrestricted model categories

- Added first-class **Pentest** and **Unrestricted** chips to the shared llama.cpp/Hugging Face and Ollama model browser.
- Added normalized synonym/tag classification for penetration testing, hacking, infosec/cybersecurity, offensive security/red-team, CTF, exploit/vulnerability and related security-model metadata.
- Added normalized synonym/tag classification for uncensored, unfiltered, unrestricted, unbound/unrestrained, abliterated, heretic, refusal-free/no-refusal, no-guardrails and related reduced-refusal model metadata.
- Added bounded targeted Hugging Face and Ollama discovery rounds for specialist vocabulary so category results are not limited to whichever matching model happens to appear on a generic popularity page.
- Preserved the exact existing hardware-fit, storage, throughput, compute-filter, secure-sharding, quantization and Auto Optimize path; the new categories cannot bypass compatibility admission.
- Added Linux/Windows Control Center release checks for both new category markers and advanced Windows staged transport to packaging revision v44.

## v43 - deterministic worker resource reclamation

- Made the worker llama.cpp execution service ephemeral per request: every success, failure, timeout and cancellation converges through the same verified cgroup release path.
- Added a hard cleanup fallback that SIGKILLs all residual processes in `aim-os-execution-llama.service` if normal stop does not quiesce within 15 seconds.
- Changed the execution unit from `Restart=on-failure` to `Restart=no`, with explicit `KillMode=control-group`, `SendSIGKILL=yes`, `TimeoutStopSec=15s`, and core-dump suppression.
- Added pre-prepare cleanup so the next model/context is never started on top of a previous execution cgroup.
- Added coordinator-side unconditional release before a worker slot is unlocked, plus `/execution/stop` fallback for rolling-upgrade compatibility.
- Added per-request secure shard-peer RPC shutdown and peer reservation accounting so cleanup cannot stop a peer used by another concurrent request.
- Added persisted resource-release receipts with before/after systemd memory/task accounting and a Control Center `RESOURCES RELEASED` status.
- Deliberately retain Linux filesystem page cache; AIM OS does not use global `drop_caches` because page cache is reclaimable and improves model reload performance.

# v42 - Hardware Inventory UI Refinement

- Replaced raw `state.detail` JSON rendering in Hardware > Maintenance controls with concise convergence status text.
- Added a polished Detected devices inventory with device kind, description, vendor/device ID, PCI address, kernel driver and IOMMU group.
- Added responsive wrapping/min-width guards to hardware cards and key/value fields to prevent PCI modalias or other long identifiers from overflowing the Control Center.
- Retained all v41 offline-first hardware discovery, remediation and scheduler-admission behavior unchanged.

# v41 - Hardware Enablement Plane

- Added offline-first CPU/PCI/USB/network/storage/GPU/Secure-Boot/firmware inventory and persistent hardware fingerprinting.
- Added an independent low-priority `maintenance` plane with systemd timer, hotplug activation, retry/defer states and no boot/network dependency.
- Added apt/dnf package resolution for firmware, physical-host CPU microcode, kernel-extra modules, NVIDIA CUDA, AMD HIP/Vulkan and Intel SYCL/Vulkan enablement.
- Added cryptographically verified offline hardware-pack ingestion with trust-before-payload-extraction, archive type/path safety, complete signed-manifest coverage, host compatibility declarations, SHA-256/size verification, alias-aware package resolution and a source-identity verification cache.
- Added exact llama.cpp backend builds for CPU/CUDA/HIP/Vulkan/SYCL and transactional backend reconciliation that yields to active inference/package-manager work.
- Added accelerator scheduler admission only after the vendor functional probe, activated backend artifacts and AIM's managed `llama-server --list-devices` probe all agree; Cluster coordinator hardware never contributes execution capacity. Processing accelerators/NPUs are inventoried but scheduler-withheld until a certified backend exists.
- Added administrator Hardware Control Center/API surfaces with asynchronous Rescan/Retry/Pause/Resume plus installation-plan and bounded maintenance-receipt views.
- Added immediate background convergence hints after AIM network commit/rollback in addition to PCI/DRM/USB hotplug and the completion-relative three-minute retry timer.
- Added rollback retirement of v41 maintenance units while preserving hardware state/receipts.

## v40 - live per-worker inference token telemetry

- Added a persistent worker inference telemetry ledger with active request/model/stage, prompt tokens consumed, output tokens generated, request total, elapsed time, prompt-eval tok/s, generation tok/s, cumulative totals, and bounded recent history.
- Added a worker-authenticated `/aim/v40/node/inference-telemetry` endpoint and coordinator-admin `/aim/v40/workers/token-telemetry` aggregator.
- Added a one-second lightweight Cluster-page token refresh that is separate from the heavier five-second appliance snapshot.
- Final request accounting is reconciled to llama.cpp usage/timing values; in-progress counters are sampled only from the worker's loopback llama.cpp metrics endpoint.
- Secure shard peers are identified as compute assistants while token ownership remains with the execution leader, preventing duplicate accounting.
- Advanced the Windows revision-scoped release transport to v40 and resealed both shared-core payloads.

## v39 - functional compute filters + transactional ifupdown backend

- Converted the Control Center CPU-friendly/GPU-accelerated decorations into functional compute filters with active-state toggling, request/cache isolation, stale-response safety, and propagation through Auto Optimize/install, plus immediate browser-surface repaint independent of Installed Model Library latency.
- CPU-friendly discovery now proves model fit against RAM-only capacity even on GPU-equipped workers; GPU-accelerated discovery requires healthy GPU/VRAM participation. Both Hugging Face GGUF and Ollama catalog paths enforce the selected filter.
- Added classic Debian `ifupdown` detection/status/apply/rollback support. AIM OS snapshots and transactionally takes over only the selected interface's IPv4 stanza through an AIM-owned interfaces.d drop-in; exact prior files are restored by the existing persistent 90-second rollback mechanism.
- Existing VLAN interfaces remain configurable, while new VLAN-link creation stays limited to NetworkManager/netplan.
- Advanced the Windows revision-scoped release transport to v39 and resealed both shared-core payloads with matching helper fingerprints.

## v38 - release-integrity fingerprint correction

- Corrected `EXPECTED_HELPER_SHA256` in the Windows VM provisioner and Linux install/repair scripts to the authoritative v37/v38 helper SHA-256 `64b1ae14eef1b65b37d151c0da1f714694ca63cd34d11add9d7d48cb561069ad`.
- Confirmed the loose helper, Windows sealed-core helper, and Linux sealed-core helper are byte-identical before updating the release metadata.
- Advanced the Windows packaging revision to v38 so revision-scoped transport does not reuse a previously staged v37 payload.
- No runtime feature code changed; v38 retains all v37 networkd, model-browser, fit-discovery, and transactional model-removal behavior.

## v37 - systemd-networkd + model browser/lifecycle integrity

- Added transactional `systemd-networkd` IPv4 write support to Control Center networking, using an AIM-owned early `.network` overlay and the existing persistent 90-second rollback/commit contract. Existing VLAN interfaces are supported; new VLAN-link creation remains NetworkManager/netplan-only.
- Fixed model category/runtime selection becoming unresponsive under the five-second Control Center refresh loop by de-duplicating same-query requests, sequencing responses, caching completed queries briefly, and forcing one deliberate refresh for each user selection.
- Changed GGUF/Ollama recommendation memory fitting from a fragile instantaneous-free-memory gate to a conservative hardware-fit budget with total-RAM fallback. Runtime load-time fitting remains authoritative.
- Expanded Hugging Face GGUF discovery with bounded category/compact-size query rounds, round-robin candidate merging, a larger detail window, and explicit storage/compute/throughput rejection diagnostics.
- Added Installed Model Library Remove and Reconcile References controls.
- Made deletion transactional across authoritative runtime inventory, `active-models.json`, secure-fabric `artifacts-v06.json`, Autopilot desired-model/usage state, and OpenClaw/Hermes exact model selections. Consumer reselection interlocks persist across later reconciliation until an active model is explicitly selected.
- Kept cluster coordinator llama.cpp execution disabled during model deletion instead of restarting the local router.
- Bumped Windows packaging revision to v37 and resealed both Windows and Linux shared-core payloads with the corrected common sources.

## v36 - Windows coordinator advertise-host readback hotfix

- Fixed a Windows repair false-negative after successful coordinator provisioning when `AIM_ADVERTISE_HOST` readback returned no parseable value through the nested remote `sh -c`/pipeline command path.
- Replaced the fragile nested shell expression with a quote-safe single-key `grep`; the Windows wrapper now parses the keyed IPv4 value locally and tolerates Vagrant output prefixes.
- Added bounded readback retries and concise host-visible diagnostics while preserving the fail-closed policy: the worker is never reprovisioned against a guessed coordinator address.
- Bumped the Windows packaging revision to v36 so full restaging receives a clean revision-scoped release transport.

## v35 - revision-scoped transport and fail-safe transaction hardening

- Windows release staging is packaging-revision scoped (`.aim-os-release/0.8.1/<revision>/payload`) so a stale 0.8.1 payload cannot shadow a newer provisioner. Host repair preflights and self-heals only from a coherent exact-hash AIM Mesh/shared-core pair; the guest independently selects by both release fingerprints.
- Repair carries the coordinator's current advertised IPv4 address to worker provisioning and dynamically validates the current worker mTLS endpoint, preserving cluster repair after DHCP/static re-addressing.
- First-time/custom client API-key rotation now restores the exact pre-rotation authority/consumer files on any managed-consumer failure, including helper `SystemExit` failures.
- Network rollback now uses a persistent systemd timer/service pair, survives reboot, is armed before disruptive activation, and stays fail-closed until restoration succeeds; commit refuses to delete recovery state unless the timer is disarmed.
- Network validation excludes additional virtual/container/tunnel interfaces, requires usable IPv4 addresses/DNS/gateways, and requires a static gateway to reside on the configured subnet.
- Worker disk telemetry follows `/var/cache/aim-os` when present rather than assuming the root filesystem.
- Hugging Face and remote Ollama model recommendations now include coordinator authoritative-storage headroom and suppress downloads that cannot safely fit. Installed Ollama models remain visible even when free space is low.

## v34 - network inventory role-resolution hotfix

- Fixed `aim-os-node-helper-v05 network status` crashing with `NameError: current_role is not defined`; all v32/v33 network operations now use the helper's canonical `role()` authority.
- Fixed the related coordinator/worker network apply, rollback, advertise-host reconciliation and role-service restart paths that referenced the same nonexistent symbol.
- Added a canonical helper-path constant for deferred worker pairing, closing a second unresolved-global defect (`HELPER`) that could fail after consuming a pairing code.
- Added direct privileged network-status validation and release-time unresolved-global scanning so this class of runtime-only symbol error is caught before packaging.

## v33 - dual model catalogs, storage visibility and persistent API-key rotation

- Added the same search/category/hardware-fit/quantization workflow for an installed Ollama runtime that v32 provides for Hugging Face GGUF. Unknown-size and non-local Ollama variants are excluded rather than guessed.
- Cluster-mode Ollama remains a loopback coordinator catalog/model store. Pulled models must resolve to a readable local GGUF blob before the job succeeds; compatible artifacts are staged through the existing signed/mTLS AIM worker fabric, preserving secure combined-compute behavior without claiming native Ollama multi-host RPC.
- Provisioning now respects an already-installed Ollama coordinator runtime instead of automatically adding llama.cpp management tooling. Validators accept either healthy Ollama management/catalog service or HTTPS-ready llama.cpp management tooling while retaining worker-only Cluster execution.
- Added coordinator authoritative data-store capacity (used/available/percent) to Overview/Cluster and minimal worker free-disk telemetry to worker cards/topology.
- Added administrator-controlled `AIM_INTERFACE_KEY` rotation with bounded broker stdin, atomic persistent storage, live broker authority, automatic AIM-managed Open WebUI/OpenClaw/Hermes convergence, rollback if a managed consumer fails, and safe fingerprint-only status.
- Windows repair/provisioning now preserves an existing custom `AIM_INTERFACE_KEY` instead of resetting it to the historical join-key-derived default.

## v32 - Control Center appliance UI, dynamic launchers, cluster networking and GGUF fit intelligence

- Rebuilt the embedded Control Center to the approved dark product design: persistent sidebar, live cluster metrics, launch-app cards, network configuration, Hugging Face GGUF discovery, Smart Optimization and cluster topology.
- Added dynamic Open WebUI, Open Claw and Hermes launchers. A launcher is emitted only while its interface/agent is installed, configured, running, healthy and reachable via the coordinator private IPv4 address; removal/reinstall/readiness failure hides it automatically.
- Open WebUI readiness now uses `/health`. Open Claw's AIM-owned service binds to the LAN gateway mode while retaining OpenClaw authentication enforcement. Hermes gains a dedicated LAN dashboard unit that is created only when a supported basic/OAuth/OIDC dashboard auth provider is configured.
- Added cluster-aware network inventory and transactional configuration APIs for DHCP/static IPv4, DNS, gateway, VLAN and hostname. NetworkManager and netplan are supported for writes; unsupported managers are read-only. Every change arms a node-local 90-second rollback before disruptive activation and requires explicit commit. DHCP may use explicit DNS overrides without abandoning DHCP addressing, and pending transactions survive a Control Center reconnect.
- Added worker network control routes behind the existing cluster-auth/mTLS control plane and a coordinator aggregation/proxy API. Re-addressing can update AIM advertise/bind state, rewrite the role-specific systemd unit against the assigned address, preserve boot-enable policy, and restore prior coordinator/self URL state on rollback.
- Added Hugging Face GGUF discovery by category/search, quant/file-size inspection, hardware-fit filtering, minimum performance filtering and recommended quant selection. Combined-memory fits are offered only when multiple workers advertise the secure tunnel plus high-value fabric required by AIM OS secure sharding.
- Added Smart Optimization API and one-click model optimization/deployment. The optimizer preserves the no-synthetic-token-ceiling context policy, capacity/load-aware scheduling, secure worker placement and raw-RPC-disabled production policy.
- Added v32 release validation for Control Center markers, dynamic launcher registry, transactional network inventory and optimization contract.

## v31 - stale worker execution-unit convergence

- Fixed Windows/Linux post-repair worker validation failing on an inactive per-request `aim-os-execution-llama.service` left by v29. The observed `--fit-ctx 1792` command line is the pre-v30 dynamic minimum-context policy; v30 backend repair stopped the service but left the old unit file in place for the validator to inspect.
- Worker backend convergence now removes the transient execution unit and its `execution-v06.json` request metadata after quiescing it. Cached GGUF model artifacts remain preserved. The next signed execution prepare recreates the unit from the current no-AIM-token-ceiling policy.
- Worker validation continues to fail closed on a live/current unit unless it uses model-native `--ctx-size 0`, automatic fitting, the one-token fit floor, unlimited default prediction, and a single execution slot. The validator message now calls out stale pre-v30 request units explicitly.

## v30 - capacity-driven context admission / no AIM OS token ceiling

- Removed the coordinator's synthetic generation reserve (`max(1024, prompt*25%) + 256`) from Cluster admission. A 2048-context model is no longer rejected merely because AIM OS estimated a 2304-token minimum.
- GGUF `context_length` metadata is now telemetry, not a coordinator-side hard rejection gate. The selected worker starts llama.cpp with model-native `--ctx-size 0` plus host/device `--fit`; the runtime's actual allocated context is authoritative.
- Reduced AIM OS's auto-fit floor from 512 tokens to one token so AIM OS itself does not impose a context-size floor beyond what llama.cpp/model/host reality requires.
- Worker execution is explicitly single-slot (`--parallel 1`) because AIM OS already serializes prepare→chat per worker; the full fitted context therefore belongs to the active request instead of being divided among unused llama.cpp slots.
- Worker llama.cpp uses explicit unlimited prediction (`--n-predict -1`). Omitted `max_tokens` has no AIM OS generation-token cap. A caller-supplied `max_tokens` remains an upper bound and is clamped only when exact remaining runtime context is smaller.
- Added tokenizer/chat-template-aware admission using llama.cpp b10434 `/v1/chat/completions/input_tokens` after model load. AIM OS rejects only when the rendered prompt itself consumes all actually allocated context; if counting is unavailable, AIM OS defers to llama.cpp instead of rejecting from an estimate.
- Context-capacity failures are promoted as explicit 413 errors containing the allocated worker context and exact input count when available.
- Solo-mode llama.cpp routing now follows the same caller-ceiling semantics: omitted `max_tokens` is unbounded by AIM OS, while an explicit positive value is forwarded only as the caller's generation ceiling.

## v29 - coordinator runtime-layout convergence

- Fixed a deterministic v28 false-negative where `ensure_llama_management_tooling()` could report a reused coordinator toolchain as ready without writing `.aim-os-runtime-layout.json`, while the runtime API required that marker and therefore reported `management_tooling_ready=false`.
- Coordinator reuse now validates both dynamic-loader closure and the real ELF `$ORIGIN` RPATH/RUNPATH contract before writing runtime-layout metadata.
- Legacy AIM-managed absolute build/staging RPATHs are repaired in place only when unresolved sonames are already present in the managed `build/bin`; missing external dependencies continue to fail closed into the transactional rebuild path.
- Coordinator readiness now verifies the actual cpp-httplib HTTPS build capability and executable probe on reuse instead of trusting marker files alone.
- Runtime status now requires the unified `llama` executable to resolve beneath `/opt/llama.cpp` before coordinator management tooling can be reported ready.

## v28 - post-provision convergence and validation diagnostics

- Fixed a Windows repair false-negative where provisioning completed successfully but coordinator contract validation ran before the repaired worker had converged in the coordinator's native heartbeat cache. The validator now drives the authenticated Cluster reconcile path and waits for an Approved + Online worker before asserting overview/fabric health.
- Cluster-mode Control Center worker inventory now uses the AIM OS fabric executor's live authenticated mTLS probe as the authoritative health signal. A successful worker compute/activity probe can no longer be overridden by a stale AIM Mesh `healthy=false` heartbeat value.
- Windows coordinator/worker validation retries bounded non-zero convergence failures and promotes `AIM_OS_V081_CHECK_FAILED`, assertion, mTLS, loader, certificate and contract-mismatch details into the host-visible PowerShell exception.
- AIM Mesh v0.15 OTA and stack-transport endpoint checks now fail with structured validation markers rather than exiting under `set -e` without identifying the failed contract.
- Role convergence checks systemd `LoadState` before disabling services from another role, suppressing benign `Unit file ... does not exist` messages without hiding failures for units that actually exist.

## v27 - relocatable llama.cpp shared-library runtime

- Fixed worker execution failing with `libllama-server-impl.so: cannot open shared object file` after a successful v26 source build. The transactional build swap moved a CMake build directory whose absolute build RUNPATH still named the deleted staging directory.
- Added `CMAKE_BUILD_RPATH_USE_ORIGIN=ON` plus `$ORIGIN` install-RPATH policy for all AIM-managed llama.cpp builds while keeping upstream shared-library semantics explicit.
- Validate dynamic-loader closure for every AIM-managed llama.cpp executable before activation and again after the staging→live swap. A post-swap loader failure now rolls back exactly like a missing binary.
- Added narrowly-scoped in-place recovery for v25/v26 builds: `patchelf` is used only when all unresolved `.so` dependencies already exist beside the managed binary; missing external/system/CUDA libraries are never masked.
- Worker and coordinator readiness now require a validated runtime-layout marker instead of treating a present symlink as sufficient. Live validators also reject any `ldd` `=> not found` result.
- Worker execution, raw-RPC lab, and Solo llama.cpp services now rate-limit restart storms and reset the systemd failed state only when AIM OS intentionally starts/reconfigures them. The worker execution unit is explicitly disabled at boot and started only by a signed prepare flow.

## v26 - worker execution-profile and HTTPS-validation correction

- Corrected the v25 worker convergence contract: workers require `llama-server` plus `ggml-rpc-server`, not coordinator-only `llama`, `llama-cli`, `llama-bench`, or OpenSSL-enabled downloader tooling.
- Worker builds are target-scoped, transactional, and `LLAMA_OPENSSL=OFF`; AIM Mesh mTLS remains the network security boundary and llama.cpp execution remains loopback-only.
- Existing/partial worker builds are probed without emitting false fatal errors; a server+RPC build can now be relinked without a source rebuild.
- Removed obsolete worker HTTPS markers and compute-tree management links left by v25 while preserving unrelated operator/coordinator binaries.
- Replaced direct `ldd` OpenSSL heuristics for coordinator management builds with verification of the upstream `CPPHTTPLIB_OPENSSL_SUPPORT` compile capability plus an executable probe.
- Removed the unsafe `llama-cli -> llama` compatibility fallback: the unified app is a subcommand dispatcher, not an argv0-compatible CLI replacement.
- Added worker execution-profile/provenance validation on both Windows VM and native Linux validation paths.

## 0.8.1 packaging hotfix v25 - worker repair idempotency and deterministic llama.cpp source

- Fixed v24 worker sanitation incorrectly treating the current `/opt/aim-os/compute/llama.cpp` symlinks as legacy user-facing binaries. Repeated repair now preserves and reuses the managed worker backend instead of forcing a source rebuild.
- Added worker-link recovery from the existing managed build before compilation, including separate compute HTTPS-verification state.
- Enforced role-specific llama.cpp binary provenance: coordinator model/service operations must resolve under `/opt/llama.cpp`, while worker execution/RPC binaries must resolve under `/opt/aim-os/compute/llama.cpp`; stale cross-role PATH links can no longer satisfy readiness.
- The laboratory raw-RPC installer now converges the complete worker backend instead of replacing the shared compute build tree with an RPC-only build.
- Made llama.cpp rebuilds transactional: configure/build/validation occurs in a unique staging tree and the live build is replaced only after all required binaries validate; a post-swap failure restores the prior build and links.
- Pinned AIM-managed source builds to llama.cpp release `b10434`, commit `7e4c0a96880dae4fc4268ad441f8a6446bd5460a`, instead of mutable upstream `master`; disabled tests/examples/UI for the runtime build and reduced build parallelism on low-memory guests.
- Fixed Windows repair failure extraction for Vagrant machine-prefixed output (`worker: ...` / `coordinator: ...`) and added CMake/compiler/OOM/disk-space failure signatures to the promoted summary.
- Worker enrollment now fails explicitly if the issued fabric identity never appears in coordinator membership/nodes or never converges to the expected mTLS fabric endpoint; Windows and native Linux no longer print a success marker after an exhausted registration wait.
- Rebuilt both sealed shared-core payloads and refreshed every Windows/Linux archive and embedded-helper fingerprint gate without weakening integrity checks.

## 0.8.1 packaging hotfix v24 - deep release-candidate hardening

- Corrected Cluster capacity accounting so coordinator CPU/RAM/accelerators are excluded from execution-plane capacity; Solo mode still includes local compute.
- Scheduler load now includes live inference workloads, and coordinator-local in-flight accounting prefers idle execution leaders during concurrent request routing.
- Corrected safe pre-response retry attribution: a retry now excludes the exact worker that returned the retryable failure instead of assuming membership-list order matches the scheduled leader. AIM OS no longer fences or marks an unrelated healthy worker offline during this retry path.
- Worker artifact staging now requires a positive signed artifact size, enforces that bound while streaming, and returns `413` before writing beyond the authorized byte count; final size and SHA-256 must both match the signed lease.
- Cluster telemetry starts at request acceptance, preserving policy/routing/no-worker failures in the execution trace with failure latency instead of dropping requests that fail before worker dispatch.
- Added per-worker prepare→chat serialization plus a worker-side signed request/model reservation. Prepare/chat now bind request ID, GGUF digest, context requirement and secure-peer count, reject overlapping or mismatched execution, and clean the selected worker after any unsuccessful prepare attempt—including an ambiguous lost prepare response—so stale reservations do not strand the singleton execution slot.
- Worker activity now exposes `active_execution_reservations` and counts a prepared/reserved singleton execution slot as live workload pressure without double-counting it once inference begins.
- AIM Fabric workload authorization now fails closed if the AIM Mesh asymmetric lease signer is unavailable; the 0.8.1 release no longer downgrades to legacy administrator-key/HMAC workload leases.
- mTLS worker LAN discovery now advertises HTTPS agent endpoints. Policy-disabled raw llama.cpp RPC no longer publishes a routable endpoint; secure sharding explicitly reports ephemeral loopback tunnel behavior.
- Native Linux installation and repair now hash-gate the sealed shared core before extraction and use it as the authoritative privileged/runtime source, with embedded helper/patcher fingerprint checks.
- Native Linux no longer mutates UFW/firewalld unless `--configure-firewall` is explicitly supplied; coordinator URL normalization and advertise-address handling were hardened against malformed values and empty address discovery.
- The independent Linux witness installer now verifies the bundled AIM Mesh archive before extraction.
- Removed the unused `patch-security-runtime-v8.py` AIM Mesh 0.13-era migration patcher from the 0.15.1 release payload; no current install/repair path invoked it, and retaining obsolete mutation code only widened the release surface.
- Corrected rollback semantics: Windows now restores the preceding extension, provisioner, AIM Mesh 0.15.1 payload and sealed shared-core backups as one coherent set; Linux refuses destructive rollback when the original AIM Mesh entry-point backups are unavailable. The obsolete bundled AIM Mesh 0.13 runtime was removed so major-version downgrade cannot be triggered accidentally from the current release.
- Tightened rollback provenance: Windows selects all rollback artifacts from one common installer timestamp and refuses partial/cross-timestamp sets; Linux additionally requires the selected AIM Mesh coordinator/agent backups to match the exact bundled 0.15.1 base-entrypoint SHA-256 values before destructive rollback.
- Hardened privileged/state boundaries: atomic AIM OS JSON state writes are created mode `0600`; root-owned environment/pairing/role state changes use same-directory atomic replacement with required ownership/modes; root environment mutations reject NUL/CR/LF injection; and the role-conversion helper now imports `secrets` before fresh coordinator secret generation. Fabric bootstrap redacts the enrollment token from helper logs, and worker-unit generation can no longer persist an enrollment token in systemd `ExecStart`.
- Closed remaining local credential/process-boundary leaks: sensitive pairing payloads now cross the permissioned privileged-broker socket and enter the root helper through bounded stdin instead of helper argv; native Linux accepts strict private secret-file inputs, uses private curl header files, and keeps the one-time fabric bootstrap token out of child-process argv. The native Linux validator uses the same header-file pattern.
- Windows lab provisioning/validation now uses private curl header files, coordinator validation reads its configured administrator key inside the guest instead of embedding it in the Vagrant validation command, and its temporary mTLS self-test output is collision-safe. The legacy enrollment patch migrates existing V8 blocks to V9 so repaired guests also stop putting the join credential in curl arguments. Windows environment-file convergence now rejects control characters and uses same-directory atomic replacement.
- Hardened concurrent state/config replacement by using unique same-directory temporary files before atomic replacement, preserving the intended final ownership/mode while eliminating fixed-temp-name races.
- Completed the root-helper atomicity sweep: legacy systemd unit files, runtime/model-consumer receipts, migration reports, Docker repository configuration, application manifests and interface environment files now use the same atomic replacement primitive instead of direct truncate-and-rewrite updates.
- Extended atomic install/repair semantics into the AIM Mesh extension and enrollment patchers: deployed helper/modules/units and patched provisioner text now use unique same-directory replacement, preserving target mode/ownership where required and refusing symlinked enrollment-provisioner targets.
- Hardened privileged-broker framing: helper argv rejects CR/LF control characters, JSON request encoding no longer expands non-ASCII stdin unexpectedly, sensitive stdin is fed concurrently rather than before output draining, and the helper timeout starts before stdin transfer so a non-reading child cannot hang the broker indefinitely.
- Kept Docker-managed interface/application environment values out of transient `docker run` argv/logs by placing them in unique mode-`0600` one-shot `/run/aim-os/docker-env-*.env` files that are removed after container creation. Custom app manifests, which may contain environment secrets, now cross the privileged broker via bounded stdin rather than helper argv/job logs. Pairing commit payloads are now volatile mode-`0600` files under `/run/aim-os`, keyed by a unique non-secret commit ID; the transient systemd unit uses the same ID, and a scheduling failure removes the commit, rolls back pairing-code consumption, and reports failure instead of a false scheduled-success response.
- Converged stale 0.8.0 runtime status strings and current quick-start/API/operations/support documentation; removed obsolete machine-specific Windows quick-start paths.
- Extended Windows/Linux live validators for worker inference activity, Cluster capacity semantics, and raw-RPC policy status.

## 0.8.1 packaging hotfix v23 - cluster live telemetry convergence

- Fixed Cluster-mode inference telemetry not being connected to the Control Center `TelemetryStore`; successful worker-only fabric requests now populate request traces, recent inference performance, observed token totals, prompt throughput, and generation throughput.
- Cluster request traces now use the fabric request ID and identify the secure worker execution plane, selected execution leader, model staging, execution preparation, inference, and completion/failure.
- Worker activity now separates live inference requests from management jobs instead of labeling only the management-job queue as `active jobs`.
- Raw llama.cpp RPC remains disabled by commercial policy. Secure multi-worker topology continues to use AIM-managed authenticated transport/tunnels; this telemetry fix does not enable raw network RPC.

## 0.8.1 packaging hotfix v22 - sealed shared-core fingerprint convergence

- Fixed deterministic Windows coordinator/worker provisioning failure caused by stale `EXPECTED_SHARED_CORE_SHA256`, `EXPECTED_HELPER_SHA256`, and `EXPECTED_PATCHER_SHA256` constants in `provision-windows-vm.sh` after the sealed shared-core payload was regenerated.
- The Windows installer now validates the AIM Mesh archive, sealed shared-core archive, privileged helper, extension patcher, and enrollment patcher against the guest provisioner's release constants **before** mutating the target Vagrant project.
- Windows repair now promotes structured guest failure details (`ERROR`, role, line, and failing command) into the host-visible failure summary while retaining the complete redacted Vagrant log.
- No trust checks were weakened: archive and embedded-component SHA-256 gates remain mandatory; this hotfix makes the gates describe the artifacts actually shipped in the matched 0.8.1 package.

## 0.8.1 packaging hotfix - Open WebUI execution ancestry

- Fixed native Open WebUI installation under the privileged broker's `UMask=0077` by explicitly normalizing `/opt/aim-os`, `/opt/aim-os/interfaces`, `/opt/aim-os/python`, and the Open WebUI install root to mode `0755` before service-account validation.
- Prevented an optional Open WebUI path `PermissionError` from escaping `interfaces_agents` discovery and degrading the entire coordinator health summary; the component now reports `discovery_error` and `requires_setup` instead.
- Existing failed native Open WebUI installs can be recovered by deploying this package (or running its repair flow) and retrying the Open WebUI native install action.

- **v20 hotfix:** coordinator Diagnostics and Overview/background-sync observation now fail soft per probe instead of returning a generic HTTP 500 when one optional collector raises; responses include `status`, `degraded`, and `probe_errors`, and the Control Center reports `Coordinator degraded` / `Synced with warnings` rather than `Disconnected` while the coordinator remains reachable. Dedicated management/action endpoints keep their existing hard-failure semantics.
- **v19 hotfix:** fixed Windows coordinator contract validation failing immediately after `mesh_version` with `setpriv: setresuid failed: Operation not permitted`; the validator remains unprivileged and uses passwordless Vagrant sudo only to launch `setpriv`, which immediately drops to `aimmesh`, initializes service groups, sets `no_new_privs`, and executes the local privileged-broker regression. Runtime service sandboxing and the no-sudo broker architecture are unchanged.
- **v18 hotfix:** fixed `status=226/NAMESPACE` on the canonical coordinator/HA services when `/var/cache/aim-os` did not exist before systemd evaluated `ReadWritePaths=`. Windows provisioning now converges required state/cache directories before hardened service activation; the sealed extension patcher does so for every role; and later helper-driven role conversions self-heal the same paths without weakening `NoNewPrivileges`.
- Windows Vagrant release payloads now use an unshadowed project-root transport (`.aim-os-release/0.8.1/payload`) so a nested `/vagrant/aim-os` mount cannot hide the sealed shared core or AIM Mesh archive.
- Guest provisioning preflights and SHA-256 verifies both authoritative release archives before any APT/package mutation; missing transport payloads fail fast with an explicit re-stage instruction.
- Guest failure diagnostics now show the `/vagrant` and `/vagrant/aim-os` mount sources plus both release/legacy payload directories.
- **v16 hotfix:** Windows repair now treats the packaged shared-core ZIP as the sealed privileged source instead of trusting the loose `/vagrant/aim-os-v05` tree; installer staging and guest extraction are SHA-256 verified.
- Added embedded helper/patcher fingerprint gates so a stale synced extension cannot silently survive an in-place upgrade.
- Made the root Windows provisioner the final systemd authority for coordinator/worker units and verify both systemd `NoNewPrivileges=yes` and the live kernel `NoNewPrivs: 1` process bit after restart.
- Extended failure diagnostics with effective `systemctl cat/show`, drop-in paths, live `NoNewPrivs`, and deployed/source helper fingerprints.

- **v15 hotfix:** repaired legacy AIM Mesh coordinator/worker systemd units that survived in-place upgrades without `NoNewPrivileges=true`; the v14 broker dependency drop-in now also enforces the sandbox in `[Service]`.
- Coordinator role conversion now canonicalizes an existing `aim-mesh-coordinator.service` instead of only creating the unit when missing, then repair restarts and verifies the live systemd property before validation.
- Added equivalent post-start sandbox gates for Windows VM and native Linux coordinator/worker provisioning plus field-specific observed-value diagnostics.

- **v14 hotfix:** replaced service-internal `sudo` escalation with a root-owned local UNIX-socket privileged-helper broker so worker execution prepare succeeds while `NoNewPrivileges=true` remains enforced.
- Removed the obsolete `aimmesh` NOPASSWD sudoers entitlement; broker peer UID checks and the existing fixed helper command/policy validation define the privilege boundary.
- Routed worker prepare/stop/cancel/backend/cache/HA/role operations and coordinator runtime/model/app/role/HA operations through the broker; HA supervisor calls the helper directly because it already runs as root.
- Added release validation for broker health, absence of the legacy sudoers file, and successful helper execution from an `aimmesh` process with the kernel `no_new_privs` bit set.
## 0.8.1
- replaced repeated blind worker SSH waits with a host-side SSH-banner probe using the exact endpoint from `vagrant ssh-config`
- persistent worker `timeout during server version negotiating` failures now trigger one bounded VM lifecycle recovery without provisioning: normal reload first, then a worker-only forced power cycle only if reload does not restore SSH; restart uses `--no-destroy-on-error`
- coordinator VMs are never force-cycled automatically; worker recovery preserves the Vagrant machine/disk and never runs `destroy`
- transport diagnostics now include the forwarded guest-22 port and direct SSH banner/readiness result in addition to Vagrant status and ssh-config
- fixed worker upgrade failures where Vagrant/net-ssh timed out during SSH server-version negotiation before the guest provisioner could start
- Windows repair now gates provision/validation on an SSH command round-trip, retries only transport-class failures with bounded waits, and never retries a guest command failure as an SSH fault
- persistent transport failures now append host-side `vagrant status` and `vagrant ssh-config` diagnostics to the same redacted per-machine repair log
- fixed coordinator validation failure where the runtime contract required llama.cpp central GGUF management tooling but Windows/Linux coordinator provisioning never guaranteed that tooling was present
- coordinator repair now self-heals an existing `/opt/llama.cpp/build` by restoring missing client links/HTTPS verification metadata before rebuilding; a genuinely missing toolchain is installed as management-only tooling
- separated coordinator llama.cpp management from execution: Cluster `runtime install`/repair never starts the local inference router, direct start/restart is rejected by the privileged helper, and Cluster GGUF pulls no longer restart `aim-os-llama.service`
- added `management_tooling_ready` to the runtime API and field-specific release diagnostics for the coordinator management-vs-execution contract
- apt-backed helper dependency installs now skip already-installed packages and refuse to enter APT when missing build prerequisites coexist with unrelated pending `dpkg` state
- hardened the legacy Developer Preview `aim-os-provision` at the call site so `sudo apt-get`, `/usr/bin/apt-get`, `/bin/apt-get`, variable assignments containing `apt-get`, and ordinary PATH lookups are redirected to the scoped AIM OS bootstrap guard before provisioning
- the v10 bootstrap guard never replaces the system APT binary: already-installed AIM prerequisite `update`/`install` operations are skipped, while unknown or genuinely missing packages are delegated to `/usr/bin/apt-get` with real failure semantics
- fixed the v9 bypass where `sudo` secure-path or an absolute APT path escaped the PATH-only guard and caused unrelated half-configured `grub-pc` state to abort coordinator/worker repair
- fixed coordinator/worker reprovision failures caused by the nested legacy provisioner invoking APT after the outer repair had already verified all prerequisites
- added a PATH-scoped nested `apt-get` bootstrap guard: `update` and known AIM prerequisite installs are skipped only when the full dependency set is already installed; unrelated/new package requests still reach the real APT binary
- bundled AIM Mesh and native Linux installers now independently skip package-manager bootstrap when their required packages are already fully installed
- pending/broken Debian package state is surfaced as an operator warning; AIM OS never auto-runs `dpkg --configure -a` or GRUB reconfiguration during repair
- fixed Windows PowerShell 5.1 repair aborts where redirected Vagrant stderr was promoted to a terminating `NativeCommandError` by the wrapper's global `ErrorActionPreference=Stop`
- Vagrant status/provision/diagnostic capture now temporarily permits native stderr, normalizes native ErrorRecord text, restores strict PowerShell error handling immediately afterward, and uses Vagrant's real exit code as the success/failure authority
- hardened Windows VM repair provisioning so already-prepared guests skip unnecessary APT network operations; missing prerequisites use bounded retries
- provisioning failures now report the exact failing guest command and automatically include systemd/journal, resource, network and AIM Mesh import diagnostics
- Windows repair runs persist complete per-unit Vagrant provisioning logs under `.aim-os-repair-logs` with the configured administrator key redacted instead of reducing failures to a generic Vagrant exit message
- fixed false `No Approved + Online compute worker is available` errors caused by `refresh_workers()` returning the pre-probe Offline snapshot after a successful worker recovery probe
- dispatch selection now consumes the authoritative post-probe membership/state snapshot and defensively rebinds AIM Mesh membership after hot upgrades
- worker liveness is now determined by the authenticated mTLS status endpoint; compute/activity metadata failures are reported as probe warnings rather than incorrectly offlining the worker
- fixed Hugging Face GGUF registry path canonicalization: AIM OS now preserves the safe snapshot `*.gguf` symlink path instead of storing the extensionless content-addressed blob target
- added offline self-healing for affected existing registry entries by matching a recorded blob target back to the exact GGUF snapshot path
- model pulls now refuse to register a download unless llama.cpp reports a readable AIM-managed file with valid `GGUF` magic
- secure fabric staging validates GGUF magic before hashing and transfer and provides a targeted recovery error when the authoritative artifact is genuinely missing
- clarified cluster llama.cpp state: coordinator local inference is intentionally disabled while worker execution leaders are idle/on-demand until secure model staging
- added explicit runtime fields `local_execution_allowed`, `execution_scope`, and `execution_state`, plus worker `ready`/`state` activation metadata
- corrected Control Center runtime/model/worker status text so policy-disabled coordinator execution and idle worker readiness are not reported as unhealthy execution
- release validation now gates coordinator runtime-policy semantics and worker idle/on-demand execution readiness
- fixed Control Center/coordinator worker API calls to use the AIM Fabric coordinator mTLS client instead of HTTPX default public CA trust
- coordinator worker requests now prefer the enrolled `fabric_endpoint`, use the cluster CA + coordinator client identity for HTTPS, and ignore ambient proxy/CA environment settings on legacy HTTP paths
- added live Windows/Linux regression coverage for `/aim/v05/workers` so the exact Control Center mTLS path is release-gated
- fixed `/aim/v06/cluster` policy schema drift by restoring canonical `raw_rpc_network_exposure=false` while retaining the legacy `raw_llama_rpc_network_exposure` compatibility alias
- added field-specific coordinator policy validation diagnostics and Linux live regression coverage for the cluster policy contract
- normalized `/aim/v07/fabric/status` to the canonical `commercial-symbiotic-secure-stack-fabric` architecture identifier
- kept Windows/Linux architecture validation strict while reducing failed-contract diagnostics to the mismatched value
- fixed false coordinator→worker mTLS failure caused by testing a 0600 service-owned key as the Vagrant user
- mTLS validation now runs through AIM Mesh `fabric_selftest` as `aimmesh`
- worker status probe now uses the locally stored cluster credential rather than the admin credential
- malformed/mismatched coordinator client identities self-heal without rotating the cluster CA

# Changelog

## 0.8.1 — Commercial Symbiotic Fabric

- Paired AIM OS 0.8 with AIM Mesh 0.15.
- Added hardware root-of-trust/attestation status and policy.
- Added quorum HA, leader leases, fencing, hot-standby metadata/model replication and guarded promotion.
- Added safe HA configuration with two-node witness enforcement.
- Added root HA supervisor service on role-capable units.
- Added measured worker/model scheduling feedback and microbenchmark.
- Added workload recovery ledger and worker cancel boundary.
- Added signed OTA verify/stage and RAUC A/B integration boundary.
- Added stack transport plugin contract and hardware qualification harness.
- Hardened worker execution service with strict systemd protections while preserving accelerator access.
- Added Control Center Trust & HA page.


## 0.6.0 — Worker-Only Compute Fabric

- Enforced no-coordinator-inference policy in Cluster mode; Solo retains local compute.
- Added worker-only llama.cpp execution leaders; raw RPC peers are laboratory-only and disabled by default for commercial AIM-Nano deployments.
- Added dynamic model-native context fitting with per-request minimum and actual-context verification.
- Added manual worker add/remove and remote/local role conversion.
- Added approval-gated LAN discovery and one-time pairing.
- Offline workers are immediately excluded from scheduling.
- Approved workers absent for >24h are automatically removed; rediscovery returns Pending.
- First approved peer transactionally converts Solo -> Cluster Coordinator and peer -> Worker.
- Added persistent role-transaction journal and rollback/error state.
- Added separate interface credential and broker-only OpenAI-compatible endpoint for Open WebUI/agents.
- Cluster conversion disables coordinator llama.cpp and Ollama inference services.
- Retained central authoritative model store and disposable worker content-hash cache.

## 0.6.0 — Worker-Only Compute Fabric

- Enforced no-coordinator-inference policy in Cluster mode; Solo retains local compute.
- Added worker-only llama.cpp execution leaders; raw RPC peers are laboratory-only and disabled by default for commercial AIM-Nano deployments.
- Added dynamic model-native context fitting with per-request minimum and actual-context verification.
- Added manual worker add/remove and remote/local role conversion.
- Added approval-gated LAN discovery and one-time pairing.
- Offline workers are immediately excluded from scheduling.
- Approved workers absent for >24h are automatically removed; rediscovery returns Pending.
- First approved peer transactionally converts Solo -> Cluster Coordinator and peer -> Worker.
- Added persistent role-transaction journal and rollback/error state.
- Added separate interface credential and broker-only OpenAI-compatible endpoint for Open WebUI/agents.
- Cluster conversion disables coordinator llama.cpp and Ollama inference services.
- Retained central authoritative model store and disposable worker content-hash cache.

## 0.5.15 — 2026-08-12 — Authoritative Model Lifecycle

- Model deletion is now an unload → delete → verify → reclaim → consumer-sync transaction.
- llama.cpp deletion unloads the router model, removes tracked GGUF artifacts, rebuilds router discovery and records reclaimed bytes.
- Ollama deletion stops the loaded model, uses the delete API, verifies `/api/tags`, and records actual reclaimed store bytes while preserving shared referenced blobs.
- Added `/var/lib/aim-os/models/active-models.json`, `consumer-sync.json`, and `last-delete.json`.
- Added startup/model-change reconciliation for Open WebUI, OpenClaw and Hermes, including conservative detection of stale coordinator-local agent model selections from pre-0.5.15 configurations.
- AIM-managed Open WebUI disables long-lived base-model caching and uses a 5-second external model cache TTL; active instances are refreshed after catalog changes.
- OpenClaw model refresh runs after model mutations. OpenClaw/Hermes are stopped and Start/Restart is blocked when their configured AIM-local model was deleted until the user selects an active model and reconciles.
- Added `POST /aim/v05/models/reconcile`, **Reconcile consumers**, **Delete & reclaim**, and last-delete reclaimed-space reporting in Control Center.
- Preserves the 0.5.14 model-load recovery, 0.5.13 Live Fabric, 0.5.12 non-disruptive polling and centralized coordinator/compute-worker ownership model.

## 0.5.14 — 2026-08-12 — Model Load Recovery

- Wait for llama.cpp router child status `loaded` before chat and retry transient loading state.
- Add sanitized model-load diagnostics and bounded coordinator context sizing.
- Default router to one concurrently loaded model, configurable through AIM environment.

## 0.5.13 — 2026-08-12 — Live Compute Fabric

- Added live worker activity, aggregate resource capacity, request traces and prompt/generation token throughput.
- Enabled llama.cpp metrics on managed coordinator router services.

## 0.5.12 — 2026-08-12 — Non-Disruptive Background Sync

- Replaced full-panel polling redraws with background state synchronization and in-place Jobs/Live Fabric updates.
- Preserved focus, forms, scroll position, expanded details and active tab during polling.

## 0.5.11 — 2026-08-12 — Router Identity Recovery

### llama.cpp router correctness

- Separated AIM OS model source identity from llama.cpp router inference identity.
- Resolves the exact runtime model ID from the router `/models` inventory before inference.
- Repairs existing 0.5.8–0.5.10 registry entries by matching their downloaded GGUF file paths to the router model path.
- Handles the common implicit-quantization case where `owner/repo` is exposed by llama.cpp as `owner/repo:Q4_K_M`.
- Blocks ambiguous multi-quant matches and asks for an explicit `owner/repo:quant` instead of selecting silently.
- Explicitly loads an available router model through `/models/load` before chat when needed.
- Preserves the llama.cpp HTTP error response body in AIM OS errors instead of collapsing it into generic `400 Bad Request`.
- Control Center model inventory shows the router inference ID when it differs from the Hugging Face source.
- No model re-download is required for compatible existing cache entries.

### Preserved 0.5.x architecture

- Coordinator remains the sole persistent runtime/model/app/interface/agent owner.
- Workers remain compute-only resources.
- llama.cpp remains the recommended standalone runtime; Ollama and Docker remain optional.
- Native Open WebUI remains supported without Docker.

## 0.5.4 — 2026-08-12

- Windows repair owns Vagrant VM lifecycle and starts stopped/not-created machines before provisioning.
- Added safe current-working-directory mode when that directory contains `Vagrantfile`.

## 0.5.3 — 2026-08-12

- Hardened Windows target selection and source/target separation.

## 0.5.2 — 2026-08-12

- Added relocatable shared-core transport payloads for both Windows and Linux installer directories.
- Windows installer stages the canonical core into the target Vagrant project.

## 0.5.1

- Added initial Control Center, Runtime Manager, Model Manager, App Platform, Open WebUI template and Autopilot extension.
- Initial design used node-centric runtime/model/app placement; 0.5.11 supersedes that behavior.
