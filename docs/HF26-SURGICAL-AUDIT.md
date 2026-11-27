# AIM OS v65 HF26 — Surgical sanity audit and corrected defects

**Baseline**: `AIM-OS-0.8.1-v65-HF25-Full-Patched-Source.zip` (574 archive entries). Source, nested canonical AIM Mesh dependency, installer tooling, HF19–HF25 repairs and tests were inspected. This is a source audit and offline test, **not** a live penetration test, 24-hour soak or bootable-image qualification.

## Methodology

1. Inventory source tree and the sealed application/ISO-builder payloads; review cumulative prior release documents.
2. Analyze risk-bearing paths: coordinator admission, streaming inference, llama.cpp worker finalization, privileged helper broker, native and Docker Open WebUI lifecycle, secret persistence, agent/model management, GGUF parsing and application installers.
3. Identify reproducible source-level bugs; add isolated failure-injection and positive control tests before release.
4. Rebuild Linux and Windows shared-core payloads, nested application, manifests and embedded ISO-builder payload from one source; validate hashes and builder preflight.
5. Record residual live qualification gaps honestly. A claim of zero defects or 100% production readiness would require additional hardware and integration evidence.

## Defects addressed in HF26

| ID | Severity | Finding / impact | Correction | Verification |
|---|---|---|---|---|
| HF26-01 | High | Coordinator accepted a worker stream without SSE `[DONE]`, potentially treating a truncated answer as successful | Require terminal marker and completed choices | Test missing DONE, missing finish reason and normal completion |
| HF26-02 | High | Worker could finalize a llama.cpp stream without terminal marker | Require backend DONE and terminal finish reason before successful telemetry | Static + functional streaming contract tests |
| HF26-03 | High | Unbounded `choices` and `tool_calls` indexes allocated lists from upstream-supplied values | Strict integer indexes, maxima 32/64, bounded assembled strings | Negative tests for negative, huge, string, bool, missing indexes and large function payloads |
| HF26-04 | Medium | Public stream appended `[DONE]` after an error event, misleading clients | Emit error event without success terminator | Async public SSE failure/success tests |
| HF26-05 | High | Generic Open WebUI Docker replacement omitted signing-key preservation outside reconciliation | Preserve existing signing key or refuse replacement, generate one on first install | Missing key, changed key, old stopped, unexpected mounts/network regression tests |
| HF26-06 | Medium | Native repair used floating `--upgrade open-webui` and always reset persistent config | Retain installed version by default; explicit version pin support; no automatic reset on reinstall | Version selection and no-reset tests |
| HF26-07 | Medium | HF25 changes would be absent from newly installed systems if only loose hotfixes were distributed | Rebuild and verify nested payloads, Windows and Linux seals | Package parity, checksum, ISO-builder self-test |

## Invariants deliberately preserved

- No coordinator-local inference enabled in orchestrator role.
- No weakening of authenticated worker enrollment, mTLS, signed execution leases or request-owned reservations.
- No forced enablement of optional Open WebUI, agent, Docker, audio.cpp or inference services.
- No automatic client secret rotation, model data deletion, destructive DB migration, credential disclosure or permissive CORS changes.
- No automatic rewriting of unsupported custom Docker volumes, network topology or stopped applications.
- No tool-call synthesis or execution from malformed model-produced text.

## Remaining risks requiring separate qualification

| Risk | Status / next action |
|---|---|
| Reverse proxy, WebSocket upgrades and CORS/TLS routing | Requires actual browser Network/WS trace and proxy configuration; source tests cannot establish live correctness |
| Open WebUI Docker image `:main` and first native installation default | Floating first installs remain for compatibility. Pin an explicitly reviewed upstream image digest or PyPI version before production rollout |
| Existing Open WebUI encrypted secrets, SQLite migrations, multiworker Socket.IO/Redis | Backup and exercise upgrade/restore on a staging copy; monitor real login/session persistence |
| `audio.cpp` GGUF runtime capability and actual ASR/TTS | A compatible native audio.cpp executable and family-specific model validation remain necessary |
| Physical RAM/VRAM limits, llama.cpp GPU offload and long-context admission | Validate model-dependent capacity, OOM behavior and performance on every supported hardware profile |
| Power loss during write, disk full, networking partitions and role conversions | Run fault-injection tests on ephemeral VMs before deploying automatic repair |
| Windows Powershell/WSL installer and Windows graphics/network drivers | Windows environment not available here; cross-platform code checks cannot substitute for Windows VM install qualification |
| Upstream library CVEs / supply-chain | Require SBOM, signature/digest pinning and reviewed vulnerability report for deployed versions |
| Full suite under Python 3.13 and MCP SDK | Some legacy fixtures or dependencies are unavailable/incompatible in the inspection environment; record exact failures and skips |

## Production acceptance criteria

1. Snapshot/backup and restore of coordinator configuration, secrets and Open WebUI database are successful.
2. Correct role and enrollment security state after reinstall, reboot and certificate renewal.
3. Three streamed chats plus a long prompt complete with `[DONE]`; abrupt worker exit returns an error and releases reservations.
4. Multi-user chat sessions stay connected during model reconciliation and managed Open WebUI provider updates; no unexpected PID/container-ID changes.
5. Native and Docker Open WebUI preserve `WEBUI_SECRET_KEY` and user settings through controlled upgrades, reboot, and rollback.
6. Two or more concurrent chat requests exhibit bounded queueing without stale reservation or resource leaks.
7. Native tool calls only execute from structured, authorized `tool_calls` and reject schema echoes.
8. Firewall/TLS/hostname verification, port binding and admin group controls are confirmed on every node.
9. Six-hour minimum browser/stream/load soak; inspect OOM, journal, process restarts, worker leases and application integrity.
10. ISO boots on supported hardware and Windows/Linux install/uninstall and rollback succeed from clean VM snapshots.

## Test evidence

See package `qualification/hf26-qualification.json` for exact commands, pass/fail counts, hashes and known exclusions. Checksum verification is evidence of package **integrity**, not software behavioral correctness.
