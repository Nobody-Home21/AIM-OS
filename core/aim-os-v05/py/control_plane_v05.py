from __future__ import annotations
from .role_api_v59 import install_role_api

import asyncio
import hashlib
import html
import hmac
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .central_services_v05 import CentralServices, all_models, app_list, consumer_sync_status, interface_agent_status, last_model_delete_status, runtime_status, ollama_models_sync, system_update_status
from .cluster_fabric_v06 import install_cluster_fabric_v06
from .commercial_fabric_v08 import install_commercial_fabric_v08
from .privileged_client_v14 import run_helper
from .fabric_http import coordinator_worker_client

V05_VERSION = '0.8.1'
V32_HF_CACHE_TTL = 300.0
_V32_HF_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_V32_HF_LOCK = asyncio.Lock()
V33_OLLAMA_CACHE_TTL = 300.0
_V33_OLLAMA_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_V33_OLLAMA_LOCK = asyncio.Lock()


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


def _probe_error(label: str, exc: Exception) -> dict[str, str]:
    detail = str(exc).strip() or repr(exc)
    return {'probe': label, 'type': type(exc).__name__, 'detail': detail[:1200]}


def _safe_sync_probe(label: str, fn, fallback: Any, errors: dict[str, dict[str, str]]) -> Any:
    try:
        return fn()
    except Exception as exc:
        errors[label] = _probe_error(label, exc)
        return fallback


async def _safe_async_probe(label: str, fn, fallback: Any, errors: dict[str, dict[str, str]]) -> Any:
    try:
        return await fn()
    except Exception as exc:
        errors[label] = _probe_error(label, exc)
        return fallback


def _normalize_probe_type(label: str, value: Any, expected_type, fallback: Any, errors: dict[str, dict[str, str]]) -> Any:
    if isinstance(value, expected_type):
        return value
    expected_name = getattr(expected_type, '__name__', str(expected_type))
    errors[label] = {
        'probe': label,
        'type': 'InvalidProbeResult',
        'detail': f'Expected {expected_name}, received {type(value).__name__}',
    }
    return fallback


def _bearer(request: Request) -> str | None:
    auth = request.headers.get('authorization') or ''
    return auth[7:] if auth.startswith('Bearer ') else None


def _principal(app, request: Request) -> dict[str, Any] | None:
    raw = _bearer(request)
    if getattr(app.state, 'security', None) and app.state.security.verify_admin(raw):
        return {'name': 'legacy-admin', 'role': 'admin'}
    rbac = getattr(app.state, 'rbac', None)
    if rbac:
        return rbac.verify(raw)
    return None


def _require_admin(app, request: Request) -> dict[str, Any]:
    principal = _principal(app, request)
    rbac = getattr(app.state, 'rbac', None)
    if not principal or not rbac or not rbac.allowed(principal, '*'):
        raise HTTPException(403, 'Administrator permission required')
    return principal


def _nodes(app) -> list[dict[str, Any]]:
    raw = getattr(app.state, 'nodes', {}) or {}
    values = raw.values() if isinstance(raw, dict) else raw
    return [_jsonable(v) for v in values]


def _node_by_ref(app, ref: str) -> dict[str, Any]:
    for node in _nodes(app):
        if str(node.get('node_id')) == ref or str(node.get('name')) == ref:
            return node
    raise HTTPException(404, f'Worker not found: {ref}')


def _approved_node_by_ref(app, ref: str) -> dict[str, Any]:
    node = _node_by_ref(app, ref)
    cluster = getattr(app.state, 'cluster_v06', None)
    if cluster is None:
        return node
    snap = cluster.snapshot()
    if str(snap.get('mode') or '').strip().lower() != 'cluster':
        return node
    node_id = str(node.get('node_id') or '')
    approved = {str(x.get('node_id') or '') for x in (snap.get('workers') or []) if x.get('approved') and x.get('state') not in {'removed_stale', 'removed_manual'}}
    if node_id not in approved:
        raise HTTPException(409, 'Worker network administration requires an approved AIM OS cluster member')
    return node


def _node_score(node: dict[str, Any], config: dict[str, Any]) -> float:
    if node.get('healthy') is False:
        return -1e9
    ops = node.get('operations') or {}
    if config.get('avoid_maintenance', True) and (ops.get('maintenance') or ops.get('drain')):
        return -1e9
    res = node.get('resources') or {}
    desc = node.get('resource_descriptor') or {}
    memory = desc.get('memory') or {}
    cpu = desc.get('cpu') or {}
    avail = float(memory.get('available_mb') or res.get('memory_available_mb') or 0)
    cpu_pct = float(cpu.get('utilization_percent') or res.get('cpu_percent') or 0)
    accel_free = float(desc.get('accelerator_memory_free_mb') or 0)
    accelerators = desc.get('accelerators') or res.get('accelerators') or []
    if cpu_pct > float(config.get('max_cpu_percent', 90)):
        return -1e8
    if avail < float(config.get('min_memory_available_mb', 512)):
        return -1e8
    return avail + accel_free * 4 + len(accelerators) * 50000 - cpu_pct * 20 - float(ops.get('active_jobs') or 0) * 500


def _native_route_path(app, endpoint_name: str) -> str | None:
    for route in getattr(app, 'routes', []):
        endpoint = getattr(route, 'endpoint', None)
        if getattr(endpoint, '__name__', None) == endpoint_name:
            return getattr(route, 'path', None)
    return None


async def _native_request(app, request: Request, endpoint_name: str, method: str, payload: dict[str, Any] | None = None) -> Any:
    path = _native_route_path(app, endpoint_name)
    if not path:
        raise HTTPException(501, f'Native AIM Mesh capability is not available: {endpoint_name}')
    token = _bearer(request)
    headers = {'Authorization': f'Bearer {token}'}
    async with httpx.AsyncClient(timeout=120) as client:
        r = await client.request(method, 'http://127.0.0.1:7800' + path, headers=headers, json=payload)
        if not r.is_success:
            raise HTTPException(r.status_code, r.text[:1000])
        return r.json() if r.content else {}


async def _node_request(app, node: dict[str, Any], method: str, path: str, payload: dict[str, Any] | None = None, timeout: float = 30) -> Any:
    # Approved cluster workers expose a private-CA HTTPS endpoint that requires
    # the coordinator's client certificate. Never let these requests fall back
    # to HTTPX's public/default CA store: doing so rejects the AIM cluster CA and
    # bypasses the client identity required by worker mTLS.
    base_url = str(node.get('fabric_endpoint') or node.get('agent_url') or '').rstrip('/')
    url = base_url + path
    if not url.startswith(('http://', 'https://')):
        raise HTTPException(502, 'Worker has no usable fabric endpoint')
    headers = {'Authorization': f"Bearer {getattr(app.state, 'cluster_key', '')}"}
    try:
        client = coordinator_worker_client(timeout=timeout) if url.lower().startswith('https://') else httpx.AsyncClient(timeout=timeout, trust_env=False)
        async with client:
            r = await client.request(method, url, headers=headers, json=payload)
            r.raise_for_status()
            return r.json() if r.content else {}
    except httpx.HTTPStatusError as exc:
        raise HTTPException(exc.response.status_code, exc.response.text[:1000])
    except Exception as exc:
        transport = 'mTLS' if url.lower().startswith('https://') else 'HTTP'
        raise HTTPException(502, f'Worker {transport} request failed: {exc}')


