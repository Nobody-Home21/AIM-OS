# AIM OS HF21 — audio.cpp Runtime Bridge and GGUF Compatibility Guard

**Scope:** coordinator + Collaborator worker. This is a narrowly scoped hotfix for AIM OS 0.8.1 deployments running the HF20 coordinator scheduler. It is **not** a full ISO rebuild or proof that every audio.cpp model family has been qualified on the user's hardware.

## What is fixed

- GGUF `general.architecture = audiocpp` is rejected **before chat worker reservation and staging**, with HTTP 409 describing the correct audio API, instead of starting llama.cpp and printing an opaque journal dump.
- Audio.cpp checkpoints in the local llama.cpp registry are omitted from the OpenAI text-chat model list.
- A separate worker-local `audiocpp_server` integration supports **speech generation (TTS)** and **file transcription (ASR)**, with explicit model family, model task, and model ID. Other audio.cpp tasks are **not** yet integrated.
- The coordinator exposes an administrator-only audio model inventory and authenticated audio endpoints. The worker endpoints require both cluster authentication and an asymmetric signed Fabric workload lease, with matching worker-side request reservation ownership and exact model-ID binding in the signed lease.
- Audio requests use the existing HF20 reservation pool and worker reservation endpoints, with best-effort cancellation-safe cleanup and resource quarantine on worker release failures. Audio never runs through the llama.cpp chat-completions route.
- The audio server is bound to **127.0.0.1:18082**, not exposed to the LAN, runs as `aimmesh` under a hardened systemd unit, and is not auto-enabled on installation. An external trusted audio.cpp executable and a compatible model are required.
- WAV transcription upload is bounded to 16 MiB; speech WAV output is bounded to 48 MiB. The bridge does not accept client-supplied server filesystem paths.

The audio.cpp project documents that audio.cpp GGUFs are distinct from llama.cpp GGUFs, and its server exposes `/v1/audio/speech`, `/v1/audio/transcriptions`, `/health`, and `/v1/models`.

## 1. Deploy to the coordinator first

Copy this entire directory to `aim-580it5w0ol` (`192.168.10.63`). **Complete or drain existing inference jobs first**: applying the patch restarts the coordinator and interrupts in-flight operations.

```bash
sudo bash Apply-HF21-Audio.sh --check --coordinator
sudo bash Apply-HF21-Audio.sh --apply --coordinator
systemctl is-active aim-mesh-coordinator.service
```

The context-checked installer refuses changes if the installed modules do not match the known HF20/HF18 patch context. It creates a rollback backup under `/var/lib/aim-os/hf21-audio-backups` and prints the exact backup directory. No enrollment state, worker identities, certificates, or existing models are replaced.

## 2. Deploy to the worker

Copy the same directory to `aim-x3s1zq1tzb` (`192.168.10.77`). Drain existing inference before restarting the worker agent.

```bash
sudo bash Apply-HF21-Audio.sh --check --worker
sudo bash Apply-HF21-Audio.sh --apply --worker
systemctl is-active aim-mesh-agent.service
```

This installs a **disabled** optional `aim-os-audio-cpp.service` systemd unit. It does not start a new runtime or change the existing llama.cpp service.

## 3. Install a compatible audio.cpp runtime on the worker

The hotfix **does not bundle an unverified audio.cpp binary**. Obtain and review the source from `https://github.com/0xShug0/audio.cpp` or an internally approved release. A reproducible local build helper is provided:

```bash
bash Build-HF21-AudioCpp.sh --source /path/to/reviewed/audio.cpp --backend cpu
sudo bash Configure-HF21-Audio.sh --install-binary /path/to/reviewed/audio.cpp/build-aim-os/bin/audiocpp_server
```

If the compiled binary is located elsewhere, use the path printed by the build helper. For GPU backends use `--backend cuda` or `--backend vulkan` when the host has the required runtime and driver support. The helper never clones code or downloads dependencies without an explicit operator action.

## 4. Inspect and register the `audiocpp` GGUF

On the worker, inspect the model that previously failed in llama.cpp:

```bash
MODEL=/var/cache/aim-os/models/92641a8022d521efd79a5db45e952589b3f2b781680f9abfcf26f075d37b86c6.gguf
sudo bash Configure-HF21-Audio.sh --inspect "$MODEL"
```

Inspect the model's own documentation or use `audiocpp_gguf --inspect "$MODEL"` or `audiocpp_cli --list-loaders` to determine the **actual model family and task**. The `general.architecture` string `audiocpp` does **not** identify the family/task. **Do not guess.** Use an actual valid family and corresponding task below:

```bash
# Example ONLY, for an identified text-to-speech model with the kokoro_tts family.
sudo bash Configure-HF21-Audio.sh --add \
  --id palace-tts --family kokoro_tts --task tts \
  --model "$MODEL" --start
```

