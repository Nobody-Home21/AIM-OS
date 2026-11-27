#!/bin/sh
set -eu

STATE_DIR=/var/lib/aimos-installer
mkdir -p "$STATE_DIR"

log() {
    line="AIM-ISO: $*"
    printf '%s\n' "$line" >/dev/console 2>/dev/null || true
    logger -t aimos-installer "$line" 2>/dev/null || true
}

fatal() {
    log "FATAL: $*"
    printf '\nAIM OS unattended installer stopped: %s\n' "$*" >/dev/console 2>/dev/null || true
    exit 1
}

parent_disk_name() {
    name="$1"
    [ -e "/sys/class/block/$name" ] || { printf '%s' "$name"; return; }
    if [ -f "/sys/class/block/$name/partition" ]; then
        path="$(readlink -f "/sys/class/block/$name")"
        basename "$(dirname "$path")"
    else
        printf '%s' "$name"
    fi
}

label_of() {
    dev="$1"
    command -v blkid >/dev/null 2>&1 || return 0
    blkid -c /dev/null -s LABEL -o value "$dev" 2>/dev/null || true
}

selected_has_aimroot() {
    disk="$1"
    name="$(basename "$disk")"
    [ "$(label_of "$disk")" = "AIMROOT" ] && return 0
    for node in "/sys/class/block/$name/$name"*; do
        [ -f "$node/partition" ] || continue
        pdev="/dev/$(basename "$node")"
        [ -b "$pdev" ] || continue
        [ "$(label_of "$pdev")" = "AIMROOT" ] && return 0
    done
    return 1
}

wipe_selected_disk_signatures() {
    disk="$1"
    name="$(basename "$disk")"
    sectors="$(cat "/sys/class/block/$name/size" 2>/dev/null || echo 0)"

    # Full destructive reinstall cleanup: erase signatures from every existing
    # child partition before erasing the parent disk partition table/signature
    # zones. This prevents stale ext4/LVM/RAID metadata from surviving a rerun.
    for node in "/sys/class/block/$name/$name"*; do
        [ -f "$node/partition" ] || continue
        pdev="/dev/$(basename "$node")"
        [ -b "$pdev" ] || continue
        umount "$pdev" >/dev/null 2>&1 || true
        swapoff "$pdev" >/dev/null 2>&1 || true
        if command -v wipefs >/dev/null 2>&1; then
            wipefs -a -f "$pdev" >/dev/null 2>&1 || true
        fi
        dd if=/dev/zero of="$pdev" bs=1M count=4 >/dev/null 2>&1 || true
    done

    # Prefer util-linux wipefs when present. The fallback zeros both GPT/signature
    # zones without depending on shell integer width for large disks.
    if command -v wipefs >/dev/null 2>&1; then
        wipefs -a -f "$disk" >/dev/null 2>&1 || true
    fi

    dd if=/dev/zero of="$disk" bs=1M count=16 >/dev/null 2>&1 || fatal "unable to clear the beginning of $disk"

    case "$sectors" in
        ''|*[!0-9]*) sectors=0 ;;
    esac
    if [ "$sectors" != "0" ]; then
        end_mib="$(awk -v sectors="$sectors" 'BEGIN { m=int(sectors/2048)-16; if (m<16) m=16; print m }')"
        dd if=/dev/zero of="$disk" bs=1M seek="$end_mib" count=16 >/dev/null 2>&1 || true
    fi

    sync
    if command -v blockdev >/dev/null 2>&1; then
        blockdev --rereadpt "$disk" >/dev/null 2>&1 || true
    fi
}

log 'r38 partman early hook active; selecting target disk and auto-detecting AIM OS reinstall state'

media_source="$(awk '$2=="/cdrom" {print $1; exit}' /proc/mounts 2>/dev/null || true)"
media_disk=""
case "$media_source" in
    /dev/*)
        media_name="$(basename "$media_source")"
        media_disk="$(parent_disk_name "$media_name")"
        ;;
esac

requested_disk="$(sed -n 's/.*[[:space:]]aim\.disk=\([^[:space:]]*\).*/\1/p' /proc/cmdline | head -n1)"
if [ -z "$requested_disk" ]; then requested_disk="$(cat /aimos/install-disk.conf 2>/dev/null || true)"; fi
if [ "$requested_disk" = auto-single ]; then requested_disk=""; fi
if [ -n "$requested_disk" ]; then requested_disk="$(readlink -f "$requested_disk")"; fi
eligible_count=0
best=""
best_sectors=0
best_aimroot=""
best_aimroot_sectors=0

