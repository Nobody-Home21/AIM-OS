#!/usr/bin/env bash
set -Eeuo pipefail

DIAGNOSTICS_RUNNING=0
provision_diagnostics(){
  local role="${1:-${ROLE:-unknown}}"
  [[ "${DIAGNOSTICS_RUNNING}" == 1 ]] && return 0
  DIAGNOSTICS_RUNNING=1
  set +e
  echo >&2
  echo "---------------- AIM OS guest diagnostics ----------------" >&2
  echo "role=${role} host=$(hostname 2>/dev/null || true) kernel=$(uname -r 2>/dev/null || true)" >&2
  echo "-- storage/memory --" >&2
  df -h / /var/lib/aim-mesh /var/lib/aim-os 2>/dev/null >&2 || df -h 2>/dev/null >&2 || true
  free -m 2>/dev/null >&2 || true
  echo "-- network --" >&2
  ip -brief address 2>/dev/null >&2 || true
  ip route 2>/dev/null >&2 || true
  echo "-- Vagrant release transport --" >&2
  findmnt /vagrant >&2 2>&1 || true
  findmnt /vagrant/aim-os >&2 2>&1 || true
  ls -la "/vagrant/.aim-os-release/0.8.1/${PACKAGING_REVISION:-unknown}/payload" >&2 2>&1 || true
  ls -la /vagrant/.aim-os-release/0.8.1/payload >&2 2>&1 || true
  ls -la /vagrant/aim-os/payload >&2 2>&1 || true
  echo "-- privileged helper broker --" >&2
  systemctl --no-pager --full status aim-os-privileged-broker.service 2>&1 | tail -n 60 >&2 || true
  ls -ld /run/aim-os /run/aim-os/privileged-helper.sock 2>&1 >&2 || true
  echo "-- hardware enablement maintenance plane --" >&2
  systemctl --no-pager --full status aim-os-hardware-converger.timer aim-os-hardware-converger.service 2>&1 | tail -n 100 >&2 || true
  [[ -r /var/lib/aim-os/hardware/convergence-v01.json ]] && cat /var/lib/aim-os/hardware/convergence-v01.json >&2 || true
  local svc='' pid=''
  if [[ "${role}" == coordinator ]]; then svc='aim-mesh-coordinator.service'; else svc='aim-mesh-agent.service'; fi
  echo "-- ${svc} effective sandbox configuration --" >&2
  SYSTEMD_COLORS=0 SYSTEMD_PAGER=cat systemctl cat "$svc" 2>&1 >&2 || true
  SYSTEMD_COLORS=0 SYSTEMD_PAGER=cat systemctl show "$svc" -p FragmentPath -p DropInPaths -p NoNewPrivileges -p MainPID 2>&1 >&2 || true
  pid="$(systemctl show "$svc" -p MainPID --value 2>/dev/null | tr -d '\r[:space:]' || true)"
  if [[ "$pid" =~ ^[0-9]+$ ]] && [[ "$pid" != 0 ]] && [[ -r "/proc/$pid/status" ]]; then
    grep '^NoNewPrivs:' "/proc/$pid/status" 2>&1 >&2 || true
  fi
  if [[ -n "${EXT_ROOT:-}" ]]; then
    echo '-- deployed/source helper fingerprints --' >&2
    sha256sum /usr/local/sbin/aim-os-node-helper-v05 "${EXT_ROOT}/bin/aim-os-node-helper-v05" 2>&1 >&2 || true
    sha256sum /opt/aim-mesh/aim_mesh/privileged_client_v14.py "${EXT_ROOT}/py/privileged_client_v14.py" 2>&1 >&2 || true
  fi
  if [[ "${role}" == coordinator ]]; then
    echo "-- coordinator service --" >&2
    systemctl --no-pager --full status aim-mesh-coordinator.service 2>&1 | tail -n 80 >&2 || true
    echo "-- coordinator journal --" >&2
    journalctl -u aim-mesh-coordinator.service -n 160 --no-pager 2>&1 >&2 || true
    echo "-- HA supervisor --" >&2
    systemctl --no-pager --full status aim-os-ha-supervisor.service 2>&1 | tail -n 40 >&2 || true
  else
    echo "-- worker service --" >&2
    systemctl --no-pager --full status aim-mesh-agent.service 2>&1 | tail -n 80 >&2 || true
    echo "-- worker journal --" >&2
    journalctl -u aim-mesh-agent.service -n 160 --no-pager 2>&1 >&2 || true
  fi
  if [[ -x /opt/aim-mesh/.venv/bin/python ]]; then
    echo "-- AIM Mesh import/version --" >&2
    runuser -u aimmesh -- env AIM_MESH_STATE_DIR=/var/lib/aim-mesh /opt/aim-mesh/.venv/bin/python -c 'import aim_mesh; print(aim_mesh.__version__); import aim_mesh.control_plane_v05, aim_mesh.cluster_fabric_v06' 2>&1 >&2 || true
  fi
  echo "----------------------------------------------------------" >&2
  set -e
  DIAGNOSTICS_RUNNING=0
}

on_error(){
  local rc="$1" line="$2" cmd="$3"
  trap - ERR
  echo >&2
  echo "============================================================" >&2
  echo "AIM OS 0.8.1 WINDOWS VM PROVISIONING FAILURE" >&2
  echo "Exit code : ${rc}" >&2
  echo "Role      : ${ROLE:-unknown}" >&2
  echo "Line      : ${line}" >&2
  echo "Command   : ${cmd}" >&2
  echo "============================================================" >&2
  provision_diagnostics "${ROLE:-unknown}"
  exit "${rc}"
}
trap 'on_error "$?" "$LINENO" "$BASH_COMMAND"' ERR

