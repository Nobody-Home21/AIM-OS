# AIM OS 0.8.1 v41 Hardware Enablement Plane

v41 adds an independent hardware-maintenance plane. Hardware discovery is offline-first and never participates in AIM OS service admission. Missing Internet access, a busy package manager, missing firmware, an unavailable GPU repository, Secure Boot intervention, or a pending reboot can reduce acceleration but cannot prevent AIM Mesh, the Control Center, networking, enrollment, model management, or already-available compute from operating.

## Runtime components

- `/usr/local/lib/aim-os/hardware_converger_v41.py` — root maintenance reconciler.
- `aim-os-hardware-converger.service` — low-priority oneshot (`Nice=10`, idle I/O, low CPU/IO weights).
- `aim-os-hardware-converger.timer` — boot-delayed three-minute retry with randomized delay.
- `/etc/udev/rules.d/99-aim-os-hardware-converger.rules` — PCI/DRM/USB hotplug kick; the udev path only requests the systemd oneshot.
- `/usr/local/share/aim-os/hardware-enablement-catalog-v01.json` — shipped policy/capability contract.

The service is deliberately not ordered after `network-online.target`. It inventories immediately whether or not a network exists and persists a deferred convergence state when external packages are needed.

## Persistent state

`/var/lib/aim-os/hardware/` contains:

- `inventory-v01.json` — physical/virtual hardware facts and a hardware fingerprint.
- `desired-v01.json` — resolved package/backend plan.
- `convergence-v01.json` — current background state, network/repository state, package deficits, accelerator verification and reboot requirement.
- `receipts/` — bounded operation receipts for package/runtime attempts.
- `paused` — operator pause marker.

The state directory is root-owned and group-readable by `aimmesh`; mutation remains broker/root-only.

## Discovery

Discovery uses sysfs and local operating-system data first. It records CPU vendor/model/features, loaded microcode and installed microcode package state, topology, memory, DMI/board/BIOS facts, Secure Boot state, PCI identity/subsystem identity/IOMMU group/modalias/driver binding and locally resolvable module candidates, GPU vendor/runtime/VRAM, network controllers plus live interface/link/speed state, storage controllers plus block-device capacity/filesystem/mount metadata, USB devices, processing accelerators/NPUs, firmware-load failures, kernel and distribution information.

No Internet access is required to produce inventory or desired state.

## Dependency resolution

The resolver supports apt/dpkg and dnf/rpm families and selects only packages visible in configured trusted repositories or a verified offline pack. It covers:

- hardware inspection utilities;
- Intel/AMD CPU microcode on physical hosts;
- distribution firmware packages;
- matching distribution kernel-extra modules when network/storage devices are unbound;
- native build prerequisites needed to rebuild an AIM llama.cpp accelerator backend;
- NVIDIA driver/kernel prerequisites and CUDA toolchain;
- AMD ROCm/HIP when available, otherwise Vulkan compute fallback;
- Intel oneAPI/SYCL when available, otherwise Level Zero/OpenCL/Vulkan fallback.

The engine never downloads arbitrary binaries or uses `curl | sh`. Repository policy remains the operating system/operator's trust boundary. Official vendor repositories can therefore be enabled by an administrator or supplied through the signed offline-pack mechanism without teaching AIM OS to trust mutable third-party bootstrap scripts.

## Connectivity behavior

The maintenance plane does not use a generic public ping target. It checks local link state, default route, DNS for configured repository hosts, and HTTP(S) reachability of configured apt/dnf repositories. A disconnected machine enters a waiting state and the timer retries without blocking other AIM OS planes.

Signed offline packs are preferred for the requirements they cover; a mixed plan can install verified local packages and still resolve remaining requirements from a reachable configured repository. Pack verification is cached by source size/mtime so a multi-gigabyte pack is not rehashed every three minutes.

## Offline hardware packs

Place a pack in `/var/lib/aim-os/hardware-packs/inbox`. A pack must use schema `aim-hardware-pack-v01` and contain:

