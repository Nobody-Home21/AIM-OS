# HF21 audio.cpp bridge — offline qualification evidence

Generated: 2026-11-25.

## Baselines

- Coordinator context: `AIM-OS-HF20-Admission-Hotfix.zip` — patched `cluster_fabric_v06.py` plus current release HF18 `central_services_v05.py`.
- Worker context: `AIM-OS-0.8.1-v65-HF18-ISO-App-Sanity-Fixed.zip` — `node_control_v05.py`. Any differing deployed HF19 worker version must pass the guarded installer check; a source mismatch is a hard stop.
- No live AIM OS appliance or the failing GGUF checkpoint is mounted in this environment.

## Changes

1. GGUF parser inspects architecture/family without loading tensors.
2. Incompatible `audiocpp` architecture returns a descriptive HTTP 409 at artifact preflight before coordinator reserves/stages it for a llama.cpp chat.
3. Local llama.cpp registry hides `audiocpp` models from text-chat model selection.
4. Adds explicit audio.cpp TTS/ASR worker gateway with coordinator proxy, signed leases with exact model claims, reservation ownership and cancellation-shielded cleanup.
5. Adds a disabled-by-default systemd audio server unit and explicit model registration/inspection commands.
6. Keeps audio server listening on localhost only. Includes API upload size limits and no client-specified server paths.
7. Adds guarded two-role installers, backups and rollback.

## Offline tests

- 7 HF21 pytest tests passed (including an isolated installer `--check`, `--apply`, and `--rollback` for both roles).
- 6 HF20 reservation regression tests passed with the original patched scheduler code.
- New modules and patched files pass `python -m py_compile`.
- All distributed shell scripts pass `bash -n`.
- All patches apply with `patch --batch --fuzz=0 --dry-run -p0` against the shipped baselines.
- `systemd-analyze verify` recognizes the unit, but reports that `audiocpp_server` is not installed in the test container; this is expected.

## Unverified on live target

- Model-specific `audiocpp.family` and task for the reported SHA256 checkpoint; the error log provides only `general.architecture=audiocpp`.
- Native audio.cpp binary compile, runtime version support, device driver support, sidecar/package spec completeness, model initialization and actual WAV quality.
- Live mTLS Fabric leases across `192.168.10.63` ↔ `192.168.10.77`, and client integration with Open WebUI audio settings.
- Performance, concurrent request behavior and resource limits on the physical/virtual worker.
- Audio-related tasks beyond TTS/ASR, or streaming/live transcription.
