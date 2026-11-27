# AIM OS 0.8.1 operations

## Portal

```text
http://COORDINATOR_IP:7800/control
```

Windows VM lab:

```text
http://192.168.56.10:7800/control
```

Open WebUI, when installed from the catalog, is hosted on the coordinator. In the Windows VM lab it is normally:

```text
http://192.168.56.10:8080
```

## Status and logs

```bash
aim-os-status
journalctl -u aim-mesh-coordinator -f
journalctl -u aim-mesh-agent -f
# Lab-only raw llama.cpp RPC (disabled by default)
journalctl -u aim-os-compute-rpc -f
```

Native Linux coordinator credentials:

```bash
sudo aim-os-key admin
sudo aim-os-key cluster
```

## Storage ownership

Coordinator:

```text
/var/lib/aim-os/models    persistent authoritative models
/var/lib/aim-os/apps      persistent authoritative app data
/var/lib/aim-os           AIM OS coordinator state/jobs
```

Worker:

```text
/var/cache/aim-os         disposable compute cache only
```

## Network requirements

- coordinator TCP 7800: administrators and cluster members as required by AIM Mesh;
- worker TCP 7811: coordinator-to-worker mTLS control/inference API on the private cluster network;
- worker TCP 7844: AIM-managed mTLS secure-tunnel endpoint when multi-worker sharding is used;
- coordinator Open WebUI TCP 8080 when installed and intentionally reachable;
- coordinator Ollama remains loopback-bound at `127.0.0.1:11434` by AIM OS configuration;
- raw llama.cpp RPC TCP 50052 is **not** a production inbound requirement. Commercial/default operation keeps raw RPC disabled and any AIM-managed RPC subprocess loopback-only behind the secure tunnel.

The native Linux installer leaves host firewall policy unchanged by default. Apply UFW/firewalld/security-group policy appropriate to the deployment, or explicitly pass `--configure-firewall` if you want the installer to add the documented AIM OS inbound rules.

## Worker migration from node-centric 0.5.x

During upgrade, `aim-os-node-helper-v05 worker sanitize`:

1. records whether worker Ollama was active;
2. stops/disables active worker Ollama;
3. records and stops AIM-managed `aimapp-*` containers;
4. disables legacy worker `docker.service` and `docker.socket` when no unrelated containers are running;
5. fails safely if non-AIM containers are running rather than stopping them;
6. preserves models, Docker images/volumes and application data;
7. writes `/var/lib/aim-os/worker-centralization-migration-v055.json`.

This prevents duplicate live services while avoiding destructive migration. Once the coordinator runtime/model/app plane is confirmed, legacy worker data can be manually removed later if desired.

Rollback calls `worker restore-legacy` before removing the current AIM OS extension helper. If a migration report exists, it restores the Ollama active state and restarts the recorded AIM containers.

## Compute executor

The optional worker llama.cpp RPC executor is installed only from the Compute Workers page or by Autopilot when `auto_prepare_compute_executors=true`. It is not required for ordinary AIM Mesh operation.

Its service is:

```text
aim-os-compute-rpc.service
```

The worker has no persistent model store for that executor; `/var/cache/aim-os/llama-rpc` is disposable.

## Runtime selection

`llama.cpp` can be the only inference runtime. Ollama is not a dependency of llama.cpp. Ollama is currently required only for AIM OS features that explicitly say **Ollama managed models** or **Ollama Playground**.

Docker is not required for native Open WebUI.

## Interfaces & Agents

Use Control Center -> **Interfaces & Agents** for coordinator-owned installation and lifecycle.

### Native Open WebUI

Service:

```text
aim-os-open-webui.service
```

State/config:

```text
/opt/aim-os/interfaces/open-webui       Python/uv runtime
/var/lib/aim-os/apps/open-webui-native  persistent UI data
/etc/aim-os/open-webui.env              generated service configuration/secret
```

It listens on coordinator TCP 8080. Open WebUI can be configured against Ollama or an OpenAI-compatible server such as `llama-server`.

### OpenClaw

After installation, finish the explicit onboarding as the unprivileged agent account:

```bash
sudo -u aimagent -H openclaw onboard
```

For the coordinator-owned Ollama runtime, select the local Ollama provider and use `http://127.0.0.1:11434`. Then start/restart the agent from Control Center. AIM OS runs its managed gateway service as `aim-os-openclaw.service`.

