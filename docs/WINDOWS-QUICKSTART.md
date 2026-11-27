# Windows Quick Start — AIM OS 0.8.1 Universal

AIM OS Universal uses two separate directories:

1. **Installer source** — the extracted `AIM-OS-0.8.1-mTLS-Identity-Recovery-Universal` release.
2. **Vagrant target** — the existing Developer Preview `windows` directory that contains `Vagrantfile`.

## Preferred working-directory workflow

```powershell
Set-Location "C:\path\to\AIM-OS-Developer-Preview\windows"
Test-Path .\Vagrantfile
```

The second command must return `True`. Then run the installer from the extracted 0.8.1 release:

```powershell
& "C:\path\to\AIM-OS-0.8.1-mTLS-Identity-Recovery-Universal\Install-Windows.ps1" `
  -RepairNow
```

The package launcher uses the current directory only when `Vagrantfile` exists there.

## Explicit target workflow

From the Universal package root:

```powershell
.\Install-Windows.ps1 `
  -TargetWindowsDirectory "C:\path\to\AIM-OS-Developer-Preview\windows" `
  -RepairNow
```

The installer performs a host-side release fingerprint preflight before it stages or provisions either VM. Do not run an older copy of the repair script directly from the target directory after upgrading the release package.

## What the upgrade does

- starts coordinator/worker VMs when required;
- deploys the sealed AIM OS 0.8.1 shared core and qualified AIM Mesh v0.15.2 payload;
- configures the coordinator as Cluster control + storage with coordinator-local inference disabled;
- configures the worker as compute-only and explicitly admits it to the secure fabric;
- preserves the commercial default that raw llama.cpp RPC is disabled;
- validates central model/application ownership, worker-only inference, mTLS identity, signed workload leases, and hardened systemd service policy;
- leaves the Control Center at `http://192.168.56.10:7800/control` in the standard VM lab.

After installing Open WebUI from Control Center, the standard VM lab hosts it on the coordinator at `http://192.168.56.10:8080`.

## Cluster lab invariant

The Vagrant coordinator is a Cluster Coordinator and does not execute inference locally. The provisioned worker is an approved compute worker. llama.cpp execution is worker-only and on-demand; raw network RPC remains disabled by policy.

### Repair logs

Each repair stores complete coordinator and worker provisioning output in `<Vagrant target>\.aim-os-repair-logs\vagrant-provision-<unit>-<timestamp>.log`; the configured administrator key is redacted from the persisted/echoed stream. If a guest provision step fails, the repair also prints recent systemd/journal diagnostics automatically. On an already-prepared guest, both the outer provisioner and nested AIM Mesh bootstrap avoid APT when the complete prerequisite set is already installed. Before the legacy Developer Preview provisioner runs, its literal `apt-get` call sites are hardened to use the scoped `/usr/local/sbin/aim-os-apt-get-guard-v10`, so `sudo` secure-path and absolute `/usr/bin/apt-get` calls cannot bypass the prerequisite check. The system APT binary is not replaced. If `dpkg --audit` reports an unrelated pending package (including bootloader configuration), AIM OS reports it but does not run `dpkg --configure -a` or alter GRUB devices. Missing AIM dependencies still require a healthy host package manager.

## Vagrant SSH negotiation recovery

The repair wrapper probes the SSH endpoint reported by `vagrant ssh-config` for a real `SSH-` server banner before asking Vagrant to authenticate. Short delays receive bounded retries. If the worker remains stuck before server-version negotiation, the repair performs a normal `vagrant reload worker --no-provision`; if that does not recover the compute-only worker, one worker-only forced power cycle is allowed and the VM is started again with `--no-provision`. The coordinator is never force-cycled automatically. No VM is destroyed, and transport recovery never runs an AIM OS provisioner. If recovery still fails, inspect `.aim-os-repair-logs\vagrant-provision-<machine>-<timestamp>.log`, which includes Vagrant state, ssh-config, guest-22 forwarding and the direct banner probe. Guest provisioner failures are not retried as transport faults.

### Worker error: `sudo: The "no new privileges" flag is set`

v25 validation no longer carries the configured administrator credential in the Vagrant validation command; the validator reads it inside the guest and supplies authenticated curl headers through mode-`0600` temporary files. Existing V8 enrollment patches are migrated to the V9 private-header form during repair.

Upgrade with v15 or later for in-place legacy-unit reconciliation. Do **not** disable `NoNewPrivileges` on `aim-mesh-agent.service`. v14 replaces service-internal sudo with `aim-os-privileged-broker.service` over a local UNIX socket and removes the obsolete `aimmesh` sudoers rule. After repair, `vagrant ssh worker -c "systemctl is-active aim-os-privileged-broker.service"` should print `active`.
## Sealed shared-core repair source (v16)

The Windows installer now stages `aim-os/payload/aim-os-shared-core-v08.zip` into the existing Vagrant project and verifies that host-side copy before repair. The guest provisioner extracts and fingerprint-checks that sealed payload at runtime; `/vagrant/aim-os-v05` remains for compatibility/rollback visibility but is not trusted as the privileged patch/helper source. Always launch the upgrade from the extracted release `Install-Windows.ps1 -RepairNow` so the sealed payload is staged before provisioning.


## Authoritative Vagrant release transport (v17)

The Developer Preview can mount a separate host folder over `/vagrant/aim-os`, hiding the project-root `aim-os` directory inside the guest. v35 stages the authoritative repair archives under `<Vagrant target>\.aim-os-release\0.8.1\<revision>\payload`; the guest sees this at `/vagrant/.aim-os-release/0.8.1/<revision>/payload`. The historical unversioned transport remains only an exact-hash compatibility fallback. Always invoke the extracted release's `Install-Windows.ps1 -RepairNow` rather than running an older staged repair script directly. The installer verifies the host copies, and guest provisioning verifies both archive hashes before package installation or privileged repair.
### v18 namespace-path repair

If a v17 repair reports `status=226/NAMESPACE` with `Failed to set up mount namespacing: ... /var/cache/aim-os: No such file or directory`, upgrade with v18. v18 creates the required AIM OS state/cache roots before the hardened coordinator, worker, and HA units are activated. Do not remove `NoNewPrivileges=true` or the systemd sandbox directives as a workaround.



## Revision-scoped release transport (v35)

Before any VM provisioning, the repair wrapper reads the staged provisioner's `PACKAGING_REVISION` and release SHA-256 constants, then verifies the revision-scoped, generic compatibility, and nested compatibility payload roots. It accepts only one coherent AIM Mesh/shared-core pair matching both expected hashes and repairs the revision-scoped root atomically from that exact pair when needed. If no coherent pair exists, repair stops on the Windows host before Vagrant starts and prints every candidate hash.

After coordinator provisioning, repair reads the coordinator's current `AIM_ADVERTISE_HOST`, stages it into the selected revision transport, and worker provisioning uses that value instead of blindly reverting to the Developer Preview `192.168.56.10` default. The final coordinator-to-worker mTLS self-test likewise targets the worker's current advertised IPv4 address.
