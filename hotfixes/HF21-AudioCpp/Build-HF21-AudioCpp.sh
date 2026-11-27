#!/usr/bin/env bash
# Build audio.cpp from a trusted, locally reviewed checkout; no implicit network access.
set -euo pipefail
usage() { echo "Usage: bash $0 --source /path/to/audio.cpp [--backend cpu|cuda|vulkan]" >&2; exit 2; }
[[ $# -ge 2 && $1 == --source ]] || usage
SOURCE="$(realpath -e -- "$2")";shift 2
BACKEND=cpu
if [[ $# -gt 0 ]]; then
  [[ $# -eq 2 && $1 == --backend ]] || usage
  BACKEND=$2
fi
[[ -f "$SOURCE/CMakeLists.txt" ]] || { echo 'CMakeLists.txt missing' >&2; exit 1; }
case "$BACKEND" in cpu) FLAGS=();;cuda) FLAGS=(-DENGINE_ENABLE_CUDA=ON);;vulkan) FLAGS=(-DENGINE_ENABLE_VULKAN=ON);;*)usage;;esac
command -v cmake >/dev/null || { echo 'cmake is required' >&2; exit 1; }
cmake -S "$SOURCE" -B "$SOURCE/build-aim-os" "${FLAGS[@]}"
cmake --build "$SOURCE/build-aim-os" --parallel 2 --target audiocpp_server
BIN="$(find "$SOURCE/build-aim-os" -type f -name audiocpp_server -perm /111 | head -1)"
[[ -n "$BIN" ]] || { echo 'Build completed without audiocpp_server binary' >&2; exit 1; }
echo "Built binary: $BIN"
echo 'Review the binary/source, then install on the worker with:'
echo "  sudo bash Configure-HF21-Audio.sh --install-binary '$BIN'"
