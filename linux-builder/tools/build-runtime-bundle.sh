#!/usr/bin/env bash
set -Eeuo pipefail
# Resolve against the target Debian ABI, not the builder/WSL host.
SUITE="$1"; MIRROR="$2"; AIM_PACKAGE="$3"; OUTPUT="$4"; CACHE="$5"
HELPER_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
[[ "$SUITE" =~ ^[a-z0-9][a-z0-9+.-]*$ && -f "$AIM_PACKAGE" ]] || exit 2
mkdir -p "$OUTPUT" "$CACHE/runtime"
# Diagnostic artifacts are explicitly placed beside the requested ISO, rather
# than inside the transient chroot or extracted Windows builder directory.
# Only this stage's output is persisted; never capture secret environment vars.
DIAG="${AIM_RUNTIME_DIAGNOSTICS_DIR:-}"
RUNTIME_STAGE=initialization
ROOTFS=""
if [[ -n "$DIAG" ]]; then
  mkdir -p -- "$DIAG"
  chmod 700 "$DIAG" 2>/dev/null || true
fi
runtime_stage() {
  RUNTIME_STAGE="$1"
  shift
  echo "[AIM runtime] $RUNTIME_STAGE"
  if [[ -n "$DIAG" ]]; then
    "$@" 2>&1 | tee "$DIAG/$RUNTIME_STAGE.log"
  else
    "$@"
  fi
}
retain_runtime_cmake_artifacts() {
  [[ -n "$DIAG" && -n "$ROOTFS" ]] || return 0
  local b="$ROOTFS/opt/llama.cpp/build" path
  for path in CMakeCache.txt CMakeFiles/CMakeConfigureLog.yaml CMakeFiles/CMakeError.log CMakeFiles/CMakeOutput.log; do
    if [[ -f "$b/$path" ]]; then
      mkdir -p -- "$DIAG/$(dirname -- "$path")"
      cp -- "$b/$path" "$DIAG/$path" || true
    fi
  done
}
on_runtime_error() {
  local rc=$? log=""
  trap - ERR
  retain_runtime_cmake_artifacts
  echo "ERROR: AIM OS portable runtime stage '$RUNTIME_STAGE' failed (exit $rc)." >&2
  if [[ -n "$DIAG" ]]; then
    log="$DIAG/$RUNTIME_STAGE.log"
    if [[ -f "$log" ]]; then
      echo '--- Original diagnostic lines (from stage log) ---' >&2
      python3 - "$log" <<'PY_DIAG' >&2
import re,sys
from pathlib import Path
lines=Path(sys.argv[1]).read_text(encoding='utf-8',errors='replace').splitlines()
pattern=re.compile(r'CMake Error|Could NOT find|No CMAKE_.*COMPILER|error:|fatal error:|FAILED:|Configuring incomplete',re.I)
indices=[i for i,line in enumerate(lines) if pattern.search(line)]
indices=indices[:8] if indices else list(range(max(0,len(lines)-12),len(lines)))
seen=set()
for i in indices:
    for j in range(max(0,i-1),min(len(lines),i+5)):
        if j not in seen:
            print(f'{j+1}: {lines[j]}');seen.add(j)
PY_DIAG
    fi
    echo "RUNTIME_DIAGNOSTICS_DIR: $DIAG" >&2
    echo 'Keep these logs and include cmake-configure.log when reporting a configuration failure.' >&2
  fi
  exit "$rc"
}
trap on_runtime_error ERR
# /tmp may be nodev under Debian/WSL. A valid character inode is not enough:
# Ninja needs to OPEN /dev/null. Select a private Linux-native directory and
# prove real device access before bootstrapping the target Debian environment.
RUNTIME_STAGE=target-workspace-selection
echo "[AIM runtime] $RUNTIME_STAGE"
if [[ -n "$DIAG" ]]; then
  TMP="$(python3 "$HELPER_DIR/allocate-chroot-workdir.py" runtime 2> >(tee "$DIAG/$RUNTIME_STAGE.log" >&2))"
else
  TMP="$(python3 "$HELPER_DIR/allocate-chroot-workdir.py" runtime)"
fi
trap 'rm -rf -- "$TMP"' EXIT
python3 - "$AIM_PACKAGE" "$TMP/pin.json" <<'PY'
import json,re,sys,zipfile
with zipfile.ZipFile(sys.argv[1]) as z:
 names=[n for n in z.namelist() if n.endswith('/core/aim-os-v05/bin/aim-os-node-helper-v05')]
 if len(names)!=1:raise SystemExit('Release does not contain one canonical helper')
 text=z.read(names[0]).decode()
 pins={k:re.search(r"(?m)^"+k+r" = '([^']+)'",text).group(1) for k in ['LLAMA_CPP_ORIGIN','LLAMA_CPP_RELEASE','LLAMA_CPP_COMMIT']}
 if not re.fullmatch('[0-9a-f]{40}',pins['LLAMA_CPP_COMMIT']):raise SystemExit('Invalid source pin')
 json.dump(pins,open(sys.argv[2],'w'))
PY
readarray -t PIN < <(python3 - "$TMP/pin.json" <<'PY'
import json,sys
p=json.load(open(sys.argv[1]));print(p['LLAMA_CPP_ORIGIN']);print(p['LLAMA_CPP_RELEASE']);print(p['LLAMA_CPP_COMMIT'])
PY
)
ORIGIN="${PIN[0]}"; RELEASE="${PIN[1]}"; COMMIT="${PIN[2]}"
if [[ -n "$DIAG" ]]; then
  printf 'Debian suite: %s\nSource release: %s\nSource commit: %s\nBackend: portable CPU with RPC and HTTPS\n' \
    "$SUITE" "$RELEASE" "$COMMIT" > "$DIAG/runtime-source.txt"
