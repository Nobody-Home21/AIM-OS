#!/usr/bin/env bash
# Coordinator-only, context-checked hotfix. No enrollment/state modifications.
set -euo pipefail
umask 077
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PYTHON=/opt/aim-mesh/.venv/bin/python
TARGET=/opt/aim-mesh/.venv/lib/python3.13/site-packages/aim_mesh
BACKUPS=/var/lib/aim-os/hf20-admission-backups
SERVICE=aim-mesh-coordinator.service
usage() { echo "Usage: sudo bash $0 --check | --apply | --rollback /absolute/backup/directory"; exit 2; }
(( $# >= 1 )) || usage
case "$1" in --check|--apply) (( $# == 1 )) || usage;; --rollback) (( $# == 2 )) || usage;; *) usage;; esac
[[ ${EUID:-9999} -eq 0 ]] || { echo 'Run as root' >&2; exit 1; }
[[ -f "$TARGET/adaptive_fabric_v56.py" && -f "$TARGET/cluster_fabric_v06.py" && -x "$PYTHON" ]] || { echo 'AIM Mesh coordinator files not found' >&2; exit 1; }
[[ "$(/usr/local/sbin/aim-os-role status 2>/dev/null || aim-os-role status 2>/dev/null || :)" == *orchestrator* ]] || { echo 'Refusing non-orchestrator node' >&2; exit 1; }
if [[ "$1" == --rollback ]]; then
  DIR="$2"
  [[ "$DIR" == "$BACKUPS"/* && -f "$DIR/adaptive_fabric_v56.py" && -f "$DIR/cluster_fabric_v06.py" ]] || { echo 'Invalid backup directory' >&2; exit 1; }
  "$PYTHON" -m py_compile "$DIR/adaptive_fabric_v56.py" "$DIR/cluster_fabric_v06.py"
  for file in adaptive_fabric_v56.py cluster_fabric_v06.py; do
    cp -p -- "$DIR/$file" "$TARGET/.$file.hf20-rollback"
    mv -f -- "$TARGET/.$file.hf20-rollback" "$TARGET/$file"
  done
  systemctl restart "$SERVICE"
  systemctl is-active --quiet "$SERVICE" || { echo 'Service failed to restart after rollback' >&2; exit 1; }
  echo "Rollback applied from: $DIR"
  exit 0
fi
STAGE="$(mktemp -d /tmp/aim-hf20.XXXXXXXX)"
trap 'rm -rf -- "$STAGE"' EXIT
cp -p -- "$TARGET/adaptive_fabric_v56.py" "$TARGET/cluster_fabric_v06.py" "$STAGE/"
for patch_name in adaptive cluster; do
  if ! patch --batch --fuzz=0 --dry-run -p0 -d "$STAGE" < "$HERE/$patch_name.patch"; then
    echo 'Source mismatch: no changes made. The installed build needs a source-specific integration.' >&2
    exit 1
  fi
  patch --batch --fuzz=0 -p0 -d "$STAGE" < "$HERE/$patch_name.patch"
done
"$PYTHON" -m py_compile "$STAGE/adaptive_fabric_v56.py" "$STAGE/cluster_fabric_v06.py"
if [[ "$1" == --check ]]; then
  echo 'PASS: installed coordinator code is compatible with the hotfix; syntax verified; no live changes made.'
  exit 0
fi
# Explicit --apply is an operator-authorized service restart. Drain/finish
# active inference first; in-memory admission requests cannot survive restart.
mkdir -p -m 700 "$BACKUPS"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)-$$"
SAVE="$BACKUPS/$STAMP"; mkdir -m 700 "$SAVE"
cp -p -- "$TARGET/adaptive_fabric_v56.py" "$TARGET/cluster_fabric_v06.py" "$SAVE/"
sha256sum "$SAVE/"*.py > "$SAVE/SHA256SUMS"
for file in adaptive_fabric_v56.py cluster_fabric_v06.py; do
  cp -p -- "$STAGE/$file" "$TARGET/.$file.hf20-new"
  mv -f -- "$TARGET/.$file.hf20-new" "$TARGET/$file"
done
if ! systemctl restart "$SERVICE" || ! systemctl is-active --quiet "$SERVICE"; then
  echo 'Service failed to restart; restoring previous modules' >&2
  for file in adaptive_fabric_v56.py cluster_fabric_v06.py; do
    cp -p -- "$SAVE/$file" "$TARGET/.$file.hf20-restore"
    mv -f -- "$TARGET/.$file.hf20-restore" "$TARGET/$file"
  done
  systemctl restart "$SERVICE" || true
  exit 1
fi
echo "PASS: hotfix installed; coordinator restarted. Rollback backup: $SAVE"
echo "Admin diagnostics: GET /aim/v06/cluster/admission (authenticated)"
