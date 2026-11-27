# HF24: audio.cpp chat routing and tool-call JSON schema echo

This package corrects **two distinct model-selection/response defects** on AIM OS 0.8.1 v65 HF23:

1. `audio-cpp/audio.cpp-gguf:Q8_0_V2` names a collection of audio.cpp GGUF models, not a text-chat language model. HF24 excludes that exact repository from the llama.cpp text-chat catalog, and a direct chat request receives HTTP 409 **before reserving a worker**. Proper speech/transcription execution still requires an individual audio.cpp model, correct family/task registration, and an installed/configured audio.cpp runtime.
2. A small model may return text like `{"name":"get_current_timestamp","arguments":{"properties":{"skip":{"default":0,"type":"integer"}}}}` instead of a structured OpenAI `tool_calls` object. HF24 rejects that **advertised-function schema echo** as `AIM_TOOL_FORMAT_INVALID` without fabricating/performing a tool call. It preserves valid tool calls and ordinary JSON prose.

The GGUF reader now skips large fixed-width arrays within the existing file-size and 512-MiB metadata bounds without imposing an arbitrary 4-million-element scalar-array cap. Oversized string arrays, bad lengths, malformed headers and truncated metadata remain rejected. Errors report the metadata key and count so operators can identify whether the file is malformed or its limits are too conservative.

## Prerequisites and guarded deployment

- Coordinator and worker have HF22 GGUF parser and HF23-R2 native tools successfully installed.
- The exact source hashes for `audio_bridge_v21.py` and `tool_call_guard_v23.py` must match known HF22/HF23 versions.
- The patches for `central_services_v05.py` and `cluster_fabric_v06.py` use exact-context matching with zero fuzz and preserve unrelated changes.
- **Do not run `--apply` while inference requests are active.** The node service will restart.

On coordinator:

```bash
sudo bash Apply-HF24-Audio-Tools.sh --check --coordinator
sudo bash Apply-HF24-Audio-Tools.sh --apply --coordinator
systemctl is-active aim-mesh-coordinator.service
```

On worker:

```bash
sudo bash Apply-HF24-Audio-Tools.sh --check --worker
sudo bash Apply-HF24-Audio-Tools.sh --apply --worker
systemctl is-active aim-mesh-agent.service
```

Run `--apply` only after `--check` reports `PASS` for that node. The installer writes a root-only backup to `/var/lib/aim-os/hf24-audio-tools-backups/<id>` and prints the exact rollback location. Rollback uses:

```bash
sudo bash Apply-HF24-Audio-Tools.sh --rollback /var/lib/aim-os/hf24-audio-tools-backups/<id>
```

For a text-chat sanity check, use a text GGUF model (not `audio-cpp/audio.cpp-gguf`); disable native tools in Open WebUI to test normal text generation. Then enable a verified tool-capable model and verify it returns `choices[].message.tool_calls[]`, including an ID, name and JSON-object argument string. HF24 cannot make an incompatible model learn native tool calling.

## Qualification scope

Source and isolated patch/regression tests only. The failing GGUF and target appliances were not available locally. The specific audio repo may contain multiple incompatible audio families and non-commercial licenses; do not bulk-assign it to one audio.cpp task. No model weights, audio.cpp compiled binary, certificate, enrollment, or cluster membership are shipped or altered by HF24.
