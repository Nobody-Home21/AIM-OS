#!/usr/bin/env bash
set -Eeuo pipefail
exec 9>/run/aim-os-update.lock
flock -n 9 || exit 0

STATE=/var/lib/aim-os
PROGRESS_FILE="$STATE/optional-baseline.progress"
MAINTENANCE_STARTED="$(date +%s)"
MAINTENANCE_PID=""
maintenance_progress() {
  # Do not put subprocess arguments, environment variables or credentials in the log.
  local stage="$1"
  printf '%s|%s\n' "$(date -Is)" "$stage" > "$PROGRESS_FILE.tmp"
  mv -f "$PROGRESS_FILE.tmp" "$PROGRESS_FILE"
  logger -t aim-os-maintenance -- "phase=$stage" 2>/dev/null || true
  printf '[AIM OS MAINTENANCE] %s\n' "$stage" >/dev/console 2>/dev/null || true
}
stop_maintenance_heartbeat() {
  if [[ -n "$MAINTENANCE_PID" ]]; then
    kill "$MAINTENANCE_PID" 2>/dev/null || true
    wait "$MAINTENANCE_PID" 2>/dev/null || true
  fi
}
trap stop_maintenance_heartbeat EXIT
(
  trap - EXIT ERR INT TERM HUP
  while sleep 30; do
    phase="$(cat "$STATE/slim-local-bootstrap.status" 2>/dev/null || echo unknown)"
    printf '[AIM OS MAINTENANCE] Optional hardware and package baseline: %s; %ss elapsed. Control Center may already be ready.\n' "$phase" "$(( $(date +%s) - MAINTENANCE_STARTED ))" >/dev/console 2>/dev/null || true
    logger -t aim-os-maintenance -- "optional-baseline=$phase ongoing" 2>/dev/null || true
  done
) &
MAINTENANCE_PID=$!
maintenance_progress 'Background verification starting; core bootstrap status is independent'
LOCAL_INSTALLER=/usr/local/sbin/aim-os-install-slim-base
LOCAL_REPO=/opt/aim-os/bootstrap/repo
LOCAL_PACKAGES=/opt/aim-os/bootstrap/packages
LOCAL_SOURCE=/etc/apt/sources.list.d/aimos-slim-local.list

# Finish any noncritical offline baseline that was intentionally allowed to
# remain pending so it could not block the Control Center.  This phase does not
# need Internet access and is retried on every maintenance run.
if [[ -x "$LOCAL_INSTALLER" && -s "$LOCAL_REPO/Packages.gz" && ! -f "$STATE/slim-local-bootstrap.complete" ]]; then
  maintenance_progress 'Installing optional hardware/firmware and management packages (details: aim-os-slim-bootstrap.log)'
  if "$LOCAL_INSTALLER" / /opt/aim-os/bootstrap >>/var/log/aim-os-background-local-convergence.log 2>&1; then
    if [[ -f "$STATE/slim-local-bootstrap.complete" ]]; then
      maintenance_progress 'Optional local baseline verified complete'
    else
      maintenance_progress 'Optional baseline still pending; will retry at next maintenance interval'
    fi
  else
    maintenance_progress 'Optional baseline installer returned an error; check background-local-convergence.log'
  fi
else
  maintenance_progress 'No optional offline baseline work required on this run'
fi

# Once the portal and every offline baseline tier are verified, the local apt
# repository can be retired.  Keep the AIM payload and wheelhouse as recovery
# assets; they are small compared with the optional Debian repository.
if [[ -f "$STATE/iso-bootstrap-v45.complete" && -f "$STATE/slim-local-bootstrap.complete" ]]; then
  maintenance_progress 'Cleaning verified offline package repository; AIM recovery payload is retained'
  rm -f "$LOCAL_SOURCE" >/dev/null 2>&1 || true
  rm -rf "$LOCAL_REPO" "$LOCAL_PACKAGES" >/dev/null 2>&1 || true
fi

maintenance_progress 'Checking network availability and package update metadata (updates are not auto-installed)'
ip -4 -o addr show scope global 2>/dev/null | grep -q ' inet ' || { maintenance_progress 'Network unavailable; skipping online checks until next maintenance run'; exit 0; }
if [[ -x /usr/local/sbin/aim-os-network-repair ]]; then /usr/local/sbin/aim-os-network-repair >/dev/null 2>&1 || true; fi
if [[ -x /usr/local/sbin/aim-os-trust-repair ]]; then /usr/local/sbin/aim-os-trust-repair >/dev/null 2>&1 || true; fi
export DEBIAN_FRONTEND=noninteractive
# Keep package installation under explicit per-node administrator jobs. The old
# daily timer ran apt upgrade despite automatic_install=false in the release.
if [[ -x /usr/local/sbin/aim-os-node-helper-v05 ]]; then
  timeout 5m /usr/local/sbin/aim-os-node-helper-v05 system updates-check >/var/log/aim-os-background-update.log 2>&1 || true
else
  timeout 60s apt-get -o Acquire::Retries=0 -o Acquire::http::Timeout=15 -o Acquire::https::Timeout=15 update >/var/log/aim-os-background-update.log 2>&1 || true
fi
if declare -F maintenance_progress >/dev/null; then maintenance_progress 'Maintenance run finished; see baseline state for pending optional components'; fi
