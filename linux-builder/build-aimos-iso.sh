#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

on_error() {
  local rc=$?
  printf 'ERROR: build-aimos-iso.sh failed at line %s (exit %s): %s\n' "${BASH_LINENO[0]:-${LINENO}}" "$rc" "$BASH_COMMAND" >&2
  if [[ -n "${RUNTIME_DIAG_DIR:-}" && -d "$RUNTIME_DIAG_DIR" ]]; then
    echo "AIM OS runtime-build diagnostics were retained at: $RUNTIME_DIAG_DIR" >&2
  fi
  if [[ -n "${WORK:-}" ]]; then
    python3 "$SCRIPT_DIR/tools/build_storage.py" show "$WORK" "${CACHE_DIR:-/var/cache}" "${FINAL_OUTPUT:-${OUTPUT:-/tmp}}" || true
  fi
  exit "$rc"
}
trap on_error ERR

VERSION="v44-builder-34-adaptive-fabric-extensions-r49"
COMPUTE_BUNDLE="${AIM_COMPUTE_BUNDLE:-vulkan}"
INSTALL_DISK="${AIM_INSTALL_DISK:-auto-single}"
BASE_ISO=""
AIM_PACKAGE=""
OUTPUT=""
ROLE="auto"
TIMEZONE="Etc/UTC"
ROOT_PASSWORD="${AIM_ROOT_PASSWORD:-P@ssWord!}"
STRICT_OFFLINE=0
ROOT_PASSWORD_SSH_EFFECTIVE=1
KEEP_WORK=0
WORK=""
PROFILE="slim"
DEBIAN_SUITE="auto"
DEBIAN_MIRROR="https://deb.debian.org/debian"
CACHE_DIR="${AIM_ISO_CACHE_DIR:-/var/cache/aim-os-iso-builder}"
AUTO_NETINST=1
SLIM_REPO_COUNT=0
SLIM_REPO_BYTES=0
AIM_WHEEL_COUNT=0
AIM_WHEEL_BYTES=0
SOURCE_KIND="unknown"
REQUESTED_SOURCE_KIND="unknown"
REQUESTED_SOURCE_SUITE=""
REQUESTED_BASE_ISO=""
REQUESTED_BASE_SHA=""
AUTO_NETINST_USED=0

usage() {
cat <<'USAGE'
AIM OS ISO Builder

Usage:
  ./build-aimos-iso.sh --debian-iso /path/debian-amd64.iso \
      --aim-package /path/AIM-OS-0.8.1-v43.zip \
      --output /path/AIM-OS-0.8.1-v44-amd64.iso [options]

Options:
  --compute-bundle cpu|vulkan|cuda  Offline compute packages. Default: vulkan (includes CPU).
  --install-disk auto-single|/dev/PATH  Target collected at build time; ambiguous disks stop.
  --debian-iso FILE             Official Debian amd64 installer ISO.
  --aim-package FILE            AIM OS release ZIP to embed.
  --output FILE                 Output ISO path.
  One universal ISO. Choose Orchestrator or Collaborator during installation or with aim-os-setup on first boot.
  --timezone TZ                 Installed timezone. Default: Etc/UTC.
  --root-password PASSWORD      Unique root password for the universal appliance. Required for initial root setup access.
                                Prefer AIM_ROOT_PASSWORD env to avoid shell history.
  --profile slim|standard       Build profile. Default: slim.
                                slim = netinst-class base + tiny embedded AIM/Wi-Fi repo.
  --suite auto|CODENAME         Debian codename. Default: auto-detect from source ISO.
  --mirror URL                  Debian mirror used to resolve the slim package repo.
                                Default: https://deb.debian.org/debian
  --cache-dir DIR               Persistent slim-repo cache. Default: /var/cache/aim-os-iso-builder
  --no-auto-netinst             Slim only: do not replace non-netinst media with a verified current netinst ISO.
  --strict-offline              Standard profile only: require desired packages on source media.
  --keep-work                   Keep the temporary build directory for debugging.
  -h, --help                    Show this help.

The source Debian ISO is never mounted. xorriso modifies a copy and replays the
original El Torito/BIOS/UEFI boot equipment.
USAGE
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --compute-bundle) COMPUTE_BUNDLE="$2"; shift 2 ;;
    --install-disk) INSTALL_DISK="$2"; shift 2 ;;
    --debian-iso) BASE_ISO="$2"; shift 2 ;;
    --aim-package) AIM_PACKAGE="$2"; shift 2 ;;
    --output) OUTPUT="$2"; shift 2 ;;
    --role) echo "--role was removed in r44. AIM OS now builds one universal role=auto ISO." >&2; exit 2 ;;
    --timezone) TIMEZONE="$2"; shift 2 ;;
    --root-password) ROOT_PASSWORD="$2"; shift 2 ;;
    --profile) PROFILE="$2"; shift 2 ;;
    --suite) DEBIAN_SUITE="$2"; shift 2 ;;
    --mirror) DEBIAN_MIRROR="$2"; shift 2 ;;
    --cache-dir) CACHE_DIR="$2"; shift 2 ;;
    --no-auto-netinst) AUTO_NETINST=0; shift ;;
    --strict-offline) STRICT_OFFLINE=1; shift ;;
    --allow-root-password-ssh) echo "--allow-root-password-ssh was removed in r44. Solo/Coordinator defaults are runtime role policy." >&2; exit 2 ;;
    --keep-work) KEEP_WORK=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 2 ;;
  esac
done

[[ -f "$BASE_ISO" ]] || { echo "Debian ISO not found: $BASE_ISO" >&2; exit 2; }
[[ -f "$AIM_PACKAGE" ]] || { echo "AIM OS package not found: $AIM_PACKAGE" >&2; exit 2; }
[[ -n "$OUTPUT" ]] || { echo "--output is required" >&2; exit 2; }
[[ "$TIMEZONE" =~ ^[A-Za-z0-9_+.-]+(/[A-Za-z0-9_+.-]+)*$ ]] || { echo "Invalid timezone: $TIMEZONE" >&2; exit 2; }
[[ -n "$ROOT_PASSWORD" ]] || { echo "Root password may not be empty" >&2; exit 2; }
if [[ "$ROOT_PASSWORD" == 'P@ssWord!' ]]; then
  echo "Refusing to build the universal ISO with the default appliance password. Initial setup enables root/password SSH; supply a unique root password with --root-password or AIM_ROOT_PASSWORD." >&2
  exit 2
