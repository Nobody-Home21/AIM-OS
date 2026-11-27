# IAM-OS surgical source audit and remediation

**Release:** AIM OS 0.8.1 · application revision v64 / HF15 · builder r49 RC1  
**Review date:** November 12, 2026  
**Assessment:** Source fixes implemented and regression qualified. Target deployment qualification remains open. This is a release candidate, not a production certification.

## Outcome and boundaries

The supplied archive is a Linux AI appliance distribution with a Windows/WSL ISO builder. It combines AIM Mesh 0.15.2, AIM OS overlays, an administrative web interface, root execution tools, distributed model staging, workload leases, agent state, optional application runtimes, and installers. This review used the attached bytes as the baseline.

The work inspected all first-party Python overlays and entry scripts, the installer/build structure, privileged command transport, runtime/application lifecycle, role and enrollment boundaries, model/cache storage, backup/restore behavior, the control-center JavaScript, and release packaging. The canonical Mesh archive remains byte-for-byte unchanged; the reviewed overlay code is delivered through rebuilt shared-core seals. Existing Mesh tests also run against the overlay runtime.

The baseline suite produced **269 passes, 19 failures and one platform skip**. Most baseline failures came from tests assuming kernel UID 0; one exposed the absent root checksum inventory. Separately, **19 new failure-injection cases reproduced runtime/packaging defects before their fixes**. These counts are test cases, not a count of independent vulnerabilities. The bootstrap restriction and additional edge-case tests were added during subsequent review.

## Executed resolution plan

| Phase | Work performed | Result |
|---|---|---|
| Establish baseline | Extract safely; inventory nested archives; retain original evidence; run existing tests and lint | Complete |
| Reproduce failures | Add focused tests for launch, lifecycle, corruption, concurrency and timeout behavior | Complete; original failing evidence retained |
| Repair boundaries | Server-side bootstrap restriction; helper deadlines and process cleanup; delayed-power locking | Implemented |
| Repair data/lifecycle paths | Cache checksums, upload staging, persisted-state validation, LibreChat readiness and serialization | Implemented |
| Reconcile product behavior | Remove automatic upgrades and fabricated status/graphs | Implemented |
| Rebuild distribution | Normalize test path, restore README, regenerate seals, fingerprints, embedded builder and checksum inventory | Implemented |
| Regress and qualify | Python, DOM, builder suites, canonical coordinator routes, syntax and archive verification | See fresh results below |
| Target acceptance | Boot actual ISO, exercise real services, hardware and containers, fault-inject HA/power loss | Pending target environment |

## Findings and implemented fixes

Severity reflects likely operational impact in this architecture. No remote exploitability claim is made for issues that require an authenticated administrator, a local service identity, or corrupted files.

