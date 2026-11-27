#!/bin/sh
set -u

TARGET="${1:-/target}"
MEDIA="${2:-/cdrom/aimos}"
REPO_MEDIA="$MEDIA/repo"
# At first boot TARGET=/ and MEDIA=/opt/aim-os/bootstrap.  Building REPO_TARGET as
# "$TARGET/opt/..." would produce //opt/...; cp then sees source and destination as
# the same directory but with different strings and exits 1.  Normalize the live-root
# target explicitly, and also protect against equivalent/symlinked paths with -ef.
if [ "$TARGET" = "/" ]; then
    REPO_TARGET="/opt/aim-os/bootstrap/repo"
else
    REPO_TARGET="${TARGET%/}/opt/aim-os/bootstrap/repo"
fi
PKG_MEDIA="$MEDIA/packages"
LOG_ROOT="$TARGET/var/log"
STATE_ROOT="$TARGET/var/lib/aim-os"
GROUP_ROOT="$STATE_ROOT/slim-groups"
CRITICAL_MARKER="$STATE_ROOT/slim-local-bootstrap.critical-complete"
COMPLETE_MARKER="$STATE_ROOT/slim-local-bootstrap.complete"
PENDING_MARKER="$STATE_ROOT/slim-local-bootstrap.pending"
STATUS_FILE="$STATE_ROOT/slim-local-bootstrap.status"

log() {
    line="AIM-SLIM: $*"
    printf '%s\n' "$line" >/dev/console 2>/dev/null || true
    logger -t aim-iso-installer -- "$line" 2>/dev/null || true
    mkdir -p "$LOG_ROOT" 2>/dev/null || true
    printf '%s\n' "$line" >> "$LOG_ROOT/aim-os-slim-bootstrap.log" 2>/dev/null || true
}
fatal() { log "FATAL: $*"; return 1; }
manifest_words() {
    file="$1"
    [ -f "$file" ] || return 0
    sed 's/[[:space:]]*#.*$//' "$file" | awk 'NF {print $1}' | tr '\n' ' '
}
run_target() {
    if [ "$TARGET" = "/" ]; then
        env DEBIAN_FRONTEND=noninteractive "$@"
    else
        in-target env DEBIAN_FRONTEND=noninteractive "$@"
    fi
}
installed_pkg() {
    run_target dpkg-query -W -f='${db:Status-Abbrev}' "$1" 2>/dev/null | grep -qx 'ii '
}
verify_words() {
    words="$1"
    for p in $words; do
        installed_pkg "$p" || return 1
    done
    return 0
}

[ -d "$TARGET" ] || { fatal 'target root is not mounted'; exit 1; }
[ -s "$REPO_MEDIA/Packages.gz" ] || { fatal 'slim local repository Packages.gz is missing'; exit 1; }
[ -s "$REPO_MEDIA/SHA256SUMS" ] || { fatal 'slim local repository checksum manifest is missing'; exit 1; }
(
    cd "$REPO_MEDIA" || exit 1
    sha256sum -c SHA256SUMS >/dev/null 2>&1
) || { fatal 'slim local repository failed SHA-256 verification'; exit 1; }

mkdir -p "$REPO_TARGET" "$TARGET/etc/apt/sources.list.d" "$TARGET/etc/apt/apt.conf.d" \
    "$TARGET/etc/dpkg/dpkg.cfg.d" "$LOG_ROOT" "$STATE_ROOT" "$GROUP_ROOT" \
    || { fatal 'unable to create slim bootstrap directories'; exit 1; }

same_repo=0
if [ "$REPO_MEDIA" = "$REPO_TARGET" ]; then
    same_repo=1
elif [ -e "$REPO_MEDIA" ] && [ -e "$REPO_TARGET" ] && [ "$REPO_MEDIA" -ef "$REPO_TARGET" ]; then
    same_repo=1
fi
if [ "$same_repo" -eq 0 ]; then
    rm -rf "$REPO_TARGET"/* 2>/dev/null || true
    cp -a "$REPO_MEDIA/." "$REPO_TARGET/" || { fatal 'unable to stage slim local repository'; exit 1; }
else
    log 'slim local repository already staged at target path; reusing in place'
fi
find "$REPO_TARGET" -type d -exec chmod 0755 {} \; 2>/dev/null || true
find "$REPO_TARGET" -type f -exec chmod 0644 {} \; 2>/dev/null || true

cat > "$TARGET/etc/apt/sources.list.d/aimos-slim-local.list" <<'APTLOCAL'
deb [trusted=yes] file:/opt/aim-os/bootstrap/repo ./
APTLOCAL
cat > "$TARGET/etc/apt/apt.conf.d/90aim-os-slim" <<'APTCONF'
APT::Install-Recommends "0";
APT::Install-Suggests "0";
Acquire::Languages "none";
Dpkg::Use-Pty "0";
DPkg::Lock::Timeout "120";
APTCONF
cat > "$TARGET/etc/dpkg/dpkg.cfg.d/90aim-os-slim" <<'DPKGCONF'
path-exclude=/usr/share/man/*
path-exclude=/usr/share/info/*
path-exclude=/usr/share/doc/*
path-include=/usr/share/doc/*/copyright
DPKGCONF