fi
[[ "$PROFILE" =~ ^(slim|standard)$ ]] || { echo "--profile must be slim or standard" >&2; exit 2; }
[[ "$DEBIAN_SUITE" == auto || "$DEBIAN_SUITE" =~ ^[a-z0-9][a-z0-9+.-]*$ ]] || { echo "Invalid Debian suite: $DEBIAN_SUITE" >&2; exit 2; }
[[ "$DEBIAN_MIRROR" =~ ^https?://[^[:space:]]+$ ]] || { echo "Invalid Debian mirror URL: $DEBIAN_MIRROR" >&2; exit 2; }
if [[ "$PROFILE" == slim && "$STRICT_OFFLINE" == 1 ]]; then
  echo "--strict-offline is incompatible with the slim profile: slim intentionally defers compiler/llama/GPU stacks to second-plane convergence. Use --profile standard for the stronger all-packages-on-media policy." >&2
  exit 2
fi

# Check dependencies before the self-test: it itself uses awk, find, head and
# cut. Otherwise a missing utility aborts with 127 before our useful diagnostic.
for c in bash env uname cat head cut dirname basename mkdir mktemp rm cp mv chmod tee mknod findmnt git xorriso cpio gzip xz sha256sum unzip openssl python3 sed awk grep find tr sort tar stat wc du mmdebstrap chroot; do
  command -v "$c" >/dev/null 2>&1 || { echo "Missing build dependency: $c" >&2; exit 1; }
done
if [[ "$PROFILE" == slim ]]; then
  for c in apt-get curl dpkg-scanpackages dpkg-deb; do
    command -v "$c" >/dev/null 2>&1 || { echo "Missing slim build dependency: $c" >&2; exit 1; }
  done
fi

[[ -f "$SCRIPT_DIR/selftest-builder.sh" ]] || { echo "Builder self-test is missing." >&2; exit 1; }
bash "$SCRIPT_DIR/selftest-builder.sh" >/dev/null

case "$(uname -m)" in x86_64|amd64) ;; *) echo "AIM OS v44 produces an amd64 appliance ISO and requires an x86_64/amd64 WSL build environment; detected $(uname -m)." >&2; exit 1 ;; esac

mkdir -p "$(dirname -- "$OUTPUT")"
OUTPUT="$(cd -- "$(dirname -- "$OUTPUT")" && pwd)/$(basename -- "$OUTPUT")"

# r41: fail with a precise publication diagnostic instead of letting a raw
# `rm -f` error terminate the build. The Windows wrapper normally resolves a
# locked/mounted requested ISO to a unique fallback filename before we get
# here. This guard also protects direct Linux/WSL callers.
prepare_output_target() {
  local artifact probe
  for artifact in "$OUTPUT" "$OUTPUT.sha256" "$OUTPUT.manifest.json"; do
    if [[ -e "$artifact" || -L "$artifact" ]]; then
      if [[ -L "$artifact" || ! -f "$artifact" || ! -w "$artifact" ]]; then
        echo "ERROR: output artifact cannot be replaced: $artifact" >&2
        echo "The file may be mounted, open, read-only, ACL-protected, or held by Windows/another process." >&2
        echo "Close/unmount the existing ISO or choose a different --output path and retry." >&2
        exit 73
      fi
    fi
  done

  probe="$(dirname -- "$OUTPUT")/.aimos-output-write-probe.$$"
  if ! ( umask 077; : > "$probe" ) 2>/dev/null; then
    echo "ERROR: output directory is not writable from the build environment: $(dirname -- "$OUTPUT")" >&2
    exit 73
  fi
  rm -f -- "$probe"
}
prepare_output_target
# Preserve the prior verified output until every build and media check succeeds.
FINAL_OUTPUT="$OUTPUT"
python3 - "$BASE_ISO" "$AIM_PACKAGE" "$FINAL_OUTPUT" <<'PY_COLLISION'
from pathlib import Path
import sys
source,payload,output=map(lambda s:Path(s).resolve(),sys.argv[1:])
if output in (source,payload):raise SystemExit('Output ISO must not replace an input file')
PY_COLLISION
PUBLISH_STAGE=""
WORK=""
cleanup() {
  local rc=$?
  if [[ -n "$PUBLISH_STAGE" ]]; then
    if [[ "$rc" == 0 ]]; then rm -rf -- "$PUBLISH_STAGE"; else echo "Unpublished build artifacts retained: $PUBLISH_STAGE" >&2; fi
  fi
  if [[ -n "$WORK" ]]; then
    if [[ "$KEEP_WORK" == 1 ]]; then echo "Build work directory kept at: $WORK"; else rm -rf "$WORK"; fi
  fi
}
trap cleanup EXIT
WORK="$(python3 "$SCRIPT_DIR/tools/build_storage.py" allocate iso)"
PUBLISH_STAGE="$(mktemp -d "$(dirname -- "$OUTPUT")/.aimos-publish.XXXXXXXX")"
OUTPUT="$PUBLISH_STAGE/$(basename -- "$FINAL_OUTPUT")"

mkdir -p "$WORK/initrd-overlay/aimos" "$WORK/cdroot/aimos/installer" "$WORK/cdroot/aimos/payload" "$WORK/cdroot/aimos/packages" "$WORK/cdroot/aimos/wheelhouse"

# Validate the actual AIM release before doing an expensive ISO build.  The
# preflight accepts both the current installers/linux layout and the legacy
# root Install-Linux.sh wrapper, verifies release checksums, nested AIM Mesh
# metadata, and the Control Center port contract.
AIM_PREFLIGHT="$WORK/aim-payload-preflight.json"
python3 "$SCRIPT_DIR/tools/validate-aim-payload.py" --zip "$AIM_PACKAGE" --json "$AIM_PREFLIGHT"
python3 - "$AIM_PREFLIGHT" <<'PY'
import json,sys
info=json.load(open(sys.argv[1],encoding='utf-8'))
if not info.get('explicit_role_profiles_supported'):
    raise SystemExit('Universal AIM OS media requires the explicit role-profile installation contract')
PY
python3 "$SCRIPT_DIR/tools/check-aim-installer-prereqs.py" "$AIM_PREFLIGHT" "$SCRIPT_DIR/packages/slim-core.txt"

REQUESTED_BASE_ISO="$BASE_ISO"
REQUESTED_BASE_SHA="$(sha256sum "$REQUESTED_BASE_ISO" | awk '{print $1}')"
AIM_SHA="$(sha256sum "$AIM_PACKAGE" | awk '{print $1}')"
ROOT_HASH="$(openssl passwd -6 "$ROOT_PASSWORD")"

detect_source_kind() {
  local iso="$1" out="$2" kind="unknown"
  : > "$out"
  if xorriso -osirrox on -indev "$iso" -extract /.disk/info "$out" >/dev/null 2>&1 && [[ -s "$out" ]]; then
    if grep -qi 'netinst' "$out"; then kind="netinst"
    elif grep -qi 'DVD' "$out"; then kind="dvd"
    elif grep -qi 'CD' "$out"; then kind="cd"
    fi
  fi
  printf '%s\n' "$kind"
}

