# AIM OS 0.5.15 — Authoritative Model Lifecycle

## Invariant

The coordinator owns the authoritative model catalog and persistent model artifacts. A model is considered deleted only when the runtime, storage plane and model consumers agree that it no longer exists.

For llama.cpp Hugging Face artifacts, registry paths preserve the lexical snapshot filename (`.../snapshots/<commit>/<model>.gguf`) while separately enforcing that both the snapshot path and its resolved blob target remain inside `/var/lib/aim-os/models/llama.cpp`. This is required because the Hugging Face cache uses content-addressed blob targets whose filenames do not carry the `.gguf` extension. Legacy blob-target registry entries are repaired locally from cache metadata/symlink identity without downloading the model again.

## Delete transaction

### llama.cpp

1. Resolve the AIM source name to the exact router model ID.
2. Request router unload for the exact model ID.
3. Remove registry-tracked GGUF snapshot entries under `/var/lib/aim-os/models/llama.cpp`; when the snapshot is a Hugging Face symlink, reclaim its content-addressed blob only after confirming no remaining snapshot references it.
4. Prune empty cache directories without crossing the AIM model-store boundary.
5. Restart/reload the managed router so child processes, mmap state and accelerator allocations are released.
6. Verify the router no longer advertises the deleted ID.
7. Record before/after disk usage and bytes reclaimed.

### Ollama

1. Stop the selected model if it is loaded.
2. Delete it through the local Ollama API.
3. Verify the model is absent from `/api/tags`.
4. Record central model-store size before/after.
5. Preserve shared blobs that remain referenced by another model.

## Consumer reconciliation

AIM OS writes the authoritative local model list to:

```text
/var/lib/aim-os/models/active-models.json
```

Open WebUI base-model caching is disabled for AIM-managed installs and external model-cache TTL is reduced to five seconds. A running instance is restarted once after a catalog mutation to invalidate pre-0.5.15 in-memory state.

OpenClaw receives an explicit model-catalog refresh. OpenClaw and Hermes managed services are restarted when safe. If the removed local model is still referenced by agent configuration, AIM OS stops that agent and records `needs_model_reselection=true` rather than selecting another model automatically.

Consumer state is recorded in:

```text
/var/lib/aim-os/models/consumer-sync.json
```

## Startup migration

A delayed model reconciliation runs after coordinator startup. This is specifically intended to repair stale model selectors after upgrading from releases where a model had already been deleted before 0.5.15.
