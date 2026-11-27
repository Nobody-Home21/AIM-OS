# HF28 Security and Integration Validation

## Verified offline

- 33 new HF28 tests: identity-token digest mapping, per-user document isolation, traversal/symlink denials, bounded PDF/DOCX and image handling, SQLite read-only authorizer, SQL injection and forbidden function attempts, encrypted OAuth token persistence and single-use PKCE state, connector redirect refusal, two-party action approval and replay denial, disabled-by-default sandbox, concurrency-safe HMAC audit chain, installer compatibility/rollback, and release parity.
- 51 HF22–HF25 tests passed in a separate suite.
- 38 HF20/HF21/HF27 tests passed in a separate suite.
- Additional package parity test covers nested application payload, sealed Linux core, and sealed Windows core after running the source release builder.
- Isolated installer checks: recognizes exact HF27 baseline; applies additively; second check idempotent; rollback restores original modules; unknown installed source and corrupted hotfix files rejected.

## Unqualified / not executed

- Real MCP SDK Streamable HTTP handshake: the pinned MCP SDK was unavailable for download in this test environment.
- Full historical combined pytest run: exceeded runtime limit after staging AIM Mesh modules; do not treat the stalled suite as passing.
- Real OAuth authorization against a third-party provider, TLS proxy callback handling, provider-specific refresh behavior, MFA/SSO identity mapping.
- Code execution under the deployed kernel/bubblewrap and systemd restrictions; structural sandbox command assertions passed, but this is not hardware security certification.
- External data-source operations, SQL performance under pathological real databases, PDF parser adversarial-fuzz coverage, scanned-document OCR.
- True end-user identity propagation from a shared Open WebUI MCP integration. The secure design requires independently provisioned per-user tokens; global shared MCP credentials are never a substitute for user identity.
- Confidential document storage uses local plaintext SQLite FTS; disk encryption and protected backups are required at deployment.
- Long-running workload, concurrent user, rollback after reboot and availability soak tests.

## Security model

The capability endpoint is an opt-in separate `aimcap` service on loopback. It never includes privileged AIM OS host tools, SSH, arbitrary host command execution or writable filesystem paths. Its limited code tool is disabled by default and has no unsandboxed fallback. Provider credentials stay encrypted in the local vault; no generic model-supplied network URLs are accepted in OAuth connector tools. Approved actions are manually reviewed, at-most-once dispatched, logged to SQLite HMAC chain and emitted to systemd journal for SIEM forwarding. Runtime root or local vault-key compromise is outside the protection of a local tamper-evident log; ship audit data to immutable remote storage.

**Qualification:** Source release candidate; live authentication, kernel sandbox, TLS proxy and provider integration checks remain mandatory before enabling private or action-producing capabilities for users.
