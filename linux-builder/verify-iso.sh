#!/usr/bin/env bash
set -Eeuo pipefail
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

on_error() {
  local rc=$?
  printf 'ERROR: verify-iso.sh failed at line %s (exit %s): %s\n' "${BASH_LINENO[0]:-${LINENO}}" "$rc" "$BASH_COMMAND" >&2
  exit "$rc"
}
trap on_error ERR
ISO=""; AIM=""; PROFILE="slim"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --iso) ISO="$2"; shift 2 ;;
    --aim-package) AIM="$2"; shift 2 ;;
    --profile) PROFILE="$2"; shift 2 ;;
    -h|--help) echo "Usage: $0 --iso FILE [--aim-package FILE] [--profile slim|standard]"; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done
[[ -f "$ISO" ]] || { echo "ISO not found: $ISO" >&2; exit 2; }
[[ "$PROFILE" =~ ^(slim|standard)$ ]] || { echo "Invalid profile: $PROFILE" >&2; exit 2; }
for c in xorriso gzip cpio grep sha256sum awk find python3; do command -v "$c" >/dev/null || { echo "Missing: $c" >&2; exit 1; }; done
TMP="$(python3 "$SCRIPT_DIR/tools/build_storage.py" allocate verify)"; trap 'rm -rf "$TMP"' EXIT

python3 - "$SCRIPT_DIR/tools" "$TMP" "$ISO" <<'PY_VERIFY_SPACE'
from pathlib import Path
import sys
sys.path.insert(0,sys.argv[1])
from build_storage import check_space
check_space([(Path(sys.argv[2]),Path(sys.argv[3]).stat().st_size)])
PY_VERIFY_SPACE

xorriso -indev "$ISO" -report_el_torito plain > "$TMP/eltorito.txt" 2>&1 || true
grep -qi 'El Torito' "$TMP/eltorito.txt" || { echo 'No El Torito boot catalog reported.' >&2; exit 1; }

xorriso -osirrox on -indev "$ISO" -extract /install.amd/initrd.gz "$TMP/initrd.gz" >/dev/null 2>&1
gzip -dc "$TMP/initrd.gz" | cpio -it 2>/dev/null > "$TMP/initrd.list"
grep -qx 'preseed.cfg' "$TMP/initrd.list"
grep -qx 'aimos/preseed-early.sh' "$TMP/initrd.list"
grep -qx 'aimos/partman-early.sh' "$TMP/initrd.list"
mkdir -p "$TMP/initrd-unpack"
(cd "$TMP/initrd-unpack" && gzip -dc "$TMP/initrd.gz" | cpio -id --quiet preseed.cfg aimos/preseed-early.sh aimos/partman-early.sh 2>/dev/null)
grep -q '^d-i base-installer/install-recommends boolean false$' "$TMP/initrd-unpack/preseed.cfg" || { echo 'Preseed does not disable Recommended packages.' >&2; exit 1; }
grep -q '^d-i pkgsel/run_tasksel boolean false$' "$TMP/initrd-unpack/preseed.cfg" || { echo 'Preseed does not disable tasksel.' >&2; exit 1; }
grep -q '^d-i partman-basicfilesystems/no_swap boolean false$' "$TMP/initrd-unpack/preseed.cfg" || { echo 'Preseed does not explicitly continue without disk swap.' >&2; exit 1; }
grep -q '^d-i netcfg/disable_autoconfig boolean true$' "$TMP/initrd-unpack/preseed.cfg" || { echo 'Preseed does not disable network autoconfiguration.' >&2; exit 1; }
grep -q '^d-i hw-detect/start_pcmcia boolean false$' "$TMP/initrd-unpack/preseed.cfg" || { echo 'Preseed does not disable PCMCIA probing.' >&2; exit 1; }
grep -q '^d-i hw-detect/load_firmware boolean true$' "$TMP/initrd-unpack/preseed.cfg" || { echo 'Preseed does not enable installer firmware loading.' >&2; exit 1; }
! grep -q '^d-i hw-detect/firmware-lookup string never$' "$TMP/initrd-unpack/preseed.cfg" || { echo 'Preseed still disables installer firmware lookup.' >&2; exit 1; }
grep -q '^d-i preseed/early_command string /aimos/preseed-early.sh$' "$TMP/initrd-unpack/preseed.cfg" || { echo 'Preseed early hook missing.' >&2; exit 1; }
grep -q '^d-i partman/early_command string /aimos/partman-early.sh$' "$TMP/initrd-unpack/preseed.cfg" || { echo 'Partman early hook missing.' >&2; exit 1; }
if grep -R -n -E '/dev/ttyS[0-9]|console=ttyS[0-9]' "$TMP/initrd-unpack/aimos" >/dev/null 2>&1; then
  echo 'Initrd AIM hooks contain a serial-tty reference that can block unattended installation.' >&2
  exit 1
