#!/bin/sh
set -eu

log() {
    line="AIM-ISO: $*"
    printf '%s\n' "$line" >/dev/console 2>/dev/null || true
}

# This hook intentionally does not inspect disks. Debian documents that disks may
# not yet be visible when preseed/early_command runs. Disk selection therefore
# lives in partman-early.sh and runs immediately before partitioning.
#
# AIM OS uses a single regular GPT/ext4 appliance layout. Debian partman normally
# auto-loads LVM and crypto partitioning components when memory is available even
# when the requested method is "regular". Mark the optional-extra load stage as
# complete so those unused components are not pulled in and do not run storage
# discovery hooks. This keeps partman focused on the one selected physical disk.
mkdir -p /var/lib/partman
: > /var/lib/partman/loaded-extra

# r23 keeps network CONFIGURATION disabled in d-i, but hardware/firmware discovery
# must remain enabled. Some Ethernet controllers expose no netdev until their
# firmware is loaded. Explicitly allow hw-detect to consume firmware available on
# the official Debian installation media.
if command -v debconf-set >/dev/null 2>&1; then
    debconf-set netcfg/enable false || true
    debconf-set netcfg/disable_autoconfig true || true
    debconf-set hw-detect/start_pcmcia false || true
    debconf-set hw-detect/load_firmware true || true
fi

mkdir -p /run/aimos-installer
printf '%s\n' regular-only-partman > /run/aimos-installer/preseed-stage
log 'r23 initrd preseed active; firmware-aware hardware discovery enabled; installer networking remains offline'
log 'Preseed initialization finished; Debian Installer hardware detection, firmware scan, disk setup and base installation are NOT finished'
exit 0
