# AIM OS 0.8 / AIM Mesh 0.15 architecture

```text
Applications / Open WebUI / Agents
              |
        AIM OS Broker
              |
     policy + admission
              |
        AIM Mesh Fabric
   identity / membership / HA
    leases / topology / trust
              |
      Approved + Online workers
        execute the request
```

## Roles

- Solo: control/storage + local compute on one physical unit.
- Cluster Coordinator: broker/storage/policy only; no inference.
- Worker: compute-only, disposable model cache, standby-eligible.

## Transport

Stack is a topology/transport attribute. IP-capable AIM stack links are preferred automatically. Non-IP PCIe/CXL/custom transports implement `aim.stack.transport.v1` and do not alter role semantics.

## Commercial control plane

AIM Mesh 0.15 adds hardware-trust evidence, quorum/fencing, signed replicated journal, measured scheduling profiles, workload recovery, OTA verification, qualification and stack plugin contracts. AIM OS 0.8 consumes those primitives and exposes HA replicas, measured scheduling, failover promotion and commercial operations.


## Hardware maintenance plane (v41)

```text
Offline sysfs/OS inventory
          |
          v
Hardware desired-state resolver <---- signed local hardware packs
          |                         \--- configured trusted repositories
          v
low-priority maintenance converger
  | wait-network / wait-lock / wait-idle
  |
  +--> firmware + microcode + drivers/toolchains
  +--> transactional llama.cpp accelerator backend
          |
          v
functional verification ----fail----> retain current CPU/runtime capability
          | pass
          v
verified accelerator scheduling admission
```

The maintenance plane is intentionally outside control/compute request critical paths. It persists convergence state and retries, but AIM OS boot and available compute are never contingent on remediation success.


### Hardware maintenance plane v41
The hardware plane is a root-owned low-priority systemd oneshot/timer independent of control and compute service admission. It uses offline inventory as source facts, a persisted desired/convergence model, trusted repository/signed-pack resolution, and verified capability promotion. Hardware absence or remediation failure may reduce advertised acceleration but is not a dependency of AIM OS availability.