fi
grep -q 'Preseed initialization finished; Debian Installer hardware detection, firmware scan, disk setup and base installation are NOT finished' "$TMP/initrd-unpack/aimos/preseed-early.sh" || { echo 'HF18 clear preseed progress breadcrumb missing from initrd.' >&2; exit 1; }
grep -q '/var/lib/partman/loaded-extra' "$TMP/initrd-unpack/aimos/preseed-early.sh" || { echo 'r18 regular-only partman marker missing from initrd.' >&2; exit 1; }
grep -q 'clearing child and parent partition/LVM/RAID/filesystem signatures before partman scan' "$TMP/initrd-unpack/aimos/partman-early.sh" || { echo 'r33 full target preclean stage missing from initrd.' >&2; exit 1; }
grep -q 'automatically entering full destructive firmware-aware reinstall' "$TMP/initrd-unpack/aimos/partman-early.sh" || { echo 'r33 automatic destructive reinstall path missing from initrd.' >&2; exit 1; }
grep -q 'best_aimroot' "$TMP/initrd-unpack/aimos/partman-early.sh" || { echo 'r33 AIMROOT target preference missing from initrd.' >&2; exit 1; }
! grep -q 'aim.force_reinstall' "$TMP/initrd-unpack/aimos/partman-early.sh" || { echo 'obsolete manual force-reinstall gate remains in initrd.' >&2; exit 1; }
grep -q '^d-i partman-auto/choose_recipe select aimos-root$' "$TMP/initrd-unpack/preseed.cfg" || { echo 'Custom AIM partition recipe is not explicitly selected.' >&2; exit 1; }

xorriso -osirrox on -indev "$ISO" -extract /aimos/payload/AIM-OS.zip "$TMP/AIM-OS.zip" >/dev/null 2>&1
xorriso -osirrox on -indev "$ISO" -extract /aimos/payload/AIM-OS.zip.sha256 "$TMP/AIM-OS.zip.sha256" >/dev/null 2>&1
expected="$(awk 'NR==1{print $1}' "$TMP/AIM-OS.zip.sha256")"
actual="$(sha256sum "$TMP/AIM-OS.zip" | awk '{print $1}')"
[[ "$expected" == "$actual" ]] || { echo 'Embedded AIM package checksum mismatch.' >&2; exit 1; }
if [[ -n "$AIM" ]]; then source_sha="$(sha256sum "$AIM" | awk '{print $1}')"; [[ "$source_sha" == "$actual" ]] || { echo 'Embedded AIM package differs from requested source package.' >&2; exit 1; }; fi
xorriso -osirrox on -indev "$ISO" -extract /aimos/payload/AIM-OS.preflight.json "$TMP/AIM-OS.preflight.json" >/dev/null 2>&1 || { echo 'Embedded AIM preflight is missing.' >&2; exit 1; }
python3 "$SCRIPT_DIR/tools/validate-aim-payload.py" --zip "$TMP/AIM-OS.zip" --json "$TMP/AIM-OS.revalidated.json"
python3 - "$TMP/AIM-OS.preflight.json" "$TMP/AIM-OS.revalidated.json" <<'PY'
import json,sys
a=json.load(open(sys.argv[1],encoding='utf-8')); b=json.load(open(sys.argv[2],encoding='utf-8'))
for key in ('schema','sha256','preferred_installer','mesh_payload','mesh_version','control_center_port','coordinator_conversion_supported','coordinator_eager_llama_runtime','installer_debian_prerequisites','installer_hard_required_commands','installer_optional_command_probes','installer_platform_commands'):
    if a.get(key)!=b.get(key): raise SystemExit(f'AIM preflight mismatch for {key}: {a.get(key)!r} != {b.get(key)!r}')