### Hermes Agent

After installation:

```bash
sudo -u aimagent -H env HERMES_HOME=/var/lib/aim-os/agents/hermes hermes setup
```

Hermes can use a custom OpenAI-compatible endpoint. With coordinator Ollama, use its OpenAI-compatible `/v1` endpoint; with llama.cpp, use a running AIM-hosted `llama-server` `/v1` endpoint. AIM OS runs the documented foreground `hermes gateway run` command under `aim-os-hermes.service`.

Agents receive no implicit administrator credential or blanket tool approval from AIM OS. Configure their provider credentials, messaging authorization, and tool/sandbox policy deliberately.

## Authoritative model deletion and consumer reconciliation (0.5.15)

A model deletion is coordinator-owned and cascading:

```text
runtime unload -> authoritative delete -> inventory verification -> disk reclaim accounting -> active-model snapshot -> consumer reconciliation
```

State files:

```text
/var/lib/aim-os/models/active-models.json   authoritative active-model snapshot
/var/lib/aim-os/models/consumer-sync.json   Open WebUI/OpenClaw/Hermes reconciliation state
/var/lib/aim-os/models/last-delete.json     last delete/reclaim receipt
```

Control Center -> **Models -> Delete & reclaim** performs the complete operation. The resulting Job includes `freed_bytes`, before/after store size and consumer-sync state.

Use **Models -> Reconcile consumers** after manually changing an agent's model configuration, or call:

```text
POST /aim/v05/models/reconcile
```

AIM-managed Open WebUI uses live/short-TTL provider model discovery and is restarted when the authoritative model catalog changes. Startup reconciliation also detects stale coordinator-local Ollama/llama.cpp selections in supported OpenClaw/Hermes configurations from older releases. OpenClaw refreshes its model catalog. OpenClaw/Hermes services are stopped and Start/Restart is blocked if their configured AIM-local model was deleted; choose an active model in the agent's own configuration and run reconciliation to clear the interlock.

For Ollama, shared blobs that are still referenced by another installed model are retained deliberately. `freed_bytes` therefore reports actual reclaimed store space rather than assuming the full logical model size was unique.


### Deterministic post-request resource release (v43)

Worker llama.cpp execution is request-scoped, not a persistent model service. The signed prepare path first verifies that any prior execution cgroup is stopped, then starts a fresh loopback executor for the selected model. When the request completes—or fails, times out, or is cancelled—the worker stops `aim-os-execution-llama.service`, verifies `MainPID=0` and `TasksCurrent=0`, removes `execution-v06.json`, and records `/var/lib/aim-mesh/inference-resource-release-v43.json`. If normal stop does not quiesce within 15 seconds, AIM OS sends SIGKILL to the complete service control group and verifies it again. GPU contexts/VRAM and CPU threads therefore have a process-exit boundary before the worker becomes schedulable for another prompt.

The coordinator repeats the release idempotently in its own request `finally` path before releasing the per-worker scheduler lock. Secure shard peers are request-reserved, their mTLS tunnels are closed, their loopback RPC workers are stopped, and only then are their reservations returned to the pool. This prevents one request's cleanup from racing another request on the same shard worker.
If the coordinator cannot verify release even after the stop fallback, that worker is placed in an in-memory resource quarantine and excluded from new dispatch. It re-enters the pool only after worker status reports a later successful release with the execution service inactive.

AIM OS does **not** issue `sync; echo 3 > /proc/sys/vm/drop_caches` or equivalent global page-cache eviction. Filesystem page cache is kernel-managed/reclaimable memory, not a leaked inference allocation, and retaining it reduces model reload latency. The hard reclamation invariant applies to worker-owned process/cgroup allocations, context buffers, threads, GPU contexts and VRAM.

### Worker execution-slot serialization

Each worker has one on-demand `aim-os-execution-llama.service`. AIM OS binds `execute-prepare` and `execute-chat` to the same signed request/model identity and reserves that worker execution slot across the prepare→chat lifecycle. The coordinator biases concurrent requests toward idle workers and serializes requests when a cluster has fewer free workers than requests. This prevents one request from restarting the singleton llama.cpp service underneath another request.