| ID | Severity | Finding | Resolution and evidence |
|---|---|---|---|
| A01 | High | Temporary bootstrap keys were blocked by UI flow but still accepted by native administrator authentication. A caller could bypass the browser's forced-change screen. | Added an application-wide server guard. `Bearer aim-bootstrap-*` works only for POST to the two setup endpoints; setup still authenticates through the root helper. Full canonical coordinator integration checks native enrollment and overlay administration. |
| A02 | High | Daily maintenance performed `apt-get ... upgrade` despite release metadata declaring automatic package installation disabled. This could change drivers/services outside explicit update jobs. | Routine maintenance now calls the existing update-check operation, with metadata-refresh fallback. Explicit administrator update-install remains available. Offline required-baseline convergence is retained. The actual routine branch is executed with command-recording fixtures to verify it never installs/upgrades. |
| A03 | High | Privileged-helper timeout cleanup skipped a process group when its session leader had already exited. Descendants retaining stdout could leave the broker blocked. Timeout exit could also be reported as zero. | Kill the owned process group regardless of leader poll state; report exit 124 for timeout. A real fork/pipe reproduction verifies descendants are terminated and the broker returns. |
| A04 | Medium | Broker clients could hold request reads indefinitely, create unbounded handler threads, or wait indefinitely for maintenance locks. | Added 15-second client I/O deadlines, 32-handler admission bound, timed maintenance-lock acquisition, and a single queue-plus-execution deadline. Power remains a nonblocking all-resource lock operation. Idle socket and lock-deadline tests pass. |
| A05 | Medium | A newline-free helper output record could grow without bound; the client captured all streamed output in memory and accepted a missing/boolean exit status as success. | Broker reads at most 8,192 characters per record. Client capture is limited to 32 Mi characters; streaming keeps a bounded tail while forwarding callbacks. Nonstream capture fails explicitly when oversized. Malformed exit statuses fail instead of returning success. |
| A06 | Medium | The Linux root launcher executed a non-executable child script. The original ZIP recorded its shell files without execute bits, matching common Windows extraction behavior. | Delegate through explicit `bash`. The wrapper's real `--help` path now works after extraction without executable bits. New ZIP modes are also normalized. |
| A07 | Medium | The supplied `Tests/` directory disagreed with the lowercase `tests/` runner and manifest. The runner discarded an existing PYTHONPATH, hiding isolated dependencies. | Normalize to lowercase `tests/`; preserve existing PYTHONPATH behind the overlay path. The delivered runner is exercised directly. |
| A08 | Medium | Root README and `CHECKSUMS.sha256` were missing. Release inventories referenced absent files, including historical builder documents. | Restore README from the bundled application, add current instructions, regenerate inventories from actual files, and retain only real current members. Unavailable historical builder documents were not fabricated. |
| A09 | Medium | LibreChat wrote `running=true` before completing its readiness check. Inventory could also infer LibreChat availability merely because Docker was running. | Record pending/unhealthy status until readiness succeeds; retain actionable installed state on failure. Inventory uses the actual HTTP health probe. Tests cover installation, start, restart and readiness failure. |
| A10 | Medium | LibreChat key/config synchronization did not share its lifecycle lock with install/stop/remove and did not wait for readiness after recreation. | Both paths now hold the same file lock. Key/config synchronization waits for health and raises on failure so the existing key-rotation rollback path can run. A real concurrent lock test verifies serialization. This health check is not an end-to-end model authentication test. |
| A11 | Medium | Valid JSON containing a list/null/number in the LibreChat receipt or model manifest could escape error handling and break inventory pages. Model inventory reread files outside its error boundary. | Validate receipt shape and booleans; preserve a diagnostic/removal path for a damaged receipt. Reject malformed model layer inventories and use one captured manifest byte sequence per row. |
| A12 | Medium | Persisted KV configuration could be valid JSON of the wrong type or contain an unsafe directory. A same-size damaged snapshot counted as a cache hit because only metadata syntax and length were checked. | Validate persisted configuration using the configuration admission rules and fail disabled on error. Hash snapshot contents before declaring a hit. Equal-length corruption is reproduced and rejected. |
| A13 | Medium | Worker KV uploads reused one partial filename per request and published before reacquiring the ownership guard. Concurrent uploads could overwrite staging/publication state. | Use a unique exclusively-created partial file per upload; validate signed size/hash types and bounds; publish only after ownership/expiry validation under the request guard, holding it through backend restore. Loopback restore bypasses proxy environment variables. |
| A14 | Medium | Invalid worker-model resume offsets could trigger eviction before validation. Oversized requests left unusable partials. Partial-file opening followed symlinks. | Validate resume state before cache eviction, reject symlink targets, use O_NOFOLLOW when opening partials, and remove an oversized partial. Tests verify invalid resumes preserve existing models and overrun cleanup. |
| A15 | Medium | The power operation released its firstboot lock before checking/scheduling the transition, allowing an installation or another power request into that interval. | Acquire/create the shared lock safely and retain it through busy checks, pending-transition checks and scheduling. Test confirms another lock acquisition fails inside the scheduling callback. No real power action is run. |
| A16 | Medium | Cancellation of an mTLS tunnel during authentication/target connection could bypass relay-owned writer cleanup. | Always close the TLS writer in the server's finally path with a bounded close wait. Existing real TLS/tunnel ownership and live shutdown regression passes. |
| A17 | Medium | Shared-core preflight checked required names/layout but did not require source/sealed contents or Linux/Windows payloads to match. Duplicate Linux tar paths were accepted. | Compare exact file bytes against supplied source, compare Linux/Windows file digests, reject duplicate tar members, and require the new bootstrap guard for v64. New rejection tests exercise stale source, stale Windows content and duplicate members. |
| A18 | Medium | Health UI labeled a cluster with zero workers healthy. Optimization badges always said Optimal. Metric cards contained fixed fictional sparkline data. | Initial status is Not checked; empty worker pools show unavailable; optimization badges reflect returned status and say Configured rather than implying benchmarks. Remove decorative charts with invented values. Eleven additional DOM checks verify these states. |

## Important implementation details

### Bootstrap and administrative authority

The new guard is installed by the existing control-plane initialization, so it covers native Mesh routes as well as newer control APIs. It does not depend on a client-side flag or a filesystem read succeeding. Permanent administrator credentials and existing RBAC paths keep their current authentication. The first-run verification and completion endpoints still validate the supplied credential through the privileged helper, retire temporary artifacts and update the in-memory administrator hash.

