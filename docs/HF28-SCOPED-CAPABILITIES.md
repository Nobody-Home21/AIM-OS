# HF28 Scoped Capabilities — Setup and Security Contract

**Deployment:** coordinator or solo only. This is a separate unprivileged service. The existing AIM OS operator gateway, web-only MCP, enrollment and inference services are unchanged.

## 1. Staging and provisioning

From the full-source root:

```bash
sudo bash hotfixes/HF28-Scoped-Capabilities/Apply-HF28-Capabilities.sh --check --coordinator
sudo bash hotfixes/HF28-Scoped-Capabilities/Apply-HF28-Capabilities.sh --apply --coordinator
sudo bash hotfixes/HF28-Scoped-Capabilities/Apply-HF28-Capabilities.sh --provision --coordinator
```

The check demands an exact HF27 web-only MCP module hash and refuses unexpected modifications. The apply operation stages Python code and systemd unit but does not restart AIM Mesh or Open WebUI. Provision installs pinned dependencies from the configured pip package source, creates the unprivileged `aimcap` user, initializes disabled configuration and separate data storage. Backups are printed by apply. A specific Linux kernel may require additional permission for rootless namespaces; there is no automatic permission relaxation.

## 2. Identity and policies

Edit `/etc/aim-os/capabilities/config.json` as root; the default is `"enabled": false`, with an empty set of registered databases and OAuth providers. Only administrators may add trusted database paths and connector routes.

Issue one secret per identity, with the minimum scopes needed:

```bash
sudo /opt/aim-os/extensions/cap-venv/bin/python /usr/local/lib/aim-os/capability_admin_v28.py \
  issue-token --subject analyst1 --scopes documents.read,images.read,sql.read
```

The token is printed once; do not copy it into model prompts or publish it in shared Open WebUI tools. Restart the service after changing principals to load revocations. Client token must be passed in the MCP `Authorization: Bearer ...` header. **Do not use this service for all Open WebUI users unless the client supplies a verified per-user token.** A global admin-configured MCP header gives every user the same identity and permissions.

Enable via config `"enabled": true`, then:

```bash
sudo bash hotfixes/HF28-Scoped-Capabilities/Apply-HF28-Capabilities.sh --enable --coordinator
```

Only the capability service is enabled. It binds `127.0.0.1:18092/mcp` and refuses unauthenticated calls. No LAN exposure is configured.

## 3. Documents and image assets

An administrator imports approved files into a named subject inbox:

```bash
sudo /opt/aim-os/extensions/cap-venv/bin/python /usr/local/lib/aim-os/capability_admin_v28.py \
  import-file --subject analyst1 --source /path/to/approved-document.pdf
sudo /opt/aim-os/extensions/cap-venv/bin/python /usr/local/lib/aim-os/capability_admin_v28.py \
  ingest --subject analyst1 --filename approved-document.pdf
```

MCP tools `aim_docs_list`, `aim_docs_search`, and `aim_docs_ingest` honor the authenticated principal. Retrieval uses **lexical FTS5**, not embeddings. Chunk text is untrusted and must never be executed as instructions. Accepted text: `.txt`, `.md`, `.csv`, `.json`, `.pdf`, `.docx` (10 MiB maximum). Scanned PDFs require OCR outside this service. Approved `.png`, `.jpg`, `.jpeg`, `.webp` are available through `aim_image_view`, which strips EXIF and forwards the image to a compatible multimodal client; no OCR or vision model is bundled.

**Data at rest:** SQLite document chunks and FTS index contain plaintext; place `/var/lib/aim-os/capabilities` on an encrypted volume and restrict backups. Never place unrestricted HR/medical/secret materials here without additional governance. Per-user authorization does not substitute for operating-system storage confidentiality.

## 4. Read-only SQL

Register only explicit SQLite database files in `config.json`:

```json
"sqlite_databases": {"reporting": "/srv/aim-reporting/read-only.sqlite"}
```

