#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
# Source archives may lose execute bits when extracted on Windows. These files
# are read by explicit bash/python3 invocations or chmodded on the target ISO.
fail(){ echo "SELFTEST FAIL: $*" >&2; exit 1; }

while IFS= read -r f; do bash -n "$f" || fail "shell syntax: $f"; done < <(find . -type f -name '*.sh' -print | sort)

for f in packages/*.txt required-target-packages.txt; do
  while IFS= read -r raw || [[ -n "$raw" ]]; do
    line="${raw%%#*}"; line="$(printf '%s' "$line" | awk '{$1=$1; print}')"
    [[ -z "$line" || "$line" =~ ^[a-z0-9][a-z0-9+.-]*$ ]] || fail "invalid package name '$line' in $f"
  done < "$f"
done

python3 - "$ROOT" <<'PY_HEADLESS'
from pathlib import Path
import sys
root=Path(sys.argv[1]);sys.path.insert(0,str(root/'tools'))
from headless_policy import validate
names=[line.split('#',1)[0].strip() for path in (root/'packages').glob('*.txt') for line in path.read_text().splitlines()]
validate(names, 'explicit package manifests')
PY_HEADLESS

if grep -Eq 'systemctl enable( --now)? aim-os-update\.timer' installer/late.sh; then fail 'late installer enables update timer before AIM convergence'; fi
grep -q 'systemctl enable --now aim-os-update.timer' installer/aim-os-firstboot.sh || fail 'firstboot does not enable update timer after success'
grep -q '^PubkeyAuthentication yes$' installer/99-aim-os-headless.conf.in || fail 'SSH template does not preserve public-key authentication'
grep -q '^PasswordAuthentication yes$' installer/99-aim-os-headless.conf.in || fail 'unconfigured setup must offer root password authentication'
grep -q '^PermitRootLogin yes$' installer/99-aim-os-headless.conf.in || fail 'unconfigured setup must permit root password authentication'
grep -q '^AuthenticationMethods any$' installer/99-aim-os-headless.conf.in || fail 'unconfigured setup must immediately offer password or key'
grep -q '^ROLE="auto"$' build-aimos-iso.sh || fail 'builder is not role-neutral'
grep -q -- '--role was removed in r44' build-aimos-iso.sh || fail 'legacy role selection is not rejected precisely'
! grep -q '^ALLOW_ROOT_PASSWORD_SSH=' build-aimos-iso.sh || fail 'legacy SSH build-role override remains'
grep -q 'ROOT_PASSWORD_SSH_EFFECTIVE=1' build-aimos-iso.sh || fail 'universal bootstrap SSH policy is not recorded'
grep -q 'Refusing to build the universal ISO with the default appliance password' build-aimos-iso.sh || fail 'universal image does not reject the default appliance password'
grep -q 'IMAGE_ROLE=.*auto' installer/aim-os-firstboot.sh || fail 'firstboot does not consume role=auto media'
grep -q 'bootstrap-admin.key' installer/late.sh || fail 'per-install administrator bootstrap key is not staged during Debian install'
grep -q '90-aim-os-admin-bootstrap.issue' installer/late.sh || fail 'administrator bootstrap key is not shown on the local getty login screen'
grep -Fq 'http://\\4:7800/control' installer/late.sh || fail 'bootstrap login screen does not use dynamic local IPv4 display'
grep -q 'admin-bootstrap-ensure' installer/aim-os-firstboot.sh || fail 'firstboot does not bind the staged bootstrap credential to AIM OS security lifecycle'
grep -q 'validate_sealed_shared_cores' tools/validate-aim-payload.py || fail 'sealed shared-core layout validation is missing from payload preflight'
! grep -q 'ROLE=solo' installer/aim-os-firstboot.sh || fail 'implicit Solo bootstrap remains'
grep -q 'waiting-for-explicit-node-role' installer/aim-os-firstboot.sh || fail 'missing unconfigured state'
grep -q 'requested-role' installer/aim-os-firstboot.sh || fail 'explicit role selection missing'
grep -q 'select-role.sh' installer/late.sh || fail 'installer role question missing'
[[ -f installer/aim-os-setup.sh && -f installer/role.templates ]] || fail 'role setup files missing'

grep -q 'state converging-aim-coordinator-ssh-policy' installer/aim-os-firstboot.sh || fail 'Coordinator first boot does not re-converge SSH policy after deferred role conversion'
grep -q 'root_password_login_enabled' installer/aim-os-firstboot.sh || fail 'Coordinator first boot does not verify effective root/password SSH'
grep -q 'password_login_usable' installer/aim-os-firstboot.sh || fail 'Coordinator first boot does not verify an unlocked root password for SSH'
grep -q 'root_key_login_enabled' installer/aim-os-firstboot.sh || fail 'Coordinator first boot does not verify public-key SSH remains enabled'
grep -q 'password_method_offered' installer/aim-os-firstboot.sh || fail 'Coordinator first boot does not verify password is offered at the first authentication stage'
grep -q 'authentication_methods.*any' installer/aim-os-firstboot.sh || fail 'Coordinator first boot does not verify AuthenticationMethods any'
grep -q 'global_password_authentication' installer/aim-os-firstboot.sh || fail 'Coordinator first boot does not verify the global key-only baseline'
! grep -q 'full-upgrade' installer/aim-os-firstboot.sh || fail 'firstboot contains full-upgrade'

grep -q '^d-i base-installer/install-recommends boolean false$' templates/preseed.cfg.in || fail 'recommends are not disabled'
grep -q '^d-i pkgsel/run_tasksel boolean false$' templates/preseed.cfg.in || fail 'tasksel is not disabled'
grep -q '^d-i netcfg/enable boolean false$' templates/preseed.cfg.in || fail 'installer networking is not disabled'
grep -q '^d-i hw-detect/load_firmware boolean true$' templates/preseed.cfg.in || fail 'installer firmware loading is not enabled'
! grep -q '^d-i hw-detect/firmware-lookup string never$' templates/preseed.cfg.in || fail 'installer firmware lookup is still forcibly disabled'
grep -q '^d-i preseed/early_command string /aimos/preseed-early.sh$' templates/preseed.cfg.in || fail 'preseed early hook missing'
grep -q '^d-i partman/early_command string /aimos/partman-early.sh$' templates/preseed.cfg.in || fail 'partman early hook missing'
grep -q '^d-i partman-auto/method string regular$' templates/preseed.cfg.in || fail 'regular partman method missing'
grep -q '^d-i partman-basicfilesystems/no_swap boolean false$' templates/preseed.cfg.in || fail 'no-swap answer must be false (continue, do not return to partition menu)'
! grep -q '^d-i partman-basicfilesystems/no_swap boolean true$' templates/preseed.cfg.in || fail 'inverted no-swap answer would loop back into partitioning'
grep -q '^d-i partman-auto/choose_recipe select aimos-root$' templates/preseed.cfg.in || fail 'custom partition recipe not selected'
! grep -q '^d-i partman-lvm/' templates/preseed.cfg.in || fail 'slim preseed still references LVM'
! grep -q '^d-i partman-md/' templates/preseed.cfg.in || fail 'slim preseed still references MD RAID'

grep -q ': > /var/lib/partman/loaded-extra' installer/preseed-early.sh || fail 'partman optional-extra suppression marker missing'
grep -q 'wipe_selected_disk_signatures' installer/partman-early.sh || fail 'target signature preclean function missing'
grep -q 'selected_has_aimroot' installer/partman-early.sh || fail 'AIMROOT reinstall detection missing'
grep -q 'best_aimroot' installer/partman-early.sh || fail 'existing AIMROOT target preference missing'
grep -q 'automatically entering full destructive firmware-aware reinstall' installer/partman-early.sh || fail 'automatic destructive reinstall transition missing'
grep -q 'automatic-destructive-reinstall' installer/partman-early.sh || fail 'automatic reinstall mode state missing'
grep -q 'wipefs -a -f "$pdev"' installer/partman-early.sh || fail 'child partition signature cleanup missing'
! grep -Rq 'aim.force_reinstall' installer/partman-early.sh templates || fail 'obsolete manual force-reinstall gate remains'
grep -q 'partman-auto/choose_recipe aimos-root' installer/partman-early.sh || fail 'partman hook does not select custom recipe'
grep -q 'r38 partman early hook complete' installer/partman-early.sh || fail 'r38 partman completion breadcrumb missing'

[[ -f installer/preseed-early.sh && -f installer/partman-early.sh ]] || fail 'installer hooks missing'
! grep -Rq 'file=/preseed.cfg' templates || fail 'boot templates incorrectly force file preseeding'
! grep -q 'firmware=never' templates/grub.cfg || fail 'GRUB still disables firmware lookup'
grep -q 'aim.hw_firmware=1' templates/grub.cfg || fail 'GRUB firmware-aware marker missing'
grep -q 'initrd-original.gz' templates/grub.cfg || fail 'GRUB compatibility entry missing original initrd'
grep -q 'AIM OS partitioner diagnostic' templates/grub.cfg || fail 'GRUB diagnostic partitioner entry missing'
grep -q 'DEBCONF_DEBUG=5' templates/grub.cfg || fail 'verbose partitioner diagnostic flag missing'
! grep -q 'Slim profile refuses a Debian source ISO larger than 1.5 GiB' build-aimos-iso.sh || fail 'obsolete size-based rejection present'
grep -q 'normalizing to official netinst so the final ISO stays small' build-aimos-iso.sh || fail 'automatic netinst normalization missing'
grep -q 'prepare_output_target' build-aimos-iso.sh || fail 'r41 output publication guard missing'
grep -q 'output artifact cannot be replaced' build-aimos-iso.sh || fail 'r41 locked output diagnostic missing'
grep -q '.aimos-output-write-probe' build-aimos-iso.sh || fail 'r41 output directory write probe missing'

version_file="$(cat VERSION 2>/dev/null || true)"
version_script="$(sed -n 's/^VERSION="\(.*\)"/\1/p' build-aimos-iso.sh | head -n1)"
[[ "$version_file" == 'v44-builder-34-adaptive-fabric-extensions-r49' && "$version_file" == "$version_script" ]] || fail "VERSION mismatch: file=$version_file script=$version_script"
[[ ! -e Build-AIMOS-ISO-Windows.ps1 ]] || fail 'nested Windows wrapper present in Linux payload'

markers="$(grep -o '@@[A-Z0-9_]*@@' installer/late.sh | sort -u | tr '\n' ' ')"
[[ "$markers" == *'@@AIM_ROLE@@'* && "$markers" == *'@@PROFILE@@'* && "$markers" == *'@@DEBIAN_MIRROR@@'* && "$markers" == *'@@DEBIAN_SUITE@@'* ]] || fail "unexpected late template marker set: $markers"

if grep -R -n -E '/dev/ttyS[0-9]|console=ttyS[0-9]|^SERIAL[[:space:]]' "$ROOT/installer" "$ROOT/templates/grub.cfg" "$ROOT/templates/isolinux.cfg" >/tmp/aim-r18-serial-find.$$ 2>/dev/null; then
  cat /tmp/aim-r18-serial-find.$$ >&2 || true; rm -f /tmp/aim-r18-serial-find.$$; fail 'serial tty reintroduced into unattended path'
fi
rm -f /tmp/aim-r18-serial-find.$$ 2>/dev/null || true

grep -q 'Preseed initialization finished; Debian Installer hardware detection, firmware scan, disk setup and base installation are NOT finished' installer/preseed-early.sh || fail 'HF18 clear preseed progress breadcrumb missing'
grep -q 'GRUB_CMDLINE_LINUX_DEFAULT="console=tty0"' installer/late.sh || fail 'installed-system console policy is not tty0-only'

# r23 regression: Debian Installer late_command must remain staging-only. Package
# management happens after reboot in the real installed OS.
if grep -q 'install-slim-base.sh" "$TARGET" "$MEDIA"' "$ROOT/installer/late.sh"; then
  echo 'r23 regression: late.sh must not execute the slim apt installer inside d-i.' >&2
  exit 1
fi
grep -q 'r45 late stage started:' "$ROOT/installer/late.sh" || {
  echo 'r45 staging-only late-stage marker missing.' >&2; exit 1;
}
grep -Fq 'late_stage_marker="$(sed -n' "$ROOT/verify-iso.sh" || fail 'final ISO verifier does not derive the late-stage marker from the canonical template'
grep -Fq 'grep -Fq "$late_stage_marker" "$TMP/late.sh"' "$ROOT/verify-iso.sh" || fail 'final ISO verifier does not compare the rendered late stage with the canonical marker'
! grep -Fq "grep -q 'r38 late stage started:'" "$ROOT/verify-iso.sh" || fail 'retired r38 late-stage marker remains hard-coded in final ISO verification'
grep -q 'installing-local-slim-critical-runtime' "$ROOT/installer/aim-os-firstboot.sh" || {
  echo 'r38 tiered first-boot critical package phase missing.' >&2; exit 1;
}
grep -q '"$LOCAL_INSTALLER" / /opt/aim-os/bootstrap' "$ROOT/installer/aim-os-firstboot.sh" || fail 'firstboot does not invoke staged local slim installer'
grep -q 'ln -sfn ../aim-os-firstboot.service' "$ROOT/installer/late.sh" || fail 'firstboot service is not linked directly into multi-user.target'
grep -q 'ln -sfn ../aim-os-firstboot.timer' "$ROOT/installer/late.sh" || fail 'firstboot timer is not linked directly into timers.target'
! grep -Eq 'in-target[[:space:]]+systemctl[[:space:]]+enable' "$ROOT/installer/late.sh" || fail 'late stage still relies on in-target systemctl enable'
grep -q '^ensure_apt_sources()' "$ROOT/installer/aim-os-firstboot.sh" || fail 'firstboot APT source repair function missing'
grep -q '^activate_base_network()' "$ROOT/installer/aim-os-firstboot.sh" || fail 'firstboot early network activation function missing'
first_activate="$(grep -n '^activate_base_network$' "$ROOT/installer/aim-os-firstboot.sh" | head -n1 | cut -d: -f1)"
first_install="$(grep -n 'if install_local_runtime' "$ROOT/installer/aim-os-firstboot.sh" | head -n1 | cut -d: -f1)"
[[ -n "$first_activate" && -n "$first_install" && "$first_activate" -lt "$first_install" ]] || fail 'network activation does not precede local package install'
grep -q 'signed-by=/usr/share/keyrings/debian-archive-keyring.gpg' "$ROOT/installer/late.sh" || fail 'signed Debian bootstrap sources are not staged'
grep -q 'http://deb.debian.org/debian-security' "$ROOT/installer/late.sh" || fail 'HTTP apt-secure bootstrap security source missing'
grep -Fq 'deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] $bootstrap_mirror $DEBIAN_SUITE main contrib non-free non-free-firmware' "$ROOT/installer/late.sh" || fail 'signed HTTP bootstrap APT source line missing'
grep -Fq 'https://*) bootstrap_mirror="http://${bootstrap_mirror#https://}" ;; esac' "$ROOT/installer/late.sh" || fail 'HTTPS-to-HTTP bootstrap mirror conversion missing'
if grep -Fq "^deb https\?://" "$ROOT/verify-iso.sh"; then
  fail 'verify-iso still requires a URL immediately after deb and will reject signed-by source options'
fi
grep -q 'signed HTTP bootstrap APT source staging missing' "$ROOT/verify-iso.sh" || fail 'verify-iso signed bootstrap contract check missing'
grep -q '^recover_network_hardware()' "$ROOT/installer/aim-os-firstboot.sh" || fail 'r23 network hardware reprobe function missing'
grep -q 'modprobe "\$alias"' "$ROOT/installer/aim-os-firstboot.sh" || fail 'r23 modalias driver reprobe missing'
grep -q '^firmware-intel-misc$' "$ROOT/packages/slim-network-firmware-modern.txt" || fail 'Intel wired firmware safety package missing'
grep -q '^firmware-misc-nonfree$' "$ROOT/packages/slim-network-firmware.txt" || fail 'generic wired firmware safety package missing'
grep -q '^kmod$' "$ROOT/packages/slim-management.txt" || fail 'kmod missing from slim management tier'
if grep -q 'GRUB_TERMINAL="console serial"' "$ROOT/installer/late.sh"; then
  echo 'r23 regression: installed GRUB must not force a serial terminal.' >&2
  exit 1
fi

# d-i late_command runs in the Debian Installer environment, where checksum tooling may
# be provided by BusyBox. Do not use GNU-only sha256sum options there.
if grep -q -- '--ignore-missing' "$ROOT/installer/late.sh"; then
  fail 'd-i late.sh uses GNU-only sha256sum --ignore-missing'
fi
grep -q 'sha256sum -c SHA256SUMS' "$ROOT/installer/late.sh" || fail 'd-i local repository verification is missing BusyBox-compatible sha256sum -c'


# r23 network coverage contract.
for pkg in linux-image-amd64 usbutils; do
  grep -qx "$pkg" packages/slim-hardware.txt || fail "$pkg missing from slim hardware tier"
done
for pkg in firmware-iwlwifi firmware-realtek firmware-atheros firmware-ath9k-htc firmware-carl9170 firmware-brcm80211 firmware-mediatek firmware-libertas firmware-ti-connectivity firmware-zd1211 atmel-firmware; do
  grep -qx "$pkg" packages/slim-wifi-firmware.txt || fail "network firmware missing: $pkg"
done
for pkg in firmware-linux-free firmware-misc-nonfree firmware-bnx2 firmware-bnx2x firmware-qlogic firmware-cavium firmware-netxen firmware-netronome firmware-myricom; do
  grep -qx "$pkg" packages/slim-network-firmware.txt || fail "wired/server firmware missing: $pkg"
done
for pkg in firmware-intel-misc firmware-marvell-prestera; do
  grep -qx "$pkg" packages/slim-network-firmware-modern.txt || fail "modern network firmware missing: $pkg"
done
for module in e1000 e1000e igb igc ixgbe i40e ice forcedeth r8169 r8152 tg3 bnx2 bnx2x bnxt_en mlx4_en mlx5_core qlcnic qede liquidio nfp myri10ge cxgb4 sfc be2net asix ax88179_178a aqc111 atlantic iwlwifi brcmfmac ath9k_htc mt7921e vmxnet3 virtio_net pcnet32 hv_netvsc xen_netfront ena gve r8125 r8168 wl; do
  grep -qx "$module" packages/network-driver-modules-amd64.list || fail "network module fallback missing: $module"
done
for pkg in dkms wireless-tools r8125-dkms r8168-dkms broadcom-sta-dkms; do
  grep -qx "$pkg" packages/slim-network-drivers-optional.txt || fail "offline optional network driver missing: $pkg"
done
grep -q -- '--download-only-packages "$SCRIPT_DIR/packages/slim-network-drivers-optional.txt"' build-aimos-iso.sh || fail 'optional network driver payload is not wired into slim repository build'

# r28 license-gated firmware contract: preserve legacy Intel IPW firmware offline
# without silently asserting license acceptance in noninteractive build/install paths.
grep -qx 'firmware-ipw2x00' packages/slim-license-gated-firmware.txt || fail 'license-gated Intel IPW firmware manifest missing'
! grep -qx 'firmware-ipw2x00' packages/slim-wifi-firmware.txt || fail 'license-gated firmware is still in automatic Wi-Fi firmware manifest'
grep -q -- '--download-only-packages "$SCRIPT_DIR/packages/slim-license-gated-firmware.txt"' build-aimos-iso.sh || fail 'license-gated firmware is not download-only'
! grep -q 'slim-license-gated-firmware.txt' installer/install-slim-base.sh || fail 'license-gated firmware is wired into unattended target installation'
! grep -Eq 'FIRMWARE_IPW2X00_LICENSE_READ_AND_ACCEPTED=yes|firmware-ipw2x00/license/accepted[[:space:]]+boolean[[:space:]]+true' build-aimos-iso.sh tools/build-slim-repo.sh installer/*.sh templates/preseed.cfg.in || fail 'builder silently accepts the Intel IPW firmware license'
grep -q 'LICENSE_GATED_MEDIA="$WORK/cdroot/aimos/license-gated-firmware"' build-aimos-iso.sh || fail 'license-gated firmware ISO staging missing'
grep -Fq 'firmware_iso_args+=( -map "$FIRMWARE_MEDIA" /firmware )' build-aimos-iso.sh || fail 'curated firmware directory is not mapped into the final ISO'
grep -Fq "firmware_iso_args+=( -rm '/firmware/firmware-ipw2x00_*.deb' -- )" build-aimos-iso.sh || fail 'source-media license-gated IPW firmware removal is missing'
grep -q '^on_error()' verify-iso.sh || fail 'ISO verifier lacks command-level failure diagnostics'
! grep -q -- '--ignore-missing' verify-iso.sh || fail 'ISO verifier still depends on sha256sum --ignore-missing'
grep -q 'license-gated-firmware' installer/late.sh || fail 'license-gated firmware is not preserved into installed system'
grep -q '^DOWNLOAD_ONLY_FILES=()' tools/build-slim-repo.sh || fail 'slim repo builder lacks download-only package support'
grep -q 'download_slim_packages.py' tools/build-slim-repo.sh || fail 'slim repository resolver is not using isolated download-only mode'
grep -q -- '--download-only' tools/download_slim_packages.py || fail 'resolver may unpack packages'
[[ -r tools/build_storage.py ]] || fail 'capacity-aware workspace helper missing'
[[ -r tools/headless_policy.py ]] || fail 'headless package policy missing'
grep -q 'validate_headless' tools/download_slim_packages.py || fail 'dependency plan is not policy-gated before download'
grep -q 'all_resolve_packages=' tools/build-slim-repo.sh || fail 'extract resolver does not combine runtime and offline-only package requests'
! grep -q 'chroot "\$ROOT" apt-get' tools/build-slim-repo.sh || fail 'slim repository resolver still executes apt inside the temporary root'
! grep -q 'dpkg-query -W' tools/build-slim-repo.sh || fail 'slim repository resolver still depends on configured package state'
grep -q 'no package maintainer scripts executed' tools/build-slim-repo.sh || fail 'extract-only resolver completion marker missing'
grep -q '^on_error()' tools/build-slim-repo.sh || fail 'slim repository builder lacks command-level failure diagnostics'
grep -q '^on_error()' build-aimos-iso.sh || fail 'main ISO builder lacks command-level failure diagnostics'
grep -q 'FIRMWARE_MEDIA="$WORK/cdroot/firmware"' build-aimos-iso.sh || fail 'ISO /firmware staging is missing'
grep -q 'FIRMWARE_MEDIA_COUNT >= 15' build-aimos-iso.sh || fail 'ISO /firmware completeness guard missing'
grep -q '^probe_known_network_drivers()' installer/aim-os-firstboot.sh || fail 'known-driver fallback function missing'
grep -q 'probe_known_network_drivers' installer/aim-os-firstboot.sh || fail 'known-driver fallback is not invoked'
grep -q 'installing network firmware package' installer/install-slim-base.sh || fail 'per-package offline network firmware convergence missing'
! grep -q 'for p in .*linux-image-amd64' installer/aim-os-firstboot.sh || fail 'noncritical kernel packages still block AIM control-plane bootstrap'
! grep -q -- '--ignore-missing' installer/install-slim-base.sh || fail 'slim installer still uses GNU-only checksum option'

# r28 persistent DNS/network diagnostics contract.
for pkg in bind9-dnsutils bind9-host ldnsutils iputils-ping iputils-tracepath iputils-arping traceroute mtr-tiny net-tools tcpdump netcat-openbsd libnss-resolve libnss-myhostname; do
  grep -qx "$pkg" packages/slim-network-tools.txt || fail "offline network/DNS tool missing: $pkg"
done
grep -q -- '--packages "$SCRIPT_DIR/packages/slim-network-tools.txt"' build-aimos-iso.sh || fail 'network/DNS tool manifest is not wired into slim repository build'
grep -q '^repair_dns()' installer/aim-os-firstboot.sh || fail 'DNS repair function missing'
grep -q '^collect_dhcp_dns()' installer/aim-os-firstboot.sh || fail 'DHCP DNS extraction function missing'
grep -q '^UseDNS=yes$' installer/20-aim-wired-dhcp.network || fail 'wired DHCP does not explicitly accept DNS servers'
grep -q 'install_group network-tools 0' installer/install-slim-base.sh || fail 'network diagnostic group is not independently converged'
grep -qx 'systemd-resolved' packages/slim-management.txt || fail 'systemd-resolved missing from slim management tier'
grep -q 'install_group management 0' installer/install-slim-base.sh || fail 'management group is not independently converged'
grep -q 'install_group hardware 0' installer/install-slim-base.sh || fail 'hardware group is not independently converged'
! grep -q 'for p in .*systemd-resolved' installer/aim-os-firstboot.sh || fail 'noncritical management packages still block AIM control-plane bootstrap'
[[ -f installer/aim-os-network-repair.sh && -r installer/aim-os-network-repair.sh ]] || fail 'persistent network/DNS repair script missing or unreadable'
[[ -f installer/aim-os-network-repair.service ]] || fail 'persistent network/DNS repair service missing'
grep -q '^DNSDefaultRoute=yes$' installer/20-aim-wired-dhcp.network || fail 'wired network does not force DNS default-route eligibility'
grep -q '^DNSDefaultRoute=yes$' installer/25-aim-wireless-dhcp.network || fail 'wireless network does not force DNS default-route eligibility'
grep -q 'FallbackDNS=1.1.1.1 8.8.8.8 9.9.9.9' installer/aim-os-network-repair.sh || fail 'resolved fallback policy missing from network repair script'
grep -q 'resolvectl dns "\$iface"' installer/aim-os-network-repair.sh || fail 'network repair does not bind DNS to the active uplink'
grep -q 'resolvectl default-route "\$iface" yes' installer/aim-os-network-repair.sh || fail 'network repair does not mark the active uplink as DNS default route'
grep -q 'direct-resolv-conf-ok' installer/aim-os-network-repair.sh || fail 'direct resolv.conf fallback is missing'
grep -q 'ln -sfn ../aim-os-network-repair.service' installer/late.sh || fail 'persistent DNS repair service is not enabled by late stage'
grep -q 'aim-os-network-repair' installer/aim-os-update.sh || fail 'background update does not preflight DNS convergence'
bash -n installer/aim-os-network-repair.sh || fail 'network/DNS repair script syntax invalid'

# r38 retains r33 zram dynamic-device contract.
[[ -f installer/aim-os-zram.sh && -r installer/aim-os-zram.sh ]] || fail 'zram helper missing or unreadable'
grep -q 'modprobe zram' installer/aim-os-zram.sh || fail 'zram helper does not load the kernel module'
grep -q 'zramctl --find' installer/aim-os-zram.sh || fail 'zram helper still assumes a pre-created /dev/zram0 device'
grep -q '/sys/class/zram-control/hot_add' installer/aim-os-zram.sh || fail 'zram helper lacks dynamic hot_add fallback'
grep -q 'udevadm settle --timeout=5' installer/aim-os-zram.sh || fail 'zram helper lacks udev device-settle handling'
! grep -q 'zramctl /dev/zram0 --algorithm' installer/aim-os-zram.sh || fail 'zram helper contains the obsolete fixed /dev/zram0 configuration path'
grep -q 'continuing without zram swap' installer/aim-os-zram.sh || fail 'unsupported zram kernels are not handled gracefully'
bash -n installer/aim-os-zram.sh || fail 'zram helper script syntax invalid'

# r38 retains offline TLS/CA trust and time-synchronization contract.
for pkg in ca-certificates openssl libssl3t64 libgnutls30t64 gnutls-bin p11-kit p11-kit-modules libp11-kit0 debian-archive-keyring gpgv systemd-timesyncd tzdata; do
  grep -qx "$pkg" packages/slim-trust.txt || fail "offline TLS trust package missing: $pkg"
done
grep -q -- '--packages "$SCRIPT_DIR/packages/slim-trust.txt"' build-aimos-iso.sh || fail 'TLS trust manifest is not wired into slim repository build'
grep -q 'slim-trust.txt' installer/install-slim-base.sh || fail 'slim installer does not consume TLS trust manifest'
grep -q 'update-ca-certificates --fresh' installer/install-slim-base.sh || fail 'slim installer does not rebuild the CA bundle after offline installation'
grep -q 'ca-certificates.crt' installer/install-slim-base.sh || fail 'slim installer does not verify the generated CA bundle'
[[ -f installer/aim-os-trust-repair.sh && -r installer/aim-os-trust-repair.sh ]] || fail 'persistent TLS trust repair script missing or unreadable'
grep -q 'update-ca-certificates --fresh' installer/aim-os-trust-repair.sh || fail 'trust repair does not rebuild the CA store'
grep -q 'systemd-timesyncd.service' installer/aim-os-trust-repair.sh || fail 'trust repair does not enable clock synchronization'
grep -q 'NTPSynchronized' installer/aim-os-trust-repair.sh || fail 'trust repair does not wait for NTP synchronization'
grep -q -- '--cacert "$CA_BUNDLE" https://deb.debian.org/debian/' installer/aim-os-trust-repair.sh || fail 'trust repair lacks verified HTTPS probe'
grep -q 'Acquire::https::CAInfo "$CA_BUNDLE"' installer/aim-os-trust-repair.sh || fail 'APT HTTPS CAInfo is not pinned to generated CA bundle'
grep -q 'Acquire::https::Verify-Peer "true"' installer/aim-os-trust-repair.sh || fail 'APT HTTPS peer verification is not explicitly enabled'
grep -q 'apt-secure-http-bootstrap' installer/aim-os-trust-repair.sh || fail 'APT signed HTTP bootstrap fallback missing'
grep -q 'write_sources https' installer/aim-os-trust-repair.sh || fail 'verified HTTPS promotion path missing'
grep -q 'signed-by=/usr/share/keyrings/debian-archive-keyring.gpg' installer/aim-os-trust-repair.sh || fail 'HTTP fallback does not pin Debian archive keyring'
grep -q 'openssl s_client' installer/aim-os-trust-repair.sh || fail 'OpenSSL chain diagnostic probe missing'
! grep -R -n -E 'Verify-Peer[[:space:]]+"?false|Acquire::https::Verify-Peer.*false|--insecure|-k[[:space:]]+https://' installer build-aimos-iso.sh packages >/dev/null 2>&1 || fail 'TLS verification is disabled somewhere in the installer/runtime path'
grep -q 'aim-os-trust-repair.sh' installer/late.sh || fail 'late stage does not stage TLS trust repair'
grep -q 'TRUST_REPAIR=/usr/local/sbin/aim-os-trust-repair' installer/aim-os-firstboot.sh || fail 'firstboot is not wired to TLS trust repair'
grep -q 'aim-os-trust-repair' installer/aim-os-update.sh || fail 'background updater does not preflight TLS trust'
grep -q 'run_trust_repair' installer/aim-os-network-repair.sh || fail 'network repair does not converge TLS trust after DNS becomes usable'
bash -n installer/aim-os-trust-repair.sh || fail 'TLS trust repair script syntax invalid'



# r38 live-root repository staging and baseline admin tools.
grep -Fq 'REPO_TARGET="/opt/aim-os/bootstrap/repo"' installer/install-slim-base.sh || fail 'live-root slim repository path normalization missing'
grep -q '\[ "$REPO_MEDIA" -ef "$REPO_TARGET" \]' installer/install-slim-base.sh || fail 'same-repository inode guard missing'
grep -q 'slim local repository already staged at target path; reusing in place' installer/install-slim-base.sh || fail 'same-repository reuse path missing'
for pkg in git nano ssh; do grep -qx "$pkg" packages/slim-management.txt || fail "baseline management package missing: $pkg"; done
for pkg in open-vm-tools linux-headers-amd64; do grep -qx "$pkg" packages/slim-hardware.txt || fail "baseline hardware package missing: $pkg"; done
grep -qx 'net-tools' packages/slim-network-tools.txt || fail 'net-tools no longer in installed network-tools tier'
! grep -qx 'git' packages/on-demand.txt || fail 'git still incorrectly marked on-demand'
! grep -qx 'linux-headers-amd64' packages/slim-network-drivers-optional.txt || fail 'linux headers still incorrectly download-only'
for pkg in git nano ssh open-vm-tools linux-headers-amd64 net-tools; do grep -qx "$pkg" required-target-packages.txt || fail "required target package missing: $pkg"; done
grep -q 'open-vm-tools.service' installer/aim-os-firstboot.sh || fail 'open-vm-tools service activation missing'
grep -q 'kernel headers ready for newest installed kernel' installer/install-slim-base.sh || fail 'kernel-header verification breadcrumb missing'
grep -q '"live_root_self_stage_safe":True' build-aimos-iso.sh || fail 'output manifest does not record self-stage safety'
grep -q '"baseline_admin_tools"' build-aimos-iso.sh || fail 'output manifest does not record baseline admin tools'

# r38 end-to-end payload/bootstrap contract and prerequisite classification.
[[ -f tools/validate-aim-payload.py && -r tools/validate-aim-payload.py ]] || fail 'AIM release preflight validator missing or unreadable'
[[ -f tools/check-aim-installer-prereqs.py && -r tools/check-aim-installer-prereqs.py ]] || fail 'AIM installer prerequisite classifier missing or unreadable'
[[ -f tools/build-aim-wheelhouse.sh && -r tools/build-aim-wheelhouse.sh ]] || fail 'AIM target-Python wheelhouse builder missing or unreadable'
python3 -m py_compile tools/validate-aim-payload.py tools/check-aim-installer-prereqs.py || fail 'AIM payload/prerequisite Python syntax invalid'
grep -q 'validate-aim-payload.py' build-aimos-iso.sh || fail 'main builder does not preflight AIM release ZIP'
grep -q 'check-aim-installer-prereqs.py' build-aimos-iso.sh || fail 'main builder does not classify AIM installer prerequisites'
grep -q 'check-aim-installer-prereqs.py' verify-iso.sh || fail 'final ISO verifier does not recheck installer prerequisite classification'
grep -q 'installer_optional_command_probes' verify-iso.sh || fail 'final ISO verifier does not bind optional probe classification'
grep -q 'installer_hard_required_commands' tools/validate-aim-payload.py || fail 'validator does not separate hard command requirements'
grep -q 'installer_optional_command_probes' tools/validate-aim-payload.py || fail 'validator does not separate optional feature probes'
grep -q 'installer_platform_commands' tools/validate-aim-payload.py || fail 'validator does not separate platform commands'
grep -q 'installer_debian_prerequisites' tools/check-aim-installer-prereqs.py || fail 'prerequisite checker does not compare Debian prerequisites to critical package tier'
grep -q 'unreviewed hard command prerequisites' tools/check-aim-installer-prereqs.py || fail 'prerequisite checker does not fail closed on unknown hard command requirements'
grep -q 'Optional feature probes (non-blocking)' tools/check-aim-installer-prereqs.py || fail 'optional command probes are not explicitly non-blocking'
grep -q 'build-aim-wheelhouse.sh' build-aimos-iso.sh || fail 'main builder does not create AIM offline wheelhouse'
grep -q 'requires an x86_64/amd64 WSL build environment' build-aimos-iso.sh || fail 'amd64 builder host-architecture guard missing'
grep -q 'explicit_role_profiles_supported' build-aimos-iso.sh || fail 'universal ISO coordinator-conversion preflight gate missing'
grep -q -- '--packages "$SCRIPT_DIR/packages/slim-management.txt"' build-aimos-iso.sh || fail 'management tier not wired into slim repository'
grep -q -- '--packages "$SCRIPT_DIR/packages/slim-hardware.txt"' build-aimos-iso.sh || fail 'hardware tier not wired into slim repository'
grep -q 'install_group critical 1' installer/install-slim-base.sh || fail 'critical runtime tier is not hard-gated'
grep -q 'install_group management 0' installer/install-slim-base.sh || fail 'management tier is not nonblocking'
grep -q 'install_group hardware 0' installer/install-slim-base.sh || fail 'hardware tier is not nonblocking'
grep -q 'control-plane bootstrap will continue' installer/install-slim-base.sh || fail 'noncritical failure continuation contract missing'
grep -q 'slim-local-bootstrap.critical-complete' installer/install-slim-base.sh || fail 'critical runtime completion marker missing'
grep -q 'critical-ready-baseline-pending' installer/install-slim-base.sh || fail 'pending baseline state missing'
grep -q 'Install-AIMOS-0.8-Linux.sh' installer/aim-os-firstboot.sh || fail 'current AIM Linux installer layout is unsupported'
grep -q -- "-name 'Install-Linux.sh'" installer/aim-os-firstboot.sh || fail 'legacy AIM Linux installer layout fallback missing'
! grep -q '\[\[ ! -x "$WORK/Install-Linux.sh"' installer/aim-os-firstboot.sh || fail 'firstboot still depends on ZIP executable mode'
grep -q 'bash "$AIM_INSTALLER"' installer/aim-os-firstboot.sh || fail 'AIM release installer is not invoked through bash'
grep -q 'PIP_NO_INDEX=1' installer/aim-os-firstboot.sh || fail 'AIM firstboot does not force offline pip mode when wheelhouse is healthy'
grep -q 'PIP_FIND_LINKS="$WHEELHOUSE"' installer/aim-os-firstboot.sh || fail 'AIM firstboot does not point pip at embedded wheelhouse'
grep -q 'aim_payload_sha256' installer/aim-os-firstboot.sh || fail 'runtime wheelhouse validation is not bound to the embedded AIM payload hash'
! grep -q 'INSTALL_ROLE=solo' installer/aim-os-firstboot.sh || fail 'temporary Solo installation remains'
grep -q 'aim-os-role verify' installer/aim-os-firstboot.sh || fail 'profile verification missing'
grep -q 'role-verification-failed' installer/aim-os-firstboot.sh || fail 'profile postcondition missing'
! grep -q 'checking-repository-for-aim-runtime' installer/aim-os-firstboot.sh || fail 'obsolete online APT hard gate still blocks embedded AIM install'
grep -q 'aim-mesh-coordinator.service' installer/aim-os-firstboot.sh || fail 'post-install coordinator service validation missing'
grep -q 'http://127.0.0.1:7800/control' installer/aim-os-firstboot.sh || fail 'post-install Control Center HTTP validation missing'
grep -q ':7800\[\[:space:\]\]' installer/aim-os-firstboot.sh || fail 'post-install TCP 7800 listener validation missing'
grep -q 'control-center.ready' installer/aim-os-firstboot.sh || fail 'Control Center readiness marker missing'
grep -q 'slim-local-bootstrap.complete' installer/aim-os-update.sh || fail 'background updater does not retry/finish local baseline'
grep -q 'aim-os-background-local-convergence.log' installer/aim-os-update.sh || fail 'background local convergence logging missing'
grep -q 'AIM-OS.preflight.json' installer/late.sh || fail 'late stage does not preserve AIM release preflight'
[[ -f installer/aim-os-bootstrap-status.sh && -r installer/aim-os-bootstrap-status.sh ]] || fail 'bootstrap status diagnostic helper missing'
grep -q 'aim-os-bootstrap-status.sh' installer/late.sh || fail 'bootstrap status helper is not installed into target'
grep -q 'TCP 7800' installer/aim-os-bootstrap-status.sh || fail 'bootstrap status helper does not report portal listener'
grep -q 'wheelhouse/SHA256SUMS' installer/late.sh || fail 'late stage does not verify/stage AIM wheelhouse'
grep -q 'sha256sum -c SHA256SUMS' installer/late.sh || fail 'd-i wheelhouse/repo verification is not portable'
grep -q -- '--only-binary=:all:' tools/build-aim-wheelhouse.sh || fail 'wheelhouse builder does not require binary dependency wheels'
grep -q -- '--architectures=amd64' tools/build-aim-wheelhouse.sh || fail 'wheelhouse target architecture is not pinned to amd64'
grep -q 'PIP_NO_INDEX=1' tools/build-aim-wheelhouse.sh || fail 'wheelhouse builder does not prove an offline install'
grep -q 'offline import validation passed' tools/build-aim-wheelhouse.sh || fail 'wheelhouse builder lacks import smoke validation'
grep -q '/tmp/build-venv' tools/build-aim-wheelhouse.sh || fail 'wheelhouse build does not isolate PEP 517 build tooling'
grep -q 'mesh_pyproject' tools/build-aim-wheelhouse.sh || fail 'wheelhouse source-root selection is not bound to validated pyproject path'
grep -q 'python -m pip check' tools/build-aim-wheelhouse.sh || fail 'wheelhouse offline dependency consistency check missing'

# HF3: prevent recurrence of the ninja posix_spawn ENOENT chroot regression.
[[ -f tools/verify-target-chroot.sh && -r tools/verify-target-chroot.sh ]] || fail 'target build-chroot device/toolchain preflight helper missing'
grep -Fq 'target-chroot-preflight bash "$HELPER_DIR/verify-target-chroot.sh" "$ROOTFS" --toolchain' tools/build-runtime-bundle.sh || fail 'runtime preflight is not executed before llama.cpp CMake'
grep -Fq 'verify-target-chroot.sh" "$ROOTFS" --devices-only' tools/build-aim-wheelhouse.sh || fail 'wheelhouse chroot device preflight missing'
grep -Fq 'mknod -m 666' tools/verify-target-chroot.sh || fail 'missing chroot character-device recovery logic'
python3 tools/test-target-chroot-preflight.py >/dev/null || fail 'target chroot device safety regression tests failed'

# HF9: loader probes in a proc-less build chroot need a scoped search path;
# origin-only ELF paths must still be checked before those probes run.
[[ -f tools/verify-runtime-loader.py && -r tools/verify-runtime-loader.py ]] || fail 'runtime ELF loader verifier missing'
grep -Fq 'runtime_stage shared-library-verification python3 "$HELPER_DIR/verify-runtime-loader.py" "$ROOTFS"' tools/build-runtime-bundle.sh || fail 'runtime ELF verification stage missing'
grep -Fq 'chroot "$ROOTFS" /usr/bin/env LD_LIBRARY_PATH=/opt/llama.cpp/build/bin "$@"' tools/build-runtime-bundle.sh || fail 'scoped target-chroot loader probe missing'

python3 tools/test-validate-aim-payload.py >/dev/null || fail 'AIM payload validator regression tests failed'
python3 tools/test-check-aim-installer-prereqs.py >/dev/null || fail 'AIM installer prerequisite checker regression tests failed'
grep -q 'aim-os-iso-builder-manifest-v44-r49' build-aimos-iso.sh || fail 'r49 output manifest schema missing'
python3 "$ROOT/tools/test-publish-iso.py"
python3 tools/test-role-selection.py
echo 'AIM OS ISO Builder r49 Adaptive Fabric + MCP + KV release candidate self-test passed.'
