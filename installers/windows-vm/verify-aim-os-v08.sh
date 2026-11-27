#!/usr/bin/env bash
set -Eeuo pipefail
BASE=http://127.0.0.1:7800
KEY="$(sudo -n awk -F= '$1=="AIM_ADMIN_KEY"{print substr($0,index($0,"=")+1);exit}' /etc/aim-mesh/aim.env 2>/dev/null || true)"
[[ -n "$KEY" ]] || { echo 'missing AIM_ADMIN_KEY in guest environment' >&2; exit 2; }
BODY="$(mktemp)"; AUTH_HEADER="$(mktemp)"; MTLS_OUT="$(mktemp)"
chmod 0600 "$AUTH_HEADER" "$MTLS_OUT"
printf 'Authorization: Bearer %s\n' "$KEY" >"$AUTH_HEADER"
cleanup(){ rm -f -- "$BODY" "$AUTH_HEADER" "$MTLS_OUT"; }
trap cleanup EXIT
pass(){ echo "AIM_OS_V081_CHECK_OK check=$1"; }
fail(){ echo "AIM_OS_V081_CHECK_FAILED check=$1 detail=${2:-unspecified}" >&2; exit 1; }

MESH_VERSION="$(/opt/aim-mesh/.venv/bin/python -c 'import aim_mesh;print(aim_mesh.__version__)')"
[[ "$MESH_VERSION" == 0.15.2 ]] || fail mesh_version "$MESH_VERSION"; pass mesh_version
systemctl is-active --quiet aim-os-privileged-broker.service || fail privileged_broker inactive
[[ ! -e /etc/sudoers.d/aim-os-v05 ]] || fail privileged_broker 'legacy aimmesh sudoers entitlement still present'
NNP="$(systemctl show -p NoNewPrivileges --value aim-mesh-coordinator.service 2>/dev/null || true)"
[[ "$NNP" == yes ]] || fail privileged_broker "coordinator NoNewPrivileges sandbox is not enabled (observed=${NNP:-missing})"
SETPRIV="$(command -v setpriv 2>/dev/null || true)"
[[ -n "$SETPRIV" && -x "$SETPRIV" ]] || fail privileged_broker 'setpriv is unavailable'
# The Windows coordinator validator is intentionally launched by Vagrant as the
# unprivileged vagrant account.  Creating a faithful aimmesh+NoNewPrivileges
# probe requires CAP_SETUID/CAP_SETGID only for the transition itself; acquire
# that narrowly through passwordless Vagrant sudo, then immediately drop to the
# service account and set no_new_privs before Python starts.  The validator as a
# whole does not run as root.
if ! sudo -n "$SETPRIV" --reuid=aimmesh --regid=aimmesh --init-groups --no-new-privs /opt/aim-mesh/.venv/bin/python - <<'PYBROKER'
from aim_mesh.privileged_client_v14 import run_helper
r=run_helper(['unit','status'],timeout=20)
assert r.returncode==0,(r.returncode,r.stdout,r.stderr)
PYBROKER
then
  fail privileged_broker 'aimmesh NoNewPrivileges broker probe failed'
fi
pass privileged_broker

