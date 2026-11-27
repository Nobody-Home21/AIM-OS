# AIM OS 0.6.0 — Worker-Only Compute Fabric

## Non-negotiable invariants

1. Cluster Coordinator owns authentication, model storage, scheduling, interface/agent brokerage and policy; it does not execute model inference.
2. Only **Approved + Online** workers are scheduling candidates. Pending, Offline, Removed and Stale units are never candidates.
3. Discovery is informational. Admission always requires operator approval.
4. Stale approved membership expires after 24 hours without a successful worker report. Rediscovery never restores approval.
5. Solo is the only mode in which coordinator and compute roles share one unit.
6. The first successfully admitted peer converts Solo → Cluster Coordinator and peer → Worker transactionally.
7. Central model storage is authoritative; worker model cache is disposable and content-hash verified.
8. No cluster inference request may silently fall back to the coordinator.

## Membership lifecycle

```text
Discovered -> Pending -> Approved/Online -> Offline -> Removed Stale
                  ^                              |             |
                  |                              |             v
                  +------ explicit approval <---+----- Rediscovered/Pending

Manual Add -> Validate identity/health -> Approved/Online
Manual Remove -> Removed Manual -> Rediscovered/Pending
```

Offline exclusion occurs immediately after a failed probe. The 24-hour timer is membership housekeeping, not the inference health threshold.

## Role transaction

First peer admission:

```text
validate/pair peer
  -> wait for authenticated Worker health
  -> prepare coordinator role transaction
  -> disable local inference services
  -> commit coordinator=Cluster + peer=Approved Worker
  -> persist transaction
```

If a transition cannot commit, AIM OS records failure/rollback state and does not make the peer workload eligible.

## Request path

```text
Interface/Agent -> AIM Broker -> Scheduler -> Worker execution leader
                                         -> optional LAB-ONLY raw RPC peers (disabled by default)
Worker stream/result -> AIM Broker -> Client
```

## Dynamic context

AIM OS does not impose a fixed request-token or generation-token ceiling. GGUF advertised context metadata and the coordinator's byte-based prompt estimate are informational only and cannot reject a request. The selected worker starts llama.cpp with model-native `--ctx-size 0`, host/device automatic fitting, a one-token AIM OS fit floor, unlimited default prediction, and one execution slot so the entire fitted context is available to the request.

After the model is live, AIM OS asks that exact llama.cpp instance to render/tokenize the chat request through `/v1/chat/completions/input_tokens`. The exact token count and the worker's actual allocated `n_ctx` are the admission authority. A request is rejected for context only when the rendered prompt consumes the available runtime context and therefore leaves no room to generate. If the token-count probe is unavailable, AIM OS does not substitute the old estimate as a rejection gate; llama.cpp makes the final fit decision.

`max_tokens`/`max_completion_tokens`, when supplied by a client, are treated only as caller-requested ceilings. They are never converted into a minimum context reservation. If an explicit caller ceiling is larger than the exact remaining runtime context, AIM OS reduces it to that real remaining capacity instead of rejecting the request.

## Security note

The cluster broker uses separate admin/cluster/interface credentials. Worker artifact transport uses a short-lived coordinator-signed lease tied to current Approved + Online membership and verifies SHA-256 after staging. The current llama.cpp RPC backend must remain on a trusted isolated compute network; it is an execution backend, not AIM-Nano's desired long-term commercial trust boundary.


## Commercial RPC security boundary

AIM-Nano commercial/default mode does not start `ggml-rpc-server`. One Approved + Online worker is the execution leader for each inference request, and the scheduler distributes concurrent requests across workers. Raw llama.cpp RPC sharding is available only as an explicit laboratory compatibility mode (`AIM_ALLOW_UNSAFE_LLAMA_RPC=1` on all participating units). Production single-request multi-worker aggregation is reserved for AIM Compute Transport with device identity, mTLS, authorization, leases and isolation.