detect_source_suite() {
  local iso="$1" raw="$WORK/source-suite-raw.$$.txt" list="$WORK/source-suite-files.$$.txt"
  local rel tmp codename arch n=0
  : > "$raw"; : > "$list"
  xorriso -indev "$iso" -find /dists -type f >"$raw" 2>/dev/null || true
  sed -n '/^\/dists\/.*\/Release$/p' "$raw" | sort -u > "$list"
  while IFS= read -r rel; do
    [[ -n "$rel" ]] || continue
    n=$((n + 1)); tmp="$WORK/source-suite-release-$n"
    xorriso -osirrox on -indev "$iso" -extract "$rel" "$tmp" >/dev/null 2>&1 || continue
    codename="$(awk -F': *' '$1=="Codename" {print $2; exit}' "$tmp")"
    arch="$(awk -F': *' '$1=="Architectures" {print $2; exit}' "$tmp")"
    case " $arch " in *' amd64 '*) ;; *) continue ;; esac
    case "$codename" in ''|*-security|*-updates) continue ;; esac
    printf '%s\n' "$codename"
    return 0
  done < "$list"
  return 1
}

fetch_current_netinst() {
  local base='https://cdimage.debian.org/debian-cd/current/amd64/iso-cd'
  local sums="$WORK/netinst-SHA256SUMS" line expected name cached part actual
  mkdir -p "$CACHE_DIR/netinst"
  echo 'Slim source normalization: obtaining official Debian amd64 netinst catalog...' >&2
  curl --proto '=https' --tlsv1.2 --fail --location --silent --show-error \
    --retry 3 --connect-timeout 15 --max-time 120 \
    "$base/SHA256SUMS" -o "$sums"
  line="$(awk '$2 ~ /^\*?debian-[0-9][^ ]*-amd64-netinst\.iso$/ {print; exit}' "$sums")"
  [[ -n "$line" ]] || { echo 'Unable to identify amd64 netinst ISO in Debian SHA256SUMS.' >&2; return 1; }
  expected="$(printf '%s\n' "$line" | awk '{print $1}')"
  name="$(printf '%s\n' "$line" | awk '{print $2}' | sed 's/^\*//')"
  [[ "$expected" =~ ^[0-9a-fA-F]{64}$ && "$name" =~ ^debian-.*-amd64-netinst\.iso$ ]] || {
    echo 'Debian netinst catalog entry failed validation.' >&2; return 1;
  }
  cached="$CACHE_DIR/netinst/$name"
  if [[ -s "$cached" ]]; then
    actual="$(sha256sum "$cached" | awk '{print $1}')"
    if [[ "$actual" == "$expected" ]]; then
      echo "Reusing verified cached Debian netinst: $cached" >&2
      printf '%s\n' "$cached"
      return 0
    fi
    rm -f "$cached"
  fi
  part="$cached.part.$$"
  rm -f "$part"
  echo "Downloading verified Debian netinst: $name" >&2
  curl --proto '=https' --tlsv1.2 --fail --location --show-error \
    --retry 3 --connect-timeout 15 "$base/$name" -o "$part"
  actual="$(sha256sum "$part" | awk '{print $1}')"
  [[ "$actual" == "$expected" ]] || {
    rm -f "$part"
    echo "Downloaded netinst SHA-256 mismatch. Expected=$expected Actual=$actual" >&2
    return 1
  }
  mv -f "$part" "$cached"
  printf '%s\n' "$cached"
}

# Validate the operator-supplied source. Source size is not used as a hard acceptance rule.
SOURCE_INITRD="$WORK/initrd.gz"
if ! xorriso -osirrox on -indev "$BASE_ISO" -extract /install.amd/initrd.gz "$SOURCE_INITRD" >/dev/null 2>&1; then
  cat >&2 <<'BADISO'
Unable to extract /install.amd/initrd.gz from the source ISO.
This builder expects an official Debian amd64 installer ISO (netinst, CD, or DVD),
not a Debian live image or an arbitrary ISO9660 image.
BADISO
  exit 1
fi
[[ -s "$SOURCE_INITRD" ]] || { echo 'The Debian installer initrd extracted as an empty file.' >&2; exit 1; }

SOURCE_DISK_INFO="$WORK/source-disk-info.txt"
REQUESTED_SOURCE_KIND="$(detect_source_kind "$BASE_ISO" "$SOURCE_DISK_INFO")"
REQUESTED_SOURCE_SUITE="$(detect_source_suite "$BASE_ISO" 2>/dev/null || true)"
SOURCE_KIND="$REQUESTED_SOURCE_KIND"
BASE_SIZE_BYTES="$(stat -c %s "$BASE_ISO" 2>/dev/null || wc -c < "$BASE_ISO")"

needs_netinst=0
if [[ "$PROFILE" == slim ]]; then
  case "$REQUESTED_SOURCE_KIND" in
    netinst) needs_netinst=0 ;;
    dvd|cd) needs_netinst=1 ;;
    unknown)
      # A large unclassified image is treated as likely package-heavy media, but size
      # is only a normalization hint, never an unconditional rejection.
      if [[ "$BASE_SIZE_BYTES" -gt 1610612736 ]]; then needs_netinst=1; fi
      ;;
  esac
fi

if (( needs_netinst )); then
  if (( ! AUTO_NETINST )); then
    echo "Slim profile source is '$REQUESTED_SOURCE_KIND', not a verified netinst source." >&2
    echo 'Use an official Debian amd64 netinst ISO or omit --no-auto-netinst.' >&2
    exit 1
  fi
  echo "Slim profile received $REQUESTED_SOURCE_KIND-class media; normalizing to official netinst so the final ISO stays small."
  NETINST_PATH="$(fetch_current_netinst)" || exit 1
  BASE_ISO="$NETINST_PATH"
  AUTO_NETINST_USED=1
  rm -f "$SOURCE_INITRD" "$SOURCE_DISK_INFO"
  xorriso -osirrox on -indev "$BASE_ISO" -extract /install.amd/initrd.gz "$SOURCE_INITRD" >/dev/null 2>&1 \
    || { echo 'Auto-selected Debian netinst is missing /install.amd/initrd.gz.' >&2; exit 1; }
  SOURCE_KIND="$(detect_source_kind "$BASE_ISO" "$SOURCE_DISK_INFO")"
  [[ "$SOURCE_KIND" == netinst ]] || { echo "Auto-selected source did not identify as netinst (kind=$SOURCE_KIND)." >&2; exit 1; }
  EFFECTIVE_SUITE="$(detect_source_suite "$BASE_ISO" 2>/dev/null || true)"
  if [[ -n "$REQUESTED_SOURCE_SUITE" && -n "$EFFECTIVE_SUITE" && "$REQUESTED_SOURCE_SUITE" != "$EFFECTIVE_SUITE" ]]; then
    echo "Requested Debian media suite '$REQUESTED_SOURCE_SUITE' does not match current netinst suite '$EFFECTIVE_SUITE'." >&2
    echo 'Supply a matching netinst ISO explicitly to avoid crossing Debian release families.' >&2
    exit 1
  fi
fi

BASE_SHA="$(sha256sum "$BASE_ISO" | awk '{print $1}')"