# Exercise the privileged network inventory helper directly before validating the
# Control Center aggregation layer. This catches helper symbol/role-resolution
# regressions at their source instead of surfacing only as a synthetic HTTP 500.
sudo -n /usr/local/sbin/aim-os-node-helper-v05 network status >"$BODY" 2>&1 || fail network_helper "$(tail -n 12 "$BODY" | tr "\n" " " | sed "s/[[:space:]]\+/ /g")"
python3 - "$BODY" <<'PYNETWORKHELPER' || fail network_helper 'direct network helper contract failed'
import json,sys
x=json.load(open(sys.argv[1],encoding='utf-8'))
assert x.get('role') in {'coordinator','solo'},x
assert isinstance(x.get('interfaces'),list),x
assert isinstance(x.get('dns'),list),x
assert isinstance(x.get('pending_transactions'),list),x
PYNETWORKHELPER
pass network_helper
curl -fsS "$BASE/control" -o "$BODY" || fail portal 'Control Center HTTP request failed'
grep -q 'AIM OS Control Center' "$BODY" || fail portal 'Control Center marker missing'
grep -q 'Hugging Face GGUF Browser' "$BODY" || fail portal_v33 'GGUF browser marker missing'
grep -q 'Ollama Model Browser' "$BODY" || fail portal_v33 'Ollama browser marker missing'
grep -q "'pentest'" "$BODY" || fail portal_v44 'Pentest model category marker missing'
grep -q "'unrestricted'" "$BODY" || fail portal_v45 'Unrestricted model category marker missing'
grep -q 'toggleGgufOnly' "$BODY" || fail portal_v45 'GGUF-only toggle marker missing'
CONTROL_REDIRECT="$(curl -sS -o /dev/null -w '%{http_code}|%{redirect_url}' "$BASE/ControlAIM" || true)"
[[ "$CONTROL_REDIRECT" == 308\|*/control ]] || fail portal_v45 "ControlAIM redirect mismatch: $CONTROL_REDIRECT"
sudo -n test -x /usr/local/sbin/aim-os-root-welcome || fail portal_v45 'Root welcome helper missing'
[[ "$(sudo -n stat -c '%a' /usr/local/sbin/aim-os-root-welcome 2>/dev/null || true)" == 700 ]] || fail portal_v45 'Root welcome helper is not root-only mode 0700'
grep -q 'Client API Key' "$BODY" || fail portal_v33 'API-key settings marker missing'
grep -q 'Network Configuration' "$BODY" || fail portal_v32 'v32 network configuration marker missing'
grep -q 'openFullTopology' "$BODY" || fail portal_v46 'Full topology action marker missing'
grep -q 'cluster-full-topology' "$BODY" || fail portal_v46 'Full topology anchor marker missing'
grep -q 'openNetworkSection' "$BODY" || fail portal_v46 'Network action marker missing'
grep -q 'network-action-tabs' "$BODY" || fail portal_v46 'Network action tabs marker missing'
grep -q 'aimModelCategory' "$BODY" || fail portal_v46 'Model filter persistence marker missing'
pass portal

# Provisioning can finish a few seconds before the coordinator's native heartbeat
# cache catches the repaired worker.  The AIM OS ClusterState + authenticated mTLS
# probe is authoritative, so explicitly reconcile and wait for Approved + Online
# convergence before validating overview/UI health.  This is not a blind sleep: each
# attempt exercises the same coordinator-to-worker path used for dispatch.
cluster_ready=0
last_cluster_detail=''
for attempt in $(seq 1 18); do
  if curl -fsS -X POST "$BASE/aim/v06/cluster/reconcile" -H "@$AUTH_HEADER" -H 'Content-Type: application/json' -d '{}' -o "$BODY"; then
    if detail="$(python3 - "$BODY" <<'PYCONVERGE'
import json,sys
x=json.load(open(sys.argv[1],encoding='utf-8'))
c=x.get('cluster') or {}
online=int(c.get('online_count') or 0)
approved=int(c.get('approved_count') or 0)
probed=int(x.get('probed') or 0)
print(f'approved={approved} online={online} probed={probed}')
raise SystemExit(0 if approved >= 1 and online >= 1 and probed >= 1 else 1)
PYCONVERGE
)"; then
      cluster_ready=1
      echo "AIM_OS_V081_CLUSTER_CONVERGED $detail"
      break
    else
      last_cluster_detail="$detail"
    fi
  else
    last_cluster_detail="reconcile HTTP request failed (attempt $attempt)"
  fi
  sleep 3
done
[[ "$cluster_ready" == 1 ]] || fail cluster_convergence "${last_cluster_detail:-worker did not become Approved + Online through authenticated reconcile}"
pass cluster_convergence

curl -fsS "$BASE/aim/v05/overview" -H "@$AUTH_HEADER" -o "$BODY" || fail overview 'overview HTTP request failed'
python3 - "$BODY" <<'PY' || fail overview 'overview contract assertion failed'
import json,sys
x=json.load(open(sys.argv[1],encoding='utf-8'))
assert x.get('version')=='0.8.1',x.get('version')
assert x.get('architecture')=='commercial-symbiotic-secure-stack-fabric',x.get('architecture')
assert x.get('invariant','').lower().find('approved online workers')>=0,x.get('invariant')
workers=x.get('workers') or []
assert workers,'no worker inventory after cluster reconcile'
w=next((r for r in workers if r.get('name')=='aim-os-worker'),workers[0])
assert str(w.get('agent_url') or '').startswith('https://'),w
assert w.get('healthy') is True,w
telemetry=x.get('telemetry') or {}; fabric=telemetry.get('fabric') or {}
assert fabric.get('includes_local_compute') is False,fabric
st=(x.get('coordinator') or {}).get('storage') or {}
for name in ('total_bytes','used_bytes','free_bytes','used_percent'):
    assert name in st,(name,st)
