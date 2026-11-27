# AIM Mesh 0.15 changes required by AIM OS 0.8

The uploaded AIM Mesh 0.13 source was reviewed and evolved because several 0.13 behaviors conflicted with the commercial AIM-Nano architecture.

## Changed

1. **Coordinator fallback removed from planning** — no `coordinator-or-no-route` execution decision in Cluster policy.
2. **Explicit membership state machine** — Pending, Approved/Online, Offline, Removed Stale/Manual and reapproval after rediscovery.
3. **Secure device identity** — Ed25519 identity plus cluster-signed X.509 certificate.
4. **mTLS worker control** — coordinator authenticates to workers and workers require client certificates.
5. **Signed workload leases** — short-lived request-scoped authorization separate from long-lived cluster credentials.
6. **Secure model staging** — coordinator pushes content-addressed model artifacts over mTLS under an artifact lease.
7. **Stack/fabric intelligence** — classifies stack/high-speed/ordinary network interfaces and exports preferred paths to scheduling/UI.
8. **Role/mode metadata** — Solo/Coordinator/Worker information travels through registration/discovery/resource descriptors.
9. **Stale housekeeping** — Approved workers missing >24h become non-approved tombstones.
10. **Resource Intelligence policy** — only eligible Approved + Online compute members are considered; CPU workers may lead if valid.
11. **Adaptive model behavior** — coordinator-local automatic model activation disabled by default.
12. **Secure tunnel primitive** — optional mTLS/lease protected tunnel around loopback-only backend transports.

## Deliberately not claimed

- automatic quorum/election of a new coordinator;
- replicated AIM OS authoritative model/application/configuration state;
- non-IP stack support without a transport driver/plugin;
- zero-downtime recovery of an in-flight request across worker failure.

Those require additional state-replication and/or hardware-specific work and are listed in the action plan.