fi
SOURCE="$CACHE/runtime/$COMMIT-source"
if [[ ! -d "$SOURCE/.git" ]]; then
 rm -rf -- "$SOURCE.part"
 RUNTIME_STAGE=source-clone
 git clone --depth=1 --single-branch --branch "$RELEASE" "$ORIGIN" "$SOURCE.part"
 [[ "$(git -C "$SOURCE.part" rev-parse HEAD)" == "$COMMIT" ]] || { echo 'llama source pin mismatch' >&2; exit 1; }
 mv "$SOURCE.part" "$SOURCE"
fi
[[ "$(git -C "$SOURCE" rev-parse HEAD)" == "$COMMIT" ]] || exit 1
git -C "$SOURCE" reset --hard "$COMMIT" >/dev/null
git -C "$SOURCE" clean -fdx >/dev/null
ROOTFS="$TMP/rootfs"
runtime_stage target-debian-bootstrap mmdebstrap --variant=minbase --architectures=amd64 --include=ca-certificates,git,cmake,ninja-build,build-essential,binutils,pkg-config,libssl-dev,python3 --aptopt='APT::Install-Recommends "false"' "$SUITE" "$ROOTFS" "$MIRROR"
mkdir -p "$ROOTFS/opt/llama.cpp"; cp -a "$SOURCE/." "$ROOTFS/opt/llama.cpp/"
runtime_stage target-chroot-preflight bash "$HELPER_DIR/verify-target-chroot.sh" "$ROOTFS" --toolchain
JOBS="$(python3 - <<'PY'
import os
from pathlib import Path
m=int(next(x.split()[1] for x in Path('/proc/meminfo').read_text().splitlines() if x.startswith('MemAvailable:')))*1024
print(max(1,min(os.cpu_count() or 1,m//(2*1024**3),8)))
PY
)"
runtime_stage cmake-configure chroot "$ROOTFS" cmake -S /opt/llama.cpp -B /opt/llama.cpp/build -G Ninja -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=OFF -DGGML_SSE42=OFF -DGGML_AVX=OFF -DGGML_AVX2=OFF -DGGML_FMA=OFF -DGGML_F16C=OFF -DGGML_BMI2=OFF -DGGML_AVX512=OFF -DGGML_RPC=ON -DGGML_CUDA=OFF -DGGML_BACKEND_DL=OFF -DLLAMA_OPENSSL=ON -DLLAMA_BUILD_COMMON=ON -DLLAMA_BUILD_TOOLS=ON -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_SERVER=ON -DLLAMA_BUILD_APP=ON -DLLAMA_BUILD_UI=OFF -DLLAMA_USE_PREBUILT_UI=OFF -DBUILD_SHARED_LIBS=ON '-DCMAKE_BUILD_RPATH=$ORIGIN' '-DCMAKE_INSTALL_RPATH=$ORIGIN' -DCMAKE_BUILD_RPATH_USE_ORIGIN=ON -DCMAKE_BUILD_WITH_INSTALL_RPATH=ON -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
runtime_stage cmake-build chroot "$ROOTFS" cmake --build /opt/llama.cpp/build --parallel "$JOBS" --target llama-app llama-cli llama-server llama-bench ggml-rpc-server
# A minimal mmdebstrap root has no mounted /proc. glibc can then fail to
# discover $ORIGIN through /proc/self/exe, despite the library being present.
# Verify the real ELF paths first, then scope an explicit search directory to
# these disposable chroot probes. Never export it into the installed runtime.
runtime_stage shared-library-verification python3 "$HELPER_DIR/verify-runtime-loader.py" "$ROOTFS"
runtime_chroot() {
  chroot "$ROOTFS" /usr/bin/env LD_LIBRARY_PATH=/opt/llama.cpp/build/bin "$@"
}
runtime_stage runtime-version runtime_chroot /opt/llama.cpp/build/bin/llama-server --version
runtime_stage runtime-devices runtime_chroot /opt/llama.cpp/build/bin/llama-server --list-devices
python3 - "$ROOTFS/opt/llama.cpp" "$TMP/pin.json" <<'PY'
import json,sys,time
from pathlib import Path
root=Path(sys.argv[1]);pin=json.load(open(sys.argv[2]));p={'release':pin['LLAMA_CPP_RELEASE'],'commit':pin['LLAMA_CPP_COMMIT'],'accelerator_backend':'cpu','rpc':True,'https':True,'cuda':False,'shared_libraries':True,'runtime_rpath':'$ORIGIN','profile':'management-and-runtime','built_at':int(time.time()),'portable_cpu':True,'cpu_instruction_baseline':'x86-64-sse2'}
(root/'.aim-os-build-provenance.json').write_text(json.dumps(p,indent=2))
PY
mkdir -p "$OUTPUT/llama.cpp"
cp -a "$ROOTFS/opt/llama.cpp/." "$OUTPUT/llama.cpp/"
# Preserve source and runtime, omit reproducible compiler intermediates.
find "$OUTPUT/llama.cpp/build" -type f \( -name '*.o' -o -name '*.a' \) -delete
cp "$TMP/pin.json" "$OUTPUT/source-pin.json"
chroot "$ROOTFS" dpkg-query -W -f='${Package}\t${Version}\t${Architecture}\n' > "$OUTPUT/build-dependencies.tsv"
(cd "$OUTPUT" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS)
printf 'Prepared offline source and verified portable CPU runtime: %s %s\n' "$RELEASE" "$COMMIT"
if [[ -n "$DIAG" ]]; then echo "Runtime build diagnostics (preserved until ISO verification): $DIAG"; fi
