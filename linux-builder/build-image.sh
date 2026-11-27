#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [[ "$#" -gt 0 ]]; then exec bash "$ROOT/build-aimos-iso.sh" "$@"; fi
[[ ${EUID:-$(id -u)} -eq 0 ]] || { echo 'Run sudo ./build-image.sh'; exit 1; }
read -r -p 'Debian amd64 minimal/netinst ISO: ' ISO
read -r -p 'Output ISO path: ' OUT
read -r -p 'Timezone [America/New_York]: ' TZ; TZ="${TZ:-America/New_York}"
read -r -p 'Offline compute bundle cpu/vulkan/cuda [vulkan]: ' COMPUTE; COMPUTE="${COMPUTE:-vulkan}"
read -r -p 'Install target auto-single or /dev/disk/by-id/... [auto-single]: ' DISK; DISK="${DISK:-auto-single}"
echo 'The generated installer erases the selected target disk. auto-single stops if more than one eligible internal disk exists.'
read -r -p 'Type BUILD to create this installer: ' ANSWER
[[ "$ANSWER" == BUILD ]] || exit 1
read -r -s -p 'Unique root password: ' AIM_ROOT_PASSWORD; echo
read -r -s -p 'Repeat root password: ' REPEAT; echo
[[ ${#AIM_ROOT_PASSWORD} -ge 12 && "$AIM_ROOT_PASSWORD" == "$REPEAT" ]] || { echo 'Passwords must match and contain at least 12 characters'; exit 1; }
export AIM_ROOT_PASSWORD
unset REPEAT
PAYLOAD_DIR="$ROOT/payload"
[[ -d "$PAYLOAD_DIR" ]] || PAYLOAD_DIR="$ROOT/../payload"
PACKAGE="$(find "$PAYLOAD_DIR" -maxdepth 1 -type f -name 'AIM-OS-*.zip' -print -quit)"
[[ -f "$PACKAGE" ]] || { echo 'Bundled AIM OS package is missing'; exit 1; }
bash "$ROOT/install-build-deps.sh"
bash "$ROOT/build-aimos-iso.sh" --debian-iso "$ISO" --aim-package "$PACKAGE" --output "$OUT" --timezone "$TZ" --compute-bundle "$COMPUTE" --install-disk "$DISK" --profile slim
