#!/usr/bin/env bash
# AIM OS HF28: additive, identity-scoped capability service; no AIM Mesh restart.
set -euo pipefail
umask 077
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
FILES="$HERE/files"
DEST=/usr/local/lib/aim-os
UNIT=/etc/systemd/system/aim-os-capabilities-mcp.service
STATE=/var/lib/aim-os/hf28-capability-backups
DATA=/var/lib/aim-os/capabilities
CONFIG=/etc/aim-os/capabilities
VENV=/opt/aim-os/extensions/cap-venv
HF27_WEB=5934c40882d527fb5f4c7dd48b24675e118484a71645e90f1dd04857345d643b
modules=(capability_core_v28.py capability_mcp_v28.py capability_admin_v28.py)
usage(){ echo 'Usage: sudo bash Apply-HF28-Capabilities.sh --check|--apply|--provision|--enable|--disable|--rollback BACKUP --coordinator' >&2;exit 2; }
[[ $(id -u) == 0 ]] || { echo 'Root required' >&2;exit 2; }
[[ $# -ge 2 ]] || usage
ACTION=$1;shift
BACKUP=''
if [[ $ACTION == --rollback ]];then [[ $# -ge 2 ]] || usage;BACKUP=$1;shift;fi
[[ $# == 1 && $1 == --coordinator ]] || usage
hash(){ sha256sum -- "$1" | awk '{print $1}'; }
copy_atomic(){
  local src=$1 dst=$2 mode=${3:-0644} tmp
  mkdir -p -- "$(dirname -- "$dst")"
  tmp=$(mktemp "$(dirname -- "$dst")/.hf28.XXXXXXXX")
  cp -- "$src" "$tmp";chmod "$mode" "$tmp";mv -f -- "$tmp" "$dst"
}
check(){
  [[ -f "$DEST/web_mcp_v27.py" && ! -L "$DEST/web_mcp_v27.py" ]] || {
    echo 'FAIL: HF27 web MCP baseline absent; install HF27 first' >&2;exit 1; }
  [[ $(hash "$DEST/web_mcp_v27.py") == "$HF27_WEB" ]] || {
    echo 'FAIL: HF27 baseline unexpected; refusing modification' >&2;exit 1; }
  (cd "$HERE" && sha256sum -c MANIFEST.sha256)
  for file in "${modules[@]}";do
    python3 -m py_compile "$FILES/$file"
    if [[ -e "$DEST/$file" ]];then
      [[ -f "$DEST/$file" && ! -L "$DEST/$file" && $(hash "$DEST/$file") == "$(hash "$FILES/$file")" ]] || {
        echo "FAIL: Existing $file is modified or unknown" >&2;exit 1; }
    fi
  done
  if [[ -e "$UNIT" ]];then
    [[ -f "$UNIT" && ! -L "$UNIT" && $(hash "$UNIT") == "$(hash "$HERE/aim-os-capabilities-mcp.service")" ]] || {
      echo 'FAIL: Existing capabilities unit has unexpected content' >&2;exit 1; }
  fi
  bash -n "$HERE/Apply-HF28-Capabilities.sh"
  echo 'PASS: HF27 recognized; HF28 source integrity, compatibility, and syntax verified; no live changes'
}
restore(){
  local dir=$1 file
  [[ -d "$dir" && ! -L "$dir" && -f "$dir/role" && $(cat "$dir/role") == coordinator ]] || {
    echo 'Invalid role-bound rollback backup' >&2;return 1; }
  systemctl disable --now aim-os-capabilities-mcp.service >/dev/null 2>&1 || true
  for file in "${modules[@]}";do
    if [[ -f "$dir/$file" ]];then copy_atomic "$dir/$file" "$DEST/$file";
    elif [[ -f "$dir/absence-$file" ]];then rm -f -- "$DEST/$file";
    else echo "Incomplete backup $file" >&2;return 1;fi
  done
  if [[ -f "$dir/unit" ]];then copy_atomic "$dir/unit" "$UNIT";
  elif [[ -f "$dir/absence-unit" ]];then rm -f -- "$UNIT";
  else echo 'Incomplete unit backup' >&2;return 1;fi
  systemctl daemon-reload
  echo "PASS: files restored from $dir (capability data retained)"
}
case "$ACTION" in
 --check) check;;
 --apply)
   check;install -d -m 0700 "$STATE"
   save="$STATE/$(date -u +%Y%m%dT%H%M%SZ)-$$";mkdir -m 0700 -- "$save"
   printf 'coordinator\n' > "$save/role"
   for file in "${modules[@]}";do
     if [[ -f "$DEST/$file" ]];then cp -p -- "$DEST/$file" "$save/$file";
     else touch "$save/absence-$file";fi
   done
   if [[ -f "$UNIT" ]];then cp -p -- "$UNIT" "$save/unit";
   else touch "$save/absence-unit";fi
   undo(){ echo 'ERROR: HF28 apply failed; restoring files' >&2;restore "$save" || true; }
   trap undo ERR
   for file in "${modules[@]}";do copy_atomic "$FILES/$file" "$DEST/$file";done
   copy_atomic "$HERE/aim-os-capabilities-mcp.service" "$UNIT"
   systemctl daemon-reload
   trap - ERR
   echo "PASS: HF28 staged but disabled. Rollback directory: $save"
   ;;
 --provision)
   [[ -f "$DEST/capability_admin_v28.py" && -f "$UNIT" ]] || { echo 'Apply HF28 first' >&2;exit 1; }
   if ! id aimcap >/dev/null 2>&1;then
     useradd --system --user-group --home-dir "$DATA" --shell /usr/sbin/nologin aimcap
   fi
   install -d -m 0750 -o root -g aimcap "$CONFIG"
   install -d -m 0750 -o aimcap -g aimcap "$DATA"
   install -d -m 0700 -o aimcap -g aimcap "$DATA/state" "$DATA/inbox"
   if [[ ! -x "$VENV/bin/python" ]];then python3 -m venv "$VENV";fi
   "$VENV/bin/pip" install --disable-pip-version-check \
      'mcp==1.26.0' 'httpx==0.28.1' 'uvicorn==0.54.0' \
      'cryptography==46.0.4' 'pypdf==5.9.0' 'python-docx==1.2.0' 'Pillow==12.3.0'
   if [[ ! -e "$CONFIG/config.json" ]];then
     "$VENV/bin/python" "$DEST/capability_admin_v28.py" bootstrap
   fi
   chgrp aimcap "$CONFIG"/*.json "$CONFIG"/*.key
   chmod 0640 "$CONFIG"/*.json "$CONFIG"/*.key
   echo 'PASS: HF28 runtime provisioned; disabled. Configure config.json and issue per-user tokens before enable.'
   ;;
 --enable)
   [[ -x "$VENV/bin/python" && -f "$CONFIG/principals.json" && -f "$CONFIG/config.json" ]] || {
     echo 'Run --provision first' >&2;exit 1; }
   "$VENV/bin/python" - <<'PY'
import json
from pathlib import Path
p=Path('/etc/aim-os/capabilities')
a=json.loads((p/'config.json').read_text());b=json.loads((p/'principals.json').read_text())
if a.get('enabled') is not True:raise SystemExit('FAIL: Set enabled=true in root-managed config.json')
if not any(x.get('enabled',True) for x in b.values()):raise SystemExit('FAIL: issue at least one subject token')
print('PASS: service explicitly enabled with at least one principal')
PY
   systemctl enable --now aim-os-capabilities-mcp.service
   systemctl is-active --quiet aim-os-capabilities-mcp.service
   echo 'PASS: identity-scoped MCP listening on 127.0.0.1:18092/mcp (not public LAN)'
   ;;
 --disable)
   systemctl disable --now aim-os-capabilities-mcp.service >/dev/null 2>&1 || true
   echo 'PASS: scoped capabilities disabled. Identity registry and vault retained.'
   ;;
 --rollback)
   restore "$BACKUP";;
 *)usage;;
esac
