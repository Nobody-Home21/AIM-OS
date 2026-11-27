# AIM OS v0.8.1 v65 HF26 — Surgical sanity and resilience (release candidate)

This is a **cumulative full-source release** built from the HF25 complete source and the verified HF26 changes. Previous HF19-HF25 features remain in the tree. It does **not** contain a verified bootable ISO or an upstream audio.cpp executable. It does **not** claim flawless operation on any particular machine.

## Root-cause findings and changes

1. **Worker SSE could end early without an error.** `stream_worker` previously returned success when the worker closed before `data: [DONE]`. HF26 requires a terminal completion marker and completed choices; a truncated response fails with 502 rather than being recorded as successful.
2. **llama.cpp SSE could end early.** Worker `install_worker_streaming()` now checks for the terminal marker and finished choices before recording a completed inference or saving its state. An early close follows the existing worker reservation cleanup path.
3. **Unbounded stream indexes/text allocation.** The streaming reassembler formerly grew lists based on arbitrary upstream choice and tool indexes. HF26 bounds choices to 32, tool-call indexes to 64, and individual accumulated text/function sections to 16 MiB. Invalid input fails closed.
4. **Streaming errors advertised `[DONE]`.** Coordinator public SSE now emits an error payload without an artificial successful terminal marker when inference fails.
5. **Generic Docker reinstall could replace Open WebUI without retaining `WEBUI_SECRET_KEY`.** HF26 preserves the existing key on every generic Open WebUI Docker replacement (not only reconciliation) and generates a stable explicit key on first install. An unexpected key change, stopped installation, custom mount or custom network refuses replacement before any container operations.
6. **Unpinned native upgrades and repeated configuration reset.** A native maintenance reinstall now reuses the installed Open WebUI version unless an exact `AIM_OPENWEBUI_PYPI_VERSION` is provided in the AIM environment. It does not force `RESET_CONFIG_ON_START=True` on an existing native configuration. A brand-new unpinned install remains allowed for backward compatibility, but operators should select and test a fixed version before production.

## Existing deployments

Before any updates, drain active inference requests and back up the AIM OS configuration and application data. The integrated HF26-R2 hotfix validates exact HF24/HF25/HF26 coordinator helper baselines and HF25/HF26 streaming baselines; it refuses unknown/modified installations. See FULL-SOURCE-HF26-R2.md. Do not bypass a failed check. On coordinator:

```bash
sudo bash hotfixes/HF26-Surgical-Sanity/Apply-HF26-Sanity.sh --check --coordinator
sudo bash hotfixes/HF26-Surgical-Sanity/Apply-HF26-Sanity.sh --apply --coordinator
```

On workers:

```bash
sudo bash hotfixes/HF26-Surgical-Sanity/Apply-HF26-Sanity.sh --check --worker
sudo bash hotfixes/HF26-Surgical-Sanity/Apply-HF26-Sanity.sh --apply --worker
```

This patch restarts the corresponding AIM Mesh service **if active** to load the Python changes. It does not restart Open WebUI by itself or change persisted keys/model data. On failure it attempts automatic rollback. Rollback manually with `--rollback BACKUP_DIRECTORY --coordinator` or `--worker` and the backup path printed at application time.

## Rebuild and verify

```
python3 tools/rebuild-release.py
sha256sum -c CHECKSUMS.sha256
python3 linux-builder/tools/validate-aim-payload.py --zip payload/AIM-OS-0.8.1-v65-HF26-Cumulative.zip
cd linux-builder && bash selftest-builder.sh
```

See `docs/HF26-SURGICAL-AUDIT.md` for test evidence, deployment acceptance matrix and residual risks.

**Release classification:** source-integrity candidate; NOT production-certified without hardware installation, inference soak, browser/WS, device driver, rollback and security validations.
