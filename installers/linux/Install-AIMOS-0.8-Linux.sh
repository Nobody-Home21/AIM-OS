#!/usr/bin/env bash
set -Eeuo pipefail
trap 'rc=$?; echo "AIM OS 0.8 Linux install failed at line ${LINENO}: ${BASH_COMMAND}" >&2; exit $rc' ERR

ROLE=""; SOURCE=""; COORDINATOR=""; JOIN_KEY=""; ADMIN_KEY=""; CLUSTER_KEY=""; INTERFACE_KEY=""; JOIN_KEY_FILE=""; ADMIN_KEY_FILE=""; CLUSTER_KEY_FILE=""; INTERFACE_KEY_FILE=""; NODE_NAME="$(hostname -s)"; ADVERTISE_HOST=""; STACK_INTERFACES=""; PORT=7800; AGENT_PORT=7811; CONFIGURE_FIREWALL=0; ALLOW_DEVELOPMENT_MESH_SOURCE=0
JOIN_HEADER_FILE=""; CLUSTER_HEADER_FILE=""; ENROLLMENT_FILE=""
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"; ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"; PAYLOAD="$ROOT/payload/AIM-Mesh-v0.15.2-fabric-identity-recovery.zip"
if [[ ! -f "$PAYLOAD" && -f "$SCRIPT_DIR/payload/AIM-Mesh-v0.15.2-fabric-identity-recovery.zip" ]]; then PAYLOAD="$SCRIPT_DIR/payload/AIM-Mesh-v0.15.2-fabric-identity-recovery.zip"; fi
SEALED_CORE="$SCRIPT_DIR/payload/aim-os-shared-core-v08.tar.gz"
EXPECTED_MESH_PAYLOAD_SHA256="f17726bd7d07d93f812c228b9e429e0bc7e265aa9cec14b8330465ab8efced4a"
<<<<<<< Updated upstream
EXPECTED_SHARED_CORE_SHA256="3d8984c851c33ab73255083a3c6d6ce266bdc1c29a950fa7c4dc9c7780b849e4"
EXPECTED_HELPER_SHA256="e502b09a32bdfa4ec732f277b234a5d32c3ec5095094a6148a43999e8cb3c5a6"
=======
EXPECTED_SHARED_CORE_SHA256="2d38e15909e973b61a50f816a5285464af32f5738a535cebc998b7fd7b1611ae"
EXPECTED_HELPER_SHA256="6e290349f5ba7e1de050ff5731c0fd70b7ada8da1e14acc67069f3fc23bd4f22"
>>>>>>> Stashed changes
EXPECTED_PATCHER_SHA256="91be8d4698a7849dfe0585b82c3a205f1cf92b09702f68212eb40de8ce0e6202"
EXPECTED_ENROLLMENT_PATCHER_SHA256="948f506ddfb3aaf5882ef4a9329958d1e86d2e350923b057db5321a735d30e8f"

# The sealed archive is the authoritative privileged/runtime source for release
# installs. Verify it before extraction so an altered tarball is never unpacked as
# root merely because a loose development tree happens to be absent.
command -v sha256sum >/dev/null 2>&1 || { echo 'sha256sum is required before AIM OS release extraction.' >&2; exit 1; }
command -v tar >/dev/null 2>&1 || { echo 'tar is required before AIM OS release extraction.' >&2; exit 1; }
[[ -f "$SEALED_CORE" ]] || { echo "Sealed AIM OS Linux shared core missing: $SEALED_CORE" >&2; exit 1; }
EARLY_SHARED_SHA="$(sha256sum "$SEALED_CORE" | awk '{print $1}')"
[[ "$EARLY_SHARED_SHA" == "$EXPECTED_SHARED_CORE_SHA256" ]] || { echo "Sealed AIM OS Linux shared core integrity mismatch before extraction: expected=$EXPECTED_SHARED_CORE_SHA256 actual=$EARLY_SHARED_SHA" >&2; exit 1; }
TMP_CORE="$(mktemp -d)"
cleanup(){ rm -rf "${TMP_CORE:-}"; rm -f "${JOIN_HEADER_FILE:-}" "${CLUSTER_HEADER_FILE:-}"; }
trap cleanup EXIT
tar -xzf "$SEALED_CORE" -C "$TMP_CORE"
EXT="$TMP_CORE/aim-os-v05"; PATCHES="$TMP_CORE/patches"
[[ -d "$EXT" && -d "$PATCHES" ]] || { echo 'Sealed AIM OS shared core has an invalid layout.' >&2; exit 1; }

