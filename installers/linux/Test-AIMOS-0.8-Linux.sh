#!/usr/bin/env bash
set -Eeuo pipefail
[[ ${EUID:-$(id -u)} -eq 0 ]] || { echo 'Run with sudo.' >&2; exit 1; }
ENV=/etc/aim-mesh/aim.env
[[ -r "$ENV" ]] || { echo 'Missing /etc/aim-mesh/aim.env' >&2; exit 1; }
envval(){ awk -F= -v k="$1" '$1==k{print substr($0,index($0,"=")+1);exit}' "$ENV"; }
ROLE="$(envval AIM_OS_ROLE)"; MODE="$(envval AIM_OS_MODE)"; PORT="$(envval AIM_COORDINATOR_PORT)"; PORT="${PORT:-7800}"; KEY="$(envval AIM_ADMIN_KEY)"; CKEY="$(envval AIM_CLUSTER_KEY)"
# Explicit profiles qualify service separation even before optional model toolchains
# or an inference backend have been installed on demand.
if [[ -f /etc/aim-os/node.json ]]; then
  /usr/local/sbin/aim-os-role verify
  systemctl is-active --quiet aim-os-privileged-broker.service
  if [[ "$ROLE" == coordinator ]]; then
    systemctl is-active --quiet aim-mesh-coordinator.service
    curl -fsS --max-time 10 "http://127.0.0.1:${PORT}/control" >/dev/null
    systemctl is-active --quiet aim-os-fabric-https.service
    curl --noproxy '*' --cacert /etc/aim-os/tls/server.crt -fsS --max-time 10 https://127.0.0.1:7845/control >/dev/null
  else
    systemctl is-active --quiet aim-os-worker-enrollment.service
    systemctl is-active --quiet aim-os-enrollment-discovery.service
    curl --noproxy '*' --cacert /etc/aim-os/worker-enrollment/server.crt -fsS --max-time 10 https://127.0.0.1:7846/ >/dev/null
    is_enrolled="$(/usr/local/sbin/aim-os-enroll status | python3 -c 'import json,sys;print("yes" if json.load(sys.stdin)["enrolled"] else "no")')"
    if [[ "$is_enrolled" == yes ]]; then
      systemctl is-active --quiet aim-mesh-agent.service
    else
      ! systemctl is-active --quiet aim-mesh-agent.service
      echo 'Collaborator enrollment portal is available; worker is awaiting enrollment/recovery.'
    fi
  fi
  echo AIM_OS_V059_ROLE_PROFILE_OK
  exit 0