# Preserve the source Debian boot menus as diagnostic fallbacks. The AIM menus are
# intentionally minimal, but retaining the source configs gives us a known-good path
# if a particular firmware/virtualizer dislikes a remastered menu.
SOURCE_GRUB_CFG="$WORK/grub-debian-original.cfg"
SOURCE_ISOLINUX_CFG="$WORK/isolinux-debian-original.cfg"
HAVE_SOURCE_GRUB_CFG=0
HAVE_SOURCE_ISOLINUX_CFG=0
if xorriso -osirrox on -indev "$BASE_ISO" -extract /boot/grub/grub.cfg "$SOURCE_GRUB_CFG" >/dev/null 2>&1 && [[ -s "$SOURCE_GRUB_CFG" ]]; then
  HAVE_SOURCE_GRUB_CFG=1
fi
if xorriso -osirrox on -indev "$BASE_ISO" -extract /isolinux/isolinux.cfg "$SOURCE_ISOLINUX_CFG" >/dev/null 2>&1 && [[ -s "$SOURCE_ISOLINUX_CFG" ]]; then
  HAVE_SOURCE_ISOLINUX_CFG=1
fi

# Build one canonical list of ISO files. xorriso's internal -find is not GNU find:
# its default action already prints (echoes) matching paths, so do NOT append -print.
ISO_FILE_LIST="$WORK/iso-files.txt"
ISO_FILE_LIST_RAW="$WORK/iso-files.raw.txt"
: > "$ISO_FILE_LIST"
if xorriso -indev "$BASE_ISO" -find / -type f >"$ISO_FILE_LIST_RAW" 2>"$WORK/xorriso-file-list.log"; then
  :
else
  echo 'WARNING: xorriso could not completely enumerate the source ISO file tree.' >&2
fi
# xorriso informational messages go to stderr in normal operation; still filter stdout
# defensively so only absolute ISO paths enter package/media decisions.
sed -n '/^\//p' "$ISO_FILE_LIST_RAW" | sort -u > "$ISO_FILE_LIST"

if [[ "$DEBIAN_SUITE" == auto ]]; then
  release_n=0
  while IFS= read -r release_path; do
    [[ -n "$release_path" ]] || continue
    release_n=$((release_n + 1))
    release_file="$WORK/debian-release-$release_n"
    xorriso -osirrox on -indev "$BASE_ISO" -extract "$release_path" "$release_file" >/dev/null 2>&1 || continue
    codename="$(awk -F': *' '$1=="Codename" {print $2; exit}' "$release_file")"
    architectures="$(awk -F': *' '$1=="Architectures" {print $2; exit}' "$release_file")"
    case " $architectures " in *' amd64 '*) ;; *) continue ;; esac
    case "$codename" in ''|*-security|*-updates) continue ;; esac
    DEBIAN_SUITE="$codename"
    break
  done < <(awk '/^\/dists\/[^/]+\/Release$/ {print}' "$ISO_FILE_LIST" | sort -u)
  if [[ "$DEBIAN_SUITE" == auto ]]; then
    if [[ -s "$SOURCE_DISK_INFO" ]] && grep -Eq 'Debian GNU/Linux 13([ .]|$)' "$SOURCE_DISK_INFO"; then
      DEBIAN_SUITE=trixie
    else
      echo 'Unable to determine Debian codename from the source ISO; pass --suite explicitly.' >&2
      exit 1
    fi
  fi
fi
echo "Debian target suite: $DEBIAN_SUITE (source kind: $SOURCE_KIND)"

[[ "$COMPUTE_BUNDLE" =~ ^(cpu|vulkan|cuda)$ ]] || { echo 'Invalid compute bundle' >&2; exit 2; }
[[ "$INSTALL_DISK" == auto-single || "$INSTALL_DISK" =~ ^/dev/[A-Za-z0-9_./-]+$ ]] || { echo 'Invalid install disk' >&2; exit 2; }
[[ "$INSTALL_DISK" != *..* ]] || exit 2
AIM_RUNTIME="$WORK/cdroot/aimos/runtime"
# The temporary ISO work tree is removed on failure. Persist narrowly scoped
# cmake/bootstrap logs in a unique sibling of the output ISO instead, where WSL
# and Windows users can retrieve them even after the Windows wrapper cleans up.
RUNTIME_DIAG_DIR="$(mktemp -d "$(dirname -- "$FINAL_OUTPUT")/$(basename -- "$FINAL_OUTPUT").runtime-diagnostics.XXXXXXXX")"
export AIM_RUNTIME_DIAGNOSTICS_DIR="$RUNTIME_DIAG_DIR"
echo "AIM OS runtime build diagnostics: $RUNTIME_DIAG_DIR"
bash "$SCRIPT_DIR/tools/build-runtime-bundle.sh" "$DEBIAN_SUITE" "$DEBIAN_MIRROR" "$AIM_PACKAGE" "$AIM_RUNTIME" "$CACHE_DIR"
unset AIM_RUNTIME_DIAGNOSTICS_DIR

# Build and prove an offline Python wheelhouse using the exact Debian target
# Python.  AIM installation must not depend on PyPI/DNS/TLS at first boot.
AIM_WHEELHOUSE="$WORK/cdroot/aimos/wheelhouse"
bash "$SCRIPT_DIR/tools/build-aim-wheelhouse.sh" \
  --suite "$DEBIAN_SUITE" \
  --mirror "$DEBIAN_MIRROR" \
  --cache-dir "$CACHE_DIR" \
  --aim-package "$AIM_PACKAGE" \
  --preflight "$AIM_PREFLIGHT" \
  --output "$AIM_WHEELHOUSE"
AIM_WHEEL_COUNT="$(find "$AIM_WHEELHOUSE" -maxdepth 1 -type f -name '*.whl' | wc -l | tr -d ' ')"
AIM_WHEEL_BYTES="$(du -sb "$AIM_WHEELHOUSE" | awk '{print $1}')"
[[ "$AIM_WHEEL_COUNT" -ge 10 ]] || { echo "AIM wheelhouse contains too few wheels: $AIM_WHEEL_COUNT" >&2; exit 1; }
(cd "$AIM_WHEELHOUSE" && sha256sum -c SHA256SUMS >/dev/null)
echo "Embedded AIM wheelhouse: $AIM_WHEEL_COUNT wheels, $AIM_WHEEL_BYTES bytes"

# Discover which desired packages are physically carried by the source ISO.
# Prefer Debian Packages indexes, then fall back to exact .deb filenames in /pool.
# Media inventory is advisory for normal builds and mandatory only for --strict-offline.
MEDIA_PACKAGES="$WORK/media-packages.txt"
INDEX_LIST="$WORK/package-indexes.txt"
: > "$MEDIA_PACKAGES"
: > "$INDEX_LIST"
MEDIA_INVENTORY_MODE="unavailable"

