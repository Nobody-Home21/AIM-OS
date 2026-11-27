# AIM OS 0.8 Symbiotic Stack Fabric

## One behavioral model

AIM OS and AIM Mesh deliberately share one role model:

- **Solo**: control + storage + compute are the same unit.
- **Cluster Coordinator**: control + storage + broker only.
- **Worker**: compute plane only.

A unit's physical links do not change its role. Stack/Ethernet/Wi-Fi links are candidate fabric paths selected by topology/resource policy.

## Stacked AIM-Nanos

For IP-capable stack links:

1. AIM Mesh detects the stack interface or reads `AIM_STACK_INTERFACES`.
2. Discovery advertises identity, role/mode, preferred fabric and stack capability.
3. An unknown unit appears Pending; it cannot execute.
4. Administrator approval uses the peer pairing code to create an AEAD-encrypted enrollment envelope; no coordinator administrator key is sent to the peer.
5. The peer enrolls, receives its cluster-signed certificate, and comes online over mTLS.
6. The coordinator validates the peer over mTLS before membership commit.
7. If the local unit was Solo and the first peer is approved, AIM OS transactionally converts local Solo -> Cluster Coordinator and peer -> Worker.
8. mTLS control, telemetry and content-addressed model staging prefer the stack link.
9. Scheduling uses only Approved + Online workers and ranks the best valid topology using hardware/resources/link properties.
10. If the stack path disappears but another secure IP path remains, traffic can move to that path without changing cluster ownership.

For a non-IP stack such as PCIe/CXL/custom high-speed interconnect, v0.14 exposes the architectural boundary but cannot operate that link without its hardware driver/transport plugin. Do not emulate it as Ethernet unless the hardware actually provides an IP interface.

## Request ownership

### Solo

`Client -> local AIM broker -> local runtime -> response`

### Cluster

`Client -> Coordinator broker -> Scheduler -> Approved Online Worker -> response -> Coordinator -> Client`

The coordinator never becomes a hidden compute fallback in Cluster mode.

## Secure workload control

- Per-device Ed25519 identity.
- Cluster-signed X.509 certificates.
- mTLS coordinator-to-worker calls.
- Short-lived Ed25519 workload leases.
- Lease binding: operation, source, target, request ID and claims.
- Content-addressed model staging into disposable worker caches.
- Removed/stale/offline nodes cannot be newly scheduled or issued valid staging/execution work.

## Membership lifecycle

`discovered -> pending -> approved/online -> offline -> removed_stale -> pending on rediscovery`

Offline exclusion is immediate. Default stale removal is 86,400 seconds.

## Role transitions

Role transitions are service transactions, not configuration labels. AIM OS stops forbidden services, applies role/mode state, validates expected services/endpoints and commits membership only after successful conversion.

The same software image is therefore usable across standalone AIM-Nano, stacked cluster controller and compute-worker products.
