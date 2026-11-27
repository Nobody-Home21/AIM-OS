# AIM OS HF14 / application packaging v63

This update addresses the missing system power controls, Settings refresh malfunction, missing LibreChat app, and llama.cpp executable permission failure. Product version remains 0.8.1 and the universal Orchestrator/Collaborator role protocol remains v59.

## Apply to an existing AIM OS installation

Download and extract `AIM-OS-0.8.1-v63-HF14-Control-and-Apps.zip` on the AIM OS node. Open a terminal in its extracted application folder and run:

```bash
sudo bash installers/linux/Repair-AIMOS-0.8-Linux.sh
```

As root, omit `sudo`. The repair requires the existing AIM Mesh 0.15.2 installation, updates the sealed application and restarts its relevant services. Existing models, app volumes and credentials are preserved. It does not select or install an optional LLM/Docker runtime. Reload Control Center after repair; if necessary use a hard browser refresh. A completed llama.cpp build can become visible after repair without recompiling. If it still needs a rebuild, use Runtimes -> llama.cpp -> Update / Repair.

## What changed

- Settings -> Control Actions now includes **Restart System** and **Shut Down System** for this Orchestrator. Each prompts for confirmation and requires authenticated administrator access. The root helper schedules the operation eight seconds after acceptance. Active installation/maintenance jobs, worker ownership, agent runs and first-boot installation are checked before scheduling. These controls do not issue power requests to Collaborators.
- Settings retains its form controls across background refreshes. API-key drafts, text selection/focus, and unsaved inference-placement selections survive refresh. Metadata, SSH status and job history still update. Concurrent Settings refreshes coalesce; periodic refresh starts after interactive login as well as a restored session. Draft API keys remain only in browser memory.
- **LibreChat** is available in Apps, with Install, Launch when ready, Start/Restart and Remove. It deploys the official full LibreChat UI/API image and MongoDB through Docker Compose, without bundling a local inference engine. The database has no host-published port. The UI uses port **3080**, the AIM OpenAI-compatible broker, and live model discovery. Initial access requires creating a LibreChat account; AIM administrator credentials are not LibreChat credentials. API keys and generated application secrets are saved in a root-only environment file. Managed key rotation updates the consumer, including rollback handling. Remove preserves named data volumes and credentials; reinstall reuses them. Search/RAG services are not included in this basic chat stack.
- LibreChat requires **Docker explicitly installed from Runtimes first**. Ollama, llama.cpp and Docker remain mutually exclusive on the Orchestrator. Uninstall the current runtime before selecting Docker. To use LibreChat in the cluster, keep inference on enrolled Collaborators and route it through the Orchestrator broker. Removing a runtime preserves model/app data; it does not make incompatible runtime programs coexist.
- llama.cpp now checks root publication access before package work or compilation. Fresh builds publish public executable/library directory permissions **before** exposing executable links. Symlink replacement is atomic and does not follow an inaccessible old target. Failed activation retains transactional rollback. Runtime inventory catches access errors, keeps damaged installations removable, and displays diagnostics instead of returning an Internal Server Error. Permission repair is limited to runtime code and marker files, not model, credential or agent state trees.

## Why the reported compile failed

The supplied log reaches the final link steps; the exception occurs afterward at `/usr/local/bin/llama`. The source contained unsafe file probes which followed inaccessible symlink destinations and raised `PermissionError`. The previous permission fix did not cover the actual fresh-build activation path: the privileged broker's private umask could leave code/build directories inaccessible to the web service. HF14 covers that production path and replaces links without checking their old targets. The log alone cannot exclude additional target mount/ACL problems; the new preflight reports these before a lengthy compile.

## Build a new universal ISO

Extract the **entire** HF14 master builder into a new folder and run `Build-Image.cmd`. Confirm HF14 in the wizard and v63 in its default output filename. The builder contains the matching v63 application payload, synchronized Linux/Windows shared-core seals and embedded Linux builder. The ISO role selection remains Orchestrator or Collaborator. Existing headless GPU, storage, console URL and installer readiness fixes remain included.

## Fresh qualification

- **280 application Python tests passed**, including 15 new HF14 regression cases. Fresh production build activation/rollback is tested with compiler output fixtures; no privileged host package installation occurs in these tests.
- **Four DOM suites passed**, exercising Settings draft/focus/selection preservation, coalesced refresh, power confirmations/dispatch/pending state, LibreChat listing, Docker dispatch, and existing role/runtime/agent controls.
- **14 Linux builder suites passed**. Sealed payload preflight passes. Both shared-core archives have the same **45** source members, including the new power and LibreChat modules.
- The real patched coordinator process returned HTTP 200 for `/control`, `/health`, runtime inventory and interface inventory including LibreChat. Its served JavaScript passed syntax checking. An unauthenticated power request was rejected with HTTP 403; no authenticated power operation was executed.
- A real filesystem/symlink reproduction raised PermissionError before publication and became readable/executable after repair. Full fresh-build ordering, package-preflight failure and rollback are separately fixture-tested.
- Source syntax, portable Windows builder contracts, embedded archive parity, ZIP CRCs and complete checksum inventories are verified in the packaged qualification records.

**Not executed for HF14:** full Debian ISO composition/boot, target systemd/LAN qualification, physical GPU inference, live LibreChat/MongoDB container pulls or deployment, native llama.cpp compilation, and fresh PowerShell runtime execution. Existing HF13 native/PowerShell records are historical, not new HF14 results. This is a source-qualified release candidate; target integration remains necessary. The test suite emits 15 existing FastAPI lifecycle deprecation warnings; tests have no failures.

Official LibreChat references used for the deployment layout and configuration:
https://www.librechat.ai/docs/local/docker
https://github.com/danny-avila/LibreChat/blob/main/docker-compose.override.yml.example
https://github.com/danny-avila/LibreChat/blob/main/librechat.example.yaml