def _canonical(manifest: dict[str, Any]) -> bytes:
    return json.dumps(manifest, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')


def _sign_manifest(app, manifest: dict[str, Any]) -> str:
    key = str(getattr(app.state, 'cluster_key', ''))
    if not key:
        raise HTTPException(500, 'Cluster key is not configured')
    return hmac.new(key.encode('utf-8'), _canonical(manifest), hashlib.sha256).hexdigest()


def _read_local_meminfo() -> dict[str, int]:
    values: dict[str, int] = {}
    try:
        for line in Path('/proc/meminfo').read_text(encoding='utf-8').splitlines():
            key, raw = line.split(':', 1)
            values[key] = int(raw.strip().split()[0]) * 1024
    except Exception:
        pass
    return values


def _local_capacity_descriptor() -> dict[str, Any]:
    mem = _read_local_meminfo()
    accelerators: list[dict[str, Any]] = []
    try:
        import shutil, subprocess
        nvidia = shutil.which('nvidia-smi')
        if nvidia:
            proc = subprocess.run(
                [nvidia, '--query-gpu=name,memory.total', '--format=csv,noheader,nounits'],
                capture_output=True, text=True, timeout=3,
            )
            for line in (proc.stdout or '').splitlines():
                parts = [x.strip() for x in line.split(',')]
                if len(parts) >= 2:
                    accelerators.append({'type': 'nvidia', 'name': parts[0], 'memory_total_mb': float(parts[1])})
    except Exception:
        pass
    return {
        'cpu_logical': os.cpu_count() or 0,
        'memory_total_bytes': int(mem.get('MemTotal', 0)),
        'memory_available_bytes': int(mem.get('MemAvailable', 0)),
        'accelerators': accelerators,
    }


def _coordinator_storage_snapshot() -> dict[str, Any]:
    path = Path('/var/lib/aim-os')
    try:
        usage = shutil.disk_usage(path if path.exists() else '/')
        return {
            'path': str(path), 'authoritative_data': True,
            'total_bytes': int(usage.total), 'used_bytes': int(usage.used), 'free_bytes': int(usage.free),
            'used_percent': round((usage.used * 100.0 / usage.total), 1) if usage.total else 0.0,
        }
    except Exception as exc:
        return {'path': str(path), 'authoritative_data': True, 'error': str(exc), 'total_bytes': 0, 'used_bytes': 0, 'free_bytes': 0, 'used_percent': 0.0}


def _persistent_interface_key() -> str:
    try:
        for line in Path('/etc/aim-mesh/aim.env').read_text(encoding='utf-8').splitlines():
            if line.startswith('AIM_INTERFACE_KEY='):
                return line.split('=', 1)[1].strip()
    except Exception:
        pass
    return ''


def _interface_key_status() -> dict[str, Any]:
    key = _persistent_interface_key()
    return {
        'configured': bool(key),
        'fingerprint': hashlib.sha256(key.encode('utf-8')).hexdigest()[:16] if key else None,
        'length': len(key) if key else 0,
        'persistent_path': '/etc/aim-mesh/aim.env',
        'managed_consumers': ['AIM OpenAI-compatible broker', 'Open WebUI', 'AIM-managed OpenClaw', 'AIM-managed Hermes'],
        'external_clients_require_manual_update': True,
    }


def _capacity_index(cpu_cores: float, memory_bytes: float, accelerator_count: int, accelerator_memory_mb: float) -> float:
    # Resource heuristic for visual comparison only; deliberately not presented as FLOPS.
    ram_gb = memory_bytes / (1024 ** 3)
    vram_gb = accelerator_memory_mb / 1024.0
    return round(cpu_cores + (ram_gb / 8.0) + accelerator_count * 16.0 + vram_gb * 4.0, 1)


class TelemetryStore:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.traces: dict[str, dict[str, Any]] = {}
        self.completed: list[dict[str, Any]] = []
        self.total_requests = 0
        self.failed_requests = 0
        self.total_prompt_tokens = 0
        self.total_completion_tokens = 0

    def start(self, runtime: str, model: str, request_id: str | None = None, execution_plane: str = 'coordinator-runtime') -> str:
        request_id = str(request_id or '').strip() or ('req-' + uuid.uuid4().hex[:10])
        now = time.time()
        trace = {
            'id': request_id, 'state': 'running', 'runtime': runtime, 'model': model,
            'started_at': now, 'finished_at': None, 'latency_ms': None,
            'execution_plane': str(execution_plane or 'coordinator-runtime'), 'distributed': False,
            'workers': [], 'stages': [], 'metrics': {}, 'error': None,
        }
        with self.lock:
            self.traces[request_id] = trace
            self._stage_locked(trace, 'accepted', 'Coordinator accepted request', 'coordinator')
            self._trim_locked()
        return request_id

    def _stage_locked(self, trace: dict[str, Any], name: str, detail: str, handler: str) -> None:
        trace['stages'].append({'name': name, 'detail': detail, 'handler': handler, 'at': time.time()})

    def stage(self, request_id: str, name: str, detail: str, handler: str = 'coordinator') -> None:
        with self.lock:
            trace = self.traces.get(request_id)
            if trace:
                self._stage_locked(trace, name, detail, handler)

    def assign_workers(self, request_id: str, workers: list[dict[str, Any]], distributed: bool = False) -> None:
        with self.lock:
            trace = self.traces.get(request_id)
            if trace:
                trace['workers'] = _jsonable(workers or [])
                trace['distributed'] = bool(distributed)
                trace['execution_plane'] = 'distributed-compute' if distributed else 'worker-compute'

    def finish(self, request_id: str, metrics: dict[str, Any], latency_ms: float, workers: list[dict[str, Any]] | None = None, distributed: bool = False, execution_plane: str | None = None) -> None:
        with self.lock:
            trace = self.traces.get(request_id)
            if not trace:
                return
            trace['state'] = 'succeeded'; trace['finished_at'] = time.time(); trace['latency_ms'] = latency_ms
            trace['metrics'] = _jsonable(metrics); trace['workers'] = _jsonable(workers or []); trace['distributed'] = bool(distributed)
            if execution_plane:
                trace['execution_plane'] = str(execution_plane)
            elif workers:
                trace['execution_plane'] = 'distributed-compute' if distributed else 'worker-compute'
            usage = metrics.get('usage') or {}
            prompt = int(usage.get('prompt_tokens') or metrics.get('prompt_eval_count') or 0)
            completion = int(usage.get('completion_tokens') or metrics.get('eval_count') or 0)
            self.total_requests += 1; self.total_prompt_tokens += prompt; self.total_completion_tokens += completion
            self._stage_locked(trace, 'completed', 'Response returned to client', 'coordinator')
            self.completed.insert(0, dict(trace)); self.completed = self.completed[:100]
            self._trim_locked()

    def fail(self, request_id: str, error: str) -> None:
        with self.lock:
            trace = self.traces.get(request_id)
            if not trace:
                return
            finished = time.time()
            trace['state'] = 'failed'; trace['finished_at'] = finished; trace['error'] = str(error)[:1200]
            started = float(trace.get('started_at') or finished)
            trace['latency_ms'] = round(max(0.0, finished - started) * 1000.0, 2)
            self.failed_requests += 1
            self._stage_locked(trace, 'failed', str(error)[:300], 'coordinator')
            self.completed.insert(0, dict(trace)); self.completed = self.completed[:100]
            self._trim_locked()

    def _trim_locked(self) -> None:
        if len(self.traces) > 150:
            ordered = sorted(self.traces.values(), key=lambda x: float(x.get('started_at') or 0), reverse=True)[:150]
            self.traces = {x['id']: x for x in ordered}

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            active = [dict(x) for x in self.traces.values() if x.get('state') == 'running']
            recent = [dict(x) for x in self.completed[:20]]
            last = recent[0] if recent else None
            rolling = recent[:10]
            gen_rates: list[float] = []
            prompt_rates: list[float] = []
            for x in rolling:
                m = x.get('metrics') or {}
                t = m.get('timings') or {}
                gen = t.get('predicted_per_second') or m.get('generation_tps')
                prompt = t.get('prompt_per_second') or m.get('prompt_tps')
                if gen is not None:
                    try: gen_rates.append(float(gen))
                    except Exception: pass
                if prompt is not None:
                    try: prompt_rates.append(float(prompt))
                    except Exception: pass
            return {
                'active_requests': active,
                'recent_requests': recent,
                'totals': {
                    'requests': self.total_requests,
                    'successful_requests': self.total_requests,
                    'failed_requests': self.failed_requests,
                    'attempts': self.total_requests + self.failed_requests,
                    'prompt_tokens': self.total_prompt_tokens,
                    'completion_tokens': self.total_completion_tokens,
                    'tokens': self.total_prompt_tokens + self.total_completion_tokens,
                },
                'throughput': {
                    'last_generation_tps': ((last or {}).get('metrics') or {}).get('generation_tps') or (((last or {}).get('metrics') or {}).get('timings') or {}).get('predicted_per_second'),
                    'last_prompt_tps': ((last or {}).get('metrics') or {}).get('prompt_tps') or (((last or {}).get('metrics') or {}).get('timings') or {}).get('prompt_per_second'),
                    'rolling_generation_tps': round(sum(gen_rates) / len(gen_rates), 2) if gen_rates else None,
                    'rolling_prompt_tps': round(sum(prompt_rates) / len(prompt_rates), 2) if prompt_rates else None,
                },
            }



def _prometheus_values(text: str) -> dict[str, float]:
    values: dict[str, float] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        match = re.match(r'^([^\s{]+)(?:\{[^}]*\})?\s+([-+0-9.eE]+)$', line)
        if not match:
            continue
        try:
            values[match.group(1)] = values.get(match.group(1), 0.0) + float(match.group(2))
        except Exception:
            pass
    return values


async def _llama_live_metrics() -> dict[str, Any]:
    result = {
        'available': False, 'models': [], 'requests_processing': 0.0, 'requests_deferred': 0.0,
        'prompt_tps': None, 'generation_tps': None, 'prompt_tokens_total': 0.0,
        'completion_tokens_total': 0.0,
    }
    try:
        async with httpx.AsyncClient(timeout=2.5) as client:
            models_response = await client.get('http://127.0.0.1:8081/models')
            if not models_response.is_success:
                return result
            raw = models_response.json()
            models = raw.get('data') if isinstance(raw, dict) else raw
            if not isinstance(models, list):
                models = []
            loaded = []
            for item in models:
                if not isinstance(item, dict):
                    continue
                model_id = item.get('id') or item.get('model')
                status = str(item.get('status') or item.get('state') or '').lower()
                if model_id and (not status or status in {'loaded', 'ready', 'running'}):
                    loaded.append(str(model_id))
            result['models'] = loaded
            prompt_rates: list[float] = []; gen_rates: list[float] = []
            for model_id in loaded[:8]:
                metrics_response = await client.get('http://127.0.0.1:8081/metrics', params={'model': model_id})
                if not metrics_response.is_success:
                    continue
                values = _prometheus_values(metrics_response.text)
                result['available'] = True
                result['requests_processing'] += values.get('llamacpp:requests_processing', 0.0)
                result['requests_deferred'] += values.get('llamacpp:requests_deferred', 0.0)
                result['prompt_tokens_total'] += values.get('llamacpp:prompt_tokens_total', 0.0)
                result['completion_tokens_total'] += values.get('llamacpp:tokens_predicted_total', 0.0)
                if 'llamacpp:prompt_tokens_seconds' in values:
                    prompt_rates.append(values['llamacpp:prompt_tokens_seconds'])
                if 'llamacpp:predicted_tokens_seconds' in values:
                    gen_rates.append(values['llamacpp:predicted_tokens_seconds'])
            if prompt_rates:
                result['prompt_tps'] = round(sum(prompt_rates), 2)
            if gen_rates:
                result['generation_tps'] = round(sum(gen_rates), 2)
    except Exception:
        pass
    return result


def _extract_accelerator_memory(worker: dict[str, Any]) -> tuple[int, float]:
    activity = worker.get('activity') or {}
    acc = activity.get('accelerators') or []
    if acc:
        return len(acc), sum(float(x.get('memory_total_mb') or 0) for x in acc if isinstance(x, dict))
    descriptor = worker.get('resource_descriptor') or {}
    acc = descriptor.get('accelerators') or []
    total = float(descriptor.get('accelerator_memory_total_mb') or 0)
    if not total:
        for x in acc:
            if isinstance(x, dict):
                total += float(x.get('memory_total_mb') or x.get('memory_mb') or 0)
    return len(acc), total


def _fabric_summary(workers: list[dict[str, Any]], telemetry: dict[str, Any], llama_metrics: dict[str, Any], mode: str = 'cluster') -> dict[str, Any]:
    # Capacity is execution-plane capacity, not physical hardware inventory. In
    # Cluster mode the coordinator is explicitly non-compute, so counting its CPU,
    # RAM, or accelerators would overstate the fabric available to inference. Solo
    # mode intentionally co-locates control/storage/compute and therefore includes
    # the local unit.
    include_local = str(mode or '').strip().lower() == 'solo'
    local = _local_capacity_descriptor() if include_local else {}
    total_cpu = float(local.get('cpu_logical') or 0)
    total_memory = float(local.get('memory_total_bytes') or 0)
    accelerator_count = len(local.get('accelerators') or [])
    accelerator_memory_mb = sum(float(x.get('memory_total_mb') or 0) for x in local.get('accelerators') or [])
    active_workers = 0
    worker_loads = []
    for worker in workers:
        # _worker_compute_inventory already filters Cluster mode to the authoritative
        # Approved + Online membership set. Optional activity/compute probe warnings
        # must not erase otherwise known resource capacity for a reachable member.
        activity = worker.get('activity') or {}
        cpu = activity.get('cpu') or {}
        memory = activity.get('memory') or {}
        cores = float(cpu.get('logical_cores') or worker.get('resources', {}).get('cpu_logical') or 0)
        mem_bytes = float(memory.get('total_bytes') or 0)
        if not mem_bytes:
            desc_mem = (worker.get('resource_descriptor') or {}).get('memory') or {}
            mem_bytes = float(desc_mem.get('total_mb') or 0) * 1024 * 1024
        acc_count, acc_mem = _extract_accelerator_memory(worker)
        total_cpu += cores; total_memory += mem_bytes; accelerator_count += acc_count; accelerator_memory_mb += acc_mem
        if worker.get('healthy') is not False:
            active_workers += 1
        worker_loads.append(float(cpu.get('utilization_percent') or 0))
    current_gen = llama_metrics.get('generation_tps')
    current_prompt = llama_metrics.get('prompt_tps')
    throughput = telemetry.get('throughput') or {}
    if current_gen is None:
        current_gen = throughput.get('last_generation_tps') or throughput.get('rolling_generation_tps')
    if current_prompt is None:
        current_prompt = throughput.get('last_prompt_tps') or throughput.get('rolling_prompt_tps')
    totals = telemetry.get('totals') or {}
    return {
        'cpu_logical': int(total_cpu), 'memory_total_bytes': int(total_memory),
        'accelerator_count': accelerator_count, 'accelerator_memory_mb': round(accelerator_memory_mb, 1),
        'healthy_workers': active_workers, 'worker_count': len(workers),
        'includes_local_compute': include_local,
        'worker_cpu_average_percent': round(sum(worker_loads) / len(worker_loads), 1) if worker_loads else 0.0,
        'capacity_index': _capacity_index(total_cpu, total_memory, accelerator_count, accelerator_memory_mb),
        'capacity_index_note': 'AIM resource heuristic for relative capacity; not FLOPS or a benchmark.',
        'generation_tps': current_gen, 'prompt_tps': current_prompt,
        'requests_processing': int(llama_metrics.get('requests_processing') or len(telemetry.get('active_requests') or [])),
        'requests_deferred': int(llama_metrics.get('requests_deferred') or 0),
        'total_tokens_observed': int(max(float(totals.get('tokens') or 0), float(llama_metrics.get('prompt_tokens_total') or 0) + float(llama_metrics.get('completion_tokens_total') or 0))),
        'token_source': 'llama.cpp metrics' if llama_metrics.get('available') else 'AIM request telemetry',
    }


class AutopilotStore:
    DEFAULTS = {
        'enabled': True,
        'reconcile_interval_seconds': 30,
        'auto_restart_runtimes': True,
        'desired_models': [],
        'predictive_cache': True,
        'predictive_threshold': 3,
        'max_cpu_percent': 90,
        'min_memory_available_mb': 512,
        'avoid_maintenance': True,
        'auto_prepare_compute_executors': False,
        'model_runtime': 'llama_cpp',
    }

    def __init__(self) -> None:
        from pathlib import Path
        state = Path(os.getenv('AIM_MESH_STATE_DIR') or '/var/lib/aim-mesh')
        self.path = state / 'autopilot-v05.json'
        self.usage_path = state / 'model-usage-v05.json'
        self.config = dict(self.DEFAULTS)
        self.usage: dict[str, int] = {}
        self.last_run: dict[str, Any] = {'at': None, 'actions': [], 'errors': []}
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
            if isinstance(data, dict):
                for key in self.DEFAULTS:
                    if key in data:
                        self.config[key] = data[key]
        except Exception:
            pass
        try:
            data = json.loads(self.usage_path.read_text(encoding='utf-8'))
            if isinstance(data, dict):
                self.usage = {str(k): int(v) for k, v in data.items()}
        except Exception:
            pass
        self._normalize()

    def _write(self, path, data):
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

    def _normalize(self) -> None:
        self.config['reconcile_interval_seconds'] = max(10, min(3600, int(self.config.get('reconcile_interval_seconds', 30))))
        self.config['predictive_threshold'] = max(1, min(100000, int(self.config.get('predictive_threshold', 3))))
        runtime = str(self.config.get('model_runtime') or 'llama_cpp').strip().lower()
        self.config['model_runtime'] = runtime if runtime in {'ollama', 'llama_cpp'} else 'llama_cpp'
        desired = self.config.get('desired_models') or []
        self.config['desired_models'] = [str(x)[:200] for x in desired if str(x).strip()][:100]

    def save(self) -> None:
        self._normalize()
        self._write(self.path, self.config)
        self._write(self.usage_path, self.usage)

    def record_model_use(self, model: str) -> None:
        self.usage[model] = self.usage.get(model, 0) + 1
        self.save()

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        for key, value in patch.items():
            if key in self.DEFAULTS:
                self.config[key] = value
        self.save()
        return dict(self.config)


APP_CATALOG = [
    {'id':'librechat','name':'LibreChat','requires_runtime':'docker','description':'Managed LibreChat and MongoDB stack using the AIM worker broker.'},
    {
        'id': 'open-webui', 'name': 'Open WebUI',
        'description': 'Legacy Docker deployment of Open WebUI. Prefer Interfaces & Agents -> Open WebUI -> Native.',
        'requires_runtime': 'docker',
        'manifest': {
            'id': 'open-webui', 'name': 'Open WebUI', 'image': 'ghcr.io/open-webui/open-webui:main',
            'ports': [], 'env': {'OLLAMA_BASE_URL': 'http://127.0.0.1:11434', 'OPENAI_API_BASE_URL': 'http://127.0.0.1:8081/v1', 'OPENAI_API_KEY': 'aim-local', 'ENABLE_BASE_MODELS_CACHE': 'False', 'MODELS_CACHE_TTL': '5'},
            'volumes': [{'name': 'data', 'target': '/app/backend/data'}],
            'add_host_gateway': False, 'network_mode': 'host',
        },
    },
]

RUNTIME_CATALOG = [
    {'id': 'llama_cpp', 'name': 'llama.cpp', 'installable': True, 'kind': 'llm-runtime', 'owner': 'coordinator', 'recommended': True, 'optional': True, 'note': 'On-demand AIM GGUF/Hugging Face management and execution runtime.'},
    {'id': 'ollama', 'name': 'Ollama', 'installable': True, 'kind': 'llm-runtime', 'owner': 'coordinator', 'optional': True, 'note': 'First-class alternative model catalog/runtime when installed; Cluster execution uses AIM secure GGUF worker staging.'},
    {'id': 'docker', 'name': 'Docker Engine', 'installable': True, 'kind': 'app-runtime', 'owner': 'coordinator', 'optional': True, 'note': 'Optional for OCI apps; native Open WebUI does not require Docker.'},
]

INTERFACE_AGENT_CATALOG = [
    {'id':'librechat','name':'LibreChat','category':'interface','methods':['native','docker'],'recommended_method':'native','description':'Managed LibreChat with MongoDB and the AIM worker broker. Native method uses llama.cpp without Docker; Docker method requires Ollama and installs Docker automatically.'},
    {'id': 'api-only', 'name': 'AIM API / Control Center', 'category': 'built-in', 'methods': [], 'built_in': True, 'description': 'No additional interface or agent. Smallest coordinator footprint; use the built-in API and Control Center.'},
    {'id': 'open-webui', 'name': 'Open WebUI', 'category': 'interface', 'methods': ['native', 'docker'], 'recommended_method': 'native', 'description': 'Multi-user web interface. Native installation uses Python/uv and requires no Docker.'},
    {'id': 'openclaw', 'name': 'OpenClaw', 'category': 'agent', 'methods': ['native'], 'recommended_method': 'native', 'description': 'Personal autonomous assistant and Gateway. Onboarding is required; local coordinator Ollama can be selected as its provider.'},
    {'id': 'hermes', 'name': 'Hermes Agent', 'category': 'agent', 'methods': ['native'], 'recommended_method': 'native', 'description': 'Autonomous agent with memory, skills, gateways and scheduled work. Setup is required; it can use coordinator Ollama or an OpenAI-compatible AIM/llama.cpp endpoint.'},
]


async def _worker_compute_inventory(app) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []

    # In Cluster mode the AIM OS membership/fabric probe is authoritative for live
    # worker health.  The native AIM Mesh node registry has its own heartbeat timer and
    # can briefly retain healthy=False immediately after a successful repair/restart.
    # Reusing that stale boolean made the Control Center and release validator report an
    # unhealthy worker even while authenticated mTLS compute/activity requests succeeded.
    cluster_state = getattr(app.state, 'cluster_v06', None)
    fabric = getattr(app.state, 'fabric_v06', None)
    if cluster_state is not None and fabric is not None:
        snap = cluster_state.snapshot()
        if str(snap.get('mode') or '').strip().lower() == 'cluster':
            rows = await fabric.refresh_workers()
            for node in rows:
                item = {
                    'node_id': node.get('node_id'), 'name': node.get('name'),
                    'agent_url': node.get('fabric_endpoint') or node.get('agent_url'),
                    'healthy': node.get('state') == 'online',
                    'score': round(float(node.get('score') or _node_score(node, app.state.autopilot_v05.config)), 2),
                    'resources': node.get('resources') or {},
                    'resource_descriptor': node.get('resource_descriptor') or {},
                    'capabilities': node.get('capabilities') or [],
                    'compute': node.get('compute') or {},
                    'activity': node.get('activity') or {},
                    'hardware': node.get('hardware') or {},
                    # Preserve the native descriptor/operations block for v32 fit
                    # planning.  Secure multi-worker compatibility depends on an
                    # actual high-speed fabric link plus the mTLS tunnel capability,
                    # not merely on the number of healthy workers.
                    'native': node.get('native') or {},
                    'fabric_links': node.get('fabric_links') or (node.get('resource_descriptor') or {}).get('fabric_links') or [],
                }
                warnings = node.get('probe_warnings') or []
                if warnings:
                    item['compute_warning'] = '; '.join(str(x) for x in warnings[:4])
                result.append(item)
            result.sort(key=lambda x: x['score'], reverse=True)
            return result

    # Solo/legacy fallback. A successful authenticated worker request is a stronger
    # current health signal than a cached native-node boolean, so promote health after
    # the live request succeeds.
    approved_online = None
    if cluster_state is not None:
        snap = cluster_state.snapshot()
        approved_online = {str(x.get('node_id')) for x in snap.get('online_workers', [])}
    for node in _nodes(app):
        if approved_online is not None and str(node.get('node_id')) not in approved_online:
            continue
        item = {
            'node_id': node.get('node_id'), 'name': node.get('name'), 'agent_url': node.get('agent_url'),
            'healthy': node.get('healthy'), 'score': round(_node_score(node, app.state.autopilot_v05.config), 2),
            'resources': node.get('resources') or {}, 'resource_descriptor': node.get('resource_descriptor') or {},
            'capabilities': node.get('capabilities') or [], 'compute': None, 'hardware': {},
            'native': node.get('native') or {}, 'fabric_links': node.get('fabric_links') or (node.get('resource_descriptor') or {}).get('fabric_links') or [],
        }
        try:
            compute_task = _node_request(app, node, 'GET', '/aim/v05/node/compute', timeout=5)
            activity_task = _node_request(app, node, 'GET', '/aim/v05/node/activity', timeout=5)
            hardware_task = _node_request(app, node, 'GET', '/aim/v41/node/hardware', timeout=5)
            item['compute'], item['activity'], item['hardware'] = await asyncio.gather(compute_task, activity_task, hardware_task)
            item['healthy'] = True
        except Exception as exc:
            item['compute_error'] = str(exc)
            try:
                item['compute'] = await _node_request(app, node, 'GET', '/aim/v05/node/compute', timeout=3)
                item['healthy'] = True
            except Exception:
                pass
        result.append(item)
    result.sort(key=lambda x: x['score'], reverse=True)
    return result



def _coordinator_private_ipv4() -> str:
    candidates: list[str] = []
    for key in ('AIM_ADVERTISE_HOST', 'AIM_COMPUTE_BIND'):
        raw = str(os.getenv(key) or '').strip()
        if raw:
            candidates.append(raw)
    try:
        for line in Path('/etc/aim-mesh/aim.env').read_text(encoding='utf-8').splitlines():
            if line.startswith(('AIM_ADVERTISE_HOST=', 'AIM_COMPUTE_BIND=')):
                candidates.append(line.split('=', 1)[1].strip())
    except Exception:
        pass
    try:
        proc = subprocess.run(['ip', '-j', '-4', 'addr', 'show', 'scope', 'global'], capture_output=True, text=True, timeout=4)
        rows = json.loads(proc.stdout or '[]') if proc.returncode == 0 else []
        for row in rows:
            name = str(row.get('ifname') or '')
            if name.startswith(('docker', 'br-', 'veth', 'virbr')):
                continue
            for info in row.get('addr_info') or []:
                local = str(info.get('local') or '')
                if local:
                    candidates.append(local)
    except Exception:
        pass
    for raw in candidates:
        try:
            ip = ipaddress.ip_address(raw.split('%', 1)[0])
        except ValueError:
            continue
        if ip.version == 4 and ip.is_private and not ip.is_loopback and not ip.is_link_local:
            return str(ip)
    for raw in candidates:
        try:
            ip = ipaddress.ip_address(raw.split('%', 1)[0])
        except ValueError:
            continue
        if ip.version == 4 and not ip.is_loopback and not ip.is_link_local:
            return str(ip)
    return '127.0.0.1'


def _launcher_status(app=None) -> list[dict[str, Any]]:
    host = _coordinator_private_ipv4()
    items = {str(x.get('id')): x for x in interface_agent_status()}
    spec = {
        'librechat': {'name':'LibreChat','port':3080,'icon':'librechat','health_url':'http://127.0.0.1:3080/health'},
        'open-webui': {'name': 'Open WebUI', 'port': 8080, 'icon': 'open-webui', 'health_url': 'http://127.0.0.1:8080/health'},
        'openclaw': {'name': 'Open Claw', 'port': 18789, 'icon': 'openclaw', 'health_url': 'http://127.0.0.1:18789/'},
        'hermes': {'name': 'Hermes', 'port': 9119, 'icon': 'hermes', 'health_url': 'http://127.0.0.1:9119/'},
    }
    # Suppress launchers for the complete lifecycle transaction, not merely
    # after the service has stopped.  This makes reinstall/remove/start/restart
    # immediately disappear from the launch surface until the background job has
    # finished and the readiness probe passes again.
    busy: set[str] = set()
    try:
        jobs = app.state.central_services_v05.jobs.list() if app is not None else []
        for job in jobs:
            if str(job.get('state') or '') not in {'queued', 'running'}:
                continue
            if not str(job.get('kind') or '').startswith('experience.'):
                continue
            component = str((job.get('payload') or {}).get('component') or '').strip().lower()
            if component:
                busy.add(component)
    except Exception:
        pass
    result: list[dict[str, Any]] = []
    for component_id, cfg in spec.items():
        state = items.get(component_id) or {}
        if component_id == 'hermes':
            healthy = bool(state.get('dashboard_healthy'))
            running = bool(state.get('dashboard_running'))
        else:
            healthy = bool(state.get('healthy'))
            running = bool(state.get('running'))
        installed = bool(state.get('installed'))
        setup = bool(state.get('requires_setup'))
        lifecycle_busy = component_id in busy
        launch_ready = installed and running and healthy and not setup and not lifecycle_busy and host != '127.0.0.1'
        if launch_ready:
            detail = 'Ready to launch'
        elif lifecycle_busy:
            detail = 'Install/remove/start/restart operation in progress; launcher is intentionally withheld until readiness reconverges'
        elif setup:
            detail = 'Initial application/agent setup is required'
        elif component_id == 'hermes' and installed and not running:
            detail = 'Hermes dashboard is not LAN-ready; configure a supported dashboard authentication provider and restart Hermes'
        elif component_id == 'openclaw' and installed and not running:
            detail = 'OpenClaw Gateway is not LAN-ready; verify Gateway authentication/bind configuration and restart OpenClaw'
        elif installed:
            detail = 'Installed but its launcher readiness probe has not passed'
        else:
            detail = 'Not installed'
        result.append({
            'id': component_id,
            'name': cfg['name'],
            'icon': cfg['icon'],
            'installed': installed,
            'running': running,
            'healthy': healthy,
            'requires_setup': setup,
            'available': launch_ready,
            'lifecycle_busy': lifecycle_busy,
            'launch_url': f"http://{host}:{cfg['port']}/" if launch_ready else None,
            'private_host': host,
            'port': cfg['port'],
            'availability_policy': 'shown-only-when-installed-running-healthy-and-private-addressable',
            'detail': detail,
        })
    return result


def _parse_helper_json(proc, label: str) -> dict[str, Any]:
    if proc.returncode != 0:
        raise HTTPException(500, (proc.stdout or f'{label} failed')[-2400:])
    text = (proc.stdout or '').strip()
    # The root helper may emit command diagnostics before its final JSON object. Parse
    # the last JSON-looking line first, then fall back to the complete output.
    for raw in reversed(text.splitlines()):
        raw = raw.strip()
        if not raw.startswith(('{', '[')):
            continue
        try:
            value = json.loads(raw)
            return value if isinstance(value, dict) else {'items': value}
        except Exception:
            pass
    try:
        value = json.loads(text or '{}')
        return value if isinstance(value, dict) else {'items': value}
    except Exception:
        return {'detail': text[-2400:]}


def _local_network_status() -> dict[str, Any]:
    try:
        return _parse_helper_json(run_helper(['network', 'status'], timeout=15), 'network status')
    except Exception as exc:
        return {'hostname': socket.gethostname(), 'role': 'coordinator', 'manager': 'unavailable', 'apply_supported': False, 'interfaces': [], 'dns': [], 'error': str(exc)}


_MODEL_CATEGORY_TERMS: dict[str, tuple[str, ...]] = {
    'coding': ('code', 'coder', 'programming'),
    'vision': ('vision', 'image-text', 'image text', 'multimodal', 'vl-', 'vlm'),
    'reasoning': ('reason', 'thinking', 'cot', 'r1-', 'qwq'),
    'roleplay': ('roleplay', 'role-play', 'role play', 'character'),
    'agentic': ('tool', 'function-call', 'function call', 'agent', 'agentic'),
    'embeddings': ('embed', 'feature-extraction', 'feature extraction', 'sentence-similarity', 'sentence similarity'),
    'chat': ('text-generation', 'text generation', 'conversational', 'chat', 'instruct'),
    # Security-specialist discovery deliberately uses explicit offensive-security /
    # infosec signals rather than inferring capability from unrelated model families.
    'pentest': (
        'pentest', 'pen-test', 'pen test', 'penetration-test', 'penetration test',
        'penetration-testing', 'penetration testing', 'hacking', 'hacker', 'ethical-hack',
        'ethical hack', 'infosec', 'information-security', 'information security',
        'cybersecurity', 'cyber-security', 'cyber security', 'cybersec', 'cyber',
        'offensive-security', 'offensive security', 'offsec', 'red-team', 'red team',
        'redteam', 'ctf', 'capture-the-flag', 'capture the flag', 'exploit',
        'exploitation', 'vulnerability', 'vulnerabilities', 'vuln', 'security-research',
        'security research',
    ),
    # These are explicit model/repository claims commonly used for models whose
    # refusal/safety tuning has intentionally been reduced or removed.
    'unrestricted': (
        'unrestricted', 'un-restricted', 'uncensored', 'un-censored', 'unfiltered',
        'un-filtered', 'unbound', 'un-bound', 'unhinged', 'un-hinged',
        'unrestrained', 'un-restrained', 'unaligned', 'un-aligned', 'abliterated',
        'abliteration', 'heretic', 'decensored', 'de-censored', 'no-refusal',
        'no refusal', 'refusal-free', 'refusal free', 'anti-refusal', 'anti refusal',
        'no-guardrail', 'no guardrail', 'no-guardrails', 'no guardrails', 'jailbreak',
    ),
}

_MODEL_CATEGORY_DISCOVERY_HINTS: dict[str, tuple[str, ...]] = {
    'chat': ('instruct',),
    'coding': ('coder',),
    'vision': ('vision',),
    'reasoning': ('reasoning',),
    'roleplay': ('roleplay',),
    'agentic': ('tool',),
    'embeddings': ('embedding',),
    # Multiple bounded search rounds prevent a single vocabulary choice from hiding
    # relevant specialist models before normal hardware-fit admission is applied.
    'pentest': ('pentest', 'cyber', 'hacking', 'red-team', 'infosec'),
    'unrestricted': ('unrestricted', 'uncensored', 'unfiltered', 'unhinged', 'abliterated', 'heretic'),
}


def _normalize_model_category(value: str) -> str:
    category = str(value or 'all').strip().lower() or 'all'
    # v44 called this category `uncensored`; retain the API alias so older clients
    # continue to work while v45 presents the clearer first-class label Unrestricted.
    if category == 'uncensored':
        category = 'unrestricted'
    return category


def _tag_categories(model: dict[str, Any]) -> list[str]:
    tags = model.get('tags') or []
    if isinstance(tags, str):
        tags = [tags]
    fields = [
        str(model.get('id') or ''),
        str(model.get('modelId') or ''),
        str(model.get('name') or ''),
        str(model.get('pipeline_tag') or ''),
        str(model.get('library_name') or ''),
        ' '.join(str(x) for x in tags),
    ]
    raw = ' '.join(fields).lower()
    # Search both original metadata and a separator-normalized form so tags such as
    # red_team, red-team, penetration.testing and no_guardrails classify identically.
    normalized = re.sub(r'[^a-z0-9]+', ' ', raw)
    cats = {'all'}
    for category, terms in _MODEL_CATEGORY_TERMS.items():
        for term in terms:
            term_l = term.lower()
            term_normalized = re.sub(r'[^a-z0-9]+', ' ', term_l).strip()
            if term_l in raw or (term_normalized and term_normalized in normalized):
                cats.add(category)
                break
    if cats == {'all'}:
        cats.add('general')
    return sorted(cats)


def _quant_from_filename(name: str) -> str | None:
    upper = name.upper()
    matches = re.findall(r'(?:^|[-._])(IQ[1-4][A-Z0-9_]*|Q[2-8](?:_[A-Z0-9]+)+|BF16|F16)(?=[-._]|$)', upper)
    return matches[-1] if matches else None


def _memory_fit_budget(available_bytes: float, total_bytes: float) -> float:
    available = max(0.0, float(available_bytes or 0))
    total = max(0.0, float(total_bytes or 0))
    if total <= 0:
        return available
    # Model discovery is a hardware-fit recommendation, not a momentary free(1)
    # admission check. Keep a substantial OS/runtime reserve while preventing a
    # transient cache/workload spike (or a missing activity probe) from collapsing a
    # healthy node's discoverable capacity to zero. Actual model load remains the
    # authoritative admission check.
    reserve = max(768 * 1024 * 1024, total * 0.20)
    hardware_usable = max(0.0, total - reserve)
    conservative_floor = min(hardware_usable, total * 0.65)
    if available <= 0:
        return hardware_usable
    return min(total, max(available, conservative_floor))


def _worker_fit_capacity(worker: dict[str, Any]) -> tuple[float, float, float, int]:
    activity = worker.get('activity') or {}
    memory = activity.get('memory') or {}
    desc = worker.get('resource_descriptor') or {}
    desc_mem = desc.get('memory') or {}
    available = float(memory.get('available_bytes') or 0)
    if available <= 0:
        available = float(desc_mem.get('available_mb') or worker.get('resources', {}).get('memory_available_mb') or 0) * 1024 * 1024
    total = float(memory.get('total_bytes') or 0)
    if total <= 0:
        total = float(desc_mem.get('total_mb') or worker.get('resources', {}).get('memory_total_mb') or 0) * 1024 * 1024
    ram_budget = _memory_fit_budget(available, total)
    accelerators = activity.get('accelerators') or desc.get('accelerators') or []
    vram_mb = 0.0
    for acc in accelerators:
        if not isinstance(acc, dict):
            continue
        vram_mb += float(acc.get('memory_free_mb') or acc.get('memory_available_mb') or acc.get('memory_total_mb') or 0)
    cpu = float((activity.get('cpu') or {}).get('logical_cores') or worker.get('resources', {}).get('cpu_logical') or 0)
    # Keep the RAM-only budget separately so the CPU-friendly browser filter proves
    # that a model fits without borrowing VRAM from a GPU-equipped worker. The normal
    # and GPU-accelerated paths may still use conservative partial-offload capacity.
    ram_effective = ram_budget * 0.78
    effective = ram_effective + vram_mb * 1024 * 1024 * 0.90
    return max(0.0, effective), max(0.0, ram_effective), max(0.0, vram_mb / 1024.0), int(cpu)


def _worker_secure_shard_ready(worker: dict[str, Any]) -> bool:
    if str(os.getenv('AIM_SECURE_MULTIWORKER', '1')).strip().lower() in {'0', 'false', 'no', 'off'}:
        return False
    native = worker.get('native') or {}
    desc = worker.get('resource_descriptor') or (native.get('resource_descriptor') or {})
    links = worker.get('fabric_links') or desc.get('fabric_links') or native.get('fabric_links') or []
    links = [x for x in links if isinstance(x, dict)]
    best = max(links, key=lambda x: (int(x.get('priority') or 0), int(x.get('speed_mbps') or 0)), default={})
    kind = str(best.get('kind') or '').strip().lower()
    speed = int(best.get('speed_mbps') or 0)
    operations = native.get('operations') or {}
    secure = operations.get('secure_rpc_tunnel') or desc.get('secure_rpc_tunnel') or {}
    tunnel_ready = bool(secure.get('enabled') or secure.get('mtls_required') or secure.get('port'))
    min_mbps = int(os.getenv('AIM_SECURE_SHARD_MIN_MBPS', '10000') or 10000)
    high_value = kind == 'stack' or kind in {'fabric', 'highspeed-ethernet'} or speed >= min_mbps
    return bool(tunnel_ready and high_value)


async def _model_fit_snapshot(app) -> dict[str, Any]:
    cluster = app.state.cluster_v06.snapshot() if getattr(app.state, 'cluster_v06', None) else {}
    mode = str(cluster.get('mode') or os.getenv('AIM_OS_MODE', 'solo')).strip().lower() or 'solo'
    workers = [w for w in await _worker_compute_inventory(app) if w.get('healthy')]
    per = []
    for worker in workers:
        effective, ram_effective, vram_gb, cpu = _worker_fit_capacity(worker)
        per.append({
            'node_id': worker.get('node_id'), 'name': worker.get('name'),
            'effective_bytes': effective, 'ram_effective_bytes': ram_effective,
            'vram_gb': vram_gb, 'cpu_logical': cpu,
            'score': worker.get('score'), 'secure_shard_ready': _worker_secure_shard_ready(worker), 'role': 'worker',
        })
    # Solo is one physical control+compute unit, so model recommendations must use the
    # coordinator's actual available memory/GPU instead of requiring a synthetic worker.
    if mode == 'solo':
        local = _local_capacity_descriptor()
        vram_mb = sum(float(x.get('memory_total_mb') or 0) for x in (local.get('accelerators') or []) if isinstance(x, dict))
        ram = _memory_fit_budget(float(local.get('memory_available_bytes') or 0), float(local.get('memory_total_bytes') or 0))
        cpu = int(local.get('cpu_logical') or 0)
        ram_effective = ram * 0.78
        effective = ram_effective + vram_mb * 1024 * 1024 * 0.90
        per = [{
            'node_id': 'coordinator', 'name': socket.gethostname(), 'effective_bytes': effective,
            'ram_effective_bytes': ram_effective, 'vram_gb': vram_mb / 1024.0, 'cpu_logical': cpu,
            'score': float(cpu) + (vram_mb / 1024.0) * 8.0, 'secure_shard_ready': False, 'role': 'solo-unit',
        }]
    max_single = max((x['effective_bytes'] for x in per), default=0.0)
    total_vram = sum(x['vram_gb'] for x in per)
    total_cpu = sum(x['cpu_logical'] for x in per)
    shard_workers = [x for x in per if x.get('secure_shard_ready')]
    shard_combined = sum(x['effective_bytes'] for x in shard_workers) if mode == 'cluster' and len(shard_workers) >= 2 else 0.0
    storage = _coordinator_storage_snapshot()
    return {
        'mode': mode, 'workers': per, 'worker_count': len(per), 'max_single_bytes': max_single,
        'combined_bytes': sum(x['effective_bytes'] for x in per),
        'secure_shard_combined_bytes': shard_combined,
        'total_vram_gb': total_vram, 'total_cpu': total_cpu,
        'secure_shard_worker_count': len(shard_workers),
        'secure_sharding_available': mode == 'cluster' and len(shard_workers) >= 2 and shard_combined > 0,
        'coordinator_storage': storage,
        'coordinator_storage_free_bytes': int(storage.get('free_bytes') or 0),
    }


def _normalize_compute_filter(value: str) -> str:
    compute = str(value or 'any').strip().lower()
    return compute if compute in {'any', 'cpu', 'gpu'} else 'any'


def _worker_capacity_for_compute(worker: dict[str, Any], compute: str) -> float:
    compute = _normalize_compute_filter(compute)
    if compute == 'cpu':
        return max(0.0, float(worker.get('ram_effective_bytes') or 0))
    if compute == 'gpu' and float(worker.get('vram_gb') or 0) <= 0:
        return 0.0
    return max(0.0, float(worker.get('effective_bytes') or 0))


def _fit_shard_for_compute(fit: dict[str, Any], compute: str) -> tuple[float, list[dict[str, Any]]]:
    compute = _normalize_compute_filter(compute)
    workers = [w for w in fit.get('workers', []) if w.get('secure_shard_ready')]
    if compute == 'gpu':
        workers = [w for w in workers if float(w.get('vram_gb') or 0) > 0]
    workers = [w for w in workers if _worker_capacity_for_compute(w, compute) > 0]
    if fit.get('mode') != 'cluster' or len(workers) < 2:
        return 0.0, []
    return sum(_worker_capacity_for_compute(w, compute) for w in workers), workers


def _fit_max_single_for_compute(fit: dict[str, Any], compute: str) -> float:
    return max((_worker_capacity_for_compute(w, compute) for w in fit.get('workers', [])), default=0.0)


def _worker_rank_for_compute(worker: dict[str, Any], compute: str) -> tuple[float, float, float]:
    compute = _normalize_compute_filter(compute)
    cpu = float(worker.get('cpu_logical') or 0)
    vram = float(worker.get('vram_gb') or 0)
    score = float(worker.get('score') or 0)
    if compute == 'cpu':
        return (cpu, float(worker.get('ram_effective_bytes') or 0), score)
    if compute == 'gpu':
        return (vram, score, cpu)
    return (score, vram, cpu)


def _model_storage_fit(fit: dict[str, Any], artifact_bytes: int) -> dict[str, Any]:
    """Return coordinator download-storage feasibility with conservative headroom."""
    size = max(0, int(artifact_bytes or 0))
    storage = fit.get('coordinator_storage') or {}
    free = max(0, int(storage.get('free_bytes') or 0))
    # Downloads need transient/metadata room in addition to the final artifact. Keep
    # 10% of the filesystem free so model acquisition cannot consume the control
    # plane's last operational space.
    required = int(size * 1.10 + 512 * 1024 * 1024) if size else 0
    usable = int(free * 0.90)
    return {
        'fits': bool(size > 0 and free > 0 and required <= usable),
        'artifact_bytes': size, 'required_bytes': required, 'free_bytes': free,
        'usable_bytes': usable, 'path': storage.get('path') or '/var/lib/aim-os',
    }


async def _hf_model_detail(client: httpx.AsyncClient, repo: str, headers: dict[str, str]) -> dict[str, Any] | None:
    try:
        r = await client.get(f'https://huggingface.co/api/models/{repo}', params={'blobs': 'true'}, headers=headers)
        if r.status_code >= 400:
            return None
        data = r.json()
        return data if isinstance(data, dict) else None
    except Exception:
        return None


async def _discover_gguf_models(app, search: str = '', category: str = 'all', limit: int = 12, compute: str = 'any', gguf_only: bool = True) -> dict[str, Any]:
    search = str(search or '').strip()[:120]
    category = _normalize_model_category(category)
    gguf_only = bool(gguf_only)
    compute = _normalize_compute_filter(compute)
    limit = max(1, min(int(limit or 12), 24))
    fit = await _model_fit_snapshot(app)
    filtered_max_single = _fit_max_single_for_compute(fit, compute)
    filtered_shard, _ = _fit_shard_for_compute(fit, compute)
    cache_key = f'{search}|{category}|{compute}|{limit}|gguf{int(gguf_only)}|{int(filtered_max_single // (512*1024*1024))}|{int(filtered_shard // (512*1024*1024))}|{fit["worker_count"]}|disk{int(fit.get("coordinator_storage_free_bytes",0)//(512*1024*1024))}'
    now = time.time()
    async with _V32_HF_LOCK:
        cached = _V32_HF_CACHE.get(cache_key)
        if cached and now - cached[0] < V32_HF_CACHE_TTL:
            payload = dict(cached[1])
            payload.update({'fit': fit, 'cached': True})
            return payload
    headers = {'Accept': 'application/json', 'User-Agent': 'AIM-OS/0.8.1'}
    token = str(os.getenv('HF_TOKEN') or os.getenv('HUGGING_FACE_HUB_TOKEN') or '').strip()
    if token:
        headers['Authorization'] = f'Bearer {token}'

    category_hints = _MODEL_CATEGORY_DISCOVERY_HINTS
    queries: list[str] = [search] if search else ['']
    if not search and category in category_hints:
        queries.extend(category_hints[category])
    # With strict tag filtering disabled, retain a bounded GGUF-oriented search arm.
    # This prevents the unfiltered global popularity window from crowding out actual
    # GGUF repositories while still admitting untagged repositories after artifact
    # inspection proves that they contain deployable .gguf files.
    if not search and not gguf_only:
        queries.append('GGUF')
    # A popularity-only HF window systematically hides compact GGUFs on small lab
    # workers. Add bounded size-oriented discovery rounds when the largest healthy
    # executor is modest, then round-robin the result sets so popular giant models
    # cannot starve compact candidates before artifact-size inspection.
    max_single_gb = float(filtered_max_single or 0) / (1024 ** 3)
    if not search and max_single_gb and max_single_gb < 12:
        queries.extend(['1B', '0.5B'] if max_single_gb < 6 else ['3B', '1.5B'])
    queries = list(dict.fromkeys(queries))[:8]
    per_query_limit = max(24, min(80, limit * 4))
    diagnostics: dict[str, Any] = {
        'queries': [q or 'popular' for q in queries], 'candidate_count': 0,
        'category_match_count': 0, 'detail_count': 0, 'gguf_artifact_groups': 0,
        'storage_rejected': 0, 'compute_rejected': 0, 'throughput_rejected': 0,
        'usable_models': 0, 'compute_filter': compute,
    }

    async with httpx.AsyncClient(timeout=18, follow_redirects=True, trust_env=False) as client:
        async def fetch_candidates(query: str) -> list[dict[str, Any]]:
            params = {'sort': 'downloads', 'direction': '-1', 'limit': str(per_query_limit), 'full': 'true'}
            if gguf_only:
                params['filter'] = 'gguf'
            if query:
                params['search'] = query
            try:
                response = await client.get('https://huggingface.co/api/models', params=params, headers=headers)
                response.raise_for_status()
                data = response.json()
                return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []
            except Exception as exc:
                if len(queries) == 1:
                    raise HTTPException(502, f'Hugging Face GGUF discovery failed: {exc}')
                return []

        result_sets = await asyncio.gather(*(fetch_candidates(q) for q in queries))
        candidates: list[dict[str, Any]] = []
        seen_repos: set[str] = set()
        max_rows = max((len(x) for x in result_sets), default=0)
        for idx in range(max_rows):
            for rows in result_sets:
                if idx >= len(rows):
                    continue
                model = rows[idx]
                repo = str(model.get('id') or '')
                if not repo or repo in seen_repos:
                    continue
                seen_repos.add(repo)
                candidates.append(model)
        diagnostics['candidate_count'] = len(candidates)

        filtered = []
        detail_cap = min(48, max(24, limit * 3))
        for model in candidates:
            if gguf_only and 'gguf' not in {str(x).lower() for x in (model.get('tags') or [])}:
                continue
            cats = _tag_categories(model)
            if category not in {'', 'all'} and category not in cats:
                continue
            filtered.append(model)
            if len(filtered) >= detail_cap:
                break
        diagnostics['category_match_count'] = len(filtered)
        details = await asyncio.gather(*[_hf_model_detail(client, str(x.get('id') or ''), headers) for x in filtered])

    quant_quality = ['Q8_0', 'Q6_K', 'Q5_K_M', 'Q5_K_S', 'Q4_K_M', 'IQ4_XS', 'Q4_K_S', 'Q3_K_L', 'Q3_K_M', 'Q3_K_S', 'IQ3_M', 'IQ3_S', 'Q2_K', 'IQ2_M', 'IQ2_S', 'IQ2_XS', 'IQ2_XXS']
    quality_rank = {name: len(quant_quality) - idx for idx, name in enumerate(quant_quality)}
    items: list[dict[str, Any]] = []
    min_tps = float(os.getenv('AIM_MODEL_RECOMMEND_MIN_TPS', '2.0') or 2.0)
    for base, detail in zip(filtered, details):
        if not detail:
            continue
        diagnostics['detail_count'] += 1
        repo = str(detail.get('id') or base.get('id') or '')
        siblings = detail.get('siblings') or []
        groups: dict[str, int] = {}
        for file in siblings:
            if not isinstance(file, dict):
                continue
            name = str(file.get('rfilename') or '')
            lower = name.lower()
            if not lower.endswith('.gguf') or any(x in lower for x in ('mmproj', 'projector', 'tokenizer', 'vocab')):
                continue
            size = int(file.get('size') or (file.get('lfs') or {}).get('size') or 0)
            if size <= 0:
                continue
            quant = _quant_from_filename(name)
            if not quant:
                continue
            groups[quant] = groups.get(quant, 0) + size
        if not groups:
            continue
        diagnostics['gguf_artifact_groups'] += len(groups)
        fit_options = []
        for quant, size in groups.items():
            storage_fit = _model_storage_fit(fit, size)
            if not storage_fit['fits']:
                diagnostics['storage_rejected'] += 1
                continue
            required = size * 1.18 + 768 * 1024 * 1024
            single_candidates = [w for w in fit['workers'] if required <= _worker_capacity_for_compute(w, compute) * 0.92]
            if single_candidates:
                worker = max(single_candidates, key=lambda w: _worker_rank_for_compute(w, compute))
                mode = 'single-worker' if fit.get('mode') == 'cluster' else 'solo-local'
                capacity = _worker_capacity_for_compute(worker, compute)
                perf_cpu = int(worker.get('cpu_logical') or 0)
                perf_vram = 0.0 if compute == 'cpu' else float(worker.get('vram_gb') or 0)
                participants = [worker.get('name') or worker.get('node_id')]
            else:
                shard_capacity, shard_workers = _fit_shard_for_compute(fit, compute)
                if shard_capacity > 0 and required <= shard_capacity * 0.88:
                    mode = 'secure-cluster-sharded'
                    capacity = shard_capacity
                    perf_cpu = sum(int(w.get('cpu_logical') or 0) for w in shard_workers)
                    perf_vram = 0.0 if compute == 'cpu' else sum(float(w.get('vram_gb') or 0) for w in shard_workers)
                    participants = [w.get('name') or w.get('node_id') for w in shard_workers]
                else:
                    diagnostics['compute_rejected'] += 1
                    continue
            headroom = max(0.0, (capacity - required) / max(capacity, 1.0))
            fit_options.append({
                'quant': quant, 'size': size, 'required': required, 'mode': mode,
                'headroom': headroom, 'quality': quality_rank.get(quant, 1),
                'perf_cpu': perf_cpu, 'perf_vram': perf_vram, 'participants': participants,
                'compute_profile': 'gpu-accelerated' if perf_vram > 0 else 'cpu-friendly',
            })
        if not fit_options:
            continue
        comfortable = [x for x in fit_options if x['headroom'] >= 0.12]
        chosen = max(comfortable or fit_options, key=lambda x: (x['quality'], x['headroom']))
        gguf = detail.get('gguf') or {}
        params_total = float(gguf.get('total') or 0)
        params_b = params_total / 1e9 if params_total else max(0.5, chosen['size'] / (1024**3) / 0.65)
        compute_factor = float(chosen.get('perf_cpu') or 0) * 0.12 + float(chosen.get('perf_vram') or 0) * 1.7
        if chosen['mode'] == 'secure-cluster-sharded':
            compute_factor += max(0, len(chosen.get('participants') or []) - 1) * 2.5
        est_tps = max(0.5, compute_factor * 7.0 / max(params_b, 0.5))
        if chosen['mode'] == 'secure-cluster-sharded':
            est_tps *= 0.82
        if est_tps < min_tps:
            diagnostics['throughput_rejected'] += 1
            continue
        headroom = chosen['headroom']
        compat = 'optimal' if headroom >= 0.28 and est_tps >= max(8.0, min_tps * 2) else ('recommended' if headroom >= 0.15 else 'fits')
        cats = _tag_categories(detail)
        items.append({
            'repo': repo, 'name': repo.split('/')[-1], 'author': detail.get('author') or repo.split('/')[0],
            'categories': cats, 'pipeline_tag': detail.get('pipeline_tag'), 'downloads': int(detail.get('downloads') or 0),
            'likes': int(detail.get('likes') or 0), 'context_length': int(gguf.get('context_length') or 0),
            'parameters': int(params_total or 0), 'recommended_quant': chosen['quant'],
            'recommended_file_bytes': chosen['size'], 'estimated_required_bytes': int(chosen['required']),
            'coordinator_storage': _model_storage_fit(fit, chosen['size']), 'fit_mode': chosen['mode'],
            'participants': chosen.get('participants') or [], 'headroom_percent': round(headroom * 100, 1),
            'compatibility': compat, 'estimated_tps': round(est_tps, 1),
            'compute_filter': compute, 'compute_profile': chosen.get('compute_profile') or ('gpu-accelerated' if chosen.get('perf_vram') else 'cpu-friendly'),
            'performance_basis': 'AIM hardware-fit heuristic; benchmark after installation for authoritative performance',
            'available_quants': sorted(fit_options, key=lambda x: (-x['quality'], -x['headroom']))[:8],
            'source': f'https://huggingface.co/{repo}',
        })
    items.sort(key=lambda x: ({'optimal': 3, 'recommended': 2, 'fits': 1}.get(x['compatibility'], 0), x['estimated_tps'], x['downloads']), reverse=True)
    items = items[:limit]
    diagnostics['usable_models'] = len(items)
    payload = {
        'items': items, 'source': ('huggingface-hub-gguf-tagged' if gguf_only else 'huggingface-hub-gguf-scan'), 'gguf_only': gguf_only,
        'minimum_estimated_tps': min_tps, 'diagnostics': {**diagnostics, 'strict_gguf_tag_filter': gguf_only}, 'compute_filter': compute,
    }
    async with _V32_HF_LOCK:
        _V32_HF_CACHE[cache_key] = (now, payload)
        if len(_V32_HF_CACHE) > 32:
            for key, _ in sorted(_V32_HF_CACHE.items(), key=lambda kv: kv[1][0])[:-24]:
                _V32_HF_CACHE.pop(key, None)
    return {**payload, 'fit': fit, 'cached': False}


def _plain_html(value: str) -> str:
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', value or ''))).strip()


def _ollama_categories(name: str, text: str) -> list[str]:
    return _tag_categories({'id': name, 'tags': [_plain_html(text)]})


def _ollama_size_bytes(text: str) -> int:
    m = re.search(r'(?i)(\d+(?:\.\d+)?)\s*(TB|GB|MB)\b', _plain_html(text))
    if not m:
        return 0
    factor = {'MB': 1024**2, 'GB': 1024**3, 'TB': 1024**4}[m.group(2).upper()]
    return int(float(m.group(1)) * factor)


def _ollama_context_tokens(text: str) -> int:
    plain = _plain_html(text)
    m = re.search(r'(?i)(\d+(?:\.\d+)?)\s*([KMG]?)\s*(?:context|ctx)', plain)
    if not m:
        return 0
    factor = {'': 1, 'K': 1000, 'M': 1000000, 'G': 1000000000}[m.group(2).upper()]
    return int(float(m.group(1)) * factor)


def _model_fit_option(fit: dict[str, Any], size: int, quant: str, params_b: float = 0.0, compute: str = 'any') -> dict[str, Any] | None:
    compute = _normalize_compute_filter(compute)
    required = size * 1.18 + 768 * 1024 * 1024
    single_candidates = [w for w in fit.get('workers', []) if required <= _worker_capacity_for_compute(w, compute) * 0.92]
    if single_candidates:
        worker = max(single_candidates, key=lambda w: _worker_rank_for_compute(w, compute))
        mode = 'single-worker' if fit.get('mode') == 'cluster' else 'solo-local'
        capacity = _worker_capacity_for_compute(worker, compute)
        perf_cpu = int(worker.get('cpu_logical') or 0)
        perf_vram = 0.0 if compute == 'cpu' else float(worker.get('vram_gb') or 0)
        participants = [worker.get('name') or worker.get('node_id')]
    else:
        shard_capacity, shard_workers = _fit_shard_for_compute(fit, compute)
        if shard_capacity <= 0 or required > shard_capacity * 0.88:
            return None
        mode, capacity = 'secure-cluster-sharded', shard_capacity
        perf_cpu = sum(int(w.get('cpu_logical') or 0) for w in shard_workers)
        perf_vram = 0.0 if compute == 'cpu' else sum(float(w.get('vram_gb') or 0) for w in shard_workers)
        participants = [w.get('name') or w.get('node_id') for w in shard_workers]
    headroom = max(0.0, (capacity - required) / max(capacity, 1.0))
    params_b = params_b or max(0.5, size / (1024**3) / 0.65)
    compute_factor = perf_cpu * 0.12 + perf_vram * 1.7
    if mode == 'secure-cluster-sharded':
        compute_factor += max(0, len(participants) - 1) * 2.5
    tps = max(0.5, compute_factor * 7.0 / max(params_b, 0.5))
    if mode == 'secure-cluster-sharded':
        tps *= 0.82
    compat = 'optimal' if headroom >= 0.28 and tps >= 8.0 else ('recommended' if headroom >= 0.15 else 'fits')
    return {
        'quant': quant or 'registry-default', 'size': size, 'required': int(required), 'mode': mode,
        'headroom': headroom, 'participants': participants, 'estimated_tps': tps, 'compatibility': compat,
        'compute_filter': compute, 'compute_profile': 'gpu-accelerated' if perf_vram > 0 else 'cpu-friendly',
    }


async def _discover_ollama_models(app, search: str = '', category: str = 'all', limit: int = 12, compute: str = 'any') -> dict[str, Any]:
    search = str(search or '').strip()[:120]
    category = _normalize_model_category(category)
    compute = _normalize_compute_filter(compute)
    limit = max(1, min(int(limit or 12), 24))
    status = next((x for x in runtime_status() if x.get('id') == 'ollama'), {})
    fit = await _model_fit_snapshot(app)
    filtered_max_single = _fit_max_single_for_compute(fit, compute)
    filtered_shard, _ = _fit_shard_for_compute(fit, compute)
    cache_key = f'{search}|{category}|{compute}|{limit}|installed{int(bool(status.get("installed")))}|healthy{int(bool(status.get("healthy")))}|{int(filtered_max_single//(512*1024*1024))}|{int(filtered_shard//(512*1024*1024))}|disk{int(fit.get("coordinator_storage_free_bytes",0)//(512*1024*1024))}'
    now = time.time()
    async with _V33_OLLAMA_LOCK:
        cached = _V33_OLLAMA_CACHE.get(cache_key)
        if cached and now - cached[0] < V33_OLLAMA_CACHE_TTL:
            return {'items': cached[1], 'fit': fit, 'cached': True, 'source': 'ollama-library', 'runtime': 'ollama', 'compute_filter': compute, 'runtime_installed': bool(status.get('installed')), 'runtime_healthy': bool(status.get('healthy')), 'runtime_auto_install': False, 'gguf_backed': True}
    # Local models supplement the public browser only when the loopback API is live.
    # Browsing the public Ollama Library remains available before runtime installation.
    local = ollama_models_sync() if status.get('healthy') else []
    discovered: dict[str, dict[str, Any]] = {}
    for item in local:
        name = str(item.get('name') or '')
        size = int(item.get('size') or 0)
        cats = _ollama_categories(name, ' '.join([str(item.get('family') or ''), ' '.join(str(x) for x in item.get('families') or [])]))
        if category not in {'', 'all'} and category not in cats:
            continue
        if search and search.lower() not in name.lower():
            continue
        opt = _model_fit_option(fit, size, str(item.get('quantization') or 'registry-default'), compute=compute) if size > 0 else None
        if opt:
            discovered[name] = {
                'runtime':'ollama','repo':name,'model':name,'name':name,'author':'Ollama Library','categories':cats,
                'recommended_quant':opt['quant'],'recommended_file_bytes':size,'estimated_required_bytes':opt['required'],
                'fit_mode':opt['mode'],'participants':opt['participants'],'headroom_percent':round(opt['headroom']*100,1),
                'compatibility':opt['compatibility'],'estimated_tps':round(opt['estimated_tps'],1),
                'available_quants':[{'quant':opt['quant'],'size':size,'required':opt['required'],'mode':opt['mode'],'headroom':opt['headroom']}],
                'coordinator_storage': {'fits': True, 'already_installed': True, 'artifact_bytes': size, 'free_bytes': int(fit.get('coordinator_storage_free_bytes') or 0), 'path': (fit.get('coordinator_storage') or {}).get('path') or '/var/lib/aim-os'},
                'source':f'https://ollama.com/library/{name}','installed':True,'context_length':0,
                'execution_engine':'ollama-native' if fit.get('mode') == 'solo' else 'aim-secure-gguf-bridge',
                'compute_filter':compute,'compute_profile':opt.get('compute_profile'),
            }
    headers={'User-Agent':'AIM-OS/0.8.1','Accept':'text/html'}
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True, trust_env=False, headers=headers) as client:
            catalog_queries: list[str] = [search] if search else ['']
            if not search and category in _MODEL_CATEGORY_DISCOVERY_HINTS:
                catalog_queries.extend(_MODEL_CATEGORY_DISCOVERY_HINTS[category][:5])
            catalog_queries = list(dict.fromkeys(catalog_queries))[:6]
            links=[]
            max_links=min(48,max(18,limit*4))
            per_query_cap=min(10,max(8,limit//2))
            for catalog_query in catalog_queries:
                url='https://ollama.com/search' if catalog_query else 'https://ollama.com/library'
                r=await client.get(url, params={'q':catalog_query} if catalog_query else None); r.raise_for_status()
                added=0
                for hit in re.findall(r'href=["\'](/library/([^"\'#?]+))["\']', r.text, re.I):
                    name=html.unescape(hit[1]).strip('/')
                    base=name.split(':',1)[0]
                    if base and base not in links:
                        links.append(base); added+=1
                    if added>=per_query_cap or len(links)>=max_links: break
                if len(links)>=max_links: break
            detail_pages=await asyncio.gather(*(client.get(f'https://ollama.com/library/{name}') for name in links), return_exceptions=True)
            for base,response in zip(links,detail_pages):
                if isinstance(response,BaseException) or response.status_code>=400: continue
                page=response.text
                cats=_ollama_categories(base,page)
                if category not in {'','all'} and category not in cats: continue
                variants=[]
                for href,inner in re.findall(r'<a[^>]+href=["\']/library/([^"\'#?]+)["\'][^>]*>(.*?)</a>',page,re.I|re.S):
                    name=html.unescape(href).strip('/')
                    if ':' not in name or name.split(':',1)[0]!=base: continue
                    low_name=name.lower()
                    if any(marker in low_name for marker in (':cloud', '-cloud', ':mlx', '-mlx')):
                        continue
                    size=_ollama_size_bytes(inner)
                    if size<=0: continue
                    storage_fit=_model_storage_fit(fit,size)
                    if not storage_fit['fits']: continue
                    quant=_quant_from_filename(name) or 'registry-default'
                    opt=_model_fit_option(fit,size,quant, compute=compute)
                    if opt: variants.append((name,inner,opt))
                if not variants: continue
                # Prefer best compatibility/headroom, then the largest fitting artifact as a quality proxy.
                variants.sort(key=lambda x: ({'optimal':3,'recommended':2,'fits':1}[x[2]['compatibility']],x[2]['headroom'],x[2]['size']),reverse=True)
                name,inner,opt=variants[0]
                if name in discovered and discovered[name].get('installed'): continue
                available=[]
                seen_quant=set()
                for variant_name,variant_inner,variant_opt in variants:
                    q=str(variant_opt.get('quant') or 'registry-default')
                    # Preserve one highest-ranked exact Ollama tag per quantization label.
                    if q in seen_quant: continue
                    seen_quant.add(q)
                    available.append({'quant':q,'model':variant_name,'size':variant_opt['size'],'required':variant_opt['required'],'mode':variant_opt['mode'],'headroom':variant_opt['headroom']})
                discovered[name]={
                    'runtime':'ollama','repo':name,'model':name,'name':name.split(':',1)[0],'author':'Ollama Library','categories':cats,
                    'recommended_quant':opt['quant'],'recommended_file_bytes':opt['size'],'estimated_required_bytes':opt['required'],
                    'fit_mode':opt['mode'],'participants':opt['participants'],'headroom_percent':round(opt['headroom']*100,1),
                    'compatibility':opt['compatibility'],'estimated_tps':round(opt['estimated_tps'],1),
                    'available_quants':available[:8],
                    'coordinator_storage':_model_storage_fit(fit,opt['size']),
                    'source':f'https://ollama.com/library/{name}','installed':False,'context_length':_ollama_context_tokens(inner),
                    'execution_engine':'ollama-native' if fit.get('mode') == 'solo' else 'aim-secure-gguf-bridge',
                    'compute_filter':compute,'compute_profile':opt.get('compute_profile'),
                }
    except Exception:
        pass
    items=list(discovered.values())
    min_tps=float(os.getenv('AIM_MODEL_RECOMMEND_MIN_TPS','2.0') or 2.0)
    items=[x for x in items if float(x.get('estimated_tps') or 0)>=min_tps]
    items.sort(key=lambda x: ({'optimal':3,'recommended':2,'fits':1}.get(x.get('compatibility'),0),float(x.get('estimated_tps') or 0),float(x.get('headroom_percent') or 0)),reverse=True)
    items=items[:limit]
    async with _V33_OLLAMA_LOCK:
        _V33_OLLAMA_CACHE[cache_key]=(now,items)
    return {'items':items,'fit':fit,'cached':False,'source':'ollama-library','runtime':'ollama','gguf_backed':True,'minimum_estimated_tps':min_tps,'compute_filter':compute,'runtime_installed':bool(status.get('installed')),'runtime_healthy':bool(status.get('healthy')),'runtime_auto_install':False}


async def _optimization_snapshot(app) -> dict[str, Any]:
    fit = await _model_fit_snapshot(app)
    workers = fit['workers']
    best = max(workers, key=lambda x: float(x.get('score') or 0), default=None)
    return {
        'quantization': {'mode': 'hardware-fit', 'policy': 'highest-quality quant with >=12% memory headroom', 'status': 'optimal' if workers else 'attention'},
        'context': {'mode': 'runtime-authoritative-auto-fit', 'token_ceiling': None, 'status': 'optimal' if workers else 'attention'},
        'scheduling': {'mode': 'token-aware-fair-queue', 'status': 'optimal' if workers else 'attention'},
        'worker_assignment': {'mode': 'capacity-and-load-aware', 'preferred_worker': best, 'available_workers': len(workers), 'status': 'optimal' if workers else 'attention'},
        'thermal_power': {'mode': 'load-aware-placement', 'status': 'optimal' if workers else 'attention'},
        'secure_sharding': {'available': fit['secure_sharding_available'], 'policy': 'secure fabric only; raw RPC network exposure remains disabled'},
        'fit': fit,
    }


async def _desired_models(store: AutopilotStore) -> list[str]:
    desired = list(store.config.get('desired_models') or [])
    runtime = str(store.config.get('model_runtime') or 'llama_cpp')
    if store.config.get('predictive_cache'):
        threshold = int(store.config.get('predictive_threshold', 3))
        prefix = runtime + '|'
        for key, count in store.usage.items():
            if count < threshold: continue
            if '|' in key:
                if not key.startswith(prefix): continue
                model = key[len(prefix):]
            else:
                if runtime != 'ollama': continue
                model = key
            if model and model not in desired: desired.append(model)
    return desired


async def _autopilot_plan(app) -> dict[str, Any]:
    store: AutopilotStore = app.state.autopilot_v05
    runtime = str(store.config.get('model_runtime') or 'llama_cpp')
    models = await all_models()
    installed = {str(x.get('name') or x.get('model')) for x in models if x.get('runtime') == runtime}
    desired = await _desired_models(store)
    workers = await _worker_compute_inventory(app)
    return {
        'architecture': 'commercial-symbiotic-secure-stack-fabric',
        'config': dict(store.config), 'usage': dict(store.usage), 'model_runtime': runtime,
        'central_models': sorted(installed), 'desired_models': desired,
        'missing_models': [m for m in desired if m not in installed],
        'compute_workers': workers,
        'eligible_compute_workers': [w for w in workers if w.get('healthy') and w.get('score', -1e9) > -1e7],
        'persistent_placement': {'coordinator': ['runtimes', 'models', 'apps', 'jobs', 'user-state'], 'workers': []},
    }


async def _autopilot_reconcile(app, reason: str = 'manual') -> dict[str, Any]:
    store: AutopilotStore = app.state.autopilot_v05
    central: CentralServices = app.state.central_services_v05
    actions: list[dict[str, Any]] = []; errors: list[str] = []
    plan = await _autopilot_plan(app)
    if not store.config.get('enabled'):
        result = {'at': time.time(), 'reason': reason, 'enabled': False, 'actions': [], 'errors': [], 'plan': plan}; store.last_run = result; return result

    runtime_id = str(store.config.get('model_runtime') or 'llama_cpp')
    cluster_mode = str(os.getenv('AIM_OS_MODE') or 'solo').strip().lower() == 'cluster'
    # Ollama remains the selected coordinator catalog/pull runtime in Cluster mode.
    # Only execution is bridged to AIM worker llama.cpp; changing the catalog runtime
    # here would make Autopilot try to pull an Ollama model through the HF/llama path.
    runtimes = runtime_status(); runtime = next((r for r in runtimes if r.get('id') == runtime_id), {})
    central_jobs = central.jobs.list()
    restart_allowed = (not cluster_mode) or runtime_id == 'ollama'
    if restart_allowed and store.config.get('auto_restart_runtimes') and runtime.get('installed') and runtime.get('service_managed') and not runtime.get('healthy'):
        pending = any(j.get('kind') == 'runtime.restart' and (j.get('payload') or {}).get('runtime') == runtime_id and j.get('state') in {'queued','running'} for j in central_jobs)
        if not pending:
            try:
                job=central.runtime_action(runtime_id,'restart'); actions.append({'type':'runtime.restart','owner':'coordinator','runtime':runtime_id,'job_id':job.get('id')})
            except Exception as exc: errors.append(f'coordinator {runtime_id} restart: {exc}')

    missing=list(plan.get('missing_models') or [])
    if missing:
        if not runtime.get('installed'):
            errors.append('Install the selected runtime explicitly from Runtimes before automatic model downloads')
        elif runtime.get('healthy') or (cluster_mode and runtime_id == 'llama_cpp'):
            # Cluster Coordinators intentionally keep llama-server stopped; the
            # llama.cpp CLI remains valid central model-management tooling.
            for model in missing:
                pending=any(j.get('kind')=='model.pull' and (j.get('payload') or {}).get('model')==model and (j.get('payload') or {}).get('runtime')==runtime_id and j.get('state') in {'queued','running'} for j in central_jobs)
                if pending: continue
                try:
                    job=central.model_pull(model,runtime_id); actions.append({'type':'model.pull','owner':'coordinator','runtime':runtime_id,'model':model,'job_id':job.get('id')})
                except Exception as exc: errors.append(f'central {runtime_id} model {model}: {exc}')

    if store.config.get('auto_prepare_compute_executors') and str(os.getenv('AIM_ALLOW_UNSAFE_LLAMA_RPC','0')).strip().lower() in {'1','true','yes','on'}:
        for worker in plan.get('eligible_compute_workers', []):
            compute = worker.get('compute') or {}
            rpc = compute.get('llama_rpc') or {}
            if rpc.get('installed'):
                continue
            try:
                node = _node_by_ref(app, str(worker.get('node_id')))
                jobs = await _node_request(app, node, 'GET', '/aim/v05/node/jobs', timeout=5)
                pending = any(j.get('kind') == 'compute.llama_rpc.install' and j.get('state') in {'queued', 'running'} for j in jobs.get('items', []))
                if not pending:
                    job = await _node_request(app, node, 'POST', '/aim/v05/node/compute/llama-rpc/install', {}, timeout=8)
                    actions.append({'type': 'compute.executor.install', 'worker': worker.get('name'), 'backend': 'llama-rpc', 'job_id': job.get('id')})
            except Exception as exc:
                errors.append(f"{worker.get('name')}: compute executor: {exc}")

    result = {'at': time.time(), 'reason': reason, 'enabled': True, 'actions': actions, 'errors': errors, 'plan': plan}
    store.last_run = result
    return result


CONTROL_HTML = r'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AIM OS Control Center</title>
<style>
:root{
  --bg:#050b13;--sidebar:#07101b;--panel:#0d1826;--panel2:#111f30;--panel3:#142338;
  --line:#22344b;--line2:#2b4160;--text:#f4f7fb;--muted:#8fa8c7;--muted2:#6f87a5;
  --blue:#3b82f6;--blue2:#1d4ed8;--cyan:#5ddbf4;--green:#4ade80;--green2:#1f9d55;
  --purple:#a66cff;--orange:#f59e0b;--red:#f87171;--shadow:0 14px 38px rgba(0,0,0,.22);
  --radius:14px;--side:252px
}
*{box-sizing:border-box}html{background:var(--bg)}body{margin:0;min-height:100vh;background:radial-gradient(900px 500px at 72% -15%,rgba(30,92,150,.14),transparent 58%),var(--bg);color:var(--text);font:14px/1.45 Inter,ui-sans-serif,Segoe UI,system-ui,-apple-system,sans-serif;letter-spacing:.005em}button,input,select,textarea{font:inherit}a{color:inherit}.hidden{display:none!important}.shell{display:grid;grid-template-columns:var(--side) minmax(0,1fr);min-height:100vh}.sidebar{height:100vh;height:100dvh;position:sticky;top:0;min-width:0;overflow-y:auto;overflow-x:hidden;scrollbar-gutter:stable;overscroll-behavior-y:contain;border-right:1px solid #19283a;background:linear-gradient(180deg,#07101b,#050c15);display:flex;flex-direction:column;padding:20px 15px 16px}.brand{flex:0 0 auto;display:flex;align-items:center;gap:12px;padding:2px 6px 20px}.brandmark{position:relative;width:43px;height:43px;flex:0 0 43px}.brandmark:before,.brandmark:after{content:"";position:absolute;bottom:4px;border-style:solid}.brandmark:before{left:1px;border-width:0 15px 30px 15px;border-color:transparent transparent #36b9ff transparent;transform:skewX(-8deg)}.brandmark:after{right:0;border-width:0 13px 25px 13px;border-color:transparent transparent #635bff transparent;transform:skewX(8deg)}.brandname{font-size:26px;font-weight:900;letter-spacing:.02em;line-height:1}.version{font-size:12px;font-weight:600;color:#b7c4d5;margin-left:5px}.brandsub{font-size:12px;color:var(--muted);margin-top:6px}.nav{display:flex;flex:0 0 auto;min-width:0;flex-direction:column;gap:5px}.navbtn{flex:0 0 auto;min-height:42px;border:0;background:transparent;color:#c2cddd;display:flex;gap:12px;align-items:center;width:100%;padding:11px 13px;border-radius:8px;cursor:pointer;text-align:left;font-weight:650;transition:.16s}.navbtn:hover{background:#101c2a}.navbtn.active{color:white;background:linear-gradient(90deg,#1d3768,#172c52);box-shadow:inset 0 0 0 1px rgba(91,139,255,.10)}.navico{width:20px;text-align:center;color:#a9bdd6;font-size:17px}.navbtn.active .navico{color:#dbeafe}.sidebottom{flex:0 0 auto;margin-top:auto;padding-top:16px}.sidecluster{border:1px solid #1e3045;background:#0b1623;border-radius:10px;padding:13px}.sidecluster .head{display:flex;justify-content:space-between;font-size:12px;font-weight:750}.sidecluster .stat{display:grid;grid-template-columns:1fr auto;gap:7px;margin-top:14px;color:var(--muted);font-size:11px}.viewrelease{margin-top:14px;width:100%;font-size:11px;padding:8px;border:1px solid #31435a;background:#0d1825;color:#dce8f8;border-radius:7px;cursor:pointer}.account{display:flex;gap:10px;align-items:center;padding:18px 7px 0}.avatar{width:38px;height:38px;border:1px solid #91a4bc;border-radius:50%;display:grid;place-items:center;font-weight:700}.acctname{font-size:13px}.acctrole{font-size:11px;color:var(--muted)}.main{min-width:0;padding:0 24px 34px}.topbar{height:70px;display:flex;align-items:center;gap:14px;border-bottom:1px solid rgba(30,48,70,.22);position:sticky;top:0;z-index:5;background:rgba(5,11,19,.88);backdrop-filter:blur(14px)}.cluster-chip{display:inline-flex;align-items:center;gap:8px;background:#0f3b26;color:#c9fbe0;border:1px solid #195333;border-radius:7px;padding:10px 15px;font-weight:700}.topspacer{flex:1}.iconbtn,.actionbtn,.primarybtn,.secondarybtn,.dangerbtn{border:1px solid var(--line2);background:#101a28;color:#e8f0fa;border-radius:8px;padding:9px 12px;cursor:pointer}.iconbtn{padding:8px 10px;background:transparent;border-color:transparent;font-size:17px}.actionbtn:hover,.secondarybtn:hover,.iconbtn:hover{background:#162235}.primarybtn{background:linear-gradient(180deg,#2458ba,#1742a1);border-color:#2f64cf;font-weight:700}.primarybtn:hover{filter:brightness(1.12)}.dangerbtn{background:#442028;border-color:#71313e;color:#ffdce3}.pagehead{padding:24px 0 13px}.pagehead h1{font-size:22px;margin:0 0 3px;font-weight:850}.pagehead p{margin:0;color:#9fc6f8;font-size:12px}.topmetrics{display:grid;grid-template-columns:repeat(6,minmax(135px,1fr));gap:10px;margin-bottom:14px}.metriccard{border:1px solid var(--line);background:linear-gradient(145deg,#0f1c2b,#0b1623);border-radius:11px;padding:16px;min-height:99px;position:relative;overflow:hidden}.metriclabel{font-size:11px;color:#a6bee0;text-transform:uppercase;letter-spacing:.035em}.metricvalue{font-size:23px;font-weight:850;margin-top:7px}.metricfoot{font-size:11px;color:var(--muted);margin-top:2px}.spark{position:absolute;right:13px;bottom:18px;width:65px;height:28px;opacity:.95}.spark svg{width:100%;height:100%}.layout2{display:grid;grid-template-columns:minmax(0,1.05fr) minmax(0,1fr);gap:12px}.layoutmodel{display:grid;grid-template-columns:minmax(0,1.25fr) minmax(350px,.85fr);gap:12px}.stack{display:flex;flex-direction:column;gap:12px}.panel{border:1px solid var(--line);background:linear-gradient(160deg,#0d1927,#0a1522);border-radius:11px;box-shadow:var(--shadow);min-width:0}.panelhead{padding:14px 15px 10px;display:flex;align-items:center;gap:8px}.paneltitle{font-size:14px;font-weight:800}.info{display:inline-grid;place-items:center;width:15px;height:15px;border:1px solid #637792;border-radius:50%;font-size:9px;color:#95aac3}.panelspacer{flex:1}.statusdot{display:inline-block;width:8px;height:8px;border-radius:50%;background:#73849a}.statusdot.good{background:var(--green);box-shadow:0 0 0 3px rgba(74,222,128,.08)}.statusdot.warn{background:var(--orange)}.statusdot.bad{background:var(--red)}.good{color:var(--green)}.warn{color:var(--orange)}.bad{color:var(--red)}.blue{color:#60a5fa}.purple{color:#bd8cff}.muted{color:var(--muted)}.tiny{font-size:11px;color:var(--muted)}.appgrid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:9px;padding:0 13px 13px}.appcard{border:1px solid #233751;background:#101d2d;border-radius:8px;padding:14px;min-height:167px;display:flex;flex-direction:column;cursor:pointer;transition:.18s;text-decoration:none}.appcard:hover{transform:translateY(-2px);border-color:#3c5a81;background:#132238}.appicon{width:48px;height:48px;display:grid;place-items:center;margin-bottom:10px}.appicon.ow{background:white;color:#111;border-radius:50%;font-size:19px;font-weight:900;letter-spacing:-.12em;padding-right:3px}.appicon.claw{color:#ff5b21;font-size:43px;line-height:1;font-weight:900}.appicon.hermes{color:#54dcca;font-size:39px;line-height:1;transform:rotate(-10deg)}.appname{font-size:15px;font-weight:800}.appstate{font-size:11px;color:var(--green);margin-top:4px}.appurl{font-size:10.5px;color:#4da3ff;margin-top:10px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.appopen{font-size:10px;color:var(--muted);margin-top:auto;padding-top:7px}.emptylaunch{grid-column:1/-1;padding:28px;text-align:center;border:1px dashed #29415d;border-radius:8px;color:var(--muted)}.nettabs,.filterchips{display:flex;gap:6px;flex-wrap:wrap}.chip,.nettab{font:inherit;font-size:10px;padding:5px 9px;border:1px solid #2b3c53;background:#0b1521;color:#becce0;border-radius:6px;cursor:pointer;appearance:none}.chip:hover,.chip:focus-visible,.nettab:hover,.nettab:focus-visible{border-color:#4d89ff;color:#fff;outline:none}.chip.active,.nettab.active{background:#1e4fa8;border-color:#3474d8;color:white}.network-focus{outline:2px solid #4d89ff!important;outline-offset:2px;box-shadow:0 0 0 3px #1b4f9240}.gguftoggle{display:flex;align-items:center;gap:7px;font-size:10px;color:#c9d5e7;border:0;background:transparent;padding:0;cursor:pointer}.gguftoggle:disabled{cursor:not-allowed;opacity:.62}.switch{width:37px;height:20px;border-radius:999px;background:#20a75f;position:relative;display:inline-block;flex:0 0 37px}.switch:after{content:"";position:absolute;width:16px;height:16px;background:#dffbed;border-radius:50%;right:2px;top:2px}.switch.off{background:#34465c}.switch.off:after{right:auto;left:2px}.nettable,.modeltable,.plain-table{width:100%;border-collapse:collapse}.nettable th,.nettable td,.modeltable th,.modeltable td,.plain-table th,.plain-table td{padding:8px 10px;border-top:1px solid #1f3045;text-align:left;font-size:10.5px}.nettable th,.modeltable th,.plain-table th{color:#a9bbd0;font-size:10px;background:#101c2a}.rolepill,.fitpill{display:inline-block;border-radius:6px;padding:3px 7px;font-size:9.5px}.rolepill.coord{color:#d5b7ff;background:#38275b}.rolepill.worker{color:#8fc4ff;background:#17335c}.fitpill.optimal{background:#163b26;color:#73e6a2}.fitpill.recommended{background:#493314;color:#ffc35c}.fitpill.fits{background:#15345a;color:#8fc5ff}.syncfoot{display:flex;justify-content:space-between;padding:9px 13px;font-size:10px;border-top:1px solid #1e3044}.modeltools{padding:0 14px 10px;display:flex;gap:7px;align-items:center;flex-wrap:wrap}.modelsearch{margin-left:auto;display:flex;gap:6px}.modelsearch input{width:190px}.input,select,textarea{background:#08121e;border:1px solid #2b3e56;color:#eaf2fb;border-radius:7px;padding:8px 9px;outline:none}input:focus,select:focus,textarea:focus{border-color:#4776b4}.modeltable td{vertical-align:middle}.modelrow-title{font-size:11.5px;font-weight:800}.modelmeta{font-size:9.5px;color:var(--muted);margin-top:2px}.fitline{display:flex;gap:5px;align-items:center}.progress{height:5px;background:#07101a;border-radius:999px;margin-top:6px;width:110px;overflow:hidden}.progress i{display:block;height:100%;background:linear-gradient(90deg,#42d87a,#59bdea);border-radius:999px}.quantselect{background:#123c24;color:#83ecad;border:1px solid #1f5c37;padding:5px 7px;border-radius:6px}.downloadbtn{border:1px solid #31425a;background:#111d2b;color:#d8e6f7;border-radius:6px;width:30px;height:30px;cursor:pointer}.modelbottom{padding:10px 14px;border-top:1px solid #1e3044;display:flex;align-items:center;gap:10px}.modelbottom .primarybtn{margin-left:auto}.optlist{padding:1px 13px 12px}.optrow{display:grid;grid-template-columns:26px minmax(0,1fr) minmax(110px,.8fr) 56px;gap:8px;align-items:center;padding:7px 0}.optico{width:24px;height:24px;border-radius:6px;display:grid;place-items:center;background:#20364f;color:#85bafd;font-size:12px}.optname{font-size:11px;color:#c7baff}.optdetail{font-size:9.5px;color:var(--muted)}.optvalue{font-size:10px}.optimal{color:#55d989;background:#123822;border-radius:5px;padding:4px 7px;text-align:center;font-size:9px}.topology{padding:3px 14px 14px}.topologyrow{display:grid;grid-template-columns:repeat(4,1fr);gap:18px;position:relative;padding-top:15px}.topologyrow.full{grid-template-columns:repeat(auto-fit,minmax(180px,1fr))}.topologyrow:before{content:"";position:absolute;left:11%;right:11%;top:5px;border-top:1px dashed #7789a1;opacity:.6}.nodecard{border:1px solid #2b4360;background:#0e1b2a;border-radius:7px;padding:10px;position:relative;min-height:86px}.nodecard:before{content:"";position:absolute;top:-11px;left:50%;height:11px;border-left:1px solid #5c718d}.nodehead{display:flex;justify-content:space-between;gap:4px;font-size:10.5px;font-weight:800}.nodeip{font-size:9px;color:var(--muted);margin-bottom:7px}.meterline{display:grid;grid-template-columns:26px 1fr;gap:5px;font-size:8.5px;align-items:center;margin:4px 0}.meter{height:5px;background:#07101b;border-radius:999px;overflow:hidden}.meter span{display:block;height:100%;background:#4d89ff}.meter.ram span{background:#a66cff}.legend{display:flex;gap:16px;font-size:9px;color:var(--muted);margin-top:10px}.contentpage{display:none}.contentpage.active{display:block}.boxgrid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}.detailcard{border:1px solid var(--line);background:#0d1927;border-radius:10px;padding:14px;min-width:0;overflow:hidden}.detailcard h3{margin:0 0 8px;font-size:13px}.kv{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,auto);gap:7px 10px;font-size:10.5px;min-width:0}.kv>*{min-width:0;overflow-wrap:anywhere;word-break:break-word}.kv div:nth-child(odd){color:var(--muted)}.hwstatus{border:1px solid #243a55;background:linear-gradient(135deg,#0a1725,#0e1d2e);border-radius:8px;padding:10px 11px;color:#c8d7e8;font-size:10.5px;line-height:1.5;min-width:0;overflow-wrap:anywhere}.hwdevices{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:9px}.hwdevice{border:1px solid #243850;background:linear-gradient(150deg,#0e1b2b,#0a1522);border-radius:9px;padding:11px 12px;min-width:0;overflow:hidden}.hwdevicehead{display:flex;gap:8px;align-items:flex-start;margin-bottom:9px;min-width:0}.hwdevicekind{flex:0 0 auto;display:inline-flex;align-items:center;border:1px solid #335071;background:#14263b;color:#a9cffc;border-radius:999px;padding:2px 7px;font-size:9px;font-weight:800;text-transform:uppercase;letter-spacing:.04em}.hwdevicekind.gpu,.hwdevicekind.accelerator{background:#34245a;border-color:#5a3f91;color:#d2b8ff}.hwdevicekind.network{background:#153551;border-color:#27608c;color:#91d2ff}.hwdevicekind.storage{background:#2d3019;border-color:#515628;color:#dbe687}.hwdevicetitle{font-size:11.5px;font-weight:800;line-height:1.35;min-width:0;overflow-wrap:anywhere}.hwdevicegrid{display:grid;grid-template-columns:88px minmax(0,1fr);gap:5px 9px;font-size:10px;min-width:0}.hwdevicegrid>div:nth-child(odd){color:var(--muted)}.hwdevicegrid>*{min-width:0;overflow-wrap:anywhere;word-break:break-word}.hwdriver{display:inline-flex;align-items:center;gap:5px}.hwdriver:before{content:"";width:6px;height:6px;border-radius:50%;background:var(--green)}.hwdriver.missing:before{background:var(--orange)}.hwsection{padding:0 13px 13px;min-width:0;overflow:hidden}.hwsectionhead{display:flex;align-items:center;gap:8px;margin:0 0 8px}.hwsectionhead h3{margin:0;font-size:13px}.hwcount{font-size:9px;color:#a9bbd0;border:1px solid #2a405b;background:#101c2a;border-radius:999px;padding:2px 7px}.formgrid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}.field label{display:block;font-size:10px;color:#9fb0c5;margin:0 0 4px}.field input,.field select{width:100%}.network-layout{display:grid;grid-template-columns:minmax(320px,.65fr) minmax(0,1.35fr);gap:12px}.networknodes{padding:0 12px 12px}.node-select{border:1px solid #23364d;background:#0d1927;border-radius:8px;padding:10px;margin:6px 0;cursor:pointer}.node-select.active{border-color:#3478df;background:#112747}.warningbox{border:1px solid #654a1c;background:#2a2111;color:#ffd783;border-radius:8px;padding:10px;font-size:10.5px;margin:10px 0}.successbox{border:1px solid #20583a;background:#0d2b1c;color:#a6f4c6;border-radius:8px;padding:10px;font-size:10.5px;margin:10px 0}.errorbox{border:1px solid #6d2b37;background:#32151c;color:#ffbdc8;border-radius:8px;padding:10px;font-size:10.5px;margin:10px 0;white-space:pre-wrap}.actions{display:flex;gap:8px;flex-wrap:wrap}.joblist{max-height:400px;overflow:auto}.monosmall{font:10px/1.4 ui-monospace,SFMono-Regular,Consolas,monospace;color:#b7cae2}.login{position:fixed;inset:0;background:rgba(2,6,12,.96);z-index:30;display:grid;place-items:center}.loginbox{width:min(430px,92vw);border:1px solid #28415d;background:#0b1623;border-radius:14px;padding:25px;box-shadow:0 30px 80px #000}.loginbox h2{font-size:20px;margin:17px 0 5px}.loginbox p{color:var(--muted);font-size:12px}.loginbox input{width:100%;margin:10px 0}.toast{position:fixed;right:22px;bottom:22px;z-index:40;max-width:420px;border:1px solid #315072;background:#0c1a29;color:#e9f3ff;border-radius:9px;padding:12px 14px;box-shadow:0 14px 50px #0009;font-size:11px}.spinner{display:inline-block;width:12px;height:12px;border:2px solid #3c4f66;border-top-color:#6ab9ff;border-radius:50%;animation:spin .8s linear infinite}@keyframes spin{to{transform:rotate(360deg)}}
.updatehero{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin-bottom:12px}.updatehero .metriccard{min-height:112px}.updatenumber{font-size:31px;font-weight:900;line-height:1;margin-top:10px}.package-scroll{max-height:260px;overflow:auto;border:1px solid #1c3048;border-radius:8px}.pairing-code{font:700 18px/1.2 ui-monospace,SFMono-Regular,Consolas,monospace;letter-spacing:.09em;color:#9fd2ff;background:#08121e;border:1px solid #315275;border-radius:7px;padding:9px 11px}.pending-unit{border-color:#584522;background:linear-gradient(150deg,#211a0d,#0d1927)}
@media(max-width:1250px){.topmetrics{grid-template-columns:repeat(3,1fr)}.layout2,.layoutmodel{grid-template-columns:1fr}.topologyrow{grid-template-columns:repeat(2,1fr)}.network-layout{grid-template-columns:1fr}}
/* HF19: navigation owns its overflow; every entry stays reachable at short heights and browser zoom. */
.navtoggle{display:none;flex:0 0 auto;min-height:42px;border:1px solid var(--line2);border-radius:8px;background:#101d2d;color:var(--text);padding:8px 12px;cursor:pointer;font-weight:700}.sidebar-brand{min-width:0}.navbtn:focus-visible,.navtoggle:focus-visible{outline:2px solid #70b6ff;outline-offset:-3px}.navbtn span:last-child{overflow-wrap:anywhere;min-width:0}.skipnav{position:fixed;top:8px;left:8px;z-index:50;transform:translateY(-150%);padding:10px 14px;border-radius:8px;background:#1d4ed8;color:white}.skipnav:focus{transform:none}.enrollment-card h3{overflow-wrap:anywhere}.enrollment-card .kv{grid-template-columns:minmax(0,1fr);gap:3px}.enrollment-card .kv>div:not(:first-child){margin-top:8px}.enrollment-card .kv>span{font-size:12px;line-height:1.4}.enrollment-card .request-status{margin:10px 0}.enrollment-card .field{margin:12px 0}.enrollment-card input{font-family:ui-monospace,SFMono-Regular,Consolas,monospace}.enrollment-card .request-error:empty{display:none}.enrollment-list{padding:0 14px 14px;grid-template-columns:repeat(auto-fill,minmax(min(100%,300px),1fr))}.enrollment-intro{padding:0 14px 12px}.enrollment-panel .panelhead{flex-wrap:wrap}.enrollment-panel .paneltitle{min-width:0}.enrollment-state{font-weight:700}.login{overflow-y:auto;padding:20px 0}.loginbox{margin:auto}.toast{max-width:min(420px,calc(100vw - 24px));overflow-wrap:anywhere}
@media(max-width:900px){:root{--side:0px}.shell{display:block}.sidebar{height:auto;position:relative;border-right:0;border-bottom:1px solid #19283a;padding:12px;overflow:visible;scrollbar-gutter:auto}.sidebar-brand{padding-bottom:0;gap:9px;flex-wrap:wrap}.sidebar-brand .brandmark{width:34px;height:34px;flex-basis:34px}.sidebar-brand .brandname{font-size:23px}.sidebar-brand .brandsub{font-size:11px}.navtoggle{display:block;margin-left:auto}.nav{display:none;flex-direction:column;overflow-x:hidden;overflow-y:auto;max-height:60vh;max-height:60dvh;margin-top:12px;scrollbar-gutter:stable;overscroll-behavior-y:contain}.nav.mobile-open{display:flex}.navbtn{width:100%;min-width:0}.sidebottom{display:none}.main{padding:0 14px 28px}.topbar{position:relative;min-height:70px;height:auto;flex-wrap:wrap;padding:9px 0;gap:8px}.topmetrics,.updatehero{grid-template-columns:repeat(2,1fr)}.appgrid,.boxgrid,.formgrid{grid-template-columns:1fr 1fr}}
@media(max-width:360px){.sidebar-brand .brandsub{display:none}.sidebar-brand .version{font-size:10px}.sidebar-brand .brandname{font-size:20px}.navtoggle{padding:8px}}

@media(max-width:580px){.topmetrics,.updatehero,.appgrid,.boxgrid,.formgrid,.topologyrow{grid-template-columns:1fr}.modelsearch{margin-left:0}.topbar .actionbtn{display:none}.main{padding:0 10px}.nettable{display:block;overflow:auto}.modeltable{display:block;overflow:auto}}
</style>
</head>
<body>
<a class="skipnav" href="#mainContent">Skip to content</a>
<div class="login" id="login">
  <div class="loginbox">
    <div class="brand" style="padding:0"><span class="brandmark"></span><div><div><span class="brandname">AIM OS</span><span class="version">0.8.1</span></div><div class="brandsub">AIM OS Control Center</div></div></div>
    <h2 id="loginTitle">Administrator sign in</h2><p id="loginHelp">Enter the administrator API key to manage this AIM OS fabric.</p>
    <div id="loginForm">
      <input class="input" id="keyInput" type="password" autocomplete="current-password" placeholder="Administrator API key">
      <button class="primarybtn" style="width:100%" onclick="login()">Connect</button>
    </div>
    <div id="bootstrapChange" class="hidden">
      <div class="warningbox"><b>First-run key replacement required.</b> The temporary key is accepted only for this setup step. Choose a permanent administrator key, then sign in again with the new key.</div>
      <div class="field"><label>New administrator key</label><input class="input" id="newAdminKey" type="password" autocomplete="new-password" placeholder="16+ URL-safe characters"></div>
      <div class="field"><label>Confirm administrator key</label><input class="input" id="confirmAdminKey" type="password" autocomplete="new-password"></div>
      <div class="actions" style="margin-top:10px"><button class="secondarybtn" onclick="generateAdminKey()">Generate Secure Key</button><button class="primarybtn" onclick="completeBootstrap()">Replace Temporary Key</button></div>
    </div>
    <div id="loginNotice" class="successbox hidden"></div>
    <div id="loginErr" class="errorbox hidden"></div>
  </div>
</div>
<div id="toast" class="toast hidden"></div>
<div class="shell">
<aside class="sidebar" aria-label="Control Center navigation">
  <div class="brand sidebar-brand"><span class="brandmark"></span><div><div><span class="brandname">AIM OS</span><span class="version">0.8.1</span></div><div class="brandsub">AIM OS Control Center</div></div>
  <button id="navToggle" class="navtoggle" type="button" aria-controls="nav" aria-expanded="false" onclick="toggleNavigation()">Menu ☰</button></div>
  <nav class="nav" id="nav" aria-label="Primary navigation"></nav>
  <div class="sidebottom">
    <div class="sidecluster"><div class="head"><span>Cluster</span><span class="good" id="sideHealth">● Not checked</span></div><div class="stat"><span>Workers</span><b id="sideWorkers">—</b><span>Models</span><b id="sideModels">—</b><span>Version</span><b>0.8.1</b></div><button class="viewrelease" onclick="showPage('settings')">View System Details ↗</button></div>
    <div class="account"><div class="avatar">A</div><div><div class="acctname">admin</div><div class="acctrole">Administrator</div></div></div>
  </div>
</aside>
<main class="main" id="mainContent" tabindex="-1">
  <header class="topbar"><span class="cluster-chip" id="clusterChip">♡ <span>Not checked</span></span><div class="topspacer"></div><span class="tiny" id="syncText">Not synced</span><button class="iconbtn" title="Refresh" onclick="refreshAll()">↻</button><button class="actionbtn" onclick="showPage('settings')">Actions⌄</button></header>
  <div class="pagehead"><h1 id="pageTitle">Overview</h1><p id="pageSub">Hardware trust · quorum HA · measured scheduling · secure stack fabric</p></div>
  <section class="contentpage active" id="page-overview"></section>
  <section class="contentpage" id="page-cluster"></section>
  <section class="contentpage" id="page-hardware"></section>
  <section class="contentpage" id="page-updates"></section>
  <section class="contentpage" id="page-runtimes"></section>
  <section class="contentpage" id="page-extensions"></section>
  <section class="contentpage" id="page-agents"></section>
  <section class="contentpage" id="page-cache"></section>
  <section class="contentpage" id="page-apps"></section>
  <section class="contentpage" id="page-models"></section>
  <section class="contentpage" id="page-network"></section>
  <section class="contentpage" id="page-automation"></section>
  <section class="contentpage" id="page-security"></section>
  <section class="contentpage" id="page-settings"></section>
</main>
</div>
<script>
const NAV=[
  ['overview','⌂','Overview','Hardware trust · quorum HA · measured scheduling · secure stack fabric'],
  ['cluster','▤','Cluster','Coordinator and worker topology, health and capacity'],
  ['hardware','▦','Hardware','Offline-first hardware discovery, drivers, firmware and accelerator convergence'],
  ['updates','⇧','System Updates','Automatic package checks, pending updates and controlled installation'],
  ['agents','⚙','Agent Workbench','Local model tasks, root execution, memory and evidence'],
  ['extensions','⊞','MCP & Skills','Shared servers, pinned installs and harness configuration'],
  ['cache','▣','Prompt Cache','Coordinator storage for compatible worker KV snapshots'],
  ['runtimes','◈','Runtimes','Coordinator runtime management, health, installation and recovery'],
  ['apps','◇','Apps','Interfaces, agents and one-click private-network launchers'],
  ['models','⬡','Models','Hugging Face GGUF discovery, compatibility and deployment'],
  ['network','◎','Network','Cluster-aware DHCP, static IP, DNS, gateway, VLAN and hostname'],
  ['automation','ϟ','Automation','Hardware-fit optimization and autonomous reconciliation'],
  ['security','♢','Security','mTLS fabric posture, role boundaries and exposure policy'],
  ['settings','⚙','Settings','System status, jobs and administrative controls']
];
let key=sessionStorage.getItem('aimKey')||'';
let bootstrapKey='';
let bootstrapState={pending:false,completed:false};
let current=sessionStorage.getItem('aimPageV32')||'overview';
if(!NAV.some(x=>x[0]===current))current='overview';
let snapshot={workers:[],telemetry:{},cluster:{}};
let tokenStats={items:[]},tokenTimer=null,tokenBusy=false;
let hardwareData={items:[]};
let updateData={items:[]},updateJobs={items:[]};
let launcherData={items:[],available:[]},runtimeData={items:[]},runtimeJobs={items:[]},networkData={items:[]},optData={},modelData={items:[],fit:{}},modelCategory=sessionStorage.getItem('aimModelCategory')||'all',modelSearch='',modelRuntime=sessionStorage.getItem('aimModelRuntime')||'llama_cpp',modelCompute=sessionStorage.getItem('aimModelCompute')||'any',modelGgufOnly=sessionStorage.getItem('aimModelGgufOnly')!=='0',apiKeyState={};
let modelRequestSeq=0,modelLoadedKey='',modelLoadedAt=0,modelLoading=false,modelLoadingKey='';
const MODEL_BROWSER_CACHE_MS=60000;
const NETWORK_SECTIONS=['dhcp','static','dns','gateway','vlan','hostname','sync'];
if(!['all','chat','coding','vision','reasoning','roleplay','agentic','embeddings','pentest','unrestricted'].includes(modelCategory))modelCategory='all';
if(!['llama_cpp','ollama'].includes(modelRuntime))modelRuntime='llama_cpp';
if(!['any','cpu','gpu'].includes(modelCompute))modelCompute='any';
let networkSelected='coordinator',networkTxn=null,networkDirty=false,networkSection=sessionStorage.getItem('aimNetworkSection')||'',refreshTimer=null,refreshBusy=false,powerPending=false,settingsRender=null,schedulingDirty=false,sshAccessData={items:[]};
const nav=document.getElementById('nav');
NAV.forEach(([id,ico,name])=>{let b=document.createElement('button');b.className='navbtn';b.dataset.page=id;b.innerHTML=`<span class="navico">${ico}</span><span>${name}</span>`;b.onclick=()=>showPage(id);nav.appendChild(b)});
function compactNavigation(){return typeof window.matchMedia==='function'?window.matchMedia('(max-width:900px)').matches:window.innerWidth<=900}
function setNavigationOpen(open){const toggle=document.getElementById('navToggle');nav.classList.toggle('mobile-open',!!open);toggle.setAttribute('aria-expanded',open?'true':'false');toggle.textContent=open?'Close ✕':'Menu ☰';if(!open&&compactNavigation()&&nav.contains(document.activeElement))toggle.focus({preventScroll:true})}
function toggleNavigation(){setNavigationOpen(document.getElementById('navToggle').getAttribute('aria-expanded')!=='true')}
function selectNavigation(id){let selected;document.querySelectorAll('.navbtn').forEach(x=>{let active=x.dataset.page===id;x.classList.toggle('active',active);if(active){x.setAttribute('aria-current','page');selected=x}else x.removeAttribute('aria-current')});if(compactNavigation()){setNavigationOpen(false);return}if(selected){const sidebar=document.querySelector('.sidebar'),box=sidebar.getBoundingClientRect(),item=selected.getBoundingClientRect();if(item.bottom>box.bottom)sidebar.scrollTop+=item.bottom-box.bottom+8;else if(item.top<box.top)sidebar.scrollTop-=box.top-item.top+8}}
nav.addEventListener('keydown',event=>{if(event.key==='Escape'&&compactNavigation()){event.preventDefault();setNavigationOpen(false)}});
function esc(v){return String(v??'').replace(/[&<>"']/g,s=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[s]))}
function fmtBytes(v){let n=Number(v||0);if(!n)return '—';let u=['B','KB','MB','GB','TB'],i=0;while(n>=1024&&i<u.length-1){n/=1024;i++}return n.toFixed(i>2?1:0)+' '+u[i]}
function fmtGB(v){let n=Number(v||0);return n?`${n.toFixed(n>=100?0:1)} GB`:'0 GB'}
function pct(v){let n=Number(v);return Number.isFinite(n)?Math.max(0,Math.min(100,n)):0}
function stamp(){return new Date().toLocaleTimeString([],{hour:'2-digit',minute:'2-digit',second:'2-digit'})}
function toast(msg,bad=false){let t=document.getElementById('toast');t.textContent=msg;t.style.borderColor=bad?'#71313e':'#315072';t.classList.remove('hidden');clearTimeout(t._timer);t._timer=setTimeout(()=>t.classList.add('hidden'),6000)}
async function api(path,opt={}){opt.headers={...(opt.headers||{}),'Authorization':'Bearer '+key,'Content-Type':'application/json'};if(!opt.signal)opt.signal=AbortSignal.timeout(/\/chat|fabric\/chat/.test(path)?14400000:30000);let r=await fetch(path,opt);let txt=await r.text();if(!r.ok)throw new Error((()=>{try{return JSON.parse(txt).detail||txt}catch{return txt}})()||r.statusText);return txt?JSON.parse(txt):{}}
async function bootstrapApi(path,opt={},credential=''){opt.headers={...(opt.headers||{}),'Content-Type':'application/json'};if(credential)opt.headers.Authorization='Bearer '+credential;if(!opt.signal)opt.signal=AbortSignal.timeout(/\/chat|fabric\/chat/.test(path)?14400000:30000);let r=await fetch(path,opt);let txt=await r.text();if(!r.ok)throw new Error((()=>{try{return JSON.parse(txt).detail||txt}catch{return txt}})()||r.statusText);return txt?JSON.parse(txt):{}}
function updateLoginMode(message=''){let pending=!!bootstrapState.pending;document.getElementById('loginTitle').textContent=pending?'First-run administrator setup':'Administrator sign in';document.getElementById('loginHelp').textContent=pending?'Enter the temporary admin key shown on the local AIM OS console. You will be required to replace it before Control Center opens.':'Enter the administrator API key to manage this AIM OS fabric.';document.getElementById('loginForm').classList.toggle('hidden',!!bootstrapKey);document.getElementById('bootstrapChange').classList.toggle('hidden',!bootstrapKey);let notice=document.getElementById('loginNotice');if(message){notice.textContent=message;notice.classList.remove('hidden')}else notice.classList.add('hidden')}
async function loadBootstrapState(){try{bootstrapState=await bootstrapApi('/aim/v53/bootstrap/status')}catch(e){bootstrapState={pending:false,completed:false}}updateLoginMode();return bootstrapState}
async function login(){let entered=document.getElementById('keyInput').value.trim(),err=document.getElementById('loginErr');err.classList.add('hidden');document.getElementById('loginNotice').classList.add('hidden');if(bootstrapState.pending){try{let r=await bootstrapApi('/aim/v53/bootstrap/verify',{method:'POST',body:'{}'},entered);if(!r.valid)throw new Error('temporary administrator key is invalid');bootstrapKey=entered;key='';sessionStorage.removeItem('aimKey');document.getElementById('keyInput').value='';updateLoginMode();document.getElementById('newAdminKey').focus();return}catch(e){err.textContent='Authentication failed: '+e.message;err.classList.remove('hidden');return}}key=entered;try{snapshot=await api('/aim/v05/overview');sessionStorage.setItem('aimKey',key);document.getElementById('login').classList.add('hidden');await refreshAll(true);showPage(current);startRefreshTimer()}catch(e){key='';sessionStorage.removeItem('aimKey');err.textContent='Authentication failed: '+e.message;err.classList.remove('hidden')}}
function generateAdminKey(){let a=new Uint8Array(24);crypto.getRandomValues(a);let value='aim-admin-'+Array.from(a,b=>b.toString(16).padStart(2,'0')).join('');document.getElementById('newAdminKey').value=value;document.getElementById('confirmAdminKey').value=value}
async function completeBootstrap(){let a=document.getElementById('newAdminKey').value.trim(),b=document.getElementById('confirmAdminKey').value.trim(),err=document.getElementById('loginErr');err.classList.add('hidden');if(a!==b){err.textContent='Administrator-key confirmation does not match.';err.classList.remove('hidden');return}if(!/^[A-Za-z0-9._~+=:@%/\-]{16,512}$/.test(a)||a.startsWith('aim-bootstrap-')){err.textContent='Administrator key must be 16-512 URL/environment-safe characters and cannot use the temporary bootstrap-key format.';err.classList.remove('hidden');return}try{await bootstrapApi('/aim/v53/bootstrap/complete',{method:'POST',body:JSON.stringify({admin_key:a,confirm_admin_key:b})},bootstrapKey);bootstrapKey='';key='';sessionStorage.removeItem('aimKey');document.getElementById('newAdminKey').value='';document.getElementById('confirmAdminKey').value='';bootstrapState=await bootstrapApi('/aim/v53/bootstrap/status');updateLoginMode('Administrator key changed. The temporary key has been retired. Sign in again using your new administrator key.');document.getElementById('keyInput').focus()}catch(e){err.textContent='Administrator setup failed: '+e.message;err.classList.remove('hidden')}}
function showPage(id){if(!NAV.some(x=>x[0]===id))id='overview';current=id;sessionStorage.setItem('aimPageV32',id);document.querySelectorAll('.contentpage').forEach(x=>x.classList.remove('active'));let page=document.getElementById('page-'+id);if(page)page.classList.add('active');selectNavigation(id);let meta=NAV.find(x=>x[0]===id)||NAV[0];document.getElementById('pageTitle').textContent=meta[2];document.getElementById('pageSub').textContent=meta[3];if(id==='cluster')startTokenPolling();else stopTokenPolling();return renderCurrent()}
function workerMetric(w,path,fallback=0){try{let x=w;for(let p of path)x=x?.[p];let n=Number(x);return Number.isFinite(n)?n:fallback}catch{return fallback}}
function totalMemory(){let ram=0,vram=0;for(let w of snapshot.workers||[]){let a=w.activity||{},m=a.memory||{},d=w.resource_descriptor||{};ram+=Number(m.total_bytes||0);let acc=a.accelerators||d.accelerators||[];for(let x of acc)vram+=Number(x.memory_total_mb||x.memory_free_mb||0)*1024*1024}return {ram,vram}}
function activeRequests(){let f=snapshot.telemetry?.fabric||{};return Number(f.requests_processing??f.active_requests??0)}
function updateChrome(){let healthy=Number(snapshot.healthy_workers||0),count=Number(snapshot.worker_count||0),ok=count>0&&healthy===count;let chip=document.getElementById('clusterChip');chip.innerHTML=`♡ <span>${count===0?'No workers available':ok?'Cluster Healthy':'Cluster Attention'} · ${healthy}/${count} workers</span>`;chip.style.background=ok?'#0f3b26':'#493314';document.getElementById('sideHealth').textContent=count===0?'● No workers':ok?'● Cluster Healthy':'● Attention';document.getElementById('sideHealth').className=ok?'good':'warn';document.getElementById('sideWorkers').textContent=`${healthy}/${count}`;document.getElementById('sideModels').textContent=snapshot.model_count??'—';document.getElementById('syncText').textContent='Synced '+stamp()}
function spark(){return ''} // Trend charts require measured time series.

function metricCards(){let mem=totalMemory(),f=snapshot.telemetry?.fabric||{},st=snapshot.coordinator?.storage||{};let gen=f.generation_tps==null?'—':Number(f.generation_tps).toFixed(1)+' tok/s';return `<div class="topmetrics">
<div class="metriccard"><div class="metriclabel">COORDINATOR</div><div class="metricvalue purple">1</div><div class="metricfoot"><span class="statusdot good"></span> Online</div>${spark('#a66cff')}</div>
<div class="metriccard"><div class="metriclabel">WORKERS</div><div class="metricvalue blue">${snapshot.worker_count||0}</div><div class="metricfoot"><span class="statusdot ${snapshot.healthy_workers===snapshot.worker_count?'good':'warn'}"></span> ${snapshot.healthy_workers||0} online</div>${spark('#438fff')}</div>
<div class="metriccard"><div class="metriclabel">RAM / VRAM</div><div class="metricvalue">${fmtBytes(mem.ram)} / ${fmtBytes(mem.vram)}</div><div class="metricfoot good">cluster hardware inventory</div>${spark('#42d87a')}</div>
<div class="metriccard"><div class="metriclabel">STORAGE</div><div class="metricvalue">${fmtBytes(st.free_bytes||0)} free</div><div class="metricfoot">${fmtBytes(st.used_bytes||0)} used · coordinator data</div>${spark('#44c7d7')}</div>
<div class="metriccard"><div class="metriclabel">MODELS</div><div class="metricvalue">${snapshot.model_count||0}</div><div class="metricfoot">Available centrally</div>${spark('#f59e0b')}</div>
<div class="metriccard"><div class="metriclabel">ACTIVE REQUESTS</div><div class="metricvalue">${activeRequests()}</div><div class="metricfoot">secure fabric</div>${spark('#438fff')}</div></div>`}
function launcherIcon(id){if(id==='librechat')return '◈';if(id==='open-webui')return '<div class="appicon ow">OI</div>';if(id==='openclaw')return '<div class="appicon claw"><svg viewBox="0 0 48 48" width="46" height="46" fill="none"><path d="M24 3 42 13v8l-9-5-9-5-9 5-9 5v-8L24 3Z" fill="#ff5a1f"/><path d="M6 25v10l18 10 18-10V25l-9 5v4l-9 5-9-5v-4L6 25Z" fill="#ff5a1f"/><path d="m24 16 8 5-8 5-8-5 8-5Z" fill="#ff7a3d"/></svg></div>';return '<div class="appicon hermes"><svg viewBox="0 0 48 48" width="46" height="46"><path d="M5 28c9-1 13-9 18-19 2 9 7 13 18 12-7 4-10 9-9 18-5-5-9-7-15-6-5 1-9 0-12-5Z" fill="#55dcca"/><path d="M16 27c8-2 14-7 20-15-3 10-9 17-18 21Z" fill="#99f3e9" opacity=".75"/></svg></div>'}
function launchPanel(){let items=(launcherData.available||[]);let cards=items.map(x=>`<a class="appcard" href="${esc(x.launch_url)}" target="_blank" rel="noopener noreferrer">${launcherIcon(x.id)}<div class="appname">${esc(x.name)}</div><div class="appstate">● Available</div><div class="appurl">${esc(x.launch_url)} ↗</div><div class="appopen">opens in new tab ↗</div></a>`).join('');if(!cards)cards='<div class="emptylaunch"><b>No external interfaces are ready yet.</b><div class="tiny" style="margin-top:5px">Install/configure an interface or agent. Its launcher appears automatically only after its readiness probe succeeds.</div></div>';return `<div class="panel"><div class="panelhead"><span class="paneltitle">Launch Apps</span><span class="info">i</span><span class="panelspacer"></span><span class="tiny good">● Only available apps are shown</span></div><div class="appgrid">${cards}</div></div>`}
function primaryIface(n){let all=n.interfaces||[];return all.find(x=>x.aim_advertise&&!x.protected)||all.find(x=>x.default_route&&!x.protected)||all.find(x=>!x.protected)||all[0]||{}}
function ipv4Mask(cidr){let raw=String(cidr||''),parts=raw.split('/'),p=Number(parts[1]);if(parts.length!==2||!Number.isInteger(p)||p<0||p>32)return '—';let oct=[];for(let i=0;i<4;i++){let bits=Math.max(0,Math.min(8,p-i*8));oct.push(bits===0?0:256-Math.pow(2,8-bits))}return oct.join('.')}
function activeNetworkSection(){if(NETWORK_SECTIONS.includes(networkSection))return networkSection;let n=(networkData.items||[])[0]||{},f=primaryIface(n);return f.configured_mode==='static'?'static':'dhcp'}
function networkTabs(){let labels={dhcp:'DHCP',static:'Static IP',dns:'DNS',gateway:'Gateway',vlan:'VLAN',hostname:'Hostname',sync:'Cluster Sync'},active=activeNetworkSection();return `<div style="padding:0 13px 9px" class="nettabs network-action-tabs">${NETWORK_SECTIONS.map(id=>`<button type="button" class="nettab ${active===id?'active':''}" data-network-section="${id}" aria-pressed="${active===id?'true':'false'}" onclick="openNetworkSection('${id}')">${labels[id]}</button>`).join('')}</div>`}
function networkTable(limit=3){let rows=(networkData.items||[]).slice(0,limit).map((n,i)=>{let f=primaryIface(n),cid=n.role==='worker'?'worker':'coord',cidr=(f.ipv4||[])[0]||'',ip=cidr?cidr.split('/')[0]:'DHCP / unassigned';return `<tr><td><span class="${n.reachable===false?'bad':'good'}">●</span> ${esc(n.name||n.hostname||n.node_ref)}</td><td>${esc(ip)}</td><td>${esc(ipv4Mask(cidr))}</td><td>${esc(f.gateway||'—')}</td><td>${esc((n.dns||[]).slice(0,2).join(', ')||'—')}</td><td><span class="rolepill ${cid}">${esc(n.role||'coordinator')}</span></td><td class="${n.reachable===false?'bad':'good'}">${n.reachable===false?'Offline':'Synced'}</td></tr>`}).join('');return `<div class="panel"><div class="panelhead"><span class="paneltitle">Network Configuration</span><span class="info">i</span><span class="panelspacer"></span><span class="fitpill optimal">⌘ Cluster-aware</span></div>${networkTabs()}<table class="nettable"><thead><tr><th>Node</th><th>IP Address</th><th>Subnet Mask</th><th>Gateway</th><th>DNS</th><th>Role</th><th>Sync Status</th></tr></thead><tbody>${rows||'<tr><td colspan="7" class="muted">Loading node network state…</td></tr>'}</tbody></table><div class="syncfoot"><span class="good">↻ Cluster network state synchronized</span><span><button class="secondarybtn" style="padding:5px 8px" onclick="openNetworkSection(activeNetworkSection())">Configure Network ↗</button></span></div></div>`}
function compatibilityLabel(x){return `<span class="fitpill ${esc(x.compatibility||'fits')}">${esc((x.compatibility||'fits').replace(/^./,c=>c.toUpperCase()))}</span>`}
function modelRows(items,compact=false){if(modelLoading)return `<tr><td colspan="5" class="muted" style="text-align:center;padding:24px"><span class="spinner"></span> Refreshing compatible ${modelRuntime==='ollama'?'Ollama':'GGUF'} models…</td></tr>`;if(!items?.length){let d=modelData.diagnostics||{},fit=modelData.fit||{},hw=modelCompute==='gpu'?'GPU-accelerated':(modelCompute==='cpu'?'CPU-friendly':''),msg=modelData.error?`Model discovery failed: ${modelData.error}`:(Number(fit.worker_count||0)===0?'No healthy execution worker is currently reporting usable compute capacity.':(modelCompute==='gpu'&&Number(fit.total_vram_gb||0)<=0?'GPU-accelerated filtering is active, but no healthy AIM OS execution worker is reporting usable GPU/VRAM capacity.':(d.candidate_count&&d.usable_models===0?`AIM OS inspected ${d.candidate_count} GGUF candidates; none passed the current ${hw?hw+' ':''}storage, memory and throughput gates. Try a different category/search or compute filter.`:`No ${modelRuntime==='ollama'?'Ollama':'GGUF'} models matching this ${hw?hw+' ':''}filter currently meet the hardware fit/performance policy.`)));return `<tr><td colspan="5" class="muted" style="text-align:center;padding:24px">${esc(msg)}</td></tr>`}return items.slice(0,compact?3:18).map((m,idx)=>{let head=pct(m.headroom_percent),bar=Math.max(8,Math.min(100,head*2.4));let q=(m.available_quants||[]).map(q=>`<option ${String(q.quant)===String(m.recommended_quant)?'selected':''}>${esc(q.quant)}</option>`).join('');return `<tr><td><div class="modelrow-title">${esc(m.name)}</div><div class="modelmeta">by ${esc(m.author)} · ${(m.categories||[]).filter(x=>x!=='all').slice(0,3).map(esc).join(' · ')}</div><div class="modelmeta">${modelRuntime==='ollama'?'Ollama Library':'Hugging Face GGUF'} · ${esc(m.execution_engine||'')}</div></td><td><div class="fitline">${compatibilityLabel(m)} <span class="good">Fits current fabric</span></div><div class="modelmeta">${fmtBytes(m.estimated_required_bytes)} · ${esc(m.fit_mode||'single-worker')} · ${esc(m.compute_profile||'auto compute')}</div><div class="progress"><i style="width:${bar}%"></i></div></td><td><b>~${esc(m.estimated_tps)} tok/s</b><div class="modelmeta">estimated · benchmark after install</div></td><td><select class="quantselect" id="quant-${idx}-${compact?'c':'f'}">${q}</select><div class="modelmeta">${esc(m.recommended_quant)} recommended</div></td><td><button class="downloadbtn" title="Auto-optimize & install" onclick="installModel('${esc(m.repo)}','quant-${idx}-${compact?'c':'f'}')">⇩</button></td></tr>`}).join('')}
function filterBar(compact=false){let cats=['all','chat','coding','vision','reasoning','roleplay','agentic','embeddings','pentest','unrestricted'],rt=snapshot.coordinator?.runtimes||[],ollama=rt.find(x=>x.id==='ollama'),ollamaNote=ollama?.installed?(ollama?.healthy?'':' · runtime starts on install'):' · install explicitly in Runtimes first',displayGgufOnly=modelRuntime==='ollama'?true:modelGgufOnly;return `<div class="modeltools"><div class="filterchips"><button type="button" class="chip ${modelRuntime==='llama_cpp'?'active':''}" aria-pressed="${modelRuntime==='llama_cpp'?'true':'false'}" onclick="setModelRuntime('llama_cpp')" title="Browse Hugging Face GGUF-compatible models; runtime management is converged when required.">llama.cpp / HF</button><button type="button" class="chip ${modelRuntime==='ollama'?'active':''}" aria-pressed="${modelRuntime==='ollama'?'true':'false'}" onclick="setModelRuntime('ollama')" title="Browse the public Ollama Library even before Ollama is installed${ollamaNote}.">Ollama Library</button>${cats.map(c=>`<button type="button" class="chip ${modelCategory===c?'active':''}" aria-pressed="${modelCategory===c?'true':'false'}" onclick="setModelCategory('${c}')">${c==='all'?'All':c[0].toUpperCase()+c.slice(1)}</button>`).join('')}<button type="button" class="chip ${modelCompute==='cpu'?'active':''}" aria-pressed="${modelCompute==='cpu'?'true':'false'}" onclick="setModelCompute('cpu')">CPU-friendly</button><button type="button" class="chip ${modelCompute==='gpu'?'active':''}" aria-pressed="${modelCompute==='gpu'?'true':'false'}" onclick="setModelCompute('gpu')">GPU-accelerated</button></div><div class="panelspacer"></div><button type="button" class="gguftoggle" ${modelRuntime==='ollama'?'disabled':''} aria-pressed="${displayGgufOnly?'true':'false'}" onclick="toggleGgufOnly()" title="${modelRuntime==='ollama'?'Ollama catalog entries are GGUF-backed by runtime design.':'On: require the Hugging Face GGUF tag. Off: broaden repository discovery, then admit only repositories with real deployable GGUF artifacts.'}"><span class="switch ${displayGgufOnly?'':'off'}"></span> ${modelRuntime==='ollama'?'GGUF-backed (required)':'GGUF only'}</button>${compact?'':`<div class="modelsearch"><input class="input" id="modelSearchInput" value="${esc(modelSearch)}" placeholder="${modelRuntime==='ollama'?'Search Ollama Library':'Search Hugging Face'}"><button class="secondarybtn" onclick="searchModels()">Search</button></div>`}</div>`}
function modelPanel(compact=true){return `<div id="${compact?'overview-model-browser':'model-browser'}" class="panel"><div class="panelhead"><span class="paneltitle">${modelRuntime==='ollama'?'Ollama Model Browser':'Hugging Face GGUF Browser'}</span><span class="info">i</span><span class="panelspacer"></span>${compact?'<button class="secondarybtn" style="padding:5px 8px" onclick="showPage(\'models\')">Browse All ↗</button>':''}</div>${filterBar(compact)}<table class="modeltable"><thead><tr><th>Model</th><th>Compatibility</th><th>Est. Performance</th><th>Recommended Quant</th><th></th></tr></thead><tbody>${modelRows(modelData.items,compact)}</tbody></table><div class="modelbottom"><span class="tiny">Same fit intelligence for both catalogs: AIM OS shows only models expected to fit and perform on the actual participating hardware.</span><button class="primarybtn" onclick="autoOptimizeModel()">✦ Auto Optimize</button></div></div>`}
function optPanel(){let o=optData||{},w=o.worker_assignment||{};let rows=[['▣','Quantization Choice','Select highest-quality quant with memory headroom',o.quantization?.policy||'Hardware fit','quantization'],['◎','Context Fitting','Runtime-authoritative context fitting',o.context?.mode||'Auto','context'],['▦','Scheduling','Token-aware request scheduling',o.scheduling?.mode||'Fair queue','scheduling'],['♙','Worker Assignment','Route to a healthy execution worker',`${w.available_workers||0} workers available`,'worker_assignment'],['♨','Load-aware Placement','Uses worker load and resource pressure',o.thermal_power?.mode||'Load-aware','thermal_power']];return `<div class="panel"><div class="panelhead"><span class="paneltitle">Smart Optimization</span><span class="panelspacer"></span><button class="primarybtn" style="padding:6px 9px;font-size:10px" onclick="autoOptimizeModel()">Run Optimization</button></div><div class="optlist">${rows.map(r=>{let status=o[r[4]]?.status,ready=!o.error&&status==='optimal',label=o.error?'Unavailable':ready?'Configured':status==='attention'?'Attention':'Not checked';return `<div class="optrow"><span class="optico">${r[0]}</span><div><div class="optname">${esc(r[1])}</div><div class="optdetail">${esc(r[2])}</div></div><div class="optvalue">${esc(r[3])}</div><div class="${ready?'good':'warn'}">${label}</div></div>`}).join('')}</div></div>`}
function nodeCpu(w){return workerMetric(w,['activity','cpu','utilization_percent'],workerMetric(w,['resources','cpu_percent'],0))}
function nodeRam(w){let m=w.activity?.memory||{};let t=Number(m.total_bytes||0),a=Number(m.available_bytes||0);return t?100*(t-a)/t:0}
function topologyPanel(full=false){let all=snapshot.workers||[],ws=full?all:all.slice(0,3),cs=snapshot.coordinator?.storage||{};let cards=[{name:'Coordinator',ip:(networkData.items||[])[0]?((primaryIface(networkData.items[0]).ipv4||[])[0]||'control-storage'):'control-storage',healthy:true,cpu:0,ram:0,disk:`${fmtBytes(cs.free_bytes||0)} free`,coord:true},...ws.map(w=>({name:w.name||w.node_id,ip:String(w.fabric_endpoint||w.agent_url||'').replace(/^https?:\/\//,'').split('/')[0],healthy:!!w.healthy,cpu:nodeCpu(w),ram:nodeRam(w),disk:`${fmtBytes(w.activity?.disk?.free_bytes||0)} free`}))];if(!full)while(cards.length<4)cards.push({name:'Worker slot',ip:'not enrolled',healthy:false,cpu:0,ram:0,disk:'—'});let shown=full?cards:cards.slice(0,4),action=full?'':`<button class="secondarybtn" style="padding:5px 8px" onclick="openFullTopology()">View Full Topology</button>`;return `<div class="panel" ${full?'id="cluster-full-topology"':''}><div class="panelhead"><span class="paneltitle">${full?'Full Cluster Topology':'Cluster Topology'}</span><span class="info">i</span><span class="panelspacer"></span>${action}</div><div class="topology"><div class="topologyrow ${full?'full':''}">${shown.map(n=>`<div class="nodecard"><div class="nodehead"><span class="${n.coord?'purple':'blue'}">${esc(n.name)}</span><span class="statusdot ${n.healthy?'good':'bad'}"></span></div><div class="nodeip">${esc(n.ip)}</div><div class="meterline"><span>CPU</span><div class="meter"><span style="width:${pct(n.cpu)}%"></span></div></div><div class="meterline"><span>RAM</span><div class="meter ram"><span style="width:${pct(n.ram)}%"></span></div></div><div class="nodeip">Disk ${esc(n.disk)}</div></div>`).join('')}</div><div class="legend"><span><i class="statusdot good"></i> Healthy</span><span><i class="statusdot warn"></i> Warning</span><span><i class="statusdot bad"></i> Offline</span><span>-- secure fabric</span>${full?`<span>${all.length} worker${all.length===1?'':'s'} enrolled</span>`:''}</div></div></div>`}
async function openFullTopology(){await Promise.resolve(showPage('cluster'));requestAnimationFrame(()=>{let el=document.getElementById('cluster-full-topology');if(el)el.scrollIntoView({behavior:'smooth',block:'start'});else window.scrollTo({top:0,behavior:'smooth'})})}
function overviewHtml(){return `${metricCards()}<div class="layout2">${launchPanel()}${networkTable()}</div><div class="layoutmodel" style="margin-top:12px"><div>${modelPanel(true)}</div><div class="stack">${optPanel()}${topologyPanel()}</div></div>`}
async function renderOverview(){document.getElementById('page-overview').innerHTML=overviewHtml();await Promise.allSettled([loadLaunchers(),loadNetwork(),loadOptimization(),loadModels(false)]);if(current==='overview')document.getElementById('page-overview').innerHTML=overviewHtml()}
async function loadLaunchers(){try{launcherData=await api('/aim/v32/launchers')}catch(e){launcherData={items:[],available:[],error:e.message}}}
async function loadNetwork(){try{networkData=await api('/aim/v32/network')}catch(e){networkData={items:[],error:e.message}}}
async function loadOptimization(){try{optData=await api('/aim/v32/optimization')}catch(e){optData={error:e.message}}}
function modelQueryKey(){return `${modelRuntime}|${modelCategory}|${modelCompute}|gguf${modelGgufOnly?'1':'0'}|${modelSearch}`}
function redrawModelSurface(){let id=current==='models'?'model-browser':(current==='overview'?'overview-model-browser':'');let el=id?document.getElementById(id):null;if(el){el.outerHTML=modelPanel(current==='overview');return}if(current==='models')renderModels(false);else if(current==='overview')document.getElementById('page-overview').innerHTML=overviewHtml()}
async function loadModels(showToast=true,force=false){let queryKey=modelQueryKey();if(!force&&queryKey===modelLoadedKey&&Date.now()-modelLoadedAt<MODEL_BROWSER_CACHE_MS)return modelData;if(!force&&modelLoading&&queryKey===modelLoadingKey)return null;let seq=++modelRequestSeq,qs=new URLSearchParams({category:modelCategory,search:modelSearch,limit:'18',runtime:modelRuntime,compute:modelCompute,gguf_only:modelGgufOnly?'true':'false'});modelLoading=true;modelLoadingKey=queryKey;try{let data=await api('/aim/v32/models/discover?'+qs);if(seq!==modelRequestSeq)return null;modelData=data;modelLoadedKey=queryKey;modelLoadedAt=Date.now();if(showToast)toast(`Model fit refreshed: ${modelData.items?.length||0} compatible ${modelRuntime==='ollama'?'Ollama':'GGUF'} models`);return modelData}catch(e){if(seq!==modelRequestSeq)return null;modelData={items:[],fit:{},error:e.message};modelLoadedKey=queryKey;modelLoadedAt=Date.now();if(showToast)toast('Model discovery: '+e.message,true);return modelData}finally{if(seq===modelRequestSeq){modelLoading=false;modelLoadingKey=''}}}
async function refreshModelSelection(showToast=false){modelLoadedAt=0;modelLoading=true;modelLoadingKey=modelQueryKey();redrawModelSurface();await loadModels(showToast,true);redrawModelSurface()}
function setModelCategory(c){modelCategory=['all','chat','coding','vision','reasoning','roleplay','agentic','embeddings','pentest','unrestricted'].includes(c)?c:'all';sessionStorage.setItem('aimModelCategory',modelCategory);refreshModelSelection(false)}
function setModelRuntime(r){modelRuntime=r==='ollama'?'ollama':'llama_cpp';sessionStorage.setItem('aimModelRuntime',modelRuntime);modelSearch='';refreshModelSelection(false)}
function toggleGgufOnly(){if(modelRuntime==='ollama')return;modelGgufOnly=!modelGgufOnly;sessionStorage.setItem('aimModelGgufOnly',modelGgufOnly?'1':'0');refreshModelSelection(false)}
function setModelCompute(c){modelCompute=modelCompute===c?'any':(c==='gpu'?'gpu':'cpu');sessionStorage.setItem('aimModelCompute',modelCompute);refreshModelSelection(false)}
function searchModels(){modelSearch=(document.getElementById('modelSearchInput')?.value||'').trim();refreshModelSelection(true)}
async function installModel(repo,selectId){let q=document.getElementById(selectId)?.value||'';if(!confirm(`Install and auto-optimize ${repo}${modelRuntime==='llama_cpp'?':'+q:''} using ${modelRuntime} for this fabric?`))return;try{let r=await api('/aim/v32/models/optimize',{method:'POST',body:JSON.stringify({repo,quant:q,runtime:modelRuntime,compute:modelCompute,gguf_only:modelGgufOnly,apply:true})});toast(`Optimization queued: ${r.plan?.source||repo}`);showPage('settings')}catch(e){toast(e.message,true)}}
async function autoOptimizeModel(){try{let r=await api('/aim/v32/models/optimize',{method:'POST',body:JSON.stringify({category:modelCategory,runtime:modelRuntime,compute:modelCompute,gguf_only:modelGgufOnly,apply:true})});toast(`AIM OS selected ${r.plan?.source||'a compatible model'} and queued deployment`);showPage('settings')}catch(e){toast(e.message,true)}}
function tokenStatFor(w){let id=String(w.node_id||''),name=String(w.name||'');return (tokenStats.items||[]).find(x=>String(x.node_id||'')===id||(name&&String(x.name||'')===name))||{telemetry:w.activity?.inference_telemetry||{}}}
function tokenStatsHtml(w){let row=tokenStatFor(w),t=row.telemetry||{},cur=t.current||null,last=(t.recent||[])[0]||null,tot=t.totals||{},assist=t.assist||null,assignment=t.assignment||null,rel=t.resource_release||{};let relHtml=(!cur&&rel.released)?`<div class="tiny good" style="margin-top:8px"><b>✓ RESOURCES RELEASED</b> · execution cgroup stopped · ${fmtBytes(rel.before?.memory_current_bytes||0)} request memory unmapped/reclaimable</div>`:'';if(row.reachable===false)return `<div class="tiny bad" style="margin-top:9px">Token telemetry unavailable: worker unreachable.</div>`;if(assist&&!cur)return `<div style="border-top:1px solid var(--line);margin-top:10px;padding-top:9px"><div class="tiny good"><b>● SHARD ASSIST</b> · ${esc(assist.state||'assisting')}</div><div class="kv" style="margin-top:7px"><div>Request</div><span>${esc(String(assist.request_id||'—').slice(0,28))}</span><div>Model</div><span>${esc(assist.model||'—')}</span><div>Token accounting</div><span>Leader-owned; not double-counted</span><div>Worker cumulative</div><span>${Number(tot.total_tokens||0).toLocaleString()} tok · ${Number(tot.requests||0).toLocaleString()} req</span></div>${relHtml}</div>`;if(assignment&&!cur)return `<div style="border-top:1px solid var(--line);margin-top:10px;padding-top:9px"><div class="tiny good"><b>● ASSIGNED</b> · ${esc(assignment.stage||assignment.state||'routing')}</div><div class="kv" style="margin-top:7px"><div>Request</div><span>${esc(String(assignment.request_id||'—').slice(0,28))}</span><div>Model</div><span>${esc(assignment.model||'—')}</span><div>Prompt consumed</div><span>Waiting for worker tokenizer</span><div>Output generated</div><span>0 tok</span><div>Worker cumulative</div><span>${Number(tot.total_tokens||0).toLocaleString()} tok · ${Number(tot.requests||0).toLocaleString()} req</span></div>${relHtml}</div>`;let rec=cur||last;if(!rec&&!(Number(tot.total_tokens||0)>0))return `<div class="tiny muted" style="margin-top:9px">No inference token telemetry recorded yet.</div>${relHtml}`;let live=!!cur,state=live?String(cur.stage||cur.state||'running'):String(rec?.state||'idle'),elapsed=live?Number(cur.elapsed_seconds||0):0,p=Number(rec?.prompt_tokens_consumed||0),c=Number(rec?.completion_tokens_generated||0),rate=rec?.generation_tps==null?'—':Number(rec.generation_tps).toFixed(1)+' tok/s',prate=rec?.prompt_tps==null?'—':Number(rec.prompt_tps).toFixed(1)+' tok/s';return `<div style="border-top:1px solid var(--line);margin-top:10px;padding-top:9px"><div class="tiny ${live?'good':'muted'}"><b>${live?'● LIVE INFERENCE':'LAST INFERENCE'}</b> · ${esc(state)}${live&&elapsed?` · ${elapsed.toFixed(1)}s`:''}</div><div class="kv" style="margin-top:7px"><div>Request</div><span>${esc(String(rec?.request_id||'—').slice(0,28))}</span><div>Model</div><span>${esc(rec?.model||'—')}</span><div>Prompt consumed</div><b>${p.toLocaleString()} tok</b><div>Output generated</div><b>${c.toLocaleString()} tok</b><div>Request total</div><b>${(p+c).toLocaleString()} tok</b><div>Generation rate</div><span>${esc(rate)}</span><div>Prompt eval rate</div><span>${esc(prate)}</span><div>Worker cumulative</div><span>${Number(tot.total_tokens||0).toLocaleString()} tok · ${Number(tot.requests||0).toLocaleString()} req</span></div>${relHtml}</div>`}
async function refreshTokenStats(){if(tokenBusy||!key||current!=='cluster')return;tokenBusy=true;try{tokenStats=await api('/aim/v40/workers/token-telemetry');for(let w of snapshot.workers||[]){let el=document.getElementById('tok-'+domTokenId(w.node_id||w.name));if(el)el.innerHTML=tokenStatsHtml(w)}}catch(e){/* Keep the last good sample; main background sync reports broader failures. */}finally{tokenBusy=false}}
function domTokenId(v){return String(v||'worker').replace(/[^A-Za-z0-9_-]/g,'_')}
function startTokenPolling(){if(tokenTimer)return;refreshTokenStats();tokenTimer=setInterval(()=>{if(!document.hidden&&current==='cluster')refreshTokenStats()},1000)}
function stopTokenPolling(){if(tokenTimer){clearInterval(tokenTimer);tokenTimer=null}}
// First-enrollment requests are distinct from enrolled workers awaiting compute approval.
let enrollmentRequestLoad=null;
const enrollmentActions=new Set();
function secureEnrollmentTransport(){return location.protocol==='https:'||['localhost','127.0.0.1','::1','[::1]'].includes(location.hostname.toLowerCase())}
function secureEnrollmentControlUrl(){return 'https://'+location.hostname+':7845/control'}
function enrollmentExpiry(value){const stamp=Number(value)*1000;if(!Number.isFinite(stamp)||stamp<=0)return 'Unknown';const remaining=stamp-Date.now();return new Date(stamp).toLocaleString()+' · '+(remaining>0?Math.ceil(remaining/60000)+' min remaining':'Expired')}
function enrollmentRequestState(state){return ({pending:'Awaiting enrollment approval',approving:'Preparing enrollment',approved:'Approved · waiting for worker',rejected:'Rejected',expired:'Expired',completed:'Enrollment delivered'})[state]||'Unknown state'}
function enrollmentRequestCard(row){const pending=row.state==='pending',busy=enrollmentActions.has(row.request_id),secure=secureEnrollmentTransport();return `<article class="detailcard pending-unit enrollment-card" data-request-id="${esc(row.request_id)}" data-state="${esc(row.state)}"><h3 class="request-name">${esc(row.name||row.node_id||'Worker')}</h3><div class="kv"><div>Enrollment request node ID</div><span class="request-node">${esc(row.node_id||'—')}</span><div>Source address</div><span class="request-address">${esc(row.address||'—')}</span><div>Request fingerprint</div><span class="request-fingerprint monosmall">${esc(row.fingerprint||'—')}</span><div>Expires</div><span class="request-expires">${esc(enrollmentExpiry(row.expires_at))}</span></div><p class="request-status enrollment-state">${esc(enrollmentRequestState(row.state))}</p>${pending?`<div class="field"><label>Worker pairing code<input class="input enrollment-code" type="password" autocomplete="off" autocapitalize="none" spellcheck="false" maxlength="80" aria-label="Worker pairing code for ${esc(row.name||row.node_id||'Worker')}" placeholder="Code from this worker's portal or console" onkeydown="if(event.key==='Enter'){event.preventDefault();decideEnrollmentRequest(this,'approve')}" ${busy||!secure?'disabled':''}></label></div><div class="actions"><button class="primarybtn" type="button" onclick="decideEnrollmentRequest(this,'approve')" ${busy||!secure?'disabled':''}>Approve enrollment</button><button class="dangerbtn" type="button" onclick="decideEnrollmentRequest(this,'reject')" ${busy?'disabled':''}>Reject request</button></div>`:`<p class="tiny">${row.state==='approved'||row.state==='approving'?'The worker will finish enrollment automatically when it receives this approval.':row.state==='completed'?'Check enrolled worker approval below before enabling compute.':row.state==='rejected'?'This request cannot enroll. Start a new request deliberately from the worker portal.':row.state==='expired'?'This request can no longer enroll. Check the worker portal for the next step.':'Refresh to check the request state.'}</p>`}<div class="errorbox request-error" role="alert"></div></article>`}
function ensureEnrollmentRequestsPanel(){const root=document.getElementById('clusterEnrollmentRequests');if(!root)return null;if(!root.querySelector('#enrollmentRequestList'))root.innerHTML=`<section class="panel enrollment-panel" style="margin-bottom:12px" aria-labelledby="enrollmentRequestsTitle"><div class="panelhead"><h2 class="paneltitle" id="enrollmentRequestsTitle" style="margin:0">Worker enrollment requests</h2><span class="panelspacer"></span><button class="secondarybtn" type="button" onclick="refreshEnrollmentRequests(true)">Refresh requests</button></div><div class="enrollment-intro"><p>New Collaborators can request enrollment after finding this Orchestrator on the local network. Match the worker identity, then enter the pairing code from that worker's Enrollment Portal or console to approve its first enrollment.</p><p class="tiny">Approval sends a private, expiring enrollment package to that worker automatically. Enrolled workers still require the separate compute approval below. Previously enrolled workers use their portal for deliberate recovery or re-enrollment.</p>${secureEnrollmentTransport()?'':`<div class="warningbox">Pairing codes require HTTPS or an SSH tunnel to localhost. Open the secure Control Center and sign in there to approve enrollment. <a class="primarybtn" style="display:inline-block;margin-top:8px" href="${esc(secureEnrollmentControlUrl())}" referrerpolicy="no-referrer">Open secure Control Center</a></div>`}<div id="enrollmentRequestNotice" class="tiny" role="status" aria-live="polite">Checking enrollment requests…</div></div><div id="enrollmentRequestList" class="boxgrid enrollment-list"></div></section>`;return root}
function updateEnrollmentRequestCards(items){const list=document.getElementById('enrollmentRequestList');if(!list)return;const rows=Array.isArray(items)?items:[],kept=new Set();for(const row of rows){if(!row||typeof row.request_id!=='string')continue;kept.add(row.request_id);let card=Array.from(list.children).find(x=>x.dataset.requestId===row.request_id);if(card&&card.dataset.state===row.state){card.querySelector('.request-name').textContent=row.name||row.node_id||'Worker';card.querySelector('.request-node').textContent=row.node_id||'—';card.querySelector('.request-address').textContent=row.address||'—';card.querySelector('.request-fingerprint').textContent=row.fingerprint||'—';card.querySelector('.request-expires').textContent=enrollmentExpiry(row.expires_at);continue}const template=document.createElement('template');template.innerHTML=enrollmentRequestCard(row);const fresh=template.content.firstElementChild;if(card)card.replaceWith(fresh);else list.appendChild(fresh)}for(const card of Array.from(list.children)){if(card.dataset.requestId&&!kept.has(card.dataset.requestId))card.remove()}const empty=list.querySelector('.enrollment-empty');if(!kept.size){if(!empty){const message=document.createElement('p');message.className='tiny enrollment-empty';message.textContent='No enrollment requests. New workers can discover this Orchestrator on the local network, or use an enrollment JSON in their portal.';list.appendChild(message)}}else if(empty)empty.remove()}
async function refreshEnrollmentRequests(force=false){while(enrollmentRequestLoad){if(!force)return enrollmentRequestLoad;await enrollmentRequestLoad}const root=ensureEnrollmentRequestsPanel();if(!root)return;enrollmentRequestLoad=(async()=>{try{const result=await api('/aim/v66/enrollment/requests');updateEnrollmentRequestCards(result.items);const notice=document.getElementById('enrollmentRequestNotice');if(notice){notice.className='tiny';notice.textContent='Enrollment requests checked '+new Date().toLocaleTimeString()+'. Pairing codes stay in this tab only.'}}catch(e){const notice=document.getElementById('enrollmentRequestNotice');if(notice){notice.className='errorbox';notice.textContent='Enrollment requests unavailable: '+e.message}}})();try{return await enrollmentRequestLoad}finally{enrollmentRequestLoad=null}}
async function decideEnrollmentRequest(control,action){const card=control.closest('[data-request-id]');if(!card||!['approve','reject'].includes(action))return;const id=card.dataset.requestId;if(enrollmentActions.has(id)||card.dataset.state!=='pending')return;const input=card.querySelector('.enrollment-code'),error=card.querySelector('.request-error');if(action==='approve'&&!secureEnrollmentTransport()){error.textContent='Open the secure Control Center over HTTPS, or use a localhost SSH tunnel, before entering a pairing code.';return}const code=(input?.value||'').replace(/[\s-]/g,'').toUpperCase();if(action==='approve'&&!/^[A-Z2-7]{26}$/.test(code)){error.textContent='Enter the 26-character pairing code shown on this worker. Spaces and hyphens are accepted.';input?.focus();return}error.textContent='';enrollmentActions.add(id);card.querySelectorAll('button,input').forEach(x=>x.disabled=true);try{await api('/aim/v66/enrollment/requests/'+encodeURIComponent(id)+'/'+action,{method:'POST',body:JSON.stringify(action==='approve'?{pairing_code:code}:{})});if(input)input.value='';toast(action==='approve'?'Enrollment approved. The worker will finish automatically; then approve its compute membership below.':'Enrollment request rejected');await refreshEnrollmentRequests(true)}catch(e){error.textContent=e.message;toast('Enrollment request: '+e.message,true)}finally{enrollmentActions.delete(id);if(card.isConnected&&card.dataset.state==='pending')card.querySelectorAll('button,input').forEach(x=>x.disabled=!secureEnrollmentTransport()&&x.matches('input,.primarybtn'))}}
function pendingUnitCard(p){let id=domTokenId(p.node_id||p.name),worker=!!(p.fabric_endpoint||p.native?.fabric_endpoint),name=esc(p.name||p.node_id||'Pending node');return `<div class="detailcard pending-unit"><h3>${name}</h3><div class="kv"><div>Identity</div><span>${esc(p.node_id||'—')}</span><div>Fingerprint</div><span>${esc(p.fingerprint||'—')}</span><div>Endpoint</div><span>${esc(p.fabric_endpoint||p.agent_url||'Not enrolled')}</span></div>${worker?`<button class="primarybtn" data-node="${esc(p.node_id||'')}" onclick="approvePendingUnit(this)">Approve Collaborator</button>`:'<p>Install this node as a Collaborator and join with an enrollment package before approval.</p>'}</div>`}
async function showLocalPairingCode(){let box=document.getElementById('localPairingCode');if(!box)return;box.textContent='Loading…';try{let r=await api('/aim/v06/unit/pairing-code');box.textContent=r.used?'Used · refresh/reinstall pairing state to issue a new code':(r.pairing_code||'Unavailable')}catch(e){box.textContent='Unavailable';toast('Pairing code: '+e.message,true)}}
async function approvePendingUnit(button){let node=button.dataset.node||'';if(!confirm('Approve this enrolled Collaborator for AI computation? Verify its name and fingerprint first.'))return;button.disabled=true;try{await api(`/aim/v06/cluster/workers/${encodeURIComponent(node)}/approve`,{method:'POST',body:'{}'});toast('Collaborator approved');await refreshAll(true);renderCluster()}catch(e){button.disabled=false;toast('Approval: '+e.message,true)}}
function renderCluster(){let workers=snapshot.workers||[],cs=snapshot.coordinator?.storage||{},cluster=snapshot.cluster||{},mode=String(cluster.mode||'solo'),pending=cluster.pending_workers||[];let cards=workers.map(w=>{let d=w.activity?.disk||{},active=w.activity?.active_inference_requests??w.operations?.active_inference_requests??0;return `<div class="detailcard"><h3><span class="statusdot ${w.healthy?'good':'bad'}"></span> ${esc(w.name||w.node_id)}</h3><div class="kv"><div>State</div><b class="${w.healthy?'good':'bad'}">${w.healthy?'Online':'Offline'}</b><div>Fabric endpoint</div><span>${esc(w.fabric_endpoint||w.agent_url||'—')}</span><div>CPU</div><span>${nodeCpu(w).toFixed(1)}%</span><div>RAM used</div><span>${nodeRam(w).toFixed(1)}%</span><div>Disk free</div><span>${fmtBytes(d.free_bytes||0)}</span><div>Score</div><span>${esc(w.score??'—')}</span><div>Active inference</div><span>${esc(active)}</span></div><div id="tok-${domTokenId(w.node_id||w.name)}">${tokenStatsHtml(w)}</div></div>`}).join('');let formation=`<div class="panel" style="margin-bottom:12px"><div class="panelhead"><span class="paneltitle">Orchestrator and Collaborators</span></div><div style="padding:14px"><p>This Orchestrator owns the data, models, apps and agent workflows. AI inference runs only on approved Collaborators. Install each worker from the same ISO and select Collaborator. Approve a new enrollment request above, or upload a single-use enrollment package through the worker Enrollment Portal.</p><button class="primarybtn" onclick="downloadEnrollment()">Download Enrollment Package</button><p class="tiny">The manual package expires after 15 minutes. Upload it privately in the worker portal, or set mode 0600 on the worker and run <code>aim-os-enroll join /root/aim-enrollment.json</code>. Approve the enrolled node below.</p><h3>Enrolled workers awaiting compute approval</h3><p class="tiny">These nodes already hold fabric credentials. Compute stays unavailable until a Collaborator is approved here.</p><div class="boxgrid">${pending.map(pendingUnitCard).join('')||'<div class="detailcard muted">No enrolled nodes awaiting approval.</div>'}</div></div></div>`;let root=document.getElementById('page-cluster');if(!root.querySelector('#clusterDetails'))root.innerHTML='<div id="clusterEnrollmentRequests"></div><div id="clusterDetails"></div>';document.getElementById('clusterDetails').innerHTML=`${formation}${metricCards()}<div class="panel"><div class="panelhead"><span class="paneltitle">Cluster Topology & Compute Workers</span><span class="panelspacer"></span><span class="fitpill optimal">secure mTLS fabric · live token telemetry</span></div><div class="boxgrid" style="padding:0 13px 13px"><div class="detailcard"><h3 class="purple">${mode==='solo'?'Solo Unit':'Coordinator'}</h3><div class="kv"><div>Role</div><b>${mode==='solo'?'solo control + compute':'control-storage'}</b><div>Local inference</div><b class="good">${mode==='solo'?'Available in Solo mode':'Disabled by cluster policy'}</b><div>Models</div><span>${snapshot.model_count||0}</span><div>Data storage</div><span>${fmtBytes(cs.used_bytes||0)} used / ${fmtBytes(cs.free_bytes||0)} available</span><div>Storage usage</div><span>${esc(cs.used_percent??0)}%</span><div>Architecture</div><span>${mode==='solo'?'Standalone · cluster-ready':'Broker / storage / scheduler'}</span></div><div class="tiny muted" style="margin-top:9px">${mode==='solo'?'Approve one discovered unit to form a secure Coordinator/Worker cluster.':'Token accounting is worker-owned. Secure shard peers assist compute but are not double-counted as token generators.'}</div></div>${cards||'<div class="detailcard muted">No workers enrolled.</div>'}</div></div><div style="margin-top:12px">${topologyPanel(true)}</div>`;refreshTokenStats();refreshEnrollmentRequests()}
<<<<<<< Updated upstream
async function renderApps(){await loadLaunchers();let data;try{data=await api('/aim/v05/interfaces-agents')}catch(e){data={items:[],error:e.message}}let by={};for(let x of launcherData.items||[])by[x.id]=x;let cards=(data.items||[]).filter(x=>['open-webui','openclaw','hermes','librechat'].includes(x.id)).map(x=>{let l=by[x.id]||{},ready=l.available;let state=ready?'Available':x.requires_setup?'Setup required':x.installed?(x.running?'Starting / degraded':'Installed / stopped'):'Not installed';let acts=x.installed?`<button class="secondarybtn" onclick="experienceAction('${x.id}','${x.running?'restart':'start'}','${['native','docker'].includes(x.install_method)?x.install_method:'native'}')">${x.running?'Restart':'Start'}</button>${x.running?`<button class="secondarybtn" onclick="experienceAction('${x.id}','stop','${['native','docker'].includes(x.install_method)?x.install_method:'native'}')">Stop</button>`:''}<button class="dangerbtn" onclick="experienceAction('${x.id}','uninstall','${['native','docker'].includes(x.install_method)?x.install_method:'native'}')">Remove</button>`:`<button class="primarybtn" onclick="experienceAction('${x.id}','install','${['native','docker'].includes(x.recommended_method)?x.recommended_method:x.id==='librechat'?'docker':'native'}')">Install</button>`;return `<div class="detailcard">${launcherIcon(x.id)}<h3>${esc(x.name)}</h3><div class="${ready?'good':x.installed?'warn':'muted'}">● ${esc(state)}</div><p class="tiny">${esc(x.detail||x.description||'')}</p>${ready?`<a class="primarybtn" style="display:inline-block;text-decoration:none;margin:7px 0" target="_blank" rel="noopener noreferrer" href="${esc(l.launch_url)}">Launch on ${esc(l.private_host)} ↗</a>`:''}<div class="actions" style="margin-top:10px">${acts}</div></div>`}).join('');document.getElementById('page-apps').innerHTML=`<div class="panel"><div class="panelhead"><span class="paneltitle">Interfaces & Agents</span><span class="info">i</span><span class="panelspacer"></span><span class="tiny">Launchers appear only after the service readiness check passes.</span></div><div class="boxgrid" style="padding:0 13px 13px">${cards}</div></div><div style="margin-top:12px">${launchPanel()}</div>`}
async function experienceAction(id,action,method=null){if((action==='uninstall'||action==='remove')&&!confirm(`Remove ${id}? Its launcher will disappear immediately.`))return;try{let r=await api(`/aim/v05/interfaces-agents/${encodeURIComponent(id)}/${encodeURIComponent(action)}`,{method:'POST',body:JSON.stringify({method:method||(id==='librechat'?'docker':'native')})});toast(`${id}: ${action} queued${r.id?' · job '+r.id:''}`);setTimeout(()=>renderApps(),1200)}catch(e){toast(e.message,true)}}
=======
function librechatMethodDefault(x){if(['native','docker'].includes(librechatMethodChoice))return librechatMethodChoice;if(['native','docker'].includes(x.recommended_method))return x.recommended_method;if(['native','docker'].includes(x.install_method))return x.install_method;return 'native'}
function librechatMethodReady(x,method){let req=(x.method_requirements||{})[method];if(req&&typeof req.installed==='boolean')return req.installed;return true}
function selectLibrechatMethod(method){if(!['native','docker'].includes(method))return;librechatMethodChoice=method;if(current==='apps')renderApps()}
async function renderApps(){await loadLaunchers();let data;try{data=await api('/aim/v05/interfaces-agents')}catch(e){data={items:[],error:e.message}}let by={};for(let x of launcherData.items||[])by[x.id]=x;let cards=(data.items||[]).filter(x=>['open-webui','openclaw','hermes','librechat'].includes(x.id)).map(x=>{let l=by[x.id]||{},ready=l.available,isLibre=x.id==='librechat';let state=ready?'Available':x.requires_setup?'Setup required':x.installed?(x.running?'Starting / degraded':'Installed / stopped'):'Not installed';let installedMethod=['native','docker'].includes(x.install_method)?x.install_method:((x.installed_methods||[]).find(m=>['native','docker'].includes(m))||'docker');let methodNote=isLibre&&x.installed?`<div class="tiny" style="margin:4px 0"><b>Installed method:</b> ${installedMethod==='native'?'Native (no Docker, with llama.cpp)':'Docker (with Ollama)'}</div>`:'';let acts='';if(x.installed){acts=`<button class="secondarybtn" onclick="experienceAction('${x.id}','${x.running?'restart':'start'}','${installedMethod}')\">${x.running?'Restart':'Start'}</button>${x.running?`<button class="secondarybtn" onclick="experienceAction('${x.id}','stop','${installedMethod}')">Stop</button>`:''}<button class="dangerbtn" onclick="experienceAction('${x.id}','uninstall','${installedMethod}')">Remove</button>`}else if(isLibre){let method=librechatMethodDefault(x);if(!['native','docker'].includes(librechatMethodChoice))librechatMethodChoice=method;let req=(x.method_requirements||{})[method]||{},methodReady=librechatMethodReady(x,method);let conflictLabel=req.conflict==='llama_cpp'?'llama.cpp':req.conflict==='ollama'?'Ollama':req.conflict;let reqText=req.conflict?`${conflictLabel} is also installed. Uninstall ${conflictLabel} before using ${method==='native'?'llama.cpp':'Ollama'}.`:(method==='native'?(methodReady?'llama.cpp is installed.':'Requires llama.cpp. Install it in Runtimes first.'):(methodReady?'Ollama is installed.':(req.docker_auto_install?'Requires Ollama. Install it in Runtimes first; Docker is installed automatically.':'Requires Ollama. Install it in Runtimes first.')));let methodBlock=`<div class="field" style="margin:8px 0 4px"><label>Installation method<select id="librechatMethod" onchange="selectLibrechatMethod(this.value)"><option value="native" ${method==='native'?'selected':''}>Native (no Docker) — uses llama.cpp</option><option value="docker" ${method==='docker'?'selected':''}>Docker — uses Ollama</option></select></label></div><div class="tiny" style="margin:4px 0">${method==='native'?'Runs LibreChat and MongoDB directly on this appliance without Docker. Requires llama.cpp.':'Runs LibreChat and MongoDB in Docker containers. Requires Ollama; Docker is installed automatically when missing.'}</div><div class="tiny ${methodReady?'good':'warn'}" style="margin:4px 0 8px">● ${esc(reqText)}</div>`;acts=methodBlock+`<div class="actions"><button class="primarybtn" ${methodReady?'':'disabled'} onclick="experienceAction('librechat','install','${method}')">${method==='native'?'Install without Docker':'Install with Docker'}</button></div>`}else{acts=`<button class="primarybtn" onclick="experienceAction('${x.id}','install','${['native','docker'].includes(x.recommended_method)?x.recommended_method:'native'}')">Install</button>`}return `<div class="detailcard">${launcherIcon(x.id)}<h3>${esc(x.name)}</h3><div class="${ready?'good':x.installed?'warn':'muted'}">● ${esc(state)}</div><p class="tiny">${esc(x.detail||x.description||'')}</p>${methodNote}${x.provider_note?`<p class="tiny muted">${esc(x.provider_note)}</p>`:''}${ready?`<a class="primarybtn" style="display:inline-block;text-decoration:none;margin:7px 0" target="_blank" rel="noopener noreferrer" href="${esc(l.launch_url)}">Launch on ${esc(l.private_host)} ↗</a>`:''}<div class="actions" style="margin-top:10px">${acts}</div></div>`}).join('');document.getElementById('page-apps').innerHTML=`<div class="panel"><div class="panelhead"><span class="paneltitle">Interfaces & Agents</span><span class="info">i</span><span class="panelspacer"></span><span class="tiny">Launchers appear only after the service readiness check passes.</span></div><div class="boxgrid" style="padding:0 13px 13px">${cards}</div></div><div style="margin-top:12px">${launchPanel()}</div>`}
async function experienceAction(id,action,method=null){if((action==='uninstall'||action==='remove')&&!confirm(`Remove ${id}? Its launcher will disappear immediately.`))return;let chosen=method||(id==='librechat'?(librechatMethodChoice||'docker'):'native');try{let r=await api(`/aim/v05/interfaces-agents/${encodeURIComponent(id)}/${encodeURIComponent(action)}`,{method:'POST',body:JSON.stringify({method:chosen})});toast(`${id}: ${action} queued${r.id?' · job '+r.id:''}`);setTimeout(()=>renderApps(),1200)}catch(e){toast(e.message,true)}}
>>>>>>> Stashed changes
async function waitModelJob(id,timeoutMs=90000){let deadline=Date.now()+timeoutMs;while(Date.now()<deadline){let jobs=await api('/aim/v05/jobs'),job=(jobs.items||[]).find(x=>x.id===id);if(job&&['succeeded','failed','cancelled'].includes(job.state))return job;await new Promise(r=>setTimeout(r,900))}throw new Error('Timed out waiting for model operation')}
async function removeInstalledModel(encodedModel,encodedRuntime){let model=decodeURIComponent(encodedModel),runtime=decodeURIComponent(encodedRuntime);if(!confirm(`Remove ${model} from the authoritative ${runtime} model store? AIM OS will also prune stale artifact-index entries, purge desired-model/usage policy references, and reconcile consumers.`))return;try{let r=await api('/aim/v05/models/delete',{method:'POST',body:JSON.stringify({model,runtime})});toast(`Removal queued for ${model}`);let job=await waitModelJob(r.id);if(job.state!=='succeeded')throw new Error(job.error||job.message||'Model removal failed');modelLoadedAt=0;toast(`Removed ${model}; model files, live policy references, artifact index and consumers reconciled.`);await renderModels(false)}catch(e){toast('Model removal: '+e.message,true)}}
async function reconcileModelLibrary(){try{let r=await api('/aim/v05/models/reconcile',{method:'POST',body:'{}'});toast('Model reference reconciliation queued');let job=await waitModelJob(r.id);if(job.state!=='succeeded')throw new Error(job.error||job.message||'Model reconciliation failed');toast('Model artifact index, consumers and active catalog reconciled');await renderModels(false)}catch(e){toast('Model reconcile: '+e.message,true)}}
async function loadRuntimes(){try{runtimeData=await api('/aim/v05/runtimes')}catch(e){runtimeData={items:[],error:e.message}}try{runtimeJobs=await api('/aim/v05/jobs')}catch(e){runtimeJobs={items:[]}}return runtimeData}
function jobSubject(j){let p=j?.payload||{},target=p.runtime||p.model||p.component||p.backend||'';return `${j?.kind||j?.type||'job'}${target?' · '+target:''}`}
function jobDetails(j){let logs=(j?.logs||[]).slice(-24).map(x=>x?.line||x).filter(Boolean),diagnostic=j?.error||'';if(!diagnostic&&!logs.length)return '';let body=[diagnostic,...logs].filter(Boolean).join('\n');return `<details class="monosmall" style="margin-top:6px"><summary style="cursor:pointer;color:#8fc5ff">Diagnostic details</summary><div style="white-space:pre-wrap;overflow-wrap:anywhere;margin-top:5px;max-width:760px">${esc(body)}</div></details>`}
function runtimeState(r){if(r.daemonless&&r.installed&&r.healthy)return ['Management ready','good'];if(r.id==='llama_cpp'&&r.execution_state==='disabled-by-cluster-policy'&&r.management_tooling_ready)return ['Management ready','good'];if(r.healthy)return ['Healthy','good'];if(r.running)return ['Running · attention','warn'];if(r.installed)return ['Installed / stopped','warn'];return ['Not installed','bad']}
function runtimeJobFor(id){return (runtimeJobs.items||[]).find(j=>(j.payload||{}).runtime===id&&String(j.kind||'').startsWith('runtime.')&&['queued','running'].includes(j.state))}
function runtimeLatestJobFor(id){return (runtimeJobs.items||[]).find(j=>(j.payload||{}).runtime===id&&String(j.kind||'').startsWith('runtime.'))}
function runtimeActions(r){let busy=(runtimeJobs.items||[]).some(j=>String(j.kind||'').startsWith('runtime.')&&['queued','running'].includes(j.state)),blocked=!!r.install_blocked,b=busy?' disabled':'',a=[];a.push(`<button class="primarybtn"${busy||blocked?' disabled':''} onclick="runtimeAction('${esc(r.id)}','install')">${busy?'Working…':r.installed?'Update / Repair':'Install'}</button>`);if(blocked)a.push(`<span class="tiny">Uninstall ${esc((r.conflicts||[]).join(', '))} first. Only one runtime can be installed.</span>`);if(r.installed&&r.local_execution_allowed===false&&r.id!=='docker'){a.push('<span class="tiny">Management tools only. Local inference is disabled on the Orchestrator.</span>')}else if(r.installed&&!r.daemonless){if(r.running)a.push(`<button class="secondarybtn"${busy||blocked?' disabled':''} onclick="runtimeAction('${esc(r.id)}','restart')">Restart</button><button class="secondarybtn"${b} onclick="runtimeAction('${esc(r.id)}','stop')">Stop</button>`);else a.push(`<button class="secondarybtn"${busy||blocked?' disabled':''} onclick="runtimeAction('${esc(r.id)}','start')">Start</button>`)}if(r.installed)a.push(`<button class="dangerbtn"${b} onclick="runtimeAction('${esc(r.id)}','uninstall')">Uninstall</button>`);return a.join(' ')}
function runtimeDetailCard(r){let [state,cls]=runtimeState(r),busy=runtimeJobFor(r.id),latest=runtimeLatestJobFor(r.id),failed=latest?.state==='failed'?latest:null,caps=(r.capabilities||[]).join(', ');let llama=r.id==='llama_cpp';return `<div class="panel" style="margin-bottom:12px"><div class="panelhead"><span class="paneltitle">${esc(r.name||r.id)}</span><span class="panelspacer"></span><span class="fitpill ${cls==='good'?'optimal':cls==='warn'?'fits':'bad'}">${esc(state)}</span></div><div style="padding:0 14px 14px"><div class="boxgrid"><div class="detailcard"><h3>Status</h3><div class="kv"><div>Installed</div><b class="${r.installed?'good':'bad'}">${r.installed?'Yes':'No'}</b><div>Running</div><span>${r.running?'Yes':'No'}</span><div>Version</div><span>${esc(r.version||'—')}</span><div>Owner</div><span>${esc(r.owner||'coordinator')}</span></div></div><div class="detailcard"><h3>${llama?'Management Toolchain':'Runtime Health'}</h3><div class="kv">${llama?`<div>Management ready</div><b class="${r.management_tooling_ready?'good':'bad'}">${r.management_tooling_ready?'Yes':'No'}</b><div>HTTPS downloader</div><b class="${r.https_supported?'good':'bad'}">${r.https_supported?'Ready':'Not ready'}</b><div>Loader contract</div><b class="${r.runtime_loader_ready?'good':'bad'}">${r.runtime_loader_ready?'Ready':'Not ready'}</b><div>Execution scope</div><span>${esc(r.execution_scope||'—')}</span>`:`<div>${r.daemonless?'CLI ready':'Service healthy'}</div><b class="${r.healthy?'good':'warn'}">${r.healthy?'Yes':'No'}</b><div>Endpoint</div><span>${esc(r.endpoint||'—')}</span><div>Execution scope</div><span>${esc(r.execution_scope||'—')}</span>`}</div></div><div class="detailcard"><h3>Capabilities</h3><div class="tiny">${esc(caps||r.summary||'Managed AIM OS runtime')}</div>${busy?`<div class="warningbox" style="margin-top:10px"><b>${esc(jobSubject(busy))}</b><br>${esc(busy.message||busy.state||'in progress')}</div>`:failed?`<div class="errorbox" style="margin-top:10px"><b>${esc(jobSubject(failed))}</b><br>${esc(failed.message||failed.error||'Runtime operation failed')}${jobDetails(failed)}</div>`:''}</div></div><div class="tiny" style="margin:10px 0">${esc(r.detail||r.summary||'')}</div>${(r.inventory_errors||[]).length?`<div class="errorbox">Executable access needs repair: ${esc(r.inventory_errors.map(x=>x.path+': '+x.error).join('; '))}</div>`:''}<div class="actions">${runtimeActions(r)}</div></div></div>`}
async function renderRuntimes(){await loadRuntimes();let items=runtimeData.items||[],llama=items.find(x=>x.id==='llama_cpp'),recovery=llama&&llama.installed&&!llama.management_tooling_ready?`<div class="warningbox" style="margin-bottom:12px"><b>llama.cpp GGUF management/downloader toolchain needs attention.</b><br>Use <b>Install / Update</b> below to converge the pinned HTTPS-enabled coordinator toolchain. In Cluster mode this does not enable coordinator inference; execution remains worker-only.</div>`:'';document.getElementById('page-runtimes').innerHTML=`${recovery}<div class="panel" style="margin-bottom:12px"><div class="panelhead"><span class="paneltitle">Runtime Ownership</span><span class="panelspacer"></span><span class="fitpill optimal">Coordinator managed</span></div><div style="padding:0 14px 14px" class="tiny">Runtime installation is on demand. Only one of Ollama, llama.cpp, or Docker can be installed on this node; uninstall it before switching. Models and app data are preserved. In Cluster mode, llama.cpp on the Coordinator is management/downloader tooling only; inference executes on approved workers through the secure AIM fabric.</div></div>${items.map(runtimeDetailCard).join('')||`<div class="panel"><div style="padding:14px" class="bad">${esc(runtimeData.error||'Runtime inventory is unavailable.')}</div></div>`}`}
async function runtimeAction(runtimeId,action){let destructive=action==='uninstall';if(destructive&&!confirm(`Uninstall ${runtimeId}? Managed model data is preserved unless the runtime-specific uninstaller states otherwise.`))return;try{let r=await api(`/aim/v05/runtimes/${encodeURIComponent(runtimeId)}/${action}`,{method:'POST',body:'{}'});toast(`${runtimeId}: ${action==='install'?'install/update':action} queued${r.id?' · '+r.id:''}`);await renderRuntimes()}catch(e){toast(`${runtimeId}: ${e.message}`,true)}}
async function renderModels(refreshCatalog=true){if(refreshCatalog)await loadModels(false);let installed,rts;try{installed=await api('/aim/v05/models')}catch(e){installed={items:[]}}try{rts=await api('/aim/v05/runtimes')}catch(e){rts={items:[]}}let llama=(rts.items||[]).find(x=>x.id==='llama_cpp'),runtimeWarning=llama&&!llama.management_tooling_ready?`<div class="warningbox" style="margin-bottom:12px"><b>Coordinator llama.cpp management toolchain is not ready.</b> Model discovery can remain visible, but GGUF pulls require the HTTPS-enabled management/downloader toolchain. <button class="primarybtn" style="margin-left:8px;padding:6px 9px" onclick="showPage('runtimes')">Open Runtimes</button></div>`:'';let rows=(installed.items||[]).map(m=>{let model=String(m.name||m.model||''),runtime=String(m.runtime||'');return `<tr><td>${esc(model)}</td><td>${esc(runtime)}</td><td>${esc(m.quant||m.quantization||m.details?.quantization_level||'—')}</td><td>${esc(m.size?fmtBytes(m.size):m.path||'')}</td><td><button class="dangerbtn" onclick="removeInstalledModel('${encodeURIComponent(model)}','${encodeURIComponent(runtime)}')">Remove</button></td></tr>`}).join('');document.getElementById('page-models').innerHTML=`${runtimeWarning}${modelPanel(false)}<div class="panel" style="margin-top:12px"><div class="panelhead"><span class="paneltitle">Installed Model Library</span><span class="panelspacer"></span><span class="tiny">Coordinator-owned authoritative llama.cpp and Ollama model stores</span><button class="secondarybtn" style="margin-left:10px" onclick="reconcileModelLibrary()">Reconcile References</button></div><table class="plain-table"><thead><tr><th>Model</th><th>Runtime</th><th>Quant</th><th>Artifact</th><th></th></tr></thead><tbody>${rows||'<tr><td colspan="5" class="muted">No models installed.</td></tr>'}</tbody></table></div>`}
function randomTxn(){let a=new Uint8Array(8);crypto.getRandomValues(a);return [...a].map(x=>x.toString(16).padStart(2,'0')).join('')}
function networkNode(ref){return (networkData.items||[]).find(x=>x.node_ref===ref)||networkData.items?.[0]}
async function loadHardware(){try{hardwareData=await api('/aim/v41/hardware')}catch(e){hardwareData={items:[],error:e.message}}}
async function loadSystemUpdates(){try{updateData=await api('/aim/v55/system-updates')}catch(e){updateData={items:[],error:e.message}}try{updateJobs=await api('/aim/v05/jobs')}catch(e){updateJobs={items:[]}}return updateData}
function updateStateClass(v){v=String(v||'');if(v==='current')return 'good';if(v==='updates_available'||v==='never_checked')return 'warn';if(v==='error'||v==='unsupported')return 'bad';return 'muted'}
function updateWhen(v){let n=Number(v||0);if(!n)return 'Never';let d=new Date(n*1000),age=Math.max(0,Date.now()-d.getTime()),min=Math.floor(age/60000);if(min<1)return 'Just now';if(min<60)return `${min} min ago`;let h=Math.floor(min/60);if(h<48)return `${h} hr ago`;return `${Math.floor(h/24)} days ago`}
function systemUpdateJobFor(nodeRef){return (updateJobs.items||[]).find(j=>{let p=j.payload||{},target=String(p.target||''),node=String(j.node_id||'');return String(j.kind||'').startsWith('system.updates.')&&['queued','running'].includes(j.state)&&(node===String(nodeRef)||target===String(nodeRef)||(nodeRef==='coordinator'&&p.owner==='coordinator'))})}
function systemUpdateCard(item){let s=item.status||{},busy=systemUpdateJobFor(item.node_ref),reachable=item.reachable!==false,supported=s.supported!==false,packages=s.packages||[],count=Number(s.pending_count||0),security=Number(s.security_count||0),held=Number(s.held_count||0),rows=packages.slice(0,25).map(p=>`<tr><td>${p.security?'<span class="warn">◆</span> ':''}${esc(p.name||'')}</td><td>${esc(p.installed_version||'—')}</td><td>${esc(p.candidate_version||'—')}</td><td>${esc(p.source||'—')}</td></tr>`).join(''),disabled=(!reachable||!supported||busy)?' disabled':'';let status=!reachable?'unreachable':String(s.state||'never_checked').replaceAll('_',' ');return `<div class="panel" style="margin-bottom:12px"><div class="panelhead"><span class="statusdot ${reachable?updateStateClass(s.state):'bad'}"></span><span class="paneltitle">${esc(item.name||item.node_ref)}</span><span class="rolepill ${item.role==='worker'?'worker':'coord'}">${esc(item.role||'solo')}</span><span class="panelspacer"></span><span class="fitpill ${updateStateClass(s.state)==='good'?'optimal':updateStateClass(s.state)==='warn'?'recommended':'fits'}">${esc(status)}</span></div><div class="boxgrid" style="padding:0 13px 13px"><div class="detailcard"><h3>Update status</h3><div class="updatenumber ${count?'warn':'good'}">${count}</div><div class="tiny">package${count===1?'':'s'} pending</div><div class="kv" style="margin-top:12px"><div>Security updates</div><b class="${security?'warn':'good'}">${security}</b><div>Held packages</div><span>${held}</span><div>Reboot required</div><b class="${s.reboot_required?'warn':'good'}">${s.reboot_required?'Yes':'No'}</b></div></div><div class="detailcard"><h3>Automatic checks</h3><div class="kv"><div>Schedule</div><b class="good">Every 6 hours</b><div>Last checked</div><span>${updateWhen(s.last_checked_at)}</span><div>Package manager</div><span>${esc(s.package_manager||'unknown')}</span><div>Operating system</div><span>${esc(s.os?.pretty_name||s.os?.id||'—')}</span><div>Automatic install</div><b>No</b><div>Automatic reboot</div><b>No</b></div></div><div class="detailcard"><h3>Controls</h3>${busy?`<div class="warningbox"><span class="spinner"></span> <b>${esc(busy.kind||'System update')}</b><br>${esc(busy.message||busy.state||'Running')}</div>`:''}<div class="actions"><button class="secondarybtn"${disabled} onclick="systemUpdateAction('${esc(item.node_ref)}','check')">Check Now</button><button class="primarybtn"${disabled||count===0?' disabled':''} onclick="systemUpdateAction('${esc(item.node_ref)}','install')">Install ${count||''} Update${count===1?'':'s'}</button></div><div class="tiny" style="margin-top:10px">Installation uses the native package manager and never schedules an automatic reboot.</div>${item.error?`<div class="errorbox">${esc(item.error)}</div>`:''}${s.last_error?`<div class="errorbox">${esc(s.last_error)}</div>`:''}</div></div><div style="padding:0 13px 13px"><h3 style="font-size:12px">Pending packages ${security?`<span class="warn">· ${security} security</span>`:''}</h3><div class="package-scroll"><table class="plain-table"><thead><tr><th>Package</th><th>Installed</th><th>Available</th><th>Repository</th></tr></thead><tbody>${rows||`<tr><td colspan="4" class="${reachable?'good':'muted'}">${reachable?(count?'Package detail unavailable.':'No package updates pending.'):'Node is unreachable.'}</td></tr>`}</tbody></table></div>${s.package_list_truncated?'<div class="tiny" style="margin-top:6px">Showing the first 200 pending packages.</div>':''}${held?`<div class="warningbox"><b>Held:</b> ${esc((s.held_packages||[]).join(', '))}</div>`:''}</div></div>`}
async function systemUpdateAction(nodeRef,action){if(action==='install'&&!confirm(`Install all currently available system package updates on ${nodeRef}? AIM OS will not remove packages automatically and will not reboot the node.`))return;try{let r=await api(`/aim/v55/system-updates/${encodeURIComponent(nodeRef)}/${action}`,{method:'POST',body:'{}'});toast(`${nodeRef}: update ${action} queued${r.id?' · '+r.id:''}`);await renderUpdates()}catch(e){toast(`${nodeRef}: ${e.message}`,true)}}
async function checkAllSystemUpdates(){let nodes=(updateData.items||[]).filter(x=>x.reachable!==false&&x.status?.supported!==false);if(!nodes.length){toast('No reachable nodes support automatic update checks.',true);return}let results=await Promise.allSettled(nodes.map(x=>api(`/aim/v55/system-updates/${encodeURIComponent(x.node_ref)}/check`,{method:'POST',body:'{}'})));let queued=results.filter(x=>x.status==='fulfilled').length;toast(`Queued update checks on ${queued}/${nodes.length} nodes${queued<nodes.length?' · active jobs were left running':''}`,queued===0);await renderUpdates()}
async function renderUpdates(){await loadSystemUpdates();let items=updateData.items||[],reachable=items.filter(x=>x.reachable!==false),pending=reachable.reduce((n,x)=>n+Number(x.status?.pending_count||0),0),security=reachable.reduce((n,x)=>n+Number(x.status?.security_count||0),0),reboots=reachable.filter(x=>x.status?.reboot_required).length,currentNodes=reachable.filter(x=>x.status?.state==='current').length;document.getElementById('page-updates').innerHTML=`<div class="updatehero"><div class="metriccard"><div class="metriclabel">PENDING PACKAGES</div><div class="updatenumber ${pending?'warn':'good'}">${pending}</div><div class="metricfoot">across ${reachable.length} reachable node${reachable.length===1?'':'s'}</div></div><div class="metriccard"><div class="metriclabel">SECURITY UPDATES</div><div class="updatenumber ${security?'warn':'good'}">${security}</div><div class="metricfoot">identified by native repositories</div></div><div class="metriccard"><div class="metriclabel">REBOOT REQUIRED</div><div class="updatenumber ${reboots?'warn':'good'}">${reboots}</div><div class="metricfoot">manual reboot only</div></div><div class="metriccard"><div class="metriclabel">NODES CURRENT</div><div class="updatenumber blue">${currentNodes}/${items.length}</div><div class="metricfoot">last cached check</div></div></div><div class="panel" style="margin-bottom:12px"><div class="panelhead"><span class="paneltitle">Safe Update Policy</span><span class="panelspacer"></span><button class="primarybtn" onclick="checkAllSystemUpdates()">Check All Nodes Now</button></div><div style="padding:0 14px 14px" class="tiny">AIM OS refreshes package metadata and counts pending packages automatically every six hours with randomized timing. Checks are read-only. Installing updates is always an explicit per-node action, and AIM OS never reboots automatically.</div></div>${items.map(systemUpdateCard).join('')||`<div class="panel"><div class="errorbox">${esc(updateData.error||'No system update status is available yet.')}</div></div>`}`}
function hwStateClass(v){v=String(v||'unknown');if(v==='complete')return 'good';if(v.startsWith('waiting')||v==='paused'||v.startsWith('degraded'))return 'warn';return v.startsWith('failed')?'bad':'muted'}
function hwAccelerators(h){let st=h?.state||{},acc=[...(st.accelerators||[]),...(st.auxiliary_accelerators||[])];if(!acc.length)return '<div class="tiny muted">No accelerator detected on this node.</div>';return acc.map(a=>`<div class="detailcard" style="margin-top:8px"><h3>${esc((a.vendor||a.vendor_id||'ACCEL').toUpperCase())} · ${esc(a.name||a.address||'accelerator')}</h3><div class="kv"><div>PCI address</div><span>${esc(a.address||'—')}</span><div>Kernel driver</div><span>${esc(a.driver||'—')}</span><div>AIM backend</div><b>${esc(a.backend||'cpu')}</b><div>Memory</div><span>${a.memory_total_bytes?fmtBytes(a.memory_total_bytes)+(a.shared_memory?' shared aperture':''):'—'}</span><div>Vendor/device probe</div><b class="${a.vendor_probe?.ok||a.functional_probe?'good':'warn'}">${a.vendor_probe?.ok||a.functional_probe?'Pass':'Pending'}</b><div>AIM llama.cpp probe</div><b class="${a.llama_device_probe?.ok||a.scheduler_ready?'good':'warn'}">${a.llama_device_probe?.ok||a.scheduler_ready?'Pass':'Pending'}</b><div>Scheduler admission</div><b class="${a.scheduler_ready?'good':'warn'}">${a.scheduler_ready?'Ready':'Withheld'}</b></div>${a.scheduler_reason?`<div class="tiny muted" style="margin-top:7px">${esc(a.scheduler_reason)}</div>`:''}</div>`).join('')}
function hwKindLabel(v){v=String(v||'other').toLowerCase();return ({gpu:'GPU',accelerator:'Accelerator / NPU',network:'Network',storage:'Storage',other:'Other'})[v]||v.replace(/(^|[-_ ])([a-z])/g,(_,a,b)=>a+b.toUpperCase())}
function hwDeviceId(d){let vendor=String(d?.vendor_id||'').replace(/^0x/i,''),device=String(d?.device_id||'').replace(/^0x/i,'');return vendor&&device?`${vendor}:${device}`:(device||vendor||'—')}
function hwFriendlyDetail(st){let d=st?.detail;if(typeof d==='string'){let t=d.trim();if(t&&t.length<=220&&!t.startsWith('{')&&!t.startsWith('['))return t}let state=String(st?.state||'unknown');if(state==='complete')return 'Hardware inventory is current and all automatically resolvable enablement work is complete.';if(state==='paused')return 'Automatic hardware enablement is paused. Inventory remains available and AIM OS continues operating normally.';if(state.startsWith('waiting-network')||state.startsWith('waiting-repository'))return 'Hardware was detected successfully. Remaining driver, firmware, or runtime work is waiting for repository connectivity and will retry in the background.';if(state.startsWith('waiting-package'))return 'Hardware was detected successfully. Enablement is deferred while the system package manager is busy.';if(state.startsWith('waiting-compute')||state.startsWith('deferred'))return 'Hardware enablement is yielding to active compute work and will resume automatically when the maintenance plane is clear.';if(state.startsWith('failed'))return 'The last hardware enablement pass reported an error. Existing AIM OS capabilities remain available; use View Logs for the diagnostic.';return 'Hardware inventory is available. Background convergence will continue independently of normal AIM OS workloads.'}
function hwDevicesHtml(inv){let devices=(inv?.pci_devices||[]).filter(Boolean),seen=new Set();devices=devices.filter(d=>{let k=String(d.address||'')+'|'+String(d.vendor_id||'')+'|'+String(d.device_id||'');if(seen.has(k))return false;seen.add(k);return true});if(!devices.length)return '<div class="tiny muted">No PCI hardware inventory is available for this node.</div>';let order={gpu:0,accelerator:1,network:2,storage:3,other:4};devices.sort((a,b)=>(order[a.kind]??9)-(order[b.kind]??9)||String(a.address||'').localeCompare(String(b.address||'')));return `<div class="hwdevices">${devices.map(d=>{let kind=String(d.kind||'other').toLowerCase(),driver=String(d.kernel_driver||'').trim();return `<div class="hwdevice"><div class="hwdevicehead"><span class="hwdevicekind ${esc(kind)}">${esc(hwKindLabel(kind))}</span><div class="hwdevicetitle">${esc(d.description||'Unknown PCI device')}</div></div><div class="hwdevicegrid"><div>Device ID</div><b class="monosmall">${esc(hwDeviceId(d))}</b><div>PCI address</div><span class="monosmall">${esc(d.address||'—')}</span><div>Kernel driver</div><span class="hwdriver ${driver?'':'missing'}">${esc(driver||'Not bound')}</span><div>IOMMU group</div><span>${esc(d.iommu_group??'—')}</span></div></div>`}).join('')}</div>`}
function toggleHwPane(id){let e=document.getElementById(id);if(e)e.style.display=e.style.display==='none'?'block':'none'}
function hwPlanHtml(h){let rows=(h?.desired?.packages||[]).map(p=>`<tr><td>${esc(p.group||'—')}</td><td>${esc(p.name||p.candidates||'unresolved')}</td><td>${esc(p.reason||'')}</td><td>${esc(p.resolution||'')}</td></tr>`).join('');return `<table class="plain-table"><thead><tr><th>Class</th><th>Package</th><th>Reason</th><th>Resolution</th></tr></thead><tbody>${rows||'<tr><td colspan="4" class="muted">No package actions are currently required.</td></tr>'}</tbody></table>`}
function hwReceiptsHtml(h){let rows=(h?.receipts||[]).map(r=>`<div class="tiny" style="border-top:1px solid var(--line);padding:7px 0"><b>${esc(r.action||'maintenance')}</b> · rc=${esc(r.returncode??'—')} · ${esc(r.source||'')}<br>${esc((r.requested||[]).join(', '))}${r.output_tail?`<pre style="white-space:pre-wrap;max-height:110px;overflow:auto">${esc(r.output_tail)}</pre>`:''}</div>`).join('');return rows||'<div class="tiny muted">No hardware maintenance receipts yet.</div>'}
async function hardwareAction(node,action){try{let r=await api(`/aim/v41/hardware/${encodeURIComponent(node)}/${action}`,{method:'POST',body:'{}'});toast(`Hardware ${action} queued for ${node}`);setTimeout(()=>renderHardware(),700)}catch(e){toast('Hardware '+action+': '+e.message,true)}}
async function renderHardware(){await loadHardware();let cards=(hardwareData.items||[]).map(x=>{let h=x.hardware||{},st=h.state||{},inv=h.inventory||{},host=inv.host||{},cpu=inv.cpu||{},micro=inv.microcode||{},packs=st.packs||[],missing=st.packages?.missing||[],unresolved=st.packages?.unresolved||[],fw=st.firmware_failures||inv.firmware_failures||[],net=st.network||{},paused=!!st.paused,id=domTokenId(x.node_ref||x.name),microPkgs=(micro.installed_packages||[]).map(p=>`${p.package} ${p.version}`).join(', ');return `<div class="panel" style="margin-bottom:12px"><div class="panelhead"><span class="paneltitle">${esc(x.name||x.node_ref)} · Hardware Enablement</span><span class="panelspacer"></span><span class="fitpill ${hwStateClass(st.state)}">${esc(st.state||'unknown')}</span></div><div class="boxgrid" style="padding:0 13px 13px"><div class="detailcard"><h3>Platform</h3><div class="kv"><div>Role</div><b>${esc(x.role||host.role||'worker')}</b><div>System</div><span>${esc(host.dmi?.product_name||host.dmi?.board_name||'—')}</span><div>BIOS/UEFI</div><span>${esc(host.dmi?.bios_version||'—')}</span><div>OS</div><span>${esc(host.os?.pretty_name||host.os?.id||'—')}</span><div>Kernel</div><span>${esc(host.kernel||'—')}</span><div>CPU</div><span>${esc(cpu.model||cpu.vendor||'—')}</span><div>Logical cores</div><span>${esc(cpu.logical_cores??'—')}</span><div>Microcode</div><span>${esc((micro.loaded_revisions||cpu.microcode_revisions||[]).join(', ')||'—')}</span><div>Microcode package</div><span>${esc(microPkgs||((micro.remediation_applicable===false)?'Not applicable / virtualized':'Not installed'))}</span><div>Secure Boot</div><span>${host.secure_boot?.known?(host.secure_boot.enabled?'Enabled':'Disabled'):'Unknown'}</span><div>Network interfaces</div><span>${(inv.network_interfaces||[]).length}</span><div>Block devices</div><span>${(inv.block_devices||[]).length}</span></div></div><div class="detailcard"><h3>Background convergence</h3><div class="kv"><div>Plane</div><b>maintenance</b><div>State</div><b class="${hwStateClass(st.state)}">${esc(st.state||'unknown')}</b><div>Repository</div><span>${net.not_required?'Not needed':(net.repository?'Reachable':'Unavailable')}</span><div>Missing packages</div><span>${missing.length}</span><div>Unresolved packages</div><span>${unresolved.length}</span><div>Firmware failures</div><span>${fw.length}</span><div>Reboot required</div><b class="${st.reboot_required?'warn':'good'}">${st.reboot_required?'Yes':'No'}</b><div>Signed offline packs</div><span>${packs.filter(p=>p.verified).length} verified</span><div>Automatic retry</div><span>3 min + ≤45s jitter</span></div></div><div class="detailcard"><h3>Maintenance controls</h3><div class="hwstatus">${esc(hwFriendlyDetail(st))}</div><div class="actions" style="margin-top:12px"><button class="primarybtn" onclick="hardwareAction('${esc(x.node_ref)}','rescan')">Rescan Hardware</button><button class="secondarybtn" onclick="hardwareAction('${esc(x.node_ref)}','retry')">Retry Now</button><button class="secondarybtn" onclick="hardwareAction('${esc(x.node_ref)}','${paused?'resume':'pause'}')">${paused?'Resume Auto Enablement':'Pause Auto Enablement'}</button><button class="secondarybtn" onclick="toggleHwPane('hwplan-${id}')">View Installation Plan</button><button class="secondarybtn" onclick="toggleHwPane('hwlogs-${id}')">View Logs</button></div><div class="tiny muted" style="margin-top:10px">Inventory is offline-capable. Driver/package work yields to active compute and package-manager locks. AIM OS never auto-reboots for hardware enablement.</div></div></div><div class="hwsection"><div class="hwsectionhead"><h3>Detected devices</h3><span class="hwcount">${(inv.pci_devices||[]).length} PCI</span></div>${hwDevicesHtml(inv)}</div><div id="hwplan-${id}" style="display:none;padding:0 13px 13px"><h3>Resolved installation plan</h3>${hwPlanHtml(h)}</div><div id="hwlogs-${id}" style="display:none;padding:0 13px 13px"><h3>Recent maintenance receipts</h3>${hwReceiptsHtml(h)}</div><div style="padding:0 13px 13px"><h3 style="margin:0 0 7px">Accelerators</h3>${hwAccelerators(h)}</div></div>`}).join('');document.getElementById('page-hardware').innerHTML=`<div class="warningbox"><b>Second-plane hardware convergence:</b> loss of Internet/repository access never blocks AIM OS. The timer retries roughly every three minutes with jitter, and PCI/DRM/USB hotplug can trigger an immediate background pass. GPU capacity is withheld from scheduling until verified by both the vendor stack and AIM's activated llama.cpp backend.</div>${cards||'<div class="panel"><div style="padding:14px" class="muted">No hardware telemetry is reachable yet.</div></div>'}`}
function markNetworkDirty(){networkDirty=true}
async function renderNetwork(force=false){if(networkDirty&&!force)return;await loadNetwork();if(!networkData.items?.some(x=>x.node_ref===networkSelected))networkSelected=networkData.items?.[0]?.node_ref||'coordinator';let nodes=(networkData.items||[]).map(n=>`<div class="node-select ${networkSelected===n.node_ref?'active':''}" onclick="selectNetworkNode('${esc(n.node_ref)}')"><b>${esc(n.name||n.hostname||n.node_ref)}</b><div class="tiny">${esc(n.role||'coordinator')} · ${esc(n.manager||'unknown')} · <span class="${n.reachable===false?'bad':'good'}">${n.reachable===false?'offline':'reachable'}</span></div></div>`).join('');let n=networkNode(networkSelected)||{},ifs=(n.interfaces||[]).filter(x=>!x.protected),primary=primaryIface(n),ip=(primary.ipv4||[])[0]||'',dns=(n.dns||[]).join(', '),pending=(n.pending_transactions||[])[0];if((!networkTxn||networkTxn.node!==networkSelected)&&pending)networkTxn={node:networkSelected,id:pending.transaction_id,state:'pending',recovered:true,remaining:Number(pending.remaining_seconds||0)};document.getElementById('page-network').innerHTML=`<div class="warningbox"><b>Fail-safe networking:</b> every apply is staged with a 90-second automatic rollback. Commit only after the selected node has returned on the intended address. Changing the coordinator address may require reopening Control Center at the new IP; pending transactions are rediscovered after reconnect.</div><div class="panel" style="margin-bottom:12px"><div class="panelhead"><span class="paneltitle">Network Configuration Actions</span><span class="panelspacer"></span><span class="tiny">Select a tag to edit that setting; changes are not applied until Apply Staged Change.</span></div>${networkTabs()}</div><div class="network-layout" oninput="markNetworkDirty()" onchange="markNetworkDirty()"><div class="panel"><div class="panelhead"><span class="paneltitle">Cluster Nodes</span><span class="panelspacer"></span><span class="fitpill optimal">Cluster-aware</span></div><div class="networknodes">${nodes||'<div class="muted">No node network state available.</div>'}</div></div><div class="panel"><div class="panelhead"><span class="paneltitle">Configure ${esc(n.name||n.hostname||networkSelected)}</span><span class="panelspacer"></span><span class="tiny">Manager: ${esc(n.manager||'unknown')}</span></div><div style="padding:0 14px 14px"><div class="formgrid"><div class="field"><label>Interface</label><select id="net-iface">${ifs.map(x=>`<option ${x.name===primary.name?'selected':''}>${esc(x.name)}</option>`).join('')}</select></div><div class="field"><label>Mode</label><select id="net-mode" onchange="networkSection=this.value==='static'?'static':'dhcp';sessionStorage.setItem('aimNetworkSection',networkSection);updateNetworkTabState();toggleNetMode()"><option value="dhcp" ${primary.configured_mode!=='static'?'selected':''}>DHCP</option><option value="static" ${primary.configured_mode==='static'?'selected':''}>Static IPv4</option></select></div><div class="field"><label>Hostname</label><input id="net-hostname" value="${esc(n.hostname||'')}"></div><div class="field netstatic"><label>IPv4 / prefix</label><input id="net-address" value="${esc(ip)}" placeholder="192.168.1.25/24"></div><div class="field netstatic"><label>Gateway</label><input id="net-gateway" value="${esc(primary.gateway||'')}" placeholder="192.168.1.1"></div><div class="field"><label>DNS servers</label><input id="net-dns" value="${esc(dns)}" placeholder="192.168.1.1, 1.1.1.1"></div><div class="field"><label>VLAN ID (optional)</label><input id="net-vlan" type="number" min="1" max="4094" placeholder="e.g. 20" ${n.vlan_apply_supported===false?'disabled':''}><span class="tiny">${n.vlan_apply_supported===false?'systemd-networkd/ifupdown can configure an existing VLAN interface; VLAN link creation remains delegated to NetworkManager/netplan.':''}</span></div><div class="field"><label>Cluster advertise host</label><select id="net-advertise"><option value="yes">Update with assigned IP</option><option value="no">Keep current</option></select></div><div class="field"><label>Current advertise host</label><input value="${esc(n.advertise_host||'—')}" disabled></div></div><div class="actions" style="margin-top:13px"><button class="primarybtn" ${n.apply_supported?'':'disabled'} onclick="applyNetwork()">Apply Staged Change</button><button class="secondarybtn" onclick="refreshNetworkState()">Refresh State</button></div>${n.apply_supported?'':`<div class="errorbox">This node is read-only because AIM OS does not have a transactional backend for ${esc(n.manager||'the active network manager')}. Supported writable backends are NetworkManager, netplan, systemd-networkd and ifupdown.</div>`}<div id="networkTxnBox"></div></div></div></div><div style="margin-top:12px">${networkTable(50)}</div>`;networkDirty=false;toggleNetMode();updateNetworkTabState();renderNetworkTxn()}
function updateNetworkTabState(){let active=activeNetworkSection();document.querySelectorAll('.network-action-tabs .nettab').forEach(b=>{let on=b.dataset.networkSection===active;b.classList.toggle('active',on);b.setAttribute('aria-pressed',on?'true':'false')})}
function focusNetworkField(id){document.querySelectorAll('#page-network .network-focus').forEach(x=>x.classList.remove('network-focus'));let el=document.getElementById(id);if(!el)return;el.classList.add('network-focus');try{el.focus({preventScroll:true})}catch{el.focus()}el.scrollIntoView({behavior:'smooth',block:'center'});setTimeout(()=>el.classList.remove('network-focus'),1800)}
async function openNetworkSection(section){if(!NETWORK_SECTIONS.includes(section))section='static';networkSection=section;sessionStorage.setItem('aimNetworkSection',section);if(current!=='network')await Promise.resolve(showPage('network'));updateNetworkTabState();if(section==='sync'){await syncNetworkState();return}let mode=document.getElementById('net-mode');if(section==='dhcp'&&mode){if(mode.value!=='dhcp'){mode.value='dhcp';markNetworkDirty()}toggleNetMode();focusNetworkField('net-mode');toast('DHCP selected. Review the node and use Apply Staged Change to commit.');return}if((section==='static'||section==='gateway')&&mode&&mode.value!=='static'){mode.value='static';markNetworkDirty();toggleNetMode()}let fields={static:'net-address',dns:'net-dns',gateway:'net-gateway',vlan:'net-vlan',hostname:'net-hostname'};focusNetworkField(fields[section]||'net-mode')}
async function syncNetworkState(){if(networkDirty&&!confirm('Discard unsaved network edits and reload cluster network state?')){toast('Cluster Sync cancelled; unsaved edits were kept.');return}networkDirty=false;await renderNetwork(true);networkSection='sync';sessionStorage.setItem('aimNetworkSection',networkSection);updateNetworkTabState();toast('Cluster network state synchronized.')}
async function refreshNetworkState(){if(networkDirty&&!confirm('Discard unsaved network edits and refresh network state?'))return;networkDirty=false;await renderNetwork(true);toast('Network state refreshed.')}
function selectNetworkNode(r){if(networkDirty&&!confirm('Discard unsaved network edits and switch nodes?'))return;networkDirty=false;networkSelected=r;networkTxn=null;renderNetwork(true)}
function toggleNetMode(){let st=document.getElementById('net-mode')?.value==='static';document.querySelectorAll('.netstatic').forEach(x=>{x.style.opacity=st?'1':'.45';x.querySelectorAll('input,select').forEach(i=>i.disabled=!st)})}
function coordinatorReaddressUrl(node,body){if(!node||node.role!=='coordinator'||body.mode!=='static'||!body.address)return '';try{let u=new URL(location.href),host=String(body.address).split('/')[0];if(!host)return '';u.hostname=host;return u.href}catch{return ''}}
async function applyNetwork(){let mode=document.getElementById('net-mode').value,txn=randomTxn(),selected=networkNode(networkSelected)||{},body={_transaction_id:txn,interface:document.getElementById('net-iface').value,mode,address:mode==='static'?document.getElementById('net-address').value.trim():'',gateway:mode==='static'?document.getElementById('net-gateway').value.trim():'',dns:document.getElementById('net-dns').value.split(/[\s,]+/).filter(Boolean),hostname:document.getElementById('net-hostname').value.trim(),vlan_id:document.getElementById('net-vlan').value.trim(),update_advertise_host:document.getElementById('net-advertise').value==='yes'},newUrl=coordinatorReaddressUrl(selected,body);if(!confirm(`Stage this network change on ${networkSelected}? If you do not commit it within 90 seconds the node will automatically roll back.`))return;networkDirty=false;networkTxn={node:networkSelected,id:txn,state:'applying',newUrl};renderNetworkTxn();try{let r=await api(`/aim/v32/network/${encodeURIComponent(networkSelected)}/apply`,{method:'POST',body:JSON.stringify(body)});networkTxn.state='pending';networkTxn.result=r;toast(`Network change staged on ${networkSelected}; verify connectivity, then commit.`)}catch(e){networkTxn.state='uncertain';networkTxn.error=e.message;toast('Connection changed or apply failed. Do not panic: the node has the preselected transaction id and should auto-rollback if not committed. '+e.message,true)}renderNetworkTxn()}
function renderNetworkTxn(){let box=document.getElementById('networkTxnBox');if(!box||!networkTxn)return;let open=networkTxn.newUrl?`<a class="secondarybtn" href="${esc(networkTxn.newUrl)}" target="_blank" rel="noopener noreferrer">Open Control Center at new address ↗</a>`:'',remaining=networkTxn.remaining>0?` About ${Math.ceil(networkTxn.remaining)} seconds remain before automatic rollback.`:'';if(networkTxn.state==='applying')box.innerHTML='<div class="warningbox"><span class="spinner"></span> Applying staged network transaction '+esc(networkTxn.id)+'…</div>';else if(networkTxn.state==='pending')box.innerHTML=`<div class="successbox"><b>${networkTxn.recovered?'Recovered pending transaction':'Pending commit'}:</b> ${esc(networkTxn.id)}.${remaining} Confirm the node is reachable at the intended address.<div class="actions" style="margin-top:8px"><button class="primarybtn" onclick="finishNetwork('commit')">Commit Change</button><button class="dangerbtn" onclick="finishNetwork('rollback')">Rollback Now</button>${open}</div></div>`;else if(networkTxn.state==='uncertain')box.innerHTML=`<div class="errorbox"><b>Apply response was interrupted.</b> Transaction ${esc(networkTxn.id)} was reserved before the address change. If the node does not become reachable and receive a commit, its local 90-second rollback should restore the prior configuration. ${esc(networkTxn.error||'')} ${open}</div>`}
async function finishNetwork(action){try{await api(`/aim/v32/network/${encodeURIComponent(networkTxn.node)}/${action}/${networkTxn.id}`,{method:'POST',body:'{}'});toast(`Network transaction ${action} complete`);networkTxn=null;networkDirty=false;setTimeout(()=>renderNetwork(true),500)}catch(e){toast(e.message,true)}}
async function renderAutomation(){await loadOptimization();let ap;try{ap=await api('/aim/v05/autopilot/status')}catch(e){ap={config:{},last_run:{errors:[e.message]}}}let c=ap.config||{};document.getElementById('page-automation').innerHTML=`${optPanel()}<div class="panel" style="margin-top:12px"><div class="panelhead"><span class="paneltitle">Autonomous Reconciliation</span><span class="panelspacer"></span><span class="fitpill ${c.enabled?'optimal':'fits'}">${c.enabled?'Enabled':'Disabled'}</span></div><div style="padding:0 14px 14px" class="formgrid"><div class="detailcard"><h3>Model policy</h3><div class="kv"><div>Runtime</div><b>${esc(c.model_runtime||'llama_cpp')}</b><div>Predictive cache</div><b>${c.predictive_cache?'Enabled':'Disabled'}</b><div>Desired models</div><span>${(c.desired_models||[]).length}</span></div></div><div class="detailcard"><h3>Scheduling</h3><div class="kv"><div>Max CPU</div><b>${esc(c.max_cpu_percent||90)}%</b><div>Minimum free RAM</div><b>${esc(c.min_memory_available_mb||512)} MB</b><div>Avoid maintenance</div><b>${c.avoid_maintenance?'Yes':'No'}</b></div></div><div class="detailcard"><h3>Last reconcile</h3><div class="kv"><div>Reason</div><b>${esc(ap.last_run?.reason||'—')}</b><div>Actions</div><b>${(ap.last_run?.actions||[]).length}</b><div>Errors</div><b class="${(ap.last_run?.errors||[]).length?'bad':'good'}">${(ap.last_run?.errors||[]).length}</b></div></div></div><div style="padding:0 14px 14px"><button class="primarybtn" onclick="reconcileNow()">Run Reconcile Now</button></div></div>`}
async function reconcileNow(){try{let r=await api('/aim/v05/autopilot/reconcile',{method:'POST',body:'{}'});toast(`Reconcile complete: ${(r.actions||[]).length} actions, ${(r.errors||[]).length} errors`);renderAutomation()}catch(e){toast(e.message,true)}}
async function renderSecurity(){let c=snapshot.cluster||{};document.getElementById('page-security').innerHTML=`<div class="boxgrid"><div class="detailcard"><h3>mTLS Compute Fabric</h3><div class="kv"><div>Worker transport</div><b class="good">Private CA mTLS</b><div>Approved workers</div><span>${snapshot.healthy_workers||0}/${snapshot.worker_count||0} online</span><div>Request leases</div><b class="good">Signed / enforced</b></div></div><div class="detailcard"><h3>Raw RPC</h3><div class="kv"><div>Network exposure</div><b class="good">Disabled by policy</b><div>Worker execution</div><span>Loopback llama.cpp</span><div>Sharding</div><span>Secure AIM fabric only</span></div></div><div class="detailcard"><h3>Role Boundary</h3><div class="kv"><div>Coordinator</div><span>Control / storage</span><div>Workers</div><span>Inference execution</span><div>Cluster mode</div><b>${esc(c.mode||'cluster')}</b></div></div></div><div class="panel" style="margin-top:12px"><div class="panelhead"><span class="paneltitle">Security Invariant</span></div><div style="padding:0 14px 14px" class="tiny">${esc(snapshot.invariant||'Cluster mode keeps state central and compute on approved workers.')}</div></div>`}
function sshAccessRows(){let items=sshAccessData.items||[];return items.map(x=>{let s=x.status||{},enabled=!!s.root_password_login_enabled,keyok=!!s.root_key_login_enabled,usable=!!s.password_login_usable,reachable=x.reachable!==false;let state=!reachable?'Unavailable':enabled?(usable?'Enabled':'Enabled · root password unavailable'):'Key only';let cls=!reachable?'bad':enabled?(usable?'warn':'bad'):'good';let action=enabled?'Disable Password':'Enable Root + Password';return `<tr><td>${esc(x.name||x.node_ref)}</td><td><span class="rolepill ${x.role==='worker'?'coord':''}">${esc(x.role||'worker')}</span></td><td class="${cls}">${esc(state)}</td><td class="${keyok?'good':'bad'}">${keyok?'Enabled':'NOT effective'}</td><td>${reachable?`<button class="${enabled?'secondarybtn':'dangerbtn'}" style="padding:6px 9px" onclick="setSshAccess('${esc(x.node_ref)}',${enabled?'false':'true'})">${action}</button>`:'—'}</td></tr>`}).join('')}
async function loadSshAccess(){try{sshAccessData=await api('/aim/v48/security/ssh')}catch(e){sshAccessData={items:[],error:e.message}}return sshAccessData}
async function downloadEnrollment(){try{const response=await fetch('/aim/v59/enrollment/export',{method:'POST',headers:{Authorization:'Bearer '+key}});if(!response.ok)throw new Error('Enrollment export failed ('+response.status+')');const blob=await response.blob(),url=URL.createObjectURL(blob),link=document.createElement('a');link.href=url;link.download='aim-enrollment.json';link.click();URL.revokeObjectURL(url);toast('Enrollment package downloaded; keep it private')}catch(e){toast(e.message,true)}}
async function setNodeScheduling(){try{await api('/aim/v59/node/profile/scheduling',{method:'POST',body:JSON.stringify({scheduling:document.getElementById('nodeScheduling').value})});schedulingDirty=false;toast('Scheduling policy saved')}catch(e){toast(e.message,true)}}
async function maintainWorker(id,action){try{await api(`/aim/v59/cluster/workers/${encodeURIComponent(id)}/drain/${action}`,{method:'POST',body:'{}'});toast(action==='drain'?'Worker is draining; active jobs may finish':'Worker resumed');await refreshAll(true);await renderRoleSettings()}catch(e){toast(e.message,true)}}
async function renderRoleSettings(){let root=document.getElementById('nodeRoleSettings');if(!root){root=document.createElement('div');root.id='nodeRoleSettings';document.getElementById('page-settings').prepend(root)}try{let p=await api('/aim/v59/node/profile'),workers=snapshot.workers||[];let html=`<div class="panel" style="margin-bottom:12px"><div class="panelhead"><span class="paneltitle">Node Role</span></div><div style="padding:14px"><div class="kv"><div>Profile</div><b>${esc(p.role||'Unconfigured')}</b><div>Local inference</div><b>${p.inference?'Enabled':'Prohibited'}</b><div>Role configuration</div><span>${p.explicit?'Explicit and persisted':'Migration required'}</span></div><p>Role changes use <code>aim-os-role apply</code> after draining work and protecting authoritative data.</p><label for="nodeScheduling">Inference placement</label><select id="nodeScheduling" onchange="schedulingDirty=true"><option value="independent" ${p.scheduling==='independent'?'selected':''}>Independent worker jobs</option><option value="distributed" ${p.scheduling==='distributed'?'selected':''}>Allow compatible distributed inference</option></select> <button class="secondarybtn" onclick="setNodeScheduling()">Save</button><div class="actions" style="margin-top:12px"><button class="primarybtn" onclick="downloadEnrollment()">Download Enrollment Package</button></div><table class="plain-table"><thead><tr><th>Collaborator</th><th>State</th><th>Maintenance</th></tr></thead><tbody>${workers.map(w=>{let profile=w.node_profile||w.compute?.node_profile||{},drained=!!profile.draining;return `<tr><td>${esc(w.name||w.node_id)}</td><td>${esc(drained?'Draining':w.state||'Unknown')}</td><td><button class="secondarybtn" data-node="${esc(w.node_id)}" data-action="${drained?'resume':'drain'}" onclick="maintainWorker(this.dataset.node,this.dataset.action)">${drained?'Resume':'Drain'}</button></td></tr>`}).join('')||'<tr><td colspan="3">No Collaborators enrolled.</td></tr>'}</tbody></table></div></div>`;if(!root.querySelector('#nodeScheduling'))root.innerHTML=html;else{let fresh=document.createElement('div');fresh.innerHTML=html;root.querySelector('.kv').innerHTML=fresh.querySelector('.kv').innerHTML;updateSettingsRows(root.querySelector('tbody'),fresh.querySelector('tbody').innerHTML);if(!schedulingDirty&&document.activeElement!==root.querySelector('#nodeScheduling'))root.querySelector('#nodeScheduling').value=p.scheduling||'independent'}root.removeAttribute('data-error')}catch(e){root.dataset.error=e.message;if(!root.querySelector('#nodeScheduling'))root.textContent='Role status unavailable: '+e.message}}
async function renderSettings(){if(settingsRender)return settingsRender;settingsRender=refreshSettings();try{return await settingsRender}finally{settingsRender=null}}
function updateSettingsRows(body,html){if(body&&body.innerHTML!==html)body.innerHTML=html}
async function refreshSettings(){let jobs;try{jobs=await api('/aim/v05/jobs')}catch(e){jobs={items:[]}}try{apiKeyState=await api('/aim/v33/security/api-key')}catch(e){apiKeyState={error:e.message}}await loadSshAccess();let rows=(jobs.items||[]).slice(0,20).map(j=>`<tr><td>${esc(jobSubject(j))}</td><td>${esc(j.state||'')}</td><td>${esc(j.node_name||j.payload?.owner||'coordinator')}</td><td>${esc(j.message||j.error||'')}${jobDetails(j)}</td></tr>`).join('');let sshRows=sshAccessRows(),root=document.getElementById('page-settings'),html=`<div class="boxgrid"><div class="detailcard"><h3>System</h3><div class="kv"><div>Version</div><b>${esc(snapshot.version||'0.8.1')}</b><div>Deployment</div><span>${esc(snapshot.deployment||'')}</span><div>Architecture</div><span>${esc(snapshot.architecture||'')}</span></div></div><div class="detailcard"><h3>Client API Key</h3><div class="kv"><div>Configured</div><b class="${apiKeyState.configured?'good':'warn'}">${apiKeyState.configured?'Yes':'No'}</b><div>Fingerprint</div><span>${esc(apiKeyState.fingerprint||'—')}</span><div>Persistence</div><span>/etc/aim-mesh/aim.env</span></div><div class="field" style="margin-top:10px"><label>New preferred API key</label><input class="input" type="password" id="newInterfaceKey" autocomplete="new-password" placeholder="16-512 characters"></div><div class="field" style="margin-top:8px"><label>Confirm API key</label><input class="input" type="password" id="confirmInterfaceKey" autocomplete="new-password"></div><button class="primarybtn" style="margin-top:10px" onclick="rotateInterfaceKey()">Change API Key</button><div class="tiny" style="margin-top:8px">AIM-managed Open WebUI, LibreChat, OpenClaw and Hermes are updated automatically. External clients must be updated to the new key.</div></div><div class="detailcard"><h3>Control Actions</h3><div class="actions"><button class="primarybtn" onclick="refreshAll()">Refresh Everything</button><button class="secondarybtn" onclick="sessionStorage.removeItem('aimKey');location.reload()">Sign Out</button></div><p>Power controls affect this Orchestrator. Finish active jobs before continuing.</p><div class="actions"><button id="systemRestart" class="secondarybtn" onclick="systemPower('restart')">Restart System</button><button id="systemShutdown" class="dangerbtn" onclick="systemPower('shutdown')">Shut Down System</button></div><p id="powerStatus" role="status" aria-live="polite"></p></div></div><div class="panel" style="margin-top:12px"><div class="panelhead"><span class="paneltitle">SSH Troubleshooting Access</span><span class="panelspacer"></span><span class="fitpill optimal">public-key login always preserved</span></div><div class="warningbox" style="margin:0 13px 12px"><b>Role policy:</b> Orchestrators allow administrator-configured SSH access. Enrolled Collaborators default to root key-only SSH; pending nodes retain setup access. A web-console Disable action is persistent and keeps that host key-only until explicitly re-enabled; Worker password access is a troubleshooting override. AIM OS never disables SSH public-key authentication through this control.</div><table class="plain-table"><thead><tr><th>Host</th><th>Role</th><th>Root/password SSH</th><th>Root key SSH</th><th>Action</th></tr></thead><tbody>${sshRows||`<tr><td colspan="5" class="muted">${esc(sshAccessData.error||'No SSH status is available.')}</td></tr>`}</tbody></table></div><div class="panel" style="margin-top:12px"><div class="panelhead"><span class="paneltitle">Recent Jobs</span></div><div class="joblist"><table class="plain-table"><thead><tr><th>Job / target</th><th>State</th><th>Owner</th><th>Message and diagnostics</th></tr></thead><tbody>${rows||'<tr><td colspan="4" class="muted">No jobs.</td></tr>'}</tbody></table></div></div>`;if(!root.querySelector('#newInterfaceKey'))root.innerHTML=html;else{let fresh=document.createElement('div');fresh.innerHTML=html;let oldCards=root.querySelectorAll('.boxgrid>.detailcard'),newCards=fresh.querySelectorAll('.boxgrid>.detailcard');for(let i=0;i<2;i++)oldCards[i].querySelector('.kv').innerHTML=newCards[i].querySelector('.kv').innerHTML;let oldTables=root.querySelectorAll(':scope > .panel tbody'),newTables=fresh.querySelectorAll(':scope > .panel tbody');for(let i=0;i<oldTables.length;i++)updateSettingsRows(oldTables[i],newTables[i].innerHTML)}await renderRoleSettings()}
async function setSshAccess(nodeRef,enabled){let verb=enabled?'enable root/password SSH':'disable password SSH and return to key-only';if(!confirm(`Really ${verb} on ${nodeRef}? Existing SSH key login will remain enabled.`))return;try{let r=await api(`/aim/v48/security/ssh/${encodeURIComponent(nodeRef)}`,{method:'POST',body:JSON.stringify({root_password_login:!!enabled})});let st=r.status||r;if(enabled&&!st.password_login_usable)toast(`SSH policy enabled on ${nodeRef}, but root does not currently have an unlocked local password. Key login remains available.`,true);else toast(`SSH access policy updated on ${nodeRef}. Public-key login remains enabled.`);await renderSettings()}catch(e){toast('SSH access change: '+e.message,true)}}
async function rotateInterfaceKey(){let a=document.getElementById('newInterfaceKey')?.value||'',b=document.getElementById('confirmInterfaceKey')?.value||'';if(a!==b){toast('API key confirmation does not match',true);return}if(a.length<16){toast('API key must be at least 16 characters',true);return}if(!confirm('Rotate the client API key? AIM-managed consumers will be updated/restarted and external clients must use the new key.'))return;try{let r=await api('/aim/v33/security/api-key',{method:'POST',body:JSON.stringify({api_key:a,confirm_api_key:b})});toast(`Client API key changed · fingerprint ${r.status?.fingerprint||r.fingerprint||''}`);document.getElementById('newInterfaceKey').value='';document.getElementById('confirmInterfaceKey').value='';renderSettings()}catch(e){toast('API-key rotation: '+e.message,true)}}
let extensionState=null,extensionDirty=false,cacheDirty=false;
let agentDirty=false;
async function renderAgents(){const root=document.getElementById('page-agents');if(!root.querySelector('#agentPrompt')){root.innerHTML=`<div class="panel"><div class="panelhead"><span class="paneltitle">Agent Workbench</span></div><div style="padding:16px"><p>Run a local model with shared Skills, MCP tools, durable memory and unrestricted root host access. Tasks use the authenticated AIM model broker and save execution evidence.</p><label>Model <input id="agentModel" placeholder="Exact active model ID" oninput="agentDirty=true"></label> <label>Maximum steps <input id="agentSteps" type="number" min="1" max="128" value="24"></label><p><textarea id="agentPrompt" rows="7" style="width:100%" placeholder="Describe the task and how to verify completion" oninput="agentDirty=true"></textarea></p><button class="primarybtn" onclick="runAgentTask()">Run task</button> <button class="secondarybtn" onclick="checkAgentCapabilities()">Check service access</button><pre id="agentCapabilities" style="white-space:pre-wrap"></pre><h3>Memory and run backups</h3><p>Backups include a consistent memory snapshot and completed run evidence. Active runs are excluded. Restore keeps the previous state for recovery and requires no active tasks.</p><input id="agentArchive" style="width:100%" placeholder="Absolute ZIP path on this appliance"><p><button class="secondarybtn" onclick="agentStorage('backup')">Create backup</button> <button class="secondarybtn" onclick="agentStorage('verify-backup')">Verify backup</button> <button class="secondarybtn" onclick="agentStorage('restore')">Restore backup</button></p><div id="agentStorageJobs"></div><h3>Recent runs</h3><div id="agentRuns"></div></div></div>`}try{const runs=await api('/aim/v57/agents/runs');const list=root.querySelector('#agentRuns');list.replaceChildren();for(const run of runs){const card=document.createElement('details'),summary=document.createElement('summary'),output=document.createElement('pre');summary.textContent=`${run.state} · ${run.model} · ${run.steps} steps · ${run.id}`;output.style.whiteSpace='pre-wrap';output.textContent=run.response||run.error||run.prompt;card.append(summary,output);if(['running','cancelling'].includes(run.state)){const cancel=document.createElement('button');cancel.className='secondarybtn';cancel.textContent=run.state==='cancelling'?'Cancelling…':'Cancel task';cancel.disabled=run.state==='cancelling';cancel.onclick=()=>cancelAgentRun(run.id);card.append(cancel)}list.append(card)}if(!runs.length)list.textContent='No tasks have run yet.'}catch(e){root.querySelector('#agentRuns').textContent=e.message}await renderAgentStorageJobs()}
async function runAgentTask(){try{const body={model:document.getElementById('agentModel').value.trim(),prompt:document.getElementById('agentPrompt').value,max_steps:Number(document.getElementById('agentSteps').value)};const result=await api('/aim/v56/extensions/actions/agent-run',{method:'POST',body:JSON.stringify(body)});toast(`Agent task queued · ${result.id}`);agentDirty=false}catch(e){toast(e.message,true)}}
async function renderAgentStorageJobs(){const root=document.getElementById('agentStorageJobs');if(!root)return;try{const jobs=await api('/aim/v58/agents/storage-jobs');root.replaceChildren();for(const job of jobs){const details=document.createElement('details'),summary=document.createElement('summary'),output=document.createElement('pre');summary.textContent=`${job.kind.replace('agent-storage.','')} · ${job.state} · ${job.id}`;output.style.whiteSpace='pre-wrap';output.textContent=job.error||JSON.stringify(job.result||{message:job.message},null,2);details.append(summary,output);root.append(details)}}catch(e){root.textContent=e.message}}
async function cancelAgentRun(id){try{await api(`/aim/v58/agents/runs/${encodeURIComponent(id)}/cancel`,{method:'POST',body:'{}'});toast('Cancellation requested');await renderAgents()}catch(e){toast(e.message,true)}}
async function agentStorage(action){try{const path=document.getElementById('agentArchive').value.trim();if(!path)throw Error('Enter an absolute ZIP path on the appliance');const body=action==='backup'?{destination:path}:{source:path};const result=await api('/aim/v58/agents/storage/'+action,{method:'POST',body:JSON.stringify(body)});toast(`${action} queued · ${result.id}`)}catch(e){toast(e.message,true)}}
async function checkAgentCapabilities(){try{const result=await api('/aim/v57/agents/capabilities');document.getElementById('agentCapabilities').textContent=JSON.stringify(result,null,2)}catch(e){toast(e.message,true)}}
async function renderExtensions(){let data=await api('/aim/v56/extensions');let root=document.getElementById('page-extensions');if(extensionDirty&&root.querySelector('#extensionSpec'))return;extensionState=data;root.innerHTML=`<div class="panel"><div class="panelhead"><span class="paneltitle">Shared MCP servers and Skills</span></div><div style="padding:16px"><p>Install the shared gateway once. Add HTTP or stdio servers, pin package versions, or create a starter server. All connected harnesses can retrieve shared Skills. This appliance uses the trusted full access root profile.</p>${data.registry_error?`<p class="bad">${esc(data.registry_error)}</p>`:''}<button class="primarybtn" onclick="extensionAction('install-gateway')">Install / repair gateway</button><p>Gateway: <code>${esc(data.gateway_url)}</code>. Credentials stay on the appliance.</p><label>ID <input id="extensionId" placeholder="my-server" oninput="extensionDirty=true"></label> <select id="extensionKind" onchange="extensionDirty=true;extensionTemplate()"><option value="servers">MCP server</option><option value="skills">Skill</option></select><select id="extensionTransport" onchange="extensionDirty=true;extensionTemplate()"><option value="http">HTTP</option><option value="stdio">stdio</option></select><textarea id="extensionSpec" rows="13" style="width:100%;margin-top:12px" oninput="extensionDirty=true"></textarea><p><button class="primarybtn" onclick="saveExtension()">Save definition</button> <button class="secondarybtn" onclick="extensionAction('install-server')">Install pinned package</button> <button class="secondarybtn" onclick="extensionAction('create-server')">Create starter server</button> <button class="secondarybtn" onclick="extensionAction('probe')">Test server</button></p><p>Skill ZIP: <input type="file" id="skillZip" accept=".zip" onchange="extensionDirty=true"> or put UTF-8 SKILL.md text in the JSON markdown field.</p><h3>Registered extensions</h3><div id="extensionsList"></div><h3>Connect harnesses</h3><p><select id="harness"><option value="openclaw">OpenClaw</option><option value="hermes">Hermes</option><option value="open-webui">Open WebUI</option><option value="librechat">LibreChat</option></select> <button class="secondarybtn" onclick="exportHarness()">Show configuration</button> <button class="secondarybtn" onclick="extensionAction('apply-harness')">Apply to native agent</button></p><p>Open WebUI and LibreChat use the exported configuration in their native settings. Containers require a reachable gateway address; loopback is available to native applications.</p><pre id="harnessExport" style="white-space:pre-wrap"></pre><h3>Credential references</h3><p>Use env_refs or header_env in server definitions. Store a credential here without putting it in the registry.</p><input id="secretName" placeholder="MY_SERVICE_TOKEN"><input id="secretValue" type="password" autocomplete="new-password"><button class="secondarybtn" onclick="extensionAction('set-secret')">Store credential</button></div></div>`;extensionTemplate();let list=root.querySelector('#extensionsList');for(let kind of ['servers','skills'])for(let [id,row] of Object.entries(data[kind]||{})){let line=document.createElement('p');line.textContent=`${kind}: ${id} · ${row.enabled?'enabled':'disabled'}`;let edit=document.createElement('button');edit.textContent='Edit';edit.className='secondarybtn';edit.onclick=()=>editExtension(kind,id);let button=document.createElement('button');button.textContent='Remove';button.className='dangerbtn';button.onclick=()=>deleteExtension(kind,id);line.append(' ',edit,' ',button);list.append(line)}}
function extensionTemplate(){let kind=document.getElementById('extensionKind').value,transport=document.getElementById('extensionTransport').value;document.getElementById('extensionSpec').value=JSON.stringify(kind==='skills'?{name:'Shared instructions',markdown:'# Shared Skill\n\nDescribe when and how to use this Skill.',enabled:true}:transport==='http'?{transport:'http',url:'http://127.0.0.1:19000/mcp',header_env:{},enabled:true}:{transport:'stdio',command:'/opt/aim-os/extensions/gateway-venv/bin/python',args:['/opt/aim-os/extensions/servers/my-server/server.py'],env_refs:{},enabled:true},null,2)}
async function editExtension(kind,id){try{let row=extensionState[kind][id],spec=kind==='skills'?await api(`/aim/v56/extensions/skills/${encodeURIComponent(id)}/files`):JSON.parse(JSON.stringify(row));document.getElementById('extensionId').value=id;document.getElementById('extensionKind').value=kind;document.getElementById('extensionTransport').value=spec.transport||'http';document.getElementById('extensionSpec').value=JSON.stringify(spec,null,2);extensionDirty=true;document.getElementById('skillZip').value=''}catch(e){toast(e.message,true)}}
async function saveExtension(){try{let id=document.getElementById('extensionId').value.trim(),kind=document.getElementById('extensionKind').value,body=JSON.parse(document.getElementById('extensionSpec').value);body.expected_revision=extensionState.revision;let file=document.getElementById('skillZip').files[0];if(kind==='skills'&&file){if(file.size>4194304)throw Error('Skill ZIP limit is 4 MiB');let bytes=new Uint8Array(await file.arrayBuffer()),str='';for(let start=0;start<bytes.length;start+=32768)str+=String.fromCharCode(...bytes.subarray(start,start+32768));body.zip_base64=btoa(str)}await api(`/aim/v56/extensions/${kind}/${encodeURIComponent(id)}`,{method:'PUT',body:JSON.stringify(body)});extensionDirty=false;toast('Extension saved');await renderExtensions()}catch(e){toast(e.message,true)}}
async function deleteExtension(kind,id){if(!confirm(`Remove ${id} from the shared registry?`))return;try{await api(`/aim/v56/extensions/${kind}/${encodeURIComponent(id)}?expected_revision=${extensionState.revision}`,{method:'DELETE'});extensionDirty=false;await renderExtensions()}catch(e){toast(e.message,true)}}
async function extensionAction(action){try{let body={};if(!['install-gateway','apply-harness','set-secret'].includes(action)){body=JSON.parse(document.getElementById('extensionSpec').value);body.id=document.getElementById('extensionId').value.trim()}if(action==='apply-harness')body={harness:document.getElementById('harness').value};if(action==='set-secret'){body={name:document.getElementById('secretName').value.trim(),value:document.getElementById('secretValue').value};document.getElementById('secretValue').value=''}let r=await api('/aim/v56/extensions/actions/'+action,{method:'POST',body:JSON.stringify(body)});toast(`${action} queued · ${r.id}`)}catch(e){toast(e.message,true)}}
async function exportHarness(){try{document.getElementById('harnessExport').textContent=JSON.stringify(await api('/aim/v56/extensions/export/'+document.getElementById('harness').value),null,2)}catch(e){toast(e.message,true)}}
async function renderCache(){let data=await api('/aim/v56/cache'),root=document.getElementById('page-cache');if(cacheDirty&&root.querySelector('#kvPath'))return;root.innerHTML=`<div class="panel"><div class="panelhead"><span class="paneltitle">Coordinator prompt / KV snapshot cache</span></div><div style="padding:16px"><p>Saved snapshots may reduce repeated prompt processing. Active KV memory remains on the execution worker. Reuse requires the same model, runtime, context and worker topology; unsupported restores fall back to normal processing. Benchmark your model before enabling.</p><label><input id="kvEnabled" type="checkbox" ${data.enabled?'checked':''} onchange="cacheDirty=true"> Enable saved-slot cache</label><p><label>Storage path <input id="kvPath" style="width:70%" value="${esc(data.path)}" oninput="cacheDirty=true"></label></p><p><button class="secondarybtn" onclick="loadCacheDrives()">List mounted drives</button> <select id="kvDrive" onchange="selectCacheDrive()"><option value="">Choose a mounted drive</option></select></p><p><label>Quota (GiB) <input id="kvQuota" type="number" min="0.0625" step="0.25" value="${data.max_bytes/1073741824}" oninput="cacheDirty=true"></label> <label>Retention (hours) <input id="kvHours" type="number" min="1" max="720" value="${data.ttl_seconds/3600}" oninput="cacheDirty=true"></label></p><p><label>Keep a single-worker model warm (seconds, 0 disables) <input id="kvWarm" type="number" min="0" max="300" value="${data.warm_idle_seconds||0}" oninput="cacheDirty=true"></label></p><p><button class="primarybtn" onclick="saveCache()">Apply cache settings</button> <button class="dangerbtn" onclick="purgeCache()">Clear saved snapshots</button></p><p>Storage ${data.storage_ready?'ready':'unavailable'} · ${esc(fmtBytes(data.bytes))} in ${data.entries} snapshots · free ${esc(data.free_bytes==null?'unavailable':fmtBytes(data.free_bytes))}</p><pre>${esc(JSON.stringify(data.stats,null,2))}</pre><p>Use a dedicated subdirectory on a local SSD. Disabling preserves snapshots until you clear them; a path change leaves the old directory intact.</p></div></div>`}
async function loadCacheDrives(){try{let result=await api('/aim/v56/cache/drives'),select=document.getElementById('kvDrive');select.replaceChildren(new Option('Choose a mounted drive',''));function add(d){for(let p of d.mountpoints||[])if(p&&p.startsWith('/')&&!['/boot','/boot/efi'].includes(p))select.add(new Option(`${d.name} · ${d.size} · ${p}`,p));for(let child of d.children||[])add(child)}for(let d of result.blockdevices||[])add(d)}catch(e){toast(e.message,true)}}
function selectCacheDrive(){let p=document.getElementById('kvDrive').value;if(p){document.getElementById('kvPath').value=(p==='/'?'/var/cache/aim-os':p)+'/aim-kv-cache';cacheDirty=true}}
async function saveCache(){try{let body={enabled:document.getElementById('kvEnabled').checked,path:document.getElementById('kvPath').value.trim(),max_bytes:Math.round(Number(document.getElementById('kvQuota').value)*1073741824),ttl_seconds:Math.round(Number(document.getElementById('kvHours').value)*3600),warm_idle_seconds:Number(document.getElementById('kvWarm').value)};await api('/aim/v56/cache',{method:'PUT',body:JSON.stringify(body)});cacheDirty=false;toast('Cache settings applied');await renderCache()}catch(e){toast(e.message,true)}}
async function purgeCache(){if(!confirm('Clear saved coordinator snapshots?'))return;try{await api('/aim/v56/cache/purge',{method:'POST',body:'{}'});cacheDirty=false;await renderCache()}catch(e){toast(e.message,true)}}

async function renderCurrent(){if(current==='agents')return renderAgents();if(current==='extensions')return renderExtensions();if(current==='cache')return renderCache();if(current==='overview')return renderOverview();if(current==='cluster')return renderCluster();if(current==='hardware')return renderHardware();if(current==='updates')return renderUpdates();if(current==='runtimes')return renderRuntimes();if(current==='apps')return renderApps();if(current==='models')return renderModels();if(current==='network')return renderNetwork();if(current==='automation')return renderAutomation();if(current==='security')return renderSecurity();if(current==='settings')return renderSettings()}

function startRefreshTimer(){if(!refreshTimer&&!powerPending)refreshTimer=setInterval(()=>{if(!document.hidden)refreshAll(false)},5000)}
async function systemPower(action){if(powerPending||!['restart','shutdown'].includes(action))return;if(!confirm(`${action==='restart'?'Restart':'Shut down'} this Orchestrator? The Control Center and hosted apps will disconnect. Active jobs must finish first.`))return;let buttons=['systemRestart','systemShutdown'].map(id=>document.getElementById(id)).filter(Boolean);buttons.forEach(b=>b.disabled=true);try{let result=await api('/aim/v63/system/power/'+action,{method:'POST',body:JSON.stringify({confirmation:action.toUpperCase()})});if(!result.accepted)throw Error('Power request was not accepted');powerPending=true;clearInterval(refreshTimer);refreshTimer=null;document.getElementById('powerStatus').textContent=action==='restart'?'Restart scheduled. Reopen this address after the system starts.':'Shutdown scheduled. The system will power off shortly.'}catch(e){buttons.forEach(b=>b.disabled=false);document.getElementById('powerStatus').textContent=e.message;toast(e.message,true)}}

async function refreshAll(initial=false){if(refreshBusy||powerPending||!key)return;refreshBusy=true;try{snapshot=await api('/aim/v05/overview');updateChrome();if(!initial&&!(current==='network'&&networkDirty))await renderCurrent()}catch(e){if(e.message.includes('403'))document.getElementById('login').classList.remove('hidden');else toast('Background sync: '+e.message,true)}finally{refreshBusy=false}}
async function boot(){selectNavigation(current);let meta=NAV.find(x=>x[0]===current);document.getElementById('pageTitle').textContent=meta[2];document.getElementById('pageSub').textContent=meta[3];await loadBootstrapState();if(bootstrapState.pending){key='';sessionStorage.removeItem('aimKey');document.getElementById('login').classList.remove('hidden');return}if(!key){document.getElementById('login').classList.remove('hidden');return}try{snapshot=await api('/aim/v05/overview');document.getElementById('login').classList.add('hidden');updateChrome();showPage(current);startRefreshTimer()}catch(e){key='';sessionStorage.removeItem('aimKey');document.getElementById('login').classList.remove('hidden')}}
document.getElementById('keyInput').addEventListener('keydown',e=>{if(e.key==='Enter')login()});document.addEventListener('visibilitychange',()=>{if(!document.hidden)refreshAll(false)});boot();
</script>
</body>
</html>
'''


def install_control_plane_v05(app) -> None:
    install_role_api(app)
    from .system_power_v63 import install_api as install_power_api
    install_power_api(app,_require_admin)
    if getattr(app.state, 'aim_v05_control_installed', False):
        return
    app.state.aim_v05_control_installed = True
    from .bootstrap_guard_v64 import install_bootstrap_guard
    install_bootstrap_guard(app)
    app.state.autopilot_v05 = AutopilotStore()
    app.state.autopilot_task_v05 = None
    app.state.telemetry_v05 = TelemetryStore()
    app.state.central_services_v05 = CentralServices(app.state.telemetry_v05, app.state.autopilot_v05)


    @app.get('/aim/v53/bootstrap/status')
    async def v53_admin_bootstrap_status():
        try:
            proc = await asyncio.to_thread(run_helper, ['security','admin-bootstrap-status'], timeout=15)
            return _parse_helper_json(proc, 'Administrator bootstrap status')
        except Exception:
            # Generic/non-ISO deployments do not require the first-run bootstrap
            # contract. Do not expose filesystem details in the unauthenticated path.
            return {'schema':'aim-os-admin-bootstrap-v53','pending':False,'completed':False,'requires_key_change':False,'reauthentication_required_after_change':True}

    @app.post('/aim/v53/bootstrap/verify')
    async def v53_admin_bootstrap_verify(request: Request):
        supplied = _bearer(request) or ''
        if not supplied:
            raise HTTPException(403, 'Temporary administrator key required')
        proc = await asyncio.to_thread(
            run_helper, ['security','admin-bootstrap-verify'],
            stdin_text=json.dumps({'bootstrap_key': supplied}, separators=(',', ':')), timeout=15,
        )
        result = _parse_helper_json(proc, 'Administrator bootstrap verification')
        if not result.get('pending') or not result.get('valid'):
            raise HTTPException(403, 'Temporary administrator key is invalid or has already been retired')
        return {'schema':'aim-os-admin-bootstrap-v53','valid':True,'force_change':True,'reauthenticate_after_change':True}

    @app.post('/aim/v53/bootstrap/complete')
    async def v53_admin_bootstrap_complete(request: Request):
        supplied = _bearer(request) or ''
        if not supplied:
            raise HTTPException(403, 'Temporary administrator key required')
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400, 'Administrator bootstrap payload must be an object')
        new_key = str(body.get('admin_key') or '')
        confirm = str(body.get('confirm_admin_key') or '')
        if new_key != confirm:
            raise HTTPException(400, 'Administrator-key confirmation does not match')
        if not re.fullmatch(r'[A-Za-z0-9._~+=:@%/\-]{16,512}', new_key) or new_key.startswith('aim-bootstrap-'):
            raise HTTPException(400, 'Administrator key must be 16-512 URL/environment-safe characters and cannot use the temporary bootstrap-key format')
        proc = await asyncio.to_thread(
            run_helper, ['security','admin-bootstrap-complete'],
            stdin_text=json.dumps({'bootstrap_key': supplied, 'admin_key': new_key}, separators=(',', ':')), timeout=30,
        )
        result = _parse_helper_json(proc, 'Administrator bootstrap completion')
        security = getattr(app.state, 'security', None)
        if security is None or not hasattr(security, 'data'):
            raise HTTPException(500, 'Administrator security state is unavailable after key replacement')
        security.data['admin_key_hash'] = hashlib.sha256(new_key.encode('utf-8')).hexdigest()
        # Do not persist from the unprivileged process: the root helper already
        # committed the security state atomically. This updates live verification
        # immediately so the retired credential cannot remain active in memory.
        return result
    install_cluster_fabric_v06(app)
    install_commercial_fabric_v08(app)
    from .extensions_v56 import install_extensions
    from .cache_v56 import install_coordinator_cache
    install_extensions(app);install_coordinator_cache(app)

    @app.get('/ControlAIM', include_in_schema=False)
    @app.get('/controlaim', include_in_schema=False)
    @app.get('/Control', include_in_schema=False)
    @app.get('/aim/ControlAIM', include_in_schema=False)
    @app.get('/aim/Control', include_in_schema=False)
    async def v45_control_center_alias():
        return RedirectResponse(url='/control', status_code=308)

    @app.get('/control', response_class=HTMLResponse)
    @app.get('/aim/control', response_class=HTMLResponse)
    async def v05_control_center():
        return HTMLResponse(CONTROL_HTML)

    @app.get('/aim/v05/overview')
    async def v05_overview(request: Request):
        _require_admin(app, request)
        # Overview drives the Control Center background heartbeat. Keep transport and
        # authentication failures hard, but isolate observational collector failures so
        # one optional runtime/app/status probe cannot make a healthy coordinator look
        # disconnected.
        probe_errors: dict[str, dict[str, str]] = {}
        workers = _normalize_probe_type('workers', await _safe_async_probe('workers', lambda: _worker_compute_inventory(app), [], probe_errors), list, [], probe_errors)
        models = _normalize_probe_type('models', await _safe_async_probe('models', all_models, [], probe_errors), list, [], probe_errors)
        apps = _normalize_probe_type('apps', _safe_sync_probe('apps', app_list, [], probe_errors), list, [], probe_errors)
        experiences = _normalize_probe_type('interfaces_agents', _safe_sync_probe('interfaces_agents', interface_agent_status, [], probe_errors), list, [], probe_errors)
        telemetry = _normalize_probe_type('telemetry', _safe_sync_probe('telemetry', app.state.telemetry_v05.snapshot, {}, probe_errors), dict, {}, probe_errors)
        llama_metrics = _normalize_probe_type('llama_metrics', await _safe_async_probe('llama_metrics', _llama_live_metrics, {}, probe_errors), dict, {}, probe_errors)
        cluster = _normalize_probe_type('cluster', _safe_sync_probe('cluster', lambda: app.state.cluster_v06.snapshot(), {}, probe_errors), dict, {}, probe_errors) if getattr(app.state,'cluster_v06',None) else {}
        cluster_mode = str(cluster.get('mode') or os.getenv('AIM_OS_MODE', 'solo')).strip().lower() or 'solo'
        telemetry['llama_cpp'] = llama_metrics
        telemetry['fabric'] = _normalize_probe_type('fabric_summary', _safe_sync_probe('fabric_summary', lambda: _fabric_summary(workers, telemetry, llama_metrics, cluster_mode), {}, probe_errors), dict, {}, probe_errors)
        runtimes = _normalize_probe_type('runtimes', _safe_sync_probe('runtimes', runtime_status, [], probe_errors), list, [], probe_errors)
        healthy_workers = sum(1 for n in workers if isinstance(n, dict) and n.get('healthy'))
        return {
            'version': V05_VERSION, 'deployment': os.getenv('AIM_OS_DEPLOYMENT', 'linux'),
            'architecture': 'commercial-symbiotic-secure-stack-fabric',
            'status': 'degraded' if probe_errors else 'ok', 'degraded': bool(probe_errors), 'probe_errors': probe_errors,
            'worker_count': len(workers), 'healthy_workers': healthy_workers,
            'total_nodes': len(workers) + 1, 'healthy_nodes': healthy_workers + 1,
            'model_count': len(models), 'app_count': len(apps), 'experience_count': sum(1 for x in experiences if isinstance(x, dict) and x.get('installed')), 'workers': workers, 'nodes': workers,
            'coordinator': {
                'role': 'solo' if cluster_mode == 'solo' else 'coordinator', 'plane': 'control-storage', 'healthy': True, 'degraded': bool(probe_errors),
                'model_store': '/var/lib/aim-os/models', 'app_store': '/var/lib/aim-os/apps',
                'storage': _coordinator_storage_snapshot(),
                'runtimes': runtimes, 'interfaces_agents': experiences,
            },
            'autopilot': {'enabled': app.state.autopilot_v05.config.get('enabled'), 'last_run': app.state.autopilot_v05.last_run},
            'telemetry': telemetry,
            'cluster': cluster,
            'invariant': 'Cluster mode: coordinator is broker/storage only; inference executes exclusively on approved online workers. Solo mode may execute locally because coordinator and worker are the same unit.',
        }

    @app.get('/aim/v32/launchers')
    async def v32_launchers(request: Request):
        _require_admin(app, request)
        items = _launcher_status(app)
        return {
            'items': items,
            'available': [x for x in items if x.get('available')],
            'policy': 'Only installed, configured, running, healthy and private-addressable experiences are launchable.',
            'opens_in_new_tab': True,
        }

    @app.get('/aim/v32/network')
    async def v32_network(request: Request):
        _require_admin(app, request)
        coordinator = await asyncio.to_thread(_local_network_status)
        coordinator.update({'node_ref': 'coordinator', 'name': socket.gethostname(), 'plane': 'control-storage', 'reachable': True})
        nodes: list[dict[str, Any]] = [coordinator]
        workers = _nodes(app)

        async def read_worker(node: dict[str, Any]) -> dict[str, Any]:
            ref = str(node.get('node_id') or node.get('name') or '')
            try:
                status = await _node_request(app, node, 'GET', '/aim/v32/node/network', timeout=8)
                if not isinstance(status, dict):
                    status = {'detail': 'worker returned an invalid network status payload'}
                status.update({
                    'node_ref': ref,
                    'name': str(node.get('name') or ref),
                    'plane': 'compute',
                    'reachable': True,
                    'fabric_endpoint': node.get('fabric_endpoint') or node.get('agent_url'),
                })
                return status
            except Exception as exc:
                return {
                    'node_ref': ref,
                    'name': str(node.get('name') or ref),
                    'role': 'worker',
                    'plane': 'compute',
                    'reachable': False,
                    'apply_supported': False,
                    'interfaces': [],
                    'dns': [],
                    'error': str(exc),
                }

        if workers:
            nodes.extend(await asyncio.gather(*(read_worker(node) for node in workers)))
        return {
            'items': nodes,
            'mode': (app.state.cluster_v06.snapshot().get('mode') if getattr(app.state, 'cluster_v06', None) else os.getenv('AIM_OS_MODE', 'solo')),
            'transactional': True,
            'rollback_seconds': 90,
            'safety': 'Network changes stage a node-local rollback timer. Commit only after the node is reachable on its intended address.',
        }

    @app.post('/aim/v32/network/{node_ref}/apply')
    async def v32_network_apply(node_ref: str, request: Request):
        _require_admin(app, request)
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400, 'Network profile must be a JSON object')
        if node_ref in {'coordinator', 'local', socket.gethostname()}:
            proc = await asyncio.to_thread(run_helper, ['network', 'apply'], stdin_text=json.dumps(body, separators=(',', ':')), timeout=45)
            return _parse_helper_json(proc, 'network apply')
        node = _approved_node_by_ref(app, node_ref)
        return await _node_request(app, node, 'POST', '/aim/v32/node/network/apply', body, timeout=45)

    @app.post('/aim/v32/network/{node_ref}/commit/{transaction_id}')
    async def v32_network_commit(node_ref: str, transaction_id: str, request: Request):
        _require_admin(app, request)
        if not re.fullmatch(r'[0-9a-f]{16}', transaction_id):
            raise HTTPException(400, 'Invalid network transaction id')
        if node_ref in {'coordinator', 'local', socket.gethostname()}:
            proc = await asyncio.to_thread(run_helper, ['network', 'commit', transaction_id], timeout=15)
            return _parse_helper_json(proc, 'network commit')
        node = _approved_node_by_ref(app, node_ref)
        return await _node_request(app, node, 'POST', f'/aim/v32/node/network/commit/{transaction_id}', {}, timeout=15)

    @app.post('/aim/v32/network/{node_ref}/rollback/{transaction_id}')
    async def v32_network_rollback(node_ref: str, transaction_id: str, request: Request):
        _require_admin(app, request)
        if not re.fullmatch(r'[0-9a-f]{16}', transaction_id):
            raise HTTPException(400, 'Invalid network transaction id')
        if node_ref in {'coordinator', 'local', socket.gethostname()}:
            proc = await asyncio.to_thread(run_helper, ['network', 'rollback', transaction_id], timeout=30)
            return _parse_helper_json(proc, 'network rollback')
        node = _approved_node_by_ref(app, node_ref)
        return await _node_request(app, node, 'POST', f'/aim/v32/node/network/rollback/{transaction_id}', {}, timeout=30)

    @app.get('/aim/v32/models/discover')
    async def v32_models_discover(request: Request, search: str = '', category: str = 'all', limit: int = 12, runtime: str = 'llama_cpp', compute: str = 'any', gguf_only: bool = True):
        _require_admin(app, request)
        runtime = str(runtime or 'llama_cpp').strip().lower()
        compute = str(compute or 'any').strip().lower()
        if compute not in {'any', 'cpu', 'gpu'}:
            raise HTTPException(400, 'compute must be any, cpu or gpu')
        if runtime == 'ollama':
            return await _discover_ollama_models(app, search=search, category=category, limit=limit, compute=compute)
        if runtime != 'llama_cpp':
            raise HTTPException(400, 'runtime must be llama_cpp or ollama')
        data = await _discover_gguf_models(app, search=search, category=category, limit=limit, compute=compute, gguf_only=gguf_only)
        data['runtime'] = 'llama_cpp'
        return data

    @app.get('/aim/v32/optimization')
    async def v32_optimization(request: Request):
        _require_admin(app, request)
        return await _optimization_snapshot(app)

    @app.post('/aim/v32/models/optimize')
    async def v32_models_optimize(request: Request):
        _require_admin(app, request)
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400, 'Optimization payload must be an object')
        runtime = str(body.get('runtime') or 'llama_cpp').strip().lower()
        repo = str(body.get('repo') or '').strip()
        category = _normalize_model_category(body.get('category') or 'all')
        compute = str(body.get('compute') or 'any').strip().lower()
        quant = str(body.get('quant') or '').strip()
        gguf_only = bool(body.get('gguf_only', True))
        apply = bool(body.get('apply'))
        if runtime not in {'llama_cpp','ollama'}:
            raise HTTPException(400, 'runtime must be llama_cpp or ollama')
        if compute not in {'any','cpu','gpu'}:
            raise HTTPException(400, 'compute must be any, cpu or gpu')
        if runtime == 'llama_cpp' and repo and not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo):
            raise HTTPException(400, 'Invalid Hugging Face repository')
        if runtime == 'ollama' and repo and not re.fullmatch(r'[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)?(?::[A-Za-z0-9_.-]+)?', repo):
            raise HTTPException(400, 'Invalid Ollama model name')
        found = await (_discover_ollama_models(app, search=repo, category=category, limit=18, compute=compute) if runtime == 'ollama' else _discover_gguf_models(app, search=repo, category=category, limit=18, compute=compute, gguf_only=gguf_only))
        items = [x for x in found.get('items', []) if isinstance(x, dict)]
        if repo:
            exact = [x for x in items if str(x.get('repo') or x.get('model') or '').lower() == repo.lower()]
            if not exact:
                raise HTTPException(409, f'{repo} is not a currently compatible {runtime} model for this compute fabric')
            items = exact
        if not items:
            raise HTTPException(409, f'No {runtime} model matching the requested criteria currently fits the healthy AIM OS compute fabric.')
        chosen = items[0]
        if runtime == 'llama_cpp':
            chosen_quant = (quant or str(chosen.get('recommended_quant') or '')).upper()
            allowed = {str(x.get('quant') or '').upper() for x in chosen.get('available_quants', []) if isinstance(x, dict)}
            if chosen_quant not in allowed:
                raise HTTPException(409, f'{chosen_quant or "Requested quant"} is not a currently compatible quant for this cluster')
            source = f"{chosen['repo']}:{chosen_quant}"
        else:
            # Ollama tags already identify the exact variant/quantization. If the UI
            # offers a variant-specific available_quants entry, prefer its model name.
            source = str(chosen.get('model') or chosen.get('repo') or '')
            chosen_quant = str(quant or chosen.get('recommended_quant') or 'registry-default')
            if quant:
                match = next((x for x in chosen.get('available_quants', []) if str(x.get('quant') or '').lower() == quant.lower()), None)
                if not match:
                    raise HTTPException(409, f'{quant} is not a currently compatible Ollama quant/tag for this cluster')
                if match.get('model'):
                    source = str(match.get('model'))
        plan = {
            'source': source, 'repo': chosen.get('repo'), 'runtime': runtime, 'quant': chosen_quant,
            'compatibility': chosen.get('compatibility'), 'fit_mode': chosen.get('fit_mode'),
            'estimated_tps': chosen.get('estimated_tps'), 'headroom_percent': chosen.get('headroom_percent'),
            'compute_filter': compute, 'compute_profile': chosen.get('compute_profile'),
            'context_policy': 'runtime-authoritative-auto-fit; no AIM OS token ceiling',
            'scheduling': 'capacity-and-load-aware secure worker fabric', 'raw_rpc': 'disabled-by-policy',
            'execution_engine': chosen.get('execution_engine') or ('llama.cpp-worker' if runtime == 'llama_cpp' else 'ollama-native'),
            'applied': False,
        }
        if not apply:
            return {'plan': plan, 'model': chosen, 'optimization': await _optimization_snapshot(app)}
        desired = list(app.state.autopilot_v05.config.get('desired_models') or [])
        if source not in desired:
            desired.append(source)
        app.state.autopilot_v05.update({'enabled': True, 'model_runtime': runtime, 'desired_models': desired, 'predictive_cache': True})
        job = app.state.central_services_v05.model_pull(source, runtime)
        plan['applied'] = True; plan['job_id'] = job.get('id')
        return {'plan': plan, 'model': chosen, 'job': job, 'optimization': await _optimization_snapshot(app)}

    @app.get('/aim/v33/security/api-key')
    async def v33_api_key_status(request: Request):
        _require_admin(app, request)
        return _interface_key_status()

    @app.post('/aim/v33/security/api-key')
    async def v33_api_key_rotate(request: Request):
        _require_admin(app, request)
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400, 'API-key rotation payload must be an object')
        key = str(body.get('api_key') or '')
        confirm = str(body.get('confirm_api_key') or '')
        if key != confirm:
            raise HTTPException(400, 'API-key confirmation does not match')
        if not re.fullmatch(r'[A-Za-z0-9._~+=:@%/\-]{16,512}', key):
            raise HTTPException(400, 'Custom API key must be 16-512 URL/environment-safe characters (letters, numbers, . _ ~ + = : @ % / -)')
        proc = await asyncio.to_thread(run_helper, ['security','rotate-interface-key'], stdin_text=json.dumps({'api_key': key}, separators=(',', ':')), timeout=120)
        result = _parse_helper_json(proc, 'API-key rotation')
        result['status'] = _interface_key_status()
        return result

    @app.get('/aim/v48/security/ssh')
    async def v48_ssh_status(request: Request):
        _require_admin(app, request)
        items: list[dict[str, Any]] = []
        try:
            proc = await asyncio.to_thread(run_helper, ['security','ssh-status'], timeout=15)
            status = _parse_helper_json(proc, 'SSH status')
            items.append({'node_ref':'coordinator','name':socket.gethostname(),'role':str(status.get('role') or 'coordinator'),'reachable':True,'status':status})
        except Exception as exc:
            items.append({'node_ref':'coordinator','name':socket.gethostname(),'role':'coordinator','reachable':False,'status':{},'error':str(exc)})
        nodes = _nodes(app)
        async def read_worker(node: dict[str, Any]) -> dict[str, Any]:
            ref = str(node.get('node_id') or node.get('name') or '')
            try:
                status = await _node_request(app, node, 'GET', '/aim/v48/node/security/ssh', timeout=8)
                return {'node_ref':ref,'name':str(node.get('name') or ref),'role':'worker','reachable':True,'status':status}
            except Exception as exc:
                return {'node_ref':ref,'name':str(node.get('name') or ref),'role':'worker','reachable':False,'status':{},'error':str(exc)}
        if nodes:
            items.extend(await asyncio.gather(*(read_worker(n) for n in nodes)))
        return {'schema':'aim-os-ssh-access-cluster-v52','items':items,'public_key_login_invariant':True,'solo_default_root_password_login':True,'coordinator_default_root_password_login':True,'worker_default_root_password_login':False,'web_disable_persistent':True}

    @app.post('/aim/v48/security/ssh/{node_ref}')
    async def v48_ssh_set(node_ref: str, request: Request):
        _require_admin(app, request)
        body = await request.json()
        if not isinstance(body, dict) or not isinstance(body.get('root_password_login'), bool):
            raise HTTPException(400, 'root_password_login must be a boolean')
        enabled = bool(body['root_password_login'])
        if node_ref in {'coordinator','local',socket.gethostname()}:
            proc = await asyncio.to_thread(run_helper, ['security','ssh-root-password','enable' if enabled else 'disable'], timeout=25)
            status = _parse_helper_json(proc, 'SSH policy change')
        else:
            node = _approved_node_by_ref(app, node_ref)
            status = await _node_request(app, node, 'POST', '/aim/v48/node/security/ssh', {'root_password_login':enabled}, timeout=25)
        return {'changed':True,'node_ref':node_ref,'status':status,'public_key_login_preserved':bool(status.get('root_key_login_enabled'))}

    @app.get('/aim/v05/telemetry')
    async def v05_telemetry(request: Request):
        _require_admin(app, request)
        workers = await _worker_compute_inventory(app)
        telemetry = app.state.telemetry_v05.snapshot()
        llama_metrics = await _llama_live_metrics()
        cluster = app.state.cluster_v06.snapshot() if getattr(app.state, 'cluster_v06', None) else {}
        cluster_mode = str(cluster.get('mode') or os.getenv('AIM_OS_MODE', 'solo')).strip().lower() or 'solo'
        telemetry['llama_cpp'] = llama_metrics
        telemetry['fabric'] = _fabric_summary(workers, telemetry, llama_metrics, cluster_mode)
        telemetry['workers'] = workers
        return telemetry

    @app.get('/aim/v05/catalog')
    async def v05_catalog(request: Request):
        _require_admin(app, request)
        return {'runtimes': RUNTIME_CATALOG, 'interfaces_agents': INTERFACE_AGENT_CATALOG, 'apps': APP_CATALOG, 'ownership': 'coordinator'}

    @app.get('/aim/v41/hardware')
    async def v41_hardware(request: Request):
        _require_admin(app, request)
        items: list[dict[str, Any]] = []
        try:
            local_proc = await asyncio.to_thread(run_helper, ['hardware','status'], timeout=20)
            local_hw = _parse_helper_json(local_proc, 'hardware status')
            items.append({'node_ref':'coordinator','name':socket.gethostname(),'role':'coordinator','reachable':True,'hardware':local_hw})
        except Exception as exc:
            items.append({'node_ref':'coordinator','name':socket.gethostname(),'role':'coordinator','reachable':False,'hardware':{},'error':str(exc)})
        nodes = _nodes(app)
        async def read_one(node: dict[str, Any]) -> dict[str, Any]:
            ref = str(node.get('node_id') or node.get('name') or '')
            try:
                hw = await _node_request(app,node,'GET','/aim/v41/node/hardware',timeout=6)
                return {'node_ref':ref,'name':str(node.get('name') or ref),'role':'worker','reachable':True,'hardware':hw}
            except Exception as exc:
                return {'node_ref':ref,'name':str(node.get('name') or ref),'role':'worker','reachable':False,'hardware':{},'error':str(exc)}
        if nodes:
            items.extend(await asyncio.gather(*(read_one(n) for n in nodes)))
        return {'schema':'aim-hardware-enablement-v41','items':items,'plane':'maintenance','retry_seconds':180,'blocks_aim_os':False}

    @app.post('/aim/v41/hardware/{node_ref}/{action}')
    async def v41_hardware_action(node_ref: str, action: str, request: Request):
        _require_admin(app, request)
        action = action.strip().lower()
        if action not in {'retry','rescan','pause','resume'}:
            raise HTTPException(400,'hardware action must be retry, rescan, pause, or resume')
        if node_ref in {'coordinator','local',socket.gethostname()}:
            proc = await asyncio.to_thread(run_helper,['hardware',action],timeout=25)
            return _parse_helper_json(proc, f'hardware {action}')
        return await _node_request(app,_node_by_ref(app,node_ref),'POST',f'/aim/v41/node/hardware/{action}',{},timeout=10)

    @app.get('/aim/v55/system-updates')
    async def v55_system_updates(request: Request):
        _require_admin(app, request)
        local = system_update_status()
        local_role = str(local.get('role') or 'solo')
        items: list[dict[str, Any]] = [{
            'node_ref': 'coordinator', 'name': socket.gethostname(),
            'role': local_role, 'reachable': True, 'status': local,
        }]
        nodes = _nodes(app)
        async def read_one(node: dict[str, Any]) -> dict[str, Any]:
            ref = str(node.get('node_id') or node.get('name') or '')
            try:
                status = await _node_request(app, node, 'GET', '/aim/v55/node/system-updates', timeout=8)
                return {'node_ref': ref, 'name': str(node.get('name') or ref), 'role': 'worker', 'reachable': True, 'status': status}
            except Exception as exc:
                return {'node_ref': ref, 'name': str(node.get('name') or ref), 'role': 'worker', 'reachable': False, 'status': {}, 'error': str(exc)}
        if nodes:
            items.extend(await asyncio.gather(*(read_one(node) for node in nodes)))
        return {
            'schema': 'aim-os-system-updates-cluster-v55', 'items': items,
            'automatic_check_interval_seconds': 21600,
            'installs_automatically': False, 'reboots_automatically': False,
        }

    @app.post('/aim/v55/system-updates/{node_ref}/{action}')
    async def v55_system_updates_action(node_ref: str, action: str, request: Request):
        _require_admin(app, request)
        action = str(action or '').strip().lower()
        if action not in {'check', 'install'}:
            raise HTTPException(400, 'System update action must be check or install')
        if node_ref in {'coordinator', 'local', socket.gethostname()}:
            return app.state.central_services_v05.system_update_action(action)
        node = _approved_node_by_ref(app, node_ref)
        return await _node_request(app, node, 'POST', f'/aim/v55/node/system-updates/{action}', {}, timeout=12)

    @app.get('/aim/v40/workers/token-telemetry')
    async def v40_worker_token_telemetry(request: Request):
        _require_admin(app, request)
        nodes = _nodes(app)
        cluster = getattr(app.state, 'cluster_v06', None)
        if cluster is not None and str(cluster.snapshot().get('mode') or '').lower() == 'cluster':
            approved = {str(x.get('node_id') or '') for x in (cluster.snapshot().get('workers') or []) if x.get('approved') and x.get('state') not in {'removed_stale','removed_manual'}}
            nodes = [n for n in nodes if str(n.get('node_id') or '') in approved]
        active = (app.state.telemetry_v05.snapshot().get('active_requests') or []) if getattr(app.state, 'telemetry_v05', None) else []
        roles: dict[str, dict[str, Any]] = {}
        for req in active:
            for worker in req.get('workers') or []:
                node_id = str(worker.get('node_id') or '')
                if node_id:
                    roles[node_id] = {'request_id': req.get('id'), 'model': req.get('model'), 'role': worker.get('role'), 'distributed': bool(req.get('distributed'))}

        async def read_one(node: dict[str, Any]) -> dict[str, Any]:
            node_id = str(node.get('node_id') or '')
            name = str(node.get('name') or node_id)
            try:
                data = await _node_request(app, node, 'GET', '/aim/v40/node/inference-telemetry', timeout=2.5)
                if not isinstance(data, dict): data = {}
                role = roles.get(node_id)
                # A secure shard peer assists the leader's token stream. Do not invent
                # duplicate prompt/output counts when the peer has no leader ledger.
                if role and not data.get('current'):
                    data = dict(data)
                    if role.get('role') == 'secure-shard-peer':
                        data['assist'] = {**role, 'state': 'assisting', 'token_accounting': 'leader-owned-not-double-counted'}
                    else:
                        data['assignment'] = {**role, 'state': 'assigned', 'stage': 'routing/staging'}
                return {'node_id': node_id, 'name': name, 'reachable': True, 'telemetry': data}
            except Exception as exc:
                return {'node_id': node_id, 'name': name, 'reachable': False, 'error': str(exc), 'telemetry': {}}
        items = await asyncio.gather(*(read_one(n) for n in nodes)) if nodes else []
        return {'items': items, 'poll_interval_ms': 1000, 'accounting': 'execution-leader-authoritative; secure shard peers are not double-counted'}

    @app.get('/aim/v05/workers')
    async def v05_workers(request: Request):
        _require_admin(app, request)
        return {'items': await _worker_compute_inventory(app), 'plane': 'compute'}

    @app.get('/aim/v05/nodes')
    async def v05_nodes_alias(request: Request):
        _require_admin(app, request)
        return {'items': await _worker_compute_inventory(app), 'plane': 'compute', 'message': 'Nodes are compute workers in AIM OS 0.8.1.'}

    @app.get('/aim/v05/workers/{node_ref}/compute')
    async def v05_worker_compute(node_ref: str, request: Request):
        _require_admin(app, request)
        return await _node_request(app, _node_by_ref(app, node_ref), 'GET', '/aim/v05/node/compute')

    @app.post('/aim/v05/workers/{node_ref}/compute/llama-rpc/{action}')
    async def v05_worker_compute_action(node_ref: str, action: str, request: Request):
        _require_admin(app, request)
        action = action.strip().lower()
        if action in {'install','start','restart'} and str(os.getenv('AIM_ALLOW_UNSAFE_LLAMA_RPC','0')).strip().lower() not in {'1','true','yes','on'}:
            raise HTTPException(409, 'Raw llama.cpp RPC is disabled by AIM OS commercial security policy. Single-request multi-worker RPC sharding is laboratory-only.')
        return await _node_request(app, _node_by_ref(app, node_ref), 'POST', f'/aim/v05/node/compute/llama-rpc/{action}', {}, timeout=8)

    @app.post('/aim/v05/workers/{node_ref}/cache/purge')
    async def v05_worker_cache_purge(node_ref: str, request: Request):
        _require_admin(app, request)
        return await _node_request(app, _node_by_ref(app, node_ref), 'POST', '/aim/v05/node/cache/purge', {}, timeout=8)

    @app.get('/aim/v05/workers/{node_ref}/diagnostics')
    async def v05_worker_diagnostics(node_ref: str, request: Request):
        _require_admin(app, request)
        return await _node_request(app, _node_by_ref(app, node_ref), 'GET', '/aim/v05/node/diagnostics', timeout=10)

    @app.get('/aim/v05/coordinator/diagnostics')
    async def v05_coordinator_diagnostics(request: Request):
        _require_admin(app, request)
        try:
            return app.state.central_services_v05.diagnostics()
        except Exception as exc:
            # Final containment boundary: diagnostics itself must remain available to
            # explain collector failures rather than becoming the failure.
            return {
                'timestamp': time.time(), 'role': 'coordinator', 'plane': 'control-storage',
                'status': 'degraded', 'degraded': True,
                'probe_errors': {'diagnostics': _probe_error('diagnostics', exc)},
                'model_store': '/var/lib/aim-os/models', 'app_store': '/var/lib/aim-os/apps',
            }

    @app.get('/aim/v05/runtimes')
    @app.get('/aim/v05/coordinator/runtimes')
    async def v05_runtimes(request: Request):
        _require_admin(app, request)
        return {'items': runtime_status(), 'owner': 'coordinator', 'mode': (app.state.cluster_v06.snapshot().get('mode') if getattr(app.state,'cluster_v06',None) else os.getenv('AIM_OS_MODE','solo')), 'cluster_inference_policy': 'workers-only'}

    @app.post('/aim/v05/runtimes/{runtime_id}/{action}')
    @app.post('/aim/v05/coordinator/runtimes/{runtime_id}/{action}')
    async def v05_runtime_action(runtime_id: str, action: str, request: Request):
        _require_admin(app, request)
        return app.state.central_services_v05.runtime_action(runtime_id, action)

    @app.get('/aim/v05/interfaces-agents')
    @app.get('/aim/v05/coordinator/interfaces-agents')
    async def v05_interfaces_agents(request: Request):
        _require_admin(app, request)
        return {'items': interface_agent_status(), 'catalog': INTERFACE_AGENT_CATALOG, 'owner': 'coordinator'}

    @app.post('/aim/v05/interfaces-agents/{component_id}/{action}')
    @app.post('/aim/v05/coordinator/interfaces-agents/{component_id}/{action}')
    async def v05_interfaces_agent_action(component_id: str, action: str, request: Request):
        _require_admin(app, request)
        try:
            body = await request.json()
        except Exception:
            body = {}
        method = str((body or {}).get('method') or 'native')
        return app.state.central_services_v05.interface_agent_action(component_id, action, method)

    @app.get('/aim/v05/models')
    @app.get('/aim/v05/coordinator/models')
    async def v05_models(request: Request):
        _require_admin(app, request)
        return {'items': await all_models(), 'owner': 'coordinator', 'store': '/var/lib/aim-os/models', 'sources': {'llama_cpp': '/var/lib/aim-os/models/llama.cpp', 'ollama': '/var/lib/aim-os/models/ollama'}, 'runtimes': runtime_status(), 'consumer_sync': consumer_sync_status(), 'last_delete': last_model_delete_status(), 'active_registry': '/var/lib/aim-os/models/active-models.json'}

    @app.post('/aim/v05/models/pull')
    @app.post('/aim/v05/coordinator/models/pull')
    async def v05_model_pull(request: Request):
        _require_admin(app, request)
        body = await request.json()
        return app.state.central_services_v05.model_pull(str(body.get('model') or ''), str(body.get('runtime') or 'ollama'))

    @app.post('/aim/v05/models/delete')
    @app.post('/aim/v05/coordinator/models/delete')
    async def v05_model_delete(request: Request):
        _require_admin(app, request)
        body = await request.json()
        return app.state.central_services_v05.model_delete(str(body.get('model') or ''), str(body.get('runtime') or 'ollama'))

    @app.post('/aim/v05/models/reconcile')
    @app.post('/aim/v05/coordinator/models/reconcile')
    async def v05_model_reconcile(request: Request):
        _require_admin(app, request)
        return app.state.central_services_v05.model_reconcile()

    @app.get('/aim/v05/apps')
    @app.get('/aim/v05/coordinator/apps')
    async def v05_apps(request: Request):
        _require_admin(app, request)
        return {'items': app_list(), 'owner': 'coordinator', 'store': '/var/lib/aim-os/apps'}

    @app.post('/aim/v05/apps/install')
    @app.post('/aim/v05/coordinator/apps/install')
    async def v05_app_install(request: Request):
        _require_admin(app, request)
        body = await request.json()
        manifest = body.get('manifest') if isinstance(body, dict) else None
        if not isinstance(manifest, dict):
            raise HTTPException(400, 'manifest is required')
        signature = _sign_manifest(app, manifest)
        job = app.state.central_services_v05.app_install(manifest)
        job['manifest_signature'] = signature
        return job

    @app.post('/aim/v05/apps/catalog/{app_id}/install')
    @app.post('/aim/v05/coordinator/apps/catalog/{app_id}/install')
    async def v05_catalog_app(app_id: str, request: Request):
        _require_admin(app, request)
        if app_id=='librechat':return app.state.central_services_v05.interface_agent_action('librechat','install','docker')
        item = next((x for x in APP_CATALOG if x['id'] == app_id), None)
        if not item:
            raise HTTPException(404, 'Catalog app not found')
        manifest = json.loads(json.dumps(item['manifest']))
        job = app.state.central_services_v05.app_install(manifest)
        job['manifest_signature'] = _sign_manifest(app, manifest)
        return job

    @app.post('/aim/v05/apps/{app_id}/{action}')
    @app.post('/aim/v05/coordinator/apps/{app_id}/{action}')
    async def v05_app_action(app_id: str, action: str, request: Request):
        _require_admin(app, request)
        return app.state.central_services_v05.app_action(app_id, action)

    # Old node-specific ownership APIs are explicitly blocked at the coordinator too.
    @app.post('/aim/v05/nodes/{node_ref}/runtimes/{runtime_id}/{action}')
    async def v05_block_node_runtime(node_ref: str, runtime_id: str, action: str, request: Request):
        _require_admin(app, request)
        raise HTTPException(409, 'Persistent runtimes are coordinator/storage-owned in AIM OS 0.8.1. Use /aim/v05/runtimes.')

    @app.post('/aim/v05/nodes/{node_ref}/models/pull')
    @app.post('/aim/v05/nodes/{node_ref}/models/delete')
    async def v05_block_node_model(node_ref: str, request: Request):
        _require_admin(app, request)
        raise HTTPException(409, 'Persistent models are coordinator/storage-owned in AIM OS 0.8.1. Use /aim/v05/models.')

    @app.post('/aim/v05/nodes/{node_ref}/apps/install')
    @app.post('/aim/v05/nodes/{node_ref}/apps/{app_id}/{action}')
    async def v05_block_node_app(node_ref: str, request: Request, app_id: str = '', action: str = ''):
        _require_admin(app, request)
        raise HTTPException(409, 'Applications are coordinator/storage-owned in AIM OS 0.8.1. Use /aim/v05/apps.')

    @app.get('/aim/v05/jobs')
    async def v05_jobs(request: Request):
        _require_admin(app, request)
        items = [dict(j) for j in app.state.central_services_v05.jobs.list()]
        for node in _nodes(app):
            try:
                data = await _node_request(app, node, 'GET', '/aim/v05/node/jobs', timeout=5)
                for job in data.get('items', []):
                    j = dict(job); j['node_id'] = node.get('node_id'); j['node_name'] = node.get('name'); j['plane'] = 'compute'; items.append(j)
            except Exception:
                pass
        items.sort(key=lambda x: float(x.get('created_at', 0)), reverse=True)
        return {'items': items}

    @app.get('/aim/v05/jobs/{job_id}')
    async def v05_job(job_id: str, request: Request):
        _require_admin(app, request)
        job = app.state.central_services_v05.jobs.get(job_id)
        if not job:
            raise HTTPException(404, 'Coordinator job not found')
        return job

    @app.post('/aim/v05/playground/chat')
    async def v05_playground_chat(request: Request):
        _require_admin(app, request)
        body = await request.json()
        model = str(body.get('model') or '').strip()
        runtime = str(body.get('runtime') or 'ollama').strip().lower()
        messages = []
        if body.get('system'):
            messages.append({'role':'system','content':str(body.get('system') or '')})
        messages.append({'role':'user','content':str(body.get('message') or '')})
        data = await app.state.fabric_v06.chat(model, messages, runtime, body.get('max_tokens'))
        app.state.autopilot_v05.record_model_use(runtime + '|' + model)
        return data

    @app.get('/aim/v05/autopilot/status')
    async def v05_autopilot_status(request: Request):
        _require_admin(app, request)
        return {
            'config': dict(app.state.autopilot_v05.config), 'last_run': app.state.autopilot_v05.last_run,
            'plan': await _autopilot_plan(app),
            'native_distributed_supported': bool(_native_route_path(app, 'distributed_status') and _native_route_path(app, 'distributed_cluster_start')),
        }

    @app.get('/aim/v05/autopilot/plan')
    async def v05_autopilot_plan(request: Request):
        _require_admin(app, request)
        return await _autopilot_plan(app)

    @app.put('/aim/v05/autopilot/config')
    async def v05_autopilot_config(request: Request):
        _require_admin(app, request)
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400, 'Configuration patch must be an object')
        return {'config': app.state.autopilot_v05.update(body)}

    @app.post('/aim/v05/autopilot/reconcile')
    async def v05_autopilot_reconcile(request: Request):
        _require_admin(app, request)
        return await _autopilot_reconcile(app, 'manual')

    @app.get('/aim/v05/autopilot/distributed/status')
    async def v05_native_distributed_status(request: Request):
        _require_admin(app, request)
        return await _native_request(app, request, 'distributed_status', 'GET')

    @app.post('/aim/v05/autopilot/distributed/start')
    async def v05_native_distributed_start(request: Request):
        _require_admin(app, request)
        if (app.state.cluster_v06.snapshot().get('mode') if getattr(app.state,'cluster_v06',None) else os.getenv('AIM_OS_MODE','solo')) == 'cluster':
            raise HTTPException(409, 'Legacy coordinator-native distributed start is disabled in Cluster mode. AIM OS 0.8.1 uses the Symbiotic Secure Compute Fabric automatically per request.')
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400, 'Distributed start payload must be an object')
        return await _native_request(app, request, 'distributed_cluster_start', 'POST', body)

    @app.post('/aim/v05/autopilot/distributed/stop')
    async def v05_native_distributed_stop(request: Request):
        _require_admin(app, request)
        return await _native_request(app, request, 'distributed_cluster_stop', 'POST', {})

    @app.get('/aim/v05/autopilot/distributed-plan')
    async def v05_distributed_plan(request: Request):
        _require_admin(app, request)
        plan = await _autopilot_plan(app)
        eligible = plan.get('eligible_compute_workers', [])
        return {'eligible_workers': eligible, 'recommended_leader': eligible[0] if eligible else None, 'count': len(eligible), 'persistent_state_owner': 'coordinator'}

    @app.on_event('startup')
    async def _start_autopilot_v05():
        async def loop() -> None:
            await asyncio.sleep(8)
            while True:
                interval = int(app.state.autopilot_v05.config.get('reconcile_interval_seconds', 30))
                try:
                    await _autopilot_reconcile(app, 'timer')
                except Exception as exc:
                    app.state.autopilot_v05.last_run = {'at': time.time(), 'reason': 'timer', 'actions': [], 'errors': [str(exc)]}
                await asyncio.sleep(max(10, interval))
        if app.state.autopilot_task_v05 is None:
            app.state.autopilot_task_v05 = asyncio.create_task(loop())

    @app.on_event('shutdown')
    async def _stop_autopilot_v05():
        task = app.state.autopilot_task_v05
        if task:
            task.cancel()
            try:
                await task
            except BaseException:
                pass
            app.state.autopilot_task_v05 = None
