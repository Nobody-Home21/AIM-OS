# AIM OS 0.5.13 — Live Compute Fabric

## Goals

Expose how the unified AIM computer is using its resources without misrepresenting capacity or execution placement.

## Telemetry surfaces

- `GET /aim/v05/telemetry` — aggregate coordinator/runtime/request/worker telemetry.
- `GET /aim/v05/node/activity` — live worker CPU, memory, network, accelerator, management-job, and active-inference data.
- `GET /aim/v05/overview` includes the current telemetry snapshot for background Control Center sync.

## Token throughput

For llama.cpp, AIM OS consumes the server response `timings` fields and, when available, the Prometheus metrics enabled by `--metrics`. The dashboard separates prompt throughput from generation throughput. For Ollama, AIM OS derives prompt and generation tokens/second from the documented token counts and nanosecond durations returned by its chat response.

## Combined compute

AIM OS does not invent TFLOPS from incomplete hardware information. The dashboard shows aggregate logical CPU, RAM, accelerator count/memory, and an `AIM capacity index` resource heuristic for relative cluster capacity. It is explicitly not a benchmark.

## Request trace

Every Control Center Playground request receives an AIM request ID and a stage trace. Solo requests record coordinator runtime stages. Cluster requests reuse the secure-fabric request ID and record coordinator acceptance, worker selection, secure topology, mTLS model staging, worker preparation, inference, completion/failure, and the workers actually assigned. Raw network RPC remains disabled by default and is not required for telemetry.

## Background behavior

Live Fabric is updated from the existing non-disruptive background sync. It never reloads the browser page.