usage(){ cat <<'EOF'
AIM OS 0.8.1 Commercial Symbiotic Fabric
  One universal package; choose an explicit role:
    sudo ./Install-AIMOS-0.8-Linux.sh --role orchestrator
    sudo ./Install-AIMOS-0.8-Linux.sh --role collaborator [--enrollment-file /root/aim-enrollment.json]
  Cluster coordinator (broker/storage only):
    sudo ./Install-AIMOS-0.8-Linux.sh --role coordinator
  Worker:
    sudo ./Install-AIMOS-0.8-Linux.sh --role collaborator --enrollment-file /root/aim-enrollment.json
Options:
  --enrollment-file FILE       Pinned, expiring enrollment package exported by the Orchestrator
  --aim-mesh-source ZIP        Use the canonical AIM Mesh 0.15.2 archive from another path
  --allow-development-mesh-source
                               Permit a non-canonical DIR/ZIP only when its release manifest
                               satisfies the AIM OS 0.8.1 compatibility contract
  --join-key-file FILE         Read worker coordinator-admin credential from a private file
  --admin-key-file FILE        Read coordinator admin credential from a private file
  --cluster-key-file FILE      Read cluster credential from a private file
  --interface-key-file FILE    Read interface credential from a private file
                               Secret files must be regular, non-symlink files with no group/other permissions.
  --stack-interface IFACE[,IFACE...]  Mark IP-capable AIM stack interfaces as highest-priority fabric links
  --advertise-host IP         Override route-derived worker/control address
  --configure-firewall        Explicitly add required inbound rules with UFW/firewalld
                              (default: leave host firewall policy unchanged)
EOF
}
while [[ $# -gt 0 ]]; do case "$1" in
  --role) ROLE="$2";shift 2;; --enrollment-file) ENROLLMENT_FILE="$2";shift 2;; --aim-mesh-source) SOURCE="$2";shift 2;; --coordinator) COORDINATOR="$2";shift 2;;
  --join-key) JOIN_KEY="$2";shift 2;; --admin-key) ADMIN_KEY="$2";shift 2;; --cluster-key) CLUSTER_KEY="$2";shift 2;; --interface-key) INTERFACE_KEY="$2";shift 2;;
  --join-key-file) JOIN_KEY_FILE="$2";shift 2;; --admin-key-file) ADMIN_KEY_FILE="$2";shift 2;; --cluster-key-file) CLUSTER_KEY_FILE="$2";shift 2;; --interface-key-file) INTERFACE_KEY_FILE="$2";shift 2;;
  --name) NODE_NAME="$2";shift 2;; --advertise-host) ADVERTISE_HOST="$2";shift 2;; --stack-interface) STACK_INTERFACES="$2";shift 2;;
  --configure-firewall) CONFIGURE_FIREWALL=1;shift;;
  --allow-development-mesh-source) ALLOW_DEVELOPMENT_MESH_SOURCE=1;shift;;
  --port) PORT="$2";shift 2;; --agent-port) AGENT_PORT="$2";shift 2;; -h|--help) usage;exit 0;; *) echo "Unknown option: $1" >&2;usage;exit 2;; esac; done
[[ ${EUID:-$(id -u)} -eq 0 ]] || { echo 'Run with sudo.' >&2; exit 1; }
case "$ROLE" in orchestrator|master|coordinator) ROLE=coordinator;;collaborator|slave|worker) ROLE=worker;;*) usage;exit 2;;esac
command -v systemctl >/dev/null || { echo 'systemd is required.' >&2; exit 1; }

