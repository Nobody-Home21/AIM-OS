#!/bin/sh
set -u

TARGET=/target
INSTALLER_STATE=/var/lib/aimos-installer
MEDIA=/cdrom/aimos
PROFILE='@@PROFILE@@'
DEBIAN_SUITE='@@DEBIAN_SUITE@@'
DEBIAN_MIRROR='@@DEBIAN_MIRROR@@'
LATE_LOG="$TARGET/var/log/aim-os-installer-late.log"

log() {
    line="AIM-ISO: $*"
    printf '%s\n' "$line" >/dev/console 2>/dev/null || true
    logger -t aim-iso-installer -- "$*" 2>/dev/null || true
    if [ -d "$TARGET" ]; then
        mkdir -p "$TARGET/var/log" 2>/dev/null || true
        printf '%s\n' "$line" >> "$LATE_LOG" 2>/dev/null || true
    fi
}
fatal() { log "FATAL: $*"; exit 1; }
stage() {
    # Steps count ISO payload staging ONLY. Debian installation and first-boot
    # convergence have separate lifecycles and are not included in this counter.
    log "ISO payload staging [$1/6] $2 (OS installation not finished)"
}

[ -d "$TARGET" ] || fatal '/target is not mounted'
mkdir -p "$TARGET/var/log" || fatal 'unable to create target log directory'
stage 1 'Selecting machine role and verifying embedded installation assets'
sh /cdrom/aimos/installer/select-role.sh || fatal 'role selection failed'
log 'r45 late stage started: staging verified AIM payload, offline Python wheelhouse, tiered runtime, NIC/DNS/TLS recovery, and boot activation'

[ -f "$MEDIA/payload/AIM-OS.zip" ] || fatal 'embedded AIM OS payload is missing'
[ -f "$MEDIA/payload/AIM-OS.zip.sha256" ] || fatal 'embedded AIM OS payload checksum is missing'
[ -s "$MEDIA/payload/AIM-OS.preflight.json" ] || fatal 'embedded AIM OS payload preflight is missing'
[ -s "$MEDIA/wheelhouse/SHA256SUMS" ] || fatal 'embedded AIM Python wheelhouse checksum manifest is missing'
[ -s "$MEDIA/wheelhouse/wheelhouse-info.json" ] || fatal 'embedded AIM Python wheelhouse metadata is missing'
expected="$(awk 'NR==1 {print $1}' "$MEDIA/payload/AIM-OS.zip.sha256")"
actual="$(sha256sum "$MEDIA/payload/AIM-OS.zip" | awk '{print $1}')"
[ "$expected" = "$actual" ] || fatal 'embedded AIM OS payload failed SHA-256 verification'
log 'AIM payload integrity verified'
(cd "$MEDIA/wheelhouse" && sha256sum -c SHA256SUMS >/dev/null 2>&1) || fatal 'embedded AIM Python wheelhouse failed SHA-256 verification'
log 'AIM offline Python wheelhouse integrity verified'

stage 2 'Configuring hostname, network defaults and protected bootstrap identity'
host="$(cat "$INSTALLER_STATE/hostname" 2>/dev/null || true)"
case "$host" in aim-[a-z0-9][a-z0-9]*) ;; *) host="aim-$(tr -dc 'a-z0-9' </dev/urandom | head -c 10 || true)" ;; esac
[ -n "$host" ] || host=aim-node0000000
printf '%s\n' "$host" > "$TARGET/etc/hostname" || fatal 'unable to write hostname'
if ! grep -qE '^[[:space:]]*127\.0\.1\.1[[:space:]]' "$TARGET/etc/hosts" 2>/dev/null; then
    printf '127.0.1.1\t%s\n' "$host" >> "$TARGET/etc/hosts" || fatal 'unable to update hosts file'
else
    sed -i "s/^[[:space:]]*127\\.0\\.1\\.1.*/127.0.1.1\\t$host/" "$TARGET/etc/hosts" || fatal 'unable to update hosts file'
fi

: > "$TARGET/etc/machine-id" || fatal 'unable to reset machine-id'
rm -f "$TARGET/var/lib/dbus/machine-id" 2>/dev/null || true
mkdir -p "$TARGET/var/log/journal" || fatal 'unable to create persistent journal directory'