assert st.get('authoritative_data') is True,st
assert isinstance(telemetry.get('active_requests'),list),telemetry
assert isinstance(telemetry.get('recent_requests'),list),telemetry
for name in ('requests_processing','requests_deferred','total_tokens_observed'):
    assert name in fabric,(name,fabric)
print('overview-ok')
PY
pass overview

curl -fsS "$BASE/aim/v32/launchers" -H "@$AUTH_HEADER" -o "$BODY" || fail control_center_v32 'launcher registry request failed'
python3 - "$BODY" <<'PYV32LAUNCH' || fail control_center_v32 'launcher registry contract failed'
import json,sys
x=json.load(open(sys.argv[1],encoding='utf-8')); rows=x.get('items') or []
ids={r.get('id') for r in rows}
assert {'open-webui','openclaw','hermes'} <= ids,ids
for r in rows:
    if r.get('available'):
        assert str(r.get('launch_url') or '').startswith(('http://','https://')),r
PYV32LAUNCH
curl -fsS "$BASE/aim/v32/network" -H "@$AUTH_HEADER" -o "$BODY" || fail control_center_v32 'network inventory request failed'
python3 - "$BODY" <<'PYV32NET' || fail control_center_v32 'network inventory contract failed'
import json,sys
x=json.load(open(sys.argv[1],encoding='utf-8')); rows=x.get('items') or []
assert rows and rows[0].get('node_ref')=='coordinator',rows
assert isinstance(rows[0].get('pending_transactions'),list),rows[0]
assert 'interfaces' in rows[0],rows[0]
assert x.get('transactional') is True,x
assert int(x.get('rollback_seconds') or 0) >= 60,x
PYV32NET
curl -fsS "$BASE/aim/v32/optimization" -H "@$AUTH_HEADER" -o "$BODY" || fail control_center_v32 'optimization snapshot request failed'
python3 - "$BODY" <<'PYV32OPT' || fail control_center_v32 'optimization contract failed'
import json,sys
x=json.load(open(sys.argv[1],encoding='utf-8'))
assert (x.get('context') or {}).get('token_ceiling') is None,x.get('context')
assert (x.get('secure_sharding') or {}).get('policy'),x.get('secure_sharding')
assert 'fit' in x,x
PYV32OPT
pass control_center_v32

curl -fsS "$BASE/aim/v33/security/api-key" -H "@$AUTH_HEADER" -o "$BODY" || fail control_center_v33 'API-key status request failed'
python3 - "$BODY" <<'PYV33KEY' || fail control_center_v33 'API-key status contract failed'
import json,sys
x=json.load(open(sys.argv[1],encoding='utf-8'))
assert x.get('configured') is True,x
assert isinstance(x.get('fingerprint'),str) and len(x.get('fingerprint'))==16,x
assert x.get('persistent_path')=='/etc/aim-mesh/aim.env',x
assert 'api_key' not in x and 'key' not in x,x
PYV33KEY
pass control_center_v33

curl -fsS "$BASE/aim/v07/fabric/status" -H "@$AUTH_HEADER" -o "$BODY" || fail symbiotic_fabric 'fabric status HTTP request failed'
python3 - "$BODY" <<'PY' || fail symbiotic_fabric 'fabric status contract assertion failed'
import json,sys
x=json.load(open(sys.argv[1],encoding='utf-8'))
assert x.get('version')=='0.8.1',x
assert x.get('architecture')=='commercial-symbiotic-secure-stack-fabric',x.get('architecture')
sec=x.get('security') or {}
assert sec.get('mtls_worker_control') is True,sec
assert sec.get('signed_workload_leases') is True,sec
assert sec.get('raw_rpc_network_exposure') is False,sec
m=x.get('mesh_membership') or {}
rows=m.get('members') or []
assert rows, m
eligible=m.get('online_approved') or []
assert eligible,'no Approved + Online AIM Mesh member'
assert m.get('discovery_requires_approval') is True,m
assert int(m.get('stale_seconds') or 0)==86400,m
print('fabric-ok')
PY
pass symbiotic_fabric

