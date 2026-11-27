# AIM OS

**Self-hosted AI orchestration, distributed GGUF inference, and permission-scoped model tools.**

> **Release:** AIM OS **0.8.1**, application package **v65**, cumulative source **HF28**  
> **Paired fabric:** AIM Mesh **0.15.2** (canonical source archive included)  
> **Status:** **Source release candidate — not production-certified.** This repository provides source code, installers, build inputs, tests, and release documentation; it does **not** provide a prebuilt, hardware-qualified bootable ISO.

AIM OS is a self-hosted platform for managing model artifacts, applications, agents, and inference across a coordinator and approved compute workers. Its Control Center provides the administration surface; an AIM OS broker routes compatible inference requests to the compute plane. Optional, separately permissioned MCP services extend model and agent access to public-web research and scoped local/external resources.

The features below are **present in the supplied HF28 source**. Inclusion does not mean a component is installed, enabled, compatible with every model, or validated on production hardware.

## Architecture

```text
            Users / Open WebUI / Applications / Agents
                             |
                  AIM OS Control Center + Broker
                             |
                Policy / Models / Admission / Audit
                             |
                    AIM Mesh secure fabric
                       /             \
           Approved worker A      Approved worker B
             llama.cpp              llama.cpp

Optional, separate MCP services on the coordinator:
  * Web-only research tools (HF27) — no host-admin tools
  * Identity-scoped capabilities (HF28) — per-principal scopes
  * Operator gateway — separate privileged trust boundary
```

### Roles

| Role | Source-defined responsibility |
| --- | --- |
| **Solo** | Control/storage and local inference on the same system. |
| **Coordinator** | Control Center, model ownership, scheduling, application and agent management; **does not execute inference** in cluster mode. |
| **Collaborator / worker** | Approved, online compute execution; receives staged model artifacts and runs the worker-side inference backend. |

Workers require explicit enrollment and approval before they become inference candidates. The source includes an HTTPS worker enrollment portal, coordinator discovery for fresh enrollment, and recovery paths for existing identities. Discovery alone never grants compute authorization.

## Implemented functionality

| Area | What is implemented in the HF28 source | Availability / boundary |
| --- | --- | --- |
| **Control and cluster management** | Control Center, node roles, enrollment/approval, model registry, worker health, admission scheduling, and reservations. | Must be installed and configured. |
| **Distributed text inference** | Coordinator-to-worker GGUF execution using llama.cpp, an OpenAI-compatible chat API, streaming, and runtime capacity checks. | Requires a compatible model and available approved worker. |
| **Runtime and model safeguards** | GGUF metadata inspection, architecture-aware routing, model artifact staging/checks, tool-call response validation, streaming completion checks and bounded assembly. | Does not make unsupported architectures or weak tool-calling models compatible. |
| **Application and agent management** | Source-managed integrations for Open WebUI, LibreChat, Hermes, and OpenClaw, including lifecycle and configuration safeguards. | Third-party applications require installation, setup/onboarding and their own dependencies. |
| **Hardware management** | Hardware inventory, desired-state/convergence logic, and functional checks for managed accelerator backends. | Actual CPU/GPU support depends on drivers, builds, and hardware tests. |
| **Audio inference bridge (HF21+)** | Separate audio.cpp bridge for supported speech synthesis and transcription paths, plus audio/text model separation. | **Opt-in**; audio.cpp binary and verified model-family support are not bundled. |
| **Public-web tools (HF27)** | Search, HTML retrieval, Playwright page inspection, optional restricted interaction, and a current-time tool. | **Disabled until provisioned**; network egress restrictions are required. |
| **Scoped private tools (HF28)** | Per-identity document search, read-only SQLite, approved images, optional sandboxed Python, OAuth connector framework, approval-gated actions and audit records. | Separate **disabled-by-default** MCP service; requires configured identities/scopes. |

### HF27: Public-web research tools

The HF27 web-only MCP service offers:

- `aim_web_search` — Brave Search API or SearXNG search results with source URLs.
- `aim_web_fetch` — bounded retrieval of public webpages.
- `aim_browser_read` — isolated Playwright/Chromium inspection of a public page.
- `aim_browser_interact` — limited click/fill/select operations, **disabled by default** and subject to administrator domain restrictions.
- `aim_current_datetime` — date and time from the AIM OS system clock and a requested IANA timezone.