mkdir -p "$TARGET/etc/systemd/network" "$TARGET/etc/network" || fatal 'unable to create network configuration directories'
cp "$MEDIA/installer/20-aim-wired-dhcp.network" "$TARGET/etc/systemd/network/20-aim-wired-dhcp.network" || fatal 'unable to stage wired DHCP configuration'
cp "$MEDIA/installer/25-aim-wireless-dhcp.network" "$TARGET/etc/systemd/network/25-aim-wireless-dhcp.network" || fatal 'unable to stage wireless DHCP configuration'
cat > "$TARGET/etc/network/interfaces" <<'NETEOF'
auto lo
iface lo inet loopback
NETEOF

mkdir -p "$TARGET/opt/aim-os/bootstrap" "$TARGET/usr/local/sbin" "$TARGET/etc/systemd/system" "$TARGET/var/lib/aim-os" || fatal 'unable to create AIM bootstrap directories'
# r45 first-run administration: create a unique per-install bootstrap credential
# in the installed target, never in the reusable ISO image. The local agetty
# login screen renders this credential only until Control Center replaces it.
stage 3 'Copying verified AIM OS runtime, application payload and Python wheelhouse'
mkdir -p "$TARGET/etc/issue.d" "$TARGET/var/lib/aim-os" || fatal 'unable to create administrator bootstrap directories'
bootstrap_key_file="$TARGET/var/lib/aim-os/bootstrap-admin.key"
bootstrap_complete_file="$TARGET/var/lib/aim-os/bootstrap-admin.complete"
bootstrap_issue_file="$TARGET/etc/issue.d/90-aim-os-admin-bootstrap.issue"
selected_role="$(cat /var/lib/aimos-installer/node-role 2>/dev/null || echo unconfigured)"
if [ "$selected_role" = orchestrator ] && [ ! -f "$bootstrap_complete_file" ]; then
    bootstrap_key=""
    if [ -s "$bootstrap_key_file" ]; then
        IFS= read -r bootstrap_key < "$bootstrap_key_file" || true
    fi
    case "$bootstrap_key" in aim-bootstrap-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]) ;;
      *)
        bootstrap_seed="$(dd if=/dev/urandom bs=32 count=1 2>/dev/null | sha256sum | awk '{print substr($1,1,32)}')"
        case "$bootstrap_seed" in [0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]) ;; *) fatal 'kernel CSPRNG did not produce a valid administrator bootstrap credential' ;; esac
        bootstrap_key="aim-bootstrap-$bootstrap_seed"
        ( umask 077
        printf '%s\n' "$bootstrap_key" > "$bootstrap_key_file" || fatal 'unable to stage administrator bootstrap credential'
        chmod 0600 "$bootstrap_key_file" || exit 1
        ) || fatal 'unable to stage protected administrator bootstrap credential'
        ;;
    esac
    cat > "$bootstrap_issue_file" <<ISSUEEOF

===============================================================
 AIM OS FIRST-RUN ADMINISTRATION
 Control Center:       http://\\4:7800/control
 Temporary Admin Key: $bootstrap_key
 Availability: installation may still be running; check aim-os-bootstrap-status.
 Required action: once ready, sign in and replace this one-time key.
 The temporary key is permanently retired after successful replacement.
===============================================================

ISSUEEOF
    chmod 0644 "$bootstrap_issue_file" || fatal 'unable to stage administrator bootstrap login banner'
    unset bootstrap_key bootstrap_seed
else
    rm -f "$bootstrap_key_file" "$bootstrap_issue_file" 2>/dev/null || true
