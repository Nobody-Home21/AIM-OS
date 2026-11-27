## v55 system-update and cluster-onboarding qualification

A release must prove that the low-priority persistent timer checks update availability after boot and every six hours with jitter, while neither the timer nor any startup path installs packages or schedules a reboot. The update helper must serialize timer/UI work, refuse broken pending dpkg configuration, accept the documented DNF `check-update` status, preserve the last useful package list on check failure, bound the published list, and expose only non-secret mode-0644 status. Apt installation must use `upgrade --with-new-pkgs` without a removal-permitting option; DNF installation must not use `--allowerasing`.

Coordinator and Worker update mutations must be administrator/cluster authenticated, job-backed, single-flight per node, and visible in the combined Jobs feed. Control Center JavaScript must expose cluster totals, per-node pending/security/held/reboot status, Check Now, Check All Nodes, and an explicit confirmed Install action. It must state that installation and reboot are never automatic.

Two fresh universal installations must advertise and render as Solo. Each may discover the other as Pending, but no automatic election or admission occurs. The selected local Control Center must require the remote unit's one-time pairing code, transactionally converge local Solo -> Coordinator and remote Solo -> Worker, and continue using encrypted pairing, enrollment, mTLS validation, approval, and rollback. The UI must warn administrators not to cross-approve both sides simultaneously.

Guided pairing must reject a discovered peer that already reports Coordinator or another configured non-Solo role, and Control Center must replace the conversion button with an intentional-reset warning for that peer.

## v54 runtime-install recovery qualification

A release must prove that failed coordinator and worker jobs persist an actionable error and recent output instead of the literal `Failed`; Control Center must display the operation target and expandable diagnostics. Privileged client and broker timeout caps must agree at four hours, and the broker must emit an explicit timeout line before the exit event when the cap is reached. Concurrent duplicate actions for one runtime must return conflict without starting another helper.

llama.cpp qualification must retain release `b10434` at commit `7e4c0a96880dae4fc4268ad441f8a6446bd5460a`, retry transient clone/fetch failures without following mutable `master`, select bounded CPU/RAM-aware build parallelism, and build the explicit AIM target set. Install completion must refresh runtime inventory and fail closed unless the relevant readiness contract is true. Loose shared-core files and both sealed Linux/Windows cores must be byte-identical, and all installer fingerprints/checksums must match the final sealed bytes.

## v49 Coordinator SSH role-transition qualification

- Reproduce the v48 Solo-first Coordinator bootstrap sequence and assert the final effective sshd policy advertises root password authentication and public-key authentication.
- Convert Coordinator -> Worker and Worker/Solo -> Coordinator and verify role defaults re-converge unless the policy contains an explicit Control Center override.
- Assert every transition retains effective root public-key login.
- ISO first boot must not mark a Coordinator complete until `security ssh-status` reports `root_password_login_enabled=true`, `password_login_usable=true`, and `root_key_login_enabled=true`.

## v48 SSH role/access qualification

A release must prove that the root login banner renders the complete `http://<IP>:7800/control` address; coordinator install defaults to `PermitRootLogin yes` plus `PasswordAuthentication yes`; Solo and worker defaults remain `PermitRootLogin prohibit-password` plus `PasswordAuthentication no`; every managed policy explicitly preserves `PubkeyAuthentication yes`; an invalid candidate configuration fails `sshd -t` and rolls back before reload; and Control Center SSH toggles use the existing coordinator-to-approved-worker mTLS management path without transmitting password material. Explicit troubleshooting overrides must persist across ordinary repair.

## v45 Control Center interaction qualification

A release must prove that the root-only login banner is mode 0700 and profile-guarded by UID 0, `/ControlAIM` and `/Control` redirect to canonical `/control`, dirty hostname/network edits survive background heartbeat refresh, Ollama Library browsing does not require a preinstalled runtime and selected-model deployment converges Ollama automatically, and the GGUF-only control changes the Hugging Face discovery query while preserving actual-GGUF artifact admission.

## v44 model-category qualification

A release must prove that Pentest and Unrestricted are present on the Control Center model browser for both runtime selectors, share the same category state passed to `/aim/v32/models/discover` and `/aim/v32/models/optimize`, and remain subject to the existing storage/RAM/VRAM/throughput/secure-sharding admission path. Static classification regression must cover multi-category models (for example security + unrestricted), separator normalization, common synonyms, and an ordinary chat/instruct negative control. Hugging Face and Ollama discovery must use bounded category-specific query hints without weakening explicit-search identity or hardware-fit filtering.

## v43 worker resource-reclamation qualification

A release must prove all of the following before packaging:

- execution cleanup runs from the worker `finally` path on success/failure/cancellation and from prepare-failure handling;
- coordinator dispatch performs unconditional idempotent worker release before releasing the scheduler lock;
- `aim-os-execution-llama.service` is request-scoped with `Restart=no`, `KillMode=control-group`, bounded stop time and SIGKILL fallback;
- release receipts require an inactive service, `MainPID=0` and `TasksCurrent=0`;
- the next prepare starts only after a pre-prepare release succeeds;
- secure shard RPC peers are stopped after tunnel teardown and peer reservations prevent cleanup races across concurrent requests;
- no global Linux `drop_caches` action is introduced;
- Control Center embedded JavaScript remains syntactically valid and exposes the verified release state;
- loose shared-core files and both sealed Windows/Linux cores are byte-identical, and installer helper/shared-core fingerprints match the final sealed bytes.

## v25 worker-repair / llama.cpp provenance regression

Repeated worker repair must preserve `/usr/local/bin/llama-server` and other links that resolve into `/opt/aim-os/compute/llama.cpp`. If the links are absent but the managed build is intact, `compute install llama_worker` must restore them without compiling. A genuinely required source build must target a unique staging build directory, validate every required output before the live build is replaced, and restore the prior build/links if any post-swap step fails.

The AIM-managed source checkout must use the expected llama.cpp origin and pin release `b10434` to commit `7e4c0a96880dae4fc4268ad441f8a6446bd5460a`; repair must not follow mutable `master`. Low-memory guests must use a serial build. Windows failure-summary regression must prove that Vagrant-prefixed structured guest diagnostics such as `worker: Exit code : 1`, `worker: Line : 532`, and `worker: Command : ...` are surfaced to the host.

## v20 diagnostics / background-sync fail-soft regression

Inject independent exceptions into coordinator runtime, interfaces/agents, app, recent-job, worker-inventory, model, telemetry, llama-metrics, fabric-summary, and cluster observation probes. `GET /aim/v05/coordinator/diagnostics` and `GET /aim/v05/overview` must still return normal JSON contract data with `status=degraded`, `degraded=true`, safe fallback values, and a per-probe `probe_errors` map. A final diagnostics route containment test must return degraded JSON even when the diagnostics collector itself raises. Authentication and transport failures must remain hard failures, and dedicated mutation/management endpoints must not be converted to fail-soft behavior. The Control Center background heartbeat must treat a degraded overview as connected/synchronized-with-warnings rather than `Disconnected`.

## v19 Windows coordinator setpriv transition regression

Run the Windows coordinator validator in the same privilege context used by `Repair-AIMOS-0.8-WindowsLab.ps1`: the script itself executes as the unprivileged Vagrant SSH account. The broker regression must not call `setpriv --reuid=aimmesh` directly from that account. It must acquire root only for the credential-transition process through non-interactive Vagrant sudo, then have `setpriv` drop to UID/GID `aimmesh`, initialize service groups, set the kernel `no_new_privs` bit, and exec the AIM Mesh broker client. The probe must succeed without running the whole validator as root and without restoring `/etc/sudoers.d/aim-os-v05`. A synthetic non-root direct `setpriv` attempt must reproduce `setresuid` permission failure while the scoped-sudo transition succeeds and reports the target UID plus `NoNewPrivs: 1`.

# AIM OS 0.8 / AIM Mesh 0.15 validation scope

Static/package validation covers Python compilation, shell syntax, Control Center JavaScript syntax, full AIM Mesh tests, canonical API architecture-contract and cluster-policy schema consistency, quorum/witness policy, signed OTA verification, recovery semantics, Hugging Face GGUF snapshot/blob registry recovery and pull/delete lifecycle, worker-only scheduling, no coordinator fallback, worker service sandbox policy, route registration, Windows/Linux relocatable payload parity, manifest/checksum verification and ZIP integrity.

Live install/repair gates validate AIM Mesh 0.15, coordinator broker-only policy, coordinator GGUF management-tooling readiness with local execution disabled, worker compute-only policy, mTLS, certificates, signed workload/fabric APIs, offline legacy GGUF registry self-heal, Trust & HA status and the HA supervisor service.

## Coordinator GGUF management-tooling regression

Cluster Coordinator provisioning must end with an HTTPS-enabled unified `llama` management/downloader client available to the coordinator while `aim-os-llama.service` remains inactive. The runtime API must report `installed=true`, `management_tooling_ready=true`, `https_supported=true`, `local_execution_allowed=false`, `execution_scope=approved-workers`, `execution_state=disabled-by-cluster-policy`, and `running=false`. Repair must reuse a healthy toolchain, restore missing `/usr/local/bin` links from an existing verified `/opt/llama.cpp/build` when possible, and rebuild only when recovery is impossible. Cluster model pulls may write the authoritative GGUF registry/store but must not start the coordinator inference service.