## Raw llama.cpp RPC laboratory opt-in

Commercial/default deployments keep `aim-os-compute-rpc.service` disabled. For an isolated laboratory only, set `AIM_ALLOW_UNSAFE_LLAMA_RPC=1` on the coordinator and every intended RPC worker, then explicitly install/start the RPC backend. Do not use this as the AIM-Nano production trust boundary.


### Cluster llama.cpp status semantics

In Cluster mode the coordinator's local `aim-os-llama.service` must remain stopped. Control Center reports this as `Installed · coordinator execution disabled`; the installed binaries remain available for central GGUF model-management operations. Approved workers expose `llama_worker.ready=true` after the execution backend is installed. A ready worker normally remains `state=idle-on-demand` until the coordinator securely stages a model and issues an execution lease, at which point `aim-os-execution-llama.service` starts on loopback `127.0.0.1:18081`. This idle state is healthy and does not require enabling raw llama.cpp RPC. The raw `aim-os-compute-rpc.service` remains laboratory-only and disabled unless the explicit unsafe-lab opt-in is set.

### Local privileged-helper broker

`aim-mesh-agent.service` and `aim-mesh-coordinator.service` run with `NoNewPrivileges=true`; they must never call `sudo` to cross into root. AIM OS 0.8.1 v14 installs `aim-os-privileged-broker.service`, which exposes only `/run/aim-os/privileged-helper.sock` (`root:aimmesh`, mode `0660`). The broker verifies the UNIX peer UID, accepts only AIM OS helper command families, executes `/usr/local/sbin/aim-os-node-helper-v05` directly as root with no shell, streams output back to the caller, lets accepted role transactions finish if the caller service intentionally stops itself, and terminates timed-out child process groups. Pairing payloads that contain the cluster credential and one-time enrollment token travel inside the mode-`0660` socket message and are delivered to the root helper through bounded stdin; helper process arguments remain credential-free. The older `aimmesh` sudoers rule is removed. Accepted pairing payloads are staged only in a unique mode-`0600` `/run/aim-os/pairing-commit-v06-<id>.json` file for the two-second deferred role transition; the file is volatile, the transient systemd unit name is unique per commit, and a failed schedule restores pairing-code usability rather than claiming success.

Operational checks: `systemctl is-active aim-os-privileged-broker.service`, `systemctl show -p NoNewPrivileges --value aim-mesh-agent.service`, and `ls -l /run/aim-os/privileged-helper.sock`. A missing broker is a control-plane privilege transport failure; do not disable `NoNewPrivileges` as a workaround. v15 also reconciles legacy pre-broker coordinator/worker service definitions during in-place repair: the broker drop-in enforces `NoNewPrivileges=true` even when the base AIM Mesh unit predates the sandbox, and coordinator role repair rewrites the base unit to the canonical AIM OS 0.8.1 definition before restart.

### Native Linux secret transport

For worker enrollment, prefer `--join-key-file`, `--cluster-key-file`, and the corresponding `--admin-key-file` / `--interface-key-file` options when those credentials are supplied explicitly. Secret files must be regular non-symlink files with no group/other permissions. The installer reads them only after prerequisite convergence, rejects oversized/multiline values, clears the source-path variables after import, uses mode-`0600` curl header files instead of bearer tokens in curl arguments, and feeds the one-time fabric enrollment token to bootstrap through a mode-`0600` one-shot file. `Test-AIMOS-0.8-Linux.sh` applies the same private-header pattern for authenticated validation requests.

AIM OS state/config writers use unique same-directory temporary files followed by atomic `os.replace`/`mv` with the intended ownership and mode. This prevents truncation on interrupted writes and avoids fixed temporary-name collisions between concurrent state updates. This policy also covers generated systemd units, runtime/model-consumer metadata, migration receipts, repository/drop-in configuration, application manifests, and secret-bearing interface environment files. Docker interface/custom-app environment values are written to unique mode-`0600` one-shot `/run/aim-os/docker-env-*.env` files, passed to `docker run` only by file path, and removed after container creation; their values therefore do not appear in the transient Docker-client command line or helper log. Custom app manifests, including any environment values, cross the privileged broker through bounded stdin rather than the root-helper command line.

### systemd namespace path invariant

