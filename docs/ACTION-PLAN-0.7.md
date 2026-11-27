# AIM-Nano action plan after AIM OS 0.8 / AIM Mesh 0.15

## Completed in this milestone

- Worker-only cluster execution invariant.
- Solo local execution.
- Any unit role-capable as Solo/Coordinator/Worker.
- Manual add/remove and approval-gated discovery.
- Immediate Offline scheduling exclusion.
- 24-hour stale removal and reapproval on rediscovery.
- Encrypted one-time-code peer pairing with no cross-device administrator-key transfer.
- mTLS per-device worker control.
- Signed short-lived workload leases.
- Encrypted content-addressed model staging.
- Stack-aware IP fabric discovery and path preference.
- Two-sided Solo -> Cluster conversion flow.
- Windows VM and native Linux deployment support.

## Next commercial milestones

### 1. Hardware root of trust
Bind AIM-Nano device identity to TPM 2.0/secure element; measured boot/attestation; certificate rotation/revocation; manufacturing identity provisioning.

### 2. Coordinator high availability
Replicate AIM OS authoritative state. For 3+ controller-capable units use a consensus protocol (for example RAFT-class semantics) with fencing/leases. For two-unit deployments require a witness or controlled/manual takeover to prevent split brain.

### 3. Native stack transport plugin
If AIM-Nano stack is PCIe/CXL/custom rather than IP, implement a plugin exposing connection, authenticated stream, throughput/latency and health primitives to AIM Mesh. Preserve the same membership/lease model.

### 4. Secure multi-worker single-request execution
Keep backend-specific raw transports behind AIM secure channels. Add signed execution-group manifests, per-request leases, cgroup/device isolation, topology-aware tensor/KV placement and failure cleanup.

### 5. Measured scheduler calibration
Persist per-model/per-quant worker benchmarks: prefill tok/s, generation tok/s, memory bandwidth, usable context, thermal throttling, power efficiency and fabric bandwidth/latency. Schedule from measured capability rather than heuristics alone.

### 6. Failure recovery
Worker fencing, orphan lease expiry, model-cache cleanup, request abort/retry policy and health-triggered rescheduling. Later add checkpoint-aware recovery for runtimes that support it.

### 7. Commercial update/rollback
Signed OTA bundles, A/B or transactional OS update, schema migration guards, cluster rolling upgrade compatibility matrix and automatic post-update health rollback.

### 8. Hardware qualification
Define certified Solo, Coordinator and Worker profiles and stack topologies; burn-in, thermal envelopes, power-loss tests, cable hot-plug tests and fault injection.
