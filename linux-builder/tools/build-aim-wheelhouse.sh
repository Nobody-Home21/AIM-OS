#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
SUITE=""
MIRROR=""
CACHE_DIR=""
AIM_PACKAGE=""
PREFLIGHT=""
OUTPUT=""

usage() {
  echo "usage: $0 --suite CODENAME --mirror URL --cache-dir DIR --aim-package ZIP --preflight JSON --output DIR" >&2
}
while [[ $# -gt 0 ]]; do
  case "$1" in
    --suite) SUITE="$2"; shift 2 ;;
    --mirror) MIRROR="$2"; shift 2 ;;
    --cache-dir) CACHE_DIR="$2"; shift 2 ;;
    --aim-package) AIM_PACKAGE="$2"; shift 2 ;;
    --preflight) PREFLIGHT="$2"; shift 2 ;;
    --output) OUTPUT="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage; exit 2 ;;
  esac
done
for v in SUITE MIRROR CACHE_DIR AIM_PACKAGE PREFLIGHT OUTPUT; do [[ -n "${!v}" ]] || { usage; exit 2; }; done
[[ -f "$AIM_PACKAGE" && -s "$PREFLIGHT" ]] || { echo 'AIM package/preflight missing' >&2; exit 1; }
for c in mmdebstrap python3 sha256sum chroot; do command -v "$c" >/dev/null 2>&1 || { echo "Missing wheelhouse build dependency: $c" >&2; exit 1; }; done

AIM_SHA="$(sha256sum "$AIM_PACKAGE" | awk '{print $1}')"
KEY="$(printf '%s\n%s\n%s\n%s\n' "$AIM_SHA" "$SUITE" "$MIRROR" 'aim-wheelhouse-r1' | sha256sum | awk '{print $1}')"
CACHE="$CACHE_DIR/wheelhouse/$KEY"
if [[ -s "$CACHE/SHA256SUMS" && -s "$CACHE/wheelhouse-info.json" ]]; then
  if (cd "$CACHE" && sha256sum -c SHA256SUMS >/dev/null 2>&1); then
    rm -rf "$OUTPUT"; mkdir -p "$OUTPUT"; cp -a "$CACHE/." "$OUTPUT/"
    echo "Reusing verified AIM Python wheelhouse cache: $CACHE"
    exit 0
  fi
fi

# A target Debian chroot must not be created on /tmp when /tmp is nodev.
# Use a private Linux-native workdir that passes real character-device opens.
TMP="$(python3 "$SCRIPT_DIR/allocate-chroot-workdir.py" wheelhouse)"
trap 'rm -rf -- "$TMP"' EXIT
mkdir -p "$TMP/mesh-src" "$TMP/out"

python3 - "$AIM_PACKAGE" "$PREFLIGHT" "$TMP/mesh.zip" "$TMP/deps.txt" <<'PY'
import json, os, sys, zipfile
pkg, info_path, mesh_out, deps_out = sys.argv[1:]
info=json.load(open(info_path, encoding='utf-8'))
mesh=info.get('mesh_payload')
deps=info.get('mesh_dependencies') or []
if not mesh or not deps:
    raise SystemExit('preflight is missing AIM Mesh path/dependencies')
with zipfile.ZipFile(pkg) as z:
    names=set(z.namelist())
    if mesh not in names:
        raise SystemExit('preflight AIM Mesh path is absent from release ZIP')
    data=z.read(mesh)
    extras=[n for n in names if n.endswith('/core/aim-os-v05/extension-requirements.txt')]
    if len(extras)!=1:raise SystemExit('Release requires one extension dependency manifest')
    deps += z.read(extras[0]).decode('utf8').splitlines()
open(mesh_out,'wb').write(data)
with open(deps_out,'w',encoding='utf-8') as f:
    for dep in deps:
        if '\n' in dep or '\r' in dep or dep.startswith('-'):
            raise SystemExit('unsafe dependency string in AIM Mesh metadata')
        f.write(dep+'\n')
PY

python3 - "$TMP/mesh.zip" "$TMP/mesh-src" "$PREFLIGHT" > "$TMP/mesh-root.txt" <<'PY'
import json, os, stat, sys, zipfile
from pathlib import Path, PurePosixPath
src,dst,preflight=sys.argv[1:]
info=json.load(open(preflight,encoding='utf-8'))
pyproject=str(info.get('mesh_pyproject') or '')
with zipfile.ZipFile(src) as z:
    names=set()
    for i in z.infolist():
        n=i.filename.replace('\\','/')
        while n.startswith('./'): n=n[2:]
        p=PurePosixPath(n)
        if not n or n.startswith('/') or '..' in p.parts:
            raise SystemExit('unsafe path in AIM Mesh ZIP: '+n)
        mode=(i.external_attr >> 16) & 0xffff
        if stat.S_ISLNK(mode):
            raise SystemExit('symlink not allowed in AIM Mesh ZIP: '+n)
        names.add(n)
    if pyproject not in names:
        raise SystemExit('preflight pyproject path is absent from AIM Mesh ZIP: '+pyproject)
    z.extractall(dst)
project=(Path(dst) / PurePosixPath(pyproject)).parent.resolve()
root=Path(dst).resolve()
try:
    project.relative_to(root)
except ValueError:
    raise SystemExit('resolved AIM Mesh project path escaped extraction root')
print(project)
PY
MESH_TOP="$(cat "$TMP/mesh-root.txt")"
[[ -n "$MESH_TOP" && -f "$MESH_TOP/pyproject.toml" ]] || { echo 'Unable to locate extracted AIM Mesh source root.' >&2; exit 1; }

