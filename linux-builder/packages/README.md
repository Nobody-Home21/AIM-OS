# AIM OS package policy

The r38 Slim bootstrap is deliberately tiered. A failure in an unrelated driver,
diagnostic, Wi-Fi, or extended trust package must not suppress the AIM Control
Center.

- `slim-core.txt`: **control-plane critical** runtime. This is the only local
  Debian package tier that can block initial AIM installation. It includes the
  exact Debian prerequisites used by the current AIM Linux installer plus the
  shell/core utilities that installer invokes (`bash`, `tar`, `runuser`/`setpriv`
  providers, Python/venv/pip, curl, CA certificates, sudo, iproute2, OpenSSL).
- `slim-management.txt`: independently convergent system management services
  (`kmod`, SSH, `systemd-resolved`).
- `slim-hardware.txt`: independently convergent full Debian amd64 kernel and
  hardware inspection utilities.
- `slim-wifi.txt`: Wi-Fi userspace.
- `slim-network-tools.txt`: offline DNS/network diagnostics (`dig`, `nslookup`,
  `host`, `drill`, ping/trace, `mtr`, `net-tools`, `tcpdump`, `netcat`) and NSS
  resolver integration.
- `slim-trust.txt`: extended offline TLS trust/CA, Debian archive keyring,
  GnuTLS/OpenSSL runtime, PKCS#11 trust modules, timezone data and
  `systemd-timesyncd`. The critical tier already carries `ca-certificates` and
  `openssl`; this tier adds diagnostics/runtime depth without becoming a portal
  blocker.
- `slim-wifi-firmware.txt`: broad automatic Wi-Fi firmware coverage.
- `slim-network-firmware.txt`: broad wired/server NIC firmware coverage.
- `slim-network-firmware-modern.txt`: Debian 13+ Intel Ethernet and Marvell
  Prestera additions.
- `network-driver-modules-amd64.list`: physical, USB, server, cloud, VMware,
  VirtualBox, KVM, Hyper-V and Xen module reprobe contract.
- `slim-network-drivers-optional.txt`: DKMS/vendor fallback drivers carried
  offline but not blindly installed because they can conflict with in-kernel
  drivers.
- `slim-license-gated-firmware.txt`: firmware carried offline but never
  auto-installed. `firmware-ipw2x00` requires explicit Intel license acceptance.
- `slim-microcode.txt`: both CPU-vendor packages are carried; only the detected
  vendor is installed.
- `on-demand.txt`: non-network hardware/service packages deferred from the base.

Automatically installable network firmware is also copied to ISO `/firmware` so
Debian Installer can load it before the target system exists. License-gated
firmware is staged separately under `/aimos/license-gated-firmware`.

## First-boot convergence

`install-slim-base.sh` installs each package tier independently, repairs a broken
dpkg state and retries once. `slim-core.txt` is hard-gated. All other tiers are
recorded as pending and retried by `aim-os-update` without blocking the embedded
AIM release. The local repository is retained until every baseline tier verifies.

The builder also creates `/aimos/wheelhouse`, a target-Python wheelhouse for the
AIM Mesh dependency closure. It is generated using the exact Debian target
Python and is proven with a `PIP_NO_INDEX=1` installation/import smoke test before
the ISO can be emitted. First boot therefore does not depend on PyPI, DNS, CA
repair or Internet TLS to create the Control Center.

APT network sources still begin on HTTP transport with Debian archive Release
signature verification pinned to `debian-archive-keyring`; `aim-os-trust-repair`
promotes them to HTTPS only after system CA and hostname verification succeeds.
TLS peer verification is never disabled.

## AIM Linux installer command classification (r38)

The AIM release preflight no longer treats every `command -v` probe as a hard
OS prerequisite.  It classifies installer commands into three groups:

1. **Hard prerequisites** - unconditional fail-closed guards and commands in the
   installer's `prereqs_ready()` contract.  Their Debian providers must be in
   `slim-core.txt`; an unknown hard command fails the ISO build.
2. **Base platform commands** - Debian/systemd contracts such as `apt-get`,
   `dpkg-query`, and `systemctl`.  These are validated as platform assumptions
   rather than optional application packages.
3. **Optional feature probes** - conditional capability detection such as
   `ollama`, `ufw`, `firewall-cmd`, `dnf`, and `hostname`.  These do not enlarge
   the control-plane critical tier and cannot block ISO creation merely because
   the optional feature is absent.

This keeps the preflight fail-closed for genuine new AIM installer dependencies
without forcing optional AI runtimes or firewall front ends into the base OS.

## r38 baseline administration / virtualization tools

The installed Slim baseline now also includes `git`, `nano`, the Debian `ssh` client/server metapackage, `open-vm-tools`, and `linux-headers-amd64`. `net-tools` remains part of the network-tools tier. `linux-headers-amd64` is used instead of expanding `linux-headers-$(uname -r)` on the WSL build host; Debian resolves the exact target-kernel header package as a dependency of the target amd64 header metapackage.