The build environment cannot execute PowerShell with `pwsh`, boot VirtualBox/Vagrant/systemd guests, exercise physical accelerators, provide final AIM-Nano TPM/secure-element hardware, provide a final PCIe/CXL/custom stack link, or validate an actual A/B bootloader layout. Those remain target-hardware qualification gates and are explicitly represented in the qualification plan.
## Nested package-bootstrap / broken-dpkg regression

Release validation must cover a prepared Debian guest where every AIM bootstrap dependency reports `install ok installed` while an unrelated package remains pending/broken in `dpkg` state. The Windows provision path must harden the legacy `aim-os-provision` itself so ordinary `apt-get`, `sudo apt-get`, `/usr/bin/apt-get`, and `/bin/apt-get` call sites all reach the scoped AIM OS guard even when sudo sanitizes `PATH`. The real APT binary must not be invoked for `update` or installs containing only already-installed AIM prerequisite packages. A nested install containing any non-bootstrap or genuinely missing package must be delegated to the real system APT binary. `/usr/bin/apt-get` must never be replaced, diverted, or bind-mounted by AIM OS. The bundled AIM Mesh Linux installer and native AIM OS Linux installer must also skip package-manager bootstrap when their prerequisite sets are already satisfied. No repair path may automatically run `dpkg --configure -a`, `dpkg-reconfigure grub-pc`, or otherwise choose a bootloader installation target.

## Dispatch eligibility recovery regression

Release validation must cover an Approved worker whose persisted state is `offline` immediately before an inference refresh, followed by a successful authenticated status probe. `FabricExecutor.refresh_workers()` must return that worker as `online` in the same call. Failure of the optional `/aim/v05/node/activity` telemetry request must not change membership liveness when `/aim/v05/node/status` succeeds.
## Windows provisioning resilience regression

Release validation checks that `provision-windows-vm.sh` remains syntactically valid, skips APT when the required guest commands/CA bundle already exist, retries package operations only when dependencies are missing, and carries a failure trap that emits service/journal diagnostics without exposing administrator or cluster key values. The PowerShell repair wrapper must persist the full `vagrant provision` stream with the configured administrator key redacted before throwing on a non-zero exit. Redirected native stderr capture must not execute while the wrapper's global `ErrorActionPreference=Stop` is active: the wrapper temporarily uses `Continue` only around Vagrant capture, converts Windows PowerShell 5.1 `ErrorRecord` wrappers back to native text, records `$LASTEXITCODE`, then restores the prior preference before deciding whether to throw. This prevents Vagrant's own diagnostic stderr from masking the guest failure.

## Windows SSH transport recovery regression

Release validation checks that the Windows repair wrapper distinguishes Vagrant SSH transport errors from guest-side provision failures. `timeout during server version negotiating` and equivalent communicator failures may be retried only when the attempt does not contain the AIM OS guest failure marker or Vagrant's remote-command non-zero marker. Readiness must parse the endpoint from `vagrant ssh-config`, verify that it emits an SSH protocol banner, and then require an authenticated `vagrant ssh <name> -c` round-trip. A persistently banner-unresponsive worker may be recovered once by `vagrant reload worker --no-provision`; if that does not restore the compute-only worker, one `vagrant halt worker --force` plus `vagrant up worker --provider=virtualbox --no-provision --no-destroy-on-error` recovery is permitted. Automatic forced lifecycle recovery is forbidden for the coordinator. No transport recovery may invoke `vagrant destroy` or run provisioners. Persistent diagnostics must include Vagrant status, ssh-config, forwarded guest-port 22 mapping, and the direct banner probe. Guest command failures remain fail-fast and are never replayed as transport recovery.

### v15 legacy systemd-unit sandbox reconciliation regression

Release validation checks that the broker dependency drop-in contains a `[Service]` section with `NoNewPrivileges=true`, coordinator role repair rewrites a pre-existing legacy coordinator unit to the canonical sandboxed unit, Windows/Linux provisioning checks the live systemd property immediately after service restart/start, and the release validator reports the observed property on failure. A legacy base unit with no `NoNewPrivileges` directive must therefore converge to the v14/v15 broker architecture without disabling the sandbox or reintroducing sudo.

### v14 no-new-privileges broker regression

Release validation asserts `aim-os-privileged-broker.service` is active, `aim-mesh-agent.service`/`aim-mesh-coordinator.service` retain `NoNewPrivileges=yes`, `/etc/sudoers.d/aim-os-v05` is absent, and an `aimmesh` process started with `setpriv --no-new-privs` can execute the root helper through `aim_mesh.privileged_client_v14`. The standalone broker regression also verifies peer-UID rejection/command-family validation and root execution without shell or setuid escalation.
## v16 sealed shared-core / live sandbox convergence regression