The hardened AIM Mesh services reference `/var/lib/aim-mesh`, `/var/lib/aim-os`, and `/var/cache/aim-os` in `ReadWritePaths=`. These paths are provisioned before service activation; `/var/cache/aim-os` remains disposable, but its root directory is recreated when absent so systemd can construct the service mount namespace. A `226/NAMESPACE` result should be treated as a provisioning/path-convergence defect, not as a reason to disable `NoNewPrivileges` or `ProtectSystem`.
### Workload-lease fail-closed behavior

AIM OS 0.8.1 requires AIM Mesh asymmetric workload leases for secure worker artifact staging and execution. If the coordinator lease signer or a worker lease-verification public key is unavailable, dispatch fails closed rather than falling back to an administrator-key/HMAC compatibility token. Treat such a failure as fabric-identity state to repair, not as a reason to disable `AIM_FABRIC_LEASE_REQUIRED`.

### Worker discovery and raw-RPC status

An mTLS-enrolled worker advertises its agent as HTTPS during LAN discovery. When commercial raw RPC policy is disabled, `/aim/v05/node/compute` intentionally reports no routable raw-RPC endpoint; secure multi-worker sharding uses ephemeral loopback tunnel endpoints.

## Worker repair and llama.cpp source provenance (v25)

Worker repair is idempotent with respect to the AIM-managed compute backend. `worker sanitize` must not quarantine links whose resolved target is under `/opt/aim-os/compute/llama.cpp`. If links are missing but the managed build tree is complete, `compute install llama_worker` recovers those links first. Source compilation is a last resort and is transactional: the current build stays live while a unique staging build is configured, compiled, and validated; only then is it swapped into place, with rollback to the prior build on a post-swap failure.

AIM OS source builds pin llama.cpp release `b10434` at commit `7e4c0a96880dae4fc4268ad441f8a6446bd5460a`. Repairs do not follow upstream `master`. Guests with less than 6 GiB total RAM build serially to reduce compiler OOM risk. Coordinator management builds maintain a fail-closed HTTPS capability marker; dedicated worker compute builds intentionally carry no downloader/HTTPS marker because model staging is handled by the AIM secure fabric.

### llama.cpp role separation (v26)

Cluster workers do not fetch models from the Internet. The coordinator stages approved GGUF artifacts over the AIM secure fabric, while the worker executes them through a loopback `llama-server`; secure sharding may additionally use a loopback `ggml-rpc-server` behind AIM Mesh mTLS and signed workload leases. Therefore worker provisioning intentionally excludes coordinator-only HTTPS downloader/CLI tooling.

### Relocatable llama.cpp loader contract (v27)

Linux llama.cpp builds use shared internal libraries by default. AIM OS compiles them with an origin-relative runtime search path so the validated staging tree remains runnable after the transactional directory swap. `/opt/llama.cpp/.aim-os-runtime-layout.json` and `/opt/aim-os/compute/llama.cpp/.aim-os-runtime-layout.json` are written only after the required executable set has a complete dynamic-loader closure.

During an upgrade from v25/v26, AIM OS may repair an existing build in place with `patchelf` when the only unresolved libraries are already present in that build's `bin` directory. This is specifically a stale build-RPATH repair; it never suppresses missing external dependencies. If the closure cannot be repaired safely, normal pinned-source convergence is used. Operators should treat any `ldd ... => not found` result under the managed llama.cpp tree as a failed runtime even if the binary/symlink exists.

On-demand execution units use `Restart=no`. A broken or OOM-killed backend therefore stays down until a later signed execution-prepare operation starts a fresh request-scoped instance. The worker execution unit remains disabled for boot targets, so the last staged model cannot resurrect automatically after a crash or reboot.

## v32 network-change safety

Use Control Center Network changes as two-phase operations. `Apply Staged Change` creates a node-local transaction and a 90-second rollback timer. Verify the node at its intended address before choosing `Commit Change`. If a coordinator address change disconnects the browser, reconnect to the new address and commit before the timer expires; otherwise the prior network state is restored automatically.

Worker network changes traverse the coordinator's authenticated mTLS fabric. Do not expose worker network-management endpoints through a separate public listener. AIM OS role service restarts after an advertise-address change preserve the service's existing boot-enable policy.

## v32 launcher exposure