fi
mkdir -p "$TARGET/opt/aim-os/bootstrap/runtime" || fatal 'unable to create offline runtime directory'
cp -a "$MEDIA/runtime/." "$TARGET/opt/aim-os/bootstrap/runtime/" || fatal 'unable to stage offline runtime'
cp "$MEDIA/compute-bundle.conf" "$TARGET/etc/aim-os-compute-bundle" || fatal 'unable to stage compute selection'
cp "$MEDIA/install-disk.conf" "$TARGET/etc/aim-os-install-disk" || fatal 'unable to stage disk selection'
cp "$MEDIA/payload/AIM-OS.zip" "$TARGET/opt/aim-os/bootstrap/AIM-OS.zip" || fatal 'unable to stage AIM payload'
printf '%s  %s\n' "$expected" '/opt/aim-os/bootstrap/AIM-OS.zip' > "$TARGET/opt/aim-os/bootstrap/AIM-OS.zip.sha256" || fatal 'unable to stage AIM payload checksum'
cp "$MEDIA/payload/AIM-OS.preflight.json" "$TARGET/opt/aim-os/bootstrap/AIM-OS.preflight.json" || fatal 'unable to stage AIM payload preflight'
mkdir -p "$TARGET/opt/aim-os/bootstrap/wheelhouse" || fatal 'unable to create AIM wheelhouse directory'
cp -a "$MEDIA/wheelhouse/." "$TARGET/opt/aim-os/bootstrap/wheelhouse/" || fatal 'unable to stage AIM Python wheelhouse'

# r27 deliberately does not execute apt/dpkg from d-i late_command. Stage the verified
# local repository and manifests for first boot, where package installation runs in the
# actual installed OS rather than through in-target/chroot.
stage 4 'Staging the verified offline Debian repository and hardware firmware'
if [ "$PROFILE" = slim ]; then
    [ -s "$MEDIA/repo/Packages.gz" ] || fatal 'slim local repository Packages.gz is missing'
    [ -s "$MEDIA/repo/SHA256SUMS" ] || fatal 'slim local repository checksum manifest is missing'
    log 'verifying slim local repository with d-i portable sha256sum -c'
    (cd "$MEDIA/repo" && sha256sum -c SHA256SUMS >/dev/null 2>&1) || fatal 'slim local repository failed SHA-256 verification'
    log 'slim local repository checksum verification passed'
    mkdir -p "$TARGET/opt/aim-os/bootstrap/repo" "$TARGET/opt/aim-os/bootstrap/packages" || fatal 'unable to create staged slim repository directories'
    cp -a "$MEDIA/repo/." "$TARGET/opt/aim-os/bootstrap/repo/" || fatal 'unable to stage slim package repository'
    cp "$MEDIA/packages/"*.txt "$TARGET/opt/aim-os/bootstrap/packages/" || fatal 'unable to stage slim package manifests'
    cp "$MEDIA/packages/network-driver-modules-amd64.list" "$TARGET/opt/aim-os/bootstrap/packages/" || fatal 'unable to stage network driver module contract'
    if [ -d "$MEDIA/license-gated-firmware" ]; then
        mkdir -p "$TARGET/opt/aim-os/license-gated-firmware" || fatal 'unable to create license-gated firmware directory'
        cp -a "$MEDIA/license-gated-firmware/." "$TARGET/opt/aim-os/license-gated-firmware/" || fatal 'unable to stage license-gated firmware'
        log 'license-gated legacy firmware staged offline without automatic acceptance or installation'
    fi
    cp "$MEDIA/installer/install-slim-base.sh" "$TARGET/usr/local/sbin/aim-os-install-slim-base" || fatal 'unable to stage first-boot slim installer'
    chmod 0755 "$TARGET/usr/local/sbin/aim-os-install-slim-base" || fatal 'unable to mark first-boot slim installer executable'
    : > "$TARGET/var/lib/aim-os/slim-local-bootstrap.pending"
    log 'verified slim repository staged for first real boot'
fi

stage 5 'Configuring package sources and first-boot services'
mkdir -p "$TARGET/etc/apt/sources.list.d" || fatal 'unable to create apt source directory'
rm -f "$TARGET/etc/apt/sources.list.d/debian.sources" 2>/dev/null || true
bootstrap_mirror="$DEBIAN_MIRROR"
case "$bootstrap_mirror" in https://*) bootstrap_mirror="http://${bootstrap_mirror#https://}" ;; esac
cat > "$TARGET/etc/apt/sources.list" <<APTNET
# AIM OS managed Debian repositories. Start with signed HTTP transport so a bad
# CA store or clock cannot prevent package recovery. Runtime trust repair switches
# to HTTPS after the system CA bundle validates deb.debian.org successfully.
deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] $bootstrap_mirror $DEBIAN_SUITE main contrib non-free non-free-firmware
deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] $bootstrap_mirror $DEBIAN_SUITE-updates main contrib non-free non-free-firmware
deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] http://deb.debian.org/debian-security $DEBIAN_SUITE-security main contrib non-free non-free-firmware
APTNET
printf '%s\n' "$DEBIAN_SUITE" > "$TARGET/etc/aim-os-debian-suite" || fatal 'unable to record Debian suite'
printf '%s\n' "$DEBIAN_MIRROR" > "$TARGET/etc/aim-os-debian-mirror" || fatal 'unable to record Debian mirror'

