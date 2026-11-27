# AIM OS 0.5.7 - Windows worker validation hardening

0.5.6 could report only `worker compute-plane validation failed` even when provisioning succeeded.
The verifier also hard-coded `192.168.56.11` and reused the coordinator admin key for worker API validation.

0.5.7 changes the contract:

- `AIM_CLUSTER_KEY` is explicitly persisted by the Windows VM provisioner.
- Worker validation runs under `sudo` and reads the cluster credential locally.
- The cluster credential is never printed or returned to the Windows host.
- `AIM_ADVERTISE_HOST` and `AIM_COMPUTE_BIND` are validated dynamically rather than against `.11`.
- Every invariant prints `AIM_OS_V057_WORKER_CHECK_OK` or a named `AIM_OS_V057_WORKER_CHECK_FAILED` message.
- API HTTP status and response bodies are shown on failures.
- Coordinator admin auth and worker cluster auth are treated as separate concepts even though the Windows developer lab currently seeds both from `AIM-WINDOWS-VM-LAB`.
