#!/usr/bin/env bash
# HF24: context-verified fix for audio.cpp text-chat catalog and JSON tool-schema echoes.
# No model, certificate, enrollment, permissions or llama.cpp configuration changes.
set -euo pipefail
umask 077
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
BACKUPS=/var/lib/aim-os/hf24-audio-tools-backups
FILES=(audio_bridge_v21.py tool_call_guard_v23.py central_services_v05.py cluster_fabric_v06.py)
OLD_AUDIO=a9a30b795a81372b9c2704118df1af10fa44981c82c6c62a30603f8ae7d6f505
OLD_GUARD=90e166101cbfe5fb242c9c309ee0ac72d4301950abe383800eb4cd727da358ec
NEW_AUDIO=3f1975c1467b2f9c93113934fae05e5c0b31f56ea20fd119d37629793c37a608
NEW_GUARD=b6e54d6f30f84d7a13316ec0d3e5d3420562e0059eee1ae49406f9b79aa2b7c5
usage() {
  echo "Usage: sudo bash $0 --check|--apply --coordinator|--worker OR --rollback /var/lib/aim-os/hf24-audio-tools-backups/<id>" >&2
  exit 2
}
[[ ${EUID:-999} -eq 0 && $# -eq 2 ]] || usage
( cd "$HERE" && sha256sum -c --status PATCH-CHECKSUMS.sha256 ) || { echo 'FAIL: HF24 package checksum mismatch' >&2; exit 1; }
command -v patch >/dev/null || { echo 'FAIL: GNU patch missing' >&2; exit 1; }
case "$1" in
  --check|--apply)
    case "$2" in
      --coordinator) ROLE=coordinator; SERVICE=aim-mesh-coordinator.service ;;
      --worker) ROLE=worker; SERVICE=aim-mesh-agent.service ;;
      *) usage ;;
    esac
    ;;
  --rollback) ROLE=''; SERVICE='' ;;
  *) usage ;;
esac
[[ -d /opt/aim-mesh/.venv/lib && -x /opt/aim-mesh/.venv/bin/python ]] || { echo 'FAIL: AIM Mesh Python virtual environment missing' >&2; exit 1; }
mapfile -t MODULES < <(find /opt/aim-mesh/.venv/lib -path '*/site-packages/aim_mesh/audio_bridge_v21.py' -type f 2>/dev/null)
[[ ${#MODULES[@]} -eq 1 ]] || { echo 'FAIL: expected one installed HF22 bridge' >&2; exit 1; }
DEST="$(dirname -- "${MODULES[0]}")"
PY=/opt/aim-mesh/.venv/bin/python
for f in "${FILES[@]}"; do
  [[ -f "$DEST/$f" && ! -L "$DEST/$f" ]] || { echo "FAIL: missing or symlinked installed $f" >&2; exit 1; }
done
sha() { sha256sum "$1" | cut -d' ' -f1; }
install_atomic() {
  local src="$1" target="$2" temp
  temp="$(mktemp "$(dirname "$target")/.hf24.XXXXXXXX")"
  install -m 0644 -- "$src" "$temp"
  chown --reference="$target" "$temp"
  mv -f -- "$temp" "$target"
}
if [[ "$1" == --rollback ]]; then
  DIR="$2"
  [[ "$DIR" == "$BACKUPS/"* && ! -L "$DIR" && -d "$DIR" && -f "$DIR/role" && -f "$DIR/module-path" ]] || { echo 'FAIL: invalid rollback directory' >&2; exit 1; }
  [[ "$(cat "$DIR/module-path")" == "$DEST" ]] || { echo 'FAIL: rollback destination mismatch' >&2; exit 1; }
  case "$(cat "$DIR/role")" in
    coordinator) SERVICE=aim-mesh-coordinator.service ;;
    worker) SERVICE=aim-mesh-agent.service ;;
    *) usage ;;
  esac
  for f in "${FILES[@]}"; do
    [[ -f "$DIR/$f" && -f "$DIR/$f.before" && -f "$DIR/$f.after" ]] || { echo "FAIL: incomplete rollback for $f" >&2; exit 1; }
    [[ "$(sha "$DIR/$f")" == "$(cat "$DIR/$f.before")" ]] || { echo "FAIL: backup changed for $f" >&2; exit 1; }
    [[ "$(sha "$DEST/$f")" == "$(cat "$DIR/$f.after")" ]] || { echo "FAIL: installed $f has changed since HF24; no rollback performed" >&2; exit 1; }
  done
  for f in "${FILES[@]}"; do install_atomic "$DIR/$f" "$DEST/$f"; done
  systemctl restart "$SERVICE" && systemctl is-active --quiet "$SERVICE"
  echo "PASS: restored previous $SERVICE modules from $DIR"
  exit 0