curl -fsS "$BASE/aim/v06/cluster" -H "@$AUTH_HEADER" -o "$BODY" || fail membership 'cluster status HTTP request failed'
python3 - "$BODY" <<'PY' || fail membership 'cluster contract assertion failed'
import json,sys
x=json.load(open(sys.argv[1],encoding='utf-8'))
def require(name, ok, actual):
    if not ok:
        raise SystemExit(f'cluster contract mismatch: {name}={actual!r}')
require('mode', x.get('mode')=='cluster', x.get('mode'))
require('approved_count', int(x.get('approved_count') or 0)>=1, x.get('approved_count'))
require('online_count', int(x.get('online_count') or 0)>=1, x.get('online_count'))
p=x.get('policy') or {}
require('policy.cluster_coordinator_executes_inference', p.get('cluster_coordinator_executes_inference') is False, p.get('cluster_coordinator_executes_inference','<missing>'))
require('policy.offline_workers_eligible', p.get('offline_workers_eligible') is False, p.get('offline_workers_eligible','<missing>'))
require('policy.discovered_workers_require_approval', p.get('discovered_workers_require_approval') is True, p.get('discovered_workers_require_approval','<missing>'))
require('policy.raw_rpc_network_exposure', p.get('raw_rpc_network_exposure') is False, p.get('raw_rpc_network_exposure','<missing>'))
print('cluster-ok')
PY
pass membership

for s in aim-os-llama.service aim-mesh-agent.service aim-os-compute-rpc.service aim-os-execution-llama.service; do
  if systemctl is-active --quiet "$s" 2>/dev/null; then fail coordinator_compute_service "$s active"; fi
done
systemctl is-active --quiet aim-mesh-coordinator.service || fail coordinator_service inactive
pass coordinator_broker_only
if systemctl is-active --quiet ollama.service 2>/dev/null; then
  curl -fsS http://127.0.0.1:11434/api/version >/dev/null || fail ollama_management 'Ollama service is active but loopback API is unavailable'
  if command -v ss >/dev/null 2>&1 && ss -ltnH 2>/dev/null | grep -Eq '(^|[[:space:]])(0\.0\.0\.0|\[::\]):11434([[:space:]]|$)'; then
    fail ollama_management 'Ollama management API is exposed beyond loopback on a Cluster Coordinator'
  fi
  pass ollama_management
fi

