# AIM OS v65 HF26-R2 — cumulative full source release candidate

**New:** HF26 streaming integrity, bounded SSE parsing, Open WebUI signing-key and upgrade safety. See [FULL-SOURCE-HF26-R2.md](FULL-SOURCE-HF26-R2.md) and [FULL-SOURCE-HF26.md](FULL-SOURCE-HF26.md) and [HF26 surgical audit](docs/HF26-SURGICAL-AUDIT.md).

# AIM OS 0.8.1 v65 HF25 — cumulative reliability source candidate

Read [HF25 full source notes](FULL-SOURCE-HF25.md) and [Open WebUI surgical audit](docs/HF25-OPENWEBUI-RELIABILITY-AUDIT.md). Includes cumulative HF19–HF25. Existing coordinator systems use the guarded `hotfixes/HF25-OpenWebUI-Reliability/Apply-HF25-OpenWebUI.sh`; extracting this archive does not install the fix.

---

# AIM OS 0.8.1 v65 HF24 — cumulative source release candidate

Read [HF24 cumulative source notes](FULL-SOURCE-HF24.md) for the latest GGUF audio classification and native tool-call schema-echo repair. This package includes HF19–HF24. **Existing nodes require the guarded HF24 installer; extracting this archive does not update the system.**

---

# AIM OS 0.8.1 / v65 HF19 — Enrollment Recovery, Worker Portal and Discovery

HF19 repairs the reported successful-enrollment/failed-worker-start condition, adds an authenticated worker enrollment portal, adds coordinator-approved first enrollment through existing LAN discovery, and fixes clipped Control Center navigation. Existing HF18 application, installer and hardware behavior remains included.

## Existing installation: apply the repair

Extract the complete archive into a new directory. On the coordinator and each worker, run as root from that directory:

```bash
bash Repair-HF19-Enrollment.sh
```

The repair verifies the sealed source, refuses active workloads, preserves a private backup of installed code/configuration/identity, and applies the new overlay. It does not reinstall the OS or deliberately replace enrollment. On the affected worker it recovers the existing `/root/.aim-mesh` identity when unambiguous, preserving its original node ID. If a local service still needs attention, use `aim-os-enroll status` and `aim-os-enroll resume`; the portal remains available for recovery.

## Enrollment and approval

- Worker portal: `https://WORKER-IP:7846/`. Obtain its per-node access key with `aim-os-enroll portal-key`; inspect its TLS certificate fingerprint with `aim-os-enroll portal-fingerprint`.
- Secure coordinator Control Center: `https://COORDINATOR-IP:7845/control`. Use the normal coordinator administrator key.
- A never-enrolled worker discovers compatible coordinators over UDP 7819 and requests enrollment. Approve its **Enrollment request** in the coordinator Control Center using the code displayed in the worker portal. The worker then enrolls automatically over pinned HTTPS. The existing separate **Approve Collaborator** step still governs workload permission.
- Workers with existing, partial, detached or historical enrollment never automatically adopt a new coordinator. Use **Recover / start existing enrollment**, or upload a new package and complete the explicit replacement confirmation and old-membership acknowledgment.
- Multiple discovered coordinators require selection in the worker portal. Across routed networks or when discovery is blocked, upload an exported `aim-enrollment.json` instead.

Read [the complete HF19 audit, repair guide and validation limits](docs/HF19-ENROLLMENT-AND-UI-AUDIT.md) or its [HTML report](docs/HF19-ENROLLMENT-AND-UI-AUDIT.html). Fresh evidence is in `audit/hf19/`. Source regression checks include real HTTPS exchanges, real-browser viewport checks and the existing application/Mesh suites. This remains a release-candidate source/builder package: no target VM, physical host or ISO was booted in this workspace.

For new media run `Build-Image.cmd` and confirm **HF19**. The bundled application payload and both shared-core archives are rebuilt from the same source. An existing VM uses the repair above; extracting this ZIP alone does not update a running service.

---

## Historical HF18 notes

# AIM OS 0.8.1 / HF18 — Application Isolation, ISO Clarity and Post-Install Progress

