from __future__ import annotations
from . import role_policy_v59 as node_policy

import asyncio
import base64
import gc
import hashlib
import json
import os
import re
import socket
import shutil
import subprocess
import threading
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import httpx
from .fabric_leases import FabricLeaseVerifier
from .privileged_client_v14 import run_helper, stream_helper
from fastapi import HTTPException, Request

V05_VERSION = '0.8.1'
HELPER = '/usr/local/sbin/aim-os-node-helper-v05'
CACHE_ROOT = Path('/var/cache/aim-os')
COMPUTE_LLAMA_ROOT = Path('/opt/aim-os/compute/llama.cpp')
HARDWARE_ROOT = Path('/var/lib/aim-os/hardware')
RESOURCE_RELEASE_RECEIPT = Path('/var/lib/aim-mesh/inference-resource-release-v43.json')
SYSTEM_UPDATES_PATH = Path('/var/lib/aim-os/system-updates-v55.json')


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


def _failure_detail(output: str, fallback: str = '') -> str:
    lines = [re.sub(r'\s+', ' ', str(line)).strip() for line in str(output or '').splitlines()]
    lines = [line for line in lines if line]
    preferred = [
        line for line in lines
        if re.search(r'(^ERROR:|fatal:|CMake Error|FAILED:|No space left|out of memory|killed|timed? out|unable to|failed)', line, re.I)
    ]
    detail = (preferred[-1] if preferred else (lines[-1] if lines else str(fallback or '').strip()))
    return detail[:1600]


def _job_failure_message(exc: BaseException) -> str:
    detail = re.sub(r'\s+', ' ', str(exc or '')).strip() or exc.__class__.__name__
    return ('Failed: ' + detail)[:1800]


def _bearer(request: Request) -> str | None:
    auth = request.headers.get('authorization') or ''
    return auth[7:] if auth.startswith('Bearer ') else None


def _require_cluster(app, request: Request) -> None:
    import hmac
    expected = getattr(app.state, 'cluster_key', None)
    supplied = _bearer(request)
    if not expected or not supplied or not hmac.compare_digest(str(expected), supplied):
        raise HTTPException(403, 'Cluster authorization required')


def _require_workload_lease(app, request: Request, operation: str) -> dict[str, Any]:
    if operation in {'reservation-reserve','worker-tool'}:
        try:node_policy.check_dispatch()
        except ValueError as exc:raise HTTPException(409,str(exc))
    _require_cluster(app, request)
    secure_fabric = str(os.getenv('AIM_SECURE_FABRIC','1')).strip().lower() not in {'0','false','no','off'}
    configured_required = str(os.getenv('AIM_FABRIC_LEASE_REQUIRED','1')).strip().lower() not in {'0','false','no','off'}
    # Commercial secure-fabric mode is never allowed to downgrade execution to a
    # cluster-key-only authorization path. The compatibility switch is honored
    # only when secure fabric itself has been explicitly disabled.
    required = secure_fabric or configured_required
    credentials = getattr(app.state, 'credentials', None)
    fabric = getattr(credentials, 'fabric', {}) if credentials is not None else {}
    public_path = str((fabric or {}).get('lease_public_key') or '')
    token = str(request.headers.get('X-AIM-Fabric-Lease') or '').strip()
    node_id = str(getattr(app.state, 'node_id', '') or '')
    if not public_path or not Path(public_path).is_file():
        if required:
            raise HTTPException(503, 'AIM Fabric workload-lease public key is not provisioned on this worker')
        return {'legacy_cluster_auth': True}
    if not token:
        raise HTTPException(403, 'AIM Fabric workload lease required')
    try:
        lease=FabricLeaseVerifier(Path(public_path).read_bytes()).verify(token,operation=operation,target_node_id=node_id,source_node_id='coordinator')
        claims=lease.get('claims') or {};ha=getattr(app.state,'ha',None)
        if claims.get('authority_deadline') and float(claims['authority_deadline'])<=time.time():raise ValueError('Quorum authority expired')
        if claims.get('ha_term') is not None and ha and int(claims['ha_term'])<int(ha.data.get('term') or 0):raise ValueError('Stale HA term')
        return lease
    except Exception as exc:
        raise HTTPException(403, f'Invalid AIM Fabric workload lease: {exc}')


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


class InferenceTelemetryStore:
    """Worker-owned token accounting for active and recently completed inference.

    The execution leader is authoritative for prompt/output token counts. Secure RPC
    shard peers contribute compute but do not independently tokenize or emit the
    response stream, so they are intentionally not credited with duplicate tokens.
    """
    def __init__(self) -> None:
        self.path = Path(os.getenv('AIM_MESH_STATE_DIR') or '/var/lib/aim-mesh') / 'inference-telemetry-v40.json'
        self.lock = threading.RLock()
        self.current: dict[str, Any] = {}
        self.totals: dict[str, int] = {
            'requests': 0, 'successful_requests': 0, 'failed_requests': 0,
            'prompt_tokens_consumed': 0, 'completion_tokens_generated': 0, 'total_tokens': 0,
        }
        self.recent: list[dict[str, Any]] = []
        try:
            raw = json.loads(self.path.read_text(encoding='utf-8'))
            if isinstance(raw, dict):
                totals = raw.get('totals') or {}
                for key in self.totals:
                    try: self.totals[key] = max(0, int(totals.get(key) or 0))
                    except Exception: pass
                recent = raw.get('recent') or []
                if isinstance(recent, list):
                    self.recent = [dict(x) for x in recent if isinstance(x, dict)][:50]
        except Exception:
            pass

    def _save_locked(self) -> None:
        _atomic_write(self.path, {'schema': 'aim-inference-telemetry-v40', 'totals': self.totals, 'recent': self.recent[:50]})

    def begin(self, request_id: str, model: str, estimated_prompt_tokens: int = 0) -> None:
        now = time.time()
        with self.lock:
            self.current = {
                'request_id': str(request_id), 'model': str(model or ''), 'role': 'execution-leader',
                'state': 'running', 'stage': 'preparing', 'requested_at': now, 'started_at': None,
                'updated_at': now, 'prompt_tokens_consumed': 0, 'completion_tokens_generated': 0,
                'total_tokens': 0, 'estimated_prompt_tokens': max(0, int(estimated_prompt_tokens or 0)),
                'prompt_tps': None, 'generation_tps': None, 'first_token_at': None,
            }

    def stage(self, request_id: str, stage: str, **fields: Any) -> None:
        with self.lock:
            if str(self.current.get('request_id') or '') != str(request_id):
                return
            self.current['stage'] = str(stage)
            self.current['updated_at'] = time.time()
            self.current.update(_jsonable(fields))

    def update_live(self, request_id: str, *, prompt_tokens: int | None = None, completion_tokens: int | None = None,
                    prompt_tps: float | None = None, generation_tps: float | None = None,
                    requests_processing: int | None = None) -> None:
        now = time.time()
        with self.lock:
            if str(self.current.get('request_id') or '') != str(request_id):
                return
            if prompt_tokens is not None:
                self.current['prompt_tokens_consumed'] = max(0, int(prompt_tokens))
            if completion_tokens is not None:
                completion = max(0, int(completion_tokens))
                self.current['completion_tokens_generated'] = completion
                if completion > 0 and not self.current.get('first_token_at'):
                    self.current['first_token_at'] = now
                    self.current['stage'] = 'generating'
            if prompt_tps is not None:
                try: self.current['prompt_tps'] = round(float(prompt_tps), 2)
                except Exception: pass
            if generation_tps is not None:
                try: self.current['generation_tps'] = round(float(generation_tps), 2)
                except Exception: pass
            if requests_processing is not None:
                self.current['requests_processing'] = max(0, int(requests_processing))
            p = int(self.current.get('prompt_tokens_consumed') or 0)
            c = int(self.current.get('completion_tokens_generated') or 0)
            self.current['total_tokens'] = p + c
            self.current['updated_at'] = now

    def _finalize(self, request_id: str, state: str, *, prompt_tokens: int | None = None,
                  completion_tokens: int | None = None, prompt_tps: float | None = None,
                  generation_tps: float | None = None, error: str | None = None) -> dict[str, Any]:
        now = time.time()
        with self.lock:
            if str(self.current.get('request_id') or '') != str(request_id):
                return {}
            if prompt_tokens is not None:
                self.current['prompt_tokens_consumed'] = max(0, int(prompt_tokens))
            if completion_tokens is not None:
                self.current['completion_tokens_generated'] = max(0, int(completion_tokens))
            if prompt_tps is not None:
                try: self.current['prompt_tps'] = round(float(prompt_tps), 2)
                except Exception: pass
            if generation_tps is not None:
                try: self.current['generation_tps'] = round(float(generation_tps), 2)
                except Exception: pass
            p = int(self.current.get('prompt_tokens_consumed') or 0)
            c = int(self.current.get('completion_tokens_generated') or 0)
            self.current['total_tokens'] = p + c
            self.current['state'] = state
            self.current['stage'] = 'completed' if state == 'succeeded' else state
            self.current['finished_at'] = now
            self.current['updated_at'] = now
            if error:
                self.current['error'] = str(error)[:1200]
            item = dict(self.current)
            self.totals['requests'] += 1
            if state == 'succeeded': self.totals['successful_requests'] += 1
            else: self.totals['failed_requests'] += 1
            self.totals['prompt_tokens_consumed'] += p
            self.totals['completion_tokens_generated'] += c
            self.totals['total_tokens'] += p + c
            self.recent.insert(0, item)
            self.recent = self.recent[:50]
            self.current = {}
            self._save_locked()
            return item

    def finish(self, request_id: str, *, prompt_tokens: int, completion_tokens: int,
               prompt_tps: float | None = None, generation_tps: float | None = None) -> dict[str, Any]:
        return self._finalize(request_id, 'succeeded', prompt_tokens=prompt_tokens,
                              completion_tokens=completion_tokens, prompt_tps=prompt_tps,
                              generation_tps=generation_tps)

    def fail(self, request_id: str, error: str, state: str = 'failed') -> dict[str, Any]:
        return self._finalize(request_id, state, error=error)

    def snapshot(self) -> dict[str, Any]:
        now = time.time()
        with self.lock:
            current = dict(self.current)
            if current:
                started = float(current.get('started_at') or current.get('requested_at') or now)
                current['elapsed_seconds'] = round(max(0.0, now - started), 2)
            recent = [dict(x) for x in self.recent[:10]]
            return {
                'schema': 'aim-inference-telemetry-v40', 'current': current or None,
                'totals': dict(self.totals), 'recent': recent,
                'token_accounting': 'execution-leader-authoritative',
            }