curl -fsS "$BASE/aim/v05/runtimes" -H "@$AUTH_HEADER" -o "$BODY" || fail runtime_policy 'runtime status HTTP request failed'
python3 - "$BODY" <<'PY' || fail runtime_policy 'runtime policy assertion failed'
import json,sys
x=json.load(open(sys.argv[1],encoding='utf-8')); rows=x.get('items') or []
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
print('runtime-policy-ok')
PY
pass runtime_policy
if command -v llama >/dev/null 2>&1; then
  for b in llama llama-cli llama-server llama-bench; do
    resolved="$(readlink -f "$(command -v "$b")" 2>/dev/null || true)"
    [[ "$resolved" == /opt/llama.cpp/* ]] || fail coordinator_runtime_loader "$b resolves to ${resolved:-missing}"
    missing="$(ldd "$resolved" 2>&1 | awk '/=> not found/{print}' || true)"
    [[ -z "$missing" ]] || fail coordinator_runtime_loader "$b unresolved dependencies: $missing"
  done
  python3 - <<'PYRUNTIME' || fail coordinator_runtime_loader 'runtime layout marker invalid or missing'
import json
from pathlib import Path
x=json.loads(Path('/opt/llama.cpp/.aim-os-runtime-layout.json').read_text(encoding='utf-8'))
assert x.get('build_tree_relocatable') is True,x
assert x.get('loader_contract')=='$ORIGIN',x
PYRUNTIME
else
  systemctl is-active --quiet ollama.service || fail coordinator_runtime_loader 'neither AIM-managed llama.cpp tooling nor healthy Ollama management runtime is available'
fi
pass coordinator_runtime_loader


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
pass gguf_registry_recovery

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
pass dispatch_post_probe_state


# Private fabric credentials are intentionally unreadable to the interactive Vagrant
# user. Resolve the currently approved/online worker endpoint from the authoritative
# cluster state so this validation remains correct after DHCP/static re-addressing.
curl -fsS "$BASE/aim/v06/cluster" -H "@$AUTH_HEADER" -o "$BODY" || fail mtls_worker_control "cluster endpoint lookup failed"
WORKER_FABRIC_ORIGIN="$(python3 - "$BODY" <<'PYWORKERURL'
import ipaddress,json,sys,urllib.parse
x=json.load(open(sys.argv[1],encoding='utf-8'))
rows=x.get('online_workers') or []
if not rows:
    rows=[r for r in (x.get('workers') or []) if r.get('approved') and r.get('state')=='online']
for r in rows:
    raw=str(r.get('fabric_endpoint') or r.get('agent_url') or '').strip()
    if not raw:
        continue
    u=urllib.parse.urlsplit(raw)
    if u.scheme!='https' or not u.hostname:
        continue
    try:
        ipaddress.ip_address(u.hostname)
    except ValueError:
        pass
    host=f'[{u.hostname}]' if ':' in u.hostname else u.hostname
    port=u.port or 443
    print(f'https://{host}:{port}')
    raise SystemExit(0)
raise SystemExit('no approved online worker exposes a valid HTTPS fabric endpoint')
PYWORKERURL
)" || fail mtls_worker_control "could not resolve current worker mTLS endpoint"
[[ -n "$WORKER_FABRIC_ORIGIN" ]] || fail mtls_worker_control "resolved worker mTLS endpoint is empty"
sudo -n -u aimmesh env AIM_MESH_STATE_DIR=/var/lib/aim-mesh /opt/aim-mesh/.venv/bin/python \
  -m aim_mesh.fabric_selftest \
  --url "${WORKER_FABRIC_ORIGIN}/aim/v05/node/status" \
  --env-file /etc/aim-mesh/aim.env >"$MTLS_OUT" || { cat "$MTLS_OUT" >&2 || true; fail mtls_worker_control "service-account fabric self-test failed at ${WORKER_FABRIC_ORIGIN}"; }
grep -q '^AIM_MTLS_WORKER_OK$' "$MTLS_OUT" || fail mtls_worker_control "success marker missing"
pass coordinator_fabric_identity
pass mtls_worker_control

# Exercise the Control Center worker inventory path itself. This route must use
# the same coordinator mTLS identity as the lower-level fabric executor.
curl -fsS "$BASE/aim/v05/workers" -H "@$AUTH_HEADER" -o "$BODY" || fail control_center_worker_mtls "worker inventory request failed"
python3 - "$BODY" <<'PY'
import json,sys
x=json.load(open(sys.argv[1],encoding='utf-8'))
rows=x.get('items') or []
assert rows,'no worker inventory'
w=next((r for r in rows if r.get('name')=='aim-os-worker'),rows[0])
assert not w.get('compute_error'),w.get('compute_error')
assert isinstance(w.get('compute'),dict) and w.get('compute'),w
assert str(w.get('agent_url') or '').startswith('https://'),w.get('agent_url')
print('control-center-worker-mtls-ok')
PY
pass control_center_worker_mtls


curl -fsS "$BASE/aim/v08/commercial/status" -H "@$AUTH_HEADER" -o "$BODY" || fail commercial_status 'commercial status HTTP request failed'
python3 - "$BODY" <<'VERIFYCOMMERCIAL' || fail commercial_status 'commercial status contract assertion failed'
import json,sys
x=json.load(open(sys.argv[1])); assert x.get('version')=='0.8.1',x; assert x.get('architecture')=='commercial-symbiotic-fabric',x
assert x.get('trust') is not None,x
assert x.get('ha') is not None,x
print('AIM_OS_V081_COMMERCIAL_STATUS_OK')
VERIFYCOMMERCIAL
curl -fsS "$BASE/aim/v15/ota/status" -H "@$AUTH_HEADER" >/dev/null || fail ota_status 'AIM Mesh v0.15 OTA status endpoint failed'
echo AIM_MESH_V015_OTA_STATUS_OK
curl -fsS "$BASE/aim/v15/stack/transports" -H "@$AUTH_HEADER" >/dev/null || fail stack_transport_status 'AIM Mesh v0.15 stack transport endpoint failed'
echo AIM_MESH_V015_STACK_TRANSPORT_OK
echo AIM_OS_V081_COMPLETE
