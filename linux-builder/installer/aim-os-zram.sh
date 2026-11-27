#!/usr/bin/env bash
set -Eeuo pipefail

log(){ printf '%s\n' "aim-os-zram: $*" >&2; }

command -v zramctl >/dev/null 2>&1 || { log 'zramctl unavailable; skipping zram'; exit 0; }
command -v mkswap >/dev/null 2>&1 || { log 'mkswap unavailable; skipping zram'; exit 0; }
command -v swapon >/dev/null 2>&1 || { log 'swapon unavailable; skipping zram'; exit 0; }
command -v modprobe >/dev/null 2>&1 || { log 'modprobe unavailable; skipping zram'; exit 0; }

# Do not create a second compressed swap device if another zram manager already
# activated one. AIM OS only needs one bounded zram swap area.
if swapon --show=NAME --noheadings 2>/dev/null | awk '$1 ~ /^\/dev\/zram[0-9]+$/ { found=1 } END { exit found ? 0 : 1 }'; then
    log 'zram swap is already active'
    exit 0
fi

# Load the kernel driver, but do not assume that loading it pre-creates
# /dev/zram0. Modern kernels support dynamic allocation via zram-control, and
# the module may legitimately be loaded with num_devices=0.
if ! modprobe zram >/dev/null 2>&1; then
    log 'kernel zram module is unavailable; continuing without zram swap'
    exit 0
fi
command -v udevadm >/dev/null 2>&1 && udevadm settle --timeout=5 >/dev/null 2>&1 || true

mem_kb="$(awk '/^MemTotal:/ {print $2; exit}' /proc/meminfo 2>/dev/null || true)"
[[ "$mem_kb" =~ ^[0-9]+$ ]] || { log 'unable to determine physical memory; skipping zram'; exit 0; }
size_mb=$((mem_kb / 4096)) # 25% of RAM
(( size_mb < 512 )) && size_mb=512
(( size_mb > 4096 )) && size_mb=4096

# Ask util-linux to allocate/find an unused zram device. This works with both
# pre-created devices and the kernel's /sys/class/zram-control/hot_add API and
# avoids the r33 assumption that /dev/zram0 always exists after modprobe.
dev="$(zramctl --find 2>/dev/null || true)"
if [[ -z "$dev" ]]; then
    # Last-resort fallback for kernels exposing hot_add where an older zramctl
    # cannot allocate dynamically itself.
    if [[ -r /sys/class/zram-control/hot_add ]]; then
        idx="$(cat /sys/class/zram-control/hot_add 2>/dev/null || true)"
        [[ "$idx" =~ ^[0-9]+$ ]] && dev="/dev/zram${idx}"
    fi
fi

if [[ -z "$dev" ]]; then
    # Legacy kernels may only expose pre-created devices. Use the first block
    # device that is not already configured as swap.
    for candidate in /dev/zram[0-9]*; do
        [[ -b "$candidate" ]] || continue
        if ! swapon --show=NAME --noheadings 2>/dev/null | grep -Fxq "$candidate"; then
            dev="$candidate"
            break
        fi
    done
fi

command -v udevadm >/dev/null 2>&1 && udevadm settle --timeout=5 >/dev/null 2>&1 || true
for _ in 1 2 3 4 5; do
    [[ -n "$dev" && -b "$dev" ]] && break
    sleep 1
done

if [[ -z "$dev" || ! -b "$dev" ]]; then
    log 'zram module loaded but no allocatable zram block device appeared; continuing without zram swap'
    exit 0
fi

# A previously touched but inactive zram device may still have configuration.
zramctl --reset "$dev" >/dev/null 2>&1 || true

# Prefer zstd, but fall back to the kernel default algorithm when zstd is not
# available for this running kernel.
if ! zramctl "$dev" --algorithm zstd --size "${size_mb}M" >/dev/null 2>&1; then
    zramctl --reset "$dev" >/dev/null 2>&1 || true
    if ! zramctl "$dev" --size "${size_mb}M" >/dev/null 2>&1; then
        log "unable to configure $dev; continuing without zram swap"
        exit 0
    fi
fi

if ! mkswap -L AIMZRAM "$dev" >/dev/null 2>&1; then
    zramctl --reset "$dev" >/dev/null 2>&1 || true
    log "mkswap failed for $dev; continuing without zram swap"
    exit 0
fi

if ! swapon -p 100 "$dev"; then
    zramctl --reset "$dev" >/dev/null 2>&1 || true
    log "swapon failed for $dev; continuing without zram swap"
    exit 0
fi

log "enabled ${size_mb} MiB zram swap on $dev"
exit 0
