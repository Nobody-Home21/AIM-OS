# AIM OS 0.8.1 v65 — HF21 cumulative full source

This is a **complete source distribution**, assembled from the original HF19
source archive and the HF20 and HF21 hotfix patch archives. All original
HF19 enrollment, worker portal, UI, installer, ISO-builder, and test files are
retained. HF20 and HF21 are **integrated** into the main Python source tree,
not only supplied as optional patches.

## Cumulative features

- HF19: enrollment recovery, collaborator portal, approved fresh enrollment,
  no silent replacement of previously enrolled workers, responsive Control Center.
- HF20: admission scheduler telemetry refresh, reservation cleanup, diagnostic
  reasons and admin-only admission endpoint.
- HF21: GGUF architecture-aware routing, distinct audio.cpp bridge for
  supported TTS/ASR models, authenticated coordinator and worker endpoints.
- HF21 installation integration: the core installer publishes the bridge to the
  `aim_mesh` Python package and installs the optional worker-only
  `aim-os-audio-cpp.service`, **disabled by default**.

## Contents and builds

- `core/aim-os-v05/`: full current shared runtime extension sources and unit.
- `installers/linux/` and `installers/windows-vm/`: sealed deployment sources.
- `linux-builder/`, `embedded-linux-builder-r49.zip`, `Build-AIMOS-ISO-Windows.ps1`:
  retained image-build sources.
- `payload/`: one rebuilt full AIM OS release archive plus unchanged
  canonical AIM Mesh runtime source archive.
- `hotfixes/HF20-Admission/`, `hotfixes/HF21-AudioCpp/`: original incremental
  upgrades for deployments that still require them.
- `tests/`: baseline and HF20/HF21 regression sources.

To validate after extraction:

```bash
(cd "$(dirname "${BASH_SOURCE[0]}")" && sha256sum -c CHECKSUMS.sha256)
python3 linux-builder/tools/validate-aim-payload.py --zip payload/AIM-OS-0.8.1-v65-HF21-Cumulative.zip
```

`tools/rebuild-release.py` rebuilds **both** sealed shared-core archives,
the embedded Linux builder, the nested AIM OS application payload, and the
release checksums. Do not edit source after the last rebuild without running
that script again.

For **existing running appliances** already on HF20, use the context-checked
HF21 upgrades in `hotfixes/HF21-AudioCpp/`; do not run the standard full OS
installer as an unreviewed hot patch. Full installer runs can restart services
and should only be done after backup and draining active work. HF20/HF21
incremental installers will refuse already-patched source.

## Audio.cpp qualifications

The audio.cpp binary is **not bundled**. Install it only from an approved,
reviewed build. The worker audio service is opt-in, with localhost-only
binding. Model architecture `audiocpp` does not prove TTS vs ASR or exact
family, so operator registration must provide a verified model family and task.
The supplied HF21 bridge implements TTS and ASR, **not general audio tasks**.

## Validation limits

This package is a **source-level integration**, not a deployed and hardware-
qualified ISO. Historical HF19 test summaries are retained as historical
reports and are not presented as tests against this cumulative build. New
cumulative regression and archive verification evidence is in
`audit/hf21-cumulative/` after build. Physical audio.cpp execution, actual
model-family compatibility, a fresh booted ISO, and live production failover
must be qualified independently. Do not overwrite certificates, enrollment
identities, or existing model stores as part of ordinary source validation.