fi
TMP_RESPONSE=""; ADMIN_HEADER=""; CLUSTER_HEADER=""
cleanup(){
  [[ -z "$TMP_RESPONSE" ]] || rm -f -- "$TMP_RESPONSE"
  [[ -z "$ADMIN_HEADER" ]] || rm -f -- "$ADMIN_HEADER"
  [[ -z "$CLUSTER_HEADER" ]] || rm -f -- "$CLUSTER_HEADER"
}
trap cleanup EXIT
make_bearer_header(){
  local secret="$1" outvar="$2" f
  f="$(mktemp /run/aim-os-test-auth.XXXXXX)"
  chmod 0600 "$f"
  printf 'Authorization: Bearer %s\n' "$secret" >"$f"
  printf -v "$outvar" '%s' "$f"
}
[[ -z "$KEY" ]] || make_bearer_header "$KEY" ADMIN_HEADER
[[ -z "$CKEY" ]] || make_bearer_header "$CKEY" CLUSTER_HEADER
PASS(){ echo "AIM_OS_V081_LINUX_CHECK_OK check=$1"; }
FAIL(){ echo "AIM_OS_V081_LINUX_CHECK_FAILED check=$1 detail=${2:-unspecified}" >&2; exit 1; }
[[ "$(/opt/aim-mesh/.venv/bin/python -c 'import aim_mesh;print(aim_mesh.__version__)')" == 0.15.2 ]] || FAIL mesh_version; PASS mesh_version
systemctl is-active --quiet aim-os-privileged-broker.service || FAIL privileged_broker inactive
[[ ! -e /etc/sudoers.d/aim-os-v05 ]] || FAIL privileged_broker 'legacy aimmesh sudoers entitlement still present'
SERVICE=aim-mesh-agent.service; [[ "$ROLE" == coordinator ]] && SERVICE=aim-mesh-coordinator.service
NNP="$(systemctl show -p NoNewPrivileges --value "$SERVICE" 2>/dev/null || true)"
EXPECTED_NNP=yes; [[ "$SERVICE" != aim-mesh-agent.service ]] || EXPECTED_NNP=no
[[ "$NNP" == "$EXPECTED_NNP" ]] || FAIL privileged_broker "$SERVICE NoNewPrivileges is not enabled (observed=${NNP:-missing})"
setpriv --reuid=aimmesh --regid=aimmesh --init-groups --no-new-privs /opt/aim-mesh/.venv/bin/python - <<'PYBROKER'
from aim_mesh.privileged_client_v14 import run_helper
r=run_helper(['unit','status'],timeout=20)
assert r.returncode==0,(r.returncode,r.stdout,r.stderr)
PYBROKER
PASS privileged_broker
SSH_STATUS="$(/usr/local/sbin/aim-os-node-helper-v05 security ssh-status)" || FAIL ssh_access status
printf '%s' "$SSH_STATUS" | python3 -c 'import json,sys; x=json.load(sys.stdin); assert x.get("valid") is True,x; assert x.get("root_key_login_enabled") is True,x; assert x.get("public_key_login_preserved") is True,x' || FAIL ssh_access key_invariant
PASS ssh_access
if [[ "$ROLE" == coordinator ]]; then
  systemctl is-active --quiet aim-mesh-coordinator.service || FAIL coordinator_service inactive; PASS coordinator_service
  [[ -n "$KEY" ]] || FAIL admin_key missing
  tmp="$(mktemp)"; TMP_RESPONSE="$tmp"
  curl -fsS "http://127.0.0.1:${PORT}/aim/v07/fabric/status" -H "@$ADMIN_HEADER" -o "$tmp" || FAIL fabric_status unreachable
  python3 - "$tmp" <<'PY'
import json,sys
x=json.load(open(sys.argv[1])); assert x.get('version')=='0.8.1',x.get('version'); assert x.get('architecture')=='commercial-symbiotic-secure-stack-fabric',x.get('architecture')
s=x.get('security') or {}; assert s.get('mtls_worker_control') is True,s; assert s.get('signed_workload_leases') is True,s; assert s.get('raw_rpc_network_exposure') is False,s
PY
  PASS fabric_status
  if [[ "$MODE" == cluster ]]; then
    curl -fsS "http://127.0.0.1:${PORT}/aim/v06/cluster" -H "@$ADMIN_HEADER" -o "$tmp" || FAIL cluster_status unreachable
    python3 - "$tmp" <<'PY'
import json,sys
x=json.load(open(sys.argv[1])); p=x.get('policy') or {}
assert x.get('mode')=='cluster',x.get('mode')
assert p.get('cluster_coordinator_executes_inference') is False,p
assert p.get('offline_workers_eligible') is False,p
assert p.get('discovered_workers_require_approval') is True,p
assert p.get('raw_rpc_network_exposure') is False,p
PY
    PASS cluster_policy
    curl -fsS "http://127.0.0.1:${PORT}/aim/v05/overview" -H "@$ADMIN_HEADER" -o "$tmp" || FAIL fabric_capacity_policy unreachable
    python3 - "$tmp" <<'PY'
import json,sys
x=json.load(open(sys.argv[1])); fabric=((x.get('telemetry') or {}).get('fabric') or {})
assert fabric.get('includes_local_compute') is False,fabric
st=(x.get('coordinator') or {}).get('storage') or {}
assert st.get('authoritative_data') is True,st
assert all(k in st for k in ('total_bytes','used_bytes','free_bytes','used_percent')),st
PY
    PASS fabric_capacity_policy
    curl -fsS "http://127.0.0.1:${PORT}/aim/v32/launchers" -H "@$ADMIN_HEADER" -o "$tmp" || FAIL control_center_v32 launchers
    python3 - "$tmp" <<'PYV32LAUNCH'
