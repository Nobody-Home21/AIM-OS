# AIM OS 0.8.1 v65 HF25 — Cumulative full source (release candidate)

**HF25 builds on the complete cumulative HF19–HF24 release** without removing its enrollment, secure-fabric inference, GGUF/audio compatibility or native-tool validations.

## Audit finding

The privileged helper in HF24 restarted a working Open WebUI server during model reconciliation even when its broker configuration was unchanged. A single `consumer sync` job could cause one restart inside `_normalize_openwebui_to_broker()` followed by a second restart in `sync_model_consumers()`. The Docker path could re-create the container twice and then restart it. This repeatedly tears down browser WebSockets and SSE streaming sessions.

## Corrections

- Runtime provider convergence compares effective managed keys; unchanged state is a true no-op.
- Per-process convergence is serialized through a root-owned, no-follow lock to prevent simultaneous helper jobs from racing.
- Native app configuration rollback is attempted if a verified provider change fails health checks.
- Model reconciliation no longer restarts the native unit or Docker container just to refresh a model list.
- Docker conversion preserves the current signing/encryption key before a replacement; missing key recovery blocks the operation to protect user sessions and encrypted credentials.
- Docker conversion skips stopped apps and rejects custom mounts/network layouts rather than dropping settings.
- Read-only `aim-os-openwebui-diagnose` collects only bounded, classified failure signals, health status and service metadata; no raw logs/credentials.
- An independent context-verified HF25 hotfix is included under `hotfixes/HF25-OpenWebUI-Reliability/` for existing coordinators.
- Sealed Linux/Windows shared-core archives, nested AIM payload, ISO-builder source, manifest and checksums are rebuilt from these sources.

## Existing installations

Run on the **coordinator** after extracting the hotfix, not on collaborators:

```bash
sudo bash hotfixes/HF25-OpenWebUI-Reliability/Apply-HF25-OpenWebUI.sh --diagnose --coordinator
sudo bash hotfixes/HF25-OpenWebUI-Reliability/Apply-HF25-OpenWebUI.sh --check --coordinator
sudo bash hotfixes/HF25-OpenWebUI-Reliability/Apply-HF25-OpenWebUI.sh --apply --coordinator
```

`--apply` does not restart Open WebUI and saves an atomic rollback backup. Read the included hotfix README for limits and rollback instructions.

## Tests and rollout gates

The integrated HF25 regression covers native and Docker idempotency, failed native health rollback, stopped Docker, nonstandard mount refusal, disabled Docker daemon, redacted diagnostics and source install wiring. Hotfix installer check/apply/no-op/rollback/conflict refusal is tested in an isolated filesystem. Run `pytest -q tests/test_hf25_openwebui_reliability.py` and the selected legacy component suites before distribution.

**Live qualification still required:** verify no unnecessary restart when model reconciliation occurs; WebSocket upgrades and SSE work through the actual proxy; no OOM kill, crash loop, SQLite migration failure or unexpected container replacement occurs; and sessions persist through ordinary chat and model synchronization. Production stability cannot be asserted from source tests alone.
