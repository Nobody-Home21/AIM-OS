#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
VERSION="r18-headless-nvidia-resolver"
SUITE=""
MIRROR="https://deb.debian.org/debian"
OUTPUT=""
CACHE_DIR="${AIM_ISO_CACHE_DIR:-/var/cache/aim-os-iso-builder}"
PACKAGE_FILES=()
DOWNLOAD_ONLY_FILES=()

on_error() {
  local rc=$?
  printf 'ERROR: build-slim-repo.sh failed at line %s (exit %s): %s\n' "${BASH_LINENO[0]:-${LINENO}}" "$rc" "$BASH_COMMAND" >&2
  python3 "$SCRIPT_DIR/build_storage.py" show "${TMP:-$CACHE_DIR}" "$OUTPUT" "$CACHE_DIR" || true
  exit "$rc"
}
trap on_error ERR

usage() {
  cat <<'USAGE'
Usage: build-slim-repo.sh --suite SUITE --output DIR --packages FILE [--packages FILE ...] [options]

Builds a flat Debian repository containing the explicitly requested AIM OS slim
packages and their complete hard-dependency closure. Resolution/download is done
with isolated APT download-only mode: no package payloads are unpacked and no
package maintainer scripts run in the builder environment.

Options:
  --suite SUITE       Debian codename, e.g. trixie.
  --mirror URL        Debian mirror. Default: https://deb.debian.org/debian
  --output DIR        Output flat repository directory.
  --packages FILE     Runtime package manifest; may be repeated.
  --download-only-packages FILE
                      Package manifest to carry offline without unattended target installation.
  --cache-dir DIR     Persistent repository cache. Default: /var/cache/aim-os-iso-builder
USAGE
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --suite) SUITE="$2"; shift 2 ;;
    --mirror) MIRROR="$2"; shift 2 ;;
    --output) OUTPUT="$2"; shift 2 ;;
    --cache-dir) CACHE_DIR="$2"; shift 2 ;;
    --packages) PACKAGE_FILES+=("$2"); shift 2 ;;
    --download-only-packages) DOWNLOAD_ONLY_FILES+=("$2"); shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 2 ;;
  esac
done

