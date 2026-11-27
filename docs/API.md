# AIM OS 0.8.1 API

All coordinator administrative routes use the AIM administrator credential unless stated otherwise.

## Control Center observation

- `GET /aim/v05/overview` — Control Center/background-sync snapshot. Observation collectors are isolated; if an optional probe fails the endpoint returns HTTP-success JSON with `status=degraded`, `degraded=true`, safe fallback values, and `probe_errors` keyed by probe name. Authentication/transport failures remain hard failures.
- `GET /aim/v05/coordinator/diagnostics` — coordinator diagnostic snapshot with the same fail-soft contract. Runtime, interface/agent, app, and recent-job failures are reported individually in `probe_errors` instead of collapsing the endpoint to HTTP 500.


## Cluster / roles

- `GET /aim/v06/cluster` — membership, role transaction, policy and online/approved counts.
  - Canonical no-raw-RPC policy field: `policy.raw_rpc_network_exposure=false`. The legacy `policy.raw_llama_rpc_network_exposure` alias is retained for pre-0.8.1 consumers.
- `POST /aim/v06/cluster/reconcile` — probe approved workers and run stale housekeeping.
- `POST /aim/v06/cluster/workers/manual` — validate and manually admit a cluster-authenticated worker.
- `POST /aim/v06/cluster/workers/{node_id}/approve` — approve a Pending discovered unit; pairing code required when not yet cluster-authenticated.
- `DELETE /aim/v06/cluster/workers/{node_id}` — remove membership immediately.
- `POST /aim/v06/cluster/workers/{node_id}/convert/{worker|solo|coordinator}` — remote role conversion.
- `POST /aim/v06/unit/mode/{solo|cluster}` — local mode conversion.
- `POST /aim/v06/unit/role/worker` — pair the local unit into another coordinator as Worker.
- `GET /aim/v06/unit/pairing-code` — local one-time operator pairing code.
- `GET /aim/v06/discovery` — public discovery descriptor; `approval_required=true`.
- `POST /aim/v06/pair` — one-time pairing transaction.

## Inference broker

- `POST /aim/v06/fabric/chat` — admin Playground broker.
- `GET /aim/v06/openai/v1/models` — limited interface/admin credential.
- `POST /aim/v06/openai/v1/chat/completions` — limited interface/admin credential; cluster execution is worker-only.

## Runtime / execution state

- `GET /aim/v05/runtimes` — coordinator runtime inventory. In Cluster mode, llama.cpp reports `management_tooling_ready=true` and `https_supported=true` for the central GGUF downloader/toolchain while `local_execution_allowed=false`, `execution_scope=approved-workers`, `execution_state=disabled-by-cluster-policy`, and `running=false`; this is the expected broker/storage state.
- `GET /aim/v05/node/compute` — worker compute inventory. `llama_worker.ready=true` with `state=idle-on-demand` means the worker backend is installed and healthy for dispatch even though no model-specific execution service is currently active. `llama_rpc.allowed_by_policy=false` describes the raw laboratory RPC service and does not disable worker inference; while that policy is disabled, `llama_rpc.endpoint` is `null` and secure sharding reports `secure_tunnel_behavior=ephemeral-loopback-only` instead of advertising a routable raw endpoint.
- `GET /aim/v05/node/activity` — live worker resource/activity snapshot. `active_inference_requests` counts currently executing inference calls; `active_jobs` remains the separate management-job queue.
- `GET /aim/v05/telemetry` — coordinator request telemetry. Cluster-mode secure-fabric requests populate `active_requests`, `recent_requests`, token totals and prompt/generation throughput from worker responses; raw RPC does not need to be enabled for these fields.
- `GET /aim/v40/node/inference-telemetry` — cluster-authenticated worker-owned inference ledger with active request/model/stage, prompt tokens consumed, output tokens generated, live/final tok/s, cumulative totals and bounded recent history. The worker samples only its loopback llama.cpp metrics endpoint.
- `GET /aim/v40/workers/token-telemetry` — administrator-only coordinator aggregation of all approved workers' token ledgers. Secure shard peers are marked as assisting; prompt/output tokens remain execution-leader-owned and are not double-counted.
  - Cluster traces begin before worker selection, so policy/routing/no-worker failures appear in recent request history with failure latency.
  - `telemetry.fabric.includes_local_compute=false` in Cluster mode and `true` in Solo mode; Cluster capacity never counts coordinator hardware that cannot execute inference.