if b.get('control_center_port') != 7800: raise SystemExit('AIM Control Center port contract is not 7800')
PY
xorriso -osirrox on -indev "$ISO" -extract /aimos/packages/slim-core.txt "$TMP/slim-core.txt" >/dev/null 2>&1 || { echo 'Embedded AIM critical package manifest is missing.' >&2; exit 1; }
python3 "$SCRIPT_DIR/tools/check-aim-installer-prereqs.py" "$TMP/AIM-OS.revalidated.json" "$TMP/slim-core.txt" >/dev/null || { echo 'Embedded AIM installer prerequisite classification failed.' >&2; exit 1; }
xorriso -osirrox on -indev "$ISO" -extract /aimos/wheelhouse "$TMP/wheelhouse" >/dev/null 2>&1 || { echo 'Embedded AIM Python wheelhouse is missing.' >&2; exit 1; }
[[ -s "$TMP/wheelhouse/SHA256SUMS" && -s "$TMP/wheelhouse/wheelhouse-info.json" ]] || { echo 'Wheelhouse metadata/checksums missing.' >&2; exit 1; }
(cd "$TMP/wheelhouse" && sha256sum -c SHA256SUMS >/dev/null) || { echo 'Embedded AIM wheelhouse checksum validation failed.' >&2; exit 1; }
wheel_count="$(find "$TMP/wheelhouse" -maxdepth 1 -type f -name '*.whl' | wc -l | tr -d ' ')"
[[ "$wheel_count" -ge 10 ]] || { echo "Embedded AIM wheelhouse unexpectedly small: $wheel_count" >&2; exit 1; }
python3 - "$TMP/wheelhouse/wheelhouse-info.json" "$actual" <<'PY'
import json,sys
d=json.load(open(sys.argv[1],encoding='utf-8'))
assert d.get('offline_install_validated') is True, d
assert int(d.get('wheel_count',0)) >= 10, d
assert d.get('aim_payload_sha256') == sys.argv[2], (d.get('aim_payload_sha256'), sys.argv[2])
PY

members=(
  /install.amd/initrd-original.gz
  /aimos/installer/late.sh
  /aimos/installer/aim-os-firstboot.sh
  /aimos/installer/aim-os-setup.sh
  /aimos/installer/select-role.sh
  /aimos/installer/role.templates
  /aimos/installer/aim-os-firstboot.timer
  /aimos/installer/aim-os-trust-repair.sh
  /aimos/installer/20-aim-wired-dhcp.network
  /aimos/installer/25-aim-wireless-dhcp.network
  /aimos/installer/aim-os-wifi-autostart.service
  /aimos/installer/aim-os-update.timer
  /aimos/installer/aim-os-bootstrap-status.sh
  /aimos/payload/AIM-OS.preflight.json
  /aimos/packages/slim-core.txt
  /aimos/wheelhouse/SHA256SUMS
  /aimos/wheelhouse/wheelhouse-info.json
  /boot/grub/grub.cfg
  /isolinux/isolinux.cfg
)
member_n=0
for path in "${members[@]}"; do
  member_n=$((member_n + 1))
  xorriso -osirrox on -indev "$ISO" -extract_single "$path" "$TMP/member-$member_n" >/dev/null 2>&1 || { echo "Missing ISO member: $path" >&2; exit 1; }
  [[ -s "$TMP/member-$member_n" ]] || { echo "ISO member is empty: $path" >&2; exit 1; }
done

xorriso -osirrox on -indev "$ISO" -extract /boot/grub/grub.cfg "$TMP/grub.cfg" >/dev/null 2>&1
xorriso -osirrox on -indev "$ISO" -extract /isolinux/isolinux.cfg "$TMP/isolinux.cfg" >/dev/null 2>&1
for cfg in "$TMP/grub.cfg" "$TMP/isolinux.cfg"; do
  if grep -q 'file=/preseed.cfg' "$cfg"; then echo "Boot config incorrectly forces file preseeding instead of initrd preseeding: $cfg" >&2; exit 1; fi
  grep -q 'netcfg/enable=false' "$cfg" || { echo "Boot config does not disable installer network probing: $cfg" >&2; exit 1; }
  grep -q 'hw-detect/start_pcmcia=false' "$cfg" || { echo "Boot config does not disable PCMCIA probing: $cfg" >&2; exit 1; }
  ! grep -q 'firmware=never' "$cfg" || { echo "Boot config still disables firmware-media lookup: $cfg" >&2; exit 1; }
  grep -q 'aim.hw_firmware=1' "$cfg" || { echo "Boot config lacks firmware-aware hardware marker: $cfg" >&2; exit 1; }
  ! grep -q 'aim.force_reinstall' "$cfg" || { echo "Boot config still carries obsolete manual force-reinstall flag: $cfg" >&2; exit 1; }
  grep -q 'console=tty0' "$cfg" || { echo "Boot config does not keep tty0 primary: $cfg" >&2; exit 1; }
  if grep -Eq 'console=ttyS[0-9]|^SERIAL[[:space:]]' "$cfg"; then echo "Boot config unexpectedly references a serial console: $cfg" >&2; exit 1; fi
  grep -q 'initrd-original.gz' "$cfg" || { echo "Boot config does not expose original-initrd compatibility path: $cfg" >&2; exit 1; }
