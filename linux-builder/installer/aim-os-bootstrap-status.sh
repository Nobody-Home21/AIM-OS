#!/usr/bin/env bash
# AIM OS bootstrap observability: read-only, proxy-independent and non-disruptive.
set -u
STATE=/var/lib/aim-os
BOOT=/opt/aim-os/bootstrap
case "${1:-}" in ''|--diagnose) ;; -h|--help) echo 'Usage: aim-os-bootstrap-status [--diagnose]'; exit 0;; *) echo 'Usage: aim-os-bootstrap-status [--diagnose]' >&2; exit 2;; esac
phase="$(cat "$STATE/iso-bootstrap-v45.state" 2>/dev/null || echo unknown)"
if [[ "$phase" == complete && ! -f "$STATE/slim-local-bootstrap.complete" ]]; then
  printf 'AIM OS bootstrap state: complete (core ready; optional baseline pending)\n'
else
  printf 'AIM OS bootstrap state: %s\n' "$phase"
fi
printf 'Critical runtime      : %s\n' "$([[ -f "$STATE/slim-local-bootstrap.critical-complete" ]] && echo ready || echo pending)"
printf 'Full local baseline  : %s\n' "$([[ -f "$STATE/slim-local-bootstrap.complete" ]] && echo ready || echo pending)"
printf 'AIM bootstrap        : %s\n' "$([[ -f "$STATE/iso-bootstrap-v45.complete" ]] && echo complete || echo pending)"
if [[ -s "$STATE/control-center.ready" ]]; then printf 'Control Center       : %s\n' "$(cat "$STATE/control-center.ready")"; else printf 'Control Center       : not ready\n'; fi
if [[ -s "$STATE/iso-bootstrap-v45.progress" ]]; then
  IFS='|' read -r progress_time progress_stage progress_detail < "$STATE/iso-bootstrap-v45.progress" || true
  printf 'Post-install phase   : %s (%s)\n' "${progress_stage:-unknown}" "${progress_detail:-no detail}"
  printf 'Last progress update : %s\n' "${progress_time:-unknown}"
fi
if [[ -s "$STATE/slim-local-bootstrap.status" ]]; then
  printf 'Optional baseline    : %s\n' "$(head -n1 "$STATE/slim-local-bootstrap.status")"
fi
if [[ -s "$STATE/optional-baseline.progress" ]]; then
  IFS='|' read -r maintenance_time maintenance_stage < "$STATE/optional-baseline.progress" || true
  printf 'Baseline activity    : %s\n' "${maintenance_stage:-unknown}"
  printf 'Activity updated     : %s\n' "${maintenance_time:-unknown}"
fi
if [[ ! -f "$STATE/slim-local-bootstrap.complete" ]] && command -v systemctl >/dev/null 2>&1; then
  baseline_service="$(systemctl is-active aim-os-update.service 2>/dev/null || true)"
  printf 'Baseline maintenance : %s\n' "${baseline_service:-unknown}"
  if [[ "$baseline_service" != active ]]; then
    next_run="$(systemctl show aim-os-update.timer -p NextElapseUSecRealtime --value 2>/dev/null || true)"
    if [[ -n "$next_run" && "$next_run" != n/a ]]; then
      printf 'Next baseline run    : %s\n' "$next_run"
    else
      echo 'Next baseline run    : not scheduled or unavailable; check aim-os-update.timer'
    fi
  fi
fi
if [[ -s "$BOOT/AIM-OS.zip" && -s "$BOOT/AIM-OS.zip.sha256" ]]; then
  if sha256sum -c "$BOOT/AIM-OS.zip.sha256" >/dev/null 2>&1; then echo 'AIM payload integrity : OK'; else echo 'AIM payload integrity : FAILED'; fi
else echo 'AIM payload integrity : missing'; fi
if [[ -s "$BOOT/wheelhouse/SHA256SUMS" ]]; then
  if (cd "$BOOT/wheelhouse" && sha256sum -c SHA256SUMS >/dev/null 2>&1); then echo 'Python wheelhouse     : OK'; else echo 'Python wheelhouse     : FAILED'; fi