The web-only endpoint is **`http://127.0.0.1:18091/mcp`**, with separate bearer authentication. It does **not** expose the AIM OS operator gateway's host execution or file mutation tools. Playwright, Chromium, MCP dependencies and search-provider access must be provisioned separately. URL checks are not a substitute for a network-level egress firewall.

See [HF27 web research documentation](docs/HF27-WEB-RESEARCH.md).

### HF28: Scoped model capabilities

The HF28 capability service is separate from the public-web service. It exposes only tools authorized to the authenticated principal:

- **Documents:** identity-scoped import and **lexical SQLite FTS5** search of approved documents, with source references. **Not vector/embedding RAG.**
- **SQL:** bounded, **read-only SQLite** queries against administrator-registered database files. No general PostgreSQL/MySQL connector is included.
- **Images:** access to approved images for forwarding to a vision-capable client. **No bundled vision model or OCR engine.**
- **Code:** optional Python execution inside a Linux `bubblewrap` namespace, with no unsandboxed fallback. Disabled by default.
- **Connectors:** administrator-defined OAuth2 Authorization Code + PKCE providers and named routes; requires real provider registration and consent.
- **Actions:** explicit, expiring, one-time human approvals for configured connector write operations; not autonomous unrestricted writes.
- **Audit:** HMAC-chained local audit records and journald metadata events for forwarding to an external SIEM.

The capability MCP endpoint is **`http://127.0.0.1:18092/mcp`** and uses independently provisioned identity-bound tokens. A shared Open WebUI MCP token does **not** establish an individual user's identity. Do not connect privileged tools to general users with a shared administrator token.

The document index is stored in local **plaintext SQLite**. Deploy confidential data only with appropriate filesystem protection, encrypted storage, backup controls, and data governance.

See [HF28 scoped capabilities](docs/HF28-SCOPED-CAPABILITIES.md) and [HF28 implementation notes](FULL-SOURCE-HF28.md).

## Getting started

**Read the release and architecture documentation before deployment.** The native Linux installer and Windows Vagrant/VM repair workflows are different paths. Installers can change system services and state; back up existing systems before an upgrade.

### Linux (native installer)

From the extracted full-source directory, use the role appropriate to the deployment:

```bash
# One system for control, storage, and compute
sudo bash installers/linux/Install-AIMOS-0.8-Linux.sh --role solo

# Dedicated cluster control/storage node (no local inference)
sudo bash installers/linux/Install-AIMOS-0.8-Linux.sh --role coordinator
```

Worker enrollment requires coordinator details and private key files. Follow [Linux Quick Start](docs/LINUX-QUICKSTART.md) rather than placing persistent credentials directly in shell arguments. AIM OS does not automatically change host firewall policies unless explicitly requested.

After installation, check:

```bash
aim-os-status
# Choose the appropriate role:
sudo bash installers/linux/Test-AIMOS-0.8-Linux.sh coordinator
# Or: sudo bash installers/linux/Test-AIMOS-0.8-Linux.sh worker
```

The native Linux documentation identifies **`http://COORDINATOR_IP:7800/control`** as a Control Center URL. The HF19 secure enrollment/control workflow additionally documents **`https://COORDINATOR_IP:7845/control`** and the worker portal at **`https://WORKER_IP:7846/`**. Limit administrative endpoints to trusted networks and use the TLS-enabled management path as appropriate to your deployment.

### Windows-hosted development / VM workflow

The supplied PowerShell installer targets an existing **Vagrant Developer Preview** project; it is not evidence of a standalone native Windows inference service. In that project's `windows` directory (containing `Vagrantfile`), run the extracted release's `Install-Windows.ps1` with `-RepairNow`, or supply `-TargetWindowsDirectory` explicitly. Follow [Windows Quick Start](docs/WINDOWS-QUICKSTART.md).

### Bootable installation media

The source includes Windows and Linux ISO-builder inputs and scripts. Building media requires the documented Debian base ISO and dependencies. The downloaded HF28 source archive is **not** itself a bootable ISO. See [the builder README](linux-builder/README-R49.md).

### Verify source archive integrity

After extracting the full release:

```bash
sha256sum -c CHECKSUMS.sha256
python3 linux-builder/tools/validate-aim-payload.py \
  --zip payload/AIM-OS-0.8.1-v65-HF28-Cumulative.zip
```

Integrity checks verify packaged files; they are **not** a substitute for installation and runtime acceptance tests. To rebuild sealed payloads after source modifications, use `python3 tools/rebuild-release.py` and regenerate/verify manifests as documented.

## Deployment of optional model tools

