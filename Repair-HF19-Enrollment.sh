#!/usr/bin/env bash
# Apply the supplied HF19 overlay to an installed HF18 appliance without reinstalling.
set -Eeuo pipefail
if [[ "${1:-}" == --help ]]; then
  echo 'Run as root: bash Repair-HF19-Enrollment.sh'
  echo 'Preserves membership and application data; backs up affected installed files first.'
  exit 0
fi
[[ $# == 0 ]] || { echo 'Unsupported argument. Use --help.' >&2; exit 2; }
[[ ${EUID:-$(id -u)} == 0 ]] || { echo 'Run this repair as root.' >&2; exit 1; }
repair_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
repair_archive="$repair_root/installers/linux/payload/aim-os-shared-core-v08.tar.gz"
<<<<<<< Updated upstream
EXPECTED_SHARED_CORE_SHA256="3d8984c851c33ab73255083a3c6d6ce266bdc1c29a950fa7c4dc9c7780b849e4"
EXPECTED_HELPER_SHA256="e502b09a32bdfa4ec732f277b234a5d32c3ec5095094a6148a43999e8cb3c5a6"
=======
EXPECTED_SHARED_CORE_SHA256="2d38e15909e973b61a50f816a5285464af32f5738a535cebc998b7fd7b1611ae"
EXPECTED_HELPER_SHA256="6e290349f5ba7e1de050ff5731c0fd70b7ada8da1e14acc67069f3fc23bd4f22"
>>>>>>> Stashed changes
EXPECTED_PATCHER_SHA256="91be8d4698a7849dfe0585b82c3a205f1cf92b09702f68212eb40de8ce0e6202"
[[ -f "$repair_archive" && ! -L "$repair_archive" ]] || { echo 'The sealed HF19 core is missing.' >&2; exit 1; }
[[ "$(sha256sum "$repair_archive" | awk '{print $1}')" == "$EXPECTED_SHARED_CORE_SHA256" ]] || { echo 'HF19 core checksum failed; no installed files were changed.' >&2; exit 1; }
[[ -r /etc/aim-os/node.json && -r /etc/aim-mesh/aim.env && -x /opt/aim-mesh/.venv/bin/python ]] || { echo 'This repair requires an installed AIM OS appliance with an explicit role.' >&2; exit 1; }
[[ "$(/opt/aim-mesh/.venv/bin/python -c 'import aim_mesh;print(aim_mesh.__version__)')" == 0.15.2 ]] || { echo 'HF19 requires the supplied AIM Mesh 0.15.2 base.' >&2; exit 1; }
repair_role="$(python3 -c 'import json;print(json.load(open("/etc/aim-os/node.json"))["role"])')"
case "$repair_role" in orchestrator) patch_role=coordinator;;collaborator) patch_role=worker;;*) echo 'Choose an explicit appliance role before applying HF19.' >&2;exit 1;;esac
repair_temp="$(mktemp -d)"
trap 'rm -rf "$repair_temp"' EXIT
tar -xzf "$repair_archive" -C "$repair_temp"
repair_source="$repair_temp/aim-os-v05"
[[ "$(sha256sum "$repair_source/bin/aim-os-node-helper-v05" | awk '{print $1}')" == "$EXPECTED_HELPER_SHA256" ]] || { echo 'HF19 helper integrity failed.' >&2; exit 1; }
[[ "$(sha256sum "$repair_source/patch-aim-mesh-v05.py" | awk '{print $1}')" == "$EXPECTED_PATCHER_SHA256" ]] || { echo 'HF19 patcher integrity failed.' >&2; exit 1; }

