# Native Linux quick start — AIM OS 0.8.1

The Universal bundle includes the qualified AIM Mesh v0.15.2 payload. `--aim-mesh-source` may point to the canonical 0.15.2 ZIP at another path. Non-canonical development sources additionally require `--allow-development-mesh-source` and must satisfy the full AIM OS 0.8.1 compatibility manifest/checksum contract.

## Solo appliance — control + storage + local compute

```bash
sudo ./installers/linux/Install-AIMOS-0.8-Linux.sh --role solo
```

## Cluster coordinator — control + storage only

```bash
sudo ./installers/linux/Install-AIMOS-0.8-Linux.sh --role coordinator
```

Stage credentials in private root-readable files (preferred for installer use):

```bash
sudo sh -c 'umask 077; aim-os-key admin > /run/aim-admin.key; aim-os-key cluster > /run/aim-cluster.key'
sudo stat -c '%a %U:%G %n' /run/aim-admin.key /run/aim-cluster.key
```

The file inputs must be regular non-symlink files with no group/other permission bits. Direct `--join-key`, `--admin-key`, `--cluster-key`, and `--interface-key` remain supported for compatibility, but the file forms avoid placing long-lived credentials in the installer process argument vector.

Open:

```text
http://COORDINATOR_IP:7800/control
```

Cluster coordinator inference is intentionally disabled. Runtime/model/application ownership remains central while inference is scheduled only onto approved online compute workers.

## Worker — compute plane

```bash
sudo ./installers/linux/Install-AIMOS-0.8-Linux.sh \
  --role worker \
  --coordinator http://COORDINATOR_IP:7800 \
  --join-key-file /run/aim-admin.key \
  --cluster-key-file /run/aim-cluster.key
sudo rm -f /run/aim-admin.key /run/aim-cluster.key
```

During enrollment, the installer uses private header/token files so bearer credentials and the one-time fabric enrollment token are not exposed in child-process argument vectors. The worker receives an AIM Fabric device identity and mTLS certificate, advertises compute resources, and keeps model material only in disposable worker cache. Persistent runtime/model/application ownership is blocked on workers.

## Firewall policy

The native installer **does not modify UFW/firewalld by default**. Allow only the networks that actually need access:

- coordinator/solo: TCP 7800 from intended administrators and cluster members;
- worker: TCP 7811 from the coordinator/private fabric;
- worker: TCP 7844 from the private fabric when secure multi-worker tunnels are used;
- raw llama.cpp RPC TCP 50052 is not an inbound production requirement and must not be exposed in commercial/default mode.

If you explicitly want the installer to add UFW/firewalld rules, append `--configure-firewall`.

## Verify

Coordinator/solo:

```bash
sudo ./installers/linux/Test-AIMOS-0.8-Linux.sh coordinator
```

Worker:

```bash
sudo ./installers/linux/Test-AIMOS-0.8-Linux.sh worker
```

Any unit:

```bash
aim-os-status
```