import json,sys
x=json.load(open(sys.argv[1])); ids={r.get('id') for r in (x.get('items') or [])}
assert {'open-webui','openclaw','hermes'} <= ids,ids
PYV32LAUNCH
    curl -fsS "http://127.0.0.1:${PORT}/aim/v32/network" -H "@$ADMIN_HEADER" -o "$tmp" || FAIL control_center_v32 network
    python3 - "$tmp" <<'PYV32NET'
import json,sys
x=json.load(open(sys.argv[1])); rows=x.get('items') or []
assert rows and rows[0].get('node_ref')=='coordinator',rows
assert isinstance(rows[0].get('pending_transactions'),list),rows[0]
assert x.get('transactional') is True,x
PYV32NET
    curl -fsS "http://127.0.0.1:${PORT}/aim/v32/optimization" -H "@$ADMIN_HEADER" -o "$tmp" || FAIL control_center_v32 optimization
    python3 - "$tmp" <<'PYV32OPT'
import json,sys
x=json.load(open(sys.argv[1])); assert (x.get('context') or {}).get('token_ceiling') is None,x
PYV32OPT
    PASS control_center_v32
    curl -fsS "http://127.0.0.1:${PORT}/aim/v33/security/api-key" -H "@$ADMIN_HEADER" -o "$tmp" || FAIL control_center_v33 api_key_status
    python3 - "$tmp" <<'PYV33KEY'
import json,sys
x=json.load(open(sys.argv[1])); assert x.get('configured') is True,x; assert isinstance(x.get('fingerprint'),str) and len(x['fingerprint'])==16,x; assert x.get('persistent_path')=='/etc/aim-mesh/aim.env',x; assert 'api_key' not in x and 'key' not in x,x
PYV33KEY
    PASS control_center_v33
    curl -fsS "http://127.0.0.1:${PORT}/aim/v48/security/ssh" -H "@$ADMIN_HEADER" -o "$tmp" || FAIL control_center_v48 ssh_status
    python3 - "$tmp" <<'PYV48SSH'
import json,sys
x=json.load(open(sys.argv[1])); assert x.get('public_key_login_invariant') is True,x
rows=x.get('items') or []; local=next((r for r in rows if r.get('node_ref')=='coordinator'),{})
assert local and local.get('reachable') is True,rows
assert (local.get('status') or {}).get('root_key_login_enabled') is True,local
PYV48SSH
    PASS control_center_v48
    curl -fsS "http://127.0.0.1:${PORT}/aim/v05/runtimes" -H "@$ADMIN_HEADER" -o "$tmp" || FAIL runtime_policy unreachable
    python3 - "$tmp" <<'PY'
import json,sys
x=json.load(open(sys.argv[1])); rows=x.get('items') or []
ll=next((r for r in rows if r.get('id')=='llama_cpp'),{})
ol=next((r for r in rows if r.get('id')=='ollama'),{})
def require(name, ok, actual):
    if not ok:
        raise SystemExit(f'coordinator runtime contract mismatch: {name}={actual!r}; llama_cpp={ll!r}; ollama={ol!r}')
ll_ready=ll.get('management_tooling_ready') is True and ll.get('https_supported') is True
ol_ready=ol.get('installed') is True and ol.get('healthy') is True and ol.get('local_execution_allowed') is False
require('model_management_runtime', ll_ready or ol_ready, {'llama_cpp':ll_ready,'ollama':ol_ready})
if ll.get('installed'):
    require('llama_cpp.local_execution_allowed', ll.get('local_execution_allowed') is False, ll.get('local_execution_allowed'))
    require('llama_cpp.execution_scope', ll.get('execution_scope')=='approved-workers', ll.get('execution_scope'))
    require('llama_cpp.running', ll.get('running') is False, ll.get('running'))
if ol.get('installed'):
    require('ollama.local_execution_allowed', ol.get('local_execution_allowed') is False, ol.get('local_execution_allowed'))
    require('ollama.execution_scope', ol.get('execution_scope')=='approved-workers-via-gguf-bridge', ol.get('execution_scope'))
