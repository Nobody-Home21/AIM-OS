#!/usr/bin/env bash
# AIM OS HF27: guarded coordinator upgrade and optional unprivileged web tools.
set -euo pipefail
umask 077
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SRC="$HERE/files"
DEST=/usr/local/lib/aim-os
STATE=/var/lib/aim-os/hf27-web-backups
WEBHOME=/var/lib/aim-os/web-tools
VENV=/opt/aim-os/extensions/web-venv
WEBENV=/etc/aim-os/web-mcp.env
DROPIN=/etc/systemd/system/aim-os-mcp-gateway.service.d/55-aim-web-tools.conf
UNIT=/etc/systemd/system/aim-os-web-mcp.service
GATE=mcp_gateway_v56.py
AGENT=agent_runner_v57.py
WEB=web_tools_v27.py
WEBMCP=web_mcp_v27.py
BASE_GATE=9fbb052bd6de0f59544f68d3a16499251ea9fc23f8f931a88972a1e45bbf120e
BASE_AGENT=26b23847711fad5b3109c59bf5dc433398f9307878f8b62811285229c55d4f04
usage() { echo 'Usage: sudo bash Apply-HF27-Web.sh --check|--apply|--provision|--enable|--disable|--rollback BACKUP --coordinator' >&2; exit 2; }
[[ ${EUID} == 0 ]] || { echo 'Root required' >&2; exit 2; }
[[ $# -ge 2 ]] || usage
ACTION=$1;shift
BACKUP=''
if [[ $ACTION == --rollback ]]; then [[ $# -ge 2 ]] || usage;BACKUP=$1;shift;fi
[[ $# -eq 1 && $1 == --coordinator ]] || usage
hash() { sha256sum -- "$1" | awk '{print $1}'; }
modules=("$GATE" "$AGENT" "$WEB" "$WEBMCP")
for module in "${modules[@]}"; do
  [[ -f "$SRC/$module" && ! -L "$SRC/$module" ]] || { echo "Source missing $module" >&2; exit 1; }
done
[[ -f "$HERE/aim-os-web-mcp.service" ]] || { echo 'Missing systemd unit in package' >&2; exit 1; }
known() {
 local name=$1 baseline=$2 actual candidate
 [[ -f "$DEST/$name" && ! -L "$DEST/$name" ]] || { echo "FAIL: missing $name; install AIM MCP Gateway first" >&2; exit 1; }
 actual=$(hash "$DEST/$name");candidate=$(hash "$SRC/$name")
 if [[ $actual != "$baseline" && $actual != "$candidate" ]]; then
  echo "FAIL: $name is not a recognized HF26-R2 or HF27 version ($actual)" >&2;exit 1
 fi
 echo "PASS: $name recognized ($([[ $actual == "$candidate" ]] && echo HF27 || echo HF26-R2))"
}
check() {
 known "$GATE" "$BASE_GATE"
 known "$AGENT" "$BASE_AGENT"
 for name in "$WEB" "$WEBMCP"; do
  if [[ -e "$DEST/$name" ]]; then
    [[ -f "$DEST/$name" && ! -L "$DEST/$name" && $(hash "$DEST/$name") == "$(hash "$SRC/$name")" ]] || {
      echo "FAIL: $name modified or unknown" >&2;exit 1;
    }
  fi
 done
 for name in "${modules[@]}"; do python3 -m py_compile "$SRC/$name";done
 bash -n "$HERE/Apply-HF27-Web.sh"
 echo 'PASS: source versions and syntax checked; no running services altered'
}
atomic_copy() {
 local source=$1 dest=$2 mode=${3:-0644} t
 mkdir -p "$(dirname "$dest")"
 t=$(mktemp "$(dirname "$dest")/.hf27.XXXXXXXX")
 cp -- "$source" "$t";chmod "$mode" "$t";mv -f -- "$t" "$dest"
}
service_present() { systemctl list-unit-files --no-legend aim-os-mcp-gateway.service 2>/dev/null | grep -q 'aim-os-mcp-gateway.service'; }
restart_gateway() {
 if systemctl is-active --quiet aim-os-mcp-gateway.service; then
  systemctl restart aim-os-mcp-gateway.service
  systemctl is-active --quiet aim-os-mcp-gateway.service
 fi
}
restore() {
 local dir=$1
 [[ -d "$dir" && ! -L "$dir" && -f "$dir/role" && $(cat "$dir/role") == coordinator ]] || { echo 'Invalid role-bound backup' >&2;return 1; }
 systemctl disable --now aim-os-web-mcp.service >/dev/null 2>&1 || true
 for file in "$GATE" "$AGENT";do [[ -f "$dir/$file" ]] || return 1;atomic_copy "$dir/$file" "$DEST/$file";done
 for file in "$WEB" "$WEBMCP"; do
  if [[ -f "$dir/$file" ]];then atomic_copy "$dir/$file" "$DEST/$file";
  elif [[ -f "$dir/absence-$file" ]];then rm -f -- "$DEST/$file";
  else echo "Backup missing $file state" >&2;return 1;fi
 done
 if [[ -f "$dir/dropin" ]];then atomic_copy "$dir/dropin" "$DROPIN";
 elif [[ -f "$dir/absence-dropin" ]];then rm -f -- "$DROPIN";
 else echo 'Backup missing dropin state' >&2;return 1;fi
 systemctl daemon-reload;restart_gateway
 echo "PASS: restored previous coordinator files from $dir"
}
set_env() {
 local key=$1 value=$2 t
 [[ -f "$WEBENV" && ! -L "$WEBENV" ]] || { echo 'Provision web runtime first' >&2;exit 1; }
 t=$(mktemp "$(dirname "$WEBENV")/.hf27.env.XXXXXXXX")
 grep -v "^${key}=" "$WEBENV" > "$t" || true
 printf '%s=%s\n' "$key" "$value" >> "$t"
 chown root:aimweb "$t";chmod 0640 "$t";mv -f "$t" "$WEBENV"
}
case "$ACTION" in
 --check)check;;
 --apply)
  check; mkdir -p "$STATE";chmod 0700 "$STATE"
  now=$(date -u +%Y%m%dT%H%M%SZ)-$$;save="$STATE/$now";mkdir -m 0700 "$save"
  printf 'coordinator\n' > "$save/role"
  for file in "${modules[@]}";do
   if [[ -f "$DEST/$file" ]];then cp -p -- "$DEST/$file" "$save/$file";
   else touch "$save/absence-$file";fi
  done
  if [[ -f "$DROPIN" ]];then cp -p -- "$DROPIN" "$save/dropin";
  else touch "$save/absence-dropin";fi
  undo(){ echo 'ERROR: applying HF27 failed, restoring existing modules' >&2;restore "$save" || true; }
  trap undo ERR
  for file in "${modules[@]}";do atomic_copy "$SRC/$file" "$DEST/$file";done
  mkdir -p "$(dirname "$DROPIN")"
  printf '[Service]\nEnvironmentFile=-/etc/aim-os/web-mcp.env\n' > "$DROPIN"
  chmod 0644 "$DROPIN"
  systemctl daemon-reload;restart_gateway
  trap - ERR
  echo "PASS: HF27 installed, web capabilities remain OFF. Rollback: $save"
  ;;
 --provision)
  [[ -f "$DEST/$WEBMCP" ]] || { echo 'Apply HF27 first' >&2;exit 1; }
  command -v runuser >/dev/null || { echo 'runuser required' >&2;exit 1; }
  if ! id aimweb >/dev/null 2>&1;then
   useradd --system --user-group --home-dir "$WEBHOME" --shell /usr/sbin/nologin aimweb
  fi
  mkdir -p "$WEBHOME/.cache/ms-playwright";chown -R aimweb:aimweb "$WEBHOME";chmod 0700 "$WEBHOME"
  mkdir -p "$(dirname "$VENV")"
  if [[ ! -x "$VENV/bin/python" ]];then python3 -m venv "$VENV";fi
  "$VENV/bin/pip" install --disable-pip-version-check 'playwright==1.57.0' 'httpx==0.28.1' 'mcp==1.26.0' 'uvicorn==0.54.0'
  chmod -R a+rX "$VENV"
  runuser -u aimweb -- env HOME="$WEBHOME" PLAYWRIGHT_BROWSERS_PATH="$WEBHOME/.cache/ms-playwright" "$VENV/bin/python" -m playwright install chromium
  runuser -u aimweb -- env HOME="$WEBHOME" PLAYWRIGHT_BROWSERS_PATH="$WEBHOME/.cache/ms-playwright" "$VENV/bin/python" -c 'from playwright.sync_api import sync_playwright; p=sync_playwright().start(); b=p.chromium.launch(); b.close(); p.stop()'
  if [[ ! -f "$WEBENV" ]];then
   mkdir -p /etc/aim-os
   token=$("$VENV/bin/python" -c 'import secrets;print(secrets.token_urlsafe(48))')
   printf 'AIM_WEB_TOOLS_ENABLED=0\nAIM_BROWSER_INTERACTIVE_ENABLED=0\nAIM_WEB_SEARCH_PROVIDER=brave\nAIM_WEB_MCP_TOKEN=%s\n' "$token" > "$WEBENV"
  fi
  chown root:aimweb "$WEBENV";chmod 0640 "$WEBENV"
  atomic_copy "$HERE/aim-os-web-mcp.service" "$UNIT"
  systemctl daemon-reload
  echo "PASS: Playwright + search runtime provisioned. Configure provider key in $WEBENV then --enable."
  ;;
 --enable)
  [[ -x "$VENV/bin/python" && -f "$WEBENV" && -f "$UNIT" ]] || { echo 'Provision runtime first' >&2;exit 1; }
  [[ -f "$DEST/$WEBMCP" ]] || { echo 'Apply HF27 first' >&2;exit 1; }
  if grep -q '^AIM_WEB_SEARCH_PROVIDER=searxng' "$WEBENV";then
   grep -Eq '^AIM_SEARXNG_URL=https://[^ ]+' "$WEBENV" || { echo 'Set a public HTTPS AIM_SEARXNG_URL' >&2;exit 1; }
  else
   grep -Eq '^AIM_BRAVE_SEARCH_API_KEY=.+$' "$WEBENV" || { echo 'Set AIM_BRAVE_SEARCH_API_KEY in restricted web-mcp.env' >&2;exit 1; }
  fi
  set_env AIM_WEB_TOOLS_ENABLED 1
  systemctl daemon-reload
  if ! systemctl enable --now aim-os-web-mcp.service;then
   set_env AIM_WEB_TOOLS_ENABLED 0
   echo 'ERROR: web-only MCP service failed; capability remains disabled' >&2;exit 1
  fi
  restart_gateway
  echo 'PASS: web-only MCP listening on 127.0.0.1:18091/mcp with separate token; AIM gateway tools enabled'
  ;;
 --disable)
  systemctl disable --now aim-os-web-mcp.service >/dev/null 2>&1 || true
  if [[ -f "$WEBENV" ]];then set_env AIM_WEB_TOOLS_ENABLED 0;fi
  restart_gateway
  echo 'PASS: external web capability disabled; Open WebUI unaffected'
  ;;
 --rollback)
  canonical=$(realpath -m -- "$BACKUP")
  case "$canonical" in "$STATE"/*) ;; *) echo 'Backup outside HF27 backup root' >&2;exit 1;;esac
  restore "$canonical"
  ;;
 *)usage;;
esac