done
grep -q 'search --no-floppy --file --set=root /.disk/info' "$TMP/grub.cfg" || { echo 'UEFI GRUB config does not locate the main Debian ISO filesystem.' >&2; exit 1; }

xorriso -osirrox on -indev "$ISO" -extract /aimos/installer/late.sh "$TMP/late.sh" >/dev/null 2>&1
if grep -Eq '@@(PROFILE|DEBIAN_SUITE|DEBIAN_MIRROR|AIM_ROLE)@@' "$TMP/late.sh"; then echo 'Unexpanded installer template marker remains in late.sh.' >&2; exit 1; fi
if grep -Eq '/dev/ttyS[0-9]|console=ttyS[0-9]' "$TMP/late.sh"; then echo 'late.sh unexpectedly references a serial tty.' >&2; exit 1; fi

if [[ "$PROFILE" == slim ]]; then
  for path in /aimos/installer/install-slim-base.sh /aimos/repo/Packages.gz /aimos/repo/SHA256SUMS /aimos/packages/slim-core.txt /aimos/packages/slim-management.txt /aimos/packages/slim-hardware.txt /aimos/packages/slim-wifi.txt /aimos/packages/slim-network-tools.txt /aimos/packages/slim-trust.txt /aimos/packages/slim-wifi-firmware.txt /aimos/packages/slim-network-firmware.txt /aimos/packages/slim-network-firmware-modern.txt /aimos/packages/slim-network-drivers-optional.txt /aimos/packages/slim-license-gated-firmware.txt /aimos/packages/network-driver-modules-amd64.list /aimos/packages/slim-microcode.txt /aimos/packages/on-demand.txt; do
    member_n=$((member_n + 1))
    xorriso -osirrox on -indev "$ISO" -extract_single "$path" "$TMP/member-$member_n" >/dev/null 2>&1 || { echo "Slim ISO member missing: $path" >&2; exit 1; }
  done
  xorriso -osirrox on -indev "$ISO" -extract /aimos/repo "$TMP/repo" >/dev/null 2>&1 || { echo 'Unable to extract slim repository.' >&2; exit 1; }
  (cd "$TMP/repo" && sha256sum -c SHA256SUMS >/dev/null) || { echo 'Slim repository checksum validation failed.' >&2; exit 1; }
  deb_count="$(find "$TMP/repo" -maxdepth 1 -type f -name '*.deb' | wc -l | tr -d ' ')"
  [[ "$deb_count" -gt 0 ]] || { echo 'Slim repository contains no .deb packages.' >&2; exit 1; }
  gzip -dc "$TMP/repo/Packages.gz" | awk '/^Package: / {print $2}' | sort -u > "$TMP/repo-packages.txt"
  for pkg in ca-certificates openssl libssl3t64 libgnutls30t64 gnutls-bin p11-kit p11-kit-modules libp11-kit0 debian-archive-keyring gpgv systemd-timesyncd tzdata linux-image-amd64 linux-headers-amd64 git nano ssh open-vm-tools bind9-dnsutils bind9-host ldnsutils iputils-ping iputils-tracepath iputils-arping traceroute mtr-tiny net-tools tcpdump netcat-openbsd libnss-resolve libnss-myhostname firmware-ipw2x00 firmware-iwlwifi firmware-realtek firmware-atheros firmware-brcm80211 firmware-mediatek firmware-libertas firmware-bnx2 firmware-bnx2x firmware-intel-misc r8125-dkms r8168-dkms broadcom-sta-dkms; do
    grep -qx "$pkg" "$TMP/repo-packages.txt" || { echo "Slim repository missing required package: $pkg" >&2; exit 1; }
  done
  xorriso -osirrox on -indev "$ISO" -extract /firmware "$TMP/firmware" >/dev/null 2>&1 || { echo 'ISO /firmware directory missing.' >&2; exit 1; }
  firmware_deb_count="$(find "$TMP/firmware" -maxdepth 1 -type f -name '*.deb' | wc -l | tr -d ' ')"
  [[ "$firmware_deb_count" -ge 15 ]] || { echo "ISO /firmware coverage incomplete: $firmware_deb_count packages" >&2; exit 1; }
  for pkg in firmware-iwlwifi firmware-realtek firmware-atheros firmware-brcm80211 firmware-mediatek firmware-bnx2 firmware-bnx2x firmware-intel-misc; do
    find "$TMP/firmware" -maxdepth 1 -type f -name "${pkg}_*.deb" | grep -q . || { echo "ISO /firmware missing: $pkg" >&2; exit 1; }
  done
  if find "$TMP/firmware" -maxdepth 1 -type f -name 'firmware-ipw2x00_*.deb' | grep -q .; then
    echo 'License-gated firmware-ipw2x00 must not be exposed through Debian Installer /firmware.' >&2
    exit 1
  fi
  xorriso -osirrox on -indev "$ISO" -extract /aimos/license-gated-firmware "$TMP/license-gated-firmware" >/dev/null 2>&1 || { echo 'License-gated firmware directory missing from ISO.' >&2; exit 1; }
  find "$TMP/license-gated-firmware" -maxdepth 1 -type f -name 'firmware-ipw2x00_*.deb' | grep -q . || { echo 'firmware-ipw2x00 is not preserved offline in license-gated staging.' >&2; exit 1; }
  xorriso -osirrox on -indev "$ISO" -extract /aimos/packages/network-driver-modules-amd64.list "$TMP/network-driver-modules.txt" >/dev/null 2>&1
  for module in e1000 e1000e igc r8169 r8152 tg3 bnx2 bnx2x bnxt_en forcedeth mlx4_en mlx5_core qlcnic qede liquidio nfp cxgb4 sfc asix ax88179_178a aqc111 vmxnet3 virtio_net pcnet32 hv_netvsc xen_netfront r8125 r8168 wl; do
    grep -qx "$module" "$TMP/network-driver-modules.txt" || { echo "Network module fallback missing from ISO: $module" >&2; exit 1; }
  done
  python3 "$SCRIPT_DIR/tools/headless_policy.py" "$TMP/repo-packages.txt"
  grep -q "PROFILE='slim'" "$TMP/late.sh" || { echo 'late.sh is not rendered for slim profile.' >&2; exit 1; }
  if grep -Eq 'systemctl enable( --now)? aim-os-update\.timer' "$TMP/late.sh"; then
    echo 'Slim installer enables background updates before initial AIM convergence.' >&2; exit 1
  fi
  xorriso -osirrox on -indev "$ISO" -extract /aimos/installer/aim-os-firstboot.sh "$TMP/firstboot.sh" >/dev/null 2>&1
  grep -q 'systemctl enable --now aim-os-update.timer' "$TMP/firstboot.sh" || { echo 'First-boot success path does not enable background updates.' >&2; exit 1; }
  grep -q 'if \[\[ -f "$LOCAL_COMPLETE" \]\]; then' "$TMP/firstboot.sh" || { echo 'First-boot cleanup is not conditional on complete local baseline.' >&2; exit 1; }
  if grep -q 'full-upgrade' "$TMP/firstboot.sh"; then echo 'First-boot path still performs a blocking full-upgrade.' >&2; exit 1; fi
