# HF25 Surgical audit — Open WebUI disconnects

## Evidence standard

**Confirmed in source (HF24):** `sync_model_consumers` unconditionally restarts native Open WebUI after `_normalize_openwebui_to_broker` has already restarted it; Docker model synchronization can recreate it twice and restart it again. Automatic model consumer synchronization runs at coordinator startup and explicit reconciliation/model changes. These behaviors can tear down websocket sessions and in-progress SSE streams. The browser string *Connection lost. Reconnecting...* alone does not prove this specific failure occurred on a live node.

**Not established without appliance/browser evidence:** OOM kills, Python unhandled exceptions, filesystem corruption, Redis topology, reverse proxy timeout/CORS/TLS issues, actual crash frequency, database migration status and which installation method is in use.

## Failure-mode matrix

| Area | Source or environmental hazard | Correction or diagnostic |
|---|---|---|
| Model reconciliation | unconditional native second restart | removed, model listing on demand |
| Broker migration | unconditional first restart even with identical credentials | compare managed provider settings, one-time migration |
| Docker app lifecycle | repeated container replacement | no-op if configuration unchanged; deferred if intentionally stopped |
| Concurrent broker jobs | simultaneous helper processes can race | exclusive root-owned convergence lock |
| Docker custom deployment | replacing container can drop custom mounts/network | refuse modifications if nonstandard |
| Memory pressure | OOM kills cause websocket disconnects | read-only cgroup and Docker OOM probes |
| Proxy WebSockets | failed `/ws/socket.io` upgrade, Origin or TLS mismatch | browser WS handshake, proxy configuration checks |
| Long stream | proxy buffer or read timeout | verify buffering disabled, timeouts >=300 seconds |
| Multiworker Socket.IO | in-process event state not shared | require Redis manager with multiple app workers |
| Database / persistent state | upstream migrations or access failure | capture native logs/health; backup before upgrades |
| Floating upstream version | package `--upgrade` / Docker `main` can change unexpectedly | keep pinned, tested upstream version during production upgrade |

## Non-goals / safeguards

HF25 does not disable WebSocket auth, does not set permissive CORS, does not migrate databases, does not delete data or rotate credentials, does not install an automatic crash-restart watchdog, and does not silently override third-party mounts. It leaves the HF20 scheduler, worker enrollment, audio bridge and HF24 tool-call guard unchanged.

## Acceptance on actual coordinator

1. Confirm installed method (native or Docker), service PID, restart count and `journalctl` timeline before update.
2. Apply context-verified hotfix; check that AIM coordinator and Open WebUI remain active with unchanged PID / container ID.
3. Start an authenticated browser chat, record `/ws/socket.io` handshake status and follow token streaming to completion.
4. Run a model reconciliation and recheck that PID/container ID and WebSocket remain unchanged.
5. Exercise repeated reconciliation, login/logout, concurrent streaming and at least 6-hour soak; no unexpected restart, 5xx spikes, websocket drops or lost chat state.
6. Validate resource pressure: `memory.events` OOM counts, Docker `OOMKilled`, host kernel events, file-system space, database permissions.
7. If failures persist, correlate browser close codes with precise server/proxy logs and expand the fix only with evidence.

**Release classification: source-qualified candidate pending deployment-specific proof.**