If the model is an ASR checkpoint and the appropriate family is `qwen3_asr`, the corresponding example is:

```bash
sudo bash Configure-HF21-Audio.sh --add \
  --id palace-asr --family qwen3_asr --task asr \
  --model "$MODEL" --start
```

**These are alternative examples, not confirmed classifications of the failed artifact.** The registration command refuses a GGUF that is not `audiocpp`, and refuses a family conflicting with an embedded `audiocpp.family` value. It accepts either one GGUF or a package directory with one unambiguous GGUF and its required sidecars. Audio models must be under an AIM OS managed model directory.

The config file is `/etc/aim-os/audio-cpp.json` (root-owned, readable by `aimmesh`). A backup is stored before replacement. The audio service is not started without `--start`; inspect with:

```bash
sudo bash Configure-HF21-Audio.sh --list
systemctl status aim-os-audio-cpp.service --no-pager
curl --fail-with-body http://127.0.0.1:18082/health
curl --fail-with-body http://127.0.0.1:18082/v1/models
```

`/health` is **server health**, not proof a lazy model has loaded correctly. Test a real speech/transcription request before declaring the model ready.

## 5. Verify the coordinator API

The new routes are **separate from the existing chat-completions operations** and require an administrator/interface credential. Do not paste credentials into chat or logs.

```bash
# Supply a trusted authorized token through the normal AIM OS credential mechanism.
# Example requests assume AIM_ADMIN_TOKEN is securely available in the environment.
curl -fsS -H "Authorization: Bearer $AIM_ADMIN_TOKEN" \
  http://127.0.0.1:7800/aim/v21/audio/models

# Only for a model explicitly registered as a TTS model:
curl --fail-with-body -X POST \
  -H "Authorization: Bearer $AIM_ADMIN_TOKEN" \
  -H 'Content-Type: application/json' \
  http://127.0.0.1:7800/aim/v21/openai/v1/audio/speech \
  -d '{"model":"palace-tts","input":"Hello from AIM OS","response_format":"wav"}' \
  -o /tmp/aim-test-speech.wav

# Only for a model explicitly registered as ASR; input must be a WAV file:
curl --fail-with-body \
  -H "Authorization: Bearer $AIM_ADMIN_TOKEN" \
  -F model=palace-asr -F file=@/tmp/sample.wav \
  http://127.0.0.1:7800/aim/v21/openai/v1/audio/transcriptions
```

These examples use coordinator loopback HTTP for an on-host administrator test only. For remote clients, use the existing approved HTTPS/control-plane entry point and credentials. Do **not** expose `/v21/node/audio/*` worker APIs or worker-local port 18082 directly to users.

Aliases for `/aim/v06/openai/v1/audio/speech` and `/aim/v06/openai/v1/audio/transcriptions` also work with clients already configured for the existing AIM OS OpenAI base URL.

`GET /aim/v21/audio/models` includes only configured, reachable, approved and online worker audio models. The audio.cpp service must be active. For text chat, select a compatible llama.cpp/Ollama text model; an audio-only model does not become a chat model just because it is stored in GGUF format.

## 6. Rollback

Each successful `--apply` prints its backup directory. Roll back workers and coordinator using their respective local backup paths:

```bash
sudo bash Apply-HF21-Audio.sh --rollback /var/lib/aim-os/hf21-audio-backups/<printed-backup-folder>
```

If the worker's optional audio.cpp service was newly installed, rollback disables it and removes that unit. The model store and enrollment remain unchanged. The model configuration file is preserved; remove or restore it separately only if explicitly desired.

## Validation and qualification limits

- Python compile and Bash syntax checks completed.
- Guarded patch dry-run confirmed on the included HF20 coordinator modules and HF18 worker module. The installer must pass again on each live node; HF19-specific worker modifications cannot be assumed equivalent.
- Python tests cover GGUF metadata parsing, incompatible model rejection, registered model filtering, multipart WAV validation, signed-lease boundary simulation, worker-side speech/transcription, coordinator forwarding, reservation ownership/release, and installer check/apply/rollback in an isolated test environment.
- No `audiocpp_server` binary, your failing GGUF artifact, the running 192.168.10.77 worker, or the coordinator at 192.168.10.63 are accessible in this execution environment. **Real model loading, TTS/ASR quality, live secure-fabric behavior and integration with Open WebUI audio settings have not been qualified on your appliances.** The tests use API fixtures rather than a real audio.cpp engine.
- Live-binary family support depends on the selected GGUF package, embedded spec/sidecars, and the installed audio.cpp revision. This hotfix only enables TTS/ASR routes; it does not claim music generation, voice conversion, diarization or other tasks are integrated.