def _prometheus_metric_values(text: str) -> dict[str, float]:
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


def _metric_first(values: dict[str, float], names: list[str]) -> float | None:
    for name in names:
        if name in values:
            try: return float(values[name])
            except Exception: pass
    return None


async def _read_execution_metrics() -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=1.0, trust_env=False) as client:
            r = await client.get('http://127.0.0.1:18081/metrics')
            if not r.is_success:
                return {}
        values = _prometheus_metric_values(r.text)
        return {
            'prompt_tokens_total': _metric_first(values, ['llamacpp:prompt_tokens_total', 'llamacpp_prompt_tokens_total']),
            'completion_tokens_total': _metric_first(values, ['llamacpp:tokens_predicted_total', 'llamacpp_tokens_predicted_total']),
            'prompt_tps': _metric_first(values, ['llamacpp:prompt_tokens_seconds', 'llamacpp_prompt_tokens_seconds']),
            'generation_tps': _metric_first(values, ['llamacpp:predicted_tokens_seconds', 'llamacpp_predicted_tokens_seconds']),
            'requests_processing': _metric_first(values, ['llamacpp:requests_processing', 'llamacpp_requests_processing']),
        }
    except Exception:
        return {}


async def _track_execution_tokens(app, request_id: str, exact_prompt_tokens: int,
                                  baseline: dict[str, Any], stop: asyncio.Event) -> None:
    store = getattr(app.state, 'inference_telemetry_v40', None)
    if store is None:
        return
    base_prompt = float(baseline.get('prompt_tokens_total') or 0.0)
    base_completion = float(baseline.get('completion_tokens_total') or 0.0)
    while not stop.is_set():
        sample = await _read_execution_metrics()
        prompt_delta = max(0, int(round(float(sample.get('prompt_tokens_total') or 0.0) - base_prompt))) if sample else 0
        completion_delta = max(0, int(round(float(sample.get('completion_tokens_total') or 0.0) - base_completion))) if sample else 0
        store.update_live(
            request_id,
            prompt_tokens=(exact_prompt_tokens if exact_prompt_tokens > 0 else prompt_delta),
            completion_tokens=completion_delta,
            prompt_tps=sample.get('prompt_tps') if sample else None,
            generation_tps=sample.get('generation_tps') if sample else None,
            requests_processing=int(sample.get('requests_processing') or 0) if sample else None,
        )
        try:
            await asyncio.wait_for(stop.wait(), timeout=0.5)
        except asyncio.TimeoutError:
            pass


class JobStore:
    def __init__(self) -> None:
        self.path = Path(os.getenv('AIM_MESH_STATE_DIR') or '/var/lib/aim-mesh') / 'compute-jobs-v05.json'
        self.lock = threading.RLock()
        self.jobs: dict[str, dict[str, Any]] = {}
        try:
            raw = json.loads(self.path.read_text(encoding='utf-8'))
            if isinstance(raw, dict):
                self.jobs = raw
        except Exception:
            pass
        for job in self.jobs.values():
            if job.get('state') in {'queued', 'running'}:
                job['state'] = 'interrupted'
                job['finished_at'] = time.time()
                job['message'] = 'Interrupted by worker restart'
        self.save()

    def save(self,force=True) -> None:
        with self.lock:
            now=time.monotonic()
            if not force and now-getattr(self,'_last_save',0)<.5:return
            self._last_save=now
            ordered = sorted(self.jobs.values(), key=lambda x: float(x.get('created_at', 0)), reverse=True)[:250]
            self.jobs = {j['id']: j for j in ordered}
            _atomic_write(self.path, self.jobs)

    def create(self, kind: str, payload: dict[str, Any] | None = None, plane: str = 'compute') -> dict[str, Any]:
        if plane not in {'compute', 'control', 'maintenance'}:
            raise ValueError('unsupported AIM OS job plane')
        job = {
            'id': 'job-' + uuid.uuid4().hex[:12], 'kind': kind, 'plane': plane, 'state': 'queued', 'progress': 0,
            'message': 'Queued', 'created_at': time.time(), 'started_at': None, 'finished_at': None,
            'payload': payload or {}, 'logs': [], 'result': None, 'error': None,
        }
        with self.lock:
            self.jobs[job['id']] = job
            self.save()
        return dict(job)

    def update(self, job_id: str, **fields: Any) -> None:
        with self.lock:
            if job_id in self.jobs:
                self.jobs[job_id].update(fields)
                self.save(force=fields.get('state') in {'succeeded','failed','interrupted','cancelled'})

    def log(self, job_id: str, line: str) -> None:
        line = str(line).rstrip('\n')[:4000]
        if not line:
            return
        with self.lock:
            if job_id not in self.jobs:
                return
            logs = self.jobs[job_id].setdefault('logs', [])
            logs.append({'ts': time.time(), 'line': line})
            del logs[:-250]
            self.save(force=False)

    def list(self) -> list[dict[str, Any]]:
        with self.lock:
            return sorted((dict(v) for v in self.jobs.values()), key=lambda x: float(x.get('created_at', 0)), reverse=True)

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self.lock:
            v = self.jobs.get(job_id)
            return dict(v) if v else None

    def background(self, job: dict[str, Any], fn: Callable[[str], Any]) -> None:
        job_id = job['id']
        def runner() -> None:
            self.update(job_id, state='running', progress=5, message='Running', started_at=time.time())
            try:
                result = fn(job_id)
                self.update(job_id, state='succeeded', progress=100, message='Completed', result=_jsonable(result), finished_at=time.time())
            except Exception as exc:
                self.log(job_id, f'ERROR: {exc}')
                detail = str(exc).strip() or exc.__class__.__name__
                self.update(job_id, state='failed', progress=100, message=_job_failure_message(exc), error=detail[:8000], finished_at=time.time())
        threading.Thread(target=runner, name=f'aim-compute-{job_id}', daemon=True).start()


def _run_stream(store: JobStore, job_id: str, args: list[str]) -> dict[str, Any]:
    if args and args[0] == HELPER:
        helper_args = args[1:]
        store.log(job_id, '+ privileged-helper ' + ' '.join(helper_args))
        last_status_at = 0.0
        def record(line: str) -> None:
            nonlocal last_status_at
            store.log(job_id, line)
            summary = re.sub(r'\s+', ' ', str(line or '')).strip()
            now = time.monotonic()
            if summary and (summary.startswith('ERROR:') or now - last_status_at >= 1.5):
                store.update(job_id, message=summary[:900])
                last_status_at = now
        result = stream_helper(helper_args, record, timeout=14400)
        if result.returncode != 0:
            detail = _failure_detail(result.stdout)
            suffix = f': {detail}' if detail else ''
            raise RuntimeError(f'Privileged helper failed with exit code {result.returncode}{suffix}')
        return {'exit_code': result.returncode}
    store.log(job_id, '+ ' + ' '.join(args))
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    output_tail: list[str] = []
    if proc.stdout:
        for line in proc.stdout:
            store.log(job_id, line)
            output_tail.append(line)
            del output_tail[:-80]
    rc = proc.wait()
    if rc != 0:
        detail = _failure_detail(''.join(output_tail))
        suffix = f': {detail}' if detail else ''
        raise RuntimeError(f'Command failed with exit code {rc}{suffix}')
    return {'exit_code': rc}


