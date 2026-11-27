#!/usr/bin/env bash
# Targeted repair: role directory traversal and malformed pre-login URL.
set -Eeuo pipefail
[[ ${EUID:-$(id -u)} == 0 ]] || { echo 'Run as root or with sudo.' >&2;exit 2; }
mode="${1:---repair}"
[[ "$mode" == --repair || "$mode" == --diagnose ]] || { echo 'Usage: bash Repair-AIMOS-HF12-Web.sh [--repair|--diagnose]';exit 2; }
umask 077
report="/var/log/aim-os-hf12-web-$(date -u +%Y%m%dT%H%M%SZ)-$$.log"
collect(){
  {
    date -Is
    for path in /etc/aim-os /etc/aim-os/node.json /etc/aim-mesh /opt/aim-mesh /opt/aim-mesh/.venv; do stat -c '%a %U:%G %n' "$path" 2>/dev/null || true;done
    printf 'Bootstrap: ';cat /var/lib/aim-os/iso-bootstrap-v45.state 2>/dev/null || true
    systemctl show aim-mesh-coordinator.service -p ActiveState -p SubState -p Result -p ExecMainStatus -p ConditionResult -p User -p Group --no-pager 2>/dev/null || true
    ss -ltnp 2>/dev/null || true
    curl --noproxy '*' -sS --connect-timeout 1 --max-time 3 -o /dev/null -w 'Local control HTTP: %{http_code}\n' http://127.0.0.1:7800/control || true
    journalctl -u aim-mesh-coordinator.service -u aim-os-firstboot.service -n 100 --no-pager 2>/dev/null || true
  } >>"$report" 2>&1
}
collect
if [[ "$mode" == --diagnose ]]; then echo "Diagnostics: $report (root-only; review before sharing).";exit 0;fi
exec 9>/run/aim-os-firstboot.lock
if ! flock -n 9; then echo "First-boot installation is active. Wait for it to finish, then rerun. Diagnostics: $report";exit 3;fi
# Only public role configuration ancestry is changed. No credential contents,
# models, data, firewall rules, package transactions, or role selection are changed.
install -d -m 0755 /etc/aim-os
python3 - <<'PY'
from pathlib import Path
import re
p=Path('/etc/issue.d/90-aim-os-admin-bootstrap.issue')
if p.is_file():
    s=p.read_text();s=re.sub(r'http:(?!//)', 'http://', s)
    p.write_text(s);p.chmod(0o644)
PY
role="$(python3 - <<'PY'
import json
from pathlib import Path
p=Path('/etc/aim-os/node.json')
if p.is_file():print(json.loads(p.read_text())['role'])
else:
 p=Path('/etc/aim-os/requested-role');print(p.read_text().strip() if p.is_file() else 'unconfigured')
PY
)"
case "$role" in
  collaborator|worker) echo 'Collaborator is CLI only; no web service was started.';collect;exit 0;;
  orchestrator|coordinator) ;;
  *) echo 'No explicit Orchestrator role selected. Run aim-os-setup. No service was started.';collect;exit 4;;
esac
if ! systemctl cat aim-mesh-coordinator.service >/dev/null 2>&1; then
    flock -u 9
    systemctl start --no-block aim-os-firstboot.service
    echo "Role-directory and banner repair applied. Bootstrap resumed; run aim-os-bootstrap-status. Diagnostics: $report"
    exit 0
fi
systemctl daemon-reload
systemctl reset-failed aim-mesh-coordinator.service || true
systemctl restart --no-block aim-mesh-coordinator.service
deadline=$((SECONDS+90))
while ((SECONDS<deadline)); do
    if curl --noproxy '*' -fsS --connect-timeout 1 --max-time 2 http://127.0.0.1:7800/control >/dev/null 2>&1; then
        ipaddr="$(hostname -I | awk '{print $1}')"
        echo "Web service responds locally. Open http://${ipaddr:-HOST-IP}:7800/control"
        echo 'If another computer cannot connect, check its network route and the host firewall.'
        collect
        exit 0
    fi
    sleep 1
done
collect
echo "Web service still unavailable. Diagnostics: $report (root-only; review before sharing)." >&2
exit 1