fi
[[ -f "/etc/systemd/system/$SERVICE" ]] || { echo "FAIL: missing $SERVICE" >&2; exit 1; }
# Exact known HF22 and HF23 modules are prerequisites; other source can vary only
# where the context-verified patches prove compatibility.
BRIDGE_SUM="$(sha "$DEST/audio_bridge_v21.py")"
GUARD_SUM="$(sha "$DEST/tool_call_guard_v23.py")"
if [[ "$BRIDGE_SUM" == "$NEW_AUDIO" && "$GUARD_SUM" == "$NEW_GUARD" ]]; then
  # No partial upgrades should be hidden by an idempotency check.
  if grep -Fq 'if is_audio_repository_model(source):' "$DEST/central_services_v05.py" && grep -Fq 'if is_audio_repository_model(model):' "$DEST/cluster_fabric_v06.py"; then
    echo "PASS: HF24 $ROLE already installed; no changes"
    exit 0
  fi
fi
[[ "$BRIDGE_SUM" == "$OLD_AUDIO" ]] || { echo "FAIL: HF22 audio bridge prerequisite missing or changed (sha256=$BRIDGE_SUM)" >&2; exit 1; }
[[ "$GUARD_SUM" == "$OLD_GUARD" ]] || { echo "FAIL: HF23 tool guard prerequisite missing or changed (sha256=$GUARD_SUM)" >&2; exit 1; }
[[ -f "$DEST/node_control_v05.py" ]] && grep -Fq 'tool_call_guard_v23' "$DEST/node_control_v05.py" || { echo 'FAIL: HF23 runtime integration missing' >&2; exit 1; }
TMP="$(mktemp -d)"; trap 'rm -rf -- "$TMP"' EXIT
for f in "${FILES[@]}"; do cp -p -- "$DEST/$f" "$TMP/$f"; done
for f in "${FILES[@]}"; do
  patch --batch --forward --fuzz=0 -p1 -d "$TMP" -i "$HERE/patches/$f.patch" >/dev/null || { echo "FAIL: $f does not match HF24 patch context; no changes made" >&2; exit 1; }
done
"$PY" - "$TMP" <<'PYCODE'
import pathlib,sys
base=pathlib.Path(sys.argv[1])
for name in ('audio_bridge_v21.py','tool_call_guard_v23.py','central_services_v05.py','cluster_fabric_v06.py'):
    path=base/name
    compile(path.read_bytes(),str(path),'exec')
assert 'if is_audio_repository_model(source):' in (base/'central_services_v05.py').read_text()
assert 'if is_audio_repository_model(model):' in (base/'cluster_fabric_v06.py').read_text()
PYCODE
[[ "$(sha "$TMP/audio_bridge_v21.py")" == "$NEW_AUDIO" && "$(sha "$TMP/tool_call_guard_v23.py")" == "$NEW_GUARD" ]] || { echo 'FAIL: unexpected HF24 core result' >&2; exit 1; }
if [[ "$1" == --check ]]; then
  echo "PASS: HF24 $ROLE context verification and syntax succeeded; no live changes"
  exit 0
fi
systemctl is-active --quiet "$SERVICE" || { echo "FAIL: $SERVICE not active" >&2; exit 1; }
mkdir -p -m 0700 -- "$BACKUPS"
DIR="$BACKUPS/$(date -u +%Y%m%dT%H%M%SZ)-$$"
mkdir -m 0700 -- "$DIR"
printf '%s\n' "$ROLE" > "$DIR/role"
printf '%s\n' "$DEST" > "$DIR/module-path"
for f in "${FILES[@]}"; do
  cp -p -- "$DEST/$f" "$DIR/$f"
  sha "$DIR/$f" > "$DIR/$f.before"
  sha "$TMP/$f" > "$DIR/$f.after"
done
restore_failed() {
  echo 'FAIL: HF24 service restart failed; restoring prior modules' >&2
  for f in "${FILES[@]}"; do install_atomic "$DIR/$f" "$DEST/$f"; done
  systemctl restart "$SERVICE" || true
}
for f in "${FILES[@]}"; do install_atomic "$TMP/$f" "$DEST/$f"; done
if ! systemctl restart "$SERVICE" || ! systemctl is-active --quiet "$SERVICE"; then
  restore_failed; exit 1
fi
echo "PASS: HF24 installed for $ROLE; $SERVICE active. Rollback: $DIR"