Release validation must simulate a target Vagrant project containing a stale loose `aim-os-v05` tree while the staged `aim-os/payload/aim-os-shared-core-v08.zip` is current. The guest provisioner must ignore the loose tree for privileged patch/helper sources, verify the sealed archive SHA-256 and the embedded node-helper/patcher fingerprints, and fail closed on any mismatch. Coordinator and worker provisioning must write/reconcile the canonical 0.8.1 systemd unit, enforce the broker drop-in, restart the service, then require both the effective systemd `NoNewPrivileges=yes` property and `/proc/<MainPID>/status` `NoNewPrivs: 1`. Diagnostics must include effective unit/drop-in configuration and source/deployed fingerprints on failure.


## v17 Vagrant nested-mount shadow regression

Release validation must model `/vagrant` as the Windows Vagrant project root while a distinct host share is mounted over `/vagrant/aim-os`. `Install-AIMOS-0.8-WindowsVM.ps1` must stage the current AIM Mesh and sealed shared-core archives in `<target>/.aim-os-release/0.8.1/<revision>/payload`, and the guest must prefer `/vagrant/.aim-os-release/0.8.1/<revision>/payload`. The unversioned transport is compatibility-only and may be selected only when both payload hashes exactly match the provisioner. Both archive hashes must be verified before `ensure_host_dependencies` or any APT operation. A stale or absent nested `/vagrant/aim-os/payload` must not hide the authoritative release transport; a legacy-path fallback is allowed only when its SHA-256 exactly matches the release. Failure diagnostics must print both mount sources and payload directories.
## systemd namespace writable-path regression

Start from a coordinator image where `/var/cache/aim-os` is absent but AIM Mesh can otherwise install. Provisioning must create `/var/lib/aim-mesh`, `/var/lib/aim-os`, and `/var/cache/aim-os` before the canonical sandboxed services are restarted. `aim-mesh-coordinator.service` and `aim-os-ha-supervisor.service` must not exit with `226/NAMESPACE`; the coordinator must retain `NoNewPrivileges=yes`, and the live coordinator process must report `NoNewPrivs: 1`. Repeat after deleting only the disposable cache root and exercising a helper-driven role conversion; the helper must recreate the required path before service activation.


## v24 execution reservation / capacity / Linux sealed-source regression

Release validation must prove that Cluster fabric capacity excludes coordinator-local CPU/RAM/accelerators while Solo capacity includes the local unit; worker scheduling penalizes `active_workloads` (including active inference); and a Cluster request is entered into telemetry before runtime-policy/worker-routing decisions so rejected and no-worker requests are retained as failed traces with latency.

Worker `execute-prepare` must bind the signed request ID, model SHA-256, minimum context and secure-peer count to a single execution reservation before the singleton llama.cpp service is reconfigured. `execute-chat` must require the same request/model reservation, reject overlapping retries, confirm the service metadata references the reserved cached GGUF, report live inference activity, and release the reservation on every completion/failure path. Coordinator dispatch must serialize prepare→chat per execution leader, prefer workers with no local in-flight request, and stop the selected worker after any prepare attempt that does not reach a clean chat completion, including an ambiguous/lost prepare response.

Native Linux install and repair must verify `aim-os-shared-core-v08.tar.gz` against the release fingerprint before extracting it and must use that sealed archive rather than a loose source tree for privileged/runtime deployment. The Linux installer must leave host firewall state unchanged unless `--configure-firewall` is explicitly supplied. The bundled AIM Mesh witness archive must be SHA-256 verified before extraction.

Additional v24 security convergence checks require asymmetric workload leases to fail closed when the AIM Mesh signer is unavailable, mTLS-enabled worker discovery to advertise an HTTPS agent URL, policy-disabled raw RPC status to publish no routable endpoint, and native Linux coordinator URLs/advertise-address discovery to reject malformed coordinator hostnames and fail explicitly when no usable advertise address can be derived. Windows and Linux live worker validators must also assert that raw RPC remains policy-disabled with `endpoint=null` and secure tunnel behavior marked loopback-only.

Safe pre-response retry must carry the actual failed execution-leader identity from the fabric error into the retry layer, exclude exactly that node for one retry, and never infer the failed worker from membership-list position or mark an unrelated worker offline. A retry is permitted only for the existing pre-first-token retryable status set and only when another approved online worker exists.

Signed model artifact staging must reject missing/non-positive signed sizes, terminate with `413` before writing a byte beyond the signed size, remove partial temporary files on every error, and require exact final byte count plus SHA-256. The secure-fabric path must remain fail-closed even if `AIM_FABRIC_LEASE_REQUIRED=0` is supplied while secure fabric is enabled.

Worker activity validation must require integer `active_execution_reservations` and enforce `active_workloads == active_jobs + max(active_inference_requests, active_execution_reservations)`, proving a prepared singleton service is schedulable load while active chat is not double-counted.