def _service_active(name: str) -> bool:
    try:
        return subprocess.run(['systemctl', 'is-active', '--quiet', name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4).returncode == 0
    except Exception:
        return False


def _system_update_status() -> dict[str, Any]:
    default = {
        'schema': 'aim-os-system-updates-v55', 'state': 'never_checked',
        'hostname': socket.gethostname(), 'role': 'worker', 'package_manager': 'unknown',
        'supported': True, 'pending_count': 0, 'security_count': 0,
        'held_count': 0, 'held_packages': [], 'packages': [],
        'package_list_truncated': False, 'last_checked_at': None,
        'last_install_at': None, 'last_error': '', 'reboot_required': False,
        'automatic_check': {'enabled': True, 'interval_seconds': 21600, 'installs_automatically': False, 'reboots_automatically': False},
    }
    try:
        raw = json.loads(SYSTEM_UPDATES_PATH.read_text(encoding='utf-8'))
        if isinstance(raw, dict) and raw.get('schema') == default['schema']:
            default.update(raw)
    except Exception:
        pass
    default['role'] = 'worker'
    return default


def _command_version(command: list[str]) -> str | None:
    try:
        p = subprocess.run(command, capture_output=True, text=True, timeout=4)
        lines = (p.stdout or p.stderr or '').strip().splitlines()
        return lines[0][:180] if lines else None
    except Exception:
        return None


def _dir_size(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    for p in path.rglob('*'):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            pass
    return total



def _read_proc_cpu() -> tuple[int, int] | None:
    try:
        line = Path('/proc/stat').read_text(encoding='utf-8').splitlines()[0]
        parts = [int(x) for x in line.split()[1:]]
        idle = (parts[3] if len(parts) > 3 else 0) + (parts[4] if len(parts) > 4 else 0)
        total = sum(parts)
        return total, idle
    except Exception:
        return None


def _read_meminfo() -> dict[str, int]:
    result: dict[str, int] = {}
    try:
        for line in Path('/proc/meminfo').read_text(encoding='utf-8').splitlines():
            key, value = line.split(':', 1)
            amount = int(value.strip().split()[0]) * 1024
            result[key] = amount
    except Exception:
        pass
    return result


def _read_net_bytes() -> tuple[int, int]:
    rx = tx = 0
    try:
        for line in Path('/proc/net/dev').read_text(encoding='utf-8').splitlines()[2:]:
            name, raw = line.split(':', 1)
            if name.strip() == 'lo':
                continue
            parts = raw.split()
            rx += int(parts[0]); tx += int(parts[8])
    except Exception:
        pass
    return rx, tx


def _hardware_snapshot() -> dict[str, Any]:
    def load(name: str, default: Any):
        try:
            return json.loads((HARDWARE_ROOT / name).read_text(encoding='utf-8'))
        except Exception:
            return default
    return {
        'state': load('convergence-v01.json', {}),
        'inventory': load('inventory-v01.json', {}),
        'desired': load('desired-v01.json', {}),
    }


def _accelerator_activity() -> list[dict[str, Any]]:
    # Scheduler-visible accelerators are gated by the Hardware Enablement Plane.
    # PCI presence alone must never make an unverified GPU schedulable.
    hw = _hardware_snapshot()
    convergence = hw.get('state') or {}
    verified = [x for x in (convergence.get('accelerators') or []) if isinstance(x, dict) and x.get('scheduler_ready')]
    if not verified:
        return []
    nvidia_rows: list[dict[str, Any]] = []
    nvidia = shutil.which('nvidia-smi')
    if nvidia:
        try:
            p = subprocess.run(
                [nvidia, '--query-gpu=name,utilization.gpu,memory.used,memory.total', '--format=csv,noheader,nounits'],
                capture_output=True, text=True, timeout=3,
            )
            for line in (p.stdout or '').splitlines():
                parts = [x.strip() for x in line.split(',')]
                if len(parts) >= 4:
                    nvidia_rows.append({'type':'nvidia','name':parts[0],'utilization_percent':float(parts[1]),
                                        'memory_used_mb':float(parts[2]),'memory_total_mb':float(parts[3])})
        except Exception:
            pass
    items: list[dict[str, Any]] = []
    nvidia_index = 0
    for acc in verified:
        vendor = str(acc.get('vendor') or 'gpu')
        if vendor == 'nvidia' and nvidia_index < len(nvidia_rows):
            row = dict(nvidia_rows[nvidia_index]); nvidia_index += 1
        else:
            total = int(acc.get('memory_total_bytes') or 0)
            row = {'type': vendor, 'name': acc.get('name') or vendor.upper() + ' accelerator',
                   'utilization_percent': None, 'memory_used_mb': 0.0, 'memory_total_mb': total / (1024*1024) if total else 0.0}
        row.update({'backend': acc.get('backend'), 'scheduler_ready':True,'functional_probe':True,'vendor':vendor,'address':acc.get('address'),
                    'shared_memory': bool(acc.get('shared_memory'))})
        items.append(row)
    return items


def _live_activity(app) -> dict[str, Any]:
    now = time.time()
    cpu = _read_proc_cpu()
    prev_cpu = getattr(app.state, 'aim_v05_prev_cpu', None)
    cpu_percent = None
    if cpu and prev_cpu:
        total_delta = cpu[0] - prev_cpu[0]
        idle_delta = cpu[1] - prev_cpu[1]
        if total_delta > 0:
            cpu_percent = round(max(0.0, min(100.0, (total_delta - idle_delta) * 100.0 / total_delta)), 1)
    if cpu:
        app.state.aim_v05_prev_cpu = cpu

    mem = _read_meminfo()
    total_mem = int(mem.get('MemTotal', 0)); avail_mem = int(mem.get('MemAvailable', 0))
    mem_percent = round((1.0 - (avail_mem / total_mem)) * 100.0, 1) if total_mem else None

    rx, tx = _read_net_bytes()
    prev_net = getattr(app.state, 'aim_v05_prev_net', None)
    rx_rate = tx_rate = 0.0
    if prev_net and now > prev_net[0]:
        dt = now - prev_net[0]
        rx_rate = max(0.0, (rx - prev_net[1]) / dt)
        tx_rate = max(0.0, (tx - prev_net[2]) / dt)
    app.state.aim_v05_prev_net = (now, rx, tx)

    jobs = app.state.jobs_v05.list() if getattr(app.state, 'jobs_v05', None) else []
    active_jobs = sum(1 for j in jobs if j.get('state') in {'queued', 'running'})
    active_inference = getattr(app.state, 'aim_v06_active_inference', None)
    active_inference_requests = len(active_inference) if isinstance(active_inference, set) else 0
    reservation = _execution_reservation(app)
    active_execution_reservations = 1 if (reservation or (getattr(app.state,'safety_v56',{}) or {}).get('owner')) else 0
    # A prepared singleton execution slot and its active chat are the same workload,
    # not two independent jobs. Count the reservation during staging/prepare, then
    # let the live inference count represent it while tokens are being generated.
    execution_workloads = max(active_inference_requests, active_execution_reservations)
    accelerators = _accelerator_activity()
    try:
        # Worker disk telemetry should describe the filesystem that actually holds
        # staged models/runtime cache, not blindly the root filesystem.  This matters
        # when /var/cache/aim-os is a dedicated volume.
        disk_path = CACHE_ROOT if CACHE_ROOT.exists() else Path('/')
        disk_usage = shutil.disk_usage(disk_path)
        disk = {
            'path': str(disk_path),
            'total_bytes': int(disk_usage.total), 'used_bytes': int(disk_usage.used), 'free_bytes': int(disk_usage.free),
            'used_percent': round((disk_usage.used * 100.0 / disk_usage.total), 1) if disk_usage.total else 0.0,
        }
    except Exception as exc:
        disk = {'path': str(CACHE_ROOT), 'total_bytes': 0, 'used_bytes': 0, 'free_bytes': 0, 'used_percent': 0.0, 'error': str(exc)}
    return {
        'timestamp': now,
        'cpu': {'logical_cores': os.cpu_count() or 0, 'utilization_percent': cpu_percent, 'load_1m': os.getloadavg()[0] if hasattr(os, 'getloadavg') else None},
        'memory': {'total_bytes': total_mem, 'available_bytes': avail_mem, 'utilization_percent': mem_percent},
        'network': {'rx_bytes_per_sec': round(rx_rate, 1), 'tx_bytes_per_sec': round(tx_rate, 1)},
        'accelerators': accelerators,
        'disk': disk,
        'active_jobs': active_jobs,
        'active_inference_requests': active_inference_requests,
        'active_execution_reservations': active_execution_reservations,
        'active_workloads': active_jobs + execution_workloads,
        'inference_telemetry': (app.state.inference_telemetry_v40.snapshot() if getattr(app.state, 'inference_telemetry_v40', None) else {}),
        'hardware_enablement': (_hardware_snapshot().get('state') or {}),
        'rpc_active': _service_active('aim-os-compute-rpc.service'),
        'rpc_allowed_by_policy': _unsafe_llama_rpc_allowed(),
        'plane': 'compute',
    }



_VERIFIED_DIGESTS={}
def _verified_digest(path):
    st=path.stat();key=(str(path),st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)
    if key not in _VERIFIED_DIGESTS:
        h=hashlib.sha256()
        with path.open('rb') as f:
            for chunk in iter(lambda:f.read(8*1024*1024),b''):h.update(chunk)
        if len(_VERIFIED_DIGESTS)>128:_VERIFIED_DIGESTS.clear()
        _VERIFIED_DIGESTS[key]=h.hexdigest()
    return _VERIFIED_DIGESTS[key]

def _execution_cache_path(digest: str) -> Path:
    root = CACHE_ROOT / 'models'
    root.mkdir(parents=True, exist_ok=True)
    return root / (digest + '.gguf')


def _last_json_object(text: str) -> dict[str, Any]:
    for line in reversed((text or '').splitlines()):
        line = line.strip()
        if not line.startswith('{'):
            continue
        try:
            value = json.loads(line)
            if isinstance(value, dict):
                return value
        except Exception:
            continue
    return {}


async def _release_execution_resources(request_id: str = '', reason: str = 'request-complete') -> dict[str, Any]:
    """Release llama.cpp process/cgroup resources without blocking the worker event loop."""
    report: dict[str, Any] = {'released': False, 'reason': reason, 'request_id': request_id}
    try:
        result = await asyncio.to_thread(run_helper, ['compute','release','llama_worker', re.sub(r'[^A-Za-z0-9_.:-]+','-',str(reason or 'request-complete'))[:96] or 'request-complete'], timeout=35)
        report.update(_last_json_object(result.stdout))
        report['request_id'] = request_id
        report['helper_returncode'] = int(result.returncode)
        report['released'] = bool(report.get('released')) and result.returncode == 0
        if result.returncode != 0:
            report['error'] = (result.stdout or '')[-1200:]
    except Exception as exc:
        report['error'] = str(exc)[:1200]
    # The model process owns the large allocations. A collection here only clears
    # transient Python request/tracker objects; never use global Linux drop_caches.
    try:
        gc.collect()
    except Exception:
        pass
    return report


def _build_provenance():
    try:return json.loads((COMPUTE_LLAMA_ROOT/'.aim-os-build-provenance.json').read_text())
    except Exception:return {}

def _execution_status() -> dict[str, Any]:
    server = shutil.which('llama-server')
    service = _service_active('aim-os-execution-llama.service')
    meta_path = CACHE_ROOT / 'execution-v06.json'
    runtime_path = COMPUTE_LLAMA_ROOT / '.aim-os-runtime-layout.json'
    try:
        meta = json.loads(meta_path.read_text(encoding='utf-8')) if meta_path.is_file() else {}
    except Exception:
        meta = {}
    try:
        runtime_layout = json.loads(runtime_path.read_text(encoding='utf-8')) if runtime_path.is_file() else {}
    except Exception:
        runtime_layout = {}
    try:
        release_receipt = json.loads(RESOURCE_RELEASE_RECEIPT.read_text(encoding='utf-8')) if RESOURCE_RELEASE_RECEIPT.is_file() else {}
    except Exception:
        release_receipt = {}
    installed = bool(server)
    runtime_ready = bool(installed and runtime_layout.get('build_tree_relocatable') is True and runtime_layout.get('loader_contract') == '$ORIGIN')
    return {
        'installed':installed,'ready':runtime_ready,'commit':runtime_layout.get('commit') or _build_provenance().get('commit'),'backend':_build_provenance().get('accelerator_backend','cpu'), 'build_fingerprint':hashlib.sha256(json.dumps(_build_provenance(),sort_keys=True).encode()).hexdigest(), 'running': service, 'healthy': (service if service else runtime_ready),
        'state': 'active' if service else ('idle-on-demand' if runtime_ready else ('runtime-broken' if installed else 'missing')),
        'activation': 'on-demand-after-secure-model-staging',
        'endpoint': 'http://127.0.0.1:18081', 'meta': meta, 'runtime_layout': runtime_layout,
        'persistent_model_store': False, 'cache_root': str(CACHE_ROOT / 'models'),
        'role': 'execution-leader', 'worker_only': True,
        'resource_lifecycle': 'ephemeral-per-request-hard-release-v43',
        'last_resource_release': release_receipt,
    }


def _context_capacity_policy(allocated_context: int, input_tokens: int, requested_max_tokens: int) -> dict[str, int]:
    """Resolve only real runtime capacity; never invent an AIM OS token ceiling."""
    allocated = max(0, int(allocated_context or 0))
    prompt = max(0, int(input_tokens or 0))
    requested = int(requested_max_tokens or -1)
    available = max(0, allocated - prompt) if allocated > 0 and prompt > 0 else 0
    if allocated > 0 and prompt > 0 and available < 1:
        raise HTTPException(413,
            f'Request cannot fit: the rendered prompt uses {prompt} tokens and the worker/model allocated context is {allocated}, leaving no token for generation.'
        )
    if requested > 0:
        effective = min(requested, available) if available > 0 else requested
    else:
        effective = -1
    return {
        'input_tokens': prompt,
        'available_generation_tokens': available,
        'requested_max_tokens': requested,
        'effective_max_tokens': effective,
    }


def _execution_reservation(app) -> dict[str, Any]:
    current = getattr(app.state, 'aim_v06_execution_reservation', None)
    if not isinstance(current, dict):
        return {}
    if float(current.get('expires_at') or 0) <= time.time() and not current.get('chat_active') and not current.get('cleanup_failed'):
        app.state.aim_v06_execution_reservation = {}
        return {}
    return current


def _claim_execution_reservation(app, request_id: str, digest: str, ttl_seconds: int = 1200) -> dict[str, Any]:
    request_id = str(request_id or '').strip()
    digest = str(digest or '').lower().strip()
    if not request_id or len(request_id) > 128:
        raise HTTPException(400, 'A stable execution request ID is required')
    if not re.fullmatch(r'[0-9a-f]{64}', digest):
        raise HTTPException(400, 'Invalid execution artifact SHA-256')
    current = _execution_reservation(app)
    if current:
        owner = str(current.get('request_id') or '')
        if owner != request_id:
            raise HTTPException(409, f'Worker execution slot is reserved by another request ({owner[:48]}). Retry or select another worker.')
        if str(current.get('artifact_sha256') or '') != digest:
            raise HTTPException(409, 'Existing execution reservation is bound to a different model artifact')
        if current.get('chat_active'):
            raise HTTPException(409, 'Inference is already active for this execution reservation')
    reservation = {
        'request_id': request_id,
        'artifact_sha256': digest,
        'claimed_at': float(current.get('claimed_at') or time.time()) if current else time.time(),
        'expires_at': time.time() + max(60, min(int(ttl_seconds), 1800)),
        'chat_active': False,
    }
    app.state.aim_v06_execution_reservation = reservation
    return reservation


def _start_reserved_execution_chat(app, request_id: str, digest: str) -> dict[str, Any]:
    request_id = str(request_id or '').strip()
    digest = str(digest or '').lower().strip()
    current = _execution_reservation(app)
    if not current or str(current.get('request_id') or '') != request_id:
        raise HTTPException(409, 'No matching prepared execution reservation exists for this request')
    if digest and str(current.get('artifact_sha256') or '') != digest:
        raise HTTPException(409, 'Inference workload lease is bound to a different model artifact than the prepared worker')
    if current.get('chat_active'):
        raise HTTPException(409, 'Inference is already active for this execution reservation')
    current = dict(current)
    current['chat_active'] = True
    current['expires_at'] = max(float(current.get('expires_at') or 0), time.time() + 900)
    app.state.aim_v06_execution_reservation = current
    return current


def _release_execution_reservation(app, request_id: str | None = None) -> None:
    current = getattr(app.state, 'aim_v06_execution_reservation', None)
    if not isinstance(current, dict) or not current:
        return
    if request_id is None or str(current.get('request_id') or '') == str(request_id):
        app.state.aim_v06_execution_reservation = {}


def _finalize_execution_reservation(app, request_id: str | None, release_report: dict[str, Any] | None) -> bool:
    """Release the slot only after the execution cgroup is proven empty."""
    report = release_report if isinstance(release_report, dict) else {}
    if bool(report.get('released')):
        _release_execution_reservation(app, request_id)
        return True
    current = _execution_reservation(app)
    if current and (request_id is None or str(current.get('request_id') or '') == str(request_id)):
        current = dict(current)
        current['chat_active'] = False
        current['cleanup_failed'] = True
        current['cleanup_error'] = str(report.get('error') or 'execution cgroup still owns resources')[:600]
        current['expires_at'] = max(float(current.get('expires_at') or 0), time.time() + 300)
        app.state.aim_v06_execution_reservation = current
    return False


def _pairing_state() -> dict[str, Any]:
    path = Path('/var/lib/aim-mesh/pairing-v06.json')
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if isinstance(data, dict) and data.get('code'):
            return data
    except Exception:
        pass
    code = base64.b32encode(os.urandom(10)).decode('ascii').rstrip('=')
    data = {'code': code, 'created_at': time.time(), 'used': False}
    _atomic_write(path, data)
    return data


def _discovery_payload(app) -> dict[str, Any]:
    advertise = str(getattr(app.state, 'advertise_host', None) or os.getenv('AIM_ADVERTISE_HOST') or '127.0.0.1')
    node_id = str(getattr(app.state, 'node_id', None) or '')
    fingerprint = hashlib.sha256(('aim-os:' + (node_id or socket.gethostname())).encode()).hexdigest()[:24]
    # Cluster workers are mTLS endpoints. Advertising them as clear-text HTTP can
    # make a discovered, already-enrolled worker fail its approval probe and be
    # mistaken for an unpaired Solo unit. Keep discovery transport aligned with
    # the actual agent listener; bracket IPv6 literals for URL correctness.
    secure_agent = bool(os.getenv('AIM_SSL_CERTFILE') and os.getenv('AIM_SSL_KEYFILE')) or str(os.getenv('AIM_FABRIC_MTLS','1')).strip().lower() not in {'0','false','no','off'}
    url_host = f'[{advertise}]' if ':' in advertise and not advertise.startswith('[') else advertise
    scheme = 'https' if secure_agent else 'http'
    return {
        'product': 'aim-os', 'version': V05_VERSION, 'node_id': node_id or fingerprint, 'fingerprint': fingerprint,
        'name': getattr(app.state, 'name', None) or socket.gethostname(), 'role': 'worker', 'mode': os.getenv('AIM_OS_MODE','cluster'),
        'agent_url': f'{scheme}://{url_host}:{getattr(app.state,"port",None) or 7811}', 'approval_required': True,
    }


def _start_discovery_broadcast(app) -> None:
    if getattr(app.state, 'discovery_broadcast_v06', None):
        return
    stop = threading.Event(); app.state.discovery_broadcast_v06 = stop
    port = int(os.getenv('AIM_DISCOVERY_PORT','7819'))
    def loop():
        s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
        try:
            s.setsockopt(socket.SOL_SOCKET,socket.SO_BROADCAST,1)
            while not stop.is_set():
                try:
                    s.sendto(json.dumps(_discovery_payload(app),separators=(',',':')).encode(),('255.255.255.255',port))
                except Exception:
                    pass
                stop.wait(10)
        finally:
            s.close()
    threading.Thread(target=loop,name='aim-worker-discovery-v06',daemon=True).start()


def _legacy_state() -> dict[str, Any]:
    containers: list[str] = []
    if shutil.which('docker'):
        try:
            p = subprocess.run(['docker', 'ps', '-a', '--filter', 'name=aimapp-', '--format', '{{.Names}}'], capture_output=True, text=True, timeout=4)
            containers = [x.strip() for x in (p.stdout or '').splitlines() if x.strip()]
        except Exception:
            pass
    return {
        'ollama_installed': shutil.which('ollama') is not None,
        'ollama_active': _service_active('ollama.service'),
        'docker_installed': shutil.which('docker') is not None,
        'docker_active': _service_active('docker.service'),
        'aim_app_containers': containers,
        'policy': 'legacy persistent software is not used by AIM OS 0.8.1 compute workers',
    }


def _unsafe_llama_rpc_allowed() -> bool:
    return str(os.getenv('AIM_ALLOW_UNSAFE_LLAMA_RPC', '0')).strip().lower() in {'1', 'true', 'yes', 'on'}


def _compute_status(app) -> dict[str, Any]:
    rpc_bin = shutil.which('ggml-rpc-server') or shutil.which('rpc-server')
    rpc_allowed = _unsafe_llama_rpc_allowed()
    rpc_running = _service_active('aim-os-compute-rpc.service')
    backends = []
    for backend in getattr(app.state, 'backends', []) or []:
        try:
            backends.append(getattr(backend, 'name', backend.__class__.__name__))
        except Exception:
            pass
    return {
        'role':'worker','plane':'compute','reservation_protocol':'v56-request-owned-shards',
        'node_profile':node_policy.capabilities(),'workloads':['chat','embeddings'],
        'reservation':dict((getattr(app.state,'safety_v56',{}) or {}).get('owner') or {}),
        'native_aim_backends': backends,
        'llama_rpc': {
            'installed': bool(rpc_bin), 'running': rpc_running,
            'healthy': rpc_running and rpc_allowed,
            'allowed_by_policy': rpc_allowed, 'enabled_by_default': False,
            'service_state': ('active-laboratory' if (rpc_running and rpc_allowed) else ('stopped-laboratory' if rpc_allowed else 'disabled-by-commercial-policy')),
            'binary_role': 'available for AIM secure-tunnel sharding; raw network service is laboratory-only',
            'security_policy': 'laboratory-only; disabled by default for AIM-Nano commercial deployments',
            'version': _command_version([rpc_bin, '--version']) if rpc_bin else None,
            # Do not advertise a routable raw-RPC endpoint while policy forbids it.
            # AIM secure sharding creates ephemeral loopback tunnel endpoints instead.
            'endpoint': (f"{getattr(app.state, 'advertise_host', None) or '127.0.0.1'}:{os.getenv('AIM_COMPUTE_RPC_PORT', '50052')}" if rpc_allowed else None),
            'secure_tunnel_behavior': 'ephemeral-loopback-only',
            'persistent_model_store': False,
            'cache_root': str(CACHE_ROOT / 'llama-rpc'),
            'experimental': True,
        },
        'llama_worker': _execution_status(),
        'cache': {'root': str(CACHE_ROOT), 'bytes': _dir_size(CACHE_ROOT), 'disposable': True},
        'legacy_state': _legacy_state(),
    }


def _blocked(feature: str) -> None:
    raise HTTPException(409, f'{feature} is coordinator/storage-owned in AIM OS 0.8.1; cluster inference executes only on approved online workers. Workers are compute-only and cannot host persistent runtimes, models, apps, or user-facing inference services.')


def install_node_control_v05(app) -> None:
    if getattr(app.state, 'aim_v05_node_installed', False):
        return
    app.state.aim_v05_node_installed = True
    from .role_api_v59 import install_worker_role_api
    install_worker_role_api(app)
    app.state.model_stage_lock_v59=asyncio.Lock()
    app.router.routes[:]=[r for r in app.router.routes if getattr(r,'path','') not in {'/docs','/redoc','/openapi.json','/docs/oauth2-redirect'}]
    app.state.jobs_v05 = JobStore()
    app.state.inference_telemetry_v40 = InferenceTelemetryStore()
    _start_discovery_broadcast(app)
    _pairing_state()

    from .worker_safety_v56 import install_worker_safety
    from .cache_v56 import install_worker_cache
    from .streaming_v56 import install_worker_streaming
    install_worker_safety(app);install_worker_cache(app);install_worker_streaming(app)
    from .audio_bridge_v21 import install_worker_audio
    install_worker_audio(app)

    @app.get('/aim/v05/node/status')
    async def v05_node_status(request: Request):
        _require_cluster(app, request)
        status = await asyncio.to_thread(_compute_status, app)
        return {
            'version': V05_VERSION, 'deployment': os.getenv('AIM_OS_DEPLOYMENT', 'linux'),
            'role': 'worker', 'plane': 'compute', 'name': getattr(app.state, 'name', None),
            'node_id': getattr(app.state, 'node_id', None), 'advertise_host': getattr(app.state, 'advertise_host', None),
            'port': getattr(app.state, 'port', None), 'node_profile':node_policy.capabilities(), 'compute': status, 'job_count': len(app.state.jobs_v05.list()),
        }

    @app.get('/aim/v48/node/security/ssh')
    async def v48_node_ssh_status(request: Request):
        _require_cluster(app, request)
        proc = await asyncio.to_thread(run_helper, ['security','ssh-status'], timeout=15)
        if proc.returncode != 0:
            raise HTTPException(500, (proc.stdout or proc.stderr or 'SSH status failed')[-2000:])
        try: return json.loads(proc.stdout or '{}')
        except Exception: raise HTTPException(500, 'SSH status returned invalid JSON')

    @app.post('/aim/v48/node/security/ssh')
    async def v48_node_ssh_set(request: Request):
        _require_cluster(app, request)
        body = await request.json()
        if not isinstance(body, dict) or not isinstance(body.get('root_password_login'), bool):
            raise HTTPException(400, 'root_password_login must be a boolean')
        action = 'enable' if body['root_password_login'] else 'disable'
        proc = await asyncio.to_thread(run_helper, ['security','ssh-root-password',action], timeout=25)
        if proc.returncode != 0:
            raise HTTPException(500, (proc.stdout or proc.stderr or 'SSH policy change failed')[-2000:])
        try: return json.loads(proc.stdout or '{}')
        except Exception: raise HTTPException(500, 'SSH policy change returned invalid JSON')

    @app.get('/aim/v05/node/compute')
    async def v05_compute(request: Request):
        _require_cluster(app, request)
        return await asyncio.to_thread(_compute_status, app)

    @app.get('/aim/v05/node/activity')
    async def v05_activity(request: Request):
        _require_cluster(app, request)
        return await asyncio.to_thread(_live_activity, app)

    @app.get('/aim/v40/node/inference-telemetry')
    async def v40_inference_telemetry(request: Request):
        _require_cluster(app, request)
        store = getattr(app.state, 'inference_telemetry_v40', None)
        data = store.snapshot() if store is not None else {'schema':'aim-inference-telemetry-v40','current':None,'totals':{},'recent':[]}
        try:
            data = dict(data)
            data['resource_release'] = json.loads(RESOURCE_RELEASE_RECEIPT.read_text(encoding='utf-8')) if RESOURCE_RELEASE_RECEIPT.is_file() else {}
        except Exception:
            data['resource_release'] = {}
        return data

    @app.get('/aim/v41/node/hardware')
    async def v41_node_hardware(request: Request):
        _require_cluster(app, request)
        proc = await asyncio.to_thread(run_helper, ['hardware','status'], timeout=20)
        if proc.returncode != 0:
            raise HTTPException(500, (proc.stdout or proc.stderr or 'hardware status failed')[-2000:])
        try: return json.loads(proc.stdout or '{}')
        except Exception: return {'schema':'aim-hardware-enablement-v41','state':{'state':'unknown','detail':(proc.stdout or '')[-1600:]}}

    @app.get('/aim/v55/node/system-updates')
    async def v55_node_system_updates(request: Request):
        _require_cluster(app, request)
        return await asyncio.to_thread(_system_update_status)

    @app.post('/aim/v55/node/system-updates/{action}')
    async def v55_node_system_updates_action(action: str, request: Request):
        _require_cluster(app, request)
        action = str(action or '').strip().lower()
        if action not in {'check', 'install'}:
            raise HTTPException(400, 'System update action must be check or install')
        pending = next((
            job for job in app.state.jobs_v05.list()
            if str(job.get('kind') or '').startswith('system.updates.')
            and job.get('state') in {'queued', 'running'}
        ), None)
        if pending:
            raise HTTPException(409, f'System update operation already active on worker: {pending.get("id")}')
        job = app.state.jobs_v05.create(f'system.updates.{action}', {'target': getattr(app.state, 'node_id', None), 'owner': 'worker'})
        def work(job_id: str):
            message = 'Refreshing package metadata and checking for updates' if action == 'check' else 'Installing available system updates'
            app.state.jobs_v05.update(job_id, progress=15, message=message)
            result = _run_stream(app.state.jobs_v05, job_id, [HELPER, 'system', f'updates-{action}'])
            app.state.jobs_v05.update(job_id, progress=95, message='Refreshing system update status')
            result['system_updates'] = _system_update_status()
            return result
        app.state.jobs_v05.background(job, work)
        return job

    @app.post('/aim/v41/node/hardware/{action}')
    async def v41_node_hardware_action(action: str, request: Request):
        _require_cluster(app, request)
        action = action.strip().lower()
        if action not in {'retry','rescan','pause','resume'}:
            raise HTTPException(400, 'hardware action must be retry, rescan, pause, or resume')
        proc = await asyncio.to_thread(run_helper, ['hardware',action], timeout=25)
        if proc.returncode != 0:
            raise HTTPException(500, (proc.stdout or proc.stderr or 'hardware action failed')[-2000:])
        try: return json.loads(proc.stdout or '{}')
        except Exception: return {'accepted':True,'action':action,'plane':'maintenance'}

    @app.post('/aim/v05/node/compute/llama-rpc/{action}')
    async def v05_compute_rpc_action(action: str, request: Request):
        _require_cluster(app, request)
        action = action.strip().lower()
        if action not in {'install', 'uninstall', 'start', 'stop', 'restart'}:
            raise HTTPException(400, 'Unsupported compute backend action')
        if action in {'install', 'start', 'restart'} and not _unsafe_llama_rpc_allowed():
            raise HTTPException(409, 'Raw llama.cpp RPC is disabled by AIM OS commercial security policy. It is laboratory-only behind AIM_ALLOW_UNSAFE_LLAMA_RPC=1.')
        job = app.state.jobs_v05.create(f'compute.llama_rpc.{action}', {'backend': 'llama-rpc'})
        def work(job_id: str):
            app.state.jobs_v05.update(job_id, progress=20, message=f'{action.title()} llama.cpp RPC compute executor')
            result = _run_stream(app.state.jobs_v05, job_id, [HELPER, 'compute', action, 'llama_rpc'])
            result['compute'] = _compute_status(app)
            return result
        app.state.jobs_v05.background(job, work)
        return job


    @app.post('/aim/v06/node/compute/llama-worker/{action}')
    async def v06_compute_worker_action(action: str, request: Request):
        _require_cluster(app, request)
        action = action.strip().lower()
        if action not in {'install','uninstall','start','stop','restart'}:
            raise HTTPException(400, 'Unsupported llama worker action')
        owner=(getattr(app.state,'safety_v56',{}) or {}).get('owner') or {}
        if owner.get('request_id'):
            lease=_require_workload_lease(app,request,'backend-install')
            if lease.get('request_id')!=owner['request_id'] or action!='install':raise HTTPException(409,'Compute management cannot interrupt a different owner')
        job = app.state.jobs_v05.create(f'compute.llama_worker.{action}', {'backend':'llama-worker'})
        owner_request = str(owner.get('request_id') or '')
        def work(job_id: str):
            app.state.jobs_v05.update(job_id, progress=15, message=f'{action.title()} worker inference backend')
            args = [HELPER,'compute',action,'llama_worker']
            if action == 'install' and owner_request: args.append(owner_request)
            result = _run_stream(app.state.jobs_v05, job_id, args)
            result['execution'] = _execution_status()
            return result
        app.state.jobs_v05.background(job, work)
        return job

    @app.get('/aim/v06/node/execution/status')
    async def v06_execution_status(request: Request):
        _require_cluster(app, request)
        return await asyncio.to_thread(_execution_status)

    @app.get('/aim/v07/node/artifacts/{digest}')
    async def v07_artifact_status(digest: str, request: Request):
        _require_cluster(app, request)
        digest = digest.lower().strip()
        if not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise HTTPException(400, 'Invalid artifact SHA-256')
        target = _execution_cache_path(digest)
        partial=target.parent/('.'+digest+'.part')
        return {'sha256': digest, 'cached': target.is_file(), 'size': target.stat().st_size if target.is_file() else 0, 'path': str(target) if target.is_file() else None,'partial_bytes':partial.stat().st_size if partial.is_file() and not partial.is_symlink() else 0}

    @app.post('/aim/v07/node/artifacts/{digest}')
    async def v07_artifact_stage(digest: str, request: Request):
        lease = _require_workload_lease(app, request, 'artifact-stage')
        digest = digest.lower().strip()
        if not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise HTTPException(400, 'Invalid artifact SHA-256')
        claims = lease.get('claims') or {}
        if str(claims.get('sha256') or '').lower() != digest:
            raise HTTPException(409, 'Artifact digest does not match workload lease')
        expected = int(claims.get('size') or 0)
        if expected <= 0:
            raise HTTPException(400, 'Artifact workload lease requires a positive signed size')
        from .worker_cache_v59 import stage
        return await stage(request,lease,_execution_cache_path(digest),app.state.model_stage_lock_v59)

    @app.post('/aim/v06/node/execution/prepare')
    async def v06_execution_prepare(request: Request):
        lease = _require_workload_lease(app, request, 'execute-prepare')
        body = await request.json()
        if body.get('request_id') and lease.get('request_id') and str(body.get('request_id')) != str(lease.get('request_id')):
            raise HTTPException(409, 'Execution request ID does not match workload lease')
        request_id = str(body.get('request_id') or lease.get('request_id') or '').strip()
        if not request_id or len(request_id) > 128:
            raise HTTPException(400, 'Execution request ID is required')
        digest = str(body.get('artifact_sha256') or '').lower().strip()
        artifact_url = str(body.get('artifact_url') or '').strip()
        size = int(body.get('artifact_size') or 0)
        ctx = int(body.get('min_context_size') or body.get('context_size') or 0)
        peers = [str(x).strip() for x in (body.get('rpc_peers') or []) if str(x).strip()]
        claims = lease.get('claims') or {}
        if claims.get('model_sha256') and str(claims.get('model_sha256') or '').lower() != digest:
            raise HTTPException(409, 'Prepared model digest does not match workload lease')
        if claims.get('min_context') is not None and int(claims.get('min_context') or 0) != ctx:
            raise HTTPException(409, 'Prepared context requirement does not match workload lease')
        if claims.get('peer_count') is not None and int(claims.get('peer_count') or 0) != len(peers):
            raise HTTPException(409, 'Prepared secure-peer count does not match workload lease')
        if not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise HTTPException(400, 'Invalid artifact SHA-256')
        secure_fabric = str(os.getenv('AIM_SECURE_FABRIC','1')).strip().lower() not in {'0','false','no','off'}
        if artifact_url and not artifact_url.startswith(('http://','https://')):
            raise HTTPException(400, 'Invalid artifact URL')
        if ctx < 1:
            raise HTTPException(400, 'min_context_size must be at least 1 token')
        if not shutil.which('llama-server'):
            raise HTTPException(409, 'llama worker backend is not installed')
        target = _execution_cache_path(digest)
        if not target.is_file() or (size and target.stat().st_size != size):
            if secure_fabric:
                raise HTTPException(409, 'Model artifact is not present in the secure worker cache. Coordinator must stage it over mTLS before execution prepare.')
            if not artifact_url:
                raise HTTPException(400, 'Legacy artifact URL is required when secure fabric is disabled')
            tmp = target.with_name('.'+target.name+'.'+uuid.uuid4().hex+'.part')
            h = hashlib.sha256(); total = 0
            try:
                async with httpx.AsyncClient(timeout=None) as client:
                    async with client.stream('GET', artifact_url) as r:
                        r.raise_for_status()
                        with tmp.open('wb') as f:
                            async for chunk in r.aiter_bytes(1024*1024):
                                await asyncio.to_thread(f.write,chunk);h.update(chunk);total+=len(chunk)
            except Exception as exc:
                tmp.unlink(missing_ok=True)
                raise HTTPException(502, f'Model staging failed: {exc}')
            if h.hexdigest() != digest or (size and total != size):
                tmp.unlink(missing_ok=True)
                raise HTTPException(409, 'Staged model failed size/SHA-256 verification')
            tmp.replace(target)
        else:
            if await asyncio.to_thread(_verified_digest,target) != digest:
                target.unlink(missing_ok=True)
                raise HTTPException(409, 'Cached model digest mismatch; cache entry removed')
        workload=body.get('workload','chat')
        if workload not in {'chat','embeddings'} or (claims.get('workload') or 'chat')!=workload:raise HTTPException(409,'Prepared workload does not match its lease')
        rpc_csv = ','.join(peers)
        owner=(getattr(app.state,'safety_v56',{}) or {}).get('owner') or {}
        if owner.get('request_id')!=request_id or owner.get('role')!='leader':raise HTTPException(409,'A durable leader reservation is required before prepare')
        _claim_execution_reservation(app, request_id, digest)
        telemetry_store = getattr(app.state, 'inference_telemetry_v40', None)
        if telemetry_store is not None:
            telemetry_store.begin(request_id, str(body.get('model') or ''), int(body.get('estimated_prompt_tokens') or 0))
        try:
            meta=(await asyncio.to_thread(_execution_status)).get('meta') or {}
            reuse=workload=='chat' and meta.get('workload','chat')==workload and not peers and str(meta.get('model_path') or '')==str(target) and int(meta.get('min_context_size') or meta.get('context_size') or 0)>=ctx and await asyncio.to_thread(_service_active,'aim-os-execution-llama.service')
            if not reuse:p=await asyncio.to_thread(run_helper,['compute','prepare','llama_worker',str(target),str(ctx),rpc_csv]+([workload] if workload!='chat' else []),timeout=180)
            else:
                from .privileged_client_v14 import HelperResult
                p=HelperResult(0)
            if p.returncode != 0:
                raise HTTPException(502, (p.stdout+p.stderr)[-2400:])
            deadline=time.monotonic()+90
            async with httpx.AsyncClient(timeout=3) as client:
                while time.monotonic()<deadline:
                    try:
                        hr=await client.get('http://127.0.0.1:18081/health')
                        if hr.status_code == 200:
                            props=await client.get('http://127.0.0.1:18081/props')
                            props.raise_for_status()
                            pdata=props.json()
                            actual_ctx=int((((pdata.get('default_generation_settings') or {}).get('n_ctx')) or 0))
                            if actual_ctx < 1:
                                raise HTTPException(413, 'Worker llama.cpp started without any usable context capacity')
                            meta=(await asyncio.to_thread(_execution_status)).get('meta') or {}
                            if Path(str(meta.get('model_path') or '')).name != digest + '.gguf':
                                raise HTTPException(409, 'Worker execution metadata does not match the reserved model artifact')
                            current = _execution_reservation(app)
                            if current and str(current.get('request_id') or '') == request_id:
                                current = dict(current)
                                current['context_size'] = actual_ctx
                                current['model_context_limit'] = int(body.get('model_context_limit') or 0)
                                app.state.aim_v06_execution_reservation = current
                            if telemetry_store is not None:
                                telemetry_store.stage(request_id, 'ready', context_size=actual_ctx, secure_shard_peers=len(peers))
                            return {'ready':True,'model':body.get('model'),'artifact_sha256':digest,'context_size':actual_ctx,'minimum_context':ctx,'model_context_limit':int(body.get('model_context_limit') or 0),'rpc_peers':peers,'cache_path':str(target),'request_id':request_id}
                    except HTTPException:
                        raise
                    except Exception:
                        pass
                    await asyncio.sleep(1)
            raise HTTPException(504, 'Worker llama.cpp execution service did not become ready')
        except BaseException as exc:
            if telemetry_store is not None:
                try: telemetry_store.fail(request_id, str(exc))
                except Exception: pass
            release_report = await _release_execution_resources(request_id, 'prepare-failed')
            _finalize_execution_reservation(app, request_id, release_report)
            raise

    @app.post('/aim/v06/node/execution/chat')
    async def v06_execution_chat(request: Request):
        lease = _require_workload_lease(app, request, 'execute-chat')
        body = await request.json()
        if body.get('request_id') and lease.get('request_id') and str(body.get('request_id')) != str(lease.get('request_id')):
            raise HTTPException(409, 'Inference request ID does not match workload lease')
        request_id = str(body.get('request_id') or lease.get('request_id') or '').strip()
        if not request_id or len(request_id) > 128:
            raise HTTPException(400, 'Inference request ID is required')
        claims = lease.get('claims') or {}
        digest = str(claims.get('model_sha256') or '').lower().strip()
        if digest and not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise HTTPException(409, 'Inference workload lease contains an invalid model digest')
        reservation = _start_reserved_execution_chat(app, request_id, digest)
        active_inference = getattr(app.state, 'aim_v06_active_inference', None)
        if not isinstance(active_inference, set):
            active_inference = set(); app.state.aim_v06_active_inference = active_inference
        # Keep each HTTP execution distinct even if a client accidentally retries the
        # same request ID; the reservation gate above rejects overlapping retries.
        active_key = f'{request_id}:{uuid.uuid4().hex[:12]}'
        active_inference.add(active_key)
        telemetry_store = getattr(app.state, 'inference_telemetry_v40', None)
        tracker_stop: asyncio.Event | None = None
        tracker_task: asyncio.Task | None = None
        telemetry_finalized = False
        response_data: dict[str, Any] | None = None
        try:
            if not await asyncio.to_thread(_service_active, 'aim-os-execution-llama.service'):
                raise HTTPException(409, 'Worker execution service is not running')
            expected_digest = str(reservation.get('artifact_sha256') or '')
            meta = (await asyncio.to_thread(_execution_status)).get('meta') or {}
            if Path(str(meta.get('model_path') or '')).name != expected_digest + '.gguf':
                raise HTTPException(409, 'Worker execution service is not bound to the reserved model artifact')
            workload=body.get('workload','chat')
            if (claims.get('workload') or 'chat')!=workload or meta.get('workload','chat')!=workload:raise HTTPException(409,'Execution workload does not match prepared engine and lease')
            if workload=='embeddings':
                inputs=body.get('input')
                if not (isinstance(inputs,str) or isinstance(inputs,list) and inputs and len(inputs)<=1024 and all(isinstance(x,str) for x in inputs)):
                    raise HTTPException(400,'Invalid embedding input')
                async with httpx.AsyncClient(timeout=900,trust_env=False) as client:
                    result=await client.post('http://127.0.0.1:18081/v1/embeddings',json={'input':inputs,'encoding_format':'float'})
                    if not result.is_success:raise HTTPException(result.status_code,result.text[:1200])
                    response_data=result.json()
                if not isinstance(response_data.get('data'),list):raise HTTPException(502,'Inference engine did not return embeddings')
                response_data['worker']={'node_id':getattr(app.state,'node_id',None),'plane':'compute'}
                if telemetry_store is not None:
                    usage=response_data.get('usage') or {}
                    telemetry_store.finish(request_id,prompt_tokens=int(usage.get('prompt_tokens') or 0),completion_tokens=0)
                    telemetry_finalized=True
                return response_data
            from .streaming_v56 import generation_options
            from .tool_call_guard_v23 import options_for_backend,upstream_error,validate_completion,ToolResponseError
            payload={**options_for_backend(generation_options(body)),'messages':body.get('messages') or [],'stream':False}
            requested_max = body.get('max_tokens')
            try:
                requested_max_int = int(requested_max) if requested_max is not None else -1
            except Exception:
                requested_max_int = -1
            allocated_ctx = int(reservation.get('context_size') or 0)
            model_ctx = int(reservation.get('model_context_limit') or 0)
            input_tokens = 0
            available_generation = 0
            effective_max = -1
            try:
                async with httpx.AsyncClient(timeout=900) as client:
                    # b10434 exposes a tokenizer/template-aware chat input counter.
                    # It is authoritative for admission; the coordinator's byte-based
                    # estimate remains telemetry only and can never reject a request.
                    try:
                        cr = await client.post(
                            'http://127.0.0.1:18081/v1/chat/completions/input_tokens',
                            json={**payload,'stream':False},
                            timeout=30,
                        )
                        if cr.is_success:
                            input_tokens = int((cr.json() or {}).get('input_tokens') or 0)
                    except Exception:
                        input_tokens = 0
                    capacity = _context_capacity_policy(allocated_ctx, input_tokens, requested_max_int)
                    available_generation = int(capacity['available_generation_tokens'])
                    effective_max = int(capacity['effective_max_tokens'])
                    if effective_max > 0:
                        # max_tokens is a caller ceiling, not a demanded reservation.
                        # It is reduced only when the exact remaining runtime context is
                        # smaller; if token counting is unavailable, llama.cpp decides.
                        payload['max_tokens'] = effective_max
                    baseline = await _read_execution_metrics()
                    if telemetry_store is not None:
                        telemetry_store.stage(request_id, 'prompt-eval', started_at=time.time(), prompt_tokens_consumed=max(0, input_tokens))
                        telemetry_store.update_live(request_id, prompt_tokens=max(0, input_tokens), completion_tokens=0)
                        tracker_stop = asyncio.Event()
                        tracker_task = asyncio.create_task(_track_execution_tokens(app, request_id, max(0, input_tokens), baseline, tracker_stop))
                    r=await client.post('http://127.0.0.1:18081/v1/chat/completions',json=payload)
                    if not r.is_success:
                        detail=r.text[:2400]
                        normalized_status,normalized_detail=upstream_error(r.status_code,detail,payload.get('tools'))
                        if normalized_status==422:
                            raise HTTPException(422,normalized_detail)
                        low=detail.lower()
                        if r.status_code in {400, 413, 422} and ('context' in low or 'too many tokens' in low or 'token limit' in low):
                            raise HTTPException(413,
                                f'Request cannot fit in the worker/model context capacity (allocated={allocated_ctx or "unknown"}, input_tokens={input_tokens or "unknown"}, model_advertised={model_ctx or "unknown"}): {detail}'
                            )
                        raise HTTPException(r.status_code,detail)
                    data=r.json()
                    try:validate_completion(data,payload.get('tools'),payload.get('tool_choice'))
                    except ToolResponseError as exc:raise HTTPException(422,str(exc)) from exc
            except HTTPException:
                raise
            except Exception as exc:
                raise HTTPException(502,f'Worker inference transport failed: {exc}')
            if body.get('_cache_enabled'):
                from .cache_v56 import save_worker_snapshot
                async with httpx.AsyncClient(timeout=30) as kv_client:data['kv_snapshot']=await save_worker_snapshot(kv_client,request_id)
            timings=data.get('timings') or {}; usage=data.get('usage') or {}
            try:
                final_prompt = int(usage.get('prompt_tokens') or timings.get('prompt_n') or input_tokens or 0)
            except Exception:
                final_prompt = max(0, input_tokens)
            try:
                final_completion = int(usage.get('completion_tokens') or timings.get('predicted_n') or 0)
            except Exception:
                final_completion = 0
            final_prompt_tps = timings.get('prompt_per_second')
            final_generation_tps = timings.get('predicted_per_second')
            if not usage:
                usage = {'prompt_tokens': final_prompt, 'completion_tokens': final_completion, 'total_tokens': final_prompt + final_completion}
                data['usage'] = usage
            if telemetry_store is not None:
                final_record = telemetry_store.finish(
                    request_id, prompt_tokens=final_prompt, completion_tokens=final_completion,
                    prompt_tps=final_prompt_tps, generation_tps=final_generation_tps,
                )
                telemetry_finalized = True
            else:
                final_record = {}
            data['metrics']={'prompt_tps':final_prompt_tps,'generation_tps':final_generation_tps,'timings':timings,'usage':usage}
            data['token_telemetry'] = final_record
            data['worker']={'name':getattr(app.state,'name',None),'node_id':getattr(app.state,'node_id',None),'plane':'compute'}
            data['capacity']={
                'input_tokens': input_tokens,
                'available_generation_tokens': available_generation,
                'requested_max_tokens': requested_max_int,
                'effective_max_tokens': effective_max,
                'token_limit_policy': 'no-aim-os-token-ceiling',
            }
            data['request_id']=request_id
            response_data = data
            return data
        except BaseException as exc:
            if telemetry_store is not None and not telemetry_finalized:
                try:
                    telemetry_store.fail(request_id, str(exc), state=('cancelled' if isinstance(exc, asyncio.CancelledError) else 'failed'))
                    telemetry_finalized = True
                except Exception:
                    pass
            raise
        finally:
            if tracker_stop is not None:
                tracker_stop.set()
            if tracker_task is not None:
                try:
                    await asyncio.wait_for(tracker_task, timeout=1.5)
                except BaseException:
                    tracker_task.cancel()
            if response_data is not None and int(body.get('_warm_idle_seconds') or 0)>0:
                release_report={'released':False,'retained_model':True}
                current=_execution_reservation(app)
                if current:current['chat_active']=False
            else:release_report=await _release_execution_resources(request_id,'request-finalize')
            if response_data is not None:
                response_data['resource_release'] = release_report
            active_inference.discard(active_key)
            # Fail closed for reuse: retain the slot whenever the execution
            # cgroup could not be proven empty. A coordinator release retry can
            # clear it later; a new prepare cannot start on top of residual state.
            if not release_report.get('retained_model'):_finalize_execution_reservation(app,request_id,release_report)

    @app.post('/aim/v06/node/execution/release')
    async def v06_execution_release(request: Request):
        _require_cluster(app, request)
        body=await request.json();rid=str(body.get('request_id') or '')
        current=_execution_reservation(app)
        if not rid or (current and current.get('request_id')!=rid):raise HTTPException(409,'Stale release cannot stop another owner')
        report = await _release_execution_resources(rid, 'coordinator-finalize')
        released = _finalize_execution_reservation(app, rid, report)
        if not released:
            raise HTTPException(500, {'message':'Worker execution resources could not be verified released','resource_release':report})
        return report

    @app.post('/aim/v06/node/execution/stop')
    async def v06_execution_stop(request: Request):
        _require_cluster(app, request)
        report = await _release_execution_resources('', 'coordinator-stop')
        telemetry_store = getattr(app.state, 'inference_telemetry_v40', None)
        if telemetry_store is not None:
            try:
                current = telemetry_store.snapshot().get('current') or {}
                current_id = str(current.get('request_id') or '')
                if current_id:
                    telemetry_store.fail(current_id, 'Execution stopped before completion', state='interrupted')
            except Exception:
                pass
        released = _finalize_execution_reservation(app, None, report)
        if not released:
            raise HTTPException(500, {'message':'Execution stop could not verify all worker resources released','resource_release':report})
        return {'stopped':True,'resource_release':report}

    @app.post('/aim/v15/workloads/{request_id}/cancel')
    async def v15_workload_cancel(request_id: str, request: Request):
        lease = _require_workload_lease(app, request, 'workload-cancel')
        if lease.get('request_id') and str(lease.get('request_id')) != request_id:
            raise HTTPException(409, 'Cancellation request ID does not match workload lease')
        release_report = await _release_execution_resources(request_id, 'cancelled')
        telemetry_store = getattr(app.state, 'inference_telemetry_v40', None)
        if telemetry_store is not None:
            try: telemetry_store.fail(request_id, 'Cancelled by coordinator', state='cancelled')
            except Exception: pass
        released = _finalize_execution_reservation(app, request_id, release_report)
        if not released:
            raise HTTPException(500, {'message':'Cancellation could not verify all worker resources released','resource_release':release_report})
        recovery = getattr(app.state, 'recovery_v15', None)
        if recovery and request_id in recovery.data:
            try: recovery.update(request_id, state='cancelled', cancelled_at=time.time())
            except Exception: pass
        return {'cancelled':True,'request_id':request_id,'worker':getattr(app.state,'node_id',None)}

    @app.post('/aim/v06/node/cache/artifacts/{digest}/purge')
    async def v06_cache_artifact_purge(digest: str, request: Request):
        _require_cluster(app, request)
        if not re.fullmatch(r'[0-9a-f]{64}', digest): raise HTTPException(400,'invalid digest')
        target=_execution_cache_path(digest); before=target.stat().st_size if target.is_file() else 0; target.unlink(missing_ok=True)
        return {'purged':True,'freed_bytes':before,'digest':digest}

    @app.post('/aim/v15/node/ha/configure')
    async def v15_node_ha_configure(request: Request):
        _require_cluster(app, request)
        body = await request.json()
        enabled = bool(body.get('enabled'))
        auto = bool(body.get('auto_failover', enabled))
        witness = str(body.get('witness') or '-')
        witness_token = str(body.get('witness_token') or '-')
        proc = await asyncio.to_thread(run_helper, ['unit','ha-configure','1' if enabled else '0','1' if auto else '0',witness,witness_token], timeout=20)
        if proc.returncode != 0:
            raise HTTPException(500, (proc.stderr or proc.stdout or 'HA configuration failed')[:1600])
        try: result=json.loads(proc.stdout)
        except Exception: result={'configured':True,'detail':proc.stdout.strip()}
        return result

    @app.get('/aim/v06/node/role')
    async def v06_node_role(request: Request):
        _require_cluster(app, request)
        return {'role':os.getenv('AIM_OS_ROLE','worker'),'mode':os.getenv('AIM_OS_MODE','cluster'),'transition_capable':True}

    @app.post('/aim/v06/node/role/{role_name}')
    async def v06_node_role_set(role_name: str, request: Request):
        _require_cluster(app, request)
        role_name=role_name.strip().lower()
        if role_name not in {'worker','solo','coordinator'}: raise HTTPException(400,'role must be worker, solo, or coordinator')
        p=await asyncio.to_thread(run_helper, ['unit','convert',role_name], timeout=120)
        if p.returncode!=0: raise HTTPException(500,(p.stdout+p.stderr)[-1600:])
        return {'accepted':True,'role':role_name,'restart_pending':True}

    @app.get('/aim/v32/node/network')
    async def v32_node_network(request: Request):
        _require_cluster(app, request)
        proc = await asyncio.to_thread(run_helper, ['network', 'status'], timeout=15)
        if proc.returncode != 0:
            raise HTTPException(500, (proc.stdout or 'network status failed')[-1600:])
        try:
            data = json.loads(proc.stdout or '{}')
        except Exception:
            data = {'manager': 'unknown', 'interfaces': [], 'detail': (proc.stdout or '')[-1600:]}
        data['node_id'] = getattr(app.state, 'node_id', None)
        data['name'] = getattr(app.state, 'name', None)
        data['role'] = 'worker'
        return data

    @app.post('/aim/v32/node/network/apply')
    async def v32_node_network_apply(request: Request):
        _require_cluster(app, request)
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400, 'network configuration must be an object')
        proc = await asyncio.to_thread(run_helper, ['network', 'apply'], timeout=60, stdin_text=json.dumps(body, separators=(',', ':')))
        if proc.returncode != 0:
            raise HTTPException(500, (proc.stdout or 'network configuration failed')[-2400:])
        try:
            return json.loads(proc.stdout or '{}')
        except Exception:
            return {'accepted': True, 'detail': (proc.stdout or '')[-2400:]}

    @app.post('/aim/v32/node/network/commit/{transaction_id}')
    async def v32_node_network_commit(transaction_id: str, request: Request):
        _require_cluster(app, request)
        proc = await asyncio.to_thread(run_helper, ['network', 'commit', transaction_id], timeout=20)
        if proc.returncode != 0:
            raise HTTPException(500, (proc.stdout or 'network commit failed')[-1600:])
        try:
            return json.loads(proc.stdout or '{}')
        except Exception:
            return {'committed': True, 'transaction_id': transaction_id}

    @app.post('/aim/v32/node/network/rollback/{transaction_id}')
    async def v32_node_network_rollback(transaction_id: str, request: Request):
        _require_cluster(app, request)
        proc = await asyncio.to_thread(run_helper, ['network', 'rollback', transaction_id], timeout=40)
        if proc.returncode != 0:
            raise HTTPException(500, (proc.stdout or 'network rollback failed')[-1600:])
        try:
            return json.loads(proc.stdout or '{}')
        except Exception:
            return {'rolled_back': True, 'transaction_id': transaction_id}

    @app.get('/aim/v05/node/cache')
    async def v05_cache(request: Request):
        _require_cluster(app, request)
        return {'root': str(CACHE_ROOT), 'bytes': _dir_size(CACHE_ROOT), 'disposable': True}

    @app.post('/aim/v05/node/cache/purge')
    async def v05_cache_purge(request: Request):
        _require_cluster(app, request)
        job = app.state.jobs_v05.create('compute.cache.purge', {'root': str(CACHE_ROOT)})
        def work(job_id: str):
            return _run_stream(app.state.jobs_v05, job_id, [HELPER, 'compute', 'purge-cache'])
        app.state.jobs_v05.background(job, work)
        return job

    # Compatibility reads make the new ownership model explicit. Mutating legacy
    # endpoints are blocked so an old UI/client cannot reinstall state on workers.
    @app.get('/aim/v05/node/runtimes')
    async def v05_legacy_runtimes(request: Request):
        _require_cluster(app, request)
        return {'items': [], 'plane': 'compute', 'message': 'Persistent runtimes are coordinator-owned. See /aim/v05/node/compute.'}

    @app.post('/aim/v05/node/runtimes/{runtime_id}/{action}')
    async def v05_legacy_runtime_action(runtime_id: str, action: str, request: Request):
        _require_cluster(app, request); _blocked('Runtime management')

    @app.get('/aim/v05/node/models')
    async def v05_legacy_models(request: Request):
        _require_cluster(app, request)
        return {'items': [], 'plane': 'compute', 'message': 'Persistent models are coordinator-owned.'}

    @app.post('/aim/v05/node/models/pull')
    async def v05_legacy_model_pull(request: Request):
        _require_cluster(app, request); _blocked('Model management')

    @app.post('/aim/v05/node/models/delete')
    async def v05_legacy_model_delete(request: Request):
        _require_cluster(app, request); _blocked('Model management')

    @app.get('/aim/v05/node/apps')
    async def v05_legacy_apps(request: Request):
        _require_cluster(app, request)
        return {'items': [], 'plane': 'compute', 'message': 'Applications are coordinator-owned.'}

    @app.post('/aim/v05/node/apps/install')
    async def v05_legacy_app_install(request: Request):
        _require_cluster(app, request); _blocked('Application management')

    @app.post('/aim/v05/node/apps/{app_id}/{action}')
    async def v05_legacy_app_action(app_id: str, action: str, request: Request):
        _require_cluster(app, request); _blocked('Application management')

    @app.post('/aim/v05/node/playground/chat')
    async def v05_legacy_chat(request: Request):
        _require_cluster(app, request); _blocked('User-facing inference')

    @app.get('/aim/v05/node/jobs')
    async def v05_jobs(request: Request):
        _require_cluster(app, request)
        return {'items': app.state.jobs_v05.list(), 'plane': 'compute'}

    @app.get('/aim/v05/node/jobs/{job_id}')
    async def v05_job(job_id: str, request: Request):
        _require_cluster(app, request)
        job = app.state.jobs_v05.get(job_id)
        if not job:
            raise HTTPException(404, 'Job not found')
        return job

    @app.get('/aim/v05/node/diagnostics')
    async def v05_diagnostics(request: Request):
        _require_cluster(app, request)
        def cmd(args: list[str]):
            try:
                p = subprocess.run(args, capture_output=True, text=True, timeout=5)
                return {'exit_code': p.returncode, 'stdout': (p.stdout or '')[-12000:], 'stderr': (p.stderr or '')[-4000:]}
            except Exception as exc:
                return {'exit_code': -1, 'stdout': '', 'stderr': str(exc)}
        return {
            'timestamp': time.time(), 'role': 'worker', 'plane': 'compute',
            'node_id': getattr(app.state, 'node_id', None), 'name': getattr(app.state, 'name', None),
            'agent_service_active': await asyncio.to_thread(_service_active, 'aim-mesh-agent.service'),
            'network': cmd(['ip', '-br', 'addr']), 'routes': cmd(['ip', '-4', 'route']), 'disk': cmd(['df', '-h', '/']),
            'compute': await asyncio.to_thread(_compute_status, app), 'recent_jobs': app.state.jobs_v05.list()[:20],
        }

    @app.get('/aim/v05/node/benchmark')
    async def v05_benchmark(request: Request):
        _require_cluster(app, request)
        descriptor = getattr(app.state, 'last_resource_descriptor', {}) or {}
        return {
            'node_id': getattr(app.state, 'node_id', None), 'name': getattr(app.state, 'name', None),
            'role': 'worker', 'plane': 'compute', 'resource_descriptor': _jsonable(descriptor),
            'compute': await asyncio.to_thread(_compute_status, app), 'timestamp': time.time(),
        }