for f in aim-os-firstboot.sh aim-os-network-repair.sh aim-os-trust-repair.sh aim-os-zram.sh aim-os-wifi-autostart.sh aim-os-update.sh aim-os-bootstrap-status.sh aim-os-setup.sh; do
    cp "$MEDIA/installer/$f" "$TARGET/usr/local/sbin/${f%.sh}" || fatal "unable to stage $f"
    chmod 0755 "$TARGET/usr/local/sbin/${f%.sh}" || fatal "unable to chmod $f"
done
for f in aim-os-firstboot.service aim-os-firstboot.timer aim-os-network-repair.service aim-os-zram.service aim-os-wifi-autostart.service aim-os-update.service aim-os-update.timer; do
    cp "$MEDIA/installer/$f" "$TARGET/etc/systemd/system/$f" || fatal "unable to stage $f"
done
printf '%s\n' '@@AIM_ROLE@@' > "$TARGET/etc/aim-os-iso-role" || fatal 'unable to stage AIM role'
mkdir -p "$TARGET/etc/aim-os" "$TARGET/etc/profile.d" || fatal 'unable to stage role directories'
chmod 0755 "$TARGET/etc/aim-os" || fatal 'unable to make role configuration traversable by services'
printf '%s\n' "$selected_role" > "$TARGET/etc/aim-os/requested-role" || fatal 'unable to stage selected role'
cat > "$TARGET/etc/profile.d/89-aim-os-setup.sh" <<'SETUPLOGIN'
if [ "$(id -u)" = 0 ] && [ -t 0 ] && [ -t 1 ] && [ ! -f /etc/aim-os/node.json ] && ! grep -Eq '^(orchestrator|collaborator)$' /etc/aim-os/requested-role 2>/dev/null; then
    /usr/local/sbin/aim-os-setup || true
fi
SETUPLOGIN
chmod 0644 "$TARGET/etc/profile.d/89-aim-os-setup.sh"

printf '%s\n' "$PROFILE" > "$TARGET/etc/aim-os-image-profile" || fatal 'unable to stage image profile'

mkdir -p "$TARGET/etc/systemd/resolved.conf.d" || fatal 'unable to create resolved configuration directory'
cat > "$TARGET/etc/systemd/resolved.conf.d/60-aim-os.conf" <<'RESOLVEDCONF'
[Resolve]
FallbackDNS=1.1.1.1 8.8.8.8 9.9.9.9
DNSSEC=allow-downgrade
DNSStubListener=yes
LLMNR=no
MulticastDNS=no
RESOLVEDCONF

mkdir -p "$TARGET/etc/wpa_supplicant" || fatal 'unable to create Wi-Fi configuration directory'
if [ ! -f "$TARGET/etc/wpa_supplicant/wpa_supplicant.conf" ]; then
    cat > "$TARGET/etc/wpa_supplicant/wpa_supplicant.conf" <<'WPAEOF'
ctrl_interface=DIR=/run/wpa_supplicant GROUP=netdev
update_config=1
country=US
WPAEOF
    chmod 0600 "$TARGET/etc/wpa_supplicant/wpa_supplicant.conf" || fatal 'unable to protect Wi-Fi configuration'
fi

mkdir -p "$TARGET/etc/ssh/sshd_config.d" || fatal 'unable to create SSH configuration directory'
cp "$MEDIA/installer/99-aim-os-headless.conf" "$TARGET/etc/ssh/sshd_config.d/99-aim-os-headless.conf" || fatal 'unable to stage SSH policy'

