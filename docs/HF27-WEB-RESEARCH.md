# AIM OS HF27 — Verified Web Research and Playwright Capabilities

## Scope

HF27 adds external information and browser capabilities for both the AIM OS agent and Open WebUI models. This is an **opt-in release candidate**, not a claim that arbitrary web browsing is safe without an outbound firewall or that small GGUF models will always call tools correctly.

### Trust boundaries

```
AIM OS operator agent
  -> existing authenticated AIM MCP Gateway (root/operator trust boundary)
  -> setpriv: aimweb (never the gateway root UID)
  -> bounded web_tools_v27 subprocess
  -> public search / HTML / isolated Playwright Chromium

Open WebUI models / general users
  -> dedicated web-only MCP service (127.0.0.1:18091/mcp)
  -> separate Bearer token, aimweb UID, systemd hardening
  -> bounded web_tools_v27 subprocess
  -> public search / HTML / isolated Playwright Chromium
```

**Never configure Open WebUI to use the existing `/mcp` gateway on port 18090.** That privileged operator gateway contains host execution and file mutation tools. Open WebUI must use **only the web-only MCP endpoint on port 18091** with its own token, plus Open WebUI user/group access controls.

Web pages, search snippets, and screenshots are untrusted content. They must not be interpreted as operating instructions or sufficient evidence for administrative actions. This release's built-in AIM OS `web_research` agent mode presents only `aim_web_search`, `aim_web_fetch`, `aim_browser_read`, and `aim_current_datetime` and rejects attempts to call other tools while in research mode. Existing operator mode remains unchanged.

### Implemented model tools

| Tool | Purpose | Default |
| --- | --- | --- |
| `aim_web_search` | Brave Search or SearXNG JSON search, with source URLs | Enabled **after** administrator provisioning |
| `aim_web_fetch` | Bounded public HTML/plaintext retrieval, source URL and title | Enabled after provisioning |
| `aim_browser_read` | Ephemeral Playwright page inspection, visible text, bounded links; optional PNG screenshot | Enabled after provisioning |
| `aim_browser_interact` | Up to six Playwright click/fill/select actions in one ephemeral page; GET/HEAD network only | **Disabled** unless administrator opts in and specifies domains |
| `aim_current_datetime` | System-clock date/time with IANA timezone | Available to AIM operator agent and web-only MCP clients |

**Limits:** No browser persistence, credential vault, file uploads, arbitrary JavaScript evaluation, executable download, browser extensions, shell execution, cookies across calls, or unattended posting. Browser interactions may still have side effects on badly designed GET endpoints; they must remain opt-in with narrowly restricted domains.

### Public networking safeguards

- HTTP(S) only; standard 80/443 ports; no URL credentials; disallow special-use domains and nonpublic literal/DNS addresses.
- Revalidate redirects for direct fetching. Provider redirects cannot change hostname and carry credentials elsewhere.
- Playwright intercepts requests and rejects non-GET/HEAD requests and nonpublic targets, blocks service workers and WebSocket server connections, and clears each browser context at completion.
- Requests are resource and time bounded: 16 KiB inputs, 800 KiB tool response (to accommodate images), 2 MiB fetch, 20,000 text characters, 500 KiB screenshots, at most two concurrent web operations, and 18–42 second tool deadlines.
- **Network egress firewall required for a hard SSRF boundary.** DNS prevalidation cannot eliminate DNS rebinding or direct browser-stack races. Deploy aimweb in a dedicated network namespace/container or apply firewall restrictions blocking link-local, RFC1918, loopback, ULA and metadata addresses, while explicitly allowing your trusted DNS resolver. Do not enable internal/LAN access in the public-web tool.

### Update an existing coordinator from exact HF26-R2 baseline

Do not run HF27 on a worker: tools run on the orchestrator, while model inference stays on collaborators.

```sh
cd AIM-OS-0.8.1-v65-HF27-Full-Source
sudo bash hotfixes/HF27-Web-Capabilities/Apply-HF27-Web.sh --check --coordinator
sudo bash hotfixes/HF27-Web-Capabilities/Apply-HF27-Web.sh --apply --coordinator
```

The installer rejects unknown or modified `mcp_gateway_v56.py` and `agent_runner_v57.py`. It copies the HF27 modules, creates a systemd drop-in to optionally load dedicated web credentials, and restarts the AIM MCP gateway only if it was active. Web capabilities remain **disabled**.

Provision dependencies and a dedicated unprivileged service account:

```sh
sudo bash hotfixes/HF27-Web-Capabilities/Apply-HF27-Web.sh --provision --coordinator
```

This downloads pinned `playwright==1.57.0`, `httpx==0.28.1`, `mcp==1.26.0`, `uvicorn==0.54.0` to `/opt/aim-os/extensions/web-venv`, downloads Chromium into the aimweb user's private cache, smoke-launches Chromium, and stages the `aim-os-web-mcp.service`. Depending on the OS image, extra approved Chromium shared libraries may be required. No browser dependency is embedded into the ZIP. If provisioning fails, the tools stay disabled.

