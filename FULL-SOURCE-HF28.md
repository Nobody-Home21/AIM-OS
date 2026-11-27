# AIM OS 0.8.1 v65 HF28 — Scoped Model Capabilities

HF28 builds on the exact HF27 full source and retains the original source tree, HF26-R2 fixes, AIM Mesh dependency and Linux/Windows builder inputs. It adds an opt-in identity-bound MCP service and administrator CLI. Source installation stages these files but does not create a user, configure credentials, or enable the service.

## Added functionality

- Per-principal bearer tokens stored **only as SHA-256 digests** in an administrator-owned registry; scopes enforced at tool dispatch.
- Private document ingestion from a controlled per-identity inbox; bounded PDF/DOCX/text extraction; per-owner SQLite FTS5 retrieval with source identifiers. The index is **not encrypted by the application**; use encrypted storage for confidential material.
- Read-only, bounded SQLite query capability with registered database names, authorizer, progress handler, row and output limits.
- Approved image preview to a multimodal MCP client, with EXIF stripped and bounded dimensions/bytes; **not a semantic image-recognition engine**.
- Optional Python execution in Linux bubblewrap namespaces, with no network, read-only runtime mounts, CPU/time/output limits and **no fallback** to unsandboxed execution. Disabled by default; kernel security and bwrap preflight required.
- Administrator-defined OAuth2 Authorization Code + PKCE providers, encrypted per-principal token vault, named read-only routes. Token refresh requires reconnect when expired.
- Named connector write operations with one-time human approval and explicit actor separation. Approval via offline root-only CLI, never inferred from LLM output.
- Metadata-only HMAC-chained local audit log plus journald events suitable for central SIEM forwarding. For higher assurance, forward to remote immutable audit storage; local application key compromise defeats tamper evidence.

## Deployment boundary

HF28 private capabilities are **not** added to the shared `aim-os-web-mcp` endpoint. Each identity must receive a separately provisioned token. A shared/global Open WebUI MCP credential is a **service identity**, not proof of the signed-in end user. Do not expose private tools through an admin-wide shared token or the privileged operator gateway. A user-identity pass-through integration requires explicit platform support and testing.

The optional MCP service binds to loopback `127.0.0.1:18092/mcp`; `/oauth/callback` requires an externally configured HTTPS reverse proxy for browser-based consent. Real MCP handshake, external OAuth services, browser clients, kernel namespace behavior, storage encryption and identity federation require live acceptance testing.

## Status

Source-integrated release candidate. No claim of production certification or complete compatibility with untested external providers.