fi

xorriso -indev "$ISO" -report_system_area plain > "$TMP/system-area.txt" 2>&1 || true

# r28: d-i late_command is staging-only; boot/NIC recovery links are written directly to /target.
if grep -Eq 'in-target[[:space:]]+apt-get|install-slim-base\.sh.*\$TARGET.*\$MEDIA' "$TMP/late.sh"; then
  echo 'Verification failed: generated late.sh still executes package management inside Debian Installer.' >&2
  exit 1
fi
# Derive the release breadcrumb from the canonical installer template instead of
# hard-coding an older revision. This keeps final ISO verification synchronized
# when the late-stage implementation advances independently of the verifier.
late_stage_marker="$(sed -n "s/^log '\\(r[0-9][0-9]* late stage started:[^']*\\)'$/\\1/p" "$SCRIPT_DIR/installer/late.sh" | head -n 1)"
[[ -n "$late_stage_marker" ]] || { echo 'Verification failed: canonical late-stage marker is missing from the builder template.' >&2; exit 1; }
grep -Fq "$late_stage_marker" "$TMP/late.sh" || { echo "Verification failed: staging-only late-stage marker mismatch (expected: $late_stage_marker)." >&2; exit 1; }
grep -q 'ln -sfn ../aim-os-firstboot.service' "$TMP/late.sh" || { echo 'Verification failed: direct first-boot service link missing.' >&2; exit 1; }
if grep -Eq 'in-target[[:space:]]+systemctl[[:space:]]+enable' "$TMP/late.sh"; then echo 'Verification failed: late stage still relies on in-target systemctl enable.' >&2; exit 1; fi
grep -Fq 'bootstrap_mirror="$DEBIAN_MIRROR"' "$TMP/late.sh" || { echo 'Verification failed: APT bootstrap mirror staging missing.' >&2; exit 1; }
grep -Fq 'https://*) bootstrap_mirror="http://${bootstrap_mirror#https://}" ;; esac' "$TMP/late.sh" || { echo 'Verification failed: signed HTTP bootstrap mirror conversion missing.' >&2; exit 1; }
grep -Fq 'deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] $bootstrap_mirror $DEBIAN_SUITE main contrib non-free non-free-firmware' "$TMP/late.sh" || { echo 'Verification failed: signed HTTP bootstrap APT source staging missing.' >&2; exit 1; }
grep -Fq 'deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] http://deb.debian.org/debian-security $DEBIAN_SUITE-security main contrib non-free non-free-firmware' "$TMP/late.sh" || { echo 'Verification failed: signed HTTP Debian security source staging missing.' >&2; exit 1; }
xorriso -osirrox on -indev "$ISO" -extract /aimos/installer/aim-os-firstboot.sh "$TMP/firstboot-r27.sh" >/dev/null 2>&1
if grep -Eq '@@(DEBIAN_SUITE|DEBIAN_MIRROR)@@' "$TMP/firstboot-r27.sh"; then echo 'Verification failed: unexpanded APT marker remains in firstboot.' >&2; exit 1; fi
grep -q '^ensure_apt_sources()' "$TMP/firstboot-r27.sh" || { echo 'Verification failed: firstboot APT repair missing.' >&2; exit 1; }
grep -q '^activate_base_network()' "$TMP/firstboot-r27.sh" || { echo 'Verification failed: firstboot network bootstrap missing.' >&2; exit 1; }
grep -q '^repair_dns()' "$TMP/firstboot-r27.sh" || { echo 'Verification failed: firstboot DNS repair missing.' >&2; exit 1; }
grep -q '^recover_network_hardware()' "$TMP/firstboot-r27.sh" || { echo 'Verification failed: r28 network hardware reprobe missing.' >&2; exit 1; }
grep -q 'installing-local-slim-critical-runtime' "$TMP/firstboot-r27.sh" || { echo 'Verification failed: tiered critical first-boot package phase missing.' >&2; exit 1; }
grep -q 'NETWORK_REPAIR=/usr/local/sbin/aim-os-network-repair' "$TMP/firstboot-r27.sh" || { echo 'Verification failed: firstboot is not wired to persistent DNS repair.' >&2; exit 1; }
grep -q 'Install-AIMOS-0.8-Linux.sh' "$TMP/firstboot-r27.sh" || { echo 'Verification failed: current AIM Linux installer layout unsupported.' >&2; exit 1; }
grep -q -- "-name 'Install-Linux.sh'" "$TMP/firstboot-r27.sh" || { echo 'Verification failed: legacy AIM installer fallback missing.' >&2; exit 1; }
grep -q 'bash "$AIM_INSTALLER"' "$TMP/firstboot-r27.sh" || { echo 'Verification failed: AIM installer is not mode-independent bash invocation.' >&2; exit 1; }
grep -q 'IMAGE_ROLE=.*aim-os-iso-role.*echo auto' "$TMP/firstboot-r27.sh" || { echo 'Verification failed: universal role=auto bootstrap marker missing.' >&2; exit 1; }
grep -q 'requested-role' "$TMP/firstboot-r27.sh" || { echo 'Verification failed: explicit installation role is not read.' >&2; exit 1; }
grep -q 'waiting-for-explicit-node-role' "$TMP/firstboot-r27.sh" || { echo 'Verification failed: unconfigured setup state missing.' >&2; exit 1; }
if grep -q 'ROLE=solo' "$TMP/firstboot-r27.sh"; then echo 'Verification failed: implicit Solo bootstrap reintroduced.' >&2; exit 1; fi
grep -q 'converging-aim-coordinator-ssh-policy' "$TMP/firstboot-r27.sh" || { echo 'Verification failed: Orchestrator SSH policy convergence missing.' >&2; exit 1; }
grep -q 'root_password_login_enabled' "$TMP/firstboot-r27.sh" || { echo 'Verification failed: Orchestrator SSH postcondition missing.' >&2; exit 1; }
grep -q 'PIP_NO_INDEX=1' "$TMP/firstboot-r27.sh" || { echo 'Verification failed: offline pip enforcement missing.' >&2; exit 1; }
grep -q 'PIP_FIND_LINKS="$WHEELHOUSE"' "$TMP/firstboot-r27.sh" || { echo 'Verification failed: embedded wheelhouse is not wired to pip.' >&2; exit 1; }
grep -q 'aim_payload_sha256' "$TMP/firstboot-r27.sh" || { echo 'Verification failed: runtime wheelhouse is not bound to AIM payload hash.' >&2; exit 1; }
grep -Fq 'INSTALL_ROLE="$ROLE"' "$TMP/firstboot-r27.sh" || { echo 'Verification failed: selected role is not installed directly.' >&2; exit 1; }
grep -Fq 'bash "$AIM_INSTALLER" --role "$INSTALL_ROLE"' "$TMP/firstboot-r27.sh" || { echo 'Verification failed: selected role is not passed to the installer.' >&2; exit 1; }
grep -q 'aim-os-role verify' "$TMP/firstboot-r27.sh" || { echo 'Verification failed: runtime profile postcondition missing.' >&2; exit 1; }
grep -q 'role-verification-failed' "$TMP/firstboot-r27.sh" || { echo 'Verification failed: role validation failure handling missing.' >&2; exit 1; }
if grep -q 'checking-repository-for-aim-runtime' "$TMP/firstboot-r27.sh"; then echo 'Verification failed: obsolete online repository hard gate remains before AIM install.' >&2; exit 1; fi
grep -q 'aim-mesh-coordinator.service' "$TMP/firstboot-r27.sh" || { echo 'Verification failed: coordinator service postcondition missing.' >&2; exit 1; }
grep -q 'http://127.0.0.1:7800/control' "$TMP/firstboot-r27.sh" || { echo 'Verification failed: Control Center /control health gate missing.' >&2; exit 1; }
grep -q 'control-center.ready' "$TMP/firstboot-r27.sh" || { echo 'Verification failed: Control Center readiness marker missing.' >&2; exit 1; }
xorriso -osirrox on -indev "$ISO" -extract /aimos/installer/install-slim-base.sh "$TMP/slim-installer.sh" >/dev/null 2>&1 || { echo 'Verification failed: slim installer missing.' >&2; exit 1; }
sh -n "$TMP/slim-installer.sh" || { echo 'Verification failed: slim installer syntax invalid.' >&2; exit 1; }
grep -q 'install_group critical 1' "$TMP/slim-installer.sh" || { echo 'Verification failed: critical runtime tier missing.' >&2; exit 1; }
grep -q 'install_group management 0' "$TMP/slim-installer.sh" || { echo 'Verification failed: management tier still blocks control plane.' >&2; exit 1; }
grep -q 'install_group hardware 0' "$TMP/slim-installer.sh" || { echo 'Verification failed: hardware tier still blocks control plane.' >&2; exit 1; }
grep -Fq 'REPO_TARGET="/opt/aim-os/bootstrap/repo"' "$TMP/slim-installer.sh" || { echo 'Verification failed: live-root local-repo path normalization missing.' >&2; exit 1; }
grep -q '\[ "$REPO_MEDIA" -ef "$REPO_TARGET" \]' "$TMP/slim-installer.sh" || { echo 'Verification failed: local-repo same-inode reuse guard missing.' >&2; exit 1; }
grep -q 'slim local repository already staged at target path; reusing in place' "$TMP/slim-installer.sh" || { echo 'Verification failed: local-repo in-place reuse path missing.' >&2; exit 1; }
grep -q 'critical-ready-baseline-pending' "$TMP/slim-installer.sh" || { echo 'Verification failed: noncritical pending convergence state missing.' >&2; exit 1; }
xorriso -osirrox on -indev "$ISO" -extract /aimos/installer/aim-os-update.sh "$TMP/update.sh" >/dev/null 2>&1 || { echo 'Verification failed: update helper missing.' >&2; exit 1; }
grep -q 'aim-os-background-local-convergence.log' "$TMP/update.sh" || { echo 'Verification failed: pending local baseline is not automatically retried.' >&2; exit 1; }
xorriso -osirrox on -indev "$ISO" -extract /aimos/installer/aim-os-bootstrap-status.sh "$TMP/bootstrap-status.sh" >/dev/null 2>&1 || { echo 'Verification failed: bootstrap status helper missing.' >&2; exit 1; }
bash -n "$TMP/bootstrap-status.sh" || { echo 'Verification failed: bootstrap status helper syntax invalid.' >&2; exit 1; }
grep -q 'TCP 7800' "$TMP/bootstrap-status.sh" || { echo 'Verification failed: bootstrap status helper lacks portal listener diagnostic.' >&2; exit 1; }
xorriso -osirrox on -indev "$ISO" -extract /aimos/installer/aim-os-network-repair.sh "$TMP/network-repair.sh" >/dev/null 2>&1
xorriso -osirrox on -indev "$ISO" -extract /aimos/installer/aim-os-network-repair.service "$TMP/network-repair.service" >/dev/null 2>&1
bash -n "$TMP/network-repair.sh" || { echo 'Verification failed: network repair script syntax invalid.' >&2; exit 1; }
grep -q 'resolvectl default-route "$iface" yes' "$TMP/network-repair.sh" || { echo 'Verification failed: DNS default-route binding missing.' >&2; exit 1; }
grep -q 'direct-resolv-conf-ok' "$TMP/network-repair.sh" || { echo 'Verification failed: direct resolv.conf fallback missing.' >&2; exit 1; }
grep -q 'ln -sfn ../aim-os-network-repair.service' "$TMP/late.sh" || { echo 'Verification failed: persistent DNS repair boot link missing.' >&2; exit 1; }

