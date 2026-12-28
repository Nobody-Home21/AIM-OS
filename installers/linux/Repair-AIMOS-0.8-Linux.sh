#!/usr/bin/env bash
set -Eeuo pipefail
[[ ${EUID:-$(id -u)} -eq 0 ]] || { echo 'Run with sudo.' >&2; exit 1; }
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SEALED_CORE="$SCRIPT_DIR/payload/aim-os-shared-core-v08.tar.gz"
<<<<<<< Updated upstream
EXPECTED_SHARED_CORE_SHA256="3d8984c851c33ab73255083a3c6d6ce266bdc1c29a950fa7c4dc9c7780b849e4"
EXPECTED_HELPER_SHA256="e502b09a32bdfa4ec732f277b234a5d32c3ec5095094a6148a43999e8cb3c5a6"
=======
EXPECTED_SHARED_CORE_SHA256="2d38e15909e973b61a50f816a5285464af32f5738a535cebc998b7fd7b1611ae"
EXPECTED_HELPER_SHA256="6e290349f5ba7e1de050ff5731c0fd70b7ada8da1e14acc67069f3fc23bd4f22"
>>>>>>> Stashed changes
EXPECTED_PATCHER_SHA256="91be8d4698a7849dfe0585b82c3a205f1cf92b09702f68212eb40de8ce0e6202"
command -v sha256sum >/dev/null 2>&1 || { echo 'sha256sum is required for sealed repair verification.' >&2; exit 1; }
[[ -f "$SEALED_CORE" ]] || { echo "AIM OS 0.8 sealed shared core not found: $SEALED_CORE" >&2; exit 1; }
actual="$(sha256sum "$SEALED_CORE" | awk '{print $1}')"
[[ "$actual" == "$EXPECTED_SHARED_CORE_SHA256" ]] || { echo "AIM OS sealed repair source mismatch: expected=$EXPECTED_SHARED_CORE_SHA256 actual=$actual" >&2; exit 1; }
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
tar -xzf "$SEALED_CORE" -C "$TMP"
EXT="$TMP/aim-os-v05"
[[ -d "$EXT" ]] || { echo 'Sealed AIM OS repair archive has an invalid layout.' >&2; exit 1; }
helper_sha="$(sha256sum "$EXT/bin/aim-os-node-helper-v05" | awk '{print $1}')"
patcher_sha="$(sha256sum "$EXT/patch-aim-mesh-v05.py" | awk '{print $1}')"
[[ "$helper_sha" == "$EXPECTED_HELPER_SHA256" ]] || { echo "Sealed helper fingerprint mismatch: $helper_sha" >&2; exit 1; }
[[ "$patcher_sha" == "$EXPECTED_PATCHER_SHA256" ]] || { echo "Sealed extension patcher fingerprint mismatch: $patcher_sha" >&2; exit 1; }
[[ -r /etc/aim-mesh/aim.env ]] || { echo 'AIM OS is not installed.' >&2; exit 1; }
envval(){ awk -F= -v k="$1" '$1==k{print substr($0,index($0,"=")+1);exit}' /etc/aim-mesh/aim.env; }
ROLE="$(envval AIM_OS_ROLE)"; MODE="$(envval AIM_OS_MODE)"
[[ "$(/opt/aim-mesh/.venv/bin/python -c 'import aim_mesh;print(aim_mesh.__version__)')" == 0.15.2 ]] || { echo 'Repair requires AIM Mesh v0.15.2.' >&2; exit 1; }
python3 "$EXT/patch-aim-mesh-v05.py" --role "$([[ "$ROLE" == worker ]] && echo worker || echo coordinator)" --source-root "$EXT"
install -m 0755 "$EXT/bin/aim-os-status" /usr/local/bin/aim-os-status
install -m 0750 "$EXT/bin/aim-os-key" /usr/local/sbin/aim-os-key
if [[ "$ROLE" == worker ]]; then
  /usr/local/sbin/aim-os-node-helper-v05 extensions install-worker-tools
  /opt/aim-mesh/.venv/bin/python /usr/local/lib/aim-os/enrollment_setup_hf19.py collaborator --start
  enrollment_state="$(/usr/local/sbin/aim-os-enroll status | python3 -c 'import json,sys;print(json.load(sys.stdin)["state"])')"
  if [[ "$enrollment_state" == enrolled || "$enrollment_state" == legacy_recovery_required ]]; then
    /usr/local/sbin/aim-os-enroll resume
    systemctl restart aim-mesh-agent.service
  else
    /usr/local/sbin/aim-os-role apply collaborator --no-start >/dev/null
    echo 'Worker enrollment remains protected. Use the portal to complete or deliberately replace membership.'
  fi
else
  /usr/local/sbin/aim-os-node-helper-v05 unit convert coordinator >/dev/null
  /usr/local/sbin/aim-os-node-helper-v05 extensions install-gateway
  systemctl restart aim-mesh-coordinator.service
  /opt/aim-mesh/.venv/bin/python /usr/local/lib/aim-os/enrollment_setup_hf19.py orchestrator --start
fi
/usr/local/sbin/aim-os-node-helper-v05 security ssh-role-default >/dev/null
bash "$SCRIPT_DIR/Test-AIMOS-0.8-Linux.sh"
echo AIM_OS_V081_LINUX_REPAIR_OK
