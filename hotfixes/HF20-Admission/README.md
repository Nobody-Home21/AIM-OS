# AIM OS admission hotfix — HF20 source patch (HF18 baseline)

**Scope:** Coordinator admission scheduler and cleanup only. This is a source-level hotfix for the exact AIM OS 0.8.1 HF18 modules bundled in the user's uploaded archive. The previously discussed HF19 archive was not available for integration. The deployment script applies context-checked diff hunks to the *currently installed* modules and refuses mismatches. It never overwrites the enrollment state, identity, or worker services.

## Fixes

- Periodically refreshes authenticated, approved, online, non-draining worker telemetry while waiting for admission. Uses an initially eligible node-ID allowlist to avoid broadening authorization during a request.
- Re-evaluates worker capacity outside the reservation lock, preserving atomic in-process ownership.
- Prevents bypassing a busy capable worker with a weak idle worker while maintaining the existing advisory allocation fallback when *no* known worker has enough estimated capacity.
- Preserves request ownership through cancellation, release, and duplicate-request rejection.
- Adds explicit admission reasons (`all-workers-reserved`, `capable-workers-reserved`, `no-eligible-workers`) and structured timeout diagnostics; avoids logging request contents.
- Ensures reservation release runs in a shielded cleanup task, quarantining worker identities if their worker-side release cannot be proven.
- Adds admin-only `GET /aim/v06/cluster/admission` with queue ownership, waiters, last timeout, worker eligibility and memory estimates.

## Coordinator deployment

1. **Confirm no active inference or other compute jobs.** This hotfix **restarts the coordinator**. It does not drain in-flight requests for you.
2. Extract this ZIP directly on the coordinator into a private root-owned directory.
3. Run `sudo bash Apply-HF20-Coordinator.sh --check`. If the installed HF19 code has changed the relevant blocks, the check **must** fail closed; do not force it.
4. Run `sudo bash Apply-HF20-Coordinator.sh --apply` only after step 3 passes and the cluster is idle.
5. Confirm `systemctl is-active aim-mesh-coordinator.service`, then retry a single short Open WebUI prompt.
6. To inspect the queue: call `/aim/v06/cluster/admission` with the same authorized admin authentication used for other `/aim/v06/cluster` endpoints.

The script prints its backup directory and stores originals under `/var/lib/aim-os/hf20-admission-backups/`. To revert:

`sudo bash Apply-HF20-Coordinator.sh --rollback /var/lib/aim-os/hf20-admission-backups/<printed-folder>`

## Testing and limits

The target tests passed locally against the AIM Mesh 0.15.2 archive bundled with HF18: `59 passed`. The patch hunks applied exactly to the original HF18 modules and both modified files compiled. The live coordinator is not accessible from this environment, so actual HF19 compatibility, workload drain, HA state, physical execution, and end-to-end Open WebUI performance have **not** been established. The hotfix is not a claim that every possible 503 cause is solved: resource pressure, genuine contention, worker-side lease errors and non-admission runtime failures remain possible.

**Avoid** manually deleting reservations or enrollment credentials. Workers should stay enrolled. Root-permissive llama.cpp overrides are a separate security hardening concern, not changed by this coordinator hotfix.