# r38 retains zram dynamic-device verification.
xorriso -osirrox on -indev "$ISO" -extract /aimos/installer/aim-os-zram.sh "$TMP/zram.sh" >/dev/null 2>&1
bash -n "$TMP/zram.sh" || { echo 'Verification failed: zram helper script syntax invalid.' >&2; exit 1; }
grep -q 'modprobe zram' "$TMP/zram.sh" || { echo 'Verification failed: zram kernel-module load missing.' >&2; exit 1; }
grep -q 'zramctl --find' "$TMP/zram.sh" || { echo 'Verification failed: zram helper does not dynamically allocate a device.' >&2; exit 1; }
grep -q '/sys/class/zram-control/hot_add' "$TMP/zram.sh" || { echo 'Verification failed: zram hot_add fallback missing.' >&2; exit 1; }
if grep -q 'zramctl /dev/zram0 --algorithm' "$TMP/zram.sh"; then echo 'Verification failed: obsolete fixed /dev/zram0 zram path remains.' >&2; exit 1; fi

# r38 retains offline CA/TLS trust verification.
xorriso -osirrox on -indev "$ISO" -extract /aimos/installer/aim-os-trust-repair.sh "$TMP/trust-repair.sh" >/dev/null 2>&1
bash -n "$TMP/trust-repair.sh" || { echo 'Verification failed: TLS trust repair script syntax invalid.' >&2; exit 1; }
grep -q 'update-ca-certificates --fresh' "$TMP/trust-repair.sh" || { echo 'Verification failed: CA bundle rebuild missing.' >&2; exit 1; }
grep -q 'systemd-timesyncd.service' "$TMP/trust-repair.sh" || { echo 'Verification failed: systemd-timesyncd convergence missing.' >&2; exit 1; }
grep -q 'NTPSynchronized' "$TMP/trust-repair.sh" || { echo 'Verification failed: NTP synchronization check missing.' >&2; exit 1; }
grep -q -- '--cacert "$CA_BUNDLE" https://deb.debian.org/debian/' "$TMP/trust-repair.sh" || { echo 'Verification failed: HTTPS CA probe missing.' >&2; exit 1; }
grep -q 'Acquire::https::CAInfo "$CA_BUNDLE"' "$TMP/trust-repair.sh" || { echo 'Verification failed: APT HTTPS CAInfo pin missing.' >&2; exit 1; }
grep -q 'apt-secure-http-bootstrap' "$TMP/trust-repair.sh" || { echo 'Verification failed: signed HTTP APT bootstrap fallback missing.' >&2; exit 1; }
grep -q 'write_sources https' "$TMP/trust-repair.sh" || { echo 'Verification failed: HTTPS promotion path missing.' >&2; exit 1; }
grep -q 'signed-by=/usr/share/keyrings/debian-archive-keyring.gpg' "$TMP/trust-repair.sh" || { echo 'Verification failed: Debian archive keyring pin missing from fallback sources.' >&2; exit 1; }
grep -q 'openssl s_client' "$TMP/trust-repair.sh" || { echo 'Verification failed: OpenSSL certificate-chain probe missing.' >&2; exit 1; }
if grep -E 'Verify-Peer.*false|--insecure' "$TMP/trust-repair.sh" >/dev/null 2>&1; then echo 'Verification failed: TLS peer verification is disabled.' >&2; exit 1; fi
grep -q 'aim-os-trust-repair.sh' "$TMP/late.sh" || { echo 'Verification failed: late stage does not install trust repair.' >&2; exit 1; }

echo "ISO verification passed: $ISO"
echo "Profile: $PROFILE"
echo "Embedded AIM payload SHA256: $actual"
echo "Embedded AIM wheelhouse wheels: $wheel_count"
if [[ "$PROFILE" == slim ]]; then echo "Embedded slim repository packages: $deb_count"; fi
