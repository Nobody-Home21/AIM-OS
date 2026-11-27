from __future__ import annotations
from . import role_policy_v59 as node_policy

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import math
import os
import re
import socket
import struct
import threading
import tempfile
import time
import uuid
import urllib.parse
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from .central_services_v05 import llama_models, ollama_models_sync, all_models
from .fabric_http import coordinator_worker_client
from .fabric_leases import FabricLeaseVerifier
from .adaptive_fabric_v56 import ReservationPool,profile_key,capacity
from .fabric_identity import DeviceIdentity
from .identity import load_or_create_node_id
from .privileged_client_v14 import run_helper

_admission_logger = logging.getLogger(__name__)
V06_VERSION = '0.8.1'
STATE_ROOT = Path(os.getenv('AIM_MESH_STATE_DIR') or '/var/lib/aim-mesh')
CLUSTER_STATE_PATH = STATE_ROOT / 'cluster-v06.json'
ARTIFACT_INDEX_PATH = Path('/var/lib/aim-os/models/artifacts-v06.json')
DISCOVERY_PORT = int(os.getenv('AIM_DISCOVERY_PORT', '7819'))
STALE_SECONDS = int(os.getenv('AIM_WORKER_STALE_SECONDS', '86400'))
OFFLINE_AFTER_SECONDS = int(os.getenv('AIM_WORKER_OFFLINE_SECONDS', '45'))
HELPER = '/usr/local/sbin/aim-os-node-helper-v05'


def _mesh_membership(app):
    return getattr(app.state, 'membership', None)


def _fabric_lease_signer(app):
    return getattr(app.state, 'fabric_leases', None)


def _issue_fabric_lease(app, *, operation: str, target_node_id: str, request_id: str, source_node_id: str = 'coordinator', claims: dict[str, Any] | None = None, ttl_seconds: int = 180) -> str:
    claims=dict(claims or {})
    ha=getattr(app.state,'ha',None)
    if str(os.getenv('AIM_HA_ENABLED','0')).lower() in {'1','true','yes','on'}:
        if operation not in {'reservation-release','rpc-stop','kv-read','tunnel-close'} and (ha is None or not ha.leader_valid()):raise HTTPException(503,'Coordinator no longer holds quorum authority')
        if ha is not None and operation not in {'reservation-release','rpc-stop','kv-read','tunnel-close'}:claims.update({'ha_term':int(ha.data.get('term') or 0),'authority_deadline':float(ha.data.get('leader_lease_expires') or 0)})
    signer = _fabric_lease_signer(app)
    if signer is None:
        # AIM OS 0.8.1 ships AIM Mesh v0.15.2 and requires asymmetric workload
        # leases. Do not silently downgrade to an admin-key/HMAC compatibility
        # token if fabric identity initialization failed.
        raise HTTPException(503, 'AIM Fabric workload-lease signer is unavailable; refusing unsigned/legacy workload dispatch')
    return signer.issue(
        operation=operation,
        target_node_id=target_node_id,
        source_node_id=source_node_id,
        request_id=request_id,
        ttl_seconds=ttl_seconds,
        claims=claims or {},
    )


def _verify_fabric_lease(app, token: str, *, operation: str, target_node_id: str, source_node_id: str | None = None) -> dict[str, Any] | None:
    signer = _fabric_lease_signer(app)
    if signer is None:
        return None
    try:
        return FabricLeaseVerifier(signer.public_pem).verify(
            token,
            operation=operation,
            target_node_id=target_node_id,
            source_node_id=source_node_id,
        )
    except Exception:
        return None

def _member_eligible(app, node_id: str, state: 'ClusterState' | None = None) -> bool:
    membership = _mesh_membership(app)
    if membership is not None:
        try:
            return bool(membership.eligible(node_id))
        except Exception:
            return False
    if state is None:
        return False
    rec = state.data.get('workers', {}).get(node_id) or {}
    return bool(rec.get('approved') and rec.get('state') == 'online')

def _jsonable(value: Any) -> Any:
    if hasattr(value, 'model_dump'):
        return value.model_dump()
    if hasattr(value, 'dict'):
        return value.dict()
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if hasattr(value, '__dict__'):
        return {k: _jsonable(v) for k, v in vars(value).items() if not k.startswith('_')}
    return value


def _atomic_write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, raw = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=str(path.parent))
    os.close(fd)
    tmp = Path(raw)
    try:
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding='utf-8')
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _bearer(request: Request) -> str:
    auth = request.headers.get('authorization') or ''
    return auth[7:] if auth.startswith('Bearer ') else ''


def _require_admin(app, request: Request) -> None:
    raw = _bearer(request)
    if getattr(app.state, 'security', None) and app.state.security.verify_admin(raw):
        return
    rbac = getattr(app.state, 'rbac', None)
    principal = rbac.verify(raw) if rbac and raw else None
    if not principal or not rbac.allowed(principal, '*'):
        raise HTTPException(403, 'Administrator permission required')


def _require_cluster(app, request: Request) -> None:
    supplied = _bearer(request)
    expected = str(getattr(app.state, 'cluster_key', '') or '')
    if not expected or not supplied or not hmac.compare_digest(supplied, expected):
        raise HTTPException(403, 'Cluster authentication required')


def _env_value(key: str) -> str:
    # Client API-key rotation must take effect without a coordinator process restart.
    if key == 'AIM_INTERFACE_KEY':
        try:
            for line in Path('/etc/aim-mesh/aim.env').read_text(encoding='utf-8').splitlines():
                if line.startswith(key + '='):
                    return line.split('=', 1)[1].strip()
        except Exception:
            pass
    value = str(os.getenv(key) or '').strip()
    if value:
        return value
    try:
        for line in Path('/etc/aim-mesh/aim.env').read_text(encoding='utf-8').splitlines():
            if line.startswith(key + '='):
                return line.split('=', 1)[1].strip()
    except Exception:
        pass
    return ''


def _require_interface_or_admin(app, request: Request) -> None:
    supplied = _bearer(request)
    interface_key = _env_value('AIM_INTERFACE_KEY')
    if interface_key and supplied and hmac.compare_digest(supplied, interface_key):
        return
    _require_admin(app, request)


def _run_role_transaction(target: str) -> dict[str, Any]:
    p = run_helper(['unit', 'convert', target], timeout=120)
    if p.returncode != 0:
        raise RuntimeError((p.stdout + p.stderr)[-2000:] or f'role conversion to {target} failed')
    text = (p.stdout or '').strip().splitlines()
    if text:
        try:
            return json.loads(text[-1])
        except Exception:
            pass
    return {'transaction': 'committed', 'target': target}


def _native_nodes(app) -> list[dict[str, Any]]:
    raw = getattr(app.state, 'nodes', {}) or {}
    values = raw.values() if isinstance(raw, dict) else raw
    return [_jsonable(v) for v in values]


def _machine_id() -> str:
    for p in (Path('/etc/machine-id'), Path('/var/lib/dbus/machine-id')):
        try:
            value = p.read_text(encoding='utf-8').strip()
            if value:
                return value
        except Exception:
            pass
    return socket.gethostname()


def _fingerprint() -> str:
    # Legacy display fingerprint retained for state compatibility.
    return hashlib.sha256(('aim-os:' + _machine_id()).encode()).hexdigest()[:24]

def _local_node_id() -> str:
    return str(load_or_create_node_id(STATE_ROOT))

def _device_fingerprint() -> str:
    try:
        return DeviceIdentity(STATE_ROOT / 'fabric').fingerprint
    except Exception:
        return _fingerprint()


def _ensure_pairing_code() -> dict[str, Any]:
    path=STATE_ROOT/'pairing-v06.json'
    try:
        data=json.loads(path.read_text(encoding='utf-8'))
        if isinstance(data,dict) and data.get('code') and not data.get('used'):
            return data
    except Exception:
        pass
    code=base64.b32encode(os.urandom(10)).decode('ascii').rstrip('=')
    data={'code':code,'created_at':time.time(),'used':False}
    _atomic_write(path,data)
    return data


def _pairing_key(code: str, salt: bytes) -> bytes:
    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=250000).derive(code.encode('utf-8'))

def _encrypt_pairing_envelope(code: str, payload: dict[str, Any]) -> dict[str, str | int]:
    salt=os.urandom(16); nonce=os.urandom(12); aad=b'AIM-PAIR-V07'
    raw=json.dumps(payload,separators=(',',':'),sort_keys=True).encode('utf-8')
    cipher=ChaCha20Poly1305(_pairing_key(code,salt)).encrypt(nonce,raw,aad)
    return {'v':1,'salt':base64.b64encode(salt).decode('ascii'),'nonce':base64.b64encode(nonce).decode('ascii'),'ciphertext':base64.b64encode(cipher).decode('ascii')}

def _decrypt_pairing_envelope(code: str, envelope: dict[str, Any]) -> dict[str, Any]:
    if int(envelope.get('v') or 0)!=1:
        raise ValueError('unsupported pairing envelope version')
    salt=base64.b64decode(str(envelope.get('salt') or ''),validate=True)
    nonce=base64.b64decode(str(envelope.get('nonce') or ''),validate=True)
    cipher=base64.b64decode(str(envelope.get('ciphertext') or ''),validate=True)
    raw=ChaCha20Poly1305(_pairing_key(code,salt)).decrypt(nonce,cipher,b'AIM-PAIR-V07')
    data=json.loads(raw.decode('utf-8'))
    if not isinstance(data,dict): raise ValueError('pairing envelope payload must be an object')
    return data

def _url_host(host: str) -> str:
    host = str(host or '').strip()
    return f'[{host}]' if ':' in host and not host.startswith('[') else host


def _private_ip_for(peer_url: str | None = None) -> str:
    host = ''
    if peer_url:
        try:
            host = urlparse(peer_url).hostname or ''
        except Exception:
            pass
    targets = [host] if host else []
    targets += ['192.168.56.1', '10.255.255.1', '8.8.8.8']
    for target in targets:
        if not target:
            continue
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((target, 9))
            value = s.getsockname()[0]
            if value and not value.startswith('127.'):
                return value
        except Exception:
            pass
        finally:
            s.close()
    try:
        for value in socket.gethostbyname_ex(socket.gethostname())[2]:
            if value and not value.startswith('127.'):
                return value
    except Exception:
        pass
    return '127.0.0.1'


def _node_id(node: dict[str, Any]) -> str:
    return str(node.get('node_id') or node.get('id') or node.get('fingerprint') or node.get('name') or '').strip()


def _capacity_score(activity: dict[str, Any], compute: dict[str, Any]) -> float:
    cpu = activity.get('cpu') or {}
    memory = activity.get('memory') or {}
    accels = activity.get('accelerators') or []
    cpu_cores = float(cpu.get('logical_cores') or 0)
    cpu_free = max(0.0, 100.0 - float(cpu.get('utilization_percent') or 0)) / 100.0
    avail_gb = float(memory.get('available_bytes') or 0) / (1024 ** 3)
    vram_free_gb = 0.0
    for a in accels:
        total = float(a.get('memory_total_mb') or a.get('memory_total') or 0)
        used = float(a.get('memory_used_mb') or a.get('memory_used') or 0)
        vram_free_gb += max(0.0, total - used) / 1024.0
    # Prefer the worker's unified workload count introduced in 0.8.1 v23.
    # Falling back to management jobs alone made a worker actively generating
    # tokens look idle to the scheduler.
    raw_workloads = activity.get('active_workloads')
    if raw_workloads is None:
        raw_workloads = float(activity.get('active_jobs') or 0) + max(float(activity.get('active_inference_requests') or 0), float(activity.get('active_execution_reservations') or 0))
    active_workloads = float(raw_workloads or 0)
    rpc_bonus = 8.0 if bool((compute.get('llama_rpc') or {}).get('healthy')) else 0.0
    leader_bonus = 12.0 if bool((compute.get('llama_worker') or {}).get('installed')) else 0.0
    return round(cpu_cores * cpu_free + avail_gb * 1.5 + vram_free_gb * 5.0 + rpc_bonus + leader_bonus - active_workloads * 10.0, 3)


