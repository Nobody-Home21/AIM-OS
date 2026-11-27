# AIM OS HF22 — GGUF metadata interoperability correction

This hotfix corrects a **false-negative GGUF metadata check** introduced by HF21. The HF21 parser refuses valid models with tokenizer arrays over 100,000 items (common in large-vocabulary models), and may also refuse models with >16 MiB of metadata. Its error is raised *before* a worker reservation.

HF22 reads the GGUF v2/v3 metadata in bounded streaming form, skips unrelated tokenizer arrays without materializing them, and still verifies every declared metadata field's type and bounds. It does **not** convert audio.cpp models into llama.cpp models, skip the architecture check, or validate tensor content. A real runtime is still required to determine tensor compatibility.

## Deploy on existing HF21 appliances

First make a VM snapshot or host backup; drain active inference before restart. The script checks exact SHA-256 compatibility and refuses modified or unknown bridge modules.

Coordinator:

```bash
sudo bash Apply-HF22-GGUF.sh --check --coordinator
sudo bash Apply-HF22-GGUF.sh --apply --coordinator
```

Worker:

```bash
sudo bash Apply-HF22-GGUF.sh --check --worker
sudo bash Apply-HF22-GGUF.sh --apply --worker
```

The script creates a root-private backup under `/var/lib/aim-os/hf22-gguf-backups`, updates **only** `aim_mesh/audio_bridge_v21.py` and restarts the matching AIM Mesh service. Use the printed directory with:

```bash
sudo bash Apply-HF22-GGUF.sh --rollback /var/lib/aim-os/hf22-gguf-backups/<printed-directory>
```

It does not modify enrollment, certificates, GGUF files, or model caches.

## Inspect a model after deployment

On the node containing the model file (coordinator or worker), run:

```bash
MODEL=/path/to/model.gguf
/opt/aim-mesh/.venv/bin/python - "$MODEL" <<'PY'
import json,sys
from aim_mesh.audio_bridge_v21 import gguf_metadata
print(json.dumps(gguf_metadata(sys.argv[1]),indent=2))
PY
```

For a text GGUF, `general.architecture` should identify a text architecture such as `qwen2`, `llama`, or another runtime-supported type. For `audiocpp`, use the audio bridge and correct task-specific runtime. A successful metadata read does *not* guarantee model execution; test a short actual generation with the intended runtime.

## Limitations

- HF22 is compatible with the exact HF21 `audio_bridge_v21.py` baseline in the cumulative release. The script intentionally refuses unknown versions.
- Live end-to-end testing on your specific model is pending. No live appliance or actual GGUF model artifact was supplied.
- The tests verify synthetic GGUF v3 large-vocabulary metadata and deliberate malformed cases, not all future GGUF revisions.