# list-devices is Debian Installer's canonical block-device inventory. If no
# explicit aim.disk override is supplied, an eligible disk already containing
# AIMROOT is preferred over every fresh disk. This makes rerunning the live
# installer automatically target the existing AIM OS installation instead of an
# unrelated larger data disk.
for dev in $(list-devices disk 2>/dev/null || true); do
    [ -b "$dev" ] || continue
    name="$(basename "$dev")"
    [ "$name" = "$media_disk" ] && continue
    case "$name" in
        loop*|ram*|sr*|fd*|dm-*|md*) continue ;;
    esac
    [ "$(cat "/sys/class/block/$name/removable" 2>/dev/null || echo 1)" = "0" ] || continue
    [ "$(cat "/sys/class/block/$name/ro" 2>/dev/null || echo 1)" = "0" ] || continue
    sectors="$(cat "/sys/class/block/$name/size" 2>/dev/null || echo 0)"
    case "$sectors" in *[!0-9]*|'') sectors=0 ;; esac
    [ "$sectors" -ge 16777216 ] || continue

    eligible_count=$((eligible_count + 1))
    if [ -n "$requested_disk" ]; then
        if [ "$dev" = "$requested_disk" ]; then
            best="$dev"
            best_sectors="$sectors"
            break
        fi
        continue
    fi

    if selected_has_aimroot "$dev" && [ "$sectors" -gt "$best_aimroot_sectors" ]; then
        best_aimroot="$dev"
        best_aimroot_sectors="$sectors"
    fi

    if [ "$sectors" -gt "$best_sectors" ]; then
        best="$dev"
        best_sectors="$sectors"
    fi
done

if [ -n "$requested_disk" ] && [ -z "$best" ]; then
    fatal "aim.disk=$requested_disk was requested but is not an eligible internal disk >= 8 GiB"
fi

if [ -z "$requested_disk" ] && [ "$eligible_count" -gt 1 ]; then
    fatal 'multiple internal disks found; rebuild with an explicit target disk or boot with aim.disk=/dev/disk/by-id/...'
fi

if [ -z "$requested_disk" ] && [ -n "$best_aimroot" ]; then
    best="$best_aimroot"
    best_sectors="$best_aimroot_sectors"
fi

[ -n "$best" ] || fatal "no eligible internal disk >= 8 GiB was found"

install_mode="fresh-install"
if selected_has_aimroot "$best"; then
    install_mode="automatic-destructive-reinstall"
    log "existing AIMROOT filesystem detected on $best; automatically entering full destructive firmware-aware reinstall"
else
    log "no existing AIMROOT filesystem detected on $best; performing fresh destructive installation"
fi

log "selected target disk $best; mode=$install_mode; clearing child and parent partition/LVM/RAID/filesystem signatures before partman scan"
wipe_selected_disk_signatures "$best"

rand="$(tr -dc 'a-z0-9' </dev/urandom | head -c 10 || true)"
[ "${#rand}" -eq 10 ] || rand="$(date +%s 2>/dev/null | tail -c 11)"
hostname="aim-$rand"
printf '%s\n' "$hostname" > "$STATE_DIR/hostname"
printf '%s\n' "$best" > "$STATE_DIR/target-disk"
printf '%s\n' "$install_mode" > "$STATE_DIR/install-mode"

if command -v debconf-set >/dev/null 2>&1; then
    debconf-set partman-auto/disk "$best"
    debconf-set partman-auto/method regular
    debconf-set partman-auto/choose_recipe aimos-root
    debconf-set grub-installer/bootdev "$best"
    debconf-set netcfg/get_hostname "$hostname"
    debconf-set netcfg/hostname "$hostname"
    debconf-set netcfg/get_domain "local"

    if [ -d /sys/firmware/efi ]; then
        recipe='aimos-root :: 768 788 1024 free $primary{ } $iflabel{ gpt } $reusemethod{ } method{ efi } format{ } . 2048 10000 -1 ext4 $primary{ } method{ format } format{ } use_filesystem{ } filesystem{ ext4 } label{ AIMROOT } options/noatime{ noatime } mountpoint{ / } .'
    else
        recipe='aimos-root :: 1 1 1 free $primary{ } $iflabel{ gpt } $reusemethod{ } method{ biosgrub } . 2048 10000 -1 ext4 $primary{ } $bootable{ } method{ format } format{ } use_filesystem{ } filesystem{ ext4 } label{ AIMROOT } options/noatime{ noatime } mountpoint{ / } .'
    fi
    debconf-set partman-auto/expert_recipe "$recipe"
fi

hostname "$hostname" 2>/dev/null || true
log "r38 partman early hook complete; target=$best mode=$install_mode hostname=$hostname; entering regular GPT/ext4 partitioner"
exit 0