APT_LOCAL_OPTS="-o Dir::Etc::sourcelist=/etc/apt/sources.list.d/aimos-slim-local.list -o Dir::Etc::sourceparts=- -o APT::Get::List-Cleanup=0 -o APT::Install-Recommends=false -o APT::Install-Suggests=false -o DPkg::Lock::Timeout=120"
printf '%s\n' 'checking-offline-package-metadata' > "$STATUS_FILE"
log 'refreshing verified embedded repository metadata (no percentage available)'
# shellcheck disable=SC2086
run_target apt-get $APT_LOCAL_OPTS update >"$LOG_ROOT/aim-os-slim-apt-update.log" 2>&1 \
    || { fatal 'embedded repository apt update failed'; exit 1; }

pending=0
install_group() {
    name="$1"; required="$2"; manifest="$3"
    words="$(manifest_words "$manifest")"
    marker="$GROUP_ROOT/$name.complete"
    logfile="$LOG_ROOT/aim-os-slim-$name.log"
    [ -n "$words" ] || {
        if [ "$required" = 1 ]; then fatal "$name package manifest is empty"; return 1; fi
        log "$name package manifest is empty; recording pending optional group"
        pending=1; rm -f "$marker"; return 0
    }
    if [ -f "$marker" ] && verify_words "$words"; then
        log "$name package group already complete"
        return 0
    fi
    rm -f "$marker"
    printf '%s\n' "$name-installing" > "$STATUS_FILE"
    log "installing $name package group from embedded repository (may take several minutes; see aim-os-bootstrap-status)"
    # shellcheck disable=SC2086
    if ! run_target apt-get $APT_LOCAL_OPTS -y install $words >"$logfile" 2>&1; then
        log "$name package group first attempt failed; repairing dpkg state and retrying once"
        run_target dpkg --configure -a >>"$logfile" 2>&1 || true
        # shellcheck disable=SC2086
        run_target apt-get $APT_LOCAL_OPTS -y -f install >>"$logfile" 2>&1 || true
        # shellcheck disable=SC2086
        if ! run_target apt-get $APT_LOCAL_OPTS -y install $words >>"$logfile" 2>&1; then
            if [ "$required" = 1 ]; then fatal "$name package group installation failed after repair/retry"; return 1; fi
            log "$name package group remains pending; control-plane bootstrap will continue"
            pending=1
            return 0
        fi
    fi
    if ! verify_words "$words"; then
        if [ "$required" = 1 ]; then fatal "$name package group did not verify after installation"; return 1; fi
        log "$name package group verification incomplete; control-plane bootstrap will continue"
        pending=1
        return 0
    fi
    : > "$marker"
    printf '%s\n' "$name-verified" > "$STATUS_FILE"
    log "$name package group verified"
    return 0
}

# The AIM control plane depends only on the critical tier. Everything else is
# independently convergent and must never prevent the embedded AIM release from
# being installed and exposing the Control Center.
install_group critical 1 "$PKG_MEDIA/slim-core.txt" || exit 1
: > "$CRITICAL_MARKER"

log 'rebuilding system CA trust store from the critical offline ca-certificates payload'
run_target /usr/sbin/update-ca-certificates --fresh >"$LOG_ROOT/aim-os-ca-certificates.log" 2>&1 \
    || { fatal 'unable to rebuild CA certificate trust store'; exit 1; }
[ -s "$TARGET/etc/ssl/certs/ca-certificates.crt" ] || { fatal 'CA certificate bundle is missing after rebuild'; exit 1; }
cert_count="$(grep -c '^-----BEGIN CERTIFICATE-----$' "$TARGET/etc/ssl/certs/ca-certificates.crt" 2>/dev/null || true)"
case "$cert_count" in ''|*[!0-9]*) cert_count=0 ;; esac
[ "$cert_count" -ge 50 ] || { fatal "CA certificate bundle contains too few certificates: $cert_count"; exit 1; }
log "system CA trust store ready with $cert_count certificates"

# HF12: the critical runtime and CA bundle are enough for the offline Web UI.
# Maintenance already retries the retained full repository independently.
if [ "${3:-}" = --critical-only ]; then
    : > "$PENDING_MARKER"
    printf '%s\n' critical-ready-baseline-pending > "$STATUS_FILE"
    log 'critical runtime ready; optional baseline deferred until background maintenance'
    exit 0
fi

install_group management 0 "$PKG_MEDIA/slim-management.txt"
install_group hardware 0 "$PKG_MEDIA/slim-hardware.txt"
if installed_pkg linux-headers-amd64; then
    newest_kernel="$(find "$TARGET/lib/modules" -mindepth 1 -maxdepth 1 -type d -printf '%f\n' 2>/dev/null | sort -V | tail -n1 || true)"
    if [ -n "$newest_kernel" ] && [ -d "$TARGET/usr/src/linux-headers-$newest_kernel" ]; then
        log "kernel headers ready for newest installed kernel: $newest_kernel"
    else
        log 'linux-headers-amd64 is installed; exact running-kernel headers will converge with the kernel metapackage/reboot cycle'
    fi