PY
    PASS runtime_policy
    if command -v llama >/dev/null 2>&1; then
      for b in llama llama-cli llama-server llama-bench; do
        resolved="$(readlink -f "$(command -v "$b")" 2>/dev/null || true)"
        [[ "$resolved" == /opt/llama.cpp/* ]] || FAIL coordinator_runtime_loader "$b resolves to ${resolved:-missing}"
        missing="$(ldd "$resolved" 2>&1 | awk '/=> not found/{print}' || true)"
        [[ -z "$missing" ]] || FAIL coordinator_runtime_loader "$b unresolved dependencies: $missing"
      done
      python3 - <<'PYRUNTIME' || FAIL coordinator_runtime_loader runtime_layout
import json
from pathlib import Path
x=json.loads(Path('/opt/llama.cpp/.aim-os-runtime-layout.json').read_text(encoding='utf-8'))
assert x.get('build_tree_relocatable') is True,x
assert x.get('loader_contract')=='$ORIGIN',x
PYRUNTIME
    else
      systemctl is-active --quiet ollama.service || FAIL coordinator_runtime_loader no_model_management_runtime
    fi
    PASS coordinator_runtime_loader
    /opt/aim-mesh/.venv/bin/python - <<'PYGGUF'
import json,tempfile
from pathlib import Path
import aim_mesh.central_services_v05 as m
with tempfile.TemporaryDirectory() as td:
    root=Path(td)/'llama.cpp'; repo=root/'cache'/'models--Qwen--Qwen2.5-0.5B-Instruct-GGUF'
    blob=repo/'blobs'/'legacyblob'; snap=repo/'snapshots'/'commit'; blob.parent.mkdir(parents=True); snap.mkdir(parents=True)
    blob.write_bytes(b'GGUF'+b'0'*64)
    link=snap/'qwen2.5-0.5b-instruct-q4_k_m.gguf'; link.symlink_to(Path('../../blobs')/blob.name)
    reg=root/'registry.json'; root.mkdir(parents=True,exist_ok=True)
    source='Qwen/Qwen2.5-0.5B-Instruct-GGUF'; reg.write_text(json.dumps({source:{'files':[str(blob)]}}))
    old_root,old_reg,old_router=m.LLAMA_MODEL_ROOT,m.LLAMA_MODEL_REGISTRY,m._llama_router_models
    try:
        m.LLAMA_MODEL_ROOT=root; m.LLAMA_MODEL_REGISTRY=reg; m._llama_router_models=lambda reload=False: []
        rows=m.llama_models(); repaired=json.loads(reg.read_text())[source]
        assert rows and rows[0]['files']==[str(link)],rows
        assert repaired.get('files')==[str(link)],repaired
        assert repaired.get('artifact_path_mode')=='hf-snapshot-lexical',repaired
    finally:
        m.LLAMA_MODEL_ROOT, m.LLAMA_MODEL_REGISTRY, m._llama_router_models=old_root,old_reg,old_router
print('gguf-registry-recovery-ok')
PYGGUF
    PASS gguf_registry_recovery
    /opt/aim-mesh/.venv/bin/python - <<'PYDISPATCH'
import asyncio
from types import SimpleNamespace
import aim_mesh.cluster_fabric_v06 as m

class State:
    def __init__(self):
        self.mesh_membership=None
        self.worker={'node_id':'regression-worker','name':'regression-worker','approved':True,'state':'offline','agent_url':'https://127.0.0.1:1'}
    def bind_mesh_membership(self, membership): self.mesh_membership=membership
    def sync_native(self, nodes): pass
    def snapshot(self): return {'workers':[dict(self.worker)]}
    def mark_probe(self, node_id, ok, details=None, error=''):
        self.worker['state']='online' if ok else 'offline'
        if ok: self.worker['last_seen']=1.0

class Executor(m.FabricExecutor):
    async def _probe(self, rec):
        self.state.mark_probe(rec['node_id'], True, details={})
        return {'compute':{'llama_worker':{'installed':True}},'activity':{}}

async def run():
    state=State(); app=SimpleNamespace(state=SimpleNamespace(nodes={},membership=None))
    rows=await Executor(app,state).refresh_workers()
    assert rows and rows[0].get('state')=='online',rows
asyncio.run(run())
print('dispatch-post-probe-state-ok')
PYDISPATCH
    PASS dispatch_post_probe_state
    curl -fsS "http://127.0.0.1:${PORT}/aim/v06/cluster" -H "@$ADMIN_HEADER" -o "$tmp" || FAIL cluster_status unreachable
    ONLINE_COUNT="$(python3 - "$tmp" <<'PY'
import json,sys
x=json.load(open(sys.argv[1])); print(int(x.get('online_count') or 0))
PY
)"
    if [[ "$ONLINE_COUNT" -gt 0 ]]; then
      curl -fsS "http://127.0.0.1:${PORT}/aim/v05/workers" -H "@$ADMIN_HEADER" -o "$tmp" || FAIL control_center_worker_mtls "worker inventory request failed"
      python3 - "$tmp" <<'PY'
import json,sys
x=json.load(open(sys.argv[1])); rows=x.get('items') or []
assert rows,'no worker inventory'
for w in rows:
    assert not w.get('compute_error'),w.get('compute_error')
    assert isinstance(w.get('compute'),dict) and w.get('compute'),w
PY
      PASS control_center_worker_mtls
    fi
    for s in aim-os-llama.service aim-mesh-agent.service aim-os-execution-llama.service; do systemctl is-active --quiet "$s" 2>/dev/null && FAIL broker_only "$s active"; done
    PASS broker_only
    if systemctl is-active --quiet ollama.service 2>/dev/null; then
      curl -fsS http://127.0.0.1:11434/api/version >/dev/null || FAIL ollama_management loopback_api_unavailable
      if command -v ss >/dev/null 2>&1 && ss -ltnH 2>/dev/null | grep -Eq '(^|[[:space:]])(0\.0\.0\.0|\[::\]):11434([[:space:]]|$)'; then FAIL ollama_management exposed_beyond_loopback; fi
      PASS ollama_management
    fi
  fi
  curl -fsS "http://127.0.0.1:${PORT}/control" -o "$TMP_RESPONSE" || FAIL control_center
  grep -q "Hugging Face GGUF Browser" "$TMP_RESPONSE" || FAIL control_center gguf_model_browser_marker
  grep -q "Ollama Model Browser" "$TMP_RESPONSE" || FAIL control_center ollama_model_browser_marker
  grep -q "'pentest'" "$TMP_RESPONSE" || FAIL control_center pentest_model_category_marker
  grep -q "'unrestricted'" "$TMP_RESPONSE" || FAIL control_center unrestricted_model_category_marker
  grep -q "toggleGgufOnly" "$TMP_RESPONSE" || FAIL control_center gguf_toggle_marker
  CONTROL_REDIRECT="$(curl -sS -o /dev/null -w '%{http_code}|%{redirect_url}' "http://127.0.0.1:${PORT}/ControlAIM" || true)"
  [[ "$CONTROL_REDIRECT" == "308|http://127.0.0.1:${PORT}/control" ]] || FAIL control_center "ControlAIM redirect mismatch: $CONTROL_REDIRECT"
  [[ -x /usr/local/sbin/aim-os-root-welcome ]] || FAIL control_center root_welcome_helper_missing
  [[ "$(stat -c '%a' /usr/local/sbin/aim-os-root-welcome 2>/dev/null || true)" == 700 ]] || FAIL control_center root_welcome_helper_permissions
  grep -q 'id -u' /etc/profile.d/90-aim-os-root-welcome.sh 2>/dev/null || FAIL control_center root_welcome_profile_guard
  grep -q 'http://.*:7800/control' /usr/local/sbin/aim-os-root-welcome 2>/dev/null || FAIL control_center root_welcome_full_url
  ! grep -q 'AIM Admin Key' /usr/local/sbin/aim-os-root-welcome 2>/dev/null || FAIL control_center persistent_admin_key_banner_forbidden
  ! grep -q 'AIM Cluster Key' /usr/local/sbin/aim-os-root-welcome 2>/dev/null || FAIL control_center cluster_key_banner_forbidden
  ! grep -q 'AIM Interface Key' /usr/local/sbin/aim-os-root-welcome 2>/dev/null || FAIL control_center interface_key_banner_forbidden
  grep -q "Client API Key" "$TMP_RESPONSE" || FAIL control_center api_key_marker
  grep -q "Network Configuration" "$TMP_RESPONSE" || FAIL control_center v32_network_marker
  grep -q "openFullTopology" "$TMP_RESPONSE" || FAIL control_center v46_full_topology_action_marker
  grep -q "cluster-full-topology" "$TMP_RESPONSE" || FAIL control_center v46_full_topology_anchor_marker
  grep -q "openNetworkSection" "$TMP_RESPONSE" || FAIL control_center v46_network_action_marker
  grep -q "network-action-tabs" "$TMP_RESPONSE" || FAIL control_center v46_network_action_tabs_marker
  grep -q "aimModelCategory" "$TMP_RESPONSE" || FAIL control_center v46_model_filter_persistence_marker
  PASS control_center
  curl -fsS "http://127.0.0.1:${PORT}/aim/v08/commercial/status" -H "@$ADMIN_HEADER" -o "$tmp" || FAIL commercial_status unreachable
  python3 - "$tmp" <<'VERIFYCOMMERCIAL'
import json,sys
x=json.load(open(sys.argv[1])); assert x.get('version')=='0.8.1',x; assert x.get('ha') is not None,x; assert x.get('trust') is not None,x
VERIFYCOMMERCIAL
  PASS commercial_status
  systemctl is-active --quiet aim-os-ha-supervisor.service || FAIL ha_supervisor inactive; PASS ha_supervisor
  echo "AIM_OS_V081_LINUX_COORDINATOR_OK mode=$MODE"
elif [[ "$ROLE" == worker ]]; then
  [[ "$MODE" == cluster ]] || FAIL worker_mode "$MODE"
  systemctl is-active --quiet aim-mesh-agent.service || FAIL agent_service inactive; PASS agent_service
  for f in device.crt device-ed25519.pem cluster-ca.crt lease-signing-public.pem; do [[ -r "/var/lib/aim-mesh/fabric/$f" ]] || FAIL fabric_credentials "$f missing"; done; PASS fabric_credentials
  [[ -n "$CKEY" ]] || FAIL cluster_key missing
  tmp="$(mktemp)"; TMP_RESPONSE="$tmp"
  curl -fsS --cacert /var/lib/aim-mesh/fabric/cluster-ca.crt --cert /var/lib/aim-mesh/fabric/device.crt --key /var/lib/aim-mesh/fabric/device-ed25519.pem -H "@$CLUSTER_HEADER" https://127.0.0.1:7811/aim/v05/node/status -o "$tmp" || FAIL worker_mtls
  python3 - "$tmp" <<'PY'
import json,sys
x=json.load(open(sys.argv[1])); c=x.get('compute') or {}; leader=c.get('llama_worker') or {}; rpc=c.get('llama_rpc') or {}
assert leader.get('installed') is True,leader
assert leader.get('ready') is True,leader
assert leader.get('state') in {'idle-on-demand','active'},leader
assert rpc.get('allowed_by_policy') is False,rpc
assert rpc.get('running') is False,rpc
PY
  PASS worker_mtls
  curl -fsS --cacert /var/lib/aim-mesh/fabric/cluster-ca.crt --cert /var/lib/aim-mesh/fabric/device.crt --key /var/lib/aim-mesh/fabric/device-ed25519.pem -H "@$CLUSTER_HEADER" https://127.0.0.1:7811/aim/v05/node/compute -o "$tmp" || FAIL worker_compute_policy
  python3 - "$tmp" <<'PY' || FAIL worker_compute_policy
import json,sys
x=json.load(open(sys.argv[1])); r=x.get('llama_rpc') or {}
assert r.get('allowed_by_policy') is False,r
assert r.get('endpoint') is None,r
assert r.get('secure_tunnel_behavior')=='ephemeral-loopback-only',r
PY
  PASS worker_compute_policy
  curl -fsS --cacert /var/lib/aim-mesh/fabric/cluster-ca.crt --cert /var/lib/aim-mesh/fabric/device.crt --key /var/lib/aim-mesh/fabric/device-ed25519.pem -H "@$CLUSTER_HEADER" https://127.0.0.1:7811/aim/v05/node/activity -o "$tmp" || FAIL worker_activity
  python3 - "$tmp" <<'PY'
import json,sys
x=json.load(open(sys.argv[1])); assert isinstance(x.get('active_jobs'),int),x; assert isinstance(x.get('active_inference_requests'),int),x; assert isinstance(x.get('active_execution_reservations'),int),x; assert x.get('active_workloads')==x.get('active_jobs')+max(x.get('active_inference_requests'),x.get('active_execution_reservations')),x
d=x.get('disk') or {}; assert all(k in d for k in ('total_bytes','used_bytes','free_bytes','used_percent')),d
PY
  PASS worker_activity
  curl -fsS --cacert /var/lib/aim-mesh/fabric/cluster-ca.crt --cert /var/lib/aim-mesh/fabric/device.crt --key /var/lib/aim-mesh/fabric/device-ed25519.pem -H "@$CLUSTER_HEADER" https://127.0.0.1:7811/aim/v15/trust/status >/dev/null || FAIL worker_trust; PASS worker_trust
  systemctl is-active --quiet aim-os-ha-supervisor.service || FAIL ha_supervisor inactive; PASS ha_supervisor
  for s in aim-mesh-coordinator.service aim-os-llama.service ollama.service docker.service docker.socket; do systemctl is-active --quiet "$s" 2>/dev/null && FAIL compute_only "$s active"; done; PASS compute_only
  for b in llama-server ggml-rpc-server; do
    resolved="$(readlink -f "$(command -v "$b")" 2>/dev/null || true)"
    [[ "$resolved" == /opt/aim-os/compute/llama.cpp/* ]] || FAIL worker_binary_provenance "$b resolves to ${resolved:-missing}"
    missing="$(ldd "$resolved" 2>&1 | awk '/=> not found/{print}' || true)"
    [[ -z "$missing" ]] || FAIL worker_runtime_loader "$b unresolved dependencies: $missing"
  done
  python3 - <<'PYRUNTIME' || FAIL worker_runtime_loader runtime_layout
import json
from pathlib import Path
x=json.loads(Path('/opt/aim-os/compute/llama.cpp/.aim-os-runtime-layout.json').read_text(encoding='utf-8'))
assert x.get('build_tree_relocatable') is True,x
assert x.get('loader_contract')=='$ORIGIN',x
PYRUNTIME
  PASS worker_runtime_loader
  if [[ -f /etc/systemd/system/aim-os-execution-llama.service ]] && systemctl is-enabled --quiet aim-os-execution-llama.service 2>/dev/null; then FAIL worker_boot_policy enabled; fi
  PASS worker_boot_policy
  if [[ -f /etc/systemd/system/aim-os-execution-llama.service ]]; then
    exec_line="$(systemctl cat aim-os-execution-llama.service 2>/dev/null | awk -F= '/^ExecStart=/{print substr($0,11); exit}')"
    [[ "$exec_line" == *"--ctx-size 0"* && "$exec_line" == *"--fit on"* && "$exec_line" == *"--fit-ctx 1"* && "$exec_line" == *"--n-predict -1"* && "$exec_line" == *"--parallel 1"* ]] || FAIL worker_context_policy "stale or unexpected per-request execution policy: $exec_line"
  fi
  PASS worker_context_policy
  for b in llama llama-cli llama-bench; do if command -v "$b" >/dev/null 2>&1; then resolved="$(readlink -f "$(command -v "$b")" 2>/dev/null || true)"; [[ "$resolved" != /opt/aim-os/compute/llama.cpp/* ]] || FAIL worker_profile "management tool $b incorrectly resolves into worker compute tree"; fi; done
  [[ ! -e /opt/aim-os/compute/llama.cpp/.aim-os-https-enabled ]] || FAIL worker_profile obsolete_https_marker; PASS worker_execution_profile
  if ss -ltn 2>/dev/null | awk '$4 ~ /:50052$/ {print $4}' | grep -Ev '127\.0\.0\.1:50052|\[::1\]:50052' >/dev/null; then FAIL raw_rpc_exposure; fi; PASS raw_rpc_policy
  echo AIM_OS_V081_LINUX_WORKER_OK
else
  FAIL role "$ROLE"
fi