class ClusterState:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.mesh_membership = None
        self.data: dict[str, Any] = {
            'version': V06_VERSION,
            'mode': os.getenv('AIM_OS_MODE', 'solo').strip().lower() or 'solo',
            'workers': {},
            'discovered': {},
            'migration_complete': False,
            'updated_at': time.time(),
            'stale_after_seconds': STALE_SECONDS,
            'role_transaction': {'state': 'idle', 'updated_at': time.time()},
            'coordinator_cluster_policy_committed': False,
        }
        try:
            raw = json.loads(CLUSTER_STATE_PATH.read_text(encoding='utf-8'))
            if isinstance(raw, dict):
                self.data.update(raw)
        except Exception:
            pass
        if self.data.get('mode') not in {'solo', 'cluster'}:
            self.data['mode'] = 'solo'
        self.data['mode']=node_policy.control_plane_mode(self.data['mode'])
        self.save()

    def bind_mesh_membership(self, membership) -> None:
        self.mesh_membership = membership
        self.sync_mesh_membership()

    def sync_mesh_membership(self) -> None:
        membership = self.mesh_membership
        if membership is None:
            return
        try:
            snap = membership.snapshot()
        except Exception:
            return
        with self.lock:
            workers = self.data.setdefault('workers', {})
            for member in snap.get('members', []):
                nid = str(member.get('node_id') or '').strip()
                if not nid:
                    continue
                rec = workers.get(nid, {})
                rec.update({
                    'node_id': nid,
                    'name': member.get('name') or rec.get('name') or nid,
                    'agent_url': member.get('fabric_endpoint') or member.get('agent_url') or rec.get('agent_url'),
                    'fabric_endpoint': member.get('fabric_endpoint') or rec.get('fabric_endpoint'),
                    'fingerprint': member.get('fingerprint') or rec.get('fingerprint'),
                    'approved': bool(member.get('approved')),
                    'state': member.get('state') or ('online' if member.get('approved') else 'pending'),
                    'last_seen': member.get('last_seen') or rec.get('last_seen'),
                    'approved_at': member.get('approved_at') or rec.get('approved_at'),
                    'unit_role': member.get('unit_role') or rec.get('unit_role'),
                    'unit_mode': member.get('unit_mode') or rec.get('unit_mode'),
                    'membership_source': 'aim-mesh-v014',
                })
                workers[nid] = rec
            self.data['migration_complete'] = True
            if any(bool(r.get('approved')) for r in workers.values()):
                self.data['mode'] = 'cluster'
            self.save()

    def save(self) -> None:
        with self.lock:
            self.data['version'] = V06_VERSION
            self.data['updated_at'] = time.time()
            _atomic_write(CLUSTER_STATE_PATH, self.data)

    def transaction(self, state: str, *, operation: str = '', node_id: str = '', detail: str = '') -> None:
        with self.lock:
            self.data['role_transaction'] = {
                'state': state, 'operation': operation, 'node_id': node_id,
                'detail': detail[:1000], 'updated_at': time.time(),
            }
            self.save()

    def set_cluster_policy_committed(self, value: bool) -> None:
        with self.lock:
            self.data['coordinator_cluster_policy_committed'] = bool(value)
            self.save()

    def sync_native(self, nodes: list[dict[str, Any]]) -> None:
        self.sync_mesh_membership()
        now = time.time()
        with self.lock:
            workers = self.data.setdefault('workers', {})
            first_migration = not bool(self.data.get('migration_complete'))
            seen: set[str] = set()
            for node in nodes:
                nid = _node_id(node)
                if not nid:
                    continue
                seen.add(nid)
                rec = workers.get(nid)
                if rec is None:
                    # Nodes already enrolled before 0.6 are trusted as a one-time
                    # migration. New discoveries after migration are pending.
                    rec = {
                        'node_id': nid,
                        'name': node.get('name') or nid,
                        'agent_url': node.get('agent_url'),
                        'approved': bool(first_migration),
                        'source': 'migration-existing' if first_migration else 'native-discovery',
                        'state': 'online' if first_migration else 'pending',
                        'first_seen': now,
                        'last_seen': now if first_migration else None,
                        'approved_at': now if first_migration else None,
                    }
                    workers[nid] = rec
                else:
                    rec['name'] = node.get('name') or rec.get('name') or nid
                    rec['agent_url'] = node.get('agent_url') or rec.get('agent_url')
                    rec['native'] = node
                    if rec.get('state') in {'removed_stale', 'removed_manual'}:
                        rec['approved'] = False
                        rec['state'] = 'pending'
                        rec['source'] = 'rediscovery'
                        rec['rediscovered_at'] = now
                rec['native'] = node
            self.data['migration_complete'] = True
            self._stale_locked(now)
            if any(bool(r.get('approved')) for r in workers.values()):
                self.data['mode'] = 'cluster'
            self.save()

    def discover(self, payload: dict[str, Any], addr: str = '') -> None:
        nid = _node_id(payload)
        if not nid or nid == _local_node_id():
            return
        now = time.time()
        with self.lock:
            d = self.data.setdefault('discovered', {})
            item = d.get(nid, {})
            item.update({
                'node_id': nid,
                'name': payload.get('name') or nid,
                'fingerprint': payload.get('fingerprint') or nid,
                'role': payload.get('role'),
                'mode': payload.get('mode'),
                'agent_url': payload.get('agent_url'),
                'control_url': payload.get('control_url'),
                'address': addr,
                'version': payload.get('version'),
                'last_discovered': now,
                'approval_required': True,
            })
            d[nid] = item
            workers = self.data.setdefault('workers', {})
            if nid not in workers:
                workers[nid] = {
                    'node_id': nid, 'name': item['name'], 'agent_url': item.get('agent_url'),
                    'control_url': item.get('control_url'), 'fingerprint': item.get('fingerprint'),
                    'approved': False, 'state': 'pending', 'source': 'lan-discovery',
                    'first_seen': now, 'last_seen': None,
                }
            elif workers[nid].get('state') in {'removed_stale', 'removed_manual'}:
                workers[nid].update({'approved': False, 'state': 'pending', 'source': 'rediscovery', 'rediscovered_at': now})
            workers[nid]['control_url'] = item.get('control_url') or workers[nid].get('control_url')
            workers[nid]['agent_url'] = item.get('agent_url') or workers[nid].get('agent_url')
            self.save()
        if self.mesh_membership is not None:
            try:
                self.mesh_membership.observe_discovery({
                    'node_id':nid,'name':item.get('name'),'fingerprint':item.get('fingerprint'),
                    'agent_url':item.get('agent_url'),'fabric_endpoint':payload.get('fabric_endpoint'),
                    'role':payload.get('role'),'mode':payload.get('mode')
                }, 'aim-os-discovery')
                self.sync_mesh_membership()
            except Exception:
                pass

    def mark_probe(self, nid: str, ok: bool, *, details: dict[str, Any] | None = None, error: str = '') -> None:
        now = time.time()
        with self.lock:
            rec = self.data.setdefault('workers', {}).get(nid)
            if not rec:
                return
            rec['last_probe_at'] = now
            if ok:
                rec['last_seen'] = now
                rec['last_error'] = None
                if rec.get('approved'):
                    rec['state'] = 'online'
                if details:
                    rec['status'] = details
                    rec['agent_url'] = details.get('agent_url') or rec.get('agent_url')
            else:
                rec['last_error'] = error[:500]
                if rec.get('approved') and rec.get('state') not in {'removed_stale', 'removed_manual'}:
                    rec['state'] = 'offline'
                    rec.setdefault('offline_since', now)
            self._stale_locked(now)
            self.save()
        if self.mesh_membership is not None:
            try:
                self.mesh_membership.mark_probe(nid, ok, error)
            except Exception:
                pass

    def approve(self, nid: str, source: str = 'operator') -> dict[str, Any]:
        with self.lock:
            rec = self.data.setdefault('workers', {}).get(nid)
            if not rec:
                raise KeyError(nid)
            rec['approved'] = True
            rec['approved_at'] = time.time()
            rec['approved_source'] = source
            rec['state'] = 'offline' if not rec.get('last_seen') else 'online'
            rec.pop('removed_at', None); rec.pop('removed_reason', None)
            self.data['mode'] = 'cluster'
            self.save()
            out = dict(rec)
        if self.mesh_membership is not None:
            try:
                self.mesh_membership.approve(nid, source)
                self.sync_mesh_membership()
                out = dict(self.data.get('workers', {}).get(nid) or out)
            except Exception:
                pass
        return out

    def manual_add(self, status: dict[str, Any], agent_url: str) -> dict[str, Any]:
        now = time.time()
        nid = str(status.get('node_id') or status.get('name') or hashlib.sha256(agent_url.encode()).hexdigest()[:16])
        with self.lock:
            rec = self.data.setdefault('workers', {}).get(nid, {})
            rec.update({
                'node_id': nid, 'name': status.get('name') or nid, 'agent_url': agent_url.rstrip('/'),
                'approved': True, 'source': 'manual', 'state': 'online', 'first_seen': rec.get('first_seen') or now,
                'last_seen': now, 'approved_at': now, 'status': status,
            })
            self.data['workers'][nid] = rec
            self.data['mode'] = 'cluster'
            self.save()
            out = dict(rec)
        if self.mesh_membership is not None:
            try:
                self.mesh_membership.observe_discovery({'node_id':nid,'name':rec.get('name'),'agent_url':agent_url,'fabric_endpoint':status.get('fabric_endpoint') or agent_url}, 'manual')
                self.mesh_membership.observe_registration(nid, {'name':rec.get('name'),'agent_url':agent_url,'fabric_endpoint':status.get('fabric_endpoint') or agent_url,'unit_role':'worker','unit_mode':'cluster'})
                self.mesh_membership.approve(nid, 'manual')
                self.mesh_membership.mark_probe(nid, True)
                self.sync_mesh_membership()
                out = dict(self.data.get('workers', {}).get(nid) or out)
            except Exception:
                pass
        return out

    def remove(self, nid: str, reason: str = 'manual') -> dict[str, Any]:
        with self.lock:
            rec = self.data.setdefault('workers', {}).get(nid)
            if not rec:
                raise KeyError(nid)
            rec['approved'] = False
            rec['state'] = 'removed_manual' if reason == 'manual' else 'removed_stale'
            rec['removed_at'] = time.time(); rec['removed_reason'] = reason
            self.save()
            out = dict(rec)
        if self.mesh_membership is not None:
            try:
                self.mesh_membership.remove(nid, 'stale' if reason == 'stale' else 'manual')
                self.sync_mesh_membership()
                out = dict(self.data.get('workers', {}).get(nid) or out)
            except Exception:
                pass
        return out

    def _stale_locked(self, now: float) -> None:
        for rec in self.data.setdefault('workers', {}).values():
            if not rec.get('approved'):
                continue
            last = float(rec.get('last_seen') or rec.get('approved_at') or 0)
            if last and now - last > STALE_SECONDS:
                rec['approved'] = False
                rec['state'] = 'removed_stale'
                rec['removed_at'] = now
                rec['removed_reason'] = f'no heartbeat for > {STALE_SECONDS}s'

    def housekeeping(self) -> list[str]:
        if self.mesh_membership is not None:
            try:
                removed = list(self.mesh_membership.housekeeping())
                self.sync_mesh_membership()
                return removed
            except Exception:
                pass
        before = {k: v.get('state') for k, v in self.data.get('workers', {}).items()}
        with self.lock:
            self._stale_locked(time.time())
            self.save()
        return [k for k, v in self.data.get('workers', {}).items() if before.get(k) != v.get('state') and v.get('state') == 'removed_stale']

    def snapshot(self) -> dict[str, Any]:
        self.sync_mesh_membership()
        with self.lock:
            workers = [dict(v) for v in self.data.get('workers', {}).values()]
            workers.sort(key=lambda x: (0 if x.get('state') == 'online' else 1, str(x.get('name') or '')))
            pending = [x for x in workers if not x.get('approved') and x.get('state') == 'pending']
            online = [x for x in workers if x.get('approved') and x.get('state') == 'online' and time.time() - float(x.get('last_seen') or 0) <= max(OFFLINE_AFTER_SECONDS * 2, 90)]
            return {
                'version': V06_VERSION,
                'mode': node_policy.control_plane_mode(self.data.get('mode') or 'solo'),
                'node_profile': node_policy.capabilities(),
                'local_role': 'solo' if str(self.data.get('mode') or 'solo').lower() == 'solo' else 'coordinator',
                'workers': workers,
                'online_workers': online,
                'pending_workers': pending,
                'online_count': len(online),
                'approved_count': len([x for x in workers if x.get('approved')]),
                'pending_count': len(pending),
                'stale_after_seconds': STALE_SECONDS,
                'role_transaction': self.data.get('role_transaction') or {'state':'idle'},
                'coordinator_cluster_policy_committed': bool(self.data.get('coordinator_cluster_policy_committed')),
                'policy': {
                    'cluster_coordinator_executes_inference': False,
                    'offline_workers_eligible': False,
                    'discovered_workers_require_approval': True,
                    'stale_workers_removed_after_seconds': STALE_SECONDS,
                    'single_request_multi_worker_rpc': 'secure-mtls-tunnel-on-stack' if str(os.getenv('AIM_SECURE_MULTIWORKER','1')).lower() in {'1','true','yes','on'} else 'disabled',
                    'raw_rpc_network_exposure': False,
                    # Backward-compatible alias for pre-0.8.1 clients. New consumers must use raw_rpc_network_exposure.
                    'raw_llama_rpc_network_exposure': False,
                    'secure_workload_leases': True,
                    'aim_mesh_membership_authoritative': self.mesh_membership is not None,
                },
            }