ROOTFS="$TMP/rootfs"
mkdir -p "$ROOTFS"
echo "Building target-Python wheelhouse with Debian $SUITE runtime..."
mmdebstrap --variant=minbase \
  --architectures=amd64 \
  --include=python3,python3-venv,python3-pip,ca-certificates \
  --aptopt='APT::Install-Recommends "false"' \
  "$SUITE" "$ROOTFS" "$MIRROR" >/dev/null

# The target must provide real /dev character devices before pip/venv builds.
# Keep this consistent with the runtime-bundle Ninja/CMake chroot preflight.
bash "$SCRIPT_DIR/verify-target-chroot.sh" "$ROOTFS" --devices-only

mkdir -p "$ROOTFS/tmp/aim-mesh-src" "$ROOTFS/tmp/wheelhouse"
cp -a "$MESH_TOP/." "$ROOTFS/tmp/aim-mesh-src/"
cp "$TMP/deps.txt" "$ROOTFS/tmp/deps.txt"

# Download only binary dependency wheels for the exact Debian target Python.
# If any dependency lacks a compatible wheel, fail the ISO build now rather
# than discovering it on the installed appliance.
mapfile -t DEPS < "$TMP/deps.txt"
chroot "$ROOTFS" env PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1 \
  python3 -m pip download --only-binary=:all: --dest /tmp/wheelhouse \
  pip setuptools wheel "${DEPS[@]}"

# Build the local AIM Mesh project in an isolated build venv.  Do not assume
# Debian's system Python already has the exact setuptools/wheel versions needed
# by the release's PEP 517 backend.
chroot "$ROOTFS" python3 -m venv /tmp/build-venv
chroot "$ROOTFS" env PIP_NO_INDEX=1 PIP_FIND_LINKS=/tmp/wheelhouse PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1 \
  /tmp/build-venv/bin/python -m pip install --upgrade pip setuptools wheel >/dev/null
chroot "$ROOTFS" env PIP_NO_INDEX=1 PIP_FIND_LINKS=/tmp/wheelhouse PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1 \
  /tmp/build-venv/bin/python -m pip wheel --no-deps --no-build-isolation --wheel-dir /tmp/wheelhouse /tmp/aim-mesh-src

# Prove the wheelhouse is actually sufficient with networking disabled at pip's
# resolver layer. This mirrors the environment exported by first boot.
chroot "$ROOTFS" python3 -m venv /tmp/verify-venv
chroot "$ROOTFS" env PIP_NO_INDEX=1 PIP_FIND_LINKS=/tmp/wheelhouse PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1 \
  /tmp/verify-venv/bin/python -m pip install --upgrade pip setuptools wheel >/dev/null
chroot "$ROOTFS" env PIP_NO_INDEX=1 PIP_FIND_LINKS=/tmp/wheelhouse PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1 \
  /tmp/verify-venv/bin/python -m pip install /tmp/aim-mesh-src "${DEPS[@]}" >/dev/null
chroot "$ROOTFS" /tmp/verify-venv/bin/python -m pip check >/dev/null
chroot "$ROOTFS" /tmp/verify-venv/bin/python - <<'PY'
import importlib.metadata as md
import aim_mesh,mcp,uvicorn,yaml
version=getattr(aim_mesh,'__version__',None) or md.version('aim-mesh')
if not version:
    raise SystemExit('AIM Mesh installed but version could not be determined')
print('AIM wheelhouse offline import validation passed:', version)
PY

cp -a "$ROOTFS/tmp/wheelhouse/." "$TMP/out/"
python3 - "$TMP/out" "$PREFLIGHT" "$SUITE" "$MIRROR" <<'PY'
import hashlib,json,os,sys
out,preflight,suite,mirror=sys.argv[1:]
info=json.load(open(preflight,encoding='utf-8'))
wheels=sorted(x for x in os.listdir(out) if x.endswith('.whl'))
if len(wheels) < 10:
    raise SystemExit(f'wheelhouse unexpectedly small: {len(wheels)} wheels')
meta={
 'schema':'aim-os-wheelhouse-v1',
 'debian_suite':suite,
 'mirror':mirror,
 'aim_payload_sha256':info['sha256'],
 'aim_mesh_version':info.get('mesh_version'),
 'target':'linux-amd64-target-python',
 'offline_install_validated':True,
 'wheel_count':len(wheels),
 'wheels':wheels,
}
with open(os.path.join(out,'wheelhouse-info.json'),'w',encoding='utf-8') as f:
    json.dump(meta,f,indent=2,sort_keys=True); f.write('\n')
with open(os.path.join(out,'SHA256SUMS'),'w',encoding='utf-8') as f:
    for name in sorted(os.listdir(out)):
        if name=='SHA256SUMS' or not os.path.isfile(os.path.join(out,name)): continue
        h=hashlib.sha256(open(os.path.join(out,name),'rb').read()).hexdigest()
        f.write(f'{h}  {name}\n')
PY
(cd "$TMP/out" && sha256sum -c SHA256SUMS >/dev/null)
rm -rf "$CACHE"; mkdir -p "$CACHE"; cp -a "$TMP/out/." "$CACHE/"
rm -rf "$OUTPUT"; mkdir -p "$OUTPUT"; cp -a "$TMP/out/." "$OUTPUT/"
echo "AIM offline wheelhouse ready: $(find "$OUTPUT" -maxdepth 1 -type f -name '*.whl' | wc -l) wheels"