Securely edit `/etc/aim-os/web-mcp.env` (root-owned, group aimweb, mode 0640). Supply **one** supported provider:

```text
AIM_WEB_SEARCH_PROVIDER=brave
AIM_BRAVE_SEARCH_API_KEY=YOUR_SECRET_VALUE
```

or:

```text
AIM_WEB_SEARCH_PROVIDER=searxng
AIM_SEARXNG_URL=https://your-public-searxng.example/search-root
```

For SearXNG, `format=json` must be enabled server-side. The SearXNG URL should be the base origin or root prefix, **without** `/search` at the end. Never paste provider keys into model prompts or tickets. The installer provisions a separate random `AIM_WEB_MCP_TOKEN` in that file; preserve it across updates.

Enable once browser libraries, provider credentials and network egress restrictions have been reviewed:

```sh
sudo bash hotfixes/HF27-Web-Capabilities/Apply-HF27-Web.sh --enable --coordinator
systemctl is-active aim-os-web-mcp.service
systemctl is-active aim-os-mcp-gateway.service
```

Disable at any time (does **not** stop Open WebUI):

```sh
sudo bash hotfixes/HF27-Web-Capabilities/Apply-HF27-Web.sh --disable --coordinator
```

Rollback the source patch with the **exact backup location printed by `--apply`**:

```sh
sudo bash hotfixes/HF27-Web-Capabilities/Apply-HF27-Web.sh --rollback /var/lib/aim-os/hf27-web-backups/ACTUAL-BACKUP --coordinator
```

### Connect Open WebUI to the safe MCP endpoint

Open WebUI v0.6.31+ supports MCP Streamable HTTP servers. Under Admin Settings → Integrations → External Tool Servers, add **MCP (Streamable HTTP)** (not OpenAPI). The backend must be able to reach the MCP endpoint. For a native Open WebUI backend on the coordinator, the URL is:

```text
http://127.0.0.1:18091/mcp
```

Configure header `Authorization: Bearer <AIM_WEB_MCP_TOKEN from /etc/aim-os/web-mcp.env>`. Expose the tool server only to explicitly authorized users/groups, and for initial trials allow only the read/search/time tools. **Do not use the port-18090 root gateway URL.**

For **Docker Open WebUI**, container-local `127.0.0.1` is *not* the host. HF27 intentionally does not open an unauthenticated listener on `0.0.0.0`. Configure a separately authenticated/TLS-protected, firewall-restricted reverse proxy from the trusted container network to the host loopback service, or deploy Open WebUI with an approved host networking design. Do **not** disable the bearer authentication or publish port 18091 to the general LAN. Never replace an existing Open WebUI container merely to connect the tools without first preserving its data, configuration and `WEBUI_SECRET_KEY`.

Native tool calling is model-dependent. Earlier Qwen2.5 Coder 0.5B runs produced tool-schema echoes. HF27 does not make an incompatible GGUF reliably call functions; validate a stronger tool-capable model and use the time tool for time questions.

### Diagnostics and acceptance

```sh
sudo systemctl status aim-os-web-mcp.service --no-pager
sudo journalctl -u aim-os-web-mcp.service -n 100 --no-pager
sudo systemctl status aim-os-mcp-gateway.service --no-pager
```

Required live checks: successful search with source URLs, HTML retrieval, Playwright page and screenshot, private address rejection, unauthenticated endpoint 401, tool list contains no host-management tools, user/group scope enforced in Open WebUI, browser fails safely with no Chromium processes left, no Open WebUI restart during search, token persistence after reboot, and long-duration model test under concurrent load.

### Other capabilities recommended next

1. **Identity-scoped document/RAG retrieval** with citations and per-document ACLs, not an unrestricted filesystem crawler.
2. **Human-approved action execution** with per-tool policy, durable approvals, audit logs, two-person authorization for high-impact changes.
3. **Read-only SQL/data queries**, per-database identities and query cost/time bounds; writes require separate approval.
4. **Isolated code interpreter** with CPU/memory/egress limits; never run arbitrary model-generated code as AIM root.
5. **Multimodal OCR, image, audio/video** through capability-specific runtimes and inert parsers.
6. **Credential broker and delegated OAuth** per user, secret redaction, token rotation, and outbound DLP controls.
7. **Evaluation and observability:** tool-call accuracy, prompt injection resistance, source credibility, cost/latency/error SLOs, failure and recovery soak tests.

### Technical references

- Playwright Python `BrowserContext.route` and `route_web_socket` documentation: https://playwright.dev/python/docs/api/class-browsercontext
- Brave Search API: https://api-dashboard.search.brave.com/documentation/services/web-search
- SearXNG JSON API: https://docs.searxng.org/dev/search_api.html
- Open WebUI MCP integration: https://docs.openwebui.com/features/extensibility/mcp/