The broader trusted-full-access execution model was preserved: host tools, selected agent services and worker tools intentionally have unrestricted execution under their configured UID. This release does not claim application sandboxing. Tightening that policy requires an explicit product decision and a separately designed permission model.

### Privileged command lifecycle

UID admission and allowed command families remain enforced. New limits address availability and resource exhaustion rather than extending command authority. Maintenance-lock waiting consumes the same request budget as execution. The broker bounds request size, stdin size, concurrent handlers and individual output chunks; the client bounds captured output. A timed-out command cannot report a successful exit merely because its parent process already returned zero.

These controls do not claim isolation from a compromised root agent. A root process can escape ordinary process-group lifecycle control; this architecture deliberately authorizes such programs.

### Storage and rollback

Agent snapshots already validate archive members, declared sizes, hashes, SQLite integrity and terminal run states, and retain a previous state tree during replacement. The existing restore, orphan-run and cancellation tests remain part of qualification. No evidence justified replacing that subsystem wholesale.

The KV cache is optional acceleration state, not authoritative application data. Full content hashing can add latency for large saved slots; no throughput benchmark was run. Worker model partials remain resumable for ordinary interruption, while an upload exceeding its signed size is discarded. Model staging continues to require the signed identity/size and full final SHA-256.

The ISO publisher already rolls back ordinary rename failures and commits its manifest last. Its three-file publication is not power-loss atomic; this limitation is retained explicitly rather than described as a verified A/B update system.

### Release consistency

`tools/rebuild-release.py` creates deterministic archives with normalized modes, rebuilds both shared-core formats, updates all installer fingerprints, embeds the matching Linux builder into both identical Windows wrappers, builds one current v64 application payload, runs its preflight, and regenerates current manifests and checksums. It excludes repository/cache internals and rejects symlink source entries. Rebuilding checksums is a packaging step, not an authentication or testing substitute.

Historical qualification files remain labeled by their original revision. Fresh v64 evidence is under `audit/`. Product version remains 0.8.1; application packaging revision advances to v64/HF15. Existing explicit Orchestrator/Collaborator role behavior and exclusive runtime policy are retained.

## Fresh validation

| Check | Fresh result | Evidence |
|---|---|---|
| Complete delivered Python runner | **333 passed, 1 skipped**, 2 additional subtests passed; no failures | `audit/application-tests.log`, `.xml` |
| Targeted pre-fix reproductions | 19 failing cases reproduced before repair | `audit/failure-reproductions.log`, `.xml` |
| DOM behavior | **5 suites / 68 assertions passed**, including 11 new telemetry checks | `audit/dom-suites.json` |
| Linux builder | **14 suites passed** and builder self-test passed | `audit/builder-suites.json`, `builder-selftest.log` |
| Full coordinator registration | Canonical factory plus production overlays; control, health, admin boundary and inventory routes passed | Python smoke test and application XML |
| Source syntax | 80 Python sources, 35 shell scripts and 6 JavaScript scripts checked; no syntax errors | `audit/syntax.json` |
| Source lint | No undefined-name findings; unused-import/local warnings retained without unrelated cleanup | `audit/pyflakes.log` |
| Payloads and checksums | Preflight, source/seal parity, wrapper embedding and complete inventories validated | Payload preflight; portable wrapper contracts; `CHECKSUMS.sha256` |
| Framework warnings | 27 warnings from existing lifecycle/dependency interfaces | Application log |
| Native PowerShell | One test skipped because pwsh is unavailable; portable contracts passed | Application log |

Python 3.12, Node.js 24 and the actual package versions are recorded in `audit/environment.json`; `tests/requirements-audit-v64.txt` records the validation package pins. The canonical source test suite and overlay tests run together. The historical dependency file remains available for prior qualification.

The full coordinator smoke test uses the canonical coordinator factory with the real overlay registration and isolated state. It checks control/health routes, administrator rejection, native temporary-key rejection, runtime inventory and the LibreChat inventory item through ASGI. It does not boot systemd or exercise a real inference backend.

The non-root test environment emulates root ownership only for private fixture files and mocks the root CLI gate for fixture-only role operations. Repair-script tests redirect filesystem paths and commands before emulating their root entry check. Production UID 0 checks remain enforced. Those tests validate logic, file permissions, locks and transaction behavior, not actual root deployment.

## Remaining risks, missing qualification and recommendations