ROLE="${1:-}"
RUN_MODE="${2:-fast}"
COORDINATOR_HOST="${3:-192.168.56.10}"
JOIN_KEY="${4:-AIM-WINDOWS-VM-LAB}"
AIM_ROOT="/vagrant/aim-os"
PROVISIONER="${AIM_ROOT}/overlay/usr/local/sbin/aim-os-provision"
PACKAGING_REVISION="v63"
RELEASE_TRANSPORT_BASE="/vagrant/.aim-os-release/0.8.1"
RELEASE_TRANSPORT_ROOT="${AIM_OS_RELEASE_TRANSPORT_ROOT:-${RELEASE_TRANSPORT_BASE}/${PACKAGING_REVISION}/payload}"
GENERIC_RELEASE_TRANSPORT_ROOT="${RELEASE_TRANSPORT_BASE}/payload"
LEGACY_RELEASE_TRANSPORT_ROOT="${AIM_ROOT}/payload"
PAYLOAD=""
SHARED_CORE_PAYLOAD=""
SELECTED_RELEASE_TRANSPORT_ROOT=""
SEALED_CORE_ROOT="/run/aim-os-v081-shared-core"
EXPECTED_MESH_PAYLOAD_SHA256="f17726bd7d07d93f812c228b9e429e0bc7e265aa9cec14b8330465ab8efced4a"
<<<<<<< Updated upstream
EXPECTED_SHARED_CORE_SHA256="68160eb6bbf4f6c985ce98043bceca43a84365a171f6689b44d1365aae309247"
EXPECTED_HELPER_SHA256="e502b09a32bdfa4ec732f277b234a5d32c3ec5095094a6148a43999e8cb3c5a6"
=======
EXPECTED_SHARED_CORE_SHA256="9971a581980084e6c49142607532a0df9937ed846de6c91c7d3d5dec8e861ca7"
EXPECTED_HELPER_SHA256="6e290349f5ba7e1de050ff5731c0fd70b7ada8da1e14acc67069f3fc23bd4f22"
>>>>>>> Stashed changes
EXPECTED_PATCHER_SHA256="91be8d4698a7849dfe0585b82c3a205f1cf92b09702f68212eb40de8ce0e6202"
EXPECTED_ENROLLMENT_PATCHER_SHA256="948f506ddfb3aaf5882ef4a9329958d1e86d2e350923b057db5321a735d30e8f"
# Release-build invariant: Install-AIMOS-0.8-WindowsVM.ps1 validates these fingerprints
# against the packaged artifacts before staging anything into the target Vagrant project.
EXT_ROOT=""
EXT_PATCHER=""
ENROLLMENT_PATCHER=""
STATUS_HELPER_SOURCE=""
API_PORT="${AIM_COORDINATOR_API_PORT:-7800}"
AGENT_PORT="${AIM_AGENT_PORT:-7811}"

log(){ printf '%s\n' "$*"; }
write_systemd_unit(){
  local path="$1" dir base tmp
  dir="$(dirname -- "$path")"; base="$(basename -- "$path")"
  install -d -m 0755 "$dir"
  tmp="$(mktemp "${dir}/.${base}.XXXXXX")"
  chmod 0600 "$tmp"
  cat >"$tmp"
  chmod 0644 "$tmp"
  mv -f "$tmp" "$path"
}
fail(){ local msg="$*"; printf 'ERROR: %s\n' "$msg" >&2; trap - ERR; provision_diagnostics "${ROLE:-unknown}"; exit 1; }