## Worker compute

Cluster-authenticated worker routes:

- `GET /aim/v06/node/execution/status`
- `POST /aim/v06/node/execution/prepare`
- `POST /aim/v06/node/execution/chat`
- `POST /aim/v06/node/execution/stop`
- `POST /aim/v06/node/compute/llama-worker/{action}`
- `GET /aim/v05/node/activity`

Worker persistent model/app/interface mutation remains blocked.

## Artifact transport

- `GET /aim/v06/fabric/artifacts/{sha256}` — cluster authenticated; central GGUF artifact, content hash verified on worker.


## Raw llama.cpp RPC policy

Worker RPC management endpoints remain for isolated laboratory compatibility, but install/start/restart return HTTP 409 unless `AIM_ALLOW_UNSAFE_LLAMA_RPC=1` is explicitly configured. Commercial/default cluster inference uses an Approved + Online execution-leader worker per request and load-balances concurrent requests across workers.

### Privileged execution transport

Worker execution endpoints such as `POST /aim/v06/node/execution/prepare`, stop/cancel operations, backend lifecycle actions, and coordinator-managed runtime/model/app actions retain their existing HTTP authorization and workload-lease requirements. AIM OS 0.8.1 fails closed if the AIM Mesh asymmetric workload-lease signer/public key is unavailable; it does not downgrade execution dispatch to legacy administrator-key/HMAC leases. After validation, privileged helper work is dispatched over the local AF_UNIX broker rather than `sudo`. This is an internal transport change; no new network API or privilege-bypass endpoint is exposed.

## v32 Control Center appliance APIs

- `GET /aim/v32/launchers` — dynamic private-network launchers for supported coordinator-owned interfaces/agents.
- `GET /aim/v32/network` — aggregate coordinator/worker network inventory.
- `POST /aim/v32/network/{node_ref}/apply` — apply a staged transactional node network profile.
- `POST /aim/v32/network/{node_ref}/commit/{transaction_id}` — confirm a staged network change.
- `POST /aim/v32/network/{node_ref}/rollback/{transaction_id}` — immediately restore a staged network change.
- `GET /aim/v32/models/discover?category=...&search=...&limit=...` — GGUF-only Hugging Face discovery filtered by live AIM OS fit/performance policy.
- `GET /aim/v32/optimization` — current hardware/runtime optimization policy and live fit inventory.
- `POST /aim/v32/models/optimize` — produce or apply a recommended model/quant plan.

Worker network endpoints use `/aim/v32/node/network...` and remain cluster-authenticated; clients should use the coordinator aggregation/proxy API rather than addressing workers directly.

## v33 dual model catalog and client-key APIs

### `GET /aim/v32/models/discover`

The v32 endpoint remains stable and gains `runtime=llama_cpp|ollama`.

- `runtime=llama_cpp`: Hugging Face GGUF discovery and quantization fit.
- `runtime=ollama`: searches the public Ollama Library regardless of local runtime installation state and supplements results with locally installed Ollama models when the loopback API is healthy. Installing a selected Ollama model auto-converges the optional runtime. Only variants with a known size and a qualifying AIM OS hardware fit are returned.

Common query parameters: `search`, `category`, `limit`, `runtime`. Supported category values include `all`, `chat`, `coding`, `vision`, `reasoning`, `roleplay`, `agentic`, `embeddings`, `pentest`, and `unrestricted` (`uncensored` remains a compatibility alias). `pentest` and `unrestricted` use the same live compatibility/Auto Optimize path as every other category; category selection never bypasses model-fit admission.