Privilege/state regression must exercise fresh coordinator role-conversion secret generation, reject NUL/CR/LF values at the root-owned environment writer, verify AIM OS JSON/sensitive pairing state uses unique same-directory atomic temporary files and final mode `0600`, and verify generated systemd/config/receipt/application-manifest writes cannot be observed as truncated intermediate files during concurrent replacement. It must verify enrollment tokens are redacted from helper command logs, prove generated worker systemd units cannot persist enrollment tokens, and prove pairing secrets cross the privileged broker over bounded UNIX-socket stdin rather than the root helper argv. The deferred pairing commit must be a unique mode-`0600` volatile file under `/run/aim-os`; a simulated `systemd-run` failure must remove that commit and restore pairing-code usability. Docker-backed Open WebUI and custom OCI app environment values must not be emitted as `KEY=value` arguments in the Docker client command. Custom app manifests containing environment values must enter the privileged helper over bounded broker stdin, and `docker run` must receive only the path to a private one-shot mode-`0600` environment file rather than those values. Native Linux validation must also cover private secret-file inputs and ensure installer/validator curl bearer headers plus the one-time bootstrap token are not placed in child-process argument vectors. Rollback regression must require a common Windows backup timestamp across extension/provisioner/Mesh/shared-core and exact Linux base AIM Mesh entrypoint fingerprints before destructive restoration. Windows lab validation must obtain the configured administrator credential inside the guest rather than carrying it in the Vagrant validation command, and an already-V8-patched legacy enrollment provisioner must migrate idempotently to the V9 private-header form.

### v26 llama.cpp role-profile checks

A dedicated worker is valid when `llama-server` and `ggml-rpc-server` resolve beneath `/opt/aim-os/compute/llama.cpp`. Worker convergence must not require a unified downloader, `llama-cli`, `llama-bench`, OpenSSL HTTPS marker, or direct TLS linkage in its loopback llama.cpp process. Coordinator model-management builds remain fail-closed for HTTPS and must show the upstream `CPPHTTPLIB_OPENSSL_SUPPORT` compile definition before AIM OS writes its HTTPS capability marker.

### v27 llama.cpp loader-relocation checks

AIM-managed source builds must configure `CMAKE_BUILD_RPATH_USE_ORIGIN=ON`, preserve `$ORIGIN` as the runtime loader contract, and keep dynamic backends disabled unless explicitly introduced by a future release. Every required coordinator and worker executable must pass `ldd` without `=> not found` both in the staging tree and after the transactional activation rename. The runtime-layout marker is created only after that post-swap check succeeds.

Regression coverage must reproduce CMake's default absolute build RUNPATH failure by renaming a shared-library build tree, prove that origin-relative RUNPATH survives the same rename and `/usr/local/bin` symlink invocation, and prove legacy repair is attempted only when each unresolved library already exists inside the managed `build/bin` directory. Worker and coordinator live validators must reject stale symlinks with unresolved loader dependencies.
### v28 post-provision convergence / validator observability checks

Windows lab validation must not treat the native AIM Mesh heartbeat cache as authoritative immediately after a repair. Before asserting Control Center worker health, the coordinator validator must POST the authenticated `/aim/v06/cluster/reconcile` route and wait for at least one Approved + Online worker returned by the same mTLS fabric probe used for dispatch. A freshly repaired worker whose direct mTLS status endpoint is healthy must therefore converge without a false `healthy=false` validation failure.

In Cluster mode, `GET /aim/v05/overview` and `GET /aim/v05/workers` must derive worker health from the current AIM OS fabric probe result; stale native heartbeat state may be used as historical metadata but must not override a successful authenticated live probe. Regression coverage must simulate native `healthy=false` while the fabric refresh returns `state=online` and require the Control Center inventory to report the worker healthy.

The Windows repair wrapper must preserve the final guest validation output and include structured `AIM_OS_V081_CHECK_FAILED` / contract mismatch / assertion details in the thrown PowerShell exception. Validation may retry a bounded number of non-zero convergence failures, but deterministic failures remain visible after the final attempt. Role-hygiene cleanup must avoid invoking `systemctl disable` for `LoadState=not-found` units while leaving real systemctl failures observable.


### v29 coordinator reuse/runtime-layout regression

A reusable coordinator llama.cpp build that has a healthy `ldd` closure but lacks `.aim-os-runtime-layout.json` must not create a provisioning/status contradiction. The helper must inspect the actual ELF RPATH/RUNPATH, converge legacy AIM-managed absolute paths to `$ORIGIN` when safe, atomically write the runtime-layout marker only after the real loader contract passes, and leave Control Center reporting `management_tooling_ready=true`, `https_supported=true`, and `runtime_loader_ready=true`. A stale marker combined with an unrelated PATH `llama` binary must not satisfy the contract.