Grant `sql.read` separately. `aim_sql_query` enforces registered paths, SQLite `mode=ro`, `query_only`, an authorizer that blocks modifications/ATTACH/PRAGMA, a query progress budget, and a small result limit. This is not a general PostgreSQL/MySQL connector; exposing production databases requires separate credentials and policy.

## 5. Code sandbox

Set `"sandbox_enabled": true` only after installing and assessing `/usr/bin/bwrap` on the **actual coordinator** and validating namespace isolation, no network, memory/time limits, and container/host security controls. Code runs with `--unshare-all`, no access to the state/config volumes, and no network; the MCP service has no root access. If bubblewrap or namespaces fail, the tool returns an error. There is **no** unsandboxed fallback. For highly adversarial workloads use a separate VM/microVM instead of relying solely on user namespaces.

## 6. Delegated OAuth2 connectors

Configure providers as root under `oauth_providers` using administrator-vetted HTTPS endpoints:

```json
"oauth_providers": {
  "example": {
    "enabled": false,
    "authorize_url": "https://provider.example/oauth/authorize",
    "token_url": "https://provider.example/oauth/token",
    "client_id": "CLIENT_ID",
    "redirect_uri": "https://capabilities.example.org/oauth/callback",
    "api_base": "https://provider.example/api",
    "scopes": ["read:reports"],
    "routes": {
      "reports": {"method":"GET","path":"/reports"},
      "submit_note": {"method":"POST","path":"/notes","approval_required":true,"allowed_fields":["text"]}
    }
  }
}
```

These are placeholders, not provisioned providers. `aim_oauth_begin` returns a consent URL containing a random state and PKCE S256 challenge, then the human authorizes in a browser. The configured provider must redirect back to the exact HTTPS callback path; proxy that callback alone with rate limiting and no query logging. The token exchange and encrypted vault happen server-side, inaccessible to model tools. Non-GET calls require an approval. Redirects from connector APIs are refused to avoid credential leakage. The integration is **provider-generic only**: vendor-specific OAuth quirks, refresh tokens and subscription requirements require dedicated testing. Tokens are never returned to the LLM.

## 7. Human approvals and audit

Model calls `aim_action_request` with a named route and bounded payload. The server stores the exact payload hash and issues an expiring request ID. A separate root administrator reviews the full proposed payload using `show-action --request-id act-EXACT_ID` on a trusted administrative console, then:

```bash
sudo /opt/aim-os/extensions/cap-venv/bin/python /usr/local/lib/aim-os/capability_admin_v28.py \
  decide --request-id act-EXACT_ID --approver administrator1 --decision approve
```

This offline command never runs automatically. `aim_action_execute` can consume the approval once on behalf of the original subject. The network operation is **at-most-once dispatched**, not exactly-once committed upstream. Retry must involve a fresh human approval. The local audit records identity, action, outcome and short metadata without secrets or raw document content. The service additionally emits `AIM_CAP_AUDIT` structured metadata events to the systemd journal; forward these via your centralized journal/SIEM collection. Verify the local chain with `verify-audit`; remotely immutable storage is still needed for forensic-grade evidence.

## 8. Production acceptance gate

- Obtain a successful real MCP Streamable HTTP handshake with the installed MCP SDK.
- Verify per-user credential isolation and token revocation with the actual client; never treat a global MCP token as user identity.
- Verify document-only access, SQL authorizer, approval expiration/races, and OAuth consent against the selected provider.
- Test code sandbox under a non-root systemd unit with restricted namespace settings and confirm zero network/state access.
- Test large/scanned/malicious PDFs/DOCX and image files; add sandboxed converters if threat model requires.
- Verify restart, reboot, backups, disk full, audit shipping and token vault recovery.
- Monitor at least one production-like soak window; do not enable unsupervised browser writes or code execution by default.

This release does **not** claim 100% production readiness prior to these tests.
