#!/usr/bin/env bash
set -Eeuo pipefail
CONF=/etc/wpa_supplicant/wpa_supplicant.conf
[[ -r "$CONF" ]] || exit 0
# Do nothing until an operator/provisioner has supplied at least one network block.
grep -Eq '^[[:space:]]*network[[:space:]]*=\{' "$CONF" || exit 0
for dev in /sys/class/net/*; do
  [[ -d "$dev/wireless" ]] || continue
  iface="$(basename "$dev")"
  if ! pgrep -f "wpa_supplicant.*-i[[:space:]]*$iface([[:space:]]|$)" >/dev/null 2>&1; then
    /usr/sbin/wpa_supplicant -B -i "$iface" -c "$CONF" >/dev/null 2>&1 || true
  fi
done
