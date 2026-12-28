# HF29 LibreChat native method validation

Date: 2026-12-28.

## Result

This VM record covers commit `a35bcb3`. Later code review fixes are listed in
[Code review follow-up](#code-review-follow-up); the native VM run was not
repeated for those later edits. A live Docker Compose validation on 2026-12-28
is recorded in [Docker live validation](#docker-live-validation).

The LibreChat native method was run in a disposable Debian GNU/Linux 13
(trixie) systemd VM with llama.cpp installed, without Docker or Ollama. The
final fresh `install` run used LibreChat `v0.9.0-rc1` at pinned commit
`991b5a5fd23f88feb8afcfec9cd2ff79a30ae7af` and Node.js `24.24.0` (`npm`
`11.21.3`). Package installation, systemd units, listeners, `/health`, module
status and the final verification scripts passed. The native `.env` sets
`SCHEDULES_SINGLE_PROCESS=true`, and the LibreChat scheduler engine started
without Redis.

Fixes in `core/aim-os-v05/py/librechat_v63.py`:

- `models.default` is the non-empty list `['AIM']` with `fetch: True`.
- `wait_ready(seconds=300)` replaces the 120-second default.
- LibreChat is pinned to the tested commit instead of the moving `main`
  branch.
- Native installs require Node.js 24 LTS and use NodeSource `setup_24.x`.
- Native `.env` sets `SCHEDULES_SINGLE_PROCESS=true` because AIM OS starts one
  LibreChat Node process and no Redis.

## VM and runtime

- QEMU TCG VM (no KVM), 4 vCPU, 4 GiB RAM, using an overlay `lc-native.qcow2`
  of the earlier installed AIM OS disk `disk6.qcow2`. PID 1 was systemd and
  `systemctl is-system-running` returned `running`.
- The earlier first-boot service and timer were disabled, and a fixture
  `/etc/aim-mesh/aim.env` supplied the AIM broker interface key and port. No
  Docker binary or `/var/lib/docker` existed. No Ollama binary or
  `/opt/aim-os/runtimes/ollama` existed.
- For bootstrap only, `curl`, `ca-certificates`, `python3` and `libgomp1` were
  installed manually before the module ran.
- llama.cpp: official release `b13744`
  (`llama-b13744-bin-ubuntu-x64.tar.gz`, SHA-256
  `99d175049fd67ebc81b20f47881c3d235a9b772b7820ad853b14a44cf5d933cc`),
  extracted to `/opt/llama.cpp/build/bin`, with `/usr/local/bin/llama`,
  `llama-cli` and `llama-server` symlinks. Both binaries reported
  `version: 1.2.0-dev (build 13744, commit 25c79c810)`.
- Before the runs, `runtime_policy_v62.installed()` returned
  `{"docker": false, "llama_cpp": true, "ollama": false}` and
  `conflicts("llama_cpp")` was `[]`.
- Current modules were copied to `/usr/local/lib/aim-os/`:
  `runtime_policy_v62.py` SHA-256
  `0988830dccc926232e3e9eaf080e55425c97120c385308668ce1e340f58063d9`
  and final `librechat_v63.py` SHA-256
  `642cca870d729e6a3c00615bee176be9fc07b02209ab59ea4f0bc888918ae626`.

## Native install runs

### First run and compatibility fix

The first native `install` cloned `main` (`v0.9.0-rc1`, 12,217 files) with
Node.js `v22.24.0` and npm `10.9.9`. MongoDB `8.0.40` came from the `bookworm`
fallback because the `trixie` repository had no package. `npm ci` and
`npm run frontend` completed, but the first startup failed config validation:

```text
Invalid custom config file at /var/lib/aim-os/apps/librechat-native/librechat.yaml:
"path": ["endpoints","custom",0,"models","default"],
"message": "Too small: expected array to have >=1 items"
Exiting due to invalid configuration.
```

The default 120-second readiness wait was also shorter than the first startup
on this TCG VM. The schema and timeout fixes were applied, the module was
copied to the VM, and `librechat_v63.action('restart', run, method='native')`
returned healthy with `elapsed_seconds=129.5`.

### Second full install (fixed schema, `main`, Node 22)

A fresh full `install` with the fixed schema module and an empty source tree
completed with `NATIVE_INSTALL_SCRIPT_OK`, `elapsed_seconds=2353.2` and
`ACTION_RESULT {"data_preserved": true, "healthy": true, "installed": true, "method": "native", "port": 3080, "running": true}`.
`/root/verify_librechat_native.sh` returned `NATIVE_VERIFY_OK`. Focused tests
after this run: **82 passed in 5.65s**.

Node.js `v22.24.0` emitted 15 `EBADENGINE` warnings during `npm ci`:
`@librechat/agents@4.2.43` requires `node >=24.0.0` and
`@librechat/channel-gateway@0.1.0` requires `node >=24`.

### Pin and Node 24 decision

- The tested commit is `991b5a5fd23f88feb8afcfec9cd2ff79a30ae7af` (package
  version `v0.9.0-rc1`, commit date 2026-12-27). The module now sets
  `NATIVE_COMMIT` to this SHA. It runs `git init`, `git fetch --depth 1
  <repo> <sha>` and `git checkout --detach <sha>`. An existing checkout is
  reused only when a direct `git rev-parse --verify HEAD` probe inside the
  module matches the pinned commit; the probe does not depend on the command
  callback output. Later upstream schema changes cannot reach an install
  until the pin, tests and validation are updated together.
- Upstream `.nvmrc` is `24.24.0` and the workspace packages require Node
  `>=24`. Node.js 24 (Krypton) is Maintenance LTS until 2028-04-30; Node.js 22
  reaches end of life on 2027-04-30. Node.js 26 is Active LTS, but LibreChat
  declares `24.24.0`, so the module pins the Node 24 LTS line with
  `NODE_MIN_MAJOR=24` and NodeSource `setup_24.x`. Node 22 no longer passes the
  version check and is upgraded during install.

### Final fresh install (pinned commit, Node 24)

The source tree was removed; MongoDB data and `.env` were kept. The updated
module (SHA-256 `4fbbf4d38d4b9e282e231d9afb75be73a049da5a239a3d80e8362187436a747f`,
before the later HEAD probe fix) was copied to the VM and a full native
`install` ran:

- NodeSource `setup_24.x` upgraded `nodejs` from `22.24.0-1nodesource1` to
  `24.24.0-1nodesource1`; npm reported `11.21.3`.
- `git init` ran in the empty source directory. `git rev-parse HEAD` failed
  with exit 128 on the empty repository and the module continued to fetch.
  `git fetch --depth 1 https://github.com/danny-avila/LibreChat.git 991b5a5fd23f88feb8afcfec9cd2ff79a30ae7af`
  and `git checkout --detach 991b5a5fd23f88feb8afcfec9cd2ff79a30ae7af`
  succeeded (`HEAD is now at 991b5a5`).
- `npm ci` completed with **0 `EBADENGINE` warnings**. `npm run frontend`
  completed. The module wrote `.env` and `librechat.yaml`, wrote and enabled
  `aim-os-librechat-mongodb.service` and `aim-os-librechat.service`, and
  restarted both units.
- Result: `NATIVE_INSTALL_SCRIPT_OK`, `elapsed_seconds=3029.3`,
  `ACTION_RESULT {"data_preserved": true, "healthy": true, "installed": true, "method": "native", "port": 3080, "running": true}`.
  Module status showed `installed: true`, `running: true`,
  `install_method: native`, `installed_methods: ["native"]`; Docker stayed
  `installed: false, running: false`. Runtime policy stayed
  `{"docker": false, "llama_cpp": true, "ollama": false}`.

### Checkout reuse probe fix

The first version of the HEAD probe read stdout from the `run` callback. The
real callbacks do not return command output, so that probe always saw an empty
value and would fetch the pinned commit again on every reinstall. The module
now runs `git -C <src> rev-parse --verify HEAD` directly with captured output
and treats a non-zero exit (empty or missing repository) as no HEAD.

After copying module SHA-256
`2c12ac40a6a84a1efd69cc2ee52634ddd33f5867c1602baa79ed9b22d142a0ef` to the VM,
`/root/live_reuse_check.py` called `_ensure_native_source` with a callback that
fails on any `git` command and records the remaining calls. Result:
`live_git_head=991b5a5fd23f88feb8afcfec9cd2ff79a30ae7af` and
`LIVE_REUSE_CHECK_OK`; only the `npm ci` and `frontend` calls were recorded.
`verify_pin_node.sh` returned `PIN_NODE_VERIFY_OK` and `/health` returned `OK`
after this module update.

### Single-process scheduler fix

Before this fix, the LibreChat journal for the native service logged that the
`schedules` scheduler and the `events` reconcilers did not start because Redis
was off, and that schedule writes were permanently unavailable (`503`). The
native method runs exactly one Node process under one systemd unit, with no
Redis, so the correct setting is `SCHEDULES_SINGLE_PROCESS=true`.

- `_build_env('native')` now writes `SCHEDULES_SINGLE_PROCESS=true` to `.env`
  and corrects an old `false` value during `configure`. At that commit, the
  Docker Compose branch was unchanged (the follow-up below adds the same
  single-process setting there).
- Module SHA-256
  `642cca870d729e6a3c00615bee176be9fc07b02209ab59ea4f0bc888918ae626` was copied
  to the VM. `/root/restart_librechat_native.py` returned `NATIVE_RESTART_OK`,
  `elapsed_seconds=138.6` and
  `ACTION_RESULT {"data_preserved": true, "healthy": true, "installed": true, "method": "native", "port": 3080, "running": true}`.
- `.env` line 16 is `SCHEDULES_SINGLE_PROCESS=true` with mode `600`. The
  service is `active` with PID 9875 (`mongod` PID 9864). `GET /health`
  returned HTTP 200 with body `OK`.
- `/root/verify_scheduler.sh` returned `SCHEDULER_VERIFY_OK`. The journal for
  PID 9875 contains `info: [schedules] engine started` and has 0 lines with
  `NOT started` or `PERMANENTLY unavailable`. Other startup messages are
  warnings only: `METRICS_SECRET is not set` (`/metrics` returns 401),
  `TRUST_PROXY is not set`, the optional RAG API is not reachable, and
  `Outdated Config version: 1.3.17` (latest 1.3.20). None is a scheduler or
  health failure.
- `verify_pin_node.sh` returned `PIN_NODE_VERIFY_OK` and
  `verify_librechat_native.sh` returned `NATIVE_VERIFY_OK` after the restart.

## Verified state

Command `/root/verify_pin_node.sh`; result `PIN_NODE_VERIFY_OK`:

- `pinned_head=991b5a5fd23f88feb8afcfec9cd2ff79a30ae7af`.
- `node_version=v24.24.0`, `npm_version=11.21.3`.
- `librechat.yaml` has the non-empty default model list and `"fetch": true`.
- Module constants match the pinned commit, `NODE_MIN_MAJOR == 24` and
  `NODE_SETUP_SERIES == '24.x'`.

Command `/root/verify_librechat_native.sh`; result `NATIVE_VERIFY_OK`:

- OS: `Debian GNU/Linux 13 (trixie)`; PID 1 `systemd`;
  `systemctl is-system-running` returned `running`.
- Packages (`dpkg-query`, status `install ok installed`):
  `nodejs 24.24.0-1nodesource1`, `mongodb-org-server 8.0.40`,
  `git 1:2.47.3-0+deb13u1`, `build-essential 12.12`,
  `curl 8.14.1-2+deb13u7`, `ca-certificates 20250419+deb13u1`,
  `python3 3.13.5-1`. `mongod --version` showed `db version v8.0.40`.
- No Docker: `docker=absent`, `docker_state=absent`.
- No Ollama: `ollama=absent`.
- Units: `aim-os-librechat-mongodb.service` and `aim-os-librechat.service`
  were both `enabled` and `active`, with `SubState=running` and
  `ExecMainStatus=0`; after the scheduler restart, MainPIDs were 9864
  (`mongod`) and 9875 (`node`).
- Listeners: `node` on `0.0.0.0:3080`, `mongod` on `127.0.0.1:27017`.
- Health: `GET http://127.0.0.1:3080/health` returned HTTP 200 with body `OK`
  (`Content-Type: text/html; charset=utf-8`).
- Receipt `/var/lib/aim-os/apps/librechat-native/manifest.installed.json`
  recorded `installed: true`, `running: true`, `install_method: native` and
  `health_error: null`.
- `.env` mode was `600`; unit files were mode `644`. `.env` had
  `HOST=0.0.0.0`, `PORT=3080`, `NODE_ENV=production`,
  `CONFIG_PATH=/var/lib/aim-os/apps/librechat-native/librechat.yaml`,
  `MONGO_URI=mongodb://127.0.0.1:27017/LibreChat`,
  `ENDPOINTS=custom,agents` and `SCHEDULES_SINGLE_PROCESS=true`.
- Module status and runtime policy:
  `runtime={"docker": false, "llama_cpp": true, "ollama": false}`; status
  `installed: true`, `running: true`, `install_method: native`,
  `installed_methods: ["native"]`.

## Code review follow-up

A full code review of the LibreChat native and Docker methods and their
control-plane integration found and fixed these issues:

- Fresh minimal Debian/Ubuntu images can start with empty apt lists. The first
  prerequisite install now runs `apt-get update` before `apt-get install`.
- The NodeSource setup script previously used a predictable `/tmp` path and
  could remain after a failed download. It now uses a private temporary file
  in the system temp directory with mode `0600` (`NamedTemporaryFile` with
  `delete=False`) and removes it in `finally`. Apt metadata is refreshed before
  base packages and again after the NodeSource repository script. A shared
  `_node_ready(run)` check requires both Node.js 24+ and `npm` before and after
  bootstrap.
- Native LibreChat actions checked that llama.cpp existed but did not enforce
  the llama.cpp/Ollama exclusion rule. Both native and Docker LibreChat actions
  now enforce runtime exclusivity in the module, control API and helper:
  native requires exclusive llama.cpp, and Docker requires exclusive Ollama.
  When both runtimes are installed, both methods are rejected until the
  conflicting runtime is removed.
- Native configuration sync rewrote systemd units and restarted LibreChat
  without `systemctl daemon-reload`. Sync now reloads systemd before restart.
- Native stop now passes only existing unit files to `systemctl stop`, so a
  partial unit set does not make stop fail.
- The Docker Compose method also runs one LibreChat Node process with no Redis.
  Its `.env` now receives `SCHEDULES_SINGLE_PROCESS=true` too, matching the
  upstream scheduler safety gate (`packages/api/src/schedules/topology.ts`).
- `librechat.yaml` now declares config version `1.3.20` to match the pinned
  LibreChat commit and remove the outdated-version warning. The pinned
  `librechat.example.yaml` declares `version: 1.3.20`.
- The interface/agent catalog advertised only Docker for LibreChat. It now
  lists native and Docker methods and the native recommendation.
- The status API, helper and UI now report the llama.cpp/Ollama conflict
  consistently. With both runtimes installed, both method requirements have
  `installed: false` (`conflict: ollama` for native, `conflict: llama_cpp` for
  Docker), `prerequisites_ready` is false, the UI shows the matching conflict
  message and disables Install for both methods, the helper exits cleanly, and
  the module/control API reject both actions.
- Native sync now reconciles systemd units independently of config changes:
  it writes only changed unit files, repairs unit-only drift even when `.env`
  and `librechat.yaml` are unchanged, runs `systemctl daemon-reload` only when
  a unit changes, restarts MongoDB only when its unit changed, then restarts
  the LibreChat app when config or units changed. Focused tests exercise real
  unit-file change detection, unit-only repairs and config changes.
- LibreChat method runtime requirements and conflict details now come from one
  policy helper (`runtime_policy_v62.librechat_requirement`) used by status,
  control API, helper and module. Native config files are written only when
  content or mode changes, so a no-op sync leaves `.env` and `librechat.yaml`
  untouched. Tests cover conflict rejection for install, start and restart of
  both methods at each layer.
- A live Docker run showed that `registry.librechat.ai/librechat-ai/librechat:latest`
  still resolves to `v0.8.9` (`CONFIG_VERSION 1.3.19`), so config version
  `1.3.20` logged `Outdated Config version`. The Docker image now pins
  `registry.librechat.ai/librechat-ai/librechat:v0.9.0-rc1@sha256:acf517c14d7270226167a2164ea722994bc9c5b616a17a9f16ae115e6420d78a`
  (OCI index digest), the same release version and config schema as the pinned
  native commit, and config `1.3.20` loads without that warning. MongoDB is
  now pinned by release tag and OCI index digest as `MONGO_IMAGE`. The Docker
  release check verifies the running `api` and `mongodb` containers use the
  pinned references. See
  [Docker image pin and re-qualification](#docker-image-pin-and-requalification).

The config-version, Docker image pin and Docker scheduler changes have a live
Docker Compose run recorded in [Docker live validation](#docker-live-validation).

Focused tests after the MongoDB pin and Docker sync fix: **168 passed** in
`tests/test_librechat_methods_v67.py` (50 passed),
`tests/test_librechat_release_check_v67.py` (12 passed),
`tests/test_app_sanity_v65.py`, `tests/test_control_apps_v63.py`,
`tests/test_runtime_lifecycle_v62.py` and `tests/test_extensions_harness_v67.py`
(106 passed). Node UI checks passed: `tests/test_settings_apps_v63.cjs`
(25 checks, including both LibreChat conflict messages and disabled Install
buttons) and `tests/test_app_installs_v65.cjs` (16 checks). `pyflakes`
reported no issue in the changed Python files and helper. Current
`librechat_v63.py` SHA-256:
`043ab9d1b8e4c93d1c0eb5671ae86f016aee5f4a53c4dcb31b1ae3cfaecd22cc`.

## Docker live validation

Date: 2026-12-28. Environment: WSL2 Ubuntu 24.04 LTS test distro (`aim-test`),
systemd PID 1, Docker 29.1.3, Compose v2.40.3, cgroup v2, overlayfs. A fixture
`/etc/aim-mesh/aim.env` supplied `AIM_INTERFACE_KEY` and
`AIM_COORDINATOR_PORT=17800`; a dummy executable
`/opt/aim-os/runtimes/ollama/bin/ollama` satisfied the Docker method's Ollama
runtime prerequisite. `runtime_policy.installed()` reported
`{"llama_cpp": false, "ollama": true, "docker": true}`. No real model or
coordinator broker was running.

The module's real `librechat_v63.action('install', run, method='docker')` was
run. The first trial used the old floating `:latest` image (image created
2026-11-17, package version `v0.8.9`). It installed and became healthy, but
the container logged:

```text
Outdated Config version: 1.3.20
Latest version: 1.3.19
```

The registry tags showed `latest` on the older `v0.8.9` image and a separate
`v0.9.0-rc1` release tag. `IMAGE` now uses the digest-pinned reference
`registry.librechat.ai/librechat-ai/librechat:v0.9.0-rc1@sha256:acf517c14d7270226167a2164ea722994bc9c5b616a17a9f16ae115e6420d78a`.
The OCI index digest is
`sha256:acf517c14d7270226167a2164ea722994bc9c5b616a17a9f16ae115e6420d78a`;
its platform manifests include linux/amd64
`sha256:a21a4cc505ce31b6b801ce61ea535da973ac9c8ecffc0b3cbf37e03c3e103d09`
and linux/arm64
`sha256:540c5465a585f3663edd644ede2eeceaedeedf4e1b734b319f116eb9408bcd8e`,
plus unknown/unknown attestation manifests. The image was created 2026-12-25,
has package version `v0.9.0-rc1`, and is 1,144,430,496 bytes. The live run was
repeated after the digest pin, shared policy helper and no-op sync fix with
module SHA-256
`e3642efd3783dd785fd278207dc79d27689dfd7b6bb23fd21c2546e788da9d06`:

- `docker compose config --quiet`, pull, `up -d`, and `wait_ready()`
  completed; `action` returned `{"installed": true, "running": true,
  "healthy": true, "method": "docker", "port": 3080, "data_preserved": true}`
  in 29.5 seconds.
- `docker exec aimapp-librechat printenv SCHEDULES_SINGLE_PROCESS` printed
  `true`; the host `.env` (mode `600`) also set
  `SCHEDULES_SINGLE_PROCESS=true`.
- `docker exec aimapp-librechat cat /app/librechat.yaml` returned config
  version `1.3.20`; the host `librechat.yaml` (mode `644`) also had version
  `1.3.20`.
- `GET http://127.0.0.1:3080/health` returned HTTP `200`.
- `docker compose logs --no-color` had 1875 lines and **0** lines matching
  `Outdated Config` (the old `latest` run had 1). The logs contained
  `Connected to MongoDB` and `Server listening on all interfaces at port 3080`.
- Both containers ran with images
  `registry.librechat.ai/librechat-ai/librechat:v0.9.0-rc1@sha256:acf517c14d7270226167a2164ea722994bc9c5b616a17a9f16ae115e6420d78a`
  and `mongo:8.0.20`. That run used the MongoDB tag; MongoDB is now pinned
  below. The test stack was removed after the run.

## Docker release check

`tools/check-librechat-docker-release.py` is the repeatable release check. It
runs the real `librechat_v63.action('install', run, method='docker')` against an
isolated temporary project, fixture `aim.env`, dummy Ollama runtime, free port
and random separate container names. It removes the stack, volumes, network
and temporary files on a normal exit; a hard kill or runner timeout can leave
isolated resources behind.

It exits `0` only when:

- the container `SCHEDULES_SINGLE_PROCESS` value is `true`;
- the container `/app/librechat.yaml` version equals `CONFIG_VERSION`;
- the running `api` container image equals the digest-pinned `IMAGE`, and the
  running `mongodb` container image equals the digest-pinned `MONGO_IMAGE`;
  both constants contain `@sha256:`;
- the container logs contain no `Outdated Config` line (case-insensitive).

It exits `1` when the install fails or any check fails. It exits `2` when
Docker or Docker Compose is unavailable. The
`librechat-docker-release-check` job in
`.github/workflows/librechat-docker-release.yml` runs the unit tests and this
script on pushes and pull requests that touch the check script, its tests,
LibreChat module or this record.

Observed on 2026-12-28 in WSL2 Ubuntu 24.04 (`aim-test`) with Docker 29.1.3
and Compose v2.40.3, with current module SHA-256
`043ab9d1b8e4c93d1c0eb5671ae86f016aee5f4a53c4dcb31b1ae3cfaecd22cc`:
`python3 tools/check-librechat-docker-release.py` printed
`PASS: Docker LibreChat scheduler, config version 1.3.20, MongoDB image and logs are valid.`
and exited `0`. The running `api` and `mongodb` container images matched
`IMAGE` and `MONGO_IMAGE`. The isolated `aimapp-librechat-rc-*` containers,
`aim-librechat-rc-*` volumes and networks, and temporary directory were absent
after exit. The live run covers the pass path; the failure conditions
(including an unpinned or different LibreChat or MongoDB image) and exit codes
`1` and `2` are covered by unit tests with fake compose output.

## Docker image pin and re-qualification

`librechat_v63.py` pins both Docker images with release tags and OCI index
digests. `IMAGE_RELEASE`, `IMAGE_DIGEST` and `IMAGE` combine as
`registry.librechat.ai/librechat-ai/librechat:v0.9.0-rc1@sha256:acf517c14d7270226167a2164ea722994bc9c5b616a17a9f16ae115e6420d78a`;
the OCI index digest keeps linux/amd64 and linux/arm64 pulls working while
rejecting later tag changes. `MONGO_IMAGE_RELEASE='8.0.20'`,
`MONGO_IMAGE_DIGEST='sha256:098862b1339f031900ca66cf8fef799e616d6324fa41b9a263f2ec899552c1ef'`
and `MONGO_IMAGE='mongo:8.0.20@sha256:098862b1339f031900ca66cf8fef799e616d6324fa41b9a263f2ec899552c1ef'`
pin MongoDB the same way. Its index includes linux/amd64 manifest
`sha256:972a9fa5d0f06418faa85d3f831ebba14e203a55dee5cd2dbcaf09490d2eff31`
and linux/arm64 manifest
`sha256:51ea5d1d0b72b8a4fc11045abd4a88794a3a190e945631d6f09bb7d378f33c70`,
plus attestation and Windows manifests. Neither image uses a floating tag.

The compose stack is generated from these constants. On an existing Docker
install, `sync()` compares the rendered `mongodb` image before and after
`configure('docker')` and adds `mongodb` to `docker compose up -d
--force-recreate` when that image changes (`api` is recreated for any changed
configuration). A focused test changes the rendered MongoDB pin, runs `sync()`
and checks the recreate command and the new image in `compose.json`.

To re-qualify after an upstream tag or config-schema update:

1. Choose a LibreChat release tag, not `latest`. Pull `repo:tag` and record the
   image's `RepoDigests` entry, `/app/api/package.json` version, creation date
   and size. Confirm `docker pull repo:tag@sha256:<index digest>` succeeds. For
   a MongoDB update, choose an 8.0.x tag, pull it, read `RepoDigests` and
   `docker manifest inspect` (confirm the OCI index media type and digest), and
   confirm `docker pull mongo:tag@sha256:<index digest>` succeeds. Record both
   tags and index digests.
2. Read the LibreChat image's `CONFIG_VERSION` (for example from
   `packages/data-provider/src/config.ts` or the startup log). Compare it with
   `CONFIG_VERSION` in `librechat_v63.py` and with the pinned native commit's
   `librechat.example.yaml`. If the schema changed, update `CONFIG_VERSION`,
   the config shape, tests and this record together. Update `NATIVE_COMMIT`
   only with a repeated native validation.
3. Set `IMAGE_RELEASE`, `IMAGE_DIGEST` and `IMAGE`; for a MongoDB update set
   `MONGO_IMAGE_RELEASE`, `MONGO_IMAGE_DIGEST` and `MONGO_IMAGE`. Keep both
   images digest-pinned and update the pin tests and this record.
4. Run `python3 tools/check-librechat-docker-release.py`. It starts Docker
   LibreChat with the module action and fails if container
   `SCHEDULES_SINGLE_PROCESS` is not `true`, the container
   `/app/librechat.yaml` version differs from `CONFIG_VERSION`, the running
   `api` or `mongodb` container image differs from `IMAGE` or `MONGO_IMAGE`
   (or either constant lacks `@sha256:`), or `Outdated Config` appears in
   container logs. Confirm it prints `PASS` and removes its stack. Existing
   Docker installs converge changed pins on the next `sync()`, which recreates
   the affected `api` and `mongodb` containers. For manual diagnosis, also
   check `/health` HTTP 200 and host `.env`.
5. Run focused Python tests, UI checks and package/parity tests. Rebuild with
   Windows `python tools/rebuild-release.py`, verify `CHECKSUMS.sha256`, and
   record the date, both tags and index digests, package version, config
   version, checks and limits in this file.

## Checks after the changes

- WSL focused pytest on `tests/test_librechat_methods_v67.py`,
  `tests/test_app_sanity_v65.py` and `tests/test_control_apps_v63.py`:
  **89 passed**. This is the 82-test set from the second install plus
  seven tests: existing checkout reuse at the pinned commit, checkout update
  from another commit, rejection of a non-git source directory, the direct git
  HEAD probe on a real repository, the Node 24 version policy, the native
  single-process scheduler `.env` setting and repair of an old `false` value,
  and the broker model list for LibreChat `fetch: True`.
- The broker model-list test calls the real `/aim/v06/openai/v1/models` route
  handler with fixture installed models. It checks interface-key
  authentication (missing key returns 403, wrong key returns 403), `object:
  "list"`, model IDs, collision prefixes such as `llama_cpp/qwen` and
  `ollama/qwen`, exclusion of non-inference and unnamed rows, and that the
  native LibreChat config points at `http://127.0.0.1:<port>/aim/v06/openai/v1`
  with `fetch: True`.
- Live VM checks: `PIN_NODE_VERIFY_OK`, `NATIVE_VERIFY_OK`,
  `SCHEDULER_VERIFY_OK`, and `LIVE_REUSE_CHECK_OK` with
  `live_git_head=991b5a5fd23f88feb8afcfec9cd2ff79a30ae7af`.
- Fresh `install` log: `NATIVE_INSTALL_SCRIPT_OK` with 0 `EBADENGINE`
  warnings.

## Limits

- QEMU used TCG software emulation (no KVM), so the final fresh install took
  about 3030 seconds and Node startup took about 120 seconds; timing does not
  represent normal hardware.
- No model was loaded and no chat completion or browser login was sent. The
  VM had no installed models and the coordinator service was not running, so
  the broker model-list check is the focused route test, not a live LibreChat
  model picker request.
- `SCHEDULES_SINGLE_PROCESS=true` is valid for the packaged single-process
  deployments (native systemd unit, or one Docker Compose `api` container,
  with no Redis). Do not copy it to a multi-replica or Redis-backed
  LibreChat deployment.
- The journal warnings for `METRICS_SECRET`, `TRUST_PROXY` and the optional RAG
  API remain because they are outside this validation. The historical VM run
  logged the outdated config version (`1.3.17` vs latest `1.3.20`); `config()`
  now writes `1.3.20`, and the live Docker validation confirmed there is no
  outdated-version warning with the pinned digest reference.
- MongoDB `trixie` packages were not available; the module used the existing
  `bookworm` fallback.
- The final full fresh install ran module SHA-256 `4fbbf4d3...`. The HEAD
  probe fix (`2c12ac40...`) was checked on the live VM tree with
  `LIVE_REUSE_CHECK_OK`, and the scheduler fix (`642cca87...`) was applied in
  the VM with the native `restart` action and checked with
  `SCHEDULER_VERIFY_OK`, `PIN_NODE_VERIFY_OK`, `NATIVE_VERIFY_OK` and `/health`
  `OK`. A full fresh install was not repeated with the later module hashes.
  The fresh VM install covered the empty-repository path; the reuse-at-pin
  path was checked live, and the other-commit checkout path is covered by a
  focused test.
- The code review follow-up changed `librechat_v63.py` again. The live native
  VM install was not repeated for those edits; focused tests, static checks and
  the separate live Docker validation with the final module were run. The
  second fresh-install retry
  reached the npm cache and `npm ci` before the test environment was stopped,
  so it provides no new pass/fail result.
- The Docker validation used a fixture broker key and a dummy Ollama
  executable; it did not test a real Ollama process, a loaded model, chat
  completion, model-list fetch from a live broker, or browser login. It also
  ran in the WSL2 test distro, not a full AIM OS coordinator install.
- The commit pin is manual. When updating `NATIVE_COMMIT`, repeat the fresh VM
  install and update the tests and this record.
- The Docker image digest pins (LibreChat and MongoDB), `CONFIG_VERSION`
  and native commit pin are manual decisions.
  `tools/check-librechat-docker-release.py` automates the scheduler, config
  version, running LibreChat and MongoDB image and outdated-config log
  assertions after those constants change. It does not choose upstream tags,
  compare schemas or test native installs.
- The `qualification` block copied by `tools/rebuild-release.py` from
  `audit/hf19/qualification.json` is a historical HF19 snapshot. Current file
  hashes are in `manifest.files`, `builder-manifest.json` and
  `CHECKSUMS.sha256`; the historical block was not regenerated.