A launcher tile is not proof that an application is safe for public exposure. AIM OS v32 builds launcher URLs for the private coordinator address only and relies on each application/agent's authentication controls. Keep OpenClaw and Hermes administrative dashboards on trusted LAN/VPN segments. A launcher is hidden while its readiness/auth prerequisites are incomplete.


## Control Center v32 network transactions

Coordinator and worker network mutations are two-phase operations. AIM OS validates and snapshots the current network state, writes a private transaction record, and arms the node-local systemd rollback **before** activating a new NetworkManager, netplan, systemd-networkd, or classic Debian ifupdown configuration. DHCP addressing may independently override DNS; a blank DNS list returns DNS control to DHCP. When `update_advertise_host` is enabled, AIM OS waits for the actual address assigned to the selected interface, updates AIM advertise/bind state, rewrites the role-specific systemd unit where required, and reconverges the role service. Pending transaction IDs remain visible through the v32 network status API so an operator who reconnects to a newly addressed coordinator can still commit or roll back the change.

Coordinator re-addressing changes the coordinator's own advertised/control URL. Existing workers that were originally enrolled against a literal coordinator IP should be migrated to a stable coordinator DNS/service name before changing that address, or re-converged afterward; AIM OS does not silently rewrite an enrolled worker's coordinator trust destination as part of a local NIC edit. This avoids hidden cluster-wide identity changes inside a network transaction.

## v33 Ollama catalog and secure Cluster execution

Ollama may be used instead of coordinator llama.cpp management tooling. On a Cluster Coordinator it is bound to `127.0.0.1:11434` and is a catalog/pull/storage service, not a multi-host network execution endpoint. AIM OS parses the local Ollama manifest after a pull, locates the primary GGUF blob, and requires it to be readable before the model can be considered Cluster-ready. The GGUF artifact is then staged through the same signed-workload/mTLS worker fabric as a Hugging Face GGUF selection.

Do not expose Ollama's coordinator port to workers to obtain "combined" compute. AIM OS combined-compute eligibility is based only on approved workers that advertise the secure tunnel and qualifying fabric link. If those conditions are absent, model discovery offers only single-worker fits.

If Ollama is already installed when coordinator provisioning runs, the installer converges the loopback Ollama store/service and does not automatically install coordinator llama.cpp tooling. If Ollama is absent, llama.cpp management tooling remains the default. Worker nodes continue to use the release-pinned worker-only llama.cpp execution backend.

## v33 storage telemetry

The coordinator's prominent disk metric is `shutil.disk_usage()` for the filesystem containing `/var/lib/aim-os`, which is the authoritative model/application/state data root. Worker disk telemetry is intentionally compact because worker disks are cache/execution capacity, not the authoritative model library.

## v33 client API-key rotation

The Settings page rotates `AIM_INTERFACE_KEY`, not `AIM_ADMIN_KEY` or `AIM_CLUSTER_KEY`. The new value is persisted atomically in `/etc/aim-mesh/aim.env` and is file-authoritative for broker authentication, allowing the change to take effect without restarting the coordinator process.

The privileged helper reconfigures/restarts AIM-managed Open WebUI, OpenClaw and Hermes when required. If a managed consumer fails to converge, the previous key is restored. External API clients are outside AIM OS control and must be updated manually after a successful rotation.

Windows repair/provisioning does not overwrite an already-present `AIM_INTERFACE_KEY`, so a Control Center custom key survives subsequent repair passes as well as ordinary reboots. Linux repair preserves the installed environment file.


## v36 Windows advertise-host readback

After coordinator provisioning, Windows repair reads only `AIM_ADVERTISE_HOST` from `/etc/aim-mesh/aim.env` with a single quote-safe guest command and validates the returned IPv4 value on the host. Readback is retried boundedly to tolerate a transient post-provision SSH handoff. Vagrant output prefixes do not affect parsing. If no safe value can be read, repair still stops before worker provisioning and reports the readback detail; it never substitutes the historical lab address or another guessed IP.

## v35 Windows release transport and repair continuity

Windows Vagrant payloads are staged per packaging revision under `.aim-os-release/0.8.1/<revision>/payload`. Repair validates both the AIM Mesh archive and sealed shared core against the staged provisioner's release fingerprints before starting Vagrant; an older or partially copied transport therefore cannot be used merely because it exists. The generic `.aim-os-release/0.8.1/payload` and nested `aim-os/payload` locations are compatibility sources only and are accepted on exact coherent hashes.