# Refuse a live workload interruption. The backup is root-only because identities
# and environment files contain credentials; no secret bytes are printed.
/opt/aim-mesh/.venv/bin/python - <<'PY'
from aim_mesh.role_policy_v59 import owner_busy
if owner_busy():raise SystemExit('Drain active workloads and agent runs before applying HF19.')
PY
repair_backup="$(mktemp -d /var/lib/aim-os/hf19-repair-XXXXXXXX)"
chmod 0700 "$repair_backup"
/opt/aim-mesh/.venv/bin/python - "$repair_backup" <<'PY'
import json,os,sys,tarfile,time
from pathlib import Path
import aim_mesh
backup=Path(sys.argv[1]);package=Path(aim_mesh.__file__).resolve().parent
roots=[package,Path('/usr/local/lib/aim-os'),Path('/etc/aim-os'),Path('/etc/aim-mesh'),
       Path('/var/lib/aim-os/roles'),Path('/var/lib/aim-mesh/fabric'),Path('/var/lib/aim-mesh/node.json'),
       Path('/var/lib/aim-mesh/credentials.json'),Path('/root/.aim-mesh/fabric'),
       Path('/root/.aim-mesh/credentials.json'),Path('/root/.aim-mesh/node.json'),
       Path('/usr/local/bin/aim-os-status'),Path('/etc/profile.d/90-aim-os-root-welcome.sh'),
       Path('/etc/systemd/system/aim-os-compute.slice'),Path('/etc/sudoers.d/aim-os-v05'),
       Path('/etc/udev/rules.d/99-aim-os-hardware-converger.rules')]
roots += [Path('/etc/systemd/system')/(name+'.d') for name in
          ('docker.service','docker.socket','ollama.service')]
roots += list(Path('/usr/local/sbin').glob('aim-os-*'))
roots += list(Path('/etc/systemd/system').glob('aim-*.service*'))
roots += list(Path('/etc/systemd/system').glob('aim-os-*.timer'))
archive=backup/'prior-state.tar'
fd=os.open(archive,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
with os.fdopen(fd,'wb') as stream,tarfile.open(fileobj=stream,mode='w') as out:
    for path in roots:
        if path.exists() or path.is_symlink():out.add(path,arcname=str(path).lstrip('/'))
(backup/'backup.json').write_text(json.dumps({'created_at':time.time(),'package_directory':str(package),
    'purpose':'HF19 enrollment/UI repair; preserve for administrator-directed rollback'},indent=2)+'\n')
print('Prior installed files saved at: '+str(backup))
PY
trap 'rc=$?; echo "HF19 repair did not complete. Prior state: $repair_backup. Existing enrollment was not deliberately replaced." >&2; exit "$rc"' ERR
python3 "$repair_source/patch-aim-mesh-v05.py" --role "$patch_role" --source-root "$repair_source"

if [[ "$repair_role" == collaborator ]]; then
  # Make recovery UI available even if an incomplete legacy identity needs attention.
  /opt/aim-mesh/.venv/bin/python /usr/local/lib/aim-os/enrollment_setup_hf19.py collaborator --start
  repair_state="$(aim-os-enroll status | python3 -c 'import json,sys;print(json.load(sys.stdin)["state"])')"
  if [[ "$repair_state" == enrolled || "$repair_state" == legacy_recovery_required ]]; then
    aim-os-enroll resume
    systemctl restart aim-mesh-agent.service
  fi
  aim-os-enroll status
  echo 'Enrollment portal: https://WORKER-IP:7846/ (replace WORKER-IP with this node address)'
  echo 'Access key: aim-os-enroll portal-key'
  echo 'TLS SHA-256 fingerprint: aim-os-enroll portal-fingerprint'
else
  systemctl restart aim-mesh-coordinator.service
  /opt/aim-mesh/.venv/bin/python /usr/local/lib/aim-os/enrollment_setup_hf19.py orchestrator --start
  echo 'Secure Control Center: https://COORDINATOR-IP:7845/control'
fi
bash "$repair_root/installers/linux/Test-AIMOS-0.8-Linux.sh"
echo 'AIM_OS_HF19_ENROLLMENT_REPAIR_OK'
