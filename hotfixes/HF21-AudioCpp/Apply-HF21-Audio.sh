#!/usr/bin/env bash
# Guarded HF21 audio.cpp bridge installation. Applies to HF20 coordinator / AIM OS worker.
set -euo pipefail
umask 077
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [[ -f "$HERE/CHECKSUMS.sha256" ]]; then
  (cd "$HERE" && sha256sum -c --status CHECKSUMS.sha256) || { echo "HF21 package integrity check failed" >&2; exit 1; }
fi
TARGET=/opt/aim-mesh/.venv/lib/python3.13/site-packages/aim_mesh
PYTHON=/opt/aim-mesh/.venv/bin/python
BACKUPS=/var/lib/aim-os/hf21-audio-backups
UNIT=/etc/systemd/system/aim-os-audio-cpp.service
usage() { echo "Usage: sudo bash $0 --check|--apply [--coordinator|--worker] | --rollback /absolute/backup/path" >&2; exit 2; }
[[ $# -ge 1 && ${EUID:-9999} -eq 0 ]] || usage
ACTION=$1
if [[ "$ACTION" == --rollback ]]; then
  [[ $# -eq 2 && "$2" == "$BACKUPS"/* && -f "$2/role" ]] || usage
  DIR=$2
  ROLE="$(cat -- "$DIR/role")"
  case "$ROLE" in coordinator) MODULES=(cluster_fabric_v06.py central_services_v05.py); SERVICE=aim-mesh-coordinator.service;; worker) MODULES=(node_control_v05.py); SERVICE=aim-mesh-agent.service;; *) usage;; esac
  for file in "${MODULES[@]}"; do
    [[ -f "$DIR/$file" ]] || { echo "Incomplete backup: $file" >&2; exit 1; }
    "$PYTHON" -m py_compile "$DIR/$file"
  done
  for file in "${MODULES[@]}"; do
    cp -p -- "$DIR/$file" "$TARGET/.$file.hf21-restore"
    mv -f -- "$TARGET/.$file.hf21-restore" "$TARGET/$file"
  done
  if [[ -f "$DIR/audio_bridge_v21.py" ]]; then
    cp -p -- "$DIR/audio_bridge_v21.py" "$TARGET/.audio_bridge_v21.py.hf21-restore"
    mv -f -- "$TARGET/.audio_bridge_v21.py.hf21-restore" "$TARGET/audio_bridge_v21.py"
  else
    rm -f -- "$TARGET/audio_bridge_v21.py"
  fi
  if [[ "$ROLE" == worker ]]; then
    if [[ -f "$DIR/aim-os-audio-cpp.service" ]]; then
      cp -p -- "$DIR/aim-os-audio-cpp.service" "$UNIT"
    else
      systemctl disable --now aim-os-audio-cpp.service 2>/dev/null || true
      rm -f -- "$UNIT"
    fi
    systemctl daemon-reload
  fi
  systemctl restart "$SERVICE"
  systemctl is-active --quiet "$SERVICE" || { echo "Rollback restored files but service did not start" >&2; exit 1; }
  echo "PASS: rollback completed for $ROLE from $DIR"
  exit 0
fi
[[ "$ACTION" == --check || "$ACTION" == --apply ]] || usage
[[ $# -le 2 ]] || usage
if [[ $# -eq 2 ]]; then
  case "$2" in --coordinator) ROLE=coordinator;; --worker) ROLE=worker;; *) usage;; esac
else
  STATUS="$(/usr/local/sbin/aim-os-role status 2>/dev/null || aim-os-role status 2>/dev/null || :)"
  case "$STATUS" in *orchestrator*) ROLE=coordinator;; *collaborator*) ROLE=worker;; *) echo 'Cannot determine AIM OS role; pass --coordinator or --worker' >&2; exit 1;; esac
fi
[[ -x "$PYTHON" && -d "$TARGET" ]] || { echo 'AIM Mesh Python environment is missing' >&2; exit 1; }
if [[ "$ROLE" == coordinator ]]; then
  SERVICE=aim-mesh-coordinator.service
  MODULES=(cluster_fabric_v06.py central_services_v05.py)
else
  SERVICE=aim-mesh-agent.service
  MODULES=(node_control_v05.py)