Coordinator repair preserves a valid existing `AIM_ADVERTISE_HOST`. The wrapper carries that current address to worker provisioning through the revision transport and validates the worker at its current advertised HTTPS endpoint, so DHCP/static changes made through Control Center are not undone by a later repair.

## v35 network transaction recovery

A network mutation writes the rollback receipt and enables a persistent `aim-os-network-rollback-<transaction>.timer` before the first disruptive activation. The timer starts a root one-shot rollback service after 90 seconds and is enabled across reboot. Commit first disarms/removes the recovery units and only then deletes the receipt. Rollback keeps the receipt/timer in place until critical NetworkManager/netplan restoration, hostname/AIM address restoration, and role-service reconvergence all succeed.

## Model-download storage admission

Remote Hugging Face GGUF and Ollama Library recommendations require safe free capacity on the coordinator filesystem backing `/var/lib/aim-os`, in addition to compute RAM/VRAM fit. AIM OS reserves transient download/metadata room and operational filesystem headroom. Already-installed Ollama models are not hidden solely because current free space is low.

## v37 networkd and model-library operations

### systemd-networkd writes

When `systemd-networkd.service` is active and `networkctl` is available, Control Center treats the backend as writable. AIM OS manages only IPv4 for the selected interface and leaves IPv6 OS-managed. A staged change is written to `/etc/systemd/network/05-aim-os-<interface>.network`; the rollback receipt and persistent 90-second systemd rollback timer are created **before** networkd is reloaded/reconfigured. Commit disarms the timer and removes the receipt. Rollback restores the prior AIM overlay, or removes the new overlay when none existed, then reconverges AIM advertise/bind/service state.

The networkd backend can configure a VLAN interface that already exists, but v37 does not create a new VLAN `.netdev`/parent-link relationship. Use an existing VLAN interface or NetworkManager/netplan when the Control Center must create the VLAN link itself.

### Model discovery fit semantics

Discovery is a recommendation surface, not runtime admission. AIM OS reserves operating-system/runtime memory but uses total physical memory as a stable fallback when live available-memory telemetry is missing, and it prevents transient cache/workload pressure from collapsing a healthy node's discoverable capacity to zero. llama.cpp/Ollama load and post-load health remain authoritative. Hugging Face discovery performs bounded popularity, task and compact-size searches and reports candidate/rejection diagnostics when no compatible GGUF is returned.

### Model removal and reference reconciliation

Use **Remove** in Installed Model Library for an authoritative deletion. AIM OS deletes through the owning runtime and then verifies the model no longer appears in authoritative inventory before it mutates dependent state. It then regenerates the active model catalog, removes stale/matching entries from `artifacts-v06.json`, purges matching Autopilot `desired_models` and usage keys, and reconciles Open WebUI/OpenClaw/Hermes. Exact deleted-model defaults/primary selections in OpenClaw/Hermes are scrubbed and their reselection interlock remains asserted until an active model is explicitly selected.

**Reconcile References** is safe to use after manual filesystem/runtime maintenance: it prunes missing-path artifact-index entries, rebuilds active catalog state and re-runs consumer reconciliation. Historical model jobs and `last-delete.json` are retained as audit history and do not count as live model references. Shared Ollama/Hugging Face blobs or worker content-addressed execution-cache bytes may remain when they are reusable or referenced elsewhere; the live authoritative model records and policy/consumer references are the deletion invariant.

## v38 package-integrity note

v37 packages should not be used for install or repair because their installer-side privileged-helper fingerprint metadata is stale even though the packaged helper bytes are coherent. Use v38 or later; the host preflight must continue to fail closed on any genuine helper, sealed-core, patcher, enrollment-patcher, or AIM Mesh fingerprint mismatch.
## v39 compute filters and ifupdown networking

### Model compute filters

`CPU-friendly` and `GPU-accelerated` are execution-fit constraints, not cosmetic tags. Only one may be active. Selecting the active chip again returns to automatic (`any`) compute selection. CPU-friendly discovery excludes VRAM from the admission/performance budget so a recommendation remains valid on a CPU path even when the selected worker also owns a GPU. GPU-accelerated discovery requires a participating worker (or secure sharding set) with reported GPU/VRAM. The compute selector is included in discovery cache keys and is preserved by Auto Optimize and explicit install. Runtime load/benchmark admission remains authoritative.

