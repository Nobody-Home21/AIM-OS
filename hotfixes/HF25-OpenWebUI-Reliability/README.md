# AIM OS 0.8.1 v65 HF25 — Open WebUI reliability correction

**Scope:** AIM OS privileged helper and read-only diagnostics on the **coordinator**. This package does **not** replace upstream Open WebUI, its database, Docker image, WebSocket implementation, or the secure inference fabric. No model data, chat records, enrollment credentials or service identities are modified.

## Confirmed defect in HF24

`sync_model_consumers()` invokes `_normalize_openwebui_to_broker()` on routine model reconciliation and startup. In HF24, the latter restarts native Open WebUI unconditionally when it is active, or re-creates a Docker container twice. Later, the same synchronization command restarts native or Docker Open WebUI again. As a result, ordinary model-reconciliation operations can sever browser WebSocket connections, truncate streaming replies and cause database startup churn. This is **a confirmed source defect**, not proof that it explains every live disconnect.

## HF25 changes

- No Open WebUI restarts for model-list reconciliation; broker-based model enumeration uses caching disabled and short TTL instead.
- Idempotent native convergence: compare managed provider configuration before writing or restarting. Actual provider migration uses a one-time reset and at most one planned restart, with environment rollback on failure.
- Preserves the existing Open WebUI signing/encryption secret from the running Docker container before any replacement, including recovery of the original `.webui_secret_key`. A missing/unreadable secret blocks replacement rather than rotating the key and invalidating encrypted user state.
- Idempotent Docker convergence: a container is recreated only for a verified effective configuration change. A first-time provider migration may still require two staged replacements to clear a persisted ConfigVar reset.
- Never start an intentionally stopped Docker application merely for model reconciliation; report a deferred change instead.
- Reject reconfiguration of Docker instances with nonstandard data mounts, additional bind mounts or non-host networking instead of dropping these properties.
- Serialize concurrent privileged convergence jobs using a restrictive, non-symlinked lock.
- No-op env synchronization avoids changing the environment file on disk.
- A read-only diagnostic tool provides systemd restart counts, Docker OOM/restart status, HTTP health/readiness, cgroup memory events, and categorized recent journal errors **without exposing raw log bodies, chat messages or credentials**.

## Installation on existing AIM OS 0.8.1 v65 coordinator

Extract the archive into a new directory. **Run on coordinator only** (`aim-580it5w0ol`, `192.168.10.63` in the existing cluster):

```bash
sudo bash Apply-HF25-OpenWebUI.sh --diagnose --coordinator
sudo bash Apply-HF25-OpenWebUI.sh --check --coordinator
```

If `--check` passes:

```bash
sudo bash Apply-HF25-OpenWebUI.sh --apply --coordinator
sudo /usr/local/sbin/aim-os-openwebui-diagnose
```

`--apply` atomically replaces only `/usr/local/sbin/aim-os-node-helper-v05` and installs the read-only diagnostics utility. **It intentionally does not restart Open WebUI or the AIM coordinator.** It snapshots the original helper under `/var/lib/aim-os/hf25-openwebui-backups/<stamp>` and prints the directory.

Rollback (use exact directory printed during installation):

```bash
sudo bash Apply-HF25-OpenWebUI.sh --rollback \
  /var/lib/aim-os/hf25-openwebui-backups/<stamp>
```

The rollback refuses to replace an installed helper that changed since HF25. If compatibility fails, do not force the patch: collect the currently installed helper checksum and request a targeted source comparison.

## Live triage if connections still drop

1. Run `sudo /usr/local/sbin/aim-os-openwebui-diagnose --since '-2 hours'` on the coordinator. It **never** prints secret values, but may reveal infrastructure timestamps and versions.
2. Check the browser's Developer Tools, **Network > WS**. The `/ws/socket.io` WebSocket should remain open; note the HTTP handshake status, close code, and the exact time of a disconnect.
3. Check reverse proxy and TLS configuration: preserve HTTP/1.1 upgrade on `/ws/socket.io`, set `proxy_read_timeout` to at least 300 seconds for long inference streams, pass `Host` and `X-Forwarded-Proto`, and disable SSE buffering. Ensure `WEBUI_URL` matches the actual public origin and `CORS_ALLOW_ORIGIN` includes the browser's exact origin (not a wildcard).
4. If there is an OOM kill, inspect the Open WebUI cgroup and RAM/disk pressure and review embeddings/background jobs; blindly increasing restart limits will not fix the cause.
5. If more than one `UVICORN_WORKERS` process or Open WebUI replica is used, use a supported Redis WebSocket manager and shared `WEBUI_SECRET_KEY`; do not run multiple workers without a shared Socket.IO adapter.
6. Check upstream Open WebUI logs for an actual Python traceback, migration error or repeated process exits. Database corruption/migrations require separate backups and evidence, **not deletion of application data**.

The official Open WebUI docs for proxies and WebSockets are at:
- https://docs.openwebui.com/troubleshooting/connection-error/
- https://docs.openwebui.com/reference/https/
- https://docs.openwebui.com/getting-started/advanced-topics/scaling/

## Qualification boundaries

The HF25 code and patch can be unit- and installer-tested offline. A real end-to-end production claim requires a live WebSocket/proxy trace, native-vs-Docker method confirmation, OOM/dmesg evidence, a long-running chat streaming soak test, model-reconciliation stress, and user-session persistence checks. This package is a **release candidate**, not a certification that every deployed network or third-party Open WebUI version is defect-free.