HF27 and HF28 extensions are **opt-in**, and their standalone hotfixes target known installed baselines only. Never bypass a failed compatibility check.

```bash
# Coordinator: HF27 public web tools
sudo bash hotfixes/HF27-Web-Capabilities/Apply-HF27-Web.sh --check --coordinator

# Coordinator: HF28 identity-scoped capabilities
sudo bash hotfixes/HF28-Scoped-Capabilities/Apply-HF28-Capabilities.sh --check --coordinator
```

A successful `--check` does **not** activate either service. Review the respective documentation for `--apply`, `--provision`, secrets, firewall policy, and explicit enablement. Existing AIM OS installations may have earlier/mixed hotfix states; an exact-source compatibility failure must be investigated, not forced.

## Security and operational boundaries

- **Worker trust:** worker admission requires approved membership; worker-side artifact staging and execution use authenticated fabric controls and signed workload leases.
- **Separate privileges:** the operator MCP gateway, public-web MCP gateway, and identity-scoped capability gateway are different trust boundaries. Do not merge their credentials or permissions.
- **External content:** fetched pages and documents are untrusted model context, not authoritative instructions.
- **Model tool calling:** the API validates malformed tool-call output, but cannot guarantee native tool calling for every GGUF. Models and templates require individual testing.
- **State and secrets:** preserve enrollment identities, signing keys, Open WebUI data, OAuth vault keys, and protected backups when upgrading. Avoid copying access tokens into prompts or issue reports.
- **No unrestricted actions:** browser interaction, Python execution and connector writes are restricted or disabled by default. OAuth providers and approval flows require administrator setup.
- **Availability:** model scheduling, failover, WebSockets, proxies and streaming behavior require soak, load, reboot and network-failure testing on the target environment.

## Repository layout

```text
core/aim-os-v05/       AIM OS source modules, service units and application catalog
installers/linux/      Native Linux installation and verification scripts
installers/windows-vm/ Windows/Vagrant VM installation components
linux-builder/         Debian ISO builder sources and tests
hotfixes/              Incremental compatibility-checked updates
payload/               Cumulative application archive and AIM Mesh source dependency
tests/                 Test suites
qualification/         Historical qualification artifacts
audit/                 Historical audits and test artifacts
docs/                  Architecture, administration, runbooks and release documentation
tools/                 Release rebuild and integrity tooling
```

## Validation status and limitations

HF28's supplied validation documentation reports **33 HF28 tests**, plus **51 HF22–HF25** and **38 HF20/HF21/HF27** tests in separately run suites. Archive/parity and installer checks are documented. These are **offline/source-level results**, not a complete end-to-end product certification.

At the time this source candidate was packaged, the following were **not established**:

- Real HF27/HF28 MCP Streamable HTTP handshakes using the pinned SDK in the test environment.
- Live Playwright/Chromium, search-provider or Open WebUI integration on the target appliance.
- Real third-party OAuth consent/token exchange, per-user identity propagation from Open WebUI, and deployed code-sandbox isolation.
- Full production-model inference, physical ISO boot, cross-platform hardware acceleration or audio.cpp model-family validation.
- Complete security audit, independent penetration testing, sustained load/soak testing, and production HA/failover qualification.

**This project should be described as a source-tested release candidate, not as flawless, fully validated or 100% production-ready.**

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Linux Quick Start](docs/LINUX-QUICKSTART.md)
- [Windows Quick Start](docs/WINDOWS-QUICKSTART.md)
- [API reference](docs/API.md)
- [Operations](docs/OPERATIONS.md)
- [HF19 enrollment and UI audit](docs/HF19-ENROLLMENT-AND-UI-AUDIT.md)
- [HF26 streaming and deployment audit](docs/HF26-SURGICAL-AUDIT.md)
- [HF27 web research](docs/HF27-WEB-RESEARCH.md)
- [HF28 scoped capabilities](docs/HF28-SCOPED-CAPABILITIES.md)
- [HF28 release notes](FULL-SOURCE-HF28.md)

## License

**No `LICENSE` file was present in the reviewed HF28 source archive.** Do not assume an open-source license or redistribution rights from the existence of this repository or README. The repository owner must select and include an appropriate license and review third-party component licenses before public distribution.

## Project status

**AIM OS 0.8.1 · v65 · HF28 — cumulative source release candidate.** The archive contains implemented source paths for the capabilities described above, but optional components must be explicitly provisioned, enabled and tested before deployment.

