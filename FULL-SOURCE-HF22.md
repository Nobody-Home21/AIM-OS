# AIM OS 0.8.1 v65 HF22 — cumulative full patched source

This release retains the HF19 enrollment, worker portal, and Control Center fixes,
HF20 admission and reservation fixes, and HF21 audio.cpp bridge. HF22 repairs an
HF21 GGUF metadata parser false-negative that rejected valid high-vocabulary
GGUF artifacts (arrays of >100,000 tokens and metadata longer than 16 MiB).

## Included fixes

The `core/aim-os-v05/py/audio_bridge_v21.py` parser now reads v2/v3 GGUF
metadata with bounded streaming I/O. It skips unrelated tokenizer metadata
without loading its arrays, while validating declared lengths, field types,
missing/duplicated routing metadata, and file bounds. It preserves explicit
rejection of `audiocpp` GGUFs on llama.cpp chat paths.

For running HF21 appliances, deploy `hotfixes/HF22-GGUF-Metadata` instead of
installing the entire OS. The hotfix installer requires an exact known HF21
bridge module hash, backs it up, and restarts only the matching coordinator or
worker service. Never replace the enrollment identity, certificates, or cache.

## Rebuild and validation

```bash
python3 tools/rebuild-release.py
sha256sum -c CHECKSUMS.sha256
python3 linux-builder/tools/validate-aim-payload.py --zip payload/AIM-OS-0.8.1-v65-HF22-Cumulative.zip
```

HF22 regression suite: `tests/test_hf22_gguf_metadata.py` and historical
`tests/test_hf21_audio.py`. The model file that produced the reported error
is not part of this source archive, so real-model execution remains to be
verified on the appliance after deployment. This is a source release
candidate, not a hardware-qualified booted ISO.