else echo 'Python wheelhouse     : missing'; fi
if command -v systemctl >/dev/null 2>&1 && systemctl cat aim-mesh-coordinator.service >/dev/null 2>&1; then
  printf 'Coordinator service  : %s\n' "$(systemctl is-active aim-mesh-coordinator.service 2>/dev/null || true)"
else echo 'Coordinator service  : not installed'; fi
if command -v ss >/dev/null 2>&1 && ss -ltn 2>/dev/null | grep -Eq ':7800[[:space:]]'; then echo 'TCP 7800             : LISTENING'; else echo 'TCP 7800             : not listening'; fi
http_code=000
curl_rc=127
if command -v curl >/dev/null 2>&1; then
  # Ignore proxy environment variables. A local health probe must contact the local service.
  http_code="$(curl --noproxy '*' --silent --show-error --output /dev/null --write-out '%{http_code}' --connect-timeout 1 --max-time 4 http://127.0.0.1:7800/control 2>/dev/null)"
  curl_rc=$?
fi
if [[ "$curl_rc" -eq 0 && "$http_code" == 200 ]]; then
  echo 'Portal /control      : OK (HTTP 200)'
else
  printf 'Portal /control      : unavailable (curl exit %s, HTTP %s)\n' "$curl_rc" "${http_code:-000}"
fi
if [[ "${1:-}" == --diagnose ]]; then
  echo '--- Bootstrap diagnostics (read-only) ---'
  if command -v systemctl >/dev/null 2>&1; then
    for service in aim-os-firstboot.service aim-os-firstboot.timer aim-mesh-coordinator.service; do
      printf '%s: ' "$service"
      active="$(systemctl is-active "$service" 2>/dev/null || true)"
      result="$(systemctl show "$service" -p Result --value 2>/dev/null || true)"
      printf 'active=%s result=%s\n' "${active:-unknown}" "${result:-unknown}"
    done
    printf 'Firstboot unit last result: '
    systemctl show aim-os-firstboot.service -p ExecMainCode -p ExecMainStatus -p ActiveEnterTimestamp -p InactiveEnterTimestamp --no-pager 2>/dev/null | tr '\n' ' '; echo
  fi
  if [[ -s "$STATE/iso-bootstrap-v45.last-error" ]]; then
    printf 'Last unexpected error: '; head -n1 "$STATE/iso-bootstrap-v45.last-error"
  fi
  if [[ -e "$STATE/iso-bootstrap-v45.state" ]]; then
    printf 'Phase marker age (seconds): '
    now="$(date +%s)"; last="$(stat -c %Y "$STATE/iso-bootstrap-v45.state" 2>/dev/null || echo 0)"
    if [[ "$now" =~ ^[0-9]+$ && "$last" =~ ^[0-9]+$ && "$now" -ge "$last" ]]; then echo "$((now-last))"; else echo unknown; fi
  fi
  if command -v ss >/dev/null 2>&1; then
    echo 'Port owner (PID/program, when permitted):'
    ss -ltnp 2>/dev/null | grep -E '(^State|:7800[[:space:]])' || true
  fi
  if [[ -f /var/log/aim-os-release-install.log ]]; then
    printf 'Installer log: /var/log/aim-os-release-install.log (%s bytes)\n' "$(stat -c %s /var/log/aim-os-release-install.log 2>/dev/null || echo unknown)"
  else
    echo 'Installer log: missing'
  fi
  echo 'Next checks (review/redact logs before sharing):'
  echo '  journalctl -u aim-os-firstboot.service -b -n 100 --no-pager'
  echo '  journalctl -u aim-mesh-coordinator.service -b -n 100 --no-pager'
  echo '  tail -n 100 /var/log/aim-os-release-install.log'
  echo "  curl --noproxy '*' -v --max-time 6 http://127.0.0.1:7800/control -o /dev/null"
fi