# HF19_WORKER_ENROLLMENT_PREFLIGHT_BEGIN
assert_fresh_worker_enrollment(){
  # Arguments exist for isolated verification; the production caller uses the
  # installed paths below. No environment content is ever sourced or evaluated.
  local env_file="${1:-/etc/aim-mesh/aim.env}" default_root="${2:-/var/lib/aim-mesh}"
  local legacy_root="${3:-/root/.aim-mesh}" history="${4:-/var/lib/aim-os/roles/enrollment-history.json}"
  local trust="${5:-/etc/aim-os/coordinator-ca.crt}" configured="" bound="" root evidence name value
  local message='Existing or partial worker enrollment is protected. Use the worker enrollment portal or Repair-HF19-Enrollment.sh inside the guest; this Windows bootstrap will not replace its identity.'
  if [[ -e "$env_file" || -L "$env_file" ]]; then
    if [[ -L "$env_file" || ! -f "$env_file" || ! -r "$env_file" ]]; then
      printf 'ERROR: Cannot safely inspect the installed environment. %s\n' "$message" >&2;return 2
    fi
    while IFS='=' read -r name value || [[ -n "$name" ]]; do
      if [[ "$name" == AIM_MESH_STATE_DIR || "$name" == AIM_COORDINATOR_URL ]]; then
        # Match the installed reader's whitespace/quote trimming without eval.
        value="${value#"${value%%[![:space:]]*}"}"
        value="${value%"${value##*[![:space:]]}"}"
        value="${value#\"}";value="${value%\"}"
        value="${value#\'}";value="${value%\'}"
        if [[ "$name" == AIM_MESH_STATE_DIR ]]; then configured="$value"; else bound="$value"; fi
      fi
    done <"$env_file"
  fi
  if [[ -n "$bound" ]]; then
    printf 'ERROR: %s\n' "$message" >&2;return 2
  fi
  if [[ -n "$configured" ]] && { [[ ! "$configured" =~ ^/[A-Za-z0-9_./-]+$ ]] || [[ "/${configured}/" == */../* ]]; }; then
    printf 'ERROR: Installed state directory is invalid. %s\n' "$message" >&2;return 2
  fi
  for root in "${configured:-$default_root}" "$default_root" "$legacy_root"; do
    if [[ -L "$root" || -L "$root/fabric" || ( -e "$root" && ! -d "$root" ) ]]; then
      printf 'ERROR: %s\n' "$message" >&2;return 2
    fi
    for evidence in "$root/credentials.json" "$root/fabric/device.crt" "$root/fabric/device-ed25519.pem" \
                    "$root/fabric/cluster-ca.crt" "$root/fabric/lease-signing-public.pem" "$root/fabric/ca"; do
      if [[ -e "$evidence" || -L "$evidence" ]]; then
        printf 'ERROR: %s\n' "$message" >&2;return 2
      fi
    done
  done
  # A detached worker is still a previously enrolled worker, including a pre-HF19
  # recovery directory whose installation predates the permanent history marker.
  for evidence in "$history" "$trust" "${history%/*}"/detached-* "${history%/*}"/legacy-recovery-*; do
    if [[ -e "$evidence" || -L "$evidence" ]]; then
      printf 'ERROR: %s\n' "$message" >&2;return 2
    fi
  done
  return 0
}
# HF19_WORKER_ENROLLMENT_PREFLIGHT_END

fabric_bootstrap_secure(){
  local coordinator="$1" token="$2" name="$3" advertise="$4" token_file wrapper out rc=0
  [[ -n "$token" ]] || fail 'Fabric bootstrap token is empty.'
  token_file="$(mktemp /var/lib/aim-mesh/.fabric-enroll-XXXXXX.token)"
  printf '%s' "$token" >"$token_file"
  chown aimmesh:aimmesh "$token_file"; chmod 0600 "$token_file"
  wrapper="import sys; from pathlib import Path; a=sys.argv[1:]; token=Path(a[0]).read_text(encoding='utf-8').strip(); sys.argv=['fabric_bootstrap','--coordinator',a[1],'--token',token,'--name',a[2],'--advertise-host',a[3],'--advertise-host','127.0.0.1']; from aim_mesh.fabric_bootstrap import main; main()"
  if out="$(runuser -u aimmesh -- env AIM_MESH_STATE_DIR=/var/lib/aim-mesh /opt/aim-mesh/.venv/bin/python -c "$wrapper" "$token_file" "$coordinator" "$name" "$advertise")"; then rc=0; else rc=$?; fi
  rm -f "$token_file"
  [[ "$rc" == 0 ]] || return "$rc"
  printf '%s' "$out"
}

debian_bootstrap_packages_ready(){
  command -v dpkg-query >/dev/null 2>&1 || return 1
  local pkg status
  for pkg in python3 python3-venv python3-pip unzip curl ca-certificates openssl git iproute2 sudo; do
    status="$(dpkg-query -W -f='${db:Status-Abbrev}' "$pkg" 2>/dev/null || true)"
    [[ "$status" == "ii " ]] || return 1
  done
}

host_dependencies_ready(){
  command -v curl >/dev/null 2>&1 &&
  command -v python3 >/dev/null 2>&1 &&
  command -v pip3 >/dev/null 2>&1 &&
  command -v unzip >/dev/null 2>&1 &&
  command -v git >/dev/null 2>&1 &&
  command -v sudo >/dev/null 2>&1 &&
  command -v ip >/dev/null 2>&1 &&
  command -v openssl >/dev/null 2>&1 &&
  [[ -r /etc/ssl/certs/ca-certificates.crt ]] || return 1
  if command -v apt-get >/dev/null 2>&1; then
    debian_bootstrap_packages_ready || return 1
  fi
  return 0
}

report_dpkg_state(){
  command -v dpkg >/dev/null 2>&1 || return 0
  local audit
  audit="$(dpkg --audit 2>/dev/null || true)"
  if [[ -n "$audit" ]]; then
    log 'WARNING: Debian reports pending/broken package configuration outside the AIM OS dependency set.'
    printf '%s\n' "$audit" | sed 's/^/  dpkg: /' >&2
    log 'AIM OS repair will not run dpkg --configure -a or reconfigure bootloader packages automatically.'
  fi
}

create_bootstrap_apt_guard(){
  local dir
  dir="$(mktemp -d /run/aim-os-apt-guard.XXXXXX)"
  cat >"$dir/apt-get" <<'SH'
#!/bin/sh
set -u
REAL_APT="${AIM_OS_REAL_APT_GET:-/usr/bin/apt-get}"
STATE_FILE="${AIM_OS_APT_GUARD_STATE:-}"
contains_action(){
  wanted="$1"; shift
  for arg in "$@"; do [ "$arg" = "$wanted" ] && return 0; done
  return 1
}
if contains_action update "$@"; then
  echo 'AIM OS: prerequisite set is already installed; skipping nested apt-get update.' >&2
  if [ -n "$STATE_FILE" ]; then : > "$STATE_FILE"; fi
  exit 0
fi
if contains_action install "$@"; then
  after=0; seen=0; bad=0; skip_next=0
  for arg in "$@"; do
    if [ "$skip_next" -eq 1 ]; then skip_next=0; continue; fi
    if [ "$after" -eq 0 ]; then
      case "$arg" in
        -o|--option|-c|--config-file|-t|--target-release) skip_next=1 ;;
        install) after=1 ;;
      esac
      continue
    fi
    case "$arg" in
      -*) continue ;;
    esac
    pkg="${arg%%=*}"; pkg="${pkg%%/*}"
    case "$pkg" in
      python3|python3-venv|python3-pip|unzip|curl|ca-certificates|openssl|git|iproute2|sudo) seen=1 ;;
      *) bad=1 ;;
    esac
  done
  if [ "$after" -eq 1 ] && [ "$seen" -eq 1 ] && [ "$bad" -eq 0 ]; then
    echo 'AIM OS: prerequisite packages are already installed; skipping nested apt-get install.' >&2
    exit 0
  fi
fi
if contains_action install "$@" && [ -n "$STATE_FILE" ] && [ -f "$STATE_FILE" ]; then
  echo 'AIM OS: nested provisioner requested an additional package; refreshing metadata with the real APT binary.' >&2
  "$REAL_APT" -o Acquire::Retries=3 update || exit $?
  rm -f "$STATE_FILE"
fi
exec "$REAL_APT" "$@"
SH
  chmod 0755 "$dir/apt-get"
  printf '%s\n' "$dir"
}

run_core_provisioner(){
  local guard='' rc=0
  if [[ "${BOOTSTRAP_DEPS_READY:-0}" == 1 ]] && command -v apt-get >/dev/null 2>&1; then
    guard="$(create_bootstrap_apt_guard)"
    report_dpkg_state
    log 'Nested AIM Mesh package bootstrap guard enabled for already-installed prerequisites.'
    if AIM_OS_APT_GUARD_STATE="$guard/update-skipped" PATH="$guard:$PATH" "$PROVISIONER" "$@"; then rc=0; else rc=$?; fi
    rm -rf "$guard"
    return "$rc"
  fi
  "$PROVISIONER" "$@"
}

apt_retry(){
  local label="$1"; shift
  local attempt rc=1
  for attempt in 1 2 3; do
    log "${label} (attempt ${attempt}/3)..."
    if "$@"; then
      return 0
    else
      rc=$?
    fi
    sleep $((attempt * 3))
  done
  return "$rc"
}

ensure_host_dependencies(){
  BOOTSTRAP_DEPS_READY=0
  if host_dependencies_ready; then
    BOOTSTRAP_DEPS_READY=1
    log 'Host and nested AIM Mesh prerequisites already present; skipping APT network operations.'
    return 0
  fi
  command -v apt-get >/dev/null 2>&1 || fail 'Required host tools are missing and apt-get is unavailable.'
  apt_retry 'Refreshing package metadata' apt-get -o Acquire::Retries=3 update || fail 'apt-get update failed after three attempts.'
  apt_retry 'Installing host prerequisites' apt-get -o Acquire::Retries=3 install -y python3 python3-venv python3-pip unzip curl ca-certificates openssl git iproute2 sudo || fail 'Host prerequisite installation failed after three attempts.'
  host_dependencies_ready || fail 'Host prerequisites are still incomplete after package installation.'
  BOOTSTRAP_DEPS_READY=1
}
set_env_key(){
  local key="$1" value="$2" file=/etc/aim-mesh/aim.env tmp line found=0
  [[ "$key" =~ ^[A-Z][A-Z0-9_]*$ ]] || fail "Invalid environment key: $key"
  [[ ${#value} -le 8192 && "$value" != *$'\n'* && "$value" != *$'\r'* ]] || fail "Invalid environment value for $key"
  install -d -o root -g aimmesh -m 0750 /etc/aim-mesh
  tmp="$(mktemp /etc/aim-mesh/.aim.env.XXXXXX)"
  if [[ -f "$file" ]]; then
    while IFS= read -r line || [[ -n "$line" ]]; do
      if [[ "$line" == "${key}="* ]]; then
        if [[ "$found" == 0 ]]; then printf '%s=%s\n' "$key" "$value" >>"$tmp"; found=1; fi
      else
        printf '%s\n' "$line" >>"$tmp"
      fi
    done <"$file"
  fi
  [[ "$found" == 1 ]] || printf '%s=%s\n' "$key" "$value" >>"$tmp"
  chown root:aimmesh "$tmp"
  chmod 0640 "$tmp"
  mv -f -- "$tmp" "$file"
}
read_env_key(){ awk -F= -v k="$1" '$1==k{print substr($0,index($0,"=")+1);exit}' /etc/aim-mesh/aim.env 2>/dev/null || true; }
wait_for_tcp(){ local h="$1" p="$2" n="${3:-60}"; for i in $(seq 1 "$n"); do timeout 2 bash -c "exec 3<>/dev/tcp/${h}/${p}" >/dev/null 2>&1 && return 0; sleep 1; done; return 1; }
route_source_ip(){ ip -4 route get "$1" 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src" && (i+1)<=NF){print $(i+1);exit}}'; }
install_status_helper(){ [[ -f "$STATUS_HELPER_SOURCE" ]] && install -m 0755 "$STATUS_HELPER_SOURCE" /usr/local/bin/aim-os-status || true; }

sha256_of(){ sha256sum "$1" | awk '{print $1}'; }
payload_sha_or_missing(){
  local path="$1"
  if [[ -f "$path" ]]; then sha256_of "$path"; else printf 'missing'; fi
}
select_release_payloads(){
  # Never trust a transport merely because the directory exists.  Windows repair can
  # leave an older 0.8.1 staging directory behind while a newer provisioner has already
  # been copied into the Vagrant project.  Select one *coherent* Mesh/shared-core pair
  # only when both artifacts match this provisioner's release fingerprints.
  local roots=() root mesh shared mesh_sha shared_sha report='' seen='|'
  if [[ -n "${AIM_OS_RELEASE_TRANSPORT_ROOT:-}" ]]; then roots+=("${AIM_OS_RELEASE_TRANSPORT_ROOT}"); fi
  roots+=("${RELEASE_TRANSPORT_ROOT}" "${GENERIC_RELEASE_TRANSPORT_ROOT}" "${LEGACY_RELEASE_TRANSPORT_ROOT}")
  for root in "${roots[@]}"; do
    [[ -n "$root" ]] || continue
    case "$seen" in *"|${root}|"*) continue;; esac
    seen+="${root}|"
    mesh="${root}/AIM-Mesh-v0.15.2-fabric-identity-recovery.zip"
    shared="${root}/aim-os-shared-core-v08.zip"
    mesh_sha="$(payload_sha_or_missing "$mesh")"
    shared_sha="$(payload_sha_or_missing "$shared")"
    report+=" root=${root}[mesh=${mesh_sha},shared=${shared_sha}]"
    if [[ "$mesh_sha" == "$EXPECTED_MESH_PAYLOAD_SHA256" && "$shared_sha" == "$EXPECTED_SHARED_CORE_SHA256" ]]; then
      SELECTED_RELEASE_TRANSPORT_ROOT="$root"
      PAYLOAD="$mesh"
      SHARED_CORE_PAYLOAD="$shared"
      if [[ "$root" != "$RELEASE_TRANSPORT_ROOT" ]]; then
        log "WARNING: revision-scoped release transport is missing/stale; recovered from an exact-hash compatibility transport: $root"
      fi
      return 0
    fi
  done
  fail "No coherent AIM OS ${PACKAGING_REVISION} release payload pair matches this provisioner. Expected mesh=${EXPECTED_MESH_PAYLOAD_SHA256} shared=${EXPECTED_SHARED_CORE_SHA256}. Candidates:${report}. Re-run Install-Windows.ps1 from this extracted release before repair."
}
preflight_release_payloads(){
  command -v sha256sum >/dev/null 2>&1 || fail 'sha256sum is required for AIM OS release payload verification.'
  select_release_payloads
  local mesh_sha shared_sha
  mesh_sha="$(sha256_of "$PAYLOAD")"
  shared_sha="$(sha256_of "$SHARED_CORE_PAYLOAD")"
  [[ "$mesh_sha" == "$EXPECTED_MESH_PAYLOAD_SHA256" ]] || fail "AIM Mesh payload changed after selection (expected $EXPECTED_MESH_PAYLOAD_SHA256, got $mesh_sha at $PAYLOAD)."
  [[ "$shared_sha" == "$EXPECTED_SHARED_CORE_SHA256" ]] || fail "Shared-core payload changed after selection (expected $EXPECTED_SHARED_CORE_SHA256, got $shared_sha at $SHARED_CORE_PAYLOAD)."
  log "AIM_OS_V081_RELEASE_TRANSPORT_OK revision=${PACKAGING_REVISION} root=${SELECTED_RELEASE_TRANSPORT_ROOT} mesh=${mesh_sha} shared_core=${shared_sha}"
}
prepare_sealed_shared_core(){
  [[ -f "$SHARED_CORE_PAYLOAD" ]] || fail "Sealed AIM OS shared-core payload missing: $SHARED_CORE_PAYLOAD"
  local archive_sha helper_sha patcher_sha enrollment_sha
  archive_sha="$(sha256_of "$SHARED_CORE_PAYLOAD")"
  [[ "$archive_sha" == "$EXPECTED_SHARED_CORE_SHA256" ]] || fail "Stale or corrupt shared-core payload detected (expected $EXPECTED_SHARED_CORE_SHA256, got $archive_sha). Re-run Install-Windows.ps1 from this release before repair."
  rm -rf "$SEALED_CORE_ROOT"
  mkdir -p "$SEALED_CORE_ROOT"
  unzip -q -o "$SHARED_CORE_PAYLOAD" -d "$SEALED_CORE_ROOT"
  EXT_ROOT="${SEALED_CORE_ROOT}/aim-os-v05"
  EXT_PATCHER="${EXT_ROOT}/patch-aim-mesh-v05.py"
  STATUS_HELPER_SOURCE="${EXT_ROOT}/bin/aim-os-status"
  ENROLLMENT_PATCHER="${SEALED_CORE_ROOT}/patches/patch-enrollment-http-v8.py"
  [[ -f "$EXT_PATCHER" && -f "${EXT_ROOT}/bin/aim-os-node-helper-v05" && -f "$ENROLLMENT_PATCHER" ]] || fail 'Sealed AIM OS shared-core payload is incomplete.'
  helper_sha="$(sha256_of "${EXT_ROOT}/bin/aim-os-node-helper-v05")"
  patcher_sha="$(sha256_of "$EXT_PATCHER")"
  enrollment_sha="$(sha256_of "$ENROLLMENT_PATCHER")"
  [[ "$helper_sha" == "$EXPECTED_HELPER_SHA256" ]] || fail "Shared-core helper fingerprint mismatch: $helper_sha"
  [[ "$patcher_sha" == "$EXPECTED_PATCHER_SHA256" ]] || fail "Shared-core patcher fingerprint mismatch: $patcher_sha"
  [[ "$enrollment_sha" == "$EXPECTED_ENROLLMENT_PATCHER_SHA256" ]] || fail "Shared-core enrollment patcher fingerprint mismatch: $enrollment_sha"
  log "AIM_OS_V081_SEALED_SHARED_CORE_OK sha256=${archive_sha}"
}

ensure_systemd_sandbox_paths(){
  id aimmesh >/dev/null 2>&1 || fail 'AIM Mesh service account is missing before sandbox-path convergence.'
  install -d -o aimmesh -g aimmesh -m 0750 /var/lib/aim-mesh /var/cache/aim-os
  install -d -o aimmesh -g aimmesh -m 0755 /var/lib/aim-os
  for p in /var/lib/aim-mesh /var/lib/aim-os /var/cache/aim-os; do
    [[ -d "$p" ]] || fail "Required systemd sandbox path was not created: $p"
  done
  log 'AIM_OS_V081_SANDBOX_PATHS_OK state=/var/lib/aim-mesh,/var/lib/aim-os cache=/var/cache/aim-os'
}

enforce_nnp_dropin(){
  local svc="$1" dir="/etc/systemd/system/${1}.d"
  mkdir -p "$dir"
  cat >"$dir/20-aim-os-privileged-broker.conf" <<'EOF'
[Unit]
Requires=aim-os-privileged-broker.service
After=aim-os-privileged-broker.service

[Service]
NoNewPrivileges=true
EOF
}

reconcile_coordinator_systemd(){
  write_systemd_unit /etc/systemd/system/aim-mesh-coordinator.service <<EOF
[Unit]
Description=AIM OS 0.8.1 Symbiotic Coordinator
After=network-online.target aim-os-privileged-broker.service
Wants=network-online.target aim-os-privileged-broker.service

[Service]
Type=simple
User=aimmesh
Group=aimmesh
WorkingDirectory=/opt/aim-mesh
EnvironmentFile=/etc/aim-mesh/aim.env
ExecStart=/opt/aim-mesh/.venv/bin/python -m aim_mesh.coordinator --host 0.0.0.0 --port ${API_PORT}
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ReadWritePaths=/var/lib/aim-mesh /var/lib/aim-os /var/cache/aim-os

[Install]
WantedBy=multi-user.target
EOF
  enforce_nnp_dropin aim-mesh-coordinator.service
  systemctl daemon-reload
}

verify_nnp_sandbox(){
  local svc="$1" label="$2" prop='' pid='' kernel='' active='' result='' exec_status=''
  local expected_nnp=yes expected_kernel=1
  if [[ "$svc" == aim-mesh-agent.service ]]; then expected_nnp=no; expected_kernel=0; fi
  for _ in $(seq 1 25); do
    active="$(SYSTEMD_COLORS=0 SYSTEMD_PAGER=cat systemctl is-active "$svc" 2>/dev/null | tr -d '\r[:space:]' || true)"
    prop="$(SYSTEMD_COLORS=0 SYSTEMD_PAGER=cat systemctl show "$svc" -p NoNewPrivileges --value 2>/dev/null | tr -d '\r[:space:]' || true)"
    pid="$(SYSTEMD_COLORS=0 SYSTEMD_PAGER=cat systemctl show "$svc" -p MainPID --value 2>/dev/null | tr -d '\r[:space:]' || true)"
    kernel=''
    if [[ "$pid" =~ ^[0-9]+$ ]] && [[ "$pid" != 0 ]] && [[ -r "/proc/$pid/status" ]]; then
      kernel="$(awk '$1=="NoNewPrivs:"{print $2; exit}' "/proc/$pid/status" 2>/dev/null || true)"
    fi
    [[ "$active" == active && "$prop" == "$expected_nnp" && "$kernel" == "$expected_kernel" ]] && { log "AIM_OS_V081_NNP_OK service=${svc} systemd=${prop} kernel=${kernel} pid=${pid}"; return 0; }
    sleep 0.2
  done
  result="$(SYSTEMD_COLORS=0 SYSTEMD_PAGER=cat systemctl show "$svc" -p Result --value 2>/dev/null | tr -d '\r[:space:]' || true)"
  exec_status="$(SYSTEMD_COLORS=0 SYSTEMD_PAGER=cat systemctl show "$svc" -p ExecMainStatus --value 2>/dev/null | tr -d '\r[:space:]' || true)"
  echo "ERROR: ${label} sandbox convergence failed: active=${active:-<empty>} result=${result:-<empty>} ExecMainStatus=${exec_status:-<empty>} systemd.NoNewPrivileges=${prop:-<empty>} MainPID=${pid:-<empty>} kernel.NoNewPrivs=${kernel:-<empty>}" >&2
  SYSTEMD_COLORS=0 SYSTEMD_PAGER=cat systemctl cat "$svc" >&2 2>&1 || true
  SYSTEMD_COLORS=0 SYSTEMD_PAGER=cat systemctl show "$svc" -p FragmentPath -p DropInPaths -p NoNewPrivileges -p MainPID -p Result -p ExecMainStatus >&2 2>&1 || true
  SYSTEMD_COLORS=0 SYSTEMD_PAGER=cat systemctl status "$svc" --no-pager -l >&2 2>&1 || true
  [[ -n "$pid" && -r "/proc/$pid/status" ]] && grep '^NoNewPrivs:' "/proc/$pid/status" >&2 || true
  if [[ "$exec_status" == 226 ]]; then
    fail "${label} service failed during systemd namespace setup (status=226/NAMESPACE); verify required ReadWritePaths targets exist."
  fi
  fail "${label} service did not converge to the required active execution profile (NoNewPrivileges=${expected_nnp})."
}

case "$ROLE" in coordinator|worker) ;; *) fail "Unsupported role: ${ROLE:-<missing>}";; esac
[[ -n "$JOIN_KEY" ]] || fail 'Join key is empty.'
[[ -x "$PROVISIONER" ]] || fail "Core provisioner missing: $PROVISIONER"

# Refuse re-enrollment before package, environment, provisioner or service changes,
# and before waiting on an unreachable former/new coordinator.
if [[ "$ROLE" == worker ]] && ! assert_fresh_worker_enrollment; then
  trap - ERR
  exit 2
fi

# Verify payload visibility and integrity before touching the guest package database.
preflight_release_payloads
export DEBIAN_FRONTEND=noninteractive
ensure_host_dependencies
prepare_sealed_shared_core
install_status_helper
python3 "$ENROLLMENT_PATCHER" "$PROVISIONER"
[[ -x /usr/local/sbin/aim-os-apt-get-guard-v10 ]] || fail 'Provisioner package-bootstrap guard helper was not installed.'
grep -q 'AIM_OS_PACKAGE_BOOTSTRAP_GUARD_V10' "$PROVISIONER" || fail 'Legacy core provisioner was not hardened against direct/sudo/absolute apt-get calls.'
log 'Legacy core provisioner package-bootstrap call sites hardened.'
FAST_ARGS=(); case "${RUN_MODE,,}" in fast|true|yes|1) FAST_ARGS+=(--fast);; esac
AUTH_HEADER="$(mktemp /run/aim-os-auth.XXXXXX)"; TMP_TOKEN=""
chmod 0600 "$AUTH_HEADER"
printf '%s\n' "Authorization: Bearer ${JOIN_KEY}" >"$AUTH_HEADER"
cleanup_sensitive_temp(){ rm -f -- "$AUTH_HEADER"; [[ -z "${TMP_TOKEN:-}" ]] || rm -f -- "$TMP_TOKEN"; }
trap cleanup_sensitive_temp EXIT

if [[ "$ROLE" == coordinator ]]; then
  # Network configuration is persistent AIM OS state.  Do not reset a coordinator
  # that was deliberately re-addressed through Control Center back to the Vagrantfile
  # bootstrap address on every repair.  Preserve AIM_ADVERTISE_HOST only when it is
  # still assigned locally; otherwise use the bootstrap address for first install/recovery.
  PERSISTED_COORDINATOR_HOST="$(read_env_key AIM_ADVERTISE_HOST)"
  if [[ -n "$PERSISTED_COORDINATOR_HOST" ]] && ip -4 -o addr show 2>/dev/null | awk '{split($4,a,"/");print a[1]}' | grep -Fxq -- "$PERSISTED_COORDINATOR_HOST"; then
    COORDINATOR_HOST="$PERSISTED_COORDINATOR_HOST"
    log "Preserving configured coordinator address across repair: ${COORDINATOR_HOST}"
  fi
  log 'Provisioning AIM Mesh v0.15.2 coordinator core...'
  run_core_provisioner --mode coordinator --key "$JOIN_KEY" --payload "$PAYLOAD" "${FAST_ARGS[@]}"
  [[ "$(/opt/aim-mesh/.venv/bin/python -c 'import aim_mesh;print(aim_mesh.__version__)')" == 0.15.2 ]] || fail 'AIM Mesh v0.15.2 was not installed.'
  ensure_systemd_sandbox_paths

  log 'Configuring AIM OS 0.8.1 Cluster Coordinator / broker-storage plane...'
  set_env_key AIM_OS_DEPLOYMENT windows-vm
  set_env_key AIM_OS_ROLE coordinator
  set_env_key AIM_OS_MODE cluster
  set_env_key AIM_ADVERTISE_HOST "$COORDINATOR_HOST"
  set_env_key AIM_COORDINATOR_URL "http://${COORDINATOR_HOST}:${API_PORT}"
  set_env_key AIM_COORDINATOR_PORT "$API_PORT"
  set_env_key AIM_ADMIN_KEY "$JOIN_KEY"
  set_env_key AIM_CLUSTER_KEY "$JOIN_KEY"
  # The client API key is administrator-rotatable at runtime.  Provision/repair must
  # not silently replace a persisted custom value on every convergence pass.
  if ! grep -q '^AIM_INTERFACE_KEY=.' /etc/aim-mesh/aim.env 2>/dev/null; then
    set_env_key AIM_INTERFACE_KEY "${JOIN_KEY}-interface"
  fi
  set_env_key AIM_AUTO_MODEL 0
  set_env_key AIM_RESOURCE_INTELLIGENCE 1
  set_env_key AIM_MEMBER_OFFLINE_SECONDS 30
  set_env_key AIM_MEMBER_STALE_SECONDS 86400
  set_env_key AIM_SECURE_FABRIC 1
  set_env_key AIM_FABRIC_MTLS 1
  set_env_key AIM_FABRIC_LEASE_REQUIRED 1
  set_env_key AIM_SECURE_MULTIWORKER 0
  set_env_key AIM_ALLOW_UNSAFE_LLAMA_RPC 0
  set_env_key AIM_HA_ENABLED 0
  set_env_key AIM_HA_AUTO_FAILOVER 0
  set_env_key AIM_HA_REQUIRE_REPLICA 1
  set_env_key AIM_FABRIC_INTERFACES eth1
  python3 "$EXT_PATCHER" --role coordinator --source-root "$EXT_ROOT"

  log 'Orchestrator model library is daemonless; local inference services are prohibited.'

  # Cluster coordinator never executes inference. Reassert this at the end of every provision.
  /usr/local/sbin/aim-os-node-helper-v05 unit convert coordinator >/dev/null
  # v16 makes the root provisioner the final systemd authority. This closes an
  # upgrade gap where a stale shared extension could leave a pre-0.8.1 base unit
  # and an old broker-only drop-in behind even though the host provisioner was new.
  reconcile_coordinator_systemd
  # AIM Mesh fabric private material is service-owned and must remain unreadable to
  # the interactive Vagrant account. Normalize ownership before restart so an
  # older root-owned key cannot prevent the service from loading its identity.
  if [[ -d /var/lib/aim-mesh/fabric ]]; then
    chown -R aimmesh:aimmesh /var/lib/aim-mesh/fabric
    find /var/lib/aim-mesh/fabric -type d -exec chmod 700 {} +
    find /var/lib/aim-mesh/fabric -type f -name '*ed25519.pem' -exec chmod 600 {} +
  fi
  systemctl reset-failed aim-mesh-coordinator.service 2>/dev/null || true
  systemctl restart aim-mesh-coordinator.service
  /usr/local/sbin/aim-os-node-helper-v05 extensions install-gateway
  verify_nnp_sandbox aim-mesh-coordinator.service Coordinator
  wait_for_tcp 127.0.0.1 "$API_PORT" 60 || fail 'Coordinator did not restart.'
  CONTROL_OK=0
  for i in $(seq 1 30); do
    if curl -fsS "http://127.0.0.1:${API_PORT}/control" >/dev/null 2>&1 && \
       curl -fsS "http://127.0.0.1:${API_PORT}/aim/v07/fabric/status" -H "@$AUTH_HEADER" >/dev/null 2>&1; then
      CONTROL_OK=1; break
    fi
    sleep 1
  done
  [[ "$CONTROL_OK" == 1 ]] || fail 'Coordinator TCP port opened, but AIM OS control/fabric APIs did not become healthy.'
  /opt/aim-mesh/.venv/bin/python /usr/local/lib/aim-os/enrollment_setup_hf19.py orchestrator --start
  systemctl start --no-block aim-os-hardware-converger.service 2>/dev/null || true
  log 'AIM_OS_V081_COORDINATOR_OK'
  exit 0
fi

# Repair-AIMOS writes the coordinator's currently configured advertise address into
# the revision-scoped transport after coordinator convergence.  This keeps worker
# reprovisioning functional after an administrator changes the coordinator IP.
COORDINATOR_HOST_FILE="${SELECTED_RELEASE_TRANSPORT_ROOT}/coordinator-host.txt"
if [[ -f "$COORDINATOR_HOST_FILE" ]]; then
  CANDIDATE_COORDINATOR_HOST="$(tr -d '\r\n[:space:]' <"$COORDINATOR_HOST_FILE" 2>/dev/null || true)"
  if python3 - "$CANDIDATE_COORDINATOR_HOST" <<'PYHOST' >/dev/null 2>&1
import ipaddress,sys
x=ipaddress.ip_address(sys.argv[1]); assert x.version==4 and not x.is_loopback and not x.is_link_local
PYHOST
  then
    COORDINATOR_HOST="$CANDIDATE_COORDINATOR_HOST"
    log "Using current coordinator address staged by repair: ${COORDINATOR_HOST}"
  else
    fail "Invalid current coordinator address in ${COORDINATOR_HOST_FILE}: ${CANDIDATE_COORDINATOR_HOST}"
  fi
fi
wait_for_tcp "$COORDINATOR_HOST" "$API_PORT" 90 || fail "Coordinator unavailable at ${COORDINATOR_HOST}:${API_PORT}."
NODE_NAME="$(hostname -s)"
log 'Provisioning AIM Mesh v0.15.2 worker core...'
run_core_provisioner --mode worker --coordinator "$COORDINATOR_HOST" --key "$JOIN_KEY" --name "$NODE_NAME" --payload "$PAYLOAD" "${FAST_ARGS[@]}"
[[ "$(/opt/aim-mesh/.venv/bin/python -c 'import aim_mesh;print(aim_mesh.__version__)')" == 0.15.2 ]] || fail 'AIM Mesh v0.15.2 was not installed on worker.'
ensure_systemd_sandbox_paths

ADVERTISE="$(route_source_ip "$COORDINATOR_HOST")"
[[ -n "$ADVERTISE" ]] || fail 'Could not derive worker private/fabric address.'
case "$ADVERTISE" in 127.*|169.254.*|10.0.2.15) fail "Unsafe worker advertise address selected: $ADVERTISE";; esac

log 'Configuring AIM OS 0.8.1 Worker compute plane...'
set_env_key AIM_OS_DEPLOYMENT windows-vm
set_env_key AIM_OS_ROLE worker
set_env_key AIM_OS_MODE cluster
set_env_key AIM_COORDINATOR_URL "http://${COORDINATOR_HOST}:${API_PORT}"
set_env_key AIM_CLUSTER_KEY "$JOIN_KEY"
set_env_key AIM_ADVERTISE_HOST "$ADVERTISE"
set_env_key AIM_COMPUTE_BIND "$ADVERTISE"
set_env_key AIM_COMPUTE_RPC_PORT 50052
set_env_key AIM_AUTO_MODEL 0
set_env_key AIM_MEMBER_OFFLINE_SECONDS 30
set_env_key AIM_MEMBER_STALE_SECONDS 86400
set_env_key AIM_SECURE_FABRIC 1
set_env_key AIM_FABRIC_MTLS 1
set_env_key AIM_FABRIC_LEASE_REQUIRED 1
set_env_key AIM_SECURE_MULTIWORKER 0
set_env_key AIM_ALLOW_UNSAFE_LLAMA_RPC 0
set_env_key AIM_HA_ENABLED 0
set_env_key AIM_HA_AUTO_FAILOVER 0
set_env_key AIM_HA_REQUIRE_REPLICA 1
set_env_key AIM_FABRIC_INTERFACES eth1
python3 "$EXT_PATCHER" --role worker --source-root "$EXT_ROOT"
/usr/local/sbin/aim-os-node-helper-v05 extensions install-worker-tools
/usr/local/sbin/aim-os-node-helper-v05 worker sanitize
log 'Converging AIM-managed worker execution backend (reuse/relink first; pinned transactional build only if required)...'
/usr/local/sbin/aim-os-node-helper-v05 compute install llama_worker

log 'Issuing short-lived enrollment token for AIM Fabric mTLS identity...'
TMP_TOKEN="$(mktemp)"
HTTP="$(curl -sS -o "$TMP_TOKEN" -w '%{http_code}' -X POST "http://${COORDINATOR_HOST}:${API_PORT}/aim/v1/enrollment-tokens" -H "@$AUTH_HEADER" -H 'Content-Type: application/json' -d '{"ttl_seconds":1800}')"
[[ "$HTTP" =~ ^2 ]] || { cat "$TMP_TOKEN" >&2; fail "Coordinator enrollment-token request failed HTTP ${HTTP}."; }
TOKEN="$(python3 - "$TMP_TOKEN" <<'PY'
import json,sys
print(json.load(open(sys.argv[1],encoding='utf-8'))['token'])
PY
)"
rm -f "$TMP_TOKEN"; TMP_TOKEN=""

systemctl stop aim-mesh-agent.service 2>/dev/null || true
BOOT="$(fabric_bootstrap_secure "http://${COORDINATOR_HOST}:${API_PORT}" "$TOKEN" "$NODE_NAME" "$ADVERTISE")"; TOKEN=""
NODE_ID="$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read())["node_id"])' <<<"$BOOT")"
[[ -n "$NODE_ID" ]] || fail 'Fabric bootstrap did not return node_id.'
for f in device.crt device-ed25519.pem cluster-ca.crt lease-signing-public.pem; do [[ -f "/var/lib/aim-mesh/fabric/$f" ]] || fail "Fabric credential missing: $f"; done
set_env_key AIM_SSL_CERTFILE /var/lib/aim-mesh/fabric/device.crt
set_env_key AIM_SSL_KEYFILE /var/lib/aim-mesh/fabric/device-ed25519.pem
set_env_key AIM_SSL_CA_CERTS /var/lib/aim-mesh/fabric/cluster-ca.crt
set_env_key AIM_SSL_CERT_REQS 2

write_systemd_unit /etc/systemd/system/aim-mesh-agent.service <<EOF
[Unit]
Description=AIM OS 0.8.1 Symbiotic Secure Compute Worker
After=network-online.target aim-os-privileged-broker.service
Wants=network-online.target aim-os-privileged-broker.service

[Service]
Type=simple
User=aimmesh
Group=aimmesh
WorkingDirectory=/opt/aim-mesh
EnvironmentFile=/etc/aim-mesh/aim.env
ExecStart=/opt/aim-mesh/.venv/bin/python -m aim_mesh.agent --name ${NODE_NAME} --coordinator http://${COORDINATOR_HOST}:${API_PORT} --host 0.0.0.0 --port ${AGENT_PORT} --advertise-host ${ADVERTISE} --label role=worker --ssl-certfile /var/lib/aim-mesh/fabric/device.crt --ssl-keyfile /var/lib/aim-mesh/fabric/device-ed25519.pem --ssl-ca-certs /var/lib/aim-mesh/fabric/cluster-ca.crt --ssl-cert-reqs 2
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ReadWritePaths=/var/lib/aim-mesh /var/lib/aim-os /var/cache/aim-os

[Install]
WantedBy=multi-user.target
EOF
enforce_nnp_dropin aim-mesh-agent.service
systemctl daemon-reload
systemctl enable --now aim-mesh-agent.service
systemctl restart aim-mesh-agent.service
verify_nnp_sandbox aim-mesh-agent.service Worker
wait_for_tcp 127.0.0.1 "$AGENT_PORT" 60 || fail 'Worker mTLS agent did not start.'

LOCAL_ARGS=(--cacert /var/lib/aim-mesh/fabric/cluster-ca.crt --cert /var/lib/aim-mesh/fabric/device.crt --key /var/lib/aim-mesh/fabric/device-ed25519.pem -H "@$AUTH_HEADER")
for i in $(seq 1 60); do curl -fsS "https://127.0.0.1:${AGENT_PORT}/aim/v05/node/status" "${LOCAL_ARGS[@]}" >/dev/null 2>&1 && break; sleep 1; done
curl -fsS "https://127.0.0.1:${AGENT_PORT}/aim/v05/node/status" "${LOCAL_ARGS[@]}" >/dev/null || fail 'Worker node-control mTLS validation failed.'

log 'Waiting for secure worker registration, then explicitly approving membership...'
MEMBER_SEEN=0
for i in $(seq 1 90); do
  if curl -fsS "http://${COORDINATOR_HOST}:${API_PORT}/aim/v1/fabric/membership" -H "@$AUTH_HEADER" | python3 -c 'import json,sys; nid=sys.argv[1]; x=json.load(sys.stdin); rows=x.get("members",x if isinstance(x,list) else []); raise SystemExit(0 if any(str(r.get("node_id"))==nid for r in rows) else 1)' "$NODE_ID"; then MEMBER_SEEN=1; break; fi
  sleep 1
done
[[ "$MEMBER_SEEN" == 1 ]] || fail "Worker fabric identity ${NODE_ID} did not appear in coordinator membership before approval timeout."
curl -fsS -X POST "http://${COORDINATOR_HOST}:${API_PORT}/aim/v1/fabric/membership/${NODE_ID}/approve" -H "@$AUTH_HEADER" -H 'Content-Type: application/json' -d '{"source":"windows-vm-explicit-install"}' >/dev/null
curl -fsS -X POST "http://${COORDINATOR_HOST}:${API_PORT}/aim/v06/cluster/reconcile" -H "@$AUTH_HEADER" -H 'Content-Type: application/json' -d '{}' >/dev/null || true

NODE_REGISTERED=0
for i in $(seq 1 90); do
  if curl -fsS "http://${COORDINATOR_HOST}:${API_PORT}/aim/v1/nodes" -H "@$AUTH_HEADER" | python3 -c 'import json,sys; nid=sys.argv[1]; expected=sys.argv[2]; rows=json.load(sys.stdin); r=next((x for x in rows if str(x.get("node_id"))==nid),{}); raise SystemExit(0 if r.get("fabric_endpoint")==expected else 1)' "$NODE_ID" "https://${ADVERTISE}:${AGENT_PORT}"; then NODE_REGISTERED=1; break; fi
  sleep 1
done
[[ "$NODE_REGISTERED" == 1 ]] || fail "Worker ${NODE_ID} did not converge to expected mTLS fabric endpoint https://${ADVERTISE}:${AGENT_PORT}."

command -v aim-os-status >/dev/null
/opt/aim-mesh/.venv/bin/python /usr/local/lib/aim-os/enrollment_setup_hf19.py collaborator --start
systemctl start --no-block aim-os-hardware-converger.service 2>/dev/null || true
log "AIM_OS_V081_WORKER_OK node_id=${NODE_ID} fabric=https://${ADVERTISE}:${AGENT_PORT}"
