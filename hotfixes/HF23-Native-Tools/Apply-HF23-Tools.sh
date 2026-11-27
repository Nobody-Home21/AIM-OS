#!/usr/bin/env bash
# HF23 guarded native-tool validation update: no enrollment, certificate, or model changes.
set -euo pipefail
umask 077
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
BACKUPS=/var/lib/aim-os/hf23-tool-backups
PYTHON=/opt/aim-mesh/.venv/bin/python

usage() { echo "Usage: sudo bash $0 --check|--apply --coordinator|--worker OR --rollback BACKUP_DIR" >&2; exit 2; }
[[ ${EUID:-99999} -eq 0 && $# -eq 2 ]] || usage
(cd "$HERE" && sha256sum -c --status CHECKSUMS.sha256) || { echo 'FAIL: package integrity check'; exit 1; }
[[ -x "$PYTHON" ]] || { echo 'FAIL: AIM Mesh virtualenv is missing'; exit 1; }
case "$1" in
  --check|--apply)
    case "$2" in
      --coordinator) ROLE=coordinator; SERVICE=aim-mesh-coordinator.service ;;
      --worker) ROLE=worker; SERVICE=aim-mesh-agent.service ;;
      *) usage ;;
    esac
    [[ -f "/etc/systemd/system/$SERVICE" ]] || { echo "FAIL: $SERVICE not installed" >&2; exit 1; }
    ;;
  --rollback) ROLE=''; SERVICE='' ;;
  *) usage ;;
esac
mapfile -t INSTALLED < <(find /opt/aim-mesh/.venv/lib -path '*/site-packages/aim_mesh/node_control_v05.py' -type f 2>/dev/null)
[[ ${#INSTALLED[@]} -eq 1 ]] || { echo 'FAIL: expected exactly one installed AIM Mesh package' >&2; exit 1; }
DEST="$(dirname "${INSTALLED[0]}")"
FILES=(node_control_v05.py streaming_v56.py tool_call_guard_v23.py)
OLD=('0df9e9161065863c1a608ef45ca27b7c7b9469bca1e66377ff040799f0bd2229' '41a36141fcee78bcb0b54385acfa15c19c039b2e0e165776c314759a401f224d' '')
NEW=('f7eb92725562ae94f4b5102c44ebb2c926c0f21fecf6ba9e7d753637fb78fea8' '903e5570fae70e219d23ade82a3beab2de415deeffcd666fed360ce89dbd1aab' '90e166101cbfe5fb242c9c309ee0ac72d4301950abe383800eb4cd727da358ec')
for i in "${!FILES[@]}"; do
  [[ "$(sha256sum "$HERE/${FILES[i]}" | cut -d' ' -f1)" == "${NEW[i]}" ]] || { echo "FAIL: unexpected ${FILES[i]} source content" >&2; exit 1; }
done
"$PYTHON" - "$HERE" <<'PYTHON_CHECK'
import pathlib,sys
for file in ('node_control_v05.py','streaming_v56.py','tool_call_guard_v23.py'):
 p=pathlib.Path(sys.argv[1])/file; compile(p.read_bytes(),str(p),'exec')
PYTHON_CHECK

replace_file() {
  local source="$1" target="$2" tmp
  tmp="$(mktemp "$(dirname "$target")/.hf23.XXXXXXXX")"
  install -m 0644 -- "$source" "$tmp"
  if [[ -f "$target" ]]; then chown --reference="$target" "$tmp"; fi
  mv -f -- "$tmp" "$target"
}

if [[ "$1" == --rollback ]]; then
  DIR="$2"
  [[ "$DIR" == "$BACKUPS/"* && ! -L "$DIR" && -d "$DIR" && -f "$DIR/role" && -f "$DIR/module-path" ]] || { echo 'FAIL: invalid rollback directory' >&2; exit 1; }
  [[ "$(cat "$DIR/module-path")" == "$DEST" ]] || { echo 'FAIL: target directory differs from backup' >&2; exit 1; }
  case "$(cat "$DIR/role")" in
    coordinator) SERVICE=aim-mesh-coordinator.service ;;
    worker) SERVICE=aim-mesh-agent.service ;;
    *) usage ;;
  esac
  for i in "${!FILES[@]}"; do
    [[ -f "$DEST/${FILES[i]}" ]] || { echo 'FAIL: installed HF23 component missing' >&2; exit 1; }
    [[ "$(sha256sum "$DEST/${FILES[i]}" | cut -d' ' -f1)" == "${NEW[i]}" ]] || { echo 'FAIL: installed component changed; refusing rollback' >&2; exit 1; }
    if [[ "$i" -lt 2 ]]; then
      [[ -f "$DIR/${FILES[i]}" && "$(sha256sum "$DIR/${FILES[i]}" | cut -d' ' -f1)" == "${OLD[i]}" ]] || { echo 'FAIL: backup hash mismatch' >&2; exit 1; }
    fi
  done
  for i in 0 1; do replace_file "$DIR/${FILES[i]}" "$DEST/${FILES[i]}"; done
  rm -f -- "$DEST/tool_call_guard_v23.py"
  systemctl restart "$SERVICE"
  systemctl is-active --quiet "$SERVICE"
  echo "PASS: HF23 rolled back, $SERVICE active"
  exit 0