This is the HF18 corrected **release-candidate source and Windows/Linux ISO builder**, not a pre-built bootable ISO and not proof of successful installation on physical hardware. Read [HF18 audit and deployment guide](docs/HF18-ISO-APP-PROGRESS-AUDIT.md). The previous HF16/HF17 documents remain as historical background.

Use `Build-Image.cmd` on a supported Windows build host or the documented Linux ISO builder with an authentic Debian installation ISO and offline dependencies. **The builder's source/base ISO requirements still apply.** Rebuilding the ISO is necessary to adopt the updated Debian Installer stage messages and first-boot progress tools; an already installed VM does not acquire these merely by extracting the ZIP.

## Bootstrap HTTP-health diagnostic patch (November 13, 2026)

The bundle includes a focused first-boot diagnostic improvement for the `installing-aim-os-offline-wheelhouse` / `TCP 7800 LISTENING` / `/control unavailable` condition. See [Bootstrap HTTP health runbook](docs/BOOTSTRAP-HTTP-HEALTH-HOTFIX.md). This is an observability and installer-failure-reporting patch; it is **not proof that an affected deployed VM is fixed** without its logs and HTTP response. `aim-os-bootstrap-status --diagnose` is read-only; rebuild the ISO for future installs. The existing application packaging version remains v65/HF16.

---

# AIM OS 0.8.1 v65 / HF16 — application installation fixes

Read [the installation sanity report](docs/APP-INSTALLATION-SANITY-V65.md) for defects, fixes, verification and target acceptance limits. Extract the complete bundle into a **new folder**. Existing installations: preserve a recoverable backup, then run `sudo bash installers/linux/Repair-AIMOS-0.8-Linux.sh`. New images: run `Build-Image.cmd` and confirm HF16/v65.

This revision adds staged Open WebUI updates, guarded Docker container replacement, verified managed agent launchers, corrected app-method controls, and LibreChat configuration/lifecycle fixes. Databases and credentials require independent backups; program rollback does not reverse database migrations. Live upstream installations and containers remain unqualified here.

---

## Previous revision

# AIM OS 0.8.1 v64 / HF15 — audited source candidate

Read [the audit, fixes, evidence and target acceptance plan](docs/AUDIT-V64.md) first. Fresh results are in `audit/qualification.json`; historical release notes below are not new qualification.

- Existing Linux installation: extract the full bundle and run `sudo bash installers/linux/Repair-AIMOS-0.8-Linux.sh` after preserving a recoverable backup.
- New image: run `Build-Image.cmd` on the supported Windows/WSL host. The matching v64 application payload is bundled. ISO installation erases the selected disk.
- Linux installer help: `bash Install-Linux.sh --help`. Explicit bash works after Windows extraction removes execute permissions.
- Source regressions: install `tests/requirements-audit-v64.txt` in a disposable virtualenv, then run `python tests/run-regressions.py`.
- Release rebuild: `python3 tools/rebuild-release.py` in the complete master source bundle. This regenerates seals and inventories; it does not install software or replace test execution.

Temporary bootstrap keys are restricted server-side to setup. Daily maintenance checks for package updates; installation stays an explicit administrator action. LibreChat remains an on-demand Docker application and requires target container/model acceptance.

No ISO boot, real hardware inference, native Windows execution, live container deployment, or production HA certification is claimed for this revision.

---

## Historical release notes

# HF14 / packaging v63 — Control Center and runtime publication

Restart/shutdown controls, persistent Settings forms, on-demand LibreChat, and fresh llama.cpp publication permissions are repaired. Read docs/HF14-CONTROL-APPS-AND-PERMISSIONS.md for upgrade instructions and qualification limits. Older notes below are historical.

# HF13 / packaging v62 — exclusive on-demand runtimes

Ollama, llama.cpp and Docker are optional and mutually exclusive on each Orchestrator. Install explicitly; uninstall before switching. Models and app data survive removal. Repair fixes public llama.cpp code access after broker-created private builds. Ollama installs CLI tools without local serving on Orchestrators; Collaborators execute inference. Role protocol remains v59. Older notes below are historical.

# HF12 / packaging v61 — installer permissions, web readiness and delays

Fix the late-stage malformed http URL and scope the admin-key umask so public role metadata remains readable by the web service. Repair-AIMOS entry points have synchronized seals. The targeted Repair-HF12-Web.sh can fix the affected existing installation without reinstalling. Optional baseline work is deferred after critical runtime when network is already available; readiness probes have finite timeouts. Role protocol remains v59. Older notes below are historical.