### ifupdown writes

On Debian-style hosts where `ifup`/`ifdown` and `/etc/network/interfaces` are the persistent network authority, Control Center reports manager `ifupdown` and permits staged IPv4 changes. Before activation AIM OS snapshots every configuration file whose selected-interface IPv4 stanza will change plus any pre-existing AIM drop-in, writes the transaction receipt, and arms the persistent 90-second rollback timer. AIM OS then takes the selected interface down while its old stanza is still authoritative, removes only that interface's IPv4 `inet` stanza/activation token from the staged configuration, preserves IPv6 and unrelated interfaces, ensures `/etc/network/interfaces.d/*` is sourced, writes `/etc/network/interfaces.d/05-aim-os-<interface>.cfg`, and brings only that interface back up. Rollback reverses that ordering: it takes the staged profile down before restoring the exact snapshots, then brings the original profile up before restoring AIM advertise/bind/service state.

As with systemd-networkd, ifupdown can configure an already-existing VLAN interface but v39 does not create a new VLAN link.



## v40 per-worker token telemetry

The Cluster page reads per-worker inference accounting from the coordinator endpoint `GET /aim/v40/workers/token-telemetry`. While the Cluster page is visible it polls this lightweight endpoint once per second; the normal full Control Center snapshot remains on its existing cadence. Workers expose the underlying ledger only to the cluster-authenticated coordinator at `GET /aim/v40/node/inference-telemetry`.

For an active execution leader the ledger reports request ID, model, stage (`preparing`, `ready`, `prompt-eval`, `generating`), exact prompt tokens when available, generated completion tokens, total tokens, elapsed seconds, prompt-evaluation tok/s and generation tok/s. The worker samples only its loopback `127.0.0.1:18081/metrics` endpoint. On completion, llama.cpp `usage`/`timings` are authoritative and replace any interim sample. Cumulative and recent completed-request counters persist in `/var/lib/aim-mesh/inference-telemetry-v40.json`.

A secure RPC shard peer does not tokenize the prompt or emit the response stream. The coordinator therefore marks such a worker as `SHARD ASSIST` for the active request and leaves token counts owned by the execution leader. Do not sum duplicated per-peer token values; AIM OS intentionally does not fabricate them.


## v41 Hardware Enablement operations

Hardware convergence is intentionally independent of normal AIM OS availability. Inspect `systemctl status aim-os-hardware-converger.timer aim-os-hardware-converger.service` and `/var/lib/aim-os/hardware/convergence-v01.json`. The normal retry interval is three minutes plus jitter; PCI/DRM hotplug and Control Center Retry/Rescan can queue the oneshot immediately.

`waiting-network`, `waiting-repository`, `waiting-package-manager`, `waiting-idle`, `waiting-reboot` and `degraded-accelerator` do not make AIM Mesh unhealthy. Existing verified CPU/runtime capability remains schedulable. No hardware workflow auto-reboots or disables Secure Boot.

For disconnected sites, place a signed hardware pack in `/var/lib/aim-os/hardware-packs/inbox` and its verification public key at `/etc/aim-os/hardware-pack-trust.pem`. Only verified files are copied to the hardware-pack cache and eligible for installation. Repository reachability is determined from configured apt/dnf repositories rather than public ping targets.

Use the Control Center Hardware page for normal operations. Its actions call the privileged helper only long enough to read/update state or queue the systemd oneshot; the request thread never executes a package or driver installation.


### v41 hardware enablement operational notes
- Every timer/udev pass performs a fresh offline inventory; repository access is tested only when unresolved/missing packages require it.
- The timer is completion-relative (`OnUnitInactiveSec=3min`) with up to 45 seconds of jitter.
- Signed hardware packs require complete payload coverage and explicit host compatibility; mixed offline-pack + trusted-repository plans are supported.
- Scheduler GPU admission additionally requires the activated AIM `llama-server --list-devices` probe to enumerate the selected backend.
- Processing accelerators/NPUs are visible as driver-only auxiliary accelerators and are not inference-schedulable in v41.