if [[ -s "$ISO_FILE_LIST" ]]; then
  grep -E '/dists/.*/binary-(amd64|all)/Packages(\.(gz|xz))?$' "$ISO_FILE_LIST" \
    | grep -v '/debian-installer/' \
    | sort -u > "$INDEX_LIST" || true
fi

index_count=0
while IFS= read -r index_path; do
  [[ -n "$index_path" ]] || continue
  index_count=$((index_count + 1))
  local_index="$WORK/pkg-index-$index_count"
  xorriso -osirrox on -indev "$BASE_ISO" -extract "$index_path" "$local_index" >/dev/null 2>&1 \
    || { echo "WARNING: unable to extract Debian package index: $index_path" >&2; continue; }
  case "$index_path" in
    *.gz) gzip -dc "$local_index" ;;
    *.xz) xz -dc "$local_index" ;;
    */Packages) cat "$local_index" ;;
    *) continue ;;
  esac | awk '/^Package: / {print $2}' >> "$MEDIA_PACKAGES"
done < "$INDEX_LIST"

if [[ -s "$MEDIA_PACKAGES" ]]; then
  MEDIA_INVENTORY_MODE="packages-index"
elif [[ -s "$ISO_FILE_LIST" ]]; then
  # Package names cannot contain underscores, so the first underscore in a Debian
  # package filename safely separates the binary package name from its version.
  sed -n 's#^/pool/.*/\([^/]*\)_.*\.deb$#\1#p' "$ISO_FILE_LIST" >> "$MEDIA_PACKAGES" || true
  if [[ -s "$MEDIA_PACKAGES" ]]; then
    MEDIA_INVENTORY_MODE="pool-filenames"
    echo 'WARNING: no usable Debian binary Packages index was found; package presence was derived from /pool/*.deb filenames.' >&2
  fi
fi

sort -u "$MEDIA_PACKAGES" -o "$MEDIA_PACKAGES"
MEDIA_PACKAGE_COUNT="$(wc -l < "$MEDIA_PACKAGES" | tr -d ' ')"

if [[ "$MEDIA_INVENTORY_MODE" == "unavailable" ]]; then
  if (( STRICT_OFFLINE )); then
    cat >&2 <<'STRICTINV'
Strict offline build cannot continue because the builder could not prove which
binary packages are physically present on the source ISO.

The source installer itself was recognized, but its package catalog could not be
inventoried. Use an official Debian amd64 netinst/CD/DVD image with normal /dists
or /pool content, or rerun without --strict-offline.
STRICTINV
    if [[ -s "$WORK/xorriso-file-list.log" ]]; then
      echo 'Last xorriso file-list diagnostics:' >&2
      tail -n 12 "$WORK/xorriso-file-list.log" >&2 || true
    fi
    exit 1
  fi
  cat >&2 <<'ADVISORY'
WARNING: source-media package inventory is unavailable.
This is non-fatal for a normal AIM OS build. No optional AIM prerequisite will be
forced into Debian Installer pkgsel; the base OS will install normally and the
background first-boot plane will install missing prerequisites when repositories
become reachable.
ADVISORY
fi

