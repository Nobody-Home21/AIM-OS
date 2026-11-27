# Application installation sanity check — v65 / HF16

**Date:** November 12, 2026

The follow-up concentrated on application installation and defects in the v64 candidate. It found further failures that the earlier general audit did not cover. The corrected source is packaged as AIM OS 0.8.1, application revision v65/HF16; the image-builder family remains r49 RC1. These changes were made to the source distribution, not to a running user server.

## Findings and changes

| Area | Defect found | Implemented correction |
|---|---|---|
| Native Open WebUI updates | Installation stopped the existing service and used `uv venv --clear` on its published environment before new dependencies were installed. A download/dependency failure could leave the existing app unusable. | Build into a separate release directory. Validate Python and the CLI as the service account before switching the stable `venv` link. Guard activation, and restore the previous environment/link, environment file, unit and enabled/running state on activation failure. |
| Generic Docker app updates | Installation force-removed the current container before the new container started. A creation, port, startup or health failure discarded the previous container configuration. | Pull and create a candidate first; stop/rename the old container only for activation. Verify running/health state before committing the receipt. Restore the old container and running/stopped state on failure; preserve bind-backed app data. |
| Docker Open WebUI broker/key synchronization | Configuration synchronization bypassed the app lifecycle and recreated containers directly. It could report synchronization without final readiness and replace the image by pulling a floating tag. | Use the guarded application replacement path, preserve the existing environment, and reuse the installed image identity locally. Confirm health after both reset/configuration convergence and the final normal configuration. Reject a nonstandard data mount rather than silently switching its storage. |
| Apps page controls | Every Open WebUI action sent `method=native`, including when the installed app used Docker. Start/restart/remove then failed the server's method check. | Carry the detected installation method through the buttons and request. Add an explicit Stop control. LibreChat installation still selects Docker. |
| Missing Docker dependency | Docker Open WebUI could queue an install/start/restart before checking runtime selection. | Check the existing exclusive Docker runtime policy before creating those jobs. A missing/conflicting runtime returns an actionable 409. |
| False app-job success | An installer could exit zero with no discoverable CLI/app, or start/stop/remove could return before inventory matched the requested state. | Verify the refreshed component state before declaring the job successful. Incomplete installs, failed starts, still-running stops and still-installed removals raise failures. Installation of an agent may succeed with setup still required; installation does not claim completed onboarding. |
| LibreChat command failures | The previous patch covered readiness exceptions, but a failure in Compose config/up/restart could occur before the old `running=true` receipt was cleared. | Record non-running state before activation. All activation/configuration/readiness failures retain an installed, non-running, diagnostic state with Stop/Remove/retry paths. |
| LibreChat configuration drift | Only `.env` changes triggered a recreation. Repairs to `compose.json` or `librechat.yaml` could be written without applying them to an already-running stack. | Compare all three managed files; any change triggers configuration recreation through the existing locked synchronization path. |
| LibreChat damaged credentials | Existing empty encryption/JWT values were accepted. Silently replacing encryption secrets would risk access to existing encrypted data. | Reject invalid existing credential secrets before writing configuration. Preserve the original file and require recovery of the existing secret; generate secrets only when absent. |
| LibreChat Agents and discovery | Generated `ENDPOINTS=custom` excluded the Agents endpoint. The static app catalog also omitted LibreChat. | Enable `custom,agents` and add LibreChat to the static catalog. Actual agent behavior depends on the assigned model's tool capabilities and still requires a live integration test. RAG/search services are not added by this change. |
| HTTP health checks | Coordinator health helpers accepted 401/404 responses as healthy and could use an external proxy for loopback checks. | Accept only successful/redirect HTTP status ranges; bypass proxy environment settings for local checks. Docker Open WebUI now uses an application health probe rather than only container-running state. |
| Agent installer location/discovery | Upstream scripts were run under the broker's implicit HOME and were not required to produce a working, discoverable CLI. Private-home installs could be invisible to the coordinator. | Install into owned versioned code directories, use explicit HOME/data locations, validate the candidate CLI as `aimagent`, then publish a managed `/usr/local/bin` launcher. OpenClaw uses the upstream prefix installer; Hermes gets explicit code and data directories. Preserve old launchers on failed activation. |
| Agent removal and damaged-agent Stop | Removal delegated to upstream uninstallers with ambiguous state behavior; Stop could fail when the CLI/config was already damaged. | Managed removal stops services, verifies they stopped, and removes owned code/launchers only. Configuration, credentials and conversations remain under the agent state directory. Stop no longer requires a working binary or rewrites startup units. Unknown external/legacy installs are not recursively deleted; they require their original package manager. |
| Compose internals and transaction candidates | Generic Docker inventory exposed the LibreChat database and transient candidate/previous containers as independent apps. Generic removal could break the stack. | Keep Compose members and transaction candidates out of generic inventory. Reject generic LibreChat/database lifecycle operations; use the dedicated stack controls. |
| Damaged installation visibility | Removing a runtime made a Docker-installed Open WebUI disappear from installed-method discovery even though its receipt/data remained. A broken native venv link could also hide the removal path. | Retain Docker receipt evidence and native venv/unit evidence for repair/removal. Missing native code is diagnostic; running/health is not inferred from installation evidence. Starting a Docker app still requires Docker restored. |
| Key-rotation overlap/rollback | Security-key rotation used a different broker resource lock from app configuration, allowing overlap. A LibreChat rollback did not restore its health receipt. | Serialize key rotation with configuration operations. After rollback, restore the prior LibreChat state and confirm readiness when it was running. |

