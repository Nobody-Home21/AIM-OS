# AIM OS 0.8.1 v65 HF24 — cumulative patched source (release candidate)

HF24 builds on the **HF19** enrollment/UI source, **HF20** admission scheduler,
**HF21** optional audio.cpp TTS/ASR routing, **HF22** bounded GGUF metadata parser,
and **HF23** native tool-call / PEG streaming error reporting.

## Addressed in HF24

- Excludes the verified `audio-cpp/audio.cpp-gguf` **multi-family audio repository** from the text-chat catalog, even if its metadata cannot be fully inspected; direct text-chat requests are denied **before reservation** with an actionable HTTP 409. This does not install or enable audio.cpp runtimes or turn an audio package into a text language model.
- Detects JSON-shaped tool-call/schema echoes (e.g. the `get_current_timestamp` example) in assistant content when that function was offered; rejects rather than executing or treating the text as a successful native tool call. Valid `tool_calls[]` are unchanged.
- Skips fixed-width GGUF metadata arrays using bounded offsets and file size instead of an arbitrary scalar item-count ceiling. Oversized variable-length string arrays and malformed metadata remain denied. Failure details now include the metadata key.

## Existing node update

Use `hotfixes/HF24-Audio-Tool-Routing/Apply-HF24-Audio-Tools.sh --check --coordinator|--worker` and then `--apply` when ready; see the hotfix README. HF23/HF22 prerequisites are verified, zero-fuzz context patches preserve unrelated code, and a per-node rollback backup is created.

## Rebuild and verification

```bash
python3 tools/rebuild-release.py
sha256sum -c CHECKSUMS.sha256
python3 -m pytest -q tests/test_hf24_audio_tool_correction.py \
    tests/test_hf23_tool_calls.py tests/test_hf22_gguf_metadata.py
python3 -m pytest -q tests/test_cumulative_package_hf22.py
```

This is a **source release candidate**, not a built/boot-tested ISO. Actual audio inference and reliable tool calling require live validation with an appropriate model, model family, backend and Open WebUI configuration. AIM OS will not fabricate tool calls from model prose.