| Priority | Item | Current evidence and required next action |
|---|---|---|
| P0 | Target image/boot acceptance | No Debian ISO, BIOS/UEFI boot, installer disk wipe, root repair, systemd enable/start, or network-driver acceptance was run here. Build the v64 ISO and test fresh install plus upgrade/repair in disposable VMs before production. |
| P0 | Administrative transport | The supplied console examples still use HTTP port 7800; the separate pinned TLS enrollment endpoint is not a browser console endpoint. No site certificate, DNS name or proxy configuration was supplied. Place administration behind a trusted HTTPS endpoint and restrict direct management-port access before production exposure. Do not infer browser TLS from worker mTLS. |
| P0 | HA promotion and failure recovery | Explicit profiles intentionally prevent automatic role selection. The legacy HA supervisor skips automatic promotion when an explicit profile exists. A validated autonomous failover contract for these profiles was not implemented or proven. Treat automatic HA as unqualified until quorum/fencing, data replication, explicit role transitions, partition recovery and failback are tested together. |
| P1 | Real LibreChat deployment | No Docker image pull, MongoDB start, registration flow, key rotation against containers, assigned-model/agent operation, or real chat was performed. HTTP readiness does not prove broker credentials or agent capability. Run the acceptance sequence below. |
| P1 | Reproducible third-party applications | LibreChat still defaults to a floating latest image; other optional installers also consume upstream versions. Select and qualify immutable image digests/commits through a release promotion process. No untested image digest was invented. |
| P1 | Kernel/GPU inference | No CUDA/Vulkan/driver install, native llama.cpp compile, real multiworker sharding, or physical-GPU performance qualification was performed. Existing test backends and compiler fixtures do not establish these results. |
| P1 | Power-loss durability | No host power interruption or filesystem fault injection was possible. Backup/restore and ordinary rename rollback tests do not establish power-loss safety or recovery-point guarantees. |
| P1 | Release authenticity | SHA-256 inventories and internal seals detect mismatched/corrupt bytes. They do not establish publisher authenticity when an attacker can replace both content and hashes. Production distribution requires an external signing/trust process. |
| P1 | Root-capable agent trust | The existing execution profile explicitly grants full host access. A hostile tool/plugin or compromised gateway may obtain that authority. Restrict credentials and network access to trusted administrators; a least-privilege design is separate work, not a capability delivered by this audit. |
| P2 | Framework lifecycle | Existing FastAPI on_event callbacks emit deprecation warnings. They still run under the tested version. Plan migration to lifespan without duplicating or skipping startup/shutdown of existing Mesh tasks. |
| P2 | Observability and scale | Existing exception suppression and fallback behavior merit target fault-injection testing. No sustained soak, multi-tenant load, large-model download throughput, or cache integrity-cost benchmark was run. Define latency/availability budgets and measure them on intended hardware. |

These items are disclosed acceptance limits and architectural decisions, not silently counted as resolved. The delivered candidate is appropriate for controlled target qualification; a claim of bug-free production readiness would exceed the evidence.

## Target acceptance sequence

1. Preserve the current deployment and independently verify a recoverable backup. Stage the extracted v64 bundle in a new directory.
2. In disposable BIOS and UEFI VMs, build/boot the ISO and select each explicit role. Verify multiple-disk ambiguity stops before destructive partitioning, then test explicit disk selection and reinstall only on disposable storage.
3. Exercise root repair against a copied existing installation. Confirm credentials, models, volumes and role configuration survive; check startup units, port listeners, logs, and reboot persistence.
4. Replace the temporary admin key. Attempt both UI and direct API access with the retired/temporary key, verifying rejection. Confirm the permanent key works through trusted HTTPS.
5. Enroll/approve a collaborator, then test drain/resume, model staging/resume, actual chat/stream cancellation, embeddings, lease expiration and stale-owner rejection.
6. Install Docker explicitly and then LibreChat. Verify MongoDB is not host-published, create an account, fetch broker models, complete a real chat and any required agent/tool scenario. Rotate the API key and test both success and failure rollback against the containers. Remove/reinstall and confirm volume/credential retention.
7. Test the scheduled package check without accepting upgrades; then perform an explicit per-node update job. Confirm no unattended install or reboot occurs.
8. Test cache corruption, disk-full behavior, interrupted uploads, completed/active agent backup/restore, and recovery from service interruption using nonproduction data.
9. Drain workloads before testing delayed restart/shutdown. Validate recovery after unexpected host failure separately from ordinary planned power control.
10. Keep autonomous HA out of production acceptance until the explicit-role promotion contract and witness/fencing tests pass under partitions, stale leases, disk loss and coordinator recovery.

## Reference checks

Runtime behavior was checked against the official [Python subprocess documentation](https://docs.python.org/3/library/subprocess.html) and [Docker Compose startup-order documentation](https://docs.docker.com/compose/how-tos/startup-order/). Docker distinguishes container start from application readiness; this audit's lifecycle changes preserve that distinction. These sources support mechanism choices, not a claim that the supplied deployment has been certified by those projects.