[[ -n "$SUITE" ]] || { echo '--suite is required' >&2; exit 2; }
[[ "$SUITE" =~ ^[a-z0-9][a-z0-9+.-]*$ ]] || { echo "Invalid Debian suite: $SUITE" >&2; exit 2; }
[[ -n "$OUTPUT" ]] || { echo '--output is required' >&2; exit 2; }
((${#PACKAGE_FILES[@]})) || { echo 'At least one --packages manifest is required' >&2; exit 2; }
for f in "${PACKAGE_FILES[@]}"; do [[ -f "$f" ]] || { echo "Package manifest not found: $f" >&2; exit 2; }; done
for f in "${DOWNLOAD_ONLY_FILES[@]}"; do [[ -f "$f" ]] || { echo "Download-only package manifest not found: $f" >&2; exit 2; }; done

if [[ ${EUID:-$(id -u)} -ne 0 ]]; then
  cat >&2 <<'ROOTREQ'
Slim repository generation needs root inside the Linux build environment because
APT uses a private temporary resolver state. The Windows/WSL wrapper invokes the
Linux builder as WSL root automatically. Native Linux users should run the main
builder with sudo when using --profile slim.
ROOTREQ
  exit 1
fi

for c in apt-get dpkg-scanpackages dpkg-deb sha256sum gzip tar awk sed sort grep python3 find wc cp rm mkdir mv du; do
  command -v "$c" >/dev/null 2>&1 || { echo "Missing slim-repository build dependency: $c" >&2; exit 127; }
done

packages=()
for f in "${PACKAGE_FILES[@]}"; do
  while IFS= read -r raw || [[ -n "$raw" ]]; do
    line="${raw%%#*}"
    line="$(printf '%s' "$line" | awk '{$1=$1; print}')"
    [[ -n "$line" ]] || continue
    [[ "$line" =~ ^[a-z0-9][a-z0-9+.-]*$ ]] || { echo "Invalid package name '$line' in $f" >&2; exit 1; }
    packages+=("$line")
  done < "$f"
done
mapfile -t packages < <(printf '%s\n' "${packages[@]}" | sort -u)
((${#packages[@]})) || { echo 'Package manifests resolved to an empty set.' >&2; exit 1; }

download_only_packages=()
for f in "${DOWNLOAD_ONLY_FILES[@]}"; do
  while IFS= read -r raw || [[ -n "$raw" ]]; do
    line="${raw%%#*}"
    line="$(printf '%s' "$line" | awk '{$1=$1; print}')"
    [[ -n "$line" ]] || continue
    [[ "$line" =~ ^[a-z0-9][a-z0-9+.-]*$ ]] || { echo "Invalid package name '$line' in $f" >&2; exit 1; }
    download_only_packages+=("$line")
  done < "$f"
done
if ((${#download_only_packages[@]})); then
  mapfile -t download_only_packages < <(printf '%s\n' "${download_only_packages[@]}" | sort -u)
fi

# Resolve runtime and offline-only packages in one transaction. The requested
# packages and complete hard dependencies are downloaded without extraction.
# They are NOT installed/configured. This is deliberate: firmware,
# kernel, DKMS and other maintainer scripts must never execute in the WSL builder.
all_resolve_packages=("${packages[@]}")
if ((${#download_only_packages[@]})); then
  all_resolve_packages+=("${download_only_packages[@]}")
fi
mapfile -t all_resolve_packages < <(printf '%s\n' "${all_resolve_packages[@]}" | sort -u)

mkdir -p "$CACHE_DIR"
key_material="$(mktemp "$CACHE_DIR/.slim-key.XXXXXXXX")"
trap 'rm -f "$key_material"' EXIT
{
  printf 'version=%s\nsuite=%s\nmirror=%s\n' "$VERSION" "$SUITE" "$MIRROR"
  printf 'package=%s\n' "${packages[@]}"
  if ((${#download_only_packages[@]})); then printf 'download-only=%s\n' "${download_only_packages[@]}"; fi
} > "$key_material"
CACHE_KEY="$(sha256sum "$key_material" | awk '{print $1}')"
CACHE_TAR="$CACHE_DIR/slim-repo-${SUITE}-${CACHE_KEY}.tar.gz"

python3 - "$OUTPUT" "$CACHE_DIR" "${PACKAGE_FILES[@]}" "${DOWNLOAD_ONLY_FILES[@]}" <<'PY_PATH'
from pathlib import Path
import sys
output,cache,*inputs=map(Path,sys.argv[1:])
if output.is_symlink() or output.resolve()==Path('/') or output.resolve()==cache.resolve() or output.resolve() in cache.resolve().parents:
    raise SystemExit('Unsafe repository output path; refusing recursive removal')
if any(output.resolve()==p.resolve() or output.resolve() in p.resolve().parents for p in inputs):
    raise SystemExit('Repository output may not contain an input package manifest')
PY_PATH
rm -rf "$OUTPUT"
mkdir -p "$OUTPUT"
if [[ -s "$CACHE_TAR" ]]; then
  echo "Reusing cached AIM OS slim repository: $CACHE_TAR"
  tar -xzf "$CACHE_TAR" -C "$OUTPUT"
  [[ -s "$OUTPUT/Packages.gz" && -s "$OUTPUT/SHA256SUMS" ]] || {
    echo 'Cached slim repository is incomplete; rebuilding.' >&2
    rm -rf "$OUTPUT"; mkdir -p "$OUTPUT"; rm -f "$CACHE_TAR"
  }
fi
if [[ -s "$OUTPUT/Packages.gz" && -s "$OUTPUT/SHA256SUMS" ]]; then
  if (cd "$OUTPUT" && sha256sum -c SHA256SUMS >/dev/null 2>&1); then
    python3 - "$SCRIPT_DIR" "$OUTPUT" <<'PY_CACHE_POLICY'
import subprocess,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from headless_policy import validate
validate([subprocess.check_output(['dpkg-deb','-f',str(p),'Package'],text=True).strip() for p in Path(sys.argv[2]).glob('*.deb')], 'cached repository')
PY_CACHE_POLICY
    echo "Slim repository cache verified ($(find "$OUTPUT" -maxdepth 1 -name '*.deb' -type f | wc -l) debs)."
    exit 0
  fi
  echo 'Cached slim repository failed checksum validation; rebuilding.' >&2
  rm -rf "$OUTPUT"
  mkdir -p "$OUTPUT"
  rm -f "$CACHE_TAR"
fi

TMP="$(python3 "$SCRIPT_DIR/build_storage.py" allocate slim)"
cleanup_tmp() { rm -rf "$TMP"; }
trap 'cleanup_tmp; rm -f "$key_material"' EXIT
ROOT="$TMP/root"
# Use an empty, private package status database and Debian-only signed sources.
# Host packages never satisfy target dependencies; nothing is unpacked/configured.
printf 'Resolving/downloading AIM OS slim package closure for Debian %s with isolated APT download-only mode...\n' "$SUITE"
python3 "$SCRIPT_DIR/download_slim_packages.py" --root "$ROOT" --suite "$SUITE" \
  --mirror "$MIRROR" --output "$OUTPUT" --cache "$CACHE_DIR" "${all_resolve_packages[@]}"

shopt -s nullglob
kept=0
for deb in "$ROOT"/archives/*.deb; do
  [[ -s "$deb" ]] || continue
  mv -f "$deb" "$OUTPUT/"
  kept=$((kept + 1))
done
shopt -u nullglob
(( kept > 0 )) || { echo 'Slim repository resolver produced no package payloads.' >&2; exit 1; }

staged_names="$TMP/staged-package-names.txt"
: > "$staged_names"
for deb in "$OUTPUT"/*.deb; do
  [[ -f "$deb" ]] || continue
  dpkg-deb -f "$deb" Package >> "$staged_names"
done
sort -u -o "$staged_names" "$staged_names"
python3 "$SCRIPT_DIR/headless_policy.py" "$staged_names"

missing_requested=()
for pkg in "${all_resolve_packages[@]}"; do
  grep -Fxq "$pkg" "$staged_names" || missing_requested+=("$pkg")
done
if ((${#missing_requested[@]})); then
  printf 'Requested packages were not staged by the download-only resolver:\n  %s\n' "${missing_requested[@]}" >&2
  exit 1
fi

(
  cd "$OUTPUT"
  LC_ALL=C dpkg-scanpackages --multiversion . /dev/null > Packages
  gzip -9n -c Packages > Packages.gz
  rm -f Packages
  sha256sum ./*.deb Packages.gz > SHA256SUMS
)

python3 - "$OUTPUT/repo-info.json" "$VERSION" "$SUITE" "$MIRROR" "$CACHE_KEY" "$kept" "${packages[*]}" "${download_only_packages[*]-}" <<'PY'
import json, sys, time, subprocess, hashlib
from pathlib import Path
out, version, suite, mirror, key, kept, requested, download_only = sys.argv[1:]
data = {
    "schema": "aim-os-slim-repo-v1",
    "builder": version,
    "suite": suite,
    "architecture": "amd64",
    "mirror": mirror,
    "cache_key": key,
    "deb_count": int(kept),
    "requested_packages": requested.split(),
    "download_only_packages": download_only.split(),
    "resolver_mode": "isolated-apt-download-only-no-extraction-no-maintainer-scripts",
    "created_unix": int(time.time()),
    "install_recommends": False,
    "install_suggests": False,
}
data['resolved_packages']=[]
def checksum(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        while chunk:=f.read(1024*1024):h.update(chunk)
    return h.hexdigest()
for p in sorted(Path(out).parent.glob('*.deb')):
    fields=subprocess.check_output(['dpkg-deb','-f',str(p),'Package','Version','Architecture'],text=True).splitlines()
    values={k:v.strip() for k,v in (line.split(':',1) for line in fields if ':' in line)}
    data['resolved_packages'].append({'file':p.name,'package':values.get('Package'),'version':values.get('Version'),'architecture':values.get('Architecture'),'bytes':p.stat().st_size,'sha256':checksum(p)})
with open(out, "w", encoding="utf-8") as f:
    json.dump(data, f, indent=2, sort_keys=True)
    f.write("\n")
PY

# Capacity can change during downloads. Recheck before writing the cache copy.
python3 - "$SCRIPT_DIR" "$OUTPUT" "$CACHE_DIR" <<'PY_CACHE_SPACE'
import sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from build_storage import check_space
size=sum(p.stat().st_size for p in Path(sys.argv[2]).iterdir() if p.is_file())
check_space([(Path(sys.argv[3]),size+size//20)])
PY_CACHE_SPACE
# Cache a deterministic copy so subsequent ISO builds do not rerun dependency resolution.
tar --sort=name --mtime='UTC 1970-01-01' --owner=0 --group=0 --numeric-owner -czf "$CACHE_TAR.tmp" -C "$OUTPUT" .
mv -f "$CACHE_TAR.tmp" "$CACHE_TAR"

printf 'Built AIM OS slim repository: %s .deb files (download-only resolver; no package maintainer scripts executed)\n' "$kept"
du -sh "$OUTPUT" | awk '{print "Slim repository size: "$1}'