### v31 stale execution-unit migration regression

Repeated repair must remove any pre-v30 `/etc/systemd/system/aim-os-execution-llama.service` and `/var/cache/aim-os/execution-v06.json` after stopping the on-demand service. The cached GGUF store must remain untouched. A subsequent signed prepare may recreate the unit only with `--ctx-size 0 --fit on --fit-ctx 1 --n-predict -1 --parallel 1`; validators must reject stale per-request policy rather than accepting a historical dynamic fit floor.

### v32 Control Center / launcher / networking / model-fit regression

Release validation must confirm that the embedded `/control` document contains the v32 GGUF browser and network-configuration surfaces and that its JavaScript parses without syntax errors. `/aim/v32/launchers` must always enumerate `open-webui`, `openclaw`, and `hermes`, but unavailable components must not carry an active launcher in the UI. `/aim/v32/network` must return the coordinator first, expose a `pending_transactions` list, declare transactional mutation support, and advertise a rollback window of at least 60 seconds. The optimization snapshot must retain a null AIM OS token ceiling and the secure-sharding/raw-RPC policy.

Network helper regression must verify that applying an advertise-address update restarts the active AIM Mesh role service without disabling its boot-enable state. A caller-supplied 16-hex network transaction ID must be accepted only when unused, and invalid/colliding IDs must fail closed.

Model-fit regression must not use aggregate cluster compute to estimate a single-worker model. Combined-memory recommendations require at least two secure-tunnel/high-value-fabric workers. Hugging Face results must remain GGUF-only and candidates that fail all single-worker/secure-sharded memory fits or the minimum estimated-throughput policy must be omitted.


For v32 network mutation regressions, qualification must prove that rollback scheduling occurs before NetworkManager/netplan activation, DHCP DNS overrides remain independent from DHCP addressing, pending transactions survive a Control Center reconnect, and a worker re-address rewrites the canonical worker unit so its literal advertise address does not remain stale. Coordinator rollback must restore its prior self URL as well as advertise/bind state.

## v33 qualification additions

v33 release qualification must additionally prove:

- embedded UI contains both the Hugging Face GGUF and Ollama model browsers without changing the v32 visual shell;
- Ollama catalog candidates are size-known local GGUF-capable variants and are subjected to the same single-worker/secure-sharded hardware-fit rules;
- explicit Ollama model identity cannot silently substitute a different catalog result;
- an Ollama pull in Cluster mode is not successful until its local manifest resolves to a readable GGUF artifact;
- Cluster Coordinator validators accept either HTTPS-ready llama.cpp management tooling or healthy loopback Ollama management/catalog service, while local coordinator inference remains disabled;
- workers still reject an active native Ollama service;
- coordinator storage reports total/used/free/percentage and worker activity includes compact disk telemetry;
- client API-key rotation is administrator-only, broker-stdin transported, atomically persistent, file-authoritative at runtime, and reserved admin/cluster key collisions are rejected;
- AIM-managed Open WebUI/OpenClaw/Hermes receive the rotated interface key and a managed-consumer convergence failure restores the prior key;
- Windows repair does not overwrite a previously customized `AIM_INTERFACE_KEY`;
- manifest/checksum, sealed-core equivalence, nested AIM Mesh tests and archive-hygiene gates remain green.
## v34 qualification additions

v34 release qualification must additionally prove:

- `aim-os-node-helper-v05 network status` executes successfully as root and returns a JSON object whose role comes from the canonical AIM OS role authority.
- Coordinator, Solo and worker network mutation/recovery paths contain no references to the removed/nonexistent `current_role` symbol.
- Python helper static symbol analysis reports no unresolved global names in production Python entrypoints.
- Deferred pairing schedules `/usr/local/sbin/aim-os-node-helper-v05` through a defined canonical helper-path constant and does not consume a pairing code because of an unresolved helper symbol.



## v36 qualification additions

v36 release qualification must additionally prove:

- coordinator and worker `AIM_ADVERTISE_HOST` readback succeeds when Vagrant emits either raw guest output or a machine-name prefix;
- readback uses no nested remote `sh -c` pipeline and extracts only the requested environment key;
- invalid, loopback, link-local, multicast/high-range and historical NAT-only `10.0.2.15` values remain rejected;
- transient/non-zero SSH readback is retried boundedly, and terminal failure includes a concise diagnostic without guessing an address or starting worker reprovisioning;
- full Windows staging reports packaging revision v36 and uses `.aim-os-release/0.8.1/v36/payload`.

## v35 qualification additions

v35 release qualification must additionally prove:

- stale revision-scoped Windows payloads cannot shadow a newer provisioner; a coherent exact-hash compatibility pair is selected/self-healed, while mixed or unknown payloads fail before Vagrant starts;
- packaging revision, Windows shared-core SHA, helper SHA, patcher SHA and enrollment-patcher SHA agree across host preflight, guest provisioner and sealed contents;
- coordinator re-address survives repair by staging the current advertised address to worker convergence and validation targets the current worker fabric endpoint;
- API-key rotation rollback restores the exact prior `aim.env` when no previous interface key existed and also runs for `SystemExit`/helper failures;
- network rollback uses persistent systemd timer/service units, remains recoverable across reboot, and never deletes the transaction receipt after a failed restoration;
- unsafe virtual/tunnel interfaces, invalid IPv4 DNS/gateway addresses and off-subnet gateways are rejected server-side;
- worker disk telemetry measures the filesystem backing `/var/cache/aim-os`;
- Hugging Face and remote Ollama candidate selection includes safe coordinator authoritative-storage headroom and does not recommend an artifact the coordinator cannot download safely;
- production Python entrypoints have no unresolved global symbols, all shell/Python/JSON/embedded-JavaScript syntax checks pass, sealed cores remain byte-equivalent to loose source, nested AIM Mesh checksums/tests pass, and fresh final extraction re-validates manifest/checksum coverage.

## v37 qualification additions

v37 release qualification must additionally prove:

- an active `systemd-networkd` node reports `apply_supported=true`, renders valid AIM-owned DHCP and static IPv4 overlays, arms persistent rollback before reconfiguration, restores/removes the prior overlay on rollback, and rejects AIM-created VLAN links while allowing an already-existing VLAN interface to be selected;
- repeated Control Center heartbeats cannot cancel/starve a model discovery request for the same runtime/category/search key, stale results cannot overwrite a newer selection, and clicking the active category/runtime deliberately refreshes it;
- a healthy 4 GiB-class executor with missing/zero instantaneous available-memory telemetry retains a conservative non-zero model-fit budget derived from total memory, while model load remains the authoritative admission path;
- Hugging Face GGUF discovery can inspect bounded compact-model/category query windows and reports candidate/detail/storage/compute/throughput rejection counters when no recommendation survives;
- model deletion fails closed unless runtime inventory removal is verified, matching `artifacts-v06.json` entries and missing-path entries are pruned, matching Autopilot desired-model/usage references are absent, `active-models.json` is regenerated, and exact deleted OpenClaw/Hermes selections are scrubbed with a persistent reselection interlock;
- cluster-mode llama.cpp deletion does not re-enable or restart coordinator local inference;
- embedded Control Center JavaScript passes syntax validation; all Python sources compile; shell entrypoints pass `bash -n`; both sealed shared-core archives are byte-equivalent to canonical common sources; expected archive hashes match every installer; manifest/checksum coverage is complete; and the final v37 ZIP passes path-hygiene and archive-integrity checks.

## v38 release-integrity regression

v38 qualification additionally requires the authoritative `aim-os-node-helper-v05` SHA-256 to be identical across the loose shared core, Windows sealed shared core, and Linux sealed shared core, and requires every `EXPECTED_HELPER_SHA256` constant in Windows/Linux install or repair paths to equal that authoritative value. Windows packaging revision must be v38 so stale v37 revision-scoped transport is not reused.
## v39 regressions

Release qualification must prove that CPU-friendly and GPU-accelerated render as actionable buttons, change the model-browser request key, and propagate `compute=cpu|gpu` through discovery and optimization. CPU mode must fit against RAM-only worker capacity and report `cpu-friendly`; GPU mode must reject a fabric with zero healthy VRAM and must select a GPU-reporting participant when one exists. Re-selecting the active compute chip must return to `any`.

Network qualification must include a minimal Debian ifupdown fixture where NetworkManager, netplan and active systemd-networkd are absent. The helper must detect `ifupdown`, report `apply_supported=true`, preserve unrelated/IPv6 stanzas, snapshot affected files before mutation, arm rollback before ifdown/ifup, create the AIM-owned interfaces.d IPv4 drop-in, and restore exact prior contents on rollback. New VLAN-link creation must remain rejected for ifupdown while an already-existing VLAN interface remains selectable.



## v40 per-worker token telemetry regressions

Release qualification must prove that a worker ledger appears when execution preparation starts, transitions through prompt evaluation/generation, and persists final prompt/completion/total token counts after completion. Live completion-token sampling must be based on the loopback llama.cpp metrics counter relative to the per-request baseline; final counts must reconcile to llama.cpp OpenAI-compatible `usage` fields or timing counters. Failed/cancelled/interrupted requests must close the active ledger without leaving a permanently running record and must preserve any tokens already observed.