rootdev="$(awk '$2=="/target" {print $1; exit}' /proc/mounts 2>/dev/null || true)"
if [ -n "$rootdev" ] && command -v tune2fs >/dev/null 2>&1; then tune2fs -L AIMROOT -m 1 "$rootdev" >/dev/null 2>&1 || true; fi

mkdir -p "$TARGET/etc/default/grub.d" || fatal 'unable to create GRUB configuration directory'
cat > "$TARGET/etc/default/grub.d/90-aim-os-headless.cfg" <<'GRUBEOF'
GRUB_CMDLINE_LINUX_DEFAULT="console=tty0"
GRUB_TERMINAL="console"
GRUBEOF

# r23 does not depend on systemctl succeeding inside the installer chroot. Link the
# AIM first-boot service/timer directly into the target so recovery runs on every boot.
mkdir -p "$TARGET/etc/systemd/system/multi-user.target.wants" "$TARGET/etc/systemd/system/timers.target.wants" || fatal 'unable to create systemd wants directories'
ln -sfn ../aim-os-network-repair.service "$TARGET/etc/systemd/system/multi-user.target.wants/aim-os-network-repair.service" || fatal 'unable to enable network/DNS repair service'
ln -sfn ../aim-os-firstboot.service "$TARGET/etc/systemd/system/multi-user.target.wants/aim-os-firstboot.service" || fatal 'unable to enable first-boot service'
ln -sfn ../aim-os-firstboot.timer "$TARGET/etc/systemd/system/timers.target.wants/aim-os-firstboot.timer" || fatal 'unable to enable first-boot retry timer'
ln -sfn ../aim-os-zram.service "$TARGET/etc/systemd/system/multi-user.target.wants/aim-os-zram.service" || fatal 'unable to enable zram service'

# Start networkd independently of the package phase whenever the minimal base carries
# the vendor unit. First boot repeats this activation after the real system starts.
networkd_unit=''
for candidate in /usr/lib/systemd/system/systemd-networkd.service /lib/systemd/system/systemd-networkd.service; do
    if [ -f "$TARGET$candidate" ]; then networkd_unit="$candidate"; break; fi
done
if [ -n "$networkd_unit" ]; then
    ln -sfn "$networkd_unit" "$TARGET/etc/systemd/system/multi-user.target.wants/systemd-networkd.service" || fatal 'unable to enable systemd-networkd'
    log "systemd-networkd boot link staged from $networkd_unit"
else
    log 'systemd-networkd vendor unit not present in minimal base; first boot will retry after local package convergence'
fi

stage 6 'Final boot configuration, progress banner and installation record'
if ! in-target update-grub >"$TARGET/var/log/aim-os-update-grub.log" 2>&1; then
    log 'WARNING: update-grub returned an error. Debian Installer manages its own bootloader; review /var/log/aim-os-update-grub.log after reboot.'
fi

cat > "$TARGET/var/lib/aim-os/iso-install-v44.json" <<JSONEOF
{"schema":"aim-os-iso-install-v44","hostname":"$host","aim_payload_sha256":"$expected","role":"@@AIM_ROLE@@","profile":"$PROFILE","debian_suite":"$DEBIAN_SUITE","network_policy":"systemd-networkd-dhcp-ethernet-wifi","package_phase":"first-real-boot-tiered-local-repo","aim_python":"offline-wheelhouse-first","boot_recovery":"direct-service-timer-links-network-first-apt-repair","installed":true}
JSONEOF

cat > "$TARGET/etc/issue.d/88-aim-os-install-progress.issue" <<'ISSUEPROGRESS'

AIM OS: the ISO installer only stages the OS and offline payload.
After reboot, first-boot package setup, hardware/firmware detection and
Control Center readiness checks continue automatically.
Check progress with: aim-os-bootstrap-status --diagnose

ISSUEPROGRESS
chmod 0644 "$TARGET/etc/issue.d/88-aim-os-install-progress.issue" || fatal 'unable to stage progress login message'
log "ISO payload staging complete for $host, but AIM OS installation is NOT finished. Reboot into installed system; first-boot package installation, NIC/firmware discovery and Control Center checks will continue. Monitor: aim-os-bootstrap-status --diagnose"
exit 0
