#!/usr/bin/env bash
# Verify/repair narrowly defined Linux device nodes in a disposable Debian
# build chroot, then (optionally) prove Ninja can spawn and link a C program.
# No bind mounts, host modifications, unsafe regular-file substitutes, or
# compiler/runtime option changes. The caller retains the chroot on failure
# only via its existing controlled diagnostic/cleanup paths.
set -Eeuo pipefail

usage() {
  echo 'usage: verify-target-chroot.sh /absolute/build/rootfs --devices-only|--toolchain' >&2
  exit 2
}
[[ $# -eq 2 ]] || usage
ROOTFS="${1%/}"
MODE="$2"
[[ "$ROOTFS" == /* && "$ROOTFS" != '' && "$ROOTFS" != / && -d "$ROOTFS" && ! -L "$ROOTFS" ]] || usage
[[ "$MODE" == --devices-only || "$MODE" == --toolchain ]] || usage

fail() { echo "ERROR: AIM OS target Debian chroot: $*" >&2; exit 1; }

if [[ -L "$ROOTFS/dev" ]]; then
  fail '/dev is a symlink; refusing to follow it while repairing build devices.'
fi
if [[ ! -e "$ROOTFS/dev" ]]; then
  mkdir -m 755 -- "$ROOTFS/dev" || fail 'Unable to create /dev inside isolated target root.'
fi
[[ -d "$ROOTFS/dev" ]] || fail '/dev is not a directory inside isolated target root.'

# mmdebstrap can leave an incomplete /dev in some WSL/bootstrap setups. Ninja
# calls posix_spawn with a /dev/null stdin file action; if /dev/null is absent,
# Ninja reports "fatal: posix_spawn: No such file or directory" even though
# /usr/bin/cc and /bin/sh are valid. Only recreate missing character devices.
# Never replace an existing non-device or symlink (safety and fail-closed).
for spec in 'null 1 3' 'zero 1 5' 'random 1 8' 'urandom 1 9'; do
  read -r name major minor <<< "$spec"
  target="$ROOTFS/dev/$name"
  if [[ -L "$target" ]]; then
    fail "/dev/$name is a symlink; refusing unsafe device substitution."
  fi
  if [[ ! -e "$target" ]]; then
    echo "[AIM chroot] Repairing missing /dev/$name (character $major:$minor)."
    if ! mknod -m 666 -- "$target" c "$major" "$minor"; then
      fail "Cannot create /dev/$name. Build as root under WSL2 on a Linux filesystem (not /mnt/c); mknod must be permitted. Do not substitute a regular file."
    fi
  fi
  [[ -c "$target" ]] || fail "/dev/$name is not a character device."
  hex_pair="$(printf '%x:%x' "$major" "$minor")"
  [[ "$(stat -c '%t:%T' -- "$target")" == "$hex_pair" ]] || fail "/dev/$name has the wrong device major/minor (expected $major:$minor)."
  [[ -r "$target" ]] || fail "/dev/$name has insufficient permission bits."
  # On nodev mounts mknod and stat succeed, but opening the character device
  # fails with EACCES. Prove actual kernel device access, not merely inode type.
  if ! ( : < "$target" ) 2>/dev/null; then
    filesystem="$(stat -f -c '%T' -- "$ROOTFS" 2>/dev/null || echo unknown)"
    mount_options="$(findmnt -n -T "$ROOTFS" -o OPTIONS 2>/dev/null || echo unavailable)"
    fail "Cannot open /dev/$name even though the character device exists (filesystem=$filesystem, mount-options=$mount_options). A nodev or DrvFS/Windows workdir blocks device access. Use a verified Linux-native chroot workspace, not /tmp on a nodev mount or /mnt/c. Do not remount with dev."
  fi
done

echo '[AIM chroot] Validated /dev/null, /dev/zero, /dev/random, /dev/urandom.'
if ! chroot "$ROOTFS" /bin/sh -c ': < /dev/null'; then
  fail 'Cannot run /bin/sh with /dev/null inside target Debian. Check shell linkage, dynamic loader and chroot permissions.'
fi
if [[ "$MODE" == --devices-only ]]; then
  echo '[AIM chroot] Shell and device preflight passed.'
  exit 0
fi

# Check the *actual* Ninja -> posix_spawn -> /bin/sh -> cc -> ld path that CMake
# exercises. This catches ENOENT and linker issues before full llama.cpp CMake.
mkdir -p -- "$ROOTFS/tmp"
SMOKE="$(mktemp -d "$ROOTFS/tmp/aim-ninja-toolchain.XXXXXXXX")"
trap 'rm -rf -- "$SMOKE"' EXIT
SMOKE_IN_CHROOT="/tmp/${SMOKE##*/}"
printf 'int main(void) { return 0; }\n' > "$SMOKE/probe.c"
cat > "$SMOKE/build.ninja" <<'NINJA'
rule link_c
  command = /usr/bin/cc -x c probe.c -o probe
  description = AIM OS target Debian C compiler/linker subprocess preflight
build probe: link_c probe.c
NINJA
if ! chroot "$ROOTFS" /usr/bin/ninja -C "$SMOKE_IN_CHROOT" probe; then
  fail 'Ninja could not spawn, compile, or link in target Debian; inspect target-chroot-preflight.log. No CMake build attempted.'
fi
if ! chroot "$ROOTFS" "$SMOKE_IN_CHROOT/probe"; then
  fail 'Target Debian C compiler produced an executable that could not run inside the chroot.'
fi
echo '[AIM chroot] Ninja posix_spawn, /bin/sh, GCC, linker, and executable preflight passed.'