log(){ printf '\n==> %s\n' "$*"; }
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
read_secret_file(){
  local label="$1" path="$2" value=""
  local -a lines=()
  [[ -n "$path" ]] || { echo "$label file path is empty." >&2; exit 2; }
  python3 - "$path" "$label" <<'PYSEC' || exit 2
import os,stat,sys
path,label=sys.argv[1],sys.argv[2]
try:
    st=os.lstat(path)
except OSError as exc:
    raise SystemExit(f'{label} file is not accessible: {exc}')
if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
    raise SystemExit(f'{label} file must be a regular non-symlink file')
if st.st_mode & 0o077:
    raise SystemExit(f'{label} file must not grant any group/other permissions (recommended mode 0600)')
if st.st_size > 4096:
    raise SystemExit(f'{label} file is unexpectedly large')
PYSEC
  mapfile -t lines <"$path"
  [[ ${#lines[@]} -eq 1 ]] || { echo "$label file must contain exactly one credential line." >&2; exit 2; }
  value="${lines[0]}"
  validate_secret "$label" "$value"
  [[ -n "$value" ]] || { echo "$label file contains an empty credential." >&2; exit 2; }
  printf '%s' "$value"
}
resolve_secret_input(){
  local label="$1" direct="$2" file="$3"
  [[ -z "$direct" || -z "$file" ]] || { echo "$label and ${label}-file are mutually exclusive." >&2; exit 2; }
  if [[ -n "$file" ]]; then read_secret_file "$label" "$file"; else printf '%s' "$direct"; fi
}
make_bearer_header(){
  local token="$1" f
  f="$(mktemp /run/aim-os-auth.XXXXXX)"
  chmod 0600 "$f"
  printf 'Authorization: Bearer %s\n' "$token" >"$f"
  printf '%s' "$f"
}
fabric_bootstrap_secure(){
  local coordinator="$1" token="$2" name="$3" advertise="$4" token_file wrapper out rc=0
  [[ -n "$token" ]] || { echo 'Fabric bootstrap token is empty.' >&2; return 2; }
  token_file="$(mktemp /var/lib/aim-mesh/.fabric-enroll-XXXXXX.token)"
  printf '%s' "$token" >"$token_file"
  chown aimmesh:aimmesh "$token_file"; chmod 0600 "$token_file"
  wrapper="import sys; from pathlib import Path; a=sys.argv[1:]; token=Path(a[0]).read_text(encoding='utf-8').strip(); sys.argv=['fabric_bootstrap','--coordinator',a[1],'--token',token,'--name',a[2],'--advertise-host',a[3],'--advertise-host','127.0.0.1']; from aim_mesh.fabric_bootstrap import main; main()"
  if out="$(runuser -u aimmesh -- env AIM_MESH_STATE_DIR=/var/lib/aim-mesh /opt/aim-mesh/.venv/bin/python -c "$wrapper" "$token_file" "$coordinator" "$name" "$advertise")"; then rc=0; else rc=$?; fi
  rm -f "$token_file"
  [[ "$rc" == 0 ]] || return "$rc"
  printf '%s' "$out"
}
validate_env_value(){ local n="$1" v="$2"; [[ "$v" != *$'\n'* && "$v" != *$'\r'* ]] || { echo "$n may not contain CR/LF characters." >&2; exit 2; }; }
validate_secret(){ local n="$1" v="$2"; [[ -z "$v" ]] && return 0; validate_env_value "$n" "$v"; [[ ${#v} -le 512 && "$v" != *[[:space:]]* && "$v" =~ ^[A-Za-z0-9._~+/=:@%-]+$ ]] || { echo "$n must be a safe single-token credential of at most 512 characters." >&2; exit 2; }; }
validate_inputs(){
  if [[ "$ROLE" == worker && ( -n "$JOIN_KEY" || -n "$JOIN_KEY_FILE" || -n "$CLUSTER_KEY" || -n "$CLUSTER_KEY_FILE" ) ]]; then
    echo 'Collaborators use --enrollment-file; administrator-key worker bootstrap is no longer supported.' >&2;exit 2
  fi
  [[ "$PORT" =~ ^[0-9]+$ && "$AGENT_PORT" =~ ^[0-9]+$ ]] || { echo 'Ports must be numeric.' >&2; exit 2; }
  (( PORT >= 1024 && PORT <= 65535 && AGENT_PORT >= 1024 && AGENT_PORT <= 65535 )) || { echo 'Ports must be between 1024 and 65535.' >&2; exit 2; }
  [[ "$NODE_NAME" =~ ^[A-Za-z0-9._-]{1,64}$ ]] || { echo 'Node name must use 1-64 letters, digits, dot, underscore, or hyphen.' >&2; exit 2; }
  [[ -z "$STACK_INTERFACES" || "$STACK_INTERFACES" =~ ^[A-Za-z0-9_.:-]+(,[A-Za-z0-9_.:-]+)*$ ]] || { echo 'Invalid --stack-interface list.' >&2; exit 2; }
  [[ -z "$JOIN_KEY" || -z "$JOIN_KEY_FILE" ]] || { echo '--join-key and --join-key-file are mutually exclusive.' >&2; exit 2; }
  [[ -z "$ADMIN_KEY" || -z "$ADMIN_KEY_FILE" ]] || { echo '--admin-key and --admin-key-file are mutually exclusive.' >&2; exit 2; }
  [[ -z "$CLUSTER_KEY" || -z "$CLUSTER_KEY_FILE" ]] || { echo '--cluster-key and --cluster-key-file are mutually exclusive.' >&2; exit 2; }
  [[ -z "$INTERFACE_KEY" || -z "$INTERFACE_KEY_FILE" ]] || { echo '--interface-key and --interface-key-file are mutually exclusive.' >&2; exit 2; }
  validate_secret '--join-key' "$JOIN_KEY"; validate_secret '--admin-key' "$ADMIN_KEY"; validate_secret '--cluster-key' "$CLUSTER_KEY"; validate_secret '--interface-key' "$INTERFACE_KEY"
  if [[ -n "$ADVERTISE_HOST" && $(command -v python3 2>/dev/null || true) ]]; then
    python3 - "$ADVERTISE_HOST" <<'PY' || { echo 'Invalid or unsafe --advertise-host IP address.' >&2; exit 2; }
import ipaddress,sys
ipaddress.ip_address(sys.argv[1])
PY
  fi
}
set_env(){
  local k="$1" v="$2" f=/etc/aim-mesh/aim.env tmp found=0 line
  [[ "$k" =~ ^[A-Z0-9_]+$ ]] || { echo "Unsafe environment key: $k" >&2; exit 2; }
  validate_env_value "$k" "$v"
  install -d -m 0755 /etc/aim-mesh
  tmp="$(mktemp /etc/aim-mesh/.aim.env.XXXXXX)"
  chmod 0600 "$tmp"
  if [[ -f "$f" ]]; then
    while IFS= read -r line || [[ -n "$line" ]]; do
      if [[ "$line" == "$k="* ]]; then
        printf '%s=%s\n' "$k" "$v" >>"$tmp"; found=1
      else
        printf '%s\n' "$line" >>"$tmp"
      fi
    done <"$f"
  fi
  [[ "$found" == 1 ]] || printf '%s=%s\n' "$k" "$v" >>"$tmp"
  chown root:aimmesh "$tmp"; chmod 0640 "$tmp"
  mv -f "$tmp" "$f"
}
sha256_of(){ sha256sum "$1" | awk '{print $1}'; }
assert_release_hash(){ local label="$1" path="$2" expected="$3" actual; [[ -f "$path" ]] || { echo "AIM OS release artifact missing: $label ($path)" >&2; exit 1; }; actual="$(sha256_of "$path")"; [[ "$actual" == "$expected" ]] || { echo "AIM OS release integrity mismatch for $label: expected=$expected actual=$actual path=$path" >&2; exit 1; }; printf '  verified %-28s %s\n' "$label" "$actual"; }
verify_release_integrity(){
  command -v sha256sum >/dev/null 2>&1 || { echo 'sha256sum is required before AIM OS can modify the host.' >&2; exit 1; }
  log 'Validating AIM OS 0.8.1 release package integrity'
  if [[ -z "$SOURCE" ]]; then
    assert_release_hash 'AIM Mesh v0.15.2 canonical payload' "$PAYLOAD" "$EXPECTED_MESH_PAYLOAD_SHA256"
  elif [[ "$ALLOW_DEVELOPMENT_MESH_SOURCE" == 1 ]]; then
    echo '  DEVELOPMENT OVERRIDE: canonical Mesh SHA-256 gate disabled; compatibility manifest validation remains mandatory.'
  else
    [[ -f "$SOURCE" ]] || { echo '--aim-mesh-source must reference the canonical 0.15.2 ZIP unless --allow-development-mesh-source is explicitly supplied.' >&2; exit 1; }
    assert_release_hash 'AIM Mesh v0.15.2 canonical source override' "$SOURCE" "$EXPECTED_MESH_PAYLOAD_SHA256"
  fi
  assert_release_hash 'sealed Linux shared core' "$SEALED_CORE" "$EXPECTED_SHARED_CORE_SHA256"
  assert_release_hash 'privileged helper' "$EXT/bin/aim-os-node-helper-v05" "$EXPECTED_HELPER_SHA256"
  assert_release_hash 'AIM Mesh extension patcher' "$EXT/patch-aim-mesh-v05.py" "$EXPECTED_PATCHER_SHA256"
  assert_release_hash 'enrollment patcher' "$PATCHES/patch-enrollment-http-v8.py" "$EXPECTED_ENROLLMENT_PATCHER_SHA256"
}
debian_prereqs_ready(){ command -v dpkg-query >/dev/null 2>&1 || return 1; local p s; for p in python3 python3-venv python3-pip curl ca-certificates unzip sudo iproute2 openssl util-linux; do s="$(dpkg-query -W -f='${db:Status-Abbrev}' "$p" 2>/dev/null || true)"; [[ "$s" == "ii " ]] || return 1; done; }
prereqs_ready(){ command -v python3 >/dev/null 2>&1 && command -v pip3 >/dev/null 2>&1 && command -v curl >/dev/null 2>&1 && command -v unzip >/dev/null 2>&1 && command -v sudo >/dev/null 2>&1 && command -v ip >/dev/null 2>&1 && command -v openssl >/dev/null 2>&1 && command -v runuser >/dev/null 2>&1 && command -v setpriv >/dev/null 2>&1 && [[ -r /etc/ssl/certs/ca-certificates.crt ]] || return 1; if command -v apt-get >/dev/null 2>&1; then debian_prereqs_ready || return 1; fi; return 0; }
install_prereqs(){ if prereqs_ready; then echo 'AIM OS prerequisites already installed; skipping package-manager bootstrap.'; return 0; fi; if command -v apt-get >/dev/null; then export DEBIAN_FRONTEND=noninteractive; apt-get update; apt-get install -y python3 python3-venv python3-pip curl ca-certificates unzip sudo iproute2 openssl util-linux; if [[ -e /dev/tpmrm0 || -e /dev/tpm0 ]]; then apt-get install -y tpm2-tools || true; fi; elif command -v dnf >/dev/null; then dnf install -y python3 python3-pip curl ca-certificates unzip sudo iproute openssl util-linux; else echo 'Certified installer currently supports Debian/Ubuntu and dnf-based Linux.' >&2; exit 1; fi; }
ensure_user(){ id aimmesh >/dev/null 2>&1 || useradd --system --home-dir /var/lib/aim-mesh --create-home --shell /usr/sbin/nologin aimmesh; install -d -o aimmesh -g aimmesh -m 0750 /var/lib/aim-mesh /var/cache/aim-os; install -d -o aimmesh -g aimmesh -m 0755 /var/lib/aim-os; install -d -m 0755 /opt/aim-mesh /etc/aim-mesh; }
normalize_url(){ python3 - "$1" "$PORT" <<'PY'
import ipaddress,re,sys,urllib.parse
u=sys.argv[1]; default_port=int(sys.argv[2]); u=u if '://' in u else 'http://'+u; p=urllib.parse.urlsplit(u)
if p.scheme not in {'http','https'} or not p.hostname or p.username or p.password or p.query or p.fragment or p.path not in {'','/'}:
    raise SystemExit('invalid coordinator URL')
host=p.hostname
try:
    ipaddress.ip_address(host)
except ValueError:
    if len(host) > 253 or any(not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?', label) for label in host.rstrip('.').split('.')):
        raise SystemExit('invalid coordinator hostname')
try:
    port=p.port or default_port
except ValueError:
    raise SystemExit('invalid coordinator port')
if not (1 <= int(port) <= 65535):
    raise SystemExit('invalid coordinator port')
host=f'[{host}]' if ':' in host else host
print(f'{p.scheme}://{host}:{port}')
PY
}
route_ip(){ python3 - "$1" <<'PY'
import socket,subprocess,sys,urllib.parse
u=sys.argv[1]; u=u if '://' in u else 'http://'+u; host=urllib.parse.urlsplit(u).hostname
for info in socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM):
    addr=info[4][0]
    p=subprocess.run(['ip','-4','route','get',addr],capture_output=True,text=True)
    if p.returncode == 0:
        words=p.stdout.split()
        if 'src' in words:
            print(words[words.index('src')+1]); raise SystemExit(0)
raise SystemExit(1)
PY
}
local_advertise_ip(){
  local ipaddr=''
  if command -v hostname >/dev/null 2>&1; then ipaddr="$(hostname -I 2>/dev/null | tr ' ' '\n' | grep -E '^([0-9]{1,3}\.){3}[0-9]{1,3}$' | head -n1 || true)"; fi
  if [[ -z "$ipaddr" ]]; then ipaddr="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++)if($i=="src"){print $(i+1);exit}}')"; fi
  printf '%s' "$ipaddr"
}
url_host(){ local h="$1"; if [[ "$h" == *:* ]]; then printf '[%s]' "$h"; else printf '%s' "$h"; fi; }
mesh_version(){ /opt/aim-mesh/.venv/bin/python -c 'import aim_mesh;print(getattr(aim_mesh,"__version__","0"))' 2>/dev/null || true; }
validate_mesh_source_contract(){
  local src="$1"
  python3 - "$src" <<'PYMESH'
import hashlib, json, os, re, stat, sys, zipfile
from pathlib import Path, PurePosixPath
src=sys.argv[1]
required_version='0.15.2'
required_os='0.8.1'
required_arch='commercial-symbiotic-secure-stack-fabric'
required_api='aim-os-mesh-extension-v05'
required_true={
 'service_account_key_validation','rfc5280_key_identifiers',
 'legacy_private_ca_strict_runtime_compatibility','idempotent_package_bootstrap',
 'aim_os_managed_install_guard','exact_version_compatibility_contract',
 'canonical_artifact_required','firewall_opt_in'
}

def fail(msg): raise SystemExit('AIM Mesh compatibility contract failed: '+msg)
def check_manifest(m):
    if m.get('schema')!='aim-mesh-release-v2': fail('schema must be aim-mesh-release-v2')
    if m.get('version')!=required_version: fail(f"version={m.get('version')!r}, required={required_version}")
    if m.get('paired_aim_os')!=required_os: fail(f"paired_aim_os={m.get('paired_aim_os')!r}, required={required_os}")
    if m.get('architecture')!=required_arch: fail('architecture mismatch')
    if m.get('api_contract')!=required_api: fail('API contract mismatch')
    if not str(m.get('build_id') or '').startswith('aim-mesh-0.15.2-'): fail('missing/invalid build_id')
    caps=m.get('capabilities') or {}
    missing=sorted(k for k in required_true if caps.get(k) is not True)
    if missing: fail('required capabilities missing/false: '+', '.join(missing))
    if caps.get('raw_rpc_network_exposure') is not False: fail('raw_rpc_network_exposure must be false')

def parse_checksums(text):
    out={}
    for n,line in enumerate(text.splitlines(),1):
        line=line.strip()
        if not line or line.startswith('#'): continue
        m=re.match(r'^([0-9a-fA-F]{64})\s+\*?(.+)$',line)
        if not m: fail(f'invalid CHECKSUMS.sha256 line {n}')
        rel=m.group(2).replace('\\','/').lstrip('./')
        if rel.startswith('/') or '..' in PurePosixPath(rel).parts: fail('unsafe checksum path: '+rel)
        out[rel]=m.group(1).lower()
    if 'RELEASE-MANIFEST.json' not in out: fail('release manifest is not checksum-covered')
    return out

def verify_dir(base):
    manifests=list(base.rglob('RELEASE-MANIFEST.json'))
    if len(manifests)!=1: fail(f'expected exactly one RELEASE-MANIFEST.json, found {len(manifests)}')
    relroot=manifests[0].parent
    m=json.loads(manifests[0].read_text(encoding='utf-8')); check_manifest(m)
    py=relroot/'pyproject.toml'
    if not py.is_file(): fail('pyproject.toml missing beside release manifest')
    pm=re.search(r'(?m)^\s*version\s*=\s*[\'\"]([^\'\"]+)',py.read_text(encoding='utf-8'))
    if not pm or pm.group(1)!=required_version: fail('pyproject version mismatch')
    chk=relroot/'CHECKSUMS.sha256'
    if not chk.is_file(): fail('CHECKSUMS.sha256 missing')
    for rel,expected in parse_checksums(chk.read_text(encoding='utf-8')).items():
        f=relroot/rel
        if not f.is_file(): fail('checksum references missing file: '+rel)
        if hashlib.sha256(f.read_bytes()).hexdigest()!=expected: fail('checksum mismatch: '+rel)
    return m

def verify_zip(path):
    with zipfile.ZipFile(path,'r') as z:
        infos=z.infolist(); names=[]; seen=set()
        for i in infos:
            n=i.filename.replace('\\','/').lstrip('./')
            if n.startswith('/') or '..' in PurePosixPath(n).parts: fail('unsafe ZIP path: '+n)
            if n in seen: fail('duplicate ZIP path: '+n)
            seen.add(n); names.append(n)
        mans=[n for n in names if n.endswith('/RELEASE-MANIFEST.json') or n=='RELEASE-MANIFEST.json']
        if len(mans)!=1: fail(f'expected exactly one RELEASE-MANIFEST.json, found {len(mans)}')
        man=mans[0]; prefix=man[:-len('RELEASE-MANIFEST.json')]
        m=json.loads(z.read(man).decode('utf-8')); check_manifest(m)
        py=prefix+'pyproject.toml'
        if py not in seen: fail('pyproject.toml missing beside release manifest')
        pm=re.search(r'(?m)^\s*version\s*=\s*[\'\"]([^\'\"]+)',z.read(py).decode('utf-8'))
        if not pm or pm.group(1)!=required_version: fail('pyproject version mismatch')
        chk=prefix+'CHECKSUMS.sha256'
        if chk not in seen: fail('CHECKSUMS.sha256 missing')
        for rel,expected in parse_checksums(z.read(chk).decode('utf-8')).items():
            name=prefix+rel
            if name not in seen: fail('checksum references missing file: '+rel)
            if hashlib.sha256(z.read(name)).hexdigest()!=expected: fail('checksum mismatch: '+rel)
        return m

p=Path(src)
if p.is_dir(): m=verify_dir(p)
elif p.is_file(): m=verify_zip(p)
else: fail('source does not exist')
print(f"AIM_MESH_COMPATIBILITY_OK version={m['version']} build_id={m['build_id']} paired_aim_os={m['paired_aim_os']}")
PYMESH
}
install_mesh(){ local src="${SOURCE:-$PAYLOAD}" tmp="" srcdir=""; [[ -e "$src" ]] || { echo "AIM Mesh v0.15.2 source missing: $src" >&2; exit 1; }; if [[ ! -x /opt/aim-mesh/.venv/bin/python ]]; then python3 -m venv /opt/aim-mesh/.venv; fi; /opt/aim-mesh/.venv/bin/pip install -q --upgrade pip setuptools wheel; if [[ -d "$src" ]]; then srcdir="$src"; else tmp="$(mktemp -d)"; unzip -q "$src" -d "$tmp"; srcdir="$(find "$tmp" -maxdepth 4 -type f -name pyproject.toml -printf '%h\n' | head -n1)"; fi; [[ -n "$srcdir" ]] || { echo 'AIM Mesh source is not pip-installable.' >&2; exit 1; }; /opt/aim-mesh/.venv/bin/pip install -q --upgrade "$srcdir"; [[ -z "$tmp" ]] || rm -rf "$tmp"; [[ "$(mesh_version)" == 0.15.2 ]] || { echo "Expected AIM Mesh v0.15.2, got $(mesh_version)" >&2; exit 1; }; }
write_base_env(){
  local tmp
  # Repair/upgrade preserves installed identity, credentials and administrator
  # settings. Initial profile staging creates only a small role env, not this marker.
  if [[ -f /etc/aim-mesh/aim.env ]] && grep -q '^AIM_COORDINATOR_PORT=' /etc/aim-mesh/aim.env; then
    [[ -z "$ADMIN_KEY" ]] || set_env AIM_ADMIN_KEY "$ADMIN_KEY"
    [[ -z "$CLUSTER_KEY" ]] || set_env AIM_CLUSTER_KEY "$CLUSTER_KEY"
    [[ -z "$INTERFACE_KEY" ]] || set_env AIM_INTERFACE_KEY "$INTERFACE_KEY"
    return 0
  fi
  validate_secret 'AIM_ADMIN_KEY' "$ADMIN_KEY"; validate_secret 'AIM_CLUSTER_KEY' "$CLUSTER_KEY"; validate_secret 'AIM_INTERFACE_KEY' "$INTERFACE_KEY"; validate_env_value 'AIM_STACK_INTERFACES' "$STACK_INTERFACES"
  install -d -m 0755 /etc/aim-mesh
  tmp="$(mktemp /etc/aim-mesh/.aim.env.XXXXXX)"
  chmod 0600 "$tmp"
  cat >"$tmp" <<EOF
AIM_ADMIN_KEY=${ADMIN_KEY}
AIM_CLUSTER_KEY=${CLUSTER_KEY}
AIM_INTERFACE_KEY=${INTERFACE_KEY}
AIM_MESH_STATE_DIR=/var/lib/aim-mesh
AIM_AUTO_MODEL=0
AIM_RESOURCE_INTELLIGENCE=1
AIM_TOPOLOGY_INTERVAL=15
AIM_MEMBER_OFFLINE_SECONDS=30
AIM_MEMBER_STALE_SECONDS=86400
AIM_SECURE_FABRIC=1
AIM_FABRIC_MTLS=1
AIM_FABRIC_LEASE_REQUIRED=1
AIM_SECURE_MULTIWORKER=0
AIM_ALLOW_UNSAFE_LLAMA_RPC=0
AIM_HA_ENABLED=0
AIM_HA_AUTO_FAILOVER=0
AIM_HA_REQUIRE_REPLICA=1
AIM_HA_REPLICA_COUNT=1
AIM_STACK_INTERFACES=${STACK_INTERFACES}
AIM_OS_DEPLOYMENT=native-linux
AIM_COORDINATOR_PORT=${PORT}
PYTHONUNBUFFERED=1
EOF
  chown root:aimmesh "$tmp"; chmod 0640 "$tmp"
  mv -f "$tmp" /etc/aim-mesh/aim.env
}
wait_http(){
  local url="$1" budget="${AIM_HTTP_READY_TIMEOUT:-90}" deadline
  shift
  [[ "$budget" =~ ^[0-9]+$ ]] && ((budget>=1 && budget<=300)) || return 2
  deadline=$((SECONDS+budget))
  # Record the result of each bounded probe rather than issuing an additional
  # probe after the deadline (which could violate the readiness timeout).
  local code="000" rc=0
  while ((SECONDS<deadline)); do
    rc=0
    code="$(curl --noproxy '*' --silent --show-error --fail --output /dev/null --write-out '%{http_code}' --connect-timeout 1 --max-time 2 "$@" "$url" 2>/dev/null)" || rc=$?
    if [[ "$rc" -eq 0 && "$code" == 200 ]]; then return 0; fi
    sleep 1
  done
  echo "AIM Control Center HTTP readiness failed: curl_rc=$rc http=${code:-000} endpoint=$url" >&2
  return 1
}
configure_firewall(){
  local role="$1"
  if [[ "$CONFIGURE_FIREWALL" != 1 ]]; then
    if [[ "$role" == coordinator || "$role" == solo ]]; then log "Host firewall unchanged. Management TCP ${PORT}, secure enrollment TCP 7845 and LAN discovery UDP 7819 must be restricted to intended administration/cluster networks."; else log "Host firewall unchanged. Worker TCP ${AGENT_PORT}/7844 is for the coordinator; enrollment portal TCP 7846 is for administrators; LAN discovery uses UDP 7819."; fi
    return 0
  fi
  log 'Applying explicitly requested host firewall rules'
  if command -v ufw >/dev/null 2>&1; then
    if [[ "$role" == coordinator || "$role" == solo ]]; then ufw allow "${PORT}/tcp" >/dev/null; ufw allow 7845/tcp >/dev/null; else ufw allow "${AGENT_PORT}/tcp" >/dev/null; ufw allow 7844/tcp >/dev/null; ufw allow 7846/tcp >/dev/null; fi
    ufw allow 7819/udp >/dev/null
  elif command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then
    if [[ "$role" == coordinator || "$role" == solo ]]; then firewall-cmd --permanent --add-port="${PORT}/tcp" >/dev/null; firewall-cmd --permanent --add-port=7845/tcp >/dev/null; else firewall-cmd --permanent --add-port="${AGENT_PORT}/tcp" >/dev/null; firewall-cmd --permanent --add-port=7844/tcp >/dev/null; firewall-cmd --permanent --add-port=7846/tcp >/dev/null; fi
    firewall-cmd --permanent --add-port=7819/udp >/dev/null
    firewall-cmd --reload >/dev/null
  else
    echo 'No active UFW/firewalld frontend was found; firewall policy was not changed.' >&2
  fi
}

validate_inputs
# Public role metadata is read by unprivileged ExecCondition and coordinator.
export PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_DEFAULT_TIMEOUT=15 PIP_RETRIES=1
verify_release_integrity
install -d -m 0755 /etc/aim-os
if [[ -f /etc/aim-os/node.json ]]; then
  current="$(python3 -c 'import json;print(json.load(open("/etc/aim-os/node.json"))["role"])')"
  requested="$([[ "$ROLE" == worker ]] && echo collaborator || echo orchestrator)"
  [[ "$current" == "$requested" || "$current" == unconfigured ]] || { echo 'Use aim-os-role apply for explicit role conversion.' >&2;exit 2; }
fi
log 'Installing prerequisites'; install_prereqs
validate_mesh_source_contract "${SOURCE:-$PAYLOAD}"
JOIN_KEY="$(resolve_secret_input --join-key "$JOIN_KEY" "$JOIN_KEY_FILE")"
ADMIN_KEY="$(resolve_secret_input --admin-key "$ADMIN_KEY" "$ADMIN_KEY_FILE")"
CLUSTER_KEY="$(resolve_secret_input --cluster-key "$CLUSTER_KEY" "$CLUSTER_KEY_FILE")"
INTERFACE_KEY="$(resolve_secret_input --interface-key "$INTERFACE_KEY" "$INTERFACE_KEY_FILE")"
JOIN_KEY_FILE=""; ADMIN_KEY_FILE=""; CLUSTER_KEY_FILE=""; INTERFACE_KEY_FILE=""
validate_inputs
log 'Installing AIM Mesh v0.15.2'; ensure_user; install_mesh
install -m 0755 "$EXT/bin/aim-os-status" /usr/local/bin/aim-os-status; install -m 0750 "$EXT/bin/aim-os-key" /usr/local/sbin/aim-os-key
python3 "$EXT/patch-aim-mesh-v05.py" --role "$([[ "$ROLE" == worker ]] && echo worker || echo coordinator)" --source-root "$EXT"
if [[ "$ROLE" != worker ]]; then
  /usr/local/sbin/aim-os-node-helper-v05 extensions install-gateway
fi

if [[ "$ROLE" == solo || "$ROLE" == coordinator ]]; then
  # Existing credentials survive a same-role repair unless explicitly replaced.
  if [[ -f /etc/aim-mesh/aim.env ]]; then
    while IFS='=' read -r k v; do
      case "$k" in AIM_ADMIN_KEY) [[ -n "$ADMIN_KEY" ]] || ADMIN_KEY="$v";;AIM_CLUSTER_KEY) [[ -n "$CLUSTER_KEY" ]] || CLUSTER_KEY="$v";;AIM_INTERFACE_KEY) [[ -n "$INTERFACE_KEY" ]] || INTERFACE_KEY="$v";;esac
    done </etc/aim-mesh/aim.env
  fi
  [[ -n "$ADMIN_KEY" ]] || ADMIN_KEY="aim-admin-$(openssl rand -hex 24)"; [[ -n "$CLUSTER_KEY" ]] || CLUSTER_KEY="aim-cluster-$(openssl rand -hex 24)"; [[ -n "$INTERFACE_KEY" ]] || INTERFACE_KEY="aim-interface-$(openssl rand -hex 32)"
  write_base_env; configure_firewall "$ROLE"; set_env AIM_OS_ROLE coordinator; set_env AIM_OS_MODE "$([[ "$ROLE" == solo ]] && echo solo || echo cluster)"; [[ -n "$ADVERTISE_HOST" ]] || ADVERTISE_HOST="$(local_advertise_ip)"; [[ -n "$ADVERTISE_HOST" ]] || { echo 'Could not derive a coordinator advertise address; use --advertise-host IP.' >&2; exit 1; }; set_env AIM_ADVERTISE_HOST "$ADVERTISE_HOST"; set_env AIM_COORDINATOR_URL "http://$(url_host "$ADVERTISE_HOST"):${PORT}"
  # HF7: model catalogs use daemonless storage. Downloader tooling is installed
  # explicitly when requested, never a prerequisite for the control plane.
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
ExecStart=/opt/aim-mesh/.venv/bin/python -m aim_mesh.coordinator --host 0.0.0.0 --port ${PORT}
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ReadWritePaths=/var/lib/aim-mesh /var/lib/aim-os /var/cache/aim-os
[Install]
WantedBy=multi-user.target
EOF
  # An interrupted prior install may leave an older process listening on 7800.
  # enable --now does not restart an already active unit: always start the freshly
  # installed Python overlays and unit before checking HTTP application readiness.
  systemctl daemon-reload
  systemctl enable aim-mesh-coordinator.service
  systemctl restart aim-mesh-coordinator.service
  [[ "$(systemctl show -p NoNewPrivileges --value aim-mesh-coordinator.service 2>/dev/null || true)" == yes ]] || { echo 'Coordinator service did not load NoNewPrivileges=true.' >&2; exit 1; }
  wait_http "http://127.0.0.1:${PORT}/control" || { journalctl -u aim-mesh-coordinator.service -n 100 --no-pager >&2; exit 1; }
  if [[ "$ROLE" == coordinator ]]; then /usr/local/sbin/aim-os-node-helper-v05 unit convert coordinator >/dev/null; else /usr/local/sbin/aim-os-node-helper-v05 unit convert solo >/dev/null; fi
  /usr/local/sbin/aim-os-node-helper-v05 security ssh-role-default >/dev/null
  /opt/aim-mesh/.venv/bin/python /usr/local/lib/aim-os/enrollment_setup_hf19.py orchestrator --start
  systemctl start --no-block aim-os-hardware-converger.service 2>/dev/null || true
  echo "AIM_OS_V081_${ROLE^^}_OK"; echo "Control Center: http://$(url_host "$ADVERTISE_HOST"):${PORT}/control"; echo "Secure Control Center: https://$(url_host "$ADVERTISE_HOST"):7845/control"; echo 'Admin key: sudo aim-os-key admin'; echo 'Cluster key: sudo aim-os-key cluster'
  exit 0
fi

[[ -z "$JOIN_KEY" && -z "$CLUSTER_KEY" ]] || { echo 'Use an expiring enrollment file; workers no longer receive coordinator administrator keys.' >&2;exit 2; }
ADMIN_KEY="";INTERFACE_KEY="";CLUSTER_KEY="";write_base_env
/usr/local/sbin/aim-os-node-helper-v05 extensions install-worker-tools
set_env AIM_OS_ROLE worker;set_env AIM_OS_MODE cluster;set_env AIM_AGENT_PORT "$AGENT_PORT"
[[ -n "$ADVERTISE_HOST" ]] || ADVERTISE_HOST="$(local_advertise_ip)"
[[ -n "$ADVERTISE_HOST" ]] || { echo 'Configure a worker address with --advertise-host.' >&2;exit 1; }
set_env AIM_ADVERTISE_HOST "$ADVERTISE_HOST";configure_firewall worker
/usr/local/sbin/aim-os-node-helper-v05 worker sanitize
# Worker management stays available before enrollment and during coordinator outages.
rm -f /var/lib/aim-os/bootstrap-admin.key /etc/issue.d/90-aim-os-admin-bootstrap.issue
/opt/aim-mesh/.venv/bin/python /usr/local/lib/aim-os/enrollment_setup_hf19.py collaborator --start
echo "Worker enrollment portal: https://$(url_host "$ADVERTISE_HOST"):7846/"
echo 'Portal key: aim-os-enroll portal-key; certificate SHA-256: aim-os-enroll portal-fingerprint'
enrollment_state="$(/usr/local/sbin/aim-os-enroll status | python3 -c 'import json,sys;print(json.load(sys.stdin)["state"])')"
if [[ "$enrollment_state" == enrolled || "$enrollment_state" == legacy_recovery_required ]]; then
  [[ -z "$ENROLLMENT_FILE" ]] || { echo 'Existing enrollment is protected; use explicit replacement in the worker portal.' >&2;exit 2; }
  /usr/local/sbin/aim-os-enroll resume
elif [[ -n "$ENROLLMENT_FILE" ]]; then
  /usr/local/sbin/aim-os-node-helper-v05 enrollment join "$ENROLLMENT_FILE"
else
  /usr/local/sbin/aim-os-role apply collaborator --no-start >/dev/null
  echo 'Collaborator installed; use its enrollment portal or aim-os-enroll join /root/aim-enrollment.json. Existing/partial enrollment requires explicit recovery.'
fi
# Keep password SSH until an administrator key exists; after enrollment the normal
# worker key-only policy is applied. This avoids locking out a headless pending node.
echo 'AIM_OS_V059_COLLABORATOR_OK'
