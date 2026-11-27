#!/usr/bin/env bash
set -Eeuo pipefail
[[ ${EUID:-$(id -u)} -eq 0 ]] || { echo 'Run with sudo.' >&2; exit 1; }
[[ -x /opt/aim-mesh/.venv/bin/python ]] || { echo 'AIM Mesh virtual environment not found.' >&2; exit 1; }
PKG="$(/opt/aim-mesh/.venv/bin/python - <<'PY'
import pathlib,aim_mesh
print(pathlib.Path(aim_mesh.__file__).resolve().parent)
PY
)"
[[ -d "$PKG" ]] || { echo "AIM Mesh package directory not found: $PKG" >&2; exit 1; }
latest_backup(){ local file="$1"; ls -1t "$file".v080-*.bak 2>/dev/null | head -n1 || true; }
COORD_BAK="$(latest_backup "$PKG/coordinator.py")"
AGENT_BAK="$(latest_backup "$PKG/agent.py")"
[[ -n "$COORD_BAK" && -f "$COORD_BAK" ]] || { echo 'No pre-AIM-OS coordinator.py backup exists; refusing a destructive partial rollback.' >&2; exit 1; }
[[ -n "$AGENT_BAK" && -f "$AGENT_BAK" ]] || { echo 'No pre-AIM-OS agent.py backup exists; refusing a destructive partial rollback.' >&2; exit 1; }
EXPECTED_COORDINATOR_SHA256="4b651bf36571ffbf360ea62aa9b640627a477a43b6251742527d7b19c9d71cf8"
EXPECTED_AGENT_SHA256="41aa8ee8c8a0eebf19612b3b2bfcab45c63fc891a0bb76727359d6a37ff49f26"
actual_sha(){ sha256sum "$1" | awk '{print tolower($1)}'; }
[[ "$(actual_sha "$COORD_BAK")" == "$EXPECTED_COORDINATOR_SHA256" ]] || { echo "Coordinator rollback backup does not match the bundled AIM Mesh v0.15.2 base entry point: $COORD_BAK" >&2; exit 1; }
[[ "$(actual_sha "$AGENT_BAK")" == "$EXPECTED_AGENT_SHA256" ]] || { echo "Agent rollback backup does not match the bundled AIM Mesh v0.15.2 base entry point: $AGENT_BAK" >&2; exit 1; }

# Capture the current patched entry points before changing the installation. This
# does not attempt to undo guest/runtime state if a later service restart fails,
# but it leaves an operator-recoverable host copy.
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
RECOVERY="/var/lib/aim-os/rollback-recovery/$STAMP"
install -d -m 0700 "$RECOVERY"
cp -a "$PKG/coordinator.py" "$PKG/agent.py" "$RECOVERY/"

cp -a "$COORD_BAK" "$PKG/coordinator.py"
cp -a "$AGENT_BAK" "$PKG/agent.py"
echo "Restored $PKG/coordinator.py from $COORD_BAK"
echo "Restored $PKG/agent.py from $AGENT_BAK"
rm -f "$PKG/control_plane_v05.py" "$PKG/node_control_v05.py" "$PKG/central_services_v05.py" "$PKG/cluster_fabric_v06.py" "$PKG/commercial_fabric_v08.py" "$PKG/privileged_client_v14.py"
systemctl disable --now aim-os-hardware-converger.timer aim-os-hardware-converger.service aim-os-ha-supervisor.service aim-os-privileged-broker.service 2>/dev/null || true
rm -f /usr/local/sbin/aim-os-node-helper-v05 /usr/local/sbin/aim-os-privileged-broker-v14 /usr/local/lib/aim-os/ha_supervisor_v08.py /usr/local/lib/aim-os/hardware_converger_v41.py /usr/local/share/aim-os/hardware-enablement-catalog-v01.json /etc/systemd/system/aim-os-ha-supervisor.service /etc/systemd/system/aim-os-privileged-broker.service /etc/systemd/system/aim-os-hardware-converger.service /etc/systemd/system/aim-os-hardware-converger.timer /etc/udev/rules.d/99-aim-os-hardware-converger.rules /etc/sudoers.d/aim-os-v05 2>/dev/null || true
rm -f /etc/systemd/system/aim-mesh-agent.service.d/20-aim-os-privileged-broker.conf /etc/systemd/system/aim-mesh-coordinator.service.d/20-aim-os-privileged-broker.conf /run/aim-os/privileged-helper.sock 2>/dev/null || true
# Retire only the generated v57 execution overrides; preserve user data and vendor units.
systemctl disable --now aim-os-mcp-gateway.service 2>/dev/null || true
for unit in aim-os-openclaw aim-os-hermes aim-os-hermes-dashboard aim-os-mcp-gateway aim-os-llama aim-os-execution-llama aim-os-compute-rpc aim-mesh-agent ollama; do
  rm -f "/etc/systemd/system/${unit}.service.d/90-aim-full-access.conf"
done
rm -f /etc/aim-os/access-policy.json /usr/local/sbin/aim-os-agent /etc/systemd/system/aim-os-mcp-gateway.service
systemctl daemon-reload
if command -v udevadm >/dev/null 2>&1; then udevadm control --reload-rules || true; fi
systemctl try-restart aim-mesh-coordinator.service 2>/dev/null || true
systemctl try-restart aim-mesh-agent.service 2>/dev/null || true
cat <<EOF
AIM OS 0.8.1 extension rollback completed without deleting models, app data, identities, or certificates.
Pre-rollback patched entry points are preserved at: $RECOVERY
This does NOT automatically downgrade AIM Mesh 0.15 to 0.13. A Mesh major-version downgrade is a separate controlled operation using a preserved v0.13 package/state backup.
EOF
