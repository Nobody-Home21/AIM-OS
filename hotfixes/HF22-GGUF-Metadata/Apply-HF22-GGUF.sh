#!/usr/bin/env bash
# Guarded, coordinator/worker HF22 GGUF metadata validation repair.
set -euo pipefail
umask 077
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
BACKUPS=/var/lib/aim-os/hf22-gguf-backups
EXPECTED_OLD=1f0b4d39bd6ea5df271a2e4c7f3a552d384ec08bd856e17a5847e4efc639fbc6
EXPECTED_NEW=a9a30b795a81372b9c2704118df1af10fa44981c82c6c62a30603f8ae7d6f505
PYTHON=/opt/aim-mesh/.venv/bin/python
usage() {
  echo "Usage: sudo bash $0 --check|--apply --coordinator|--worker  OR --rollback /var/lib/aim-os/hf22-gguf-backups/<backup>" >&2
  exit 2
}
[[ ${EUID:-9999} -eq 0 && $# -ge 2 ]] || usage
(cd "$HERE" && sha256sum -c --status CHECKSUMS.sha256) || { echo 'FAIL: HF22 package integrity mismatch' >&2; exit 1; }
[[ -x "$PYTHON" ]] || { echo 'FAIL: AIM Mesh Python environment missing' >&2; exit 1; }
mapfile -t MATCHES < <(find /opt/aim-mesh/.venv/lib -path '*/site-packages/aim_mesh/audio_bridge_v21.py' -type f 2>/dev/null)
[[ ${#MATCHES[@]} -eq 1 ]] || { echo 'FAIL: expected exactly one installed HF21 audio bridge' >&2; exit 1; }
TARGET="${MATCHES[0]}"
case "$1" in
  --check|--apply)
    [[ $# -eq 2 ]] || usage
    case "$2" in
      --coordinator) ROLE=coordinator; SERVICE=aim-mesh-coordinator.service ;;
      --worker) ROLE=worker; SERVICE=aim-mesh-agent.service ;;
      *) usage ;;
    esac
    if [[ "$ROLE" == coordinator ]]; then
      [[ -f /etc/systemd/system/aim-mesh-coordinator.service ]] || { echo 'FAIL: coordinator service is not installed' >&2; exit 1; }
    else
      [[ -f /etc/systemd/system/aim-mesh-agent.service ]] || { echo 'FAIL: worker service is not installed' >&2; exit 1; }
    fi
    NEW_SUM="$(sha256sum "$HERE/audio_bridge_v21.py" | cut -d' ' -f1)"
    [[ "$NEW_SUM" == "$EXPECTED_NEW" ]] || { echo 'FAIL: unexpected HF22 patch content hash' >&2; exit 1; }
    "$PYTHON" - "$HERE/audio_bridge_v21.py" <<'PY'
import pathlib,sys
p=pathlib.Path(sys.argv[1]);compile(p.read_bytes(),str(p),'exec')
PY
    SUM="$(sha256sum "$TARGET" | cut -d' ' -f1)"
    if [[ "$SUM" == "$EXPECTED_NEW" ]]; then
      echo 'PASS: HF22 GGUF parser already installed; no changes needed'
      exit 0
    fi
    [[ "$SUM" == "$EXPECTED_OLD" ]] || { echo "FAIL: installed audio_bridge_v21.py differs from known HF21 baseline (sha256=$SUM); no changes made" >&2; exit 1; }
    if [[ "$1" == --check ]]; then
      echo "PASS: $ROLE has the known HF21 parser; HF22 patch compatible; no live changes made"
      exit 0
    fi
    systemctl is-active --quiet "$SERVICE" || { echo "FAIL: $SERVICE is not active; inspect before patching" >&2; exit 1; }
    mkdir -p -m 0700 -- "$BACKUPS"
    DIR="$BACKUPS/$(date -u +%Y%m%dT%H%M%SZ)-$$"
    mkdir -m 0700 -- "$DIR"
    cp -p -- "$TARGET" "$DIR/audio_bridge_v21.py"
    printf '%s\n' "$ROLE" > "$DIR/role"
    printf '%s\n' "$TARGET" > "$DIR/module-path"
    printf '%s\n' "$EXPECTED_OLD" > "$DIR/old-sha256"
    patch_install() {
      local source="$1" tmp
      tmp="$(mktemp "$(dirname "$TARGET")/.audio_bridge_hf22.XXXXXXXX")"
      install -m 0644 -- "$source" "$tmp"
      chown --reference="$TARGET" "$tmp"
      mv -f -- "$tmp" "$TARGET"
    }
    patch_install "$HERE/audio_bridge_v21.py"
    if ! systemctl restart "$SERVICE" || ! systemctl is-active --quiet "$SERVICE"; then
      echo 'FAIL: service restart failed; reverting HF22 module' >&2
      patch_install "$DIR/audio_bridge_v21.py"
      systemctl restart "$SERVICE" || true
      exit 1
    fi
    echo "PASS: HF22 GGUF parser installed on $ROLE; service active. Rollback: $DIR"
    ;;
  --rollback)
    [[ $# -eq 2 && "$2" == "$BACKUPS"/* ]] || usage
    DIR="$2"
    [[ ! -L "$DIR" && -f "$DIR/audio_bridge_v21.py" && -f "$DIR/role" && -f "$DIR/module-path" ]] || { echo 'FAIL: invalid rollback directory' >&2; exit 1; }
    [[ "$(cat "$DIR/module-path")" == "$TARGET" ]] || { echo 'FAIL: rollback target mismatch' >&2; exit 1; }
    [[ "$(sha256sum "$DIR/audio_bridge_v21.py" | cut -d' ' -f1)" == "$EXPECTED_OLD" ]] || { echo 'FAIL: rollback backup is not the expected original module' >&2; exit 1; }
    [[ "$(sha256sum "$TARGET" | cut -d' ' -f1)" == "$EXPECTED_NEW" ]] || { echo 'FAIL: installed module was modified after HF22; refusing overwrite' >&2; exit 1; }
    case "$(cat "$DIR/role")" in
      coordinator) SERVICE=aim-mesh-coordinator.service ;;
      worker) SERVICE=aim-mesh-agent.service ;;
      *) usage ;;
    esac
    TEMP="$(mktemp "$(dirname "$TARGET")/.audio_bridge_hf22_restore.XXXXXXXX")"
    install -m 0644 -- "$DIR/audio_bridge_v21.py" "$TEMP"
    chown --reference="$TARGET" "$TEMP"
    mv -f -- "$TEMP" "$TARGET"
    systemctl restart "$SERVICE"
    systemctl is-active --quiet "$SERVICE"
    echo 'PASS: restored HF21 GGUF parser from backup'
    ;;
  *) usage ;;
esac
