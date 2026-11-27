# AIM OS 0.8 / AIM Mesh 0.15 Commercial Symbiotic Fabric

## Symbiotic split

AIM OS owns product policy, authoritative models/apps, user interfaces, role transactions, request brokerage and scheduling policy. AIM Mesh owns device identity, approval membership, health, certificates, mTLS links, workload leases, quorum state, topology and transport plugins.

Both layers share the same invariants: discovery is not admission; offline nodes never execute; stale nodes require reapproval; cluster coordinators never infer; and role changes are explicit transactions.

## High availability

The coordinator continuously replicates critical AIM Mesh metadata plus AIM OS model/catalog metadata to selected Approved+Online standby workers. Model bytes are staged into content-addressed worker cache. Replica state remains inert until a quorum-elected standby owns a valid leader lease.

`aim-os-ha-supervisor.service` runs on all units. It is dormant unless worker cluster mode and automatic failover are enabled. On coordinator failure it waits the failover grace interval, requires a replica, confirms the old leader lease expired, starts an AIM Mesh election, and invokes privileged promotion only when elected.

The promotion helper restores replicated state/models, validates the election lease and converts the worker to Cluster Coordinator. Two-node clusters without a witness cannot auto-promote. AIM Mesh 0.15 includes an independent HTTPS witness service; it must run in a separate failure domain and uses its own quorum token.

## Measured scheduling

AIM Mesh stores per-node/model measurements for prompt/gen tok/s, context, memory/fabric bandwidth, latency, power, temperature, throttling and success rate. AIM OS combines those measurements with resource capacity for worker selection. Cold-start uses capacity; measured data gains weight as samples accumulate.

## Recovery

Each cluster request enters the Mesh recovery ledger with worker, lease expiry and retry boundary. Non-streaming requests can be retried before response/first-token commitment. Worker loss marks active records so scheduler/failover code has explicit workload state.

## OTA

OTA artifacts use Ed25519-signed manifests and content hash/size verification before staging. Production devices verify with an externally provisioned `AIM_OTA_RELEASE_PUBLIC_KEY`; the release private key remains off-appliance and device-side release signing is disabled by default. If RAUC is present, `.raucb` installation delegates to RAUC for the production A/B slot transaction. Otherwise AIM OS reports that the artifact is verified/staged but the platform boot-slot installer is unavailable.

## Qualification

Safe tests cover software/hardware inventory, disk/network/thermal visibility and deterministic CPU/memory calibration. The destructive plan covers stack hot-plug, power loss, thermal soak, cable fault, accelerator reset, quorum failover, A/B rollback and TPM quote verification on production hardware.