Each returned model includes `runtime`, compatibility tier, recommended quant/variant, estimated required bytes, participating execution nodes, fit mode, estimated tokens/sec and execution engine. In Cluster mode an Ollama selection uses `aim-secure-gguf-bridge`; in Solo mode it may use `ollama-native`.

### `POST /aim/v32/models/optimize`

Accepts `runtime=llama_cpp|ollama`, optional exact `repo`, `category`, optional `quant`, and `apply`. An explicit model identity is never substituted with a similarly named model if the requested candidate does not fit. `apply=true` queues the chosen runtime's coordinator-owned pull.

### `GET /aim/v33/security/api-key`

Administrator-only safe status for the client-facing `AIM_INTERFACE_KEY`. The current secret is never returned. Response fields include `configured`, `fingerprint`, `length`, `persistent_path`, managed consumers and the external-client update boundary.

### `POST /aim/v33/security/api-key`

Administrator-only persistent client-key rotation. JSON body:

```json
{"api_key":"new-preferred-client-key","confirm_api_key":"new-preferred-client-key"}
```

The secret is transported to the root helper over bounded broker stdin and written atomically to `/etc/aim-mesh/aim.env`. AIM-managed Open WebUI, OpenClaw and Hermes are re-converged transactionally. A managed-consumer failure restores the previous key. Administrator and cluster credentials are not modified.

### `GET /aim/v05/overview` storage additions

`coordinator.storage` reports the filesystem backing `/var/lib/aim-os`: total, used, free and percent used. Worker inventory `activity.disk` reports a compact total/used/free/percent snapshot of the worker execution/cache filesystem.

### OpenAI-compatible model routing in v33

`GET /aim/v06/openai/v1/models` now includes installed models from both coordinator catalogs. An unambiguous model name keeps its bare ID. If the same name exists in both catalogs, AIM OS prefixes the IDs with `llama_cpp/` or `ollama/` to prevent silent cross-runtime routing.

`POST /aim/v06/openai/v1/chat/completions` resolves the requested model to its owning catalog and dispatches with that runtime. Advanced clients may send `aim_runtime` (or `runtime`) as `llama_cpp`/`ollama`; prefixed model IDs are also accepted. In Cluster mode the `ollama` runtime selection still executes the validated Ollama GGUF artifact through the AIM secure worker fabric.


## v41 Hardware Enablement API

Coordinator administrator routes:

- `GET /aim/v41/hardware` — aggregate local coordinator and approved worker hardware/convergence state. Worker telemetry failure is optional and does not mark an otherwise authenticated worker offline.
- `POST /aim/v41/hardware/{node_ref}/retry` — queue a maintenance convergence pass.
- `POST /aim/v41/hardware/{node_ref}/rescan` — invalidate cached inventory and queue a fresh pass.
- `POST /aim/v41/hardware/{node_ref}/pause` — pause automatic remediation while retaining inventory/status.
- `POST /aim/v41/hardware/{node_ref}/resume` — clear the pause marker and queue convergence.

Cluster-authenticated worker routes:

- `GET /aim/v41/node/hardware`
- `POST /aim/v41/node/hardware/{retry|rescan|pause|resume}`

All mutating endpoints return after the maintenance work is queued. Package/firmware/driver installation never runs on the HTTP request thread.


### Hardware enablement v41
`GET /aim/v41/hardware` and `GET /aim/v41/node/hardware` return convergence state, offline inventory, resolved desired packages/backends, signed-pack status, recent bounded maintenance receipts, and accelerator admission probes. `POST /aim/v41/hardware/{node_ref}/{retry|rescan|pause|resume}` and the equivalent node route queue or change the background maintenance plane; package installation never runs on the HTTP request thread.