class DiscoveryService:
    def __init__(self, state: ClusterState) -> None:
        self.state = state
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self._run, name='aim-discovery-v06', daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()

    def _payload(self) -> dict[str, Any]:
        host = os.getenv('AIM_ADVERTISE_HOST') or _private_ip_for()
        port = int(os.getenv('AIM_COORDINATOR_PORT', '7800'))
        mode = self.state.data.get('mode', 'solo')
        return {
            'product': 'aim-os', 'version': V06_VERSION, 'node_id': _local_node_id(), 'fingerprint': _device_fingerprint(),
            'name': socket.gethostname(), 'role': 'solo' if mode == 'solo' else 'coordinator', 'mode': mode,
            'control_url': f'http://{_url_host(host)}:{port}', 'agent_url': f'http://{_url_host(host)}:7811' if mode == 'solo' else None,
            'approval_required': True,
            'enrollment_request_version': 19,
        }

    def _run(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind(('', DISCOVERY_PORT))
            sock.settimeout(1.0)
            last_broadcast = 0.0
            while not self.stop_event.is_set():
                now = time.time()
                if now - last_broadcast >= 10:
                    try:
                        blob = json.dumps(self._payload(), separators=(',', ':')).encode()
                        sock.sendto(blob, ('255.255.255.255', DISCOVERY_PORT))
                    except Exception:
                        pass
                    last_broadcast = now
                try:
                    data, addr = sock.recvfrom(8192)
                    payload = json.loads(data.decode('utf-8', 'replace'))
                    if isinstance(payload, dict) and payload.get('product') == 'aim-os':
                        self.state.discover(payload, addr[0])
                except socket.timeout:
                    pass
                except Exception:
                    pass
        finally:
            sock.close()


def _artifact_index() -> dict[str, Any]:
    try:
        raw = json.loads(ARTIFACT_INDEX_PATH.read_text(encoding='utf-8'))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _gguf_context_length(path: Path) -> int | None:
    """Read architecture context length from GGUF metadata without loading model tensors."""
    sizes = {0:1,1:1,2:2,3:2,4:4,5:4,6:4,7:1,10:8,11:8,12:8}
    try:
        with path.open('rb') as f:
            if f.read(4) != b'GGUF':
                return None
            version = struct.unpack('<I', f.read(4))[0]
            if version not in {2,3}:
                return None
            _tensor_count, kv_count = struct.unpack('<QQ', f.read(16))
            architecture = ''
            context_values: dict[str,int] = {}
            def read_string() -> str:
                n = struct.unpack('<Q', f.read(8))[0]
                if n > 16 * 1024 * 1024:
                    raise ValueError('GGUF metadata string too large')
                return f.read(n).decode('utf-8','replace')
            def read_value(kind: int):
                if kind == 8:
                    return read_string()
                if kind == 9:
                    subtype = struct.unpack('<I', f.read(4))[0]
                    count = struct.unpack('<Q', f.read(8))[0]
                    if count > 10_000_000:
                        raise ValueError('GGUF metadata array too large')
                    vals=[]
                    for _ in range(count):
                        vals.append(read_value(subtype))
                    return vals
                if kind not in sizes:
                    raise ValueError(f'unsupported GGUF metadata type {kind}')
                raw=f.read(sizes[kind])
                fmts={0:'<B',1:'<b',2:'<H',3:'<h',4:'<I',5:'<i',6:'<f',7:'<?',10:'<Q',11:'<q',12:'<d'}
                return struct.unpack(fmts[kind], raw)[0]
            for _ in range(kv_count):
                key=read_string(); kind=struct.unpack('<I',f.read(4))[0]; value=read_value(kind)
                if key == 'general.architecture' and isinstance(value,str):
                    architecture=value
                if key.endswith('.context_length') and isinstance(value,(int,float)):
                    context_values[key]=int(value)
            if architecture:
                direct=context_values.get(f'{architecture}.context_length')
                if direct and direct > 0:
                    return direct
            values=[x for x in context_values.values() if x > 0]
            return max(values) if values else None
    except Exception:
        return None


def _artifact_for_model(model: str, runtime: str = 'llama_cpp') -> dict[str, Any]:
    runtime = str(runtime or 'llama_cpp').strip().lower()
    from .audio_bridge_v21 import is_audio_repository_model
    if is_audio_repository_model(model):
        raise HTTPException(409,
            'This audio.cpp model repository contains speech/audio workloads, not a text-chat model. '
            'Choose a GGUF text LLM for chat, or register a specific supported audio.cpp '
            'GGUF family with the worker audio service and use the dedicated audio endpoints.')
    catalog = ollama_models_sync() if runtime == 'ollama' else llama_models()
    item = next((x for x in catalog if str(x.get('name')) == model or str(x.get('inference_id')) == model or str(x.get('model')) == model), None)
    if not item:
        raise HTTPException(404, f'Central {runtime} model not found: {model}')
    if runtime == 'ollama':
        # Ollama stores content-addressed model blobs as sha256-* files without a
        # .gguf suffix.  The manifest parser has already classified layers by GGUF
        # magic/media role, so include those paths and still re-check the magic here.
        raw_paths = [item.get('artifact_path')]
        raw_paths.extend(x.get('path') for x in (item.get('artifacts') or []) if isinstance(x, dict) and x.get('gguf'))
        files = [Path(str(x)) for x in raw_paths if x]
    else:
        files = [Path(str(x)) for x in (item.get('files') or []) if str(x).lower().endswith('.gguf')]
    file = None
    for candidate in files:
        try:
            if candidate.is_file():
                with candidate.open('rb') as f:
                    if f.read(4) == b'GGUF':
                        file = candidate
                        break
        except Exception:
            continue
    if not file:
        detail = (
            'The Ollama manifest did not resolve to a readable local GGUF model blob; re-pull a local GGUF-backed Ollama variant.'
            if runtime == 'ollama' else
            'AIM OS attempted legacy Hugging Face cache-path recovery; re-pull the model with an explicit :quant only if its cached artifact is truly missing.'
        )
        raise HTTPException(409, f'Model {model} has no readable GGUF artifact in the central {runtime} store. {detail}')
    from .audio_bridge_v21 import refuse_audio_in_chat
    refuse_audio_in_chat(file, runtime)
    st = file.stat()
    index = _artifact_index()
    key = str(file)
    cached = index.get(key) if isinstance(index.get(key), dict) else None
    if cached and int(cached.get('size') or 0) == st.st_size and float(cached.get('mtime') or 0) == st.st_mtime:
        digest = str(cached.get('sha256') or '')
    else:
        h = hashlib.sha256()
        with file.open('rb') as f:
            for chunk in iter(lambda: f.read(8 * 1024 * 1024), b''):
                h.update(chunk)
        digest = h.hexdigest()
        index[key] = {'sha256': digest, 'size': st.st_size, 'mtime': st.st_mtime, 'model': model, 'path': key}
        _atomic_write(ARTIFACT_INDEX_PATH, index)
    return {'sha256': digest, 'size': st.st_size, 'path': str(file), 'model': model, 'inference_id': item.get('inference_id') or model, 'model_context_limit': _gguf_context_length(file), 'catalog_runtime': runtime, 'execution_engine': 'llama.cpp-worker'}


def _artifact_by_sha(digest: str) -> dict[str, Any] | None:
    for path, item in _artifact_index().items():
        if isinstance(item, dict) and hmac.compare_digest(str(item.get('sha256') or ''), digest):
            p = Path(path)
            if p.is_file() and p.stat().st_size == int(item.get('size') or -1):
                return dict(item)
    # Re-index installed models if the cache predates the current artifact index.
    for runtime, catalog in (('llama_cpp', llama_models()), ('ollama', ollama_models_sync())):
        for model in catalog:
            try:
                item = _artifact_for_model(str(model.get('name') or ''), runtime)
                if hmac.compare_digest(item['sha256'], digest):
                    return item
            except Exception:
                continue
    return None


def _estimate_prompt_tokens(messages: list[dict[str, Any]]) -> int:
    # Conservative pre-tokenization estimate. Worker llama.cpp remains authoritative.
    total_bytes = 0
    for msg in messages:
        total_bytes += len(str(msg.get('role') or '').encode('utf-8')) + len(str(msg.get('content') or '').encode('utf-8')) + 12
    return max(1, math.ceil(total_bytes / 3.0))


def _context_target(messages: list[dict[str, Any]], requested_max_tokens: int | None = None, model_context_limit: int | None = None) -> dict[str, int]:
    """Return context telemetry without imposing an AIM OS token ceiling.

    Prompt estimation is deliberately advisory only.  The running llama.cpp instance
    is authoritative because it knows the model template/tokenizer and the context
    that --fit could actually allocate on the selected host.  A caller-provided
    max_tokens value is a generation ceiling, never a minimum-context requirement.
    """
    prompt = _estimate_prompt_tokens(messages)
    try:
        requested = int(requested_max_tokens) if requested_max_tokens is not None else -1
    except Exception:
        requested = -1
    model_max = int(model_context_limit or 0)
    return {
        'estimated_prompt_tokens': prompt,
        'requested_generation_tokens': requested,
        # One token is the lowest meaningful auto-fit floor AIM OS imposes.  Any
        # stronger minimum must come from llama.cpp/model/host reality, not policy.
        'minimum_context': 1,
        'model_context_limit': model_max,
        'context_size': 0,
    }


def _unsafe_llama_rpc_allowed() -> bool:
    return str(os.getenv('AIM_ALLOW_UNSAFE_LLAMA_RPC', '0')).strip().lower() in {'1', 'true', 'yes', 'on'}


def _secure_multiworker_enabled() -> bool:
    data=node_policy.load()
    if data:return data.get('scheduling','independent')=='distributed'
    return str(os.getenv('AIM_SECURE_MULTIWORKER', '1')).strip().lower() in {'1','true','yes','on','auto'}


def _worker_endpoint(rec: dict[str, Any]) -> str:
    return str(rec.get('fabric_endpoint') or rec.get('agent_url') or '').rstrip('/')


def _fabric_links(rec: dict[str, Any]) -> list[dict[str, Any]]:
    native = rec.get('native') or {}
    desc = native.get('resource_descriptor') or {}
    links = desc.get('fabric_links') or native.get('fabric_links') or rec.get('fabric_links') or []
    return [x for x in links if isinstance(x, dict)]


def _best_fabric_link(rec: dict[str, Any]) -> dict[str, Any]:
    links = _fabric_links(rec)
    if not links:
        return {}
    return sorted(links, key=lambda x: (int(x.get('priority') or 0), int(x.get('speed_mbps') or 0)), reverse=True)[0]


def _secure_shard_candidate(rec: dict[str, Any]) -> bool:
    if not _secure_multiworker_enabled():
        return False
    best = _best_fabric_link(rec)
    kind = str(best.get('kind') or '')
    speed = int(best.get('speed_mbps') or 0)
    native = rec.get('native') or {}
    operations = native.get('operations') or {}
    secure = operations.get('secure_rpc_tunnel') or ((native.get('resource_descriptor') or {}).get('secure_rpc_tunnel')) or {}
    tunnel_ready = bool(secure.get('enabled') or secure.get('mtls_required') or secure.get('port'))
    high_value = kind == 'stack' or kind in {'fabric','highspeed-ethernet'} or speed >= int(os.getenv('AIM_SECURE_SHARD_MIN_MBPS','10000'))
    return bool(tunnel_ready and high_value)


def _secure_tunnel_url(rec: dict[str, Any]) -> str:
    endpoint = _worker_endpoint(rec)
    parsed = urlparse(endpoint)
    if not parsed.hostname:
        raise ValueError('worker has no secure fabric hostname')
    port = int(os.getenv('AIM_SECURE_RPC_TUNNEL_PORT','7844'))
    host = f'[{parsed.hostname}]' if ':' in parsed.hostname else parsed.hostname
    return f'https://{host}:{port}'


def _worker_http_client(url: str, timeout: float | None = 10):
    # Cluster workers use mTLS. Plain HTTP is retained only for pre-enrollment
    # Solo discovery/control endpoints where no cluster certificate exists yet.
    if str(url).lower().startswith('https://'):
        return coordinator_worker_client(timeout=timeout)
    return httpx.AsyncClient(timeout=timeout)


class FabricExecutor:
    def __init__(self, app, state: ClusterState) -> None:
        self.app = app
        self.state = state
        # One llama.cpp execution service exists per worker. Serialize prepare->chat
        # on a selected execution leader and bias concurrent requests toward idle
        # workers before they reach the worker-side hard reservation gate.
        self._worker_locks: dict[str, asyncio.Lock] = {}
        self._inflight_by_worker: dict[str, int] = {}
        self._peer_reservation_guard = asyncio.Lock()
        self._resource_quarantine: set[str] = set()
        self.pool = ReservationPool()
        self._refresh_guard=asyncio.Lock()
        self._refresh_at=0.0
        self._refresh_cache=[]

    async def _probe(self, rec: dict[str, Any]) -> dict[str, Any] | None:
        """Refresh worker liveness and dispatch metadata.

        Membership liveness is based on the authenticated status endpoint. Compute
        inventory and activity are dispatch/scoring metadata and must not make an
        otherwise reachable Approved worker appear Offline when a telemetry endpoint
        has a transient failure.
        """
        url = _worker_endpoint(rec)
        node_id = str(rec.get('node_id') or '')
        if not url:
            self.state.mark_probe(node_id, False, error='missing fabric endpoint')
            return None
        headers = {'Authorization': f"Bearer {getattr(self.app.state, 'cluster_key', '')}"}
        try:
            async with coordinator_worker_client(timeout=4) as client:
                # Status is the liveness gate. If this authenticated mTLS request fails,
                # the worker is not dispatchable and membership is marked offline.
                status_r = await client.get(url + '/aim/v05/node/status', headers=headers)
                status_r.raise_for_status()
                status = status_r.json()

                # Newer worker status already embeds compute/activity. Preserve that
                # authenticated snapshot as a fallback if an auxiliary endpoint is
                # temporarily unavailable.
                compute: dict[str, Any] = dict(status.get('compute') or {})
                activity: dict[str, Any] = dict(status.get('activity') or {})
                probe_warnings: list[str] = []
                compute_r, activity_r, hardware_r = await asyncio.gather(
                    client.get(url + '/aim/v05/node/compute', headers=headers),
                    client.get(url + '/aim/v05/node/activity', headers=headers),
                    client.get(url + '/aim/v41/node/hardware', headers=headers),
                    return_exceptions=True,
                )
                if isinstance(compute_r, asyncio.CancelledError):
                    raise compute_r
                if isinstance(compute_r, BaseException):
                    probe_warnings.append('compute: ' + str(compute_r)[:500])
                else:
                    try:
                        compute_r.raise_for_status()
                        compute = compute_r.json()
                    except Exception as exc:
                        probe_warnings.append('compute: ' + str(exc)[:500])
                if isinstance(activity_r, asyncio.CancelledError):
                    raise activity_r
                if isinstance(activity_r, BaseException):
                    probe_warnings.append('activity: ' + str(activity_r)[:500])
                else:
                    try:
                        activity_r.raise_for_status()
                        activity = activity_r.json()
                    except Exception as exc:
                        probe_warnings.append('activity: ' + str(exc)[:500])
                hardware: dict[str, Any] = {}
                if isinstance(hardware_r, asyncio.CancelledError):
                    raise hardware_r
                if isinstance(hardware_r, BaseException):
                    probe_warnings.append('hardware: ' + str(hardware_r)[:500])
                else:
                    try:
                        hardware_r.raise_for_status()
                        hardware = hardware_r.json()
                    except Exception as exc:
                        probe_warnings.append('hardware: ' + str(exc)[:500])

                details = dict(status)
                details['compute'] = compute
                details['activity'] = activity
                details['hardware'] = hardware
                details['fabric_endpoint'] = url
                if probe_warnings:
                    details['probe_warnings'] = probe_warnings
                self.state.mark_probe(node_id, True, details=details)
                return details
        except Exception as exc:
            self.state.mark_probe(node_id, False, error=str(exc))
            return None

    async def refresh_workers(self, force: bool = False) -> list[dict[str, Any]]:
        async with self._refresh_guard:
            if time.monotonic()-self._refresh_at<(2 if force else 1):return self._refresh_cache
            rows=await self._refresh_workers()
            self._refresh_cache=rows;self._refresh_at=time.monotonic();return rows

    async def _refresh_workers(self) -> list[dict[str, Any]]:
        # Defensive hot-upgrade/reload binding: the coordinator membership store is
        # authoritative whenever it exists, even if this extension was initialized
        # before a late app-state replacement.
        membership = _mesh_membership(self.app)
        if membership is not None and self.state.mesh_membership is not membership:
            self.state.bind_mesh_membership(membership)

        self.state.sync_native(_native_nodes(self.app))
        snap = self.state.snapshot()
        records = [x for x in snap['workers'] if x.get('approved') and x.get('state') not in {'removed_stale','removed_manual'}]
        gate=asyncio.Semaphore(16)
        async def probe_one(x):
            async with gate:return await self._probe(x)
        details=await asyncio.gather(*(probe_one(x) for x in records)) if records else []

        # _probe() mutates liveness/membership state. Never return the pre-probe
        # snapshot: an Offline->Online recovery would otherwise remain stale for the
        # current inference request and be incorrectly rejected by chat().
        fresh = self.state.snapshot()
        fresh_by_id = {str(x.get('node_id') or ''): x for x in fresh.get('workers', [])}
        out: list[dict[str, Any]] = []
        for rec, det in zip(records, details):
            if not det:
                continue
            node_id = str(rec.get('node_id') or '')
            current = dict(fresh_by_id.get(node_id) or rec)
            compute = det.get('compute') or {}
            activity = det.get('activity') or {}
            out.append({**current, 'node_profile':det.get('node_profile') or compute.get('node_profile') or {}, 'compute': compute, 'activity': activity, 'hardware': det.get('hardware') or {}, 'probe_warnings': det.get('probe_warnings') or [], 'score': _capacity_score(activity, compute)})
        out.sort(key=lambda x: float(x.get('score') or -1e9), reverse=True)
        return out

    def _coordinator_url_for(self, worker_url: str) -> str:
        explicit = str(os.getenv('AIM_COORDINATOR_URL') or '').strip().rstrip('/')
        if explicit:
            return explicit
        host = _private_ip_for(worker_url)
        return f'http://{_url_host(host)}:{int(os.getenv("AIM_COORDINATOR_PORT", "7800"))}'

    async def _ensure_backend(self, worker: dict[str, Any], backend: str) -> None:
        compute = worker.get('compute') or {}
        block = compute.get('llama_worker') or {}
        # The worker package installs both llama-server and the rpc-server binary.
        # The execution-leader service is ephemeral per request; raw RPC is started
        # on loopback by AIM Mesh only for the lifetime of a secure tunnel topology.
        if backend == 'leader' and block.get('ready'):
            return
        url = _worker_endpoint(worker)
        headers = {'Authorization': f"Bearer {getattr(self.app.state, 'cluster_key', '')}"}
        if backend == 'rpc':
            native = worker.get('native') or {}
            rpc = (native.get('operations') or {}).get('distributed_rpc') or {}
            if rpc.get('available'):
                return
            # Reinstall the compute worker bundle if an older worker lacks the RPC
            # binary; it remains loopback-only and is not enabled as a raw service.
        async with coordinator_worker_client(timeout=10) as client:
            r = await client.post(url+'/aim/v06/node/compute/llama-worker/install',headers={**headers,'X-AIM-Fabric-Lease':_issue_fabric_lease(self.app,operation='backend-install',target_node_id=str(worker['node_id']),request_id=str(self.pool.owners.get(str(worker['node_id'])) or ''),ttl_seconds=3600)})
            if r.status_code >= 300:
                raise HTTPException(502, f'Could not install worker compute backend on {worker.get("name")}: {r.text[:600]}')
            job = r.json(); job_id = job.get('id')
            deadline = time.monotonic() + 14400
            while time.monotonic() < deadline:
                await asyncio.sleep(2)
                jr = await client.get(url + f'/aim/v05/node/jobs/{job_id}', headers=headers)
                if not jr.is_success:
                    continue
                data = jr.json()
                if data.get('state') == 'succeeded':
                    return
                if data.get('state') in {'failed','interrupted','cancelled'}:
                    raise HTTPException(502, f'worker compute backend install failed on {worker.get("name")}: {data.get("error") or data.get("logs", [])[-3:]}')
            raise HTTPException(504, f'Timed out installing worker compute backend on {worker.get("name")}')

    async def _stage_artifact_mtls(self, worker: dict[str, Any], artifact: dict[str, Any], model: str, request_id: str) -> dict[str, Any]:
        worker_id = str(worker.get('node_id') or worker.get('name') or '')
        if not worker_id or not _member_eligible(self.app, worker_id, self.state):
            raise HTTPException(409, 'Artifact staging target is no longer Approved + Online')
        url = _worker_endpoint(worker)
        headers = {'Authorization': f"Bearer {getattr(self.app.state, 'cluster_key', '')}"}
        digest = str(artifact['sha256']);offset=0
        async with coordinator_worker_client(timeout=30) as client:
            sr = await client.get(url + '/aim/v07/node/artifacts/' + digest, headers=headers)
            if sr.is_success:
                state = sr.json()
                candidate=state.get('partial_bytes',0)
                if type(candidate) is int and 0<candidate<int(artifact['size']):offset=candidate
                if state.get('cached') and int(state.get('size') or 0) == int(artifact['size']):
                    return {**state, 'transport': 'coordinator-worker-mtls', 'cache_hit': True}
        lease = _issue_fabric_lease(
            self.app, operation='artifact-stage', target_node_id=worker_id, source_node_id='coordinator',
            request_id=request_id, ttl_seconds=1800,
            claims={'sha256':digest,'size':int(artifact['size']),'model':model},
        )
        path = Path(str(artifact['path']))
        if not path.is_file():
            raise HTTPException(409, f'Central model artifact disappeared before staging: {path}')
        async def chunks():
            with path.open('rb') as f:
                f.seek(offset)
                while True:
                    chunk = await asyncio.to_thread(f.read, 4 * 1024 * 1024)
                    if not chunk:
                        break
                    yield chunk
        async with coordinator_worker_client(timeout=None) as client:
            r = await client.post(
                url + '/aim/v07/node/artifacts/' + digest,
                headers={**headers,'X-AIM-Fabric-Lease':lease,'Content-Type':'application/octet-stream','X-AIM-Artifact-Offset':str(offset)},
                content=chunks(),
            )
            if not r.is_success:
                raise HTTPException(r.status_code, f'Secure model staging to {worker.get("name")} failed: {r.text[:1600]}')
            return {**r.json(), 'transport':'coordinator-worker-mtls','cache_hit':False}

    async def _start_secure_rpc_peer(self, leader: dict[str, Any], peer: dict[str, Any], request_id: str) -> tuple[str, str]:
        """Return (tunnel_key, leader-local rpc endpoint) for one peer."""
        leader_id = str(leader.get('node_id') or leader.get('name') or '')
        peer_id = str(peer.get('node_id') or peer.get('name') or '')
        if not leader_id or not peer_id:
            raise HTTPException(409, 'Secure topology requires stable worker node identities')
        if not _member_eligible(self.app, leader_id, self.state) or not _member_eligible(self.app, peer_id, self.state):
            raise HTTPException(409, 'Secure topology member is no longer Approved + Online')
        headers = {'Authorization': f"Bearer {getattr(self.app.state, 'cluster_key', '')}"}
        peer_url = _worker_endpoint(peer)
        leader_url = _worker_endpoint(leader)
        # Backend convergence occurs before RPC launch.

        async with coordinator_worker_client(timeout=20) as client:
            r = await client.post(
                peer_url + '/aim/v56/node/rpc/start', headers={**headers,'X-AIM-Fabric-Lease':_issue_fabric_lease(self.app,operation='rpc-start',target_node_id=peer_id,request_id=request_id,ttl_seconds=3600)},
                json={'request_id':request_id},
            )
            if not r.is_success:
                raise HTTPException(502, f'Could not start loopback RPC backend on {peer.get("name")}: {r.text[:1000]}')
            lease = _issue_fabric_lease(
                self.app, operation='rpc-tunnel', target_node_id=peer_id,
                source_node_id=leader_id, request_id=request_id, ttl_seconds=3600,
                claims={'transport':'aim-mtls-tunnel','raw_rpc_exposure':'loopback-only'},
            )
            key = f'{request_id}-{peer_id[:12]}'
            tr = await client.post(
                leader_url + '/aim/v56/node/tunnels/open', headers={**headers,'X-AIM-Fabric-Lease':_issue_fabric_lease(self.app,operation='tunnel-open',target_node_id=leader_id,request_id=request_id,claims={'key':key},ttl_seconds=3600)},
                json={'request_id':request_id,'key': key, 'remote_url': _secure_tunnel_url(peer), 'lease': lease},
            )
            if not tr.is_success:
                raise HTTPException(502, f'Could not establish secure AIM tunnel {leader.get("name")}→{peer.get("name")}: {tr.text[:1200]}')
            endpoint = str((tr.json() or {}).get('endpoint') or '')
            if not endpoint.startswith('127.0.0.1:'):
                raise HTTPException(502, 'Secure AIM tunnel did not return a loopback execution endpoint')
            return key, endpoint

    async def _close_secure_tunnels(self, leader: dict[str, Any], keys: list[str], request_id: str = '') -> None:
        if not keys:
            return
        headers = {'Authorization': f"Bearer {getattr(self.app.state, 'cluster_key', '')}"}
        leader_url = _worker_endpoint(leader)
        try:
            async with coordinator_worker_client(timeout=5) as client:
                for key in keys:
                    try:
                        lease=_issue_fabric_lease(self.app,operation='tunnel-close',target_node_id=str(leader['node_id']),request_id=request_id,claims={'key':key},ttl_seconds=60)
                        await client.post(leader_url + '/aim/v56/node/tunnels/' + urllib.parse.quote(key, safe='') + '/close', headers={**headers,'X-AIM-Fabric-Lease':lease})
                    except Exception:
                        pass
        except Exception:
            pass

    async def _reservation(self,worker,request_id,action,role='leader',warm=0):
        nid=str(worker.get('node_id') or worker.get('name') or '')
        lease=_issue_fabric_lease(self.app,operation='reservation-'+action,target_node_id=nid,request_id=request_id,ttl_seconds=3600)
        async with coordinator_worker_client(timeout=15) as client:
            r=await client.post(_worker_endpoint(worker)+'/aim/v56/node/reservation/'+action,headers={'Authorization':f"Bearer {getattr(self.app.state,'cluster_key','')}",'X-AIM-Fabric-Lease':lease},json={'request_id':request_id,'role':role,'warm_idle_seconds':warm})
            if not r.is_success:raise HTTPException(r.status_code,r.text[:1600])
            return r.json()

    def _choose_secure_peers(self, leader: dict[str, Any], peers: list[dict[str, Any]], artifact_size: int) -> list[dict[str, Any]]:
        if not _secure_multiworker_enabled() or not _secure_shard_candidate(leader):
            return []
        candidates = [p for p in peers if _secure_shard_candidate(p)]
        if not candidates:
            return []
        leader_link = _best_fabric_link(leader)
        leader_kind = str(leader_link.get('kind') or '')
        always_stack = str(os.getenv('AIM_STACK_SHARD_ALWAYS','1')).lower() in {'1','true','yes','on'}
        if leader_kind == 'stack' and always_stack:
            return candidates[: max(1, int(os.getenv('AIM_MAX_SECURE_SHARD_PEERS','7')))]
        # On generic high-speed fabric, shard only when the model is a meaningful
        # fraction of the leader's currently free memory, avoiding needless network
        # overhead for small models.
        activity = leader.get('activity') or {}
        mem = activity.get('memory') or {}
        free_bytes = int(mem.get('available_bytes') or 0)
        for a in activity.get('accelerators') or []:
            free_bytes += max(0, int(a.get('memory_total_mb') or 0) - int(a.get('memory_used_mb') or 0)) * 1024 * 1024
        threshold = float(os.getenv('AIM_SECURE_SHARD_MEMORY_FRACTION','0.55'))
        if free_bytes <= 0 or artifact_size >= int(free_bytes * threshold):
            return candidates[: max(1, int(os.getenv('AIM_MAX_SECURE_SHARD_PEERS','7')))]
        return []

    async def chat(self, model: str, messages: list[dict[str, Any]], runtime: str = 'llama_cpp', max_tokens: int | None = None, trace=None, avoid_node_ids: set[str] | None = None, generation_options=None, on_chunk=None) -> dict[str, Any]:
        mode = node_policy.control_plane_mode(self.state.snapshot().get('mode') or 'solo')
        generation_options=dict(generation_options or {})
        workload=generation_options.pop('_aim_workload','chat');embedding_input=generation_options.pop('_aim_input',None)
        if workload not in {'chat','embeddings'}:raise HTTPException(400,'Unsupported workload')
        cache_scope=generation_options.pop('_cache_scope','')
        from .cache_v56 import config as cache_config,compat_key,restore_for_request,collect_for_request
        from .streaming_v56 import stream_worker
        request_id = 'req-' + uuid.uuid4().hex[:12]
        reservation_workers=[]
        renewal_task=None
        lease_failure=None
        keep_warm=0
        main_task=asyncio.current_task()
        if mode == 'solo':
            if workload!='chat':raise HTTPException(409,'Embeddings require an explicit Orchestrator and compatible Collaborator')
            # Solo means control/storage and compute roles coexist on one physical unit.
            message=str(next((m.get('content') for m in reversed(messages) if m.get('role')=='user'),'conversation'))
            data = await self.app.state.central_services_v05.chat(model,message,'',runtime,max_tokens,messages=messages,generation_options=generation_options)
            if isinstance(data, dict):
                data.setdefault('request_id', request_id)
                data['execution_plane'] = 'solo-local-compute'
                data['owner'] = 'solo-unit'
            return data

        telemetry = getattr(self.app.state, 'telemetry_v05', None)
        telemetry_started = False
        if telemetry is not None:
            telemetry.start(runtime, model, request_id=request_id, execution_plane='aim-secure-compute-fabric')
            telemetry_started = True
            telemetry.stage(request_id, 'routing', 'Cluster request accepted by the secure compute fabric', 'coordinator')

        request_started = time.perf_counter()
        leader: dict[str, Any] | None = None
        leader_node_id = ''
        tunnel_keys: list[str] = []
        rpc_endpoints: list[str] = []
        active_peers: list[dict[str, Any]] = []
        worker_list: list[dict[str, Any]] = []
        recovery = getattr(self.app.state, 'recovery_v15', None)
        try:
            if runtime not in {'llama_cpp', 'ollama'}:
                raise HTTPException(409, 'Cluster inference supports the llama.cpp GGUF catalog and compatible Ollama GGUF catalog models through the AIM secure compute fabric. Coordinator-local runtime fallback is prohibited.')

            workers = await self.refresh_workers()
            avoided = {str(x) for x in (avoid_node_ids or set()) if str(x)}
            # A worker whose prior request could not prove cgroup release is held
            # out of dispatch until its own status proves a later successful release.
            for w in workers:
                wid = str(w.get('node_id') or w.get('name') or '')
                block = (w.get('compute') or {}).get('llama_worker') or {}
                rel = block.get('last_resource_release') or {}
                if wid in self._resource_quarantine and rel.get('released') and not block.get('running'):
                    self._resource_quarantine.discard(wid)
            online = [w for w in workers if w.get('approved') and w.get('state') == 'online' and _member_eligible(self.app, str(w.get('node_id') or ''), self.state) and str(w.get('node_id') or w.get('name') or '') not in avoided and str(w.get('node_id') or w.get('name') or '') not in self._resource_quarantine]
            if not online:
                raise HTTPException(503, 'No Approved + Online compute worker is available. Offline, pending, removed, and stale workers never participate in inference.')
            if workload!='chat':online=[w for w in online if workload in (w.get('compute') or {}).get('workloads',[])]
            online=[w for w in online if not (w.get('node_profile') or {}).get('draining') and (w.get('node_profile') or {}).get('role','collaborator') in {'collaborator','worker'}]
            online=[w for w in online if (w.get('compute') or {}).get('reservation_protocol')=='v56-request-owned-shards']
            if not online:raise HTTPException(503,'No request-owned v56 collaborator is available. Upgrade and verify collaborators before upgrading the coordinator.')

            # Commercial measured scheduler: prefer observed model throughput and
            # reliability while retaining resource/topology score as the cold-start
            # fallback. A local in-flight penalty closes the refresh-window race where
            # two coordinator requests could otherwise choose the same apparently-idle
            # singleton execution leader before worker activity telemetry caught up.
            measurements = getattr(self.app.state, 'measurements_v15', None)
            def _leader_score(worker):
                base = float(worker.get('score') or 0)
                node_id = str(worker.get('node_id') or worker.get('name') or '')
                if measurements is not None:
                    rec = measurements.get(node_id, str(model)) or {}
                    gen = float(rec.get('generation_tps_ema') or 0)
                    prompt = float(rec.get('prompt_tps_ema') or 0)
                    success = float(rec.get('success_rate_ema') if rec.get('success_rate_ema') is not None else 1.0)
                    thermal = 0.65 if rec.get('throttled') else 1.0
                    samples = int(rec.get('samples') or 0)
                    measured = (gen * 8.0 + prompt * 1.5) * max(0.1, success) * thermal
                    confidence = min(1.0, samples / 4.0)
                    base = base * (1.0 - 0.55 * confidence) + measured * confidence
                return base - float(self._inflight_by_worker.get(node_id, 0)) * 1_000_000.0

            artifact = await asyncio.to_thread(_artifact_for_model,model,runtime)
            context = _context_target(messages,max_tokens,artifact.get('model_context_limit'))
            workload_tokens=context['estimated_prompt_tokens']+min(256,max(1,int(max_tokens or 64)))
            profile_context=1 << max(0,(workload_tokens-1).bit_length())
            def topology_score(w,peers):
                if measurements is None:return None
                rec=measurements.get(str(w['node_id']),profile_key(model,profile_context,w,peers)) or {}
                if int(rec.get('samples') or 0)<2 or float(rec.get('success_rate_ema') or 0)<.9:return None
                prompt=float(rec.get('prompt_tps_ema') or 0);gen=float(rec.get('generation_tps_ema') or 0)
                if prompt<=0 or gen<=0:return None
                return 1/max(.001,context['estimated_prompt_tokens']/prompt+min(256,max(1,int(max_tokens or 64)))/gen)
            # Recheck authoritative membership and fresh capacity during waits.
            # Never broaden this request's originally eligible node set.
            admission_ids = {str(w.get('node_id') or w.get('name') or '') for w in online}
            async def refreshed_admission_workers():
                current = await self.refresh_workers(force=True)
                return [w for w in current
                        if str(w.get('node_id') or w.get('name') or '') in admission_ids
                        and w.get('approved') and w.get('state') == 'online'
                        and _member_eligible(self.app, str(w.get('node_id') or ''), self.state)
                        and not (w.get('node_profile') or {}).get('draining')
                        and (w.get('node_profile') or {}).get('role','collaborator') in {'collaborator','worker'}
                        and (w.get('compute') or {}).get('reservation_protocol') == 'v56-request-owned-shards'
                        and str(w.get('node_id') or w.get('name') or '') not in self._resource_quarantine]
            try:
                leader,secure_peers=await self.pool.acquire(
                    request_id,online,int(artifact['size']),_leader_score,
                    topology_score=topology_score,allow_sharding=_secure_multiworker_enabled(),
                    refresh=refreshed_admission_workers)
            except TimeoutError as exc:
                reason = str(exc).split('reason=')[-1] if 'reason=' in str(exc) else 'unavailable'
                _admission_logger.warning('AIM inference admission timeout reason=%s size=%d snapshot=%s',
                                          reason, int(artifact['size']), self.pool.snapshot())
                raise HTTPException(503,'Inference admission timed out ('+reason+'). Retry after capacity becomes available.') from exc
            leader_node_id=str(leader.get('node_id') or leader.get('name') or '')
            # Worker-side ownership is durable and includes both leaders and shards.
            for w in [leader,*secure_peers]:
                # A lost reply does not prove reserve failed. Mark the attempted
                # owner before the RPC so cleanup issues an idempotent release.
                reservation_workers.append(w)
                await self._reservation(w,request_id,'reserve','leader' if w is leader else 'shard')
            async def renew():
                nonlocal lease_failure
                while True:
                    await asyncio.sleep(3)
                    try:
                        await asyncio.gather(*(self._reservation(w,request_id,'renew','leader' if w is leader else 'shard') for w in reservation_workers))
                    except Exception as exc:
                        lease_failure=exc;main_task.cancel();return
            renewal_task=asyncio.create_task(renew())
            await asyncio.gather(self._ensure_backend(leader,'leader'),*(self._ensure_backend(w,'rpc') for w in secure_peers))
            # Stage before acquiring RPC memory and starting expiring tunnels.
            staged=await self._stage_artifact_mtls(leader,artifact,model,request_id)
            if telemetry_started:
                telemetry.stage(request_id, 'fabric-topology', f'{len(secure_peers)} secure shard peer candidate(s); raw network RPC remains disabled', 'fabric')
            if recovery:
                recovery.begin(request_id, worker_id=leader_node_id, operation='inference', lease_expires=time.time()+900, idempotent_until_first_token=True)

            for peer in secure_peers:
                active_peers.append(peer) # track partial launch for unconditional cleanup
                key=f'{request_id}-{str(peer.get('node_id') or '')[:12]}'
                tunnel_keys.append(key)
                _,endpoint=await self._start_secure_rpc_peer(leader,peer,request_id)
                rpc_endpoints.append(endpoint)

            worker_list = [{'node_id': leader.get('node_id'), 'name': leader.get('name'), 'role': 'execution-leader', 'fabric_link':_best_fabric_link(leader)}] + [
                {'node_id': x.get('node_id'), 'name': x.get('name'), 'role': 'secure-shard-peer', 'fabric_link':_best_fabric_link(x)} for x in active_peers
            ]
            if telemetry_started and hasattr(telemetry, 'assign_workers'):
                telemetry.assign_workers(request_id, worker_list, distributed=bool(active_peers))

            leader_url = _worker_endpoint(leader)
            if telemetry_started:
                telemetry.stage(request_id, 'model-staging', f'Staging/verifying {model} on {leader.get("name") or leader_node_id} over mTLS', 'fabric')
            # Artifact was staged before shard launch.
            prep = {
                'request_id': request_id, 'model': model, 'artifact_sha256': artifact['sha256'], 'artifact_size': artifact['size'],
                'artifact_url': '', 'artifact_transport': staged.get('transport'), 'min_context_size': context['minimum_context'],
                'model_context_limit': context['model_context_limit'], 'estimated_prompt_tokens': context['estimated_prompt_tokens'],
                'rpc_peers': rpc_endpoints, 'workload':workload,
            }
            headers = {'Authorization': f"Bearer {getattr(self.app.state, 'cluster_key', '')}"}
            prepare_lease = _issue_fabric_lease(
                self.app, operation='execute-prepare', target_node_id=leader_node_id,
                source_node_id='coordinator', request_id=request_id, ttl_seconds=3600,
                claims={'model_sha256':artifact['sha256'],'min_context':context['minimum_context'],'peer_count':len(active_peers),'workload':workload},
            )
            async with coordinator_worker_client(timeout=900) as client:
                prep_headers = {**headers, 'X-AIM-Fabric-Lease': prepare_lease}
                if telemetry_started:
                    telemetry.stage(request_id, 'execution-prepare', f'Preparing llama.cpp execution on {leader.get("name") or leader_node_id}', 'worker')
                pr = await client.post(leader_url + '/aim/v06/node/execution/prepare', headers=prep_headers, json=prep)
                if not pr.is_success:
                    raise HTTPException(pr.status_code, f'Worker {leader.get("name")} could not prepare execution: {pr.text[:1800]}')
                prepared = pr.json()
                allocated = int(prepared.get('context_size') or 0)
                if allocated < 1:
                    raise HTTPException(413, 'Selected worker could not allocate any usable llama.cpp context. The model or host capacity is insufficient.')
                payload: dict[str, Any] = {'request_id':request_id,'model': model, 'messages': messages, 'stream': False}
                payload.update(generation_options)
                if workload=='embeddings':payload.update(workload=workload,input=embedding_input)
                payload['_warm_idle_seconds']=int(cache_config().get('warm_idle_seconds') or 0) if workload=='chat' and not active_peers else 0
                payload['_cache_enabled']=bool(cache_scope and cache_config()['enabled'])
                compatibility=compat_key(artifact,prepared,leader,active_peers)
                await restore_for_request(self,leader,request_id,cache_scope,compatibility,messages,generation_options)
                if int(context.get('requested_generation_tokens') or -1) > 0:
                    payload['max_tokens'] = int(context['requested_generation_tokens'])
                chat_lease = _issue_fabric_lease(
                    self.app, operation='execute-chat', target_node_id=leader_node_id,
                    source_node_id='coordinator', request_id=request_id, ttl_seconds=900,
                    claims={'model_sha256':artifact['sha256'],'allocated_context':allocated,'workload':workload},
                )
                if telemetry_started:
                    telemetry.stage(request_id, 'inference', f'{leader.get("name") or leader_node_id} is evaluating the prompt and generating tokens', 'worker')
                chat_headers={**headers,'X-AIM-Fabric-Lease':chat_lease}
                if on_chunk:
                    data=await stream_worker(client,leader_url+'/aim/v56/node/execution/stream',chat_headers,payload,on_chunk)
                else:
                    rr=await client.post(leader_url+'/aim/v06/node/execution/chat',headers=chat_headers,json=payload,timeout=900)
                    if not rr.is_success:raise HTTPException(rr.status_code,rr.text[:2400])
                    data=rr.json()
                await collect_for_request(self,leader,request_id,cache_scope,compatibility,messages,generation_options,data)
                keep_warm=int(payload.get('_warm_idle_seconds') or 0)


            latency = round((time.perf_counter() - request_started) * 1000, 2)
            choices = data.get('choices') or []
            content = (((choices[0] or {}).get('message') or {}).get('content') if choices else '') or ''
            if recovery:
                try: recovery.update(request_id, state='completed', worker_id=leader_node_id)
                except Exception: pass
            metrics = data.get('metrics') or data.get('timings') or {}
            if not isinstance(metrics, dict):
                metrics = {}
            else:
                metrics = dict(metrics)
            if data.get('usage') and not metrics.get('usage'):
                metrics['usage'] = data.get('usage')
            if telemetry_started:
                telemetry.finish(request_id, metrics, latency, workers=worker_list, distributed=bool(active_peers), execution_plane='aim-secure-compute-fabric')
            return {
                'request_id': request_id, 'model': model, 'runtime': runtime, 'message': content,
                'raw_choices':data.get('choices') or [],'raw_result':data if workload=='embeddings' else None,
                'latency_ms': latency, 'owner': 'workers', 'execution_plane': 'aim-secure-compute-fabric',
                'distributed': bool(active_peers), 'workers': worker_list, 'leader': worker_list[0],
                'context': {**context, 'allocated_context': int(prepared.get('context_size') or 0), **(data.get('capacity') or {})},
                'compute_policy': {
                    'coordinator_inference': False,
                    'single_request_multi_worker': 'aim-mtls-secure-tunnel' if active_peers else 'single-worker-execution-leader',
                    'raw_rpc_network_exposure': False,
                    'model_staging': 'coordinator-worker-mtls',
                    'signed_workload_leases': True,
                    'concurrent_request_distribution': True,
                    'per_worker_prepare_chat_serialization': True,
                },
                'topology_profile_key':profile_key(model,profile_context,leader,active_peers),
                'metrics':metrics,'raw_usage': data.get('usage') or {},
            }
        except asyncio.CancelledError:
            if telemetry_started: telemetry.fail(request_id, 'Workload authority was lost' if lease_failure else 'Request cancelled')
            if lease_failure:
                raise HTTPException(503, 'The coordinator lost workload authority or a collaborator lease; execution was stopped. Retry after cluster health recovers.') from lease_failure
            raise
        except Exception as exc:
            # The commercial safe-retry wrapper needs the exact failed execution
            # leader. Never guess from a refreshed worker-list order: scheduler order
            # is measurement-dependent and may differ from membership order. Keep the
            # hint internal to this in-process exception rather than exposing it as an
            # HTTP response header.
            if leader_node_id and isinstance(exc, HTTPException):
                setattr(exc, 'aim_worker_node_id', leader_node_id)
            if telemetry_started:
                detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
                telemetry.fail(request_id, str(detail))
            if recovery and leader_node_id:
                try: recovery.update(request_id, state='failed', worker_id=leader_node_id, error=str(exc)[:1200])
                except Exception: pass
            raise
        finally:
            # Cleanup runs in a separate shielded task so client cancellation
            # cannot strand in-process reservations. Never free worker-side
            # ownership prematurely: failed release leaves a quarantined node.
            async def finish_request_cleanup():
                try:
                    if renewal_task:
                        renewal_task.cancel()
                        await asyncio.gather(renewal_task, return_exceptions=True)
                    if leader is not None:
                        try:
                            await self._close_secure_tunnels(leader,tunnel_keys,request_id)
                        except BaseException as exc:
                            _admission_logger.warning('AIM inference tunnel cleanup failed: %s', type(exc).__name__)
                    for w in reversed(reservation_workers):
                        nid = str(w.get('node_id') or w.get('name') or '')
                        try:
                            await self._reservation(w,request_id,'release',
                                                    'leader' if w is leader else 'shard',
                                                    keep_warm if w is leader else 0)
                            self._resource_quarantine.discard(nid)
                        except BaseException as exc:
                            self._resource_quarantine.add(nid)
                            _admission_logger.warning('AIM inference resource release failed node=%s type=%s',
                                                      nid, type(exc).__name__)
                finally:
                    await self.pool.release(request_id)
            cleanup_task = asyncio.create_task(finish_request_cleanup())
            try:
                await asyncio.shield(cleanup_task)
            except asyncio.CancelledError:
                # Shield keeps cleanup running; a completion callback retrieves
                # unexpected task exceptions even after a disconnected client.
                cleanup_task.add_done_callback(
                    lambda done: _admission_logger.error('AIM inference cleanup exception: %s', done.exception())
                    if not done.cancelled() and done.exception() else None)
                raise



def install_cluster_fabric_v06(app) -> None:
    if getattr(app.state, 'aim_v06_installed', False):
        return
    app.state.aim_v06_installed = True
    app.state.cluster_v06 = ClusterState()
    app.state.cluster_v06.bind_mesh_membership(getattr(app.state, 'membership', None))
    app.state.fabric_v06 = FabricExecutor(app, app.state.cluster_v06)
    app.state.discovery_v06 = DiscoveryService(app.state.cluster_v06)
    from .audio_bridge_v21 import install_coordinator_audio
    install_coordinator_audio(app)



    @app.get('/aim/v06/unit/pairing-code')
    async def v06_pairing_code(request: Request):
        _require_admin(app, request)
        data=_ensure_pairing_code()
        return {'pairing_code':data.get('code'),'created_at':data.get('created_at'),'used':bool(data.get('used')),'fingerprint':_device_fingerprint()}

    @app.get('/aim/v06/cluster/bootstrap')
    async def v06_cluster_bootstrap(request: Request):
        _require_admin(app, request)
        admin = _bearer(request)
        async with httpx.AsyncClient(timeout=8) as client:
            token_r = await client.post('http://127.0.0.1:7800/aim/v1/enrollment-tokens', headers={'Authorization': f'Bearer {admin}'}, json={'ttl_seconds': 1800})
            if not token_r.is_success:
                raise HTTPException(token_r.status_code, 'Could not issue enrollment token')
            token_data = token_r.json()
        return {
            'coordinator': app.state.fabric_v06._coordinator_url_for(''),
            'cluster_key': str(getattr(app.state,'cluster_key','')),
            'enrollment_token': str(token_data.get('token') or token_data.get('enrollment_token') or ''),
            'expires_in': 1800,
        }

    @app.get('/aim/v06/cluster')
    async def v06_cluster(request: Request):
        _require_admin(app, request)
        app.state.cluster_v06.sync_native(_native_nodes(app))
        return app.state.cluster_v06.snapshot()

    @app.get('/aim/v06/cluster/admission')
    async def v06_cluster_admission(request: Request):
        """Authenticated, read-only scheduler diagnostics without secrets."""
        _require_admin(app, request)
        fabric = app.state.fabric_v06
        workers = await fabric.refresh_workers()
        return {
            'schema': 'aim.admission.v20',
            'queue': fabric.pool.snapshot(),
            'quarantined_node_ids': sorted(fabric._resource_quarantine),
            'workers': [
                {'node_id': str(w.get('node_id') or w.get('name') or ''),
                 'approved': bool(w.get('approved')),
                 'state': w.get('state'),
                 'draining': bool((w.get('node_profile') or {}).get('draining')),
                 'reservation_protocol': (w.get('compute') or {}).get('reservation_protocol'),
                 'estimated_available_bytes': int(capacity(w)),
                 'locally_reserved': str(w.get('node_id') or w.get('name') or '') in fabric.pool.owners}
                for w in workers],
        }

    @app.get('/aim/v07/fabric/status')
    async def v07_fabric_status(request: Request):
        _require_admin(app, request)
        app.state.cluster_v06.sync_native(_native_nodes(app))
        membership = getattr(app.state, 'membership', None)
        intelligence = getattr(app.state, 'intelligence', None)
        cluster = app.state.cluster_v06.snapshot()
        member_links=[]
        for rec in cluster.get('workers') or []:
            best=_best_fabric_link(rec)
            member_links.append({
                'node_id':rec.get('node_id'),'name':rec.get('name'),'state':rec.get('state'),'approved':bool(rec.get('approved')),
                'fabric_endpoint':_worker_endpoint(rec),'best_link':best,
            })
        stack_members=[x for x in member_links if str((x.get('best_link') or {}).get('kind') or '')=='stack']
        return {
            'version':'0.8.1',
            'architecture':'commercial-symbiotic-secure-stack-fabric',
            'cluster':cluster,
            'mesh_membership':membership.snapshot() if membership else None,
            'resource_intelligence':intelligence.status() if intelligence else None,
            'topology':{
                'member_links':member_links,'stack_members':stack_members,'stack_detected':bool(stack_members),
                'preference':['stack','fabric','highspeed-ethernet','ethernet','wifi'],
                'ip_stack_supported':True,
                'non_ip_stack_transport_plugin':str(os.getenv('AIM_STACK_TRANSPORT_PLUGIN') or 'not-configured'),
            },
            'security':{
                'mtls_worker_control': True,
                'mtls_model_staging': True,
                'signed_workload_leases': bool(getattr(app.state,'fabric_leases',None)),
                'raw_rpc_network_exposure': False,
                'secure_stack_sharding': _secure_multiworker_enabled(),
            },
        }

    @app.post('/aim/v06/cluster/reconcile')
    async def v06_reconcile(request: Request):
        _require_admin(app, request)
        workers = await app.state.fabric_v06.refresh_workers()
        stale = app.state.cluster_v06.housekeeping()
        return {'cluster': app.state.cluster_v06.snapshot(), 'probed': len(workers), 'stale_removed': stale}

    @app.post('/aim/v06/cluster/workers/manual')
    async def v06_manual_worker(request: Request):
        _require_admin(app, request)
        body = await request.json()
        url = str((body or {}).get('agent_url') or '').strip().rstrip('/')
        if not url.startswith(('http://','https://')):
            raise HTTPException(400, 'agent_url must be an HTTP(S) URL')
        headers = {'Authorization': f"Bearer {getattr(app.state, 'cluster_key', '')}"}
        try:
            async with _worker_http_client(url, 8) as client:
                r = await client.get(url + '/aim/v05/node/status', headers=headers)
                r.raise_for_status(); status = r.json()
        except Exception as worker_exc:
            # Operators may paste another Solo AIM-Nano's Control URL. Discover it
            # into Pending state, but do not pair/admit it without the pairing code
            # and an explicit Approve action.
            try:
                async with httpx.AsyncClient(timeout=5) as client:
                    dr = await client.get(url + '/aim/v06/discovery')
                    dr.raise_for_status(); discovered = dr.json()
                host = urlparse(url).hostname or ''
                app.state.cluster_v06.discover(discovered, host)
                nid = _node_id(discovered)
                return {'pending': True, 'node_id': nid, 'approval_required': True, 'message': 'Unit discovered and placed in Pending. Enter its pairing code and approve it before admission.', 'cluster': app.state.cluster_v06.snapshot()}
            except Exception as discovery_exc:
                raise HTTPException(502, f'Manual worker validation failed: worker={worker_exc}; discovery={discovery_exc}')
        prior_mode = str(app.state.cluster_v06.data.get('mode') or 'solo')
        node_id = str(status.get('node_id') or status.get('name') or hashlib.sha256(url.encode()).hexdigest()[:16])
        app.state.cluster_v06.transaction('preparing', operation='manual-add-worker', node_id=node_id)
        try:
            if prior_mode == 'solo':
                _run_role_transaction('coordinator')
                app.state.cluster_v06.set_cluster_policy_committed(True)
            rec = app.state.cluster_v06.manual_add(status, url)
            app.state.cluster_v06.transaction('committed', operation='manual-add-worker', node_id=node_id)
        except Exception as exc:
            app.state.cluster_v06.transaction('rolled_back', operation='manual-add-worker', node_id=node_id, detail=str(exc))
            if prior_mode == 'solo':
                try:
                    _run_role_transaction('solo')
                    app.state.cluster_v06.data['mode'] = 'solo'; app.state.cluster_v06.set_cluster_policy_committed(False)
                except Exception:
                    pass
            raise HTTPException(500, f'Worker admission transaction failed and was rolled back: {exc}')
        return {'worker': rec, 'cluster': app.state.cluster_v06.snapshot(), 'transition': 'solo->cluster-coordinator' if prior_mode == 'solo' else 'cluster-membership-add'}

    @app.post('/aim/v06/cluster/workers/{node_id}/approve')
    async def v06_approve_worker(node_id: str, request: Request):
        _require_admin(app, request)
        body = await request.json() if request.headers.get('content-type','').startswith('application/json') else {}
        rec = app.state.cluster_v06.data.get('workers', {}).get(node_id)
        if not rec:
            raise HTTPException(404, 'Discovered worker not found')
        # If the candidate is already a cluster-authenticated worker, approval is immediate.
        agent_url = str(rec.get('agent_url') or '').rstrip('/')
        validated = False
        if agent_url:
            try:
                headers = {'Authorization': f"Bearer {getattr(app.state, 'cluster_key', '')}"}
                async with _worker_http_client(agent_url, 5) as client:
                    r = await client.get(agent_url + '/aim/v05/node/status', headers=headers)
                    if r.is_success:
                        validated = True
                        app.state.cluster_v06.mark_probe(node_id, True, details=r.json())
            except Exception:
                pass
        if not validated and node_policy.load():
            raise HTTPException(409,'Install the node as a Collaborator and join with a pinned enrollment package before approval')
        if not validated:
            # A discovered solo unit requires explicit human approval plus its one-time pairing code.
            candidate_mode = str(rec.get('mode') or rec.get('role') or '').strip().lower()
            if candidate_mode != 'solo':
                raise HTTPException(409, 'Only a fresh Solo unit can be converted through guided pairing. This peer already reports a configured role; remove or intentionally reset that role before admission.')
            code = str((body or {}).get('pairing_code') or '').strip()
            control_url = str(rec.get('control_url') or '').rstrip('/')
            if not code or not control_url:
                raise HTTPException(409, 'This discovered unit is not yet paired. Approval requires the pairing code shown on that unit.')
            admin = _bearer(request)
            async with httpx.AsyncClient(timeout=10) as client:
                token_r = await client.post('http://127.0.0.1:7800/aim/v1/enrollment-tokens', headers={'Authorization': f'Bearer {admin}'}, json={'ttl_seconds': 1800})
                if not token_r.is_success:
                    raise HTTPException(token_r.status_code, 'Could not issue worker enrollment token')
                token_data = token_r.json(); enrollment = str(token_data.get('token') or token_data.get('enrollment_token') or '')
                if not enrollment:
                    raise HTTPException(500, 'Enrollment token response was missing token')
                host = urlparse(control_url).hostname or rec.get('address')
                pair_payload = {
                    'coordinator': app.state.fabric_v06._coordinator_url_for(control_url),
                    'cluster_key': str(getattr(app.state,'cluster_key','')), 'enrollment_token': enrollment,
                    'agent_port': 7811,
                }
                envelope = _encrypt_pairing_envelope(code, pair_payload)
                pr = await client.post(control_url + '/aim/v06/pair', json={'envelope': envelope})
                if not pr.is_success:
                    raise HTTPException(pr.status_code, f'Pairing rejected by discovered unit: {pr.text[:1000]}')
                rec['agent_url'] = f'https://{host}:7811'
                app.state.cluster_v06.save()
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                await asyncio.sleep(2)
                try:
                    headers = {'Authorization': f"Bearer {getattr(app.state, 'cluster_key', '')}"}
                    async with coordinator_worker_client(timeout=4) as client:
                        sr = await client.get(str(rec['agent_url']).rstrip('/') + '/aim/v05/node/status', headers=headers)
                        if sr.is_success:
                            validated = True; app.state.cluster_v06.mark_probe(node_id, True, details=sr.json()); break
                except Exception:
                    pass
            if not validated:
                raise HTTPException(504, 'Pairing was accepted but the new worker did not come online before timeout')
        prior_mode = str(app.state.cluster_v06.data.get('mode') or 'solo')
        app.state.cluster_v06.transaction('preparing', operation='approve-worker', node_id=node_id)
        try:
            if prior_mode == 'solo' or not app.state.cluster_v06.data.get('coordinator_cluster_policy_committed'):
                _run_role_transaction('coordinator')
                app.state.cluster_v06.set_cluster_policy_committed(True)
            approved = app.state.cluster_v06.approve(node_id)
            app.state.cluster_v06.transaction('committed', operation='approve-worker', node_id=node_id)
        except Exception as exc:
            try:
                app.state.cluster_v06.remove(node_id, 'manual')
            except Exception:
                pass
            if prior_mode == 'solo':
                try:
                    _run_role_transaction('solo')
                    app.state.cluster_v06.data['mode'] = 'solo'; app.state.cluster_v06.set_cluster_policy_committed(False)
                except Exception:
                    pass
            # If the candidate had already become a worker, ask it to return to Solo.
            agent_url = str((app.state.cluster_v06.data.get('workers',{}).get(node_id) or {}).get('agent_url') or '').rstrip('/')
            if agent_url:
                try:
                    headers = {'Authorization': f"Bearer {getattr(app.state, 'cluster_key', '')}"}
                    async with _worker_http_client(agent_url, 5) as client:
                        await client.post(agent_url + '/aim/v06/node/role/solo', headers=headers)
                except Exception:
                    pass
            app.state.cluster_v06.transaction('rolled_back', operation='approve-worker', node_id=node_id, detail=str(exc))
            raise HTTPException(500, f'Worker admission transaction failed and was rolled back: {exc}')
        return {'worker': approved, 'cluster': app.state.cluster_v06.snapshot(), 'approved': True}


    @app.post('/aim/v06/cluster/workers/{node_id}/convert/{role_name}')
    async def v06_convert_worker(node_id: str, role_name: str, request: Request):
        _require_admin(app, request)
        role_name=role_name.strip().lower()
        if role_name not in {'worker','solo','coordinator'}:
            raise HTTPException(400,'role must be worker, solo, or coordinator')
        rec=app.state.cluster_v06.data.get('workers',{}).get(node_id)
        if not rec: raise HTTPException(404,'Worker not found')
        url=str(rec.get('agent_url') or '').rstrip('/')
        if not url: raise HTTPException(409,'Worker has no reachable agent URL')
        headers={'Authorization':f"Bearer {getattr(app.state,'cluster_key','')}"}
        async with _worker_http_client(url, 8) as client:
            r=await client.post(url+f'/aim/v06/node/role/{role_name}',headers=headers)
            if not r.is_success: raise HTTPException(r.status_code,r.text[:1000])
        if role_name in {'solo','coordinator'}:
            app.state.cluster_v06.remove(node_id,'manual')
        return {'accepted':True,'node_id':node_id,'role':role_name,'cluster':app.state.cluster_v06.snapshot()}

    @app.delete('/aim/v06/cluster/workers/{node_id}')
    @app.post('/aim/v06/cluster/workers/{node_id}/remove')
    async def v06_remove_worker(node_id: str, request: Request):
        _require_admin(app, request)
        rec = app.state.cluster_v06.data.get('workers', {}).get(node_id)
        if not rec:
            raise HTTPException(404, 'Worker not found')
        url = str(rec.get('agent_url') or '').rstrip('/')
        if url:
            try:
                headers = {'Authorization': f"Bearer {getattr(app.state, 'cluster_key', '')}"}
                async with _worker_http_client(url, 4) as client:
                    await client.post(url + '/aim/v06/node/execution/stop', headers=headers)
            except Exception:
                pass
        removed = app.state.cluster_v06.remove(node_id, 'manual')
        return {'worker': removed, 'cluster': app.state.cluster_v06.snapshot()}


    @app.post('/aim/v06/unit/role/worker')
    async def v06_local_become_worker(request: Request):
        _require_admin(app, request)
        if str(os.getenv('AIM_ALLOW_LEGACY_CROSS_ADMIN_PAIRING','0')).strip().lower() not in {'1','true','yes','on'}:
            raise HTTPException(409, 'Commercial pairing is coordinator-driven: on the target coordinator use Cluster & Roles → Add worker manually, enter this unit pairing code, then Approve. Cross-device administrator-key bootstrap is disabled.')
        body=await request.json()
        target=str(body.get('coordinator_url') or '').rstrip('/')
        target_admin=str(body.get('target_admin_key') or '')
        if not target.startswith(('http://','https://')) or not target_admin:
            raise HTTPException(400,'coordinator_url and target_admin_key are required')
        async with httpx.AsyncClient(timeout=10) as client:
            br=await client.get(target+'/aim/v06/cluster/bootstrap',headers={'Authorization':f'Bearer {target_admin}'})
            if not br.is_success: raise HTTPException(br.status_code,'Target coordinator bootstrap authorization failed')
            boot=br.json()
        pair_path=Path('/var/lib/aim-mesh/pairing-v06.json')
        try: pair=json.loads(pair_path.read_text(encoding='utf-8'))
        except Exception: raise HTTPException(500,'Local pairing state unavailable')
        payload={'coordinator':boot['coordinator'],'cluster_key':boot['cluster_key'],'enrollment_token':boot['enrollment_token'],'agent_port':7811}
        p=run_helper(['unit','pair-worker'], timeout=120, stdin_text=json.dumps({'code':str(pair.get('code') or ''),'payload':payload},separators=(',',':')))
        if p.returncode!=0: raise HTTPException(500,(p.stdout+p.stderr)[-1600:])
        return {'accepted':True,'role':'worker','target_coordinator':target,'restart_pending':True}

    @app.post('/aim/v06/unit/mode/{mode}')
    async def v06_unit_mode(mode: str, request: Request):
        _require_admin(app, request)
        mode = mode.strip().lower()
        if node_policy.load() and mode=='solo':raise HTTPException(409,'Explicit roles do not permit Solo mode')
        if mode not in {'solo','cluster'}:
            raise HTTPException(400, 'mode must be solo or cluster')
        snap = app.state.cluster_v06.snapshot()
        if mode == 'solo' and snap['approved_count'] and not bool((await request.json()).get('force', False)):
            raise HTTPException(409, 'Remove cluster workers first, or explicitly force conversion to solo.')
        action = 'solo' if mode == 'solo' else 'coordinator'
        app.state.cluster_v06.transaction('preparing', operation='local-mode-conversion', detail=mode)
        try:
            _run_role_transaction(action)
            app.state.cluster_v06.data['mode'] = mode
            app.state.cluster_v06.set_cluster_policy_committed(mode == 'cluster')
            app.state.cluster_v06.transaction('committed', operation='local-mode-conversion', detail=mode)
        except Exception as exc:
            app.state.cluster_v06.transaction('failed', operation='local-mode-conversion', detail=str(exc))
            raise HTTPException(500, f'Role transaction failed: {exc}')
        return {'mode': mode, 'transaction': 'committed', 'cluster': app.state.cluster_v06.snapshot()}

    @app.get('/aim/v06/fabric/artifacts/{digest}')
    async def v06_artifact(digest: str, request: Request, node_id: str = '', lease: str = ''):
        if not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise HTTPException(400, 'Invalid artifact digest')
        admin_ok = False
        try:
            _require_admin(app, request); admin_ok = True
        except HTTPException:
            admin_ok = False
        if not admin_ok:
            if str(os.getenv('AIM_SECURE_FABRIC','1')).strip().lower() not in {'0','false','no','off'}:
                raise HTTPException(410, 'Worker artifact pull is disabled by AIM OS 0.8.1 secure-fabric policy; models are pushed coordinator→worker over mTLS.')
            if not _member_eligible(app, node_id, app.state.cluster_v06):
                raise HTTPException(403, 'Artifact target worker is not Approved + Online')
            try:
                payload = _verify_fabric_lease(app, lease, operation='artifact-download', target_node_id=node_id, source_node_id='coordinator')
                claims = (payload or {}).get('claims') or {}
                if not hmac.compare_digest(str(claims.get('sha256') or ''), digest):
                    raise ValueError('artifact digest claim mismatch')
            except Exception as exc:
                raise HTTPException(403, f'Valid approved-worker AIM Fabric artifact lease required: {exc}')
        item = _artifact_by_sha(digest)
        if not item:
            raise HTTPException(404, 'Artifact not found')
        return FileResponse(item['path'], media_type='application/octet-stream', filename=Path(item['path']).name, headers={'X-AIM-SHA256': digest, 'Cache-Control':'private, no-store'})

    @app.post('/aim/v06/fabric/chat')
    async def v06_fabric_chat(request: Request):
        _require_admin(app, request)
        body = await request.json()
        messages = body.get('messages') if isinstance(body, dict) else None
        if not isinstance(messages, list) or not messages:
            # Compatibility with existing Playground body.
            messages = []
            if body.get('system'):
                messages.append({'role':'system','content':str(body.get('system'))})
            messages.append({'role':'user','content':str(body.get('message') or '')})
        from .streaming_v56 import generation_options
        opts=generation_options(body);opts['_cache_scope']=hashlib.sha256(str(request.headers.get('Authorization') or '').encode()).hexdigest()
        return await app.state.fabric_v06.chat(str(body.get('model') or ''),messages,str(body.get('runtime') or 'llama_cpp'),body.get('max_tokens'),generation_options=opts)

    @app.get('/aim/v06/openai/v1/models')
    async def v06_openai_models(request: Request):
        _require_interface_or_admin(app, request)
        items = [x for x in await all_models() if x.get('runtime') in {'llama_cpp','ollama'} and x.get('name')]
        by_name: dict[str, list[dict[str, Any]]] = {}
        for item in items:
            by_name.setdefault(str(item.get('name')), []).append(item)
        data=[]
        for item in items:
            name=str(item.get('name'))
            runtime=str(item.get('runtime'))
            # Preserve the historical bare llama/GGUF model ID when unambiguous.
            # Prefix only a collision so OpenAI-compatible clients can select both
            # catalogs without silently routing a same-named model to the wrong runtime.
            model_id=name if len(by_name.get(name,[])) == 1 else f'{runtime}/{name}'
            data.append({'id':model_id,'object':'model','owned_by':'aim-os','aim_runtime':runtime,'aim_source_name':name})
        return {'object':'list','data':data}

    @app.post('/aim/v06/openai/v1/embeddings')
    async def v59_embeddings(request:Request):
        _require_interface_or_admin(app,request)
        raw=await request.body()
        if len(raw)>1024*1024:raise HTTPException(413,'Embedding request exceeds 1 MiB')
        body=json.loads(raw);model=str(body.get('model') or '').strip();inputs=body.get('input')
        if not model or not (isinstance(inputs,str) or isinstance(inputs,list) and 0<len(inputs)<=1024 and all(isinstance(x,str) for x in inputs)):
            raise HTTPException(400,'Provide model and a string or nonempty list of strings as input')
        runtime='llama_cpp'
        for prefix,value in (('llama_cpp/','llama_cpp'),('llama.cpp/','llama_cpp'),('ollama/','ollama')):
            if model.startswith(prefix):model=model[len(prefix):];runtime=value;break
        options={'_aim_workload':'embeddings','_aim_input':inputs}
        text=inputs if isinstance(inputs,str) else '\n'.join(inputs)
        result=await app.state.fabric_v06.chat(model,[{'role':'user','content':text}],runtime,1,generation_options=options)
        raw=result.get('raw_result') or {}
        if not isinstance(raw.get('data'),list):raise HTTPException(502,'Collaborator did not return an embedding response')
        return {**raw,'model':body['model'],'aim':{'workers':result['workers'],'execution_plane':result['execution_plane']}}

    @app.post('/aim/v06/openai/v1/chat/completions')
    async def v06_openai_chat(request: Request):
        _require_interface_or_admin(app, request)
        body = await request.json()
        requested=str(body.get('model') or '').strip()
        runtime_hint=str(body.get('aim_runtime') or body.get('runtime') or '').strip().lower()
        model=requested
        if requested.startswith('ollama/'):
            runtime_hint='ollama'; model=requested[len('ollama/'): ]
        elif requested.startswith('llama_cpp/'):
            runtime_hint='llama_cpp'; model=requested[len('llama_cpp/'): ]
        elif requested.startswith('llama.cpp/'):
            runtime_hint='llama_cpp'; model=requested[len('llama.cpp/'): ]
        if runtime_hint not in {'','llama_cpp','ollama'}:
            raise HTTPException(400,'aim_runtime/runtime must be llama_cpp or ollama')
        catalog=[x for x in await all_models() if str(x.get('name') or '') == model and x.get('runtime') in {'llama_cpp','ollama'}]
        if runtime_hint:
            catalog=[x for x in catalog if x.get('runtime') == runtime_hint]
        if not catalog:
            raise HTTPException(404, f'Model is not installed in the requested AIM OS catalog: {requested or model}')
        if len(catalog) > 1:
            preferred=str(getattr(getattr(app.state,'autopilot_v05',None),'config',{}).get('model_runtime') or 'llama_cpp')
            selected=next((x for x in catalog if x.get('runtime') == preferred), catalog[0])
        else:
            selected=catalog[0]
        runtime=str(selected.get('runtime') or 'llama_cpp')
        from .streaming_v56 import generation_options,public_stream
        opts=generation_options(body)
        opts['_cache_scope']=hashlib.sha256(str(request.headers.get('Authorization') or '').encode()).hexdigest()
        if body.get('stream'):return public_stream(app.state.fabric_v06,model,body.get('messages') or [],runtime,body.get('max_tokens') or body.get('max_completion_tokens'),opts)
        data = await app.state.fabric_v06.chat(model,body.get('messages') or [],runtime,body.get('max_tokens') or body.get('max_completion_tokens'),generation_options=opts)
        return {
            'id': data['request_id'], 'object':'chat.completion','created':int(time.time()),'model':requested or data['model'],
            'choices':data.get('raw_choices') or [{'index':0,'message':{'role':'assistant','content':data['message']},'finish_reason':'stop'}],
            'usage': data.get('raw_usage') or {}, 'aim': {'runtime':runtime,'workers':data.get('workers'),'latency_ms':data.get('latency_ms'),'context':data.get('context')},
        }

    @app.get('/aim/v06/discovery')
    async def v06_discovery_public():
        host = os.getenv('AIM_ADVERTISE_HOST') or _private_ip_for()
        mode = str(app.state.cluster_v06.data.get('mode') or 'solo')
        return {'product':'aim-os','version':V06_VERSION,'node_id':_local_node_id(),'fingerprint':_device_fingerprint(),'name':socket.gethostname(),'role':'solo' if mode == 'solo' else 'coordinator','mode':mode,'control_url':f'http://{_url_host(host)}:7800','approval_required':True}

    @app.post('/aim/v06/pair')
    async def v06_pair_public(request: Request):
        # Pairing secrets are never sent as plaintext. The operator-entered, high-entropy
        # one-time code is used only as a local PSK to decrypt an authenticated envelope.
        body = await request.json()
        envelope = (body or {}).get('envelope')
        if not isinstance(envelope, dict):
            raise HTTPException(400, 'Encrypted pairing envelope required')
        state = _ensure_pairing_code(); code = str(state.get('code') or '')
        try:
            decoded = _decrypt_pairing_envelope(code, envelope)
        except Exception:
            raise HTTPException(403, 'Pairing envelope authentication failed')
        p = run_helper(['unit','pair-worker'], timeout=120, stdin_text=json.dumps({'code':code,'payload':decoded},separators=(',',':')))
        if p.returncode != 0:
            raise HTTPException(403, (p.stdout+p.stderr)[-1200:])
        return {'accepted': True, 'transition': 'solo->worker', 'restart_pending': True, 'pairing_transport':'psk-aead'}

    @app.on_event('startup')
    async def _v06_startup():
        _ensure_pairing_code()
        app.state.cluster_v06.sync_native(_native_nodes(app))
        app.state.discovery_v06.start()
        async def lifecycle() -> None:
            await asyncio.sleep(3)
            while True:
                try:
                    await app.state.fabric_v06.refresh_workers()
                    stale = app.state.cluster_v06.housekeeping()
                    if stale:
                        print('AIM_OS_V06_STALE_WORKERS_REMOVED=' + ','.join(stale), flush=True)
                    # Any approved external worker means cluster mode. Apply the destructive
                    # coordinator policy only once per transition; periodic reconciliation must
                    # never restart services every 15 seconds.
                    snap = app.state.cluster_v06.snapshot()
                    if snap['approved_count'] > 0:
                        app.state.cluster_v06.data['mode'] = 'cluster'; app.state.cluster_v06.save()
                        if not app.state.cluster_v06.data.get('coordinator_cluster_policy_committed'):
                            app.state.cluster_v06.transaction('preparing', operation='auto-solo-to-cluster')
                            _run_role_transaction('coordinator')
                            app.state.cluster_v06.set_cluster_policy_committed(True)
                            app.state.cluster_v06.transaction('committed', operation='auto-solo-to-cluster')
                except Exception as exc:
                    print(f'AIM_OS_V06_LIFECYCLE_WARNING={exc}', flush=True)
                await asyncio.sleep(15)
        app.state.lifecycle_task_v06 = asyncio.create_task(lifecycle())

    @app.on_event('shutdown')
    async def _v06_shutdown():
        app.state.discovery_v06.stop()
        task = getattr(app.state, 'lifecycle_task_v06', None)
        if task:
            task.cancel()
            try:
                await task
            except BaseException:
                pass