available=()
missing=()
while IFS= read -r pkg; do
  [[ -n "$pkg" && "$pkg" != \#* ]] || continue
  if [[ -s "$MEDIA_PACKAGES" ]] && grep -Fxq -- "$pkg" "$MEDIA_PACKAGES"; then available+=("$pkg"); else missing+=("$pkg"); fi
done < "$SCRIPT_DIR/required-target-packages.txt"

printf 'Source media package inventory: %s (%s package names indexed).\n' "$MEDIA_INVENTORY_MODE" "$MEDIA_PACKAGE_COUNT"

if [[ "$PROFILE" == standard ]]; then
  if (( STRICT_OFFLINE )) && ((${#missing[@]})); then
    printf 'Strict offline build cannot continue. Desired packages absent from source ISO:\n' >&2
    printf '  %s\n' "${missing[@]}" >&2
    exit 1
  fi
  PKGSEL_INCLUDE="${available[*]}"
else
  # Slim keeps Debian Installer itself minimal. AIM runtime + Wi-Fi packages are
  # staged from a tiny flat repo during late_command and installed on the first real boot, not through pkgsel/tasksel.
  PKGSEL_INCLUDE=""
  for c in mmdebstrap dpkg-scanpackages dpkg-deb; do
    command -v "$c" >/dev/null 2>&1 || { echo "Missing slim build dependency: $c" >&2; exit 1; }
  done
  SLIM_REPO="$WORK/cdroot/aimos/repo"
  SLIM_PACKAGE_ARGS=(
    --packages "$SCRIPT_DIR/packages/slim-core.txt"
    --packages "$SCRIPT_DIR/packages/slim-management.txt"
    --packages "$SCRIPT_DIR/packages/slim-hardware.txt"
    --packages "$SCRIPT_DIR/packages/slim-wifi.txt"
    --packages "$SCRIPT_DIR/packages/slim-network-tools.txt"
    --packages "$SCRIPT_DIR/packages/slim-trust.txt"
    --packages "$SCRIPT_DIR/packages/slim-wifi-firmware.txt"
    --packages "$SCRIPT_DIR/packages/slim-network-firmware.txt"
    --packages "$SCRIPT_DIR/packages/slim-microcode.txt"
    --download-only-packages "$SCRIPT_DIR/packages/slim-network-drivers-optional.txt"
    --download-only-packages "$SCRIPT_DIR/packages/slim-license-gated-firmware.txt"
  )
  SLIM_PACKAGE_ARGS+=(--download-only-packages "$SCRIPT_DIR/packages/compute-cpu.txt")
  if [[ "$COMPUTE_BUNDLE" != cpu ]]; then SLIM_PACKAGE_ARGS+=(--download-only-packages "$SCRIPT_DIR/packages/compute-vulkan.txt"); fi
  if [[ "$COMPUTE_BUNDLE" == cuda ]]; then SLIM_PACKAGE_ARGS+=(--download-only-packages "$SCRIPT_DIR/packages/compute-cuda.txt"); fi
  # firmware-intel-misc is split out in Debian 13+. Keep older Debian media
  # buildable by adding the modern firmware manifest only where the package exists.
  case "$DEBIAN_SUITE" in
    trixie|forky|sid) SLIM_PACKAGE_ARGS+=(--packages "$SCRIPT_DIR/packages/slim-network-firmware-modern.txt") ;;
  esac
  bash "$SCRIPT_DIR/tools/build-slim-repo.sh" \
    --suite "$DEBIAN_SUITE" \
    --mirror "$DEBIAN_MIRROR" \
    --cache-dir "$CACHE_DIR" \
    --output "$SLIM_REPO" \
    "${SLIM_PACKAGE_ARGS[@]}"
  cp "$SCRIPT_DIR"/packages/*.txt "$WORK/cdroot/aimos/packages/"
  cp "$SCRIPT_DIR/packages/network-driver-modules-amd64.list" "$WORK/cdroot/aimos/packages/"

  # r28: Debian Installer scans /firmware on installation media for firmware
  # packages. Stage every explicitly requested network firmware package there,
  # in addition to the local apt repo used by first boot. This handles OEM
  # adapters whose USB/PCI vendor ID does not reveal the underlying chipset.
  FIRMWARE_MEDIA="$WORK/cdroot/firmware"
  rm -rf "$FIRMWARE_MEDIA"
  mkdir -p "$FIRMWARE_MEDIA"
  for manifest in \
      "$SCRIPT_DIR/packages/slim-wifi-firmware.txt" \
      "$SCRIPT_DIR/packages/slim-network-firmware.txt" \
      "$SCRIPT_DIR/packages/slim-network-firmware-modern.txt"; do
    while IFS= read -r raw || [[ -n "$raw" ]]; do
      pkg="${raw%%#*}"
      pkg="$(printf '%s' "$pkg" | awk '{$1=$1; print}')"
      [[ -n "$pkg" ]] || continue
      found=0
      for deb in "$SLIM_REPO/${pkg}_"*.deb; do
        [[ -f "$deb" ]] || continue
        cp -f "$deb" "$FIRMWARE_MEDIA/"
        found=1
      done
      (( found == 1 )) || echo "WARNING: network firmware package not staged in /firmware: $pkg" >&2
    done < "$manifest"
  done
  FIRMWARE_MEDIA_COUNT="$(find "$FIRMWARE_MEDIA" -maxdepth 1 -type f -name '*.deb' | wc -l | tr -d ' ')"
  (( FIRMWARE_MEDIA_COUNT >= 15 )) || { echo "Comprehensive /firmware payload is incomplete ($FIRMWARE_MEDIA_COUNT packages)." >&2; exit 1; }
  echo "Installer firmware directory: $FIRMWARE_MEDIA_COUNT network firmware packages"

  # r28: firmware-ipw2x00 is license-gated. Keep it offline on the ISO without
  # placing it in /firmware or the unattended install set. Its Debian preinst
  # requires explicit operator acceptance of Intel's legacy IPW firmware license.
  LICENSE_GATED_MEDIA="$WORK/cdroot/aimos/license-gated-firmware"
  rm -rf "$LICENSE_GATED_MEDIA"
  mkdir -p "$LICENSE_GATED_MEDIA"
  while IFS= read -r raw || [[ -n "$raw" ]]; do
    pkg="${raw%%#*}"
    pkg="$(printf '%s' "$pkg" | awk '{$1=$1; print}')"
    [[ -n "$pkg" ]] || continue
    found=0
    for deb in "$SLIM_REPO/${pkg}_"*.deb; do
      [[ -f "$deb" ]] || continue
      cp -f "$deb" "$LICENSE_GATED_MEDIA/"
      found=1
    done
    (( found == 1 )) || { echo "License-gated firmware package not staged: $pkg" >&2; exit 1; }
  done < "$SCRIPT_DIR/packages/slim-license-gated-firmware.txt"
  cat > "$LICENSE_GATED_MEDIA/README.txt" <<'LICENSEEOF'
AIM OS license-gated firmware

firmware-ipw2x00 supports legacy Intel PRO/Wireless 2100, 2200 and 2915 devices.
Debian requires explicit acceptance of Intel's firmware license before installation.
AIM OS therefore carries this package offline but does not install or auto-load it.
Install it manually only after reviewing and accepting the package license.
LICENSEEOF

  SLIM_REPO_COUNT="$(find "$SLIM_REPO" -maxdepth 1 -type f -name '*.deb' | wc -l | tr -d ' ')"
  SLIM_REPO_BYTES="$(du -sb "$SLIM_REPO" | awk '{print $1}')"
  echo "Embedded slim repository: $SLIM_REPO_COUNT packages, $SLIM_REPO_BYTES bytes"
fi

esc_repl() { printf '%s' "$1" | sed -e 's/[&|]/\\&/g'; }
ROOT_HASH_E="$(esc_repl "$ROOT_HASH")"
TIMEZONE_E="$(esc_repl "$TIMEZONE")"
PKGS_E="$(esc_repl "$PKGSEL_INCLUDE")"

sed \
  -e "s|@@ROOT_HASH@@|$ROOT_HASH_E|g" \
  -e "s|@@TIMEZONE@@|$TIMEZONE_E|g" \
  -e "s|@@PKGSEL_INCLUDE@@|$PKGS_E|g" \
  "$SCRIPT_DIR/templates/preseed.cfg.in" > "$WORK/initrd-overlay/preseed.cfg"
cp "$SCRIPT_DIR/installer/preseed-early.sh" "$WORK/initrd-overlay/aimos/preseed-early.sh"
cp "$SCRIPT_DIR/installer/partman-early.sh" "$WORK/initrd-overlay/aimos/partman-early.sh"
printf '%s\n' "$INSTALL_DISK" > "$WORK/initrd-overlay/aimos/install-disk.conf"
printf '%s\n' "$INSTALL_DISK" > "$WORK/cdroot/aimos/install-disk.conf"
printf '%s\n' "$COMPUTE_BUNDLE" > "$WORK/cdroot/aimos/compute-bundle.conf"
chmod 0755 "$WORK/initrd-overlay/aimos/preseed-early.sh" "$WORK/initrd-overlay/aimos/partman-early.sh"

# Copy installer-side files to the ISO payload tree.
for f in late.sh aim-os-firstboot.sh aim-os-firstboot.service aim-os-firstboot.timer \
         aim-os-network-repair.sh aim-os-network-repair.service \
         aim-os-trust-repair.sh \
         20-aim-wired-dhcp.network 25-aim-wireless-dhcp.network \
         aim-os-zram.sh aim-os-zram.service install-slim-base.sh \
         aim-os-wifi-autostart.sh aim-os-wifi-autostart.service \
         aim-os-update.sh aim-os-update.service aim-os-update.timer \
         aim-os-bootstrap-status.sh aim-os-setup.sh select-role.sh role.templates; do
  cp "$SCRIPT_DIR/installer/$f" "$WORK/cdroot/aimos/installer/$f"
done

# r45 universal media retains r44 automatic role behavior and adds one-time admin bootstrap. Root/password plus key
# access is therefore available during bootstrap using the unique build password.
# The signed AIM OS role transaction then keeps password+key for Solo/Coordinator
# or converges Worker to key-only. Public-key authentication is invariant.
ROOT_PASSWORD_SSH_EFFECTIVE=1
cp "$SCRIPT_DIR/installer/99-aim-os-headless.conf.in" "$WORK/cdroot/aimos/installer/99-aim-os-headless.conf"

ROLE_E="$(esc_repl "$ROLE")"
PROFILE_E="$(esc_repl "$PROFILE")"
SUITE_E="$(esc_repl "$DEBIAN_SUITE")"
MIRROR_E="$(esc_repl "$DEBIAN_MIRROR")"
for rendered in late.sh aim-os-firstboot.sh; do
  sed \
    -e "s|@@AIM_ROLE@@|$ROLE_E|g" \
    -e "s|@@PROFILE@@|$PROFILE_E|g" \
    -e "s|@@DEBIAN_SUITE@@|$SUITE_E|g" \
    -e "s|@@DEBIAN_MIRROR@@|$MIRROR_E|g" \
    "$WORK/cdroot/aimos/installer/$rendered" > "$WORK/cdroot/aimos/installer/$rendered.tmp"
  mv "$WORK/cdroot/aimos/installer/$rendered.tmp" "$WORK/cdroot/aimos/installer/$rendered"
done
chmod 0755 "$WORK/cdroot/aimos/installer/late.sh" "$WORK/cdroot/aimos/installer/aim-os-firstboot.sh" \
  "$WORK/cdroot/aimos/installer/aim-os-network-repair.sh" "$WORK/cdroot/aimos/installer/aim-os-trust-repair.sh" \
  "$WORK/cdroot/aimos/installer/aim-os-zram.sh" "$WORK/cdroot/aimos/installer/install-slim-base.sh" \
  "$WORK/cdroot/aimos/installer/aim-os-wifi-autostart.sh" "$WORK/cdroot/aimos/installer/aim-os-update.sh" \
  "$WORK/cdroot/aimos/installer/aim-os-bootstrap-status.sh"

cp "$AIM_PACKAGE" "$WORK/cdroot/aimos/payload/AIM-OS.zip"
printf '%s  %s\n' "$AIM_SHA" 'AIM-OS.zip' > "$WORK/cdroot/aimos/payload/AIM-OS.zip.sha256"
cp "$AIM_PREFLIGHT" "$WORK/cdroot/aimos/payload/AIM-OS.preflight.json"

cat > "$WORK/cdroot/aimos/build-info.txt" <<INFO
builder=$VERSION
requested_source_iso=$REQUESTED_BASE_ISO
requested_source_iso_sha256=$REQUESTED_BASE_SHA
requested_source_kind=$REQUESTED_SOURCE_KIND
requested_source_suite=$REQUESTED_SOURCE_SUITE
auto_netinst_used=$AUTO_NETINST_USED
source_iso_sha256=$BASE_SHA
aim_payload_sha256=$AIM_SHA
aim_role=$ROLE
profile=$PROFILE
compute_bundle=$COMPUTE_BUNDLE
install_disk=$INSTALL_DISK
portable_cpu_runtime=compiled-against-target-Debian
timezone=$TIMEZONE
debian_suite=$DEBIAN_SUITE
debian_mirror=$DEBIAN_MIRROR
source_kind=$SOURCE_KIND
strict_offline=$STRICT_OFFLINE
slim_repo_packages=$SLIM_REPO_COUNT
slim_repo_bytes=$SLIM_REPO_BYTES
aim_payload_preflight=verified
aim_wheelhouse_wheels=$AIM_WHEEL_COUNT
aim_wheelhouse_bytes=$AIM_WHEEL_BYTES
aim_python_install_policy=offline-wheelhouse-first
root_password_ssh=$ROOT_PASSWORD_SSH_EFFECTIVE
media_package_inventory=$MEDIA_INVENTORY_MODE
media_package_count=$MEDIA_PACKAGE_COUNT
boot_root_search=debian-disk-marker
primary_console=tty0
source_volume_id_preserved=1
package_install_phase=first-real-boot-tiered-local-repo
tls_trust_policy=explicit-ca-bundle-plus-apt-secure-http-bootstrap-with-verified-https-promotion
INFO

# Extract and augment the Debian installer initrd. Initrd preseeding is used so
# locale, keyboard, account and partitioning answers are available at installer startup.
gzip -dc "$SOURCE_INITRD" > "$WORK/initrd.cpio"
(
  cd "$WORK/initrd-overlay"
  find . -mindepth 1 -print0 | cpio --null -o -H newc -A -F "$WORK/initrd.cpio" >/dev/null 2>&1
)
gzip -9n < "$WORK/initrd.cpio" > "$WORK/initrd-new.gz"

cp "$SCRIPT_DIR/templates/grub.cfg" "$WORK/grub.cfg"
cp "$SCRIPT_DIR/templates/isolinux.cfg" "$WORK/isolinux.cfg"

boot_fallback_map_args=()
if (( HAVE_SOURCE_GRUB_CFG )); then
  boot_fallback_map_args+=( -map "$SOURCE_GRUB_CFG" /boot/grub/grub-debian-original.cfg )
fi
if (( HAVE_SOURCE_ISOLINUX_CFG )); then
  boot_fallback_map_args+=( -map "$SOURCE_ISOLINUX_CFG" /isolinux/isolinux-debian-original.cfg )
else
  # Do not leave a menu entry that points at a file that does not exist.
  sed -i '/^LABEL debian$/,/^  CONFIG \/isolinux\/isolinux-debian-original.cfg$/d' "$WORK/isolinux.cfg"
fi

# Modify the official ISO in-place semantics while asking xorriso to replay the
# original boot equipment. This keeps the source ISO's BIOS/UEFI/hybrid boot layout.
# The original media MD5 catalog, if present, no longer describes the remaster, so
# remove it rather than leave a knowingly stale media-check file.
md5_args=()
if xorriso -indev "$BASE_ISO" -find /md5sum.txt -type f 2>/dev/null | grep -q '/md5sum.txt$'; then
  md5_args=(-rm /md5sum.txt --)
fi

# r28: /firmware is a sibling of /aimos in the staging tree, so it must be
# mapped explicitly into the remastered ISO. Mapping /aimos alone does not
# include it. Preserve any other firmware from the source media by merging the
# curated network firmware directory, but remove legacy firmware-ipw2x00 first
# so a license-gated package cannot be auto-consumed by Debian Installer.
firmware_iso_args=()
if [[ "$PROFILE" == slim ]]; then
  [[ -d "$FIRMWARE_MEDIA" ]] || { echo 'Slim firmware staging directory is missing before ISO composition.' >&2; exit 1; }
  if xorriso -indev "$BASE_ISO" -find /firmware -type f 2>/dev/null | grep -q '/firmware/firmware-ipw2x00_'; then
    firmware_iso_args+=( -rm '/firmware/firmware-ipw2x00_*.deb' -- )
  fi
  firmware_iso_args+=( -map "$FIRMWARE_MEDIA" /firmware )
fi

python3 - "$SCRIPT_DIR/tools" "$BASE_ISO" "$WORK/cdroot" "$FINAL_OUTPUT" <<'PY_SPACE'
import sys,os
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from build_storage import check_space
base=Path(sys.argv[2]);tree=Path(sys.argv[3]);target=Path(sys.argv[4]).parent
staged=sum(p.stat().st_size for p in tree.rglob('*') if p.is_file())
check_space([(target,base.stat().st_size+staged+256*1024**2)])
PY_SPACE
xorriso \
  -indev "$BASE_ISO" \
  -outdev "$OUTPUT" \
  -map "$WORK/initrd-new.gz" /install.amd/initrd.gz \
  -map "$SOURCE_INITRD" /install.amd/initrd-original.gz \
  -map "$WORK/grub.cfg" /boot/grub/grub.cfg \
  -map "$WORK/isolinux.cfg" /isolinux/isolinux.cfg \
  -map "$WORK/cdroot/aimos" /aimos \
  "${firmware_iso_args[@]}" \
  "${boot_fallback_map_args[@]}" \
  "${md5_args[@]}" \
  -boot_image any replay \
  -commit >/dev/null

OUT_SHA="$(sha256sum "$OUTPUT" | awk '{print $1}')"
printf '%s  %s\n' "$OUT_SHA" "$(basename -- "$OUTPUT")" > "$OUTPUT.sha256"

python3 - "$OUTPUT.manifest.json" "$VERSION" "$BASE_ISO" "$BASE_SHA" "$REQUESTED_BASE_ISO" "$REQUESTED_BASE_SHA" "$REQUESTED_SOURCE_KIND" "$REQUESTED_SOURCE_SUITE" "$AUTO_NETINST_USED" "$AIM_PACKAGE" "$AIM_SHA" "$OUTPUT" "$OUT_SHA" "$ROLE" "$PROFILE" "$TIMEZONE" "$DEBIAN_SUITE" "$DEBIAN_MIRROR" "$SOURCE_KIND" "$STRICT_OFFLINE" "$ROOT_PASSWORD_SSH_EFFECTIVE" "$MEDIA_INVENTORY_MODE" "$MEDIA_PACKAGE_COUNT" "$SLIM_REPO_COUNT" "$SLIM_REPO_BYTES" "$AIM_WHEEL_COUNT" "$AIM_WHEEL_BYTES" "$AIM_PREFLIGHT" "$AIM_WHEELHOUSE/wheelhouse-info.json" "${available[*]}" "${missing[*]}" "$COMPUTE_BUNDLE" "$INSTALL_DISK" <<'PY'
import json, os, sys, time
(out,builder,base,base_sha,requested_base,requested_base_sha,requested_kind,requested_suite,auto_netinst,aim,aim_sha,iso,iso_sha,role,profile,tz,suite,mirror,source_kind,strict,ssh_pw,inventory_mode,inventory_count,repo_count,repo_bytes,wheel_count,wheel_bytes,preflight_path,wheel_info_path,available,missing,compute_bundle,install_disk)=sys.argv[1:]
preflight=json.load(open(preflight_path,encoding="utf-8"))
wheel_info=json.load(open(wheel_info_path,encoding="utf-8"))
data={
  "schema":"aim-os-iso-builder-manifest-v44-r49",
  "builder":builder,
  "built_unix":int(time.time()),
  "source_debian_iso":{"path":os.path.abspath(base),"sha256":base_sha,"kind":source_kind,"suite":suite},
  "requested_source_debian_iso":{"path":os.path.abspath(requested_base),"sha256":requested_base_sha,"kind":requested_kind,"suite":requested_suite or None,"auto_normalized_to_netinst":bool(int(auto_netinst))},
  "aim_payload":{"path":os.path.abspath(aim),"sha256":aim_sha,"preflight":preflight},
  "output_iso":{"path":os.path.abspath(iso),"sha256":iso_sha,"size_bytes":os.path.getsize(iso)},
  "install_policy":{"profile":profile,"role":"auto","initial_role":"unconfigured","runtime_role_resolution":"explicit-installer-or-console-profile","timezone":tz,"locale":"en_US.UTF-8","keyboard":"us","root_account":True,
                    "whole_disk":True,"target_disk":install_disk,"ambiguous_disk_policy":"stop-before-wipe","filesystem":"ext4","root_label":"AIMROOT","network":"systemd-networkd DHCP Ethernet/Wi-Fi",
                    "strict_offline":bool(int(strict)),"root_password_ssh":bool(int(ssh_pw)),"install_recommends":False,"tasksel":False,
                    "boot_root_search":"/.disk/info","primary_console":"tty0","source_volume_id_preserved":True,"installer_hardware_policy":"firmware-aware-offline","installer_firmware_lookup":"enabled","installer_network_probe":False,"postboot_nic_modalias_reprobe":True,"postboot_known_driver_fallback":True,"full_debian_kernel_driver_set":True,"installer_firmware_directory":True,"original_initrd_fallback":True,
                    "partman_profile":"regular-only","partman_skip_optional_lvm_crypto":True,"target_signature_preclean":True,
                    "existing_aimroot_policy":"automatic-full-destructive-reinstall","existing_aimroot_target_preference":True,
                    "tls_trust_policy":"explicit-ca-bundle-plus-apt-secure-http-bootstrap-with-verified-https-promotion","tls_peer_verification_disabled":False},
  "debian_repository":{"mirror":mirror,"suite":suite,"components":["main","contrib","non-free","non-free-firmware"]},
  "source_media_package_inventory":{"mode":inventory_mode,"package_names_indexed":int(inventory_count)},
  "slim_local_repository":{"resolver":"isolated-apt-download-only","enabled":profile=="slim","package_count":int(repo_count),"bytes":int(repo_bytes),"tiered_bootstrap":True,"live_root_self_stage_safe":True,"baseline_admin_tools":["git","nano","ssh","net-tools","open-vm-tools","linux-headers-amd64"]},
  "compute_bundle":{"profile":compute_bundle,"portable_cpu_baseline":True,"source_commit":"7e4c0a96880dae4fc4268ad441f8a6446bd5460a","validation":"target-ABI runtime launch and shared-library closure; real GPU inference qualification required"},
  "aim_python_wheelhouse":{"wheel_count":int(wheel_count),"bytes":int(wheel_bytes),"offline_install_validated":True,"metadata":wheel_info},
  "packages_on_source_media":[x for x in available.split() if x],
  "packages_not_proven_on_source_media":[x for x in missing.split() if x],
}
with open(out,"w",encoding="utf-8") as f: json.dump(data,f,indent=2,sort_keys=True); f.write("\n")
PY

bash "$SCRIPT_DIR/verify-iso.sh" --iso "$OUTPUT" --aim-package "$AIM_PACKAGE" --profile "$PROFILE"

echo
python3 "$SCRIPT_DIR/tools/publish-iso.py" "$OUTPUT" "$FINAL_OUTPUT"
OUTPUT="$FINAL_OUTPUT"
echo "Built: $OUTPUT"
echo "SHA256: $OUT_SHA"
echo "Manifest: $OUTPUT.manifest.json"
# Successful and verified images need not leave per-build CMake logs behind.
if [[ -n "${RUNTIME_DIAG_DIR:-}" && -d "$RUNTIME_DIAG_DIR" ]]; then
  rm -rf -- "$RUNTIME_DIAG_DIR"
fi