- `manifest.json` with `pack_id`, host compatibility (`package_managers`, `architectures`, `os_ids`, optional `os_versions`), a complete `files` list, and native `packages` entries;
- `manifest.sig`, an OpenSSL SHA-256 signature over `manifest.json`;
- every payload listed by path, SHA-256 and size in the manifest;
- native `.deb` or `.rpm` packages referenced by `manifest.packages`.

Install the corresponding public verification key at `/etc/aim-os/hardware-pack-trust.pem`. The verifier rejects unsafe paths, symlinks/hardlinks/devices/FIFOs, unmanifested payloads, incompatible OS/architecture/package-manager targets, an absent trust key, a bad signature, missing files, hash mismatches or size mismatches. It extracts only the root manifest/signature before signature verification; package payloads are extracted only after that trust gate. Verified content is copied into `/var/cache/aim-os/hardware-packs/<pack-id>` before use.

## Convergence states

Typical states are:

- `waiting-aim-role`
- `queued`
- `scanning`
- `planned`
- `resolving`
- `verifying`
- `paused`
- `waiting-idle`
- `waiting-package-manager`
- `waiting-network`
- `waiting-repository`
- `installing`
- `waiting-reboot`
- `degraded-accelerator`
- `failed-retryable`
- `complete`

A waiting/degraded state is hardware telemetry, not an AIM OS boot failure.

## Compute backend activation

The managed llama.cpp builder supports explicit `cpu`, `cuda`, `hip`, `vulkan` and `sycl` backends. Hardware convergence requests an exact backend by `AIM_LLAMA_ACCELERATOR_BACKEND`; manual helper rebuilds auto-select only when a matching physical PCI vendor and local toolchain are present.

A runtime transition is deferred whenever compute is active or the operating-system package manager is busy. The existing transactional llama.cpp build/swap protects the previous working runtime if a new accelerator build fails.

Cluster coordinators remain management-only and are never counted as execution capacity. Workers and Solo coordinators can receive accelerator admission.

## Accelerator admission gate

Physical GPU detection alone never adds VRAM to AIM scheduling. An execution node is accelerator-ready only when all applicable gates pass:

1. matching PCI device is present;
2. kernel driver is bound and a bounded vendor userspace probe succeeds (`nvidia-smi`, AMD ROCm/SMI, Intel SYCL, or Vulkan as applicable);
3. supported compute backend/toolchain is present;
4. managed llama.cpp provenance reports that backend;
5. backend library artifacts exist in the activated managed build;
6. AIM's activated `llama-server --list-devices` enumerates the backend successfully;
7. the node has an execution-eligible role.

Until then the node stays available with its verified CPU capability. PCI processing accelerators/NPUs are inventoried and driver gaps can be remediated, but v41 deliberately withholds them from inference scheduling because no AIM llama.cpp NPU backend is certified in this release.

## Reboot and Secure Boot

AIM OS never disables Secure Boot and never auto-reboots a node for hardware enablement. If a signed module/MOK action or reboot is required, convergence reports it and retains current usable capabilities. The operator can reboot during a suitable maintenance window.

## Control Center and API

The Hardware page aggregates coordinator and worker hardware state, package/repository status, firmware failures, verified offline packs, accelerator backend, driver/runtime verification, and scheduler admission. Actions are asynchronous:

- Rescan Hardware
- Retry Now
- Pause Auto Enablement
- Resume Auto Enablement
- View Installation Plan
- View Logs (bounded recent maintenance receipts)

The UI/API request path never performs package installation directly; it records/queues the maintenance oneshot and returns.


## Trusted repository policy

AIM OS does not silently add vendor repositories and does not execute mutable vendor bootstrap scripts. The resolver uses packages already installed, package metadata from repositories/mirrors the operator or base image has configured, or an AIM-signed offline hardware pack. If a required NVIDIA, ROCm, or Intel package family is not present in those trust sources, the node reports `waiting-repository` and continues serving its already-verified capabilities.