fi
install_group wifi 0 "$PKG_MEDIA/slim-wifi.txt"
install_group network-tools 0 "$PKG_MEDIA/slim-network-tools.txt"
install_group trust 0 "$PKG_MEDIA/slim-trust.txt"

repo_has_package() { gzip -dc "$REPO_TARGET/Packages.gz" 2>/dev/null | grep -Fxq "Package: $1"; }
firmware_pending=0
firmware_marker="$GROUP_ROOT/network-firmware.complete"
rm -f "$firmware_marker"
firmware_list=""
for manifest in "$PKG_MEDIA/slim-wifi-firmware.txt" "$PKG_MEDIA/slim-network-firmware.txt" "$PKG_MEDIA/slim-network-firmware-modern.txt"; do
    for pkg in $(manifest_words "$manifest"); do
        repo_has_package "$pkg" || continue
        case " $firmware_list " in *" $pkg "*) ;; *) firmware_list="$firmware_list $pkg" ;; esac
    done
done
printf '%s\n' 'network-firmware-detection' > "$STATUS_FILE"
log 'detecting network firmware and matching available devices; this is optional background work'
for pkg in $firmware_list; do
    if installed_pkg "$pkg"; then continue; fi
    log "installing network firmware package $pkg"
    # shellcheck disable=SC2086
    if ! run_target apt-get $APT_LOCAL_OPTS -y install "$pkg" >>"$LOG_ROOT/aim-os-slim-firmware.log" 2>&1; then
        run_target dpkg --configure -a >>"$LOG_ROOT/aim-os-slim-firmware.log" 2>&1 || true
        # shellcheck disable=SC2086
        run_target apt-get $APT_LOCAL_OPTS -y -f install >>"$LOG_ROOT/aim-os-slim-firmware.log" 2>&1 || true
        # shellcheck disable=SC2086
        run_target apt-get $APT_LOCAL_OPTS -y install "$pkg" >>"$LOG_ROOT/aim-os-slim-firmware.log" 2>&1 || true
    fi
    installed_pkg "$pkg" || { log "network firmware package remains pending: $pkg"; firmware_pending=1; }
done
if [ "$firmware_pending" -eq 0 ]; then : > "$firmware_marker"; else pending=1; fi
run_target depmod -a >/dev/null 2>&1 || true
if run_target sh -c 'command -v update-initramfs >/dev/null 2>&1'; then run_target update-initramfs -u -k all >/dev/null 2>&1 || true; fi

microcode=""
if grep -q 'GenuineIntel' /proc/cpuinfo 2>/dev/null; then microcode="intel-microcode";
elif grep -q 'AuthenticAMD' /proc/cpuinfo 2>/dev/null; then microcode="amd64-microcode"; fi
if [ -n "$microcode" ] && repo_has_package "$microcode"; then
    if ! installed_pkg "$microcode"; then
        log "installing CPU microcode package $microcode"
        # shellcheck disable=SC2086
        run_target apt-get $APT_LOCAL_OPTS -y install "$microcode" >"$LOG_ROOT/aim-os-slim-microcode.log" 2>&1 || true
    fi
    if installed_pkg "$microcode"; then : > "$GROUP_ROOT/microcode.complete"; else pending=1; log "microcode package remains pending: $microcode"; fi
else
    : > "$GROUP_ROOT/microcode.complete"
fi

run_target apt-get clean >/dev/null 2>&1 || true
rm -rf "$TARGET/var/lib/apt/lists"/* 2>/dev/null || true
find "$TARGET/usr/share/man" -mindepth 1 -delete 2>/dev/null || true
find "$TARGET/usr/share/info" -mindepth 1 -delete 2>/dev/null || true
if [ -d "$TARGET/usr/share/doc" ]; then
    find "$TARGET/usr/share/doc" -type f ! -name copyright -delete 2>/dev/null || true
    find "$TARGET/usr/share/doc" -type d -empty -delete 2>/dev/null || true
fi

for marker in critical management hardware wifi network-tools trust network-firmware microcode; do
    [ -f "$GROUP_ROOT/$marker.complete" ] || pending=1
done
if [ "$pending" -eq 0 ]; then
    rm -f "$PENDING_MARKER"
    : > "$COMPLETE_MARKER"
    printf '%s\n' complete > "$STATUS_FILE"
    log 'complete offline runtime/network/firmware baseline installed and verified'
else
    rm -f "$COMPLETE_MARKER"
    : > "$PENDING_MARKER"
    printf '%s\n' critical-ready-baseline-pending > "$STATUS_FILE"
    log 'control-plane critical runtime is ready; noncritical baseline items remain pending for automatic retry'
fi
exit 0
