# AIM OS 0.8.1 v65 HF23 — cumulative full source (release candidate)

HF23 builds on **HF19 enrollment and Control Center**, **HF20 distributed inference
admission**, **HF21 audio.cpp bridging**, and **HF22 GGUF metadata validation**.

## Native tool-call correctness and error reporting

- Detects malformed tool-call-shaped model prose such as
  `get_current_timestamp(properties=)` when the named tool is advertised.
- Validates function-call IDs, advertised names, and JSON-object arguments.
- Reports llama.cpp PEG-native grammar rejection as `AIM_TOOL_FORMAT_INVALID`
  (or `AIM_CHAT_FORMAT_INVALID` when no tools are supplied) rather than raw
  backend HTTP 500 output. This is a deliberate HTTP 422 compatibility error;
  it is **not** an automatic correction of model generations.
- Fixes the worker SSE path to detect `error` frames and prevent a failed
  streaming request from being counted as successful inference.
- Removes inactive tool schemas on `tool_choice=none` requests.
- No automatic tool execution based on plain text. No changes to identity,
  coordinator/worker trust, certificates, enrollment, or worker reservations.

These fixes do not guarantee that small/coding-tuned or otherwise incompatible
models can invoke OpenAI tools. Model native function-call reliability must be
validated independently. A llama.cpp C++ PEG-native parser defect must be
fixed upstream or in the serving binary; AIM OS cannot repair an invalid
model output by postprocessing it into an unauthorized tool call.

## Existing installations

Use `hotfixes/HF23-Native-Tools/Apply-HF23-Tools.sh` with `--check` before
`--apply`, on both coordinator and worker. The installer requires exact known
HF22 source hashes. If the installed code differs, stop and reconcile versions
rather than overwriting the node. Backups are root-only and support rollback.

## Rebuild

```
python3 tools/rebuild-release.py
sha256sum -c CHECKSUMS.sha256
python3 linux-builder/tools/validate-aim-payload.py --zip payload/AIM-OS-0.8.1-v65-HF23-Cumulative.zip
python3 -m pytest -q tests/test_hf23_tool_calls.py
```

This source release is not a boot-qualified ISO. Run independent validation on
actual coordinator, worker, Open WebUI, and selected model(s) before production.
