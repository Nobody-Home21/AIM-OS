# AIM OS 0.5.14 — Model Load Recovery

This release fixes coordinator llama.cpp model-load reliability.

## Fixes

1. AIM OS now waits for the llama.cpp router model state to become `loaded` after
   `POST /models/load` instead of immediately racing a chat request against an
   asynchronous child-model startup.
2. Transient `503 Loading model` responses are waited/retried once.
3. Terminal router failures collect the router `failed`/`exit_code`, model path and
   readability, RAM headroom, llama service journal tail, and kernel OOM evidence.
4. Current AIM OS 0.8.1 no longer applies the historical 2K/4K/8K/16K RAM-bucket context ceiling. The managed service defaults to `--ctx-size 0` and llama.cpp host/device fitting; `AIM_LLAMA_CTX_SIZE` remains only an explicit operator override.
5. The default router loads one model at a time (`AIM_LLAMA_MODELS_MAX=1`) to avoid
   unnecessary memory pressure on developer VMs; native Linux can override it.

## Current context policy

AIM OS does not pre-reserve an arbitrary generation window and does not reject requests from GGUF context metadata or a byte-based token estimate. In Cluster mode the worker first fits the real model to the real host, then the loaded llama.cpp tokenizer/chat template counts the actual request. Context errors are reported only when the rendered prompt cannot fit in the context the runtime actually allocated.

The default context is model-native/automatic (`AIM_LLAMA_CTX_SIZE=0`). A positive value is still available when an operator intentionally wants to force a fixed context.

## Overrides

Set these in `/etc/aim-mesh/aim.env` before running repair/restart only when an explicit fixed context is desired:

```text
AIM_LLAMA_CTX_SIZE=0
AIM_LLAMA_MODELS_MAX=1
```