fi

ALREADY=1
for i in "${!FILES[@]}"; do
  path="$DEST/${FILES[i]}"
  [[ -f "$path" ]] || { ALREADY=0; break; }
  if [[ "$(sha256sum "$path" | cut -d' ' -f1)" != "${NEW[i]}" ]]; then ALREADY=0; break; fi
done
if [[ "$ALREADY" == 1 ]]; then echo 'PASS: HF23 already installed; no changes'; exit 0; fi
for i in "${!FILES[@]}"; do
  path="$DEST/${FILES[i]}"
  if [[ "$i" -lt 2 ]]; then
    [[ -f "$path" ]] || { echo "FAIL: missing original ${FILES[i]}" >&2; exit 1; }
    CURRENT="$(sha256sum "$path" | cut -d' ' -f1)"
    [[ "$CURRENT" == "${OLD[i]}" ]] || { echo "FAIL: installed ${FILES[i]} not recognized (sha256=$CURRENT); no changes made" >&2; exit 1; }
  else
    [[ ! -e "$path" && ! -L "$path" ]] || { echo 'FAIL: guard module already exists with unrecognized content' >&2; exit 1; }
  fi
done
if [[ "$1" == --check ]]; then
  echo "PASS: HF23 $ROLE installation compatible; syntax verified; no live changes"
  exit 0
fi
systemctl is-active --quiet "$SERVICE" || { echo "FAIL: $SERVICE is not running" >&2; exit 1; }
mkdir -p -m 0700 -- "$BACKUPS"
DIR="$BACKUPS/$(date -u +%Y%m%dT%H%M%SZ)-$$"
mkdir -m 0700 -- "$DIR"
printf '%s\n' "$ROLE" > "$DIR/role"
printf '%s\n' "$DEST" > "$DIR/module-path"
for i in 0 1; do cp -p -- "$DEST/${FILES[i]}" "$DIR/${FILES[i]}"; done
rollback_failed() {
  echo 'FAIL: HF23 apply failed; restoring source files' >&2
  for i in 0 1; do replace_file "$DIR/${FILES[i]}" "$DEST/${FILES[i]}"; done
  rm -f -- "$DEST/tool_call_guard_v23.py"
  systemctl restart "$SERVICE" || true
}
for i in "${!FILES[@]}"; do replace_file "$HERE/${FILES[i]}" "$DEST/${FILES[i]}"; done
if ! systemctl restart "$SERVICE" || ! systemctl is-active --quiet "$SERVICE"; then rollback_failed; exit 1; fi
echo "PASS: HF23 installed on $ROLE; $SERVICE active; rollback backup: $DIR"
