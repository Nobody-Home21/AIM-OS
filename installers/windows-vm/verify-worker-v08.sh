#!/usr/bin/env bash
set -Eeuo pipefail
fail(){ printf 'AIM_OS_V081_WORKER_CHECK_FAILED check=%s detail=%s\n' "$1" "${2:-unspecified}" >&2; exit 1; }
pass(){ printf 'AIM_OS_V081_WORKER_CHECK_OK check=%s\n' "$1"; }
envval(){ awk -F= -v k="$1" '$1==k{print substr($0,index($0,"=")+1);exit}' /etc/aim-mesh/aim.env 2>/dev/null || true; }
[[ "$(id -u)" -eq 0 ]] || fail privilege 'run under sudo/root'
ROLE="$(envval AIM_OS_ROLE)"; MODE="$(envval AIM_OS_MODE)"; ADV="$(envval AIM_ADVERTISE_HOST)"; KEY="$(envval AIM_CLUSTER_KEY)"
[[ "$ROLE" == worker && "$MODE" == cluster ]] || fail role "role=$ROLE mode=$MODE"; pass role
[[ -n "$ADV" && -n "$KEY" ]] || fail env 'advertise host or cluster key missing'; pass env
[[ "$(/opt/aim-mesh/.venv/bin/python -c 'import aim_mesh;print(aim_mesh.__version__)')" == 0.15.2 ]] || fail mesh_version; pass mesh_version
for f in device.crt device-ed25519.pem cluster-ca.crt lease-signing-public.pem; do [[ -r "/var/lib/aim-mesh/fabric/$f" ]] || fail fabric_credentials "$f missing"; done; pass fabric_credentials
systemctl is-active --quiet aim-mesh-agent.service || fail agent_service inactive; pass agent_service
systemctl is-active --quiet aim-os-privileged-broker.service || fail privileged_broker inactive
[[ ! -e /etc/sudoers.d/aim-os-v05 ]] || fail privileged_broker 'legacy aimmesh sudoers entitlement still present'
NNP="$(systemctl show -p NoNewPrivileges --value aim-mesh-agent.service 2>/dev/null || true)"
[[ "$NNP" == no && "$(systemctl show -p User --value aim-mesh-agent.service)" == root ]] || fail privileged_broker "worker trusted root access policy is not enabled (observed=${NNP:-missing})"
setpriv --reuid=aimmesh --regid=aimmesh --init-groups --no-new-privs /opt/aim-mesh/.venv/bin/python - <<'PYBROKER'
from aim_mesh.privileged_client_v14 import run_helper
r=run_helper(['unit','status'],timeout=20)
assert r.returncode==0,(r.returncode,r.stdout,r.stderr)
PYBROKER
pass privileged_broker
UNIT=/etc/systemd/system/aim-mesh-agent.service; grep -Fq -- '--ssl-cert-reqs 2' "$UNIT" || fail mtls_unit 'client cert requirement missing'; grep -Fq -- "--advertise-host $ADV" "$UNIT" || fail advertise_unit "$ADV missing"; pass mtls_unit
BODY="$(mktemp)"; AUTH_HEADER="$(mktemp)"
chmod 0600 "$AUTH_HEADER"
printf 'Authorization: Bearer %s\n' "$KEY" >"$AUTH_HEADER"
TLS=(--cacert /var/lib/aim-mesh/fabric/cluster-ca.crt --cert /var/lib/aim-mesh/fabric/device.crt --key /var/lib/aim-mesh/fabric/device-ed25519.pem -H "@$AUTH_HEADER")
cleanup(){ rm -f -- "$BODY" "$AUTH_HEADER"; }
trap cleanup EXIT
HTTP="$(curl -sS -o "$BODY" -w '%{http_code}' "https://127.0.0.1:7811/aim/v05/node/status" "${TLS[@]}")"; [[ "$HTTP" == 200 ]] || { cat "$BODY" >&2; fail node_status "HTTP $HTTP"; }
python3 - "$BODY" "$ADV" <<'PY'
import json,sys
x=json.load(open(sys.argv[1],encoding='utf-8')); adv=sys.argv[2]
assert x.get('version')=='0.8.1',x
assert x.get('role')=='worker' and x.get('plane')=='compute',x
assert x.get('advertise_host')==adv,x
compute=x.get('compute') or {}; leader=compute.get('llama_worker') or {}; rpc=compute.get('llama_rpc') or {}
assert leader.get('installed') is True,leader
assert leader.get('ready') is True,leader
assert leader.get('state') in {'idle-on-demand','active'},leader
assert rpc.get('allowed_by_policy') is False,rpc
assert rpc.get('running') is False,rpc
PY
pass node_status
# A connection without a client certificate must not be able to use the worker control plane.
NO_CERT="$(curl -sS -o /dev/null -w '%{http_code}' --cacert /var/lib/aim-mesh/fabric/cluster-ca.crt -H "@$AUTH_HEADER" https://127.0.0.1:7811/aim/v05/node/status 2>/dev/null || true)"
[[ "$NO_CERT" != 200 ]] || fail mtls_required 'worker accepted a client without mTLS certificate'; pass mtls_required
HTTP="$(curl -sS -o "$BODY" -w '%{http_code}' https://127.0.0.1:7811/aim/v1/fabric/tunnels/status "${TLS[@]}")"; [[ "$HTTP" == 200 ]] || { cat "$BODY" >&2; fail secure_tunnel_status "HTTP $HTTP"; }
python3 - "$BODY" <<'PY'
import json,sys
x=json.load(open(sys.argv[1],encoding='utf-8')); srv=x.get('server') or {}
assert srv.get('enabled') is True,x
assert srv.get('mtls_required') is True,x
assert srv.get('lease_required') is True,x
PY
pass secure_tunnel
for s in aim-mesh-coordinator.service aim-os-llama.service ollama.service docker.service docker.socket; do if systemctl is-active --quiet "$s" 2>/dev/null; then fail persistent_service "$s active"; fi; done; pass compute_only
for b in llama-server ggml-rpc-server; do
  resolved="$(readlink -f "$(command -v "$b")" 2>/dev/null || true)"
  [[ "$resolved" == /opt/aim-os/compute/llama.cpp/* ]] || fail worker_binary_provenance "$b resolves to ${resolved:-missing}"
  missing="$(ldd "$resolved" 2>&1 | awk '/=> not found/{print}' || true)"
  [[ -z "$missing" ]] || fail worker_runtime_loader "$b unresolved dependencies: $missing"
done
python3 - <<'PYRUNTIME' || fail worker_runtime_loader 'runtime layout marker invalid or missing'
import json
from pathlib import Path
p=Path('/opt/aim-os/compute/llama.cpp/.aim-os-runtime-layout.json')
x=json.loads(p.read_text(encoding='utf-8'))
assert x.get('build_tree_relocatable') is True,x
assert x.get('loader_contract')=='$ORIGIN',x
PYRUNTIME
pass worker_runtime_loader
if [[ -f /etc/systemd/system/aim-os-execution-llama.service ]] && systemctl is-enabled --quiet aim-os-execution-llama.service 2>/dev/null; then fail worker_boot_policy 'on-demand execution service must not be boot-enabled'; fi
pass worker_boot_policy
if [[ -f /etc/systemd/system/aim-os-execution-llama.service ]]; then
  exec_line="$(systemctl cat aim-os-execution-llama.service 2>/dev/null | awk -F= '/^ExecStart=/{print substr($0,11); exit}')"
  [[ "$exec_line" == *"--ctx-size 0"* && "$exec_line" == *"--fit on"* && "$exec_line" == *"--fit-ctx 1"* && "$exec_line" == *"--n-predict -1"* && "$exec_line" == *"--parallel 1"* ]] || fail worker_context_policy "stale or unexpected execution context policy (repair must clear pre-v30 per-request units): $exec_line"
fi
pass worker_context_policy
for b in llama llama-cli llama-bench; do
  if command -v "$b" >/dev/null 2>&1; then
    resolved="$(readlink -f "$(command -v "$b")" 2>/dev/null || true)"
    [[ "$resolved" != /opt/aim-os/compute/llama.cpp/* ]] || fail worker_profile "management tool $b incorrectly resolves into worker compute tree"
  fi
done
[[ ! -e /opt/aim-os/compute/llama.cpp/.aim-os-https-enabled ]] || fail worker_profile 'worker compute tree carries obsolete HTTPS-management marker'
pass worker_execution_profile
if systemctl is-active --quiet aim-os-compute-rpc.service 2>/dev/null; then fail raw_rpc_service 'raw network RPC service active'; fi
if ss -ltn 2>/dev/null | awk '{print $4}' | grep -Eq '(^|:)50052$' && ss -ltn 2>/dev/null | awk '$4 ~ /:50052$/ {print $4}' | grep -Ev '127\.0\.0\.1:50052|\[::1\]:50052' >/dev/null; then fail raw_rpc_exposure '50052 exposed beyond loopback'; fi
HTTP="$(curl -sS -o "$BODY" -w '%{http_code}' https://127.0.0.1:7811/aim/v05/node/compute "${TLS[@]}")"; [[ "$HTTP" == 200 ]] || fail raw_rpc_policy "compute status HTTP $HTTP"
python3 - "$BODY" <<'PY'
import json,sys
x=json.load(open(sys.argv[1])); r=((x.get('llama_rpc') or {}))
assert r.get('allowed_by_policy') is False,r
assert r.get('endpoint') is None,r
assert r.get('secure_tunnel_behavior')=='ephemeral-loopback-only',r
PY
pass raw_rpc_policy
HTTP="$(curl -sS -o "$BODY" -w '%{http_code}' https://127.0.0.1:7811/aim/v05/node/activity "${TLS[@]}")"; [[ "$HTTP" == 200 ]] || fail activity "HTTP $HTTP"
python3 - "$BODY" <<'PY'
import json,sys
x=json.load(open(sys.argv[1],encoding='utf-8'))
assert isinstance(x.get('active_jobs'),int),x
assert isinstance(x.get('active_inference_requests'),int),x
assert isinstance(x.get('active_execution_reservations'),int),x
assert isinstance(x.get('active_workloads'),int),x
assert x.get('active_workloads')==x.get('active_jobs')+max(x.get('active_inference_requests'),x.get('active_execution_reservations')),x
d=x.get('disk') or {}
assert all(k in d for k in ('total_bytes','used_bytes','free_bytes','used_percent')),d
assert int(d.get('total_bytes') or 0) >= int(d.get('used_bytes') or 0) >= 0,d
PY
pass activity
echo AIM_OS_V081_COMPUTE_WORKER_OK


curl -fsS "https://127.0.0.1:7811/aim/v15/trust/status" "${TLS[@]}" >/dev/null && pass worker_trust
curl -fsS "https://127.0.0.1:7811/aim/v15/ha/status" "${TLS[@]}" >/dev/null && pass worker_ha
curl -fsS "https://127.0.0.1:7811/aim/v15/stack/transports" "${TLS[@]}" >/dev/null && pass stack_transport
printf '%s\n' AIM_MESH_V015_WORKER_TRUST_OK