The coordinator `GET /aim/v40/workers/token-telemetry` route must require administrator authorization, fetch worker telemetry over the existing coordinator-to-worker authenticated fabric, and never expose the worker llama.cpp metrics socket directly. Secure shard peers must be represented as assisting the active request but must not be assigned duplicate prompt/output token counts. Embedded Control Center JavaScript must parse successfully and the Cluster page must poll the lightweight token endpoint only while visible at a cadence no faster than once per second.


## v41 hardware enablement regressions

Release qualification requires an offline inventory pass to complete with no repository access; loss of DNS/repository access must produce a persistent waiting state without affecting AIM Mesh service admission. The maintenance service must not depend on `network-online.target`, must run at reduced CPU/I/O priority, and the retry timer must be approximately three minutes with randomized delay. PCI/DRM hotplug may only request the oneshot and must not perform package work inside udev.

Package mutation must defer while compute or the operating-system package manager is active. Hardware packs must fail closed without a configured trust key or on unsafe archive paths, invalid signatures, missing files, SHA-256 mismatch, or size mismatch. The resolver must cover physical-host CPU microcode, firmware, unbound network/storage kernel-module bundles, and NVIDIA/AMD/Intel accelerator paths without arbitrary download scripts.

Accelerator qualification must prove that unverified physical GPUs contribute no scheduler VRAM; CUDA/HIP/Vulkan/SYCL admission requires a matching physical vendor, driver/backend probe, managed llama.cpp provenance and activated backend artifacts. Cluster coordinators remain execution-ineligible. A failed accelerator rebuild must preserve the prior transactional llama.cpp build. Secure Boot may cause a pending-admin/degraded state but AIM OS must never disable it or auto-reboot.

The Hardware Control Center actions must be administrator-authorized, use existing coordinator-to-worker mTLS/broker transport, return without waiting for package installation, and expose Rescan/Retry/Pause/Resume state. Both sealed shared-core archives must contain byte-identical hardware-converger/catalog/runtime sources and every installer integrity constant must match the final sealed payload/helper/patcher bytes.


### v41 additional release gates
- Validate an entirely offline hardware scan and desired-state write with no DNS/repository access.
- Validate signed-pack good path, signature failure, symlink/hardlink rejection, unmanifested payload rejection, OS/architecture/package-manager mismatch rejection, and mixed pack+repository coverage accounting.
- Validate that DNF planning uses cache-only metadata and that repository refresh occurs only in the maintenance convergence path.
- Validate PCI/DRM/USB hotplug rules, completion-relative three-minute timer + jitter, package-manager/active-compute deferral, no automatic reboot, and Secure Boot non-disablement.
- Validate CUDA/HIP/Vulkan/SYCL build-option selection and require vendor probe + AIM llama.cpp `--list-devices` probe before scheduler admission.
- Validate NPU/processing-accelerator inventory remains scheduler-withheld.

## v46 Control Center interaction regressions

Release qualification must prove that the compact Overview topology contains an actionable `openFullTopology()` control, that the action renders/navigates to `cluster-full-topology`, and that the full topology includes every worker in the authenticated snapshot rather than the compact three-worker slice. Embedded JavaScript must parse successfully.

Network qualification must prove all seven Network Configuration tags render as actionable buttons and preserve `aria-pressed` selection state. DHCP and Static IP must set the Mode editor without applying it; Gateway must select static mode before focusing its field; DNS, VLAN and Hostname must focus the matching editor; Cluster Sync must reload live network state and require confirmation before discarding dirty values. Background refresh, manual refresh and node selection must preserve or explicitly confirm disposal of unsaved edits. Selecting any tag must not bypass the existing staged Apply/Commit/Rollback transaction.

Model browser qualification additionally verifies category/runtime/compute selections persist for the browser session so Control Center repaint/navigation cannot reset an intentional filter selection.


## v50 OpenSSH effective-authentication gate

Coordinator qualification must validate the actual root connection context using `sshd -T -C user=root,host=localhost,addr=127.0.0.1`. A Coordinator passes only when `PermitRootLogin yes`, `PasswordAuthentication yes`, `PubkeyAuthentication yes`, and `AuthenticationMethods any` are effective and the root password is unlocked/configured. The global policy must remain `PasswordAuthentication no`. Solo and Worker must remain root key-only unless an explicit Control Center troubleshooting override is active.

## v52 universal single-ISO role and SSH acceptance

- The release has no build-time ISO role selection contract; universal media stages role=auto.
- Fresh universal bootstrap resolves to Solo.
- Solo role-default SSH is root password + public key and password is immediately offered.
- Coordinator role-default SSH is root password + public key.
- Worker role-default SSH is public key only.
- A Control Center enable/disable action persists as an explicit override.
- Worker pairing invokes SSH role reconvergence after the role commit.
- Public-key authentication remains effective in all managed states.
- AIM Mesh 0.15.2 artifact identity is unchanged.