fi
[[ -f "$HERE/audio_bridge_v21.py" ]] || { echo 'Bridge module missing from package' >&2; exit 1; }
for f in "${MODULES[@]}"; do [[ -f "$TARGET/$f" ]] || { echo "Missing required module: $f" >&2; exit 1; }; done
if grep -q 'install_coordinator_audio(app)' "$TARGET/cluster_fabric_v06.py" 2>/dev/null && [[ "$ROLE" == coordinator ]] || \
   { [[ "$ROLE" == worker ]] && grep -q 'install_worker_audio(app)' "$TARGET/node_control_v05.py"; }; then
  echo 'HF21 already present; not overwriting existing installed code'
  exit 0
fi
STAGE="$(mktemp -d /tmp/aim-hf21.XXXXXXXX)"
trap 'rm -rf -- "$STAGE"' EXIT
for f in "${MODULES[@]}"; do
  cp -p -- "$TARGET/$f" "$STAGE/$f"
  patch --batch --fuzz=0 --dry-run -p0 -d "$STAGE" < "$HERE/patches/${f%.py}.patch" || {
    echo "Source mismatch in $f: no changes made. Obtain a build-specific patch." >&2; exit 1;
  }
  patch --batch --fuzz=0 -p0 -d "$STAGE" < "$HERE/patches/${f%.py}.patch"
done
cp -- "$HERE/audio_bridge_v21.py" "$STAGE/audio_bridge_v21.py"
"$PYTHON" -m py_compile "$STAGE/"*.py
if [[ "$ACTION" == --check ]]; then
  echo "PASS: HF21 source patches apply to installed $ROLE modules; syntax valid; no live changes made."
  if [[ "$ROLE" == worker && ! -x /usr/local/bin/audiocpp_server ]]; then
    echo 'NOTICE: audio.cpp server binary is not yet installed. Text-chat guard works; audio inference will require installing the server separately.'
  fi
  exit 0
fi
systemctl is-active --quiet "$SERVICE" || { echo "Refusing apply while $SERVICE is not active" >&2; exit 1; }
mkdir -p -m 700 -- "$BACKUPS"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)-$$"
SAVE="$BACKUPS/$STAMP"
mkdir -m 700 -- "$SAVE"
printf '%s\n' "$ROLE" > "$SAVE/role"
for f in "${MODULES[@]}"; do cp -p -- "$TARGET/$f" "$SAVE/$f"; done
[[ ! -f "$TARGET/audio_bridge_v21.py" ]] || cp -p -- "$TARGET/audio_bridge_v21.py" "$SAVE/audio_bridge_v21.py"
if [[ "$ROLE" == worker && -f "$UNIT" ]]; then cp -p -- "$UNIT" "$SAVE/aim-os-audio-cpp.service"; fi
(cd "$SAVE" && sha256sum -- *.py > SHA256SUMS)
restore_on_failure() {
  echo 'Installation failed; restoring backed-up modules' >&2
  for file in "${MODULES[@]}"; do cp -p -- "$SAVE/$file" "$TARGET/$file"; done
  if [[ -f "$SAVE/audio_bridge_v21.py" ]]; then cp -p -- "$SAVE/audio_bridge_v21.py" "$TARGET/audio_bridge_v21.py"; else rm -f -- "$TARGET/audio_bridge_v21.py"; fi
  if [[ "$ROLE" == worker ]]; then
    if [[ -f "$SAVE/aim-os-audio-cpp.service" ]]; then cp -p -- "$SAVE/aim-os-audio-cpp.service" "$UNIT"; else rm -f -- "$UNIT"; fi
    systemctl daemon-reload || true
  fi
  systemctl restart "$SERVICE" || true
}
for f in "${MODULES[@]}" audio_bridge_v21.py; do
  cp -- "$STAGE/$f" "$TARGET/.$f.hf21-stage"
  chmod 0644 "$TARGET/.$f.hf21-stage"
  mv -f -- "$TARGET/.$f.hf21-stage" "$TARGET/$f"
done
if [[ "$ROLE" == worker ]]; then
  if [[ -e "$UNIT" ]]; then
    echo 'Existing audio.cpp unit detected; preserving existing unit' >&2
  else
    install -m 0644 "$HERE/aim-os-audio-cpp.service" "$UNIT"
    systemctl daemon-reload
  fi
fi
if ! systemctl restart "$SERVICE" || ! systemctl is-active --quiet "$SERVICE"; then
  restore_on_failure
  exit 1
fi
echo "PASS: HF21 $ROLE bridge installed and $SERVICE restarted. Rollback: $SAVE"
if [[ "$ROLE" == worker ]]; then
  echo 'Audio.cpp inference is opt-in: install the audiocpp_server binary, register a model, then start aim-os-audio-cpp.service.'
fi