## Verification

| Check | Fresh result |
|---|---|
| Complete Python regression runner | **377 passed, 1 skipped**, plus 2 passing subtests; 27 framework/dependency warnings |
| Application-focused failure injection | **44 passed**; initial pre-fix run reproduced 19 failing cases |
| Browser DOM tests | **6 suites / 78 assertions passed**, including installed-method Restart/Stop/Remove dispatch |
| Linux builder | **14 suites passed** and builder self-test passed |
| Source syntax | **81 Python sources, 35 shell scripts, 7 JavaScript scripts** checked; no syntax errors |
| Changed application code lint | No pyflakes findings in the changed helper, broker, LibreChat or central-services modules |
| Packaging | Shared-core fingerprints, source/Linux/Windows parity, embedded-builder parity, ZIP CRCs and complete checksum inventories verified |
| Live application installations | **Not executed**; use the target acceptance checks below |

Environment/package identities remain recorded in `audit/environment.json`. The skipped test requires an unavailable native PowerShell executable; portable Windows wrapper contracts pass.

The first targeted run reproduced **19 failing cases** before the fixes. Subsequent tests exercise additional replacement, rollback, CLI validation and removal behavior. These are test cases, not a count of independent security vulnerabilities.

Failure injection covers Docker pull/create/stop/rename/start and application health failures, manifest-write failure, preservation of an originally stopped container, failed removal, native service/unit activation failure, dependency-stage failure, credential corruption, configuration drift, runtime admission, and frontend method dispatch. Agent tests use candidate CLI fixtures, actually execute the generated launchers, and verify that removing managed code preserves a user-state sentinel.

Raw results are under `audit/apps-v65/`. The earlier v64 audit and its original evidence remain under `docs/AUDIT-V64.*` and `audit/`; those historical results are not relabeled as new v65 execution. The current `audit/qualification.json` is the authoritative release summary.

## How to apply

1. Extract the complete updated `IAM-OS.zip` into a **new folder**.
2. Preserve a recoverable backup of application databases, volumes, agent state, and configuration.
3. On an existing AIM OS node, run `sudo bash installers/linux/Repair-AIMOS-0.8-Linux.sh` from the extracted folder. This updates the program code; it does not automatically install optional apps, switch runtimes, or start unconfigured agents.
4. For a new ISO, use `Build-Image.cmd` and confirm HF16/v65 in the builder/output name.
5. Refresh Control Center. Use each app's detected install method; install Docker explicitly before Docker apps. OpenClaw/Hermes still need their upstream onboarding/setup before first Start.

New managed agent code lives under `/opt/aim-os/agent-apps/<agent>/code-*`, with a verified launcher in `/usr/local/bin`. Persistent agent state remains under `/var/lib/aim-os/agents`. An existing external CLI is detected and retained; migrate its program using its original package manager, preserving its data, before installing the managed version. This avoids guessing which third-party files can be removed safely.

## Important limits

**Container/environment rollback does not undo database migrations or writes to shared application data.** The new lifecycle restores program/container configuration, receipts and service state. Preserve database backups before an actual application version upgrade. Native Open WebUI data and generic Docker bind mounts survive a failed activation, but a database schema changed by the candidate may require backup restoration.

No Docker daemon, actual container/image pull, live LibreChat/MongoDB deployment, complete Open WebUI dependency installation, real OpenClaw/Hermes upstream installation, or chat/model/agent execution was run in this environment. The upstream installer scripts were downloaded for inspection, not executed. Tests invoke the production lifecycle logic with isolated filesystem state and command/service/container fixtures. They do not certify an upstream release or a target deployment.

Upstream app images/installers still move independently of this source release. Immutable digest/commit promotion, target ISO boot, HTTPS administration, GPU inference, systemd boot/reboot persistence and autonomous HA remain subject to the earlier audit's acceptance requirements. One PowerShell-dependent check remains skipped when `pwsh` is unavailable.

Before production, test one fresh install and one upgrade/repair of each required app; verify persistent data, login, model discovery and real chat. For LibreChat, create/use an agent with an explicitly assigned worker-served model, then exercise API-key rotation and rollback. Test Stop/Start/Remove/Reinstall, port conflicts, failed downloads and storage exhaustion on disposable copies.

## Upstream behavior checked

- [Docker container creation](https://docs.docker.com/reference/cli/docker/container/create/) — a container can be created before it is started; lifecycle verification remains separate.
- [Open WebUI installation](https://docs.openwebui.com/getting-started/quick-start/) — Python/uv installation and persistent data configuration.
- [LibreChat environment configuration](https://www.librechat.ai/docs/configuration/dotenv) and [Agents](https://www.librechat.ai/docs/features/agents) — available endpoints are explicitly configured; agent/model capabilities require integration testing.
- [OpenClaw installer](https://docs.openclaw.ai/install/installer) — managed prefix installation and skipped onboarding.
- [Hermes installer source](https://github.com/NousResearch/hermes-agent/blob/main/scripts/install.sh) and [uninstallation guidance](https://hermes-agent.nousresearch.com/docs/getting-started/updating) — explicit source/data locations and the distinction between removing code and deleting user data.