# HF11 / packaging v60 — headless Debian NVIDIA enablement

Debian hardware enablement selects the NVIDIA kernel module and explicit CUDA/Vulkan/userspace components instead of the Xorg driver metapackage. The universal Orchestrator/Collaborator role protocol remains v59. Earlier release notes below are historical.

# HF7 / application v59 — explicit universal role profiles

One ISO: select **Orchestrator** (Web UI, data, models, apps and agents; no inference) or **Collaborator** (CLI-only compute) per installation. Read `HF7-AUDIT-AND-REMEDIATION.md` (under docs in the application payload) for setup, enrollment, conversion and qualification limits. This is a source-qualified release candidate; no target Debian ISO or BIOS/UEFI boot was produced here. Older guides below describe historical behavior, including superseded Solo auto-bootstrap.

# HF6 / application v58 — root agents, shared Skills and MCP

Read `HF6-AUDIT-AND-REMEDIATION.md` (under docs in the application payload) for changes and limits. Source-qualified release candidate: no Debian-target ISO or BIOS/UEFI boot was produced here. Native pinned llama.cpp compilation and CPU HTTP inference passed. Existing guides below describe earlier milestones.

# HF5 / application v57 — root agents, shared Skills and MCP

Read `HF5-AUDIT-AND-REMEDIATION.md` (under docs in the application payload) for changes and limits. Source-qualified release candidate: no Debian-target ISO or BIOS/UEFI boot was produced here. Native pinned llama.cpp compilation and CPU HTTP inference passed. Existing guides below describe earlier milestones.

# AIM OS 0.8.1 — v56 RC1

Source-qualified release candidate: adaptive collaborator scheduling, durable request ownership, live cluster streaming, shared MCP/Skills, and optional coordinator KV snapshots.

Read [the release analysis and production qualification plan](docs/RELEASE-V56-RC1.txt) before deployment. Historical documents describe older revisions; this revision has not been qualified on a real Debian ISO or mixed-device cluster.

- Existing Linux install: `sudo ./Install-Linux.sh`.
- Debian image creation: use the separate r49 master builder and a Debian 12/13 amd64 minimal ISO.
- First boot: replace the temporary administrator key, pair/approve collaborators, check Hardware readiness, then add models/apps.
- Web console: **MCP & Skills** and **Prompt Cache** provide the new controls. Cache defaults off; native OpenClaw/Hermes configuration is supported, other harnesses use exports.
- Cluster compute runs on collaborators. Solo compute runs on the same unit.

Regression reproduction (Python 3.12 used for this release):

```bash
python3 -m venv /tmp/aim-rc-tests
/tmp/aim-rc-tests/bin/pip install -r tests/requirements-tested.txt
/tmp/aim-rc-tests/bin/python tests/run-regressions.py
npm install --prefix /tmp/aim-ui-tests jsdom@26.1.0
NODE_PATH=/tmp/aim-ui-tests/node_modules node tests/test_ui_v56.cjs core/aim-os-v05/py/control_plane_v05.py
```

The tests use temporary services/state and a simulated model backend; do not treat them as hardware performance or image boot certification. Qualification evidence is in `qualification/`.

## HF27: web research and Playwright for AIM OS and LLMs

New opt-in web research capabilities are integrated in this cumulative source release. For implementation details, dedicated Open WebUI MCP integration, installation steps, mandatory public-network controls, and source qualification gaps, see **`docs/HF27-WEB-RESEARCH.md`** and **`FULL-SOURCE-HF27.md`**. The user-facing web-only MCP service intentionally excludes all host execution and file-write tools. HF27 requires an explicit provision/enable action and is **not enabled by default**.


## HF28 Scoped Capabilities (opt-in)

See `FULL-SOURCE-HF28.md` and `docs/HF28-SCOPED-CAPABILITIES.md`. This update stages an independent, disabled-by-default MCP service for private document search, read-only SQL, image forwarding, isolated code execution, OAuth connector authorization and human-approved actions. It does not grant host administration or implicitly reuse the public HF27 web MCP identity.
