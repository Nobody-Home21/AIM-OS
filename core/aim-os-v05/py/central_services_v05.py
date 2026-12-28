from __future__ import annotations
from . import role_policy_v59 as node_policy
from . import runtime_policy_v62 as runtime_policy
from . import librechat_v63

import asyncio
import base64
import json
import os
import re
import shutil
import stat
import subprocess
import threading
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import httpx
from fastapi import HTTPException
from .privileged_client_v14 import run_helper, stream_helper

V05_VERSION = '0.8.1'


def _aim_env_value(key: str) -> str:
    # The client/interface key is intentionally file-authoritative so an administrator
    # can rotate it without restarting the coordinator process. Other boot identity
    # values retain environment-first semantics.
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
HELPER = '/usr/local/sbin/aim-os-node-helper-v05'
MODEL_ROOT = Path('/var/lib/aim-os/models')
APP_ROOT = Path('/var/lib/aim-os/apps')
STATE_ROOT = Path('/var/lib/aim-os')
INTERFACE_ROOT = Path('/opt/aim-os/interfaces')
AGENT_ROOT = Path('/var/lib/aim-os/agents')
LLAMA_MODEL_ROOT = MODEL_ROOT / 'llama.cpp'
OLLAMA_MODEL_ROOT = MODEL_ROOT / 'ollama'
LLAMA_MODEL_REGISTRY = LLAMA_MODEL_ROOT / 'registry.json'
ACTIVE_MODELS_PATH = MODEL_ROOT / 'active-models.json'
CONSUMER_SYNC_PATH = MODEL_ROOT / 'consumer-sync.json'
MODEL_DELETE_RECEIPT = MODEL_ROOT / 'last-delete.json'
ARTIFACT_INDEX_PATH = MODEL_ROOT / 'artifacts-v06.json'
SYSTEM_UPDATES_PATH = STATE_ROOT / 'system-updates-v55.json'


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
    """Extract the most actionable bounded diagnostic from streamed command output."""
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


class JobCancelled(Exception):
    """An explicitly cancelled operation; separate from an execution failure."""
    pass


class JobStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (STATE_ROOT / 'jobs-v05.json')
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
                job['message'] = 'Interrupted by coordinator restart'
        self.save()

    def save(self) -> None:
        with self.lock:
            ordered = sorted(self.jobs.values(), key=lambda x: float(x.get('created_at', 0)), reverse=True)[:500]
            self.jobs = {j['id']: j for j in ordered}
            _atomic_write(self.path, self.jobs)

    def create(self, kind: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        now = time.time()
        job = {
            'id': 'job-' + uuid.uuid4().hex[:12],
            'kind': kind,
            'plane': 'control-storage',
            'owner': 'coordinator',
            'state': 'queued',
            'progress': 0,
            'message': 'Queued',
            'created_at': now,
            'started_at': None,
            'finished_at': None,
            'payload': payload or {},
            'logs': [],
            'result': None,
            'error': None,
        }
        with self.lock:
            self.jobs[job['id']] = job
            self.save()
        return dict(job)

    def update(self, job_id: str, **fields: Any) -> None:
        with self.lock:
            if job_id not in self.jobs:
                return
            self.jobs[job_id].update(fields)
            self.save()

    def log(self, job_id: str, line: str) -> None:
        line = str(line).rstrip('\n')[:4000]
        if not line:
            return
        with self.lock:
            if job_id not in self.jobs:
                return
            logs = self.jobs[job_id].setdefault('logs', [])
            logs.append({'ts': time.time(), 'line': line})
            del logs[:-500]
            self.save()

    def list(self) -> list[dict[str, Any]]:
        with self.lock:
            return sorted((dict(v) for v in self.jobs.values()), key=lambda x: float(x.get('created_at', 0)), reverse=True)

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self.lock:
            value = self.jobs.get(job_id)
            return dict(value) if value else None

    def background(self, job: dict[str, Any], fn: Callable[[str], Any]) -> None:
        job_id = job['id']

        def runner() -> None:
            self.update(job_id, state='running', progress=5, message='Running', started_at=time.time())
            try:
                result = fn(job_id)
                self.update(job_id, state='succeeded', progress=100, message='Completed', result=_jsonable(result), finished_at=time.time())
            except JobCancelled:
                self.update(job_id,state='cancelled',progress=100,message='Cancelled by operator',error=None,finished_at=time.time())
            except Exception as exc:
                self.log(job_id, f'ERROR: {exc}')
                detail = str(exc).strip() or exc.__class__.__name__
                self.update(job_id, state='failed', progress=100, message=_job_failure_message(exc), error=detail[:8000], finished_at=time.time())

        threading.Thread(target=runner, name=f'aim-central-{job_id}', daemon=True).start()


def _run_stream(job_store: JobStore, job_id: str, args: list[str], *, helper_stdin_text: str | None = None) -> dict[str, Any]:
    if args and args[0] == HELPER:
        helper_args = args[1:]
        job_store.log(job_id, '+ privileged-helper ' + ' '.join(helper_args))
        last_status_at = 0.0
        def record(line: str) -> None:
            nonlocal last_status_at
            job_store.log(job_id, line)
            summary = re.sub(r'\s+', ' ', str(line or '')).strip()
            now = time.monotonic()
            if summary and (summary.startswith('ERROR:') or now - last_status_at >= 1.5):
                job_store.update(job_id, message=summary[:900])
                last_status_at = now
        # Source compilation, especially GPU backends, can legitimately exceed one
        # hour on lower-core or thermally constrained systems. The local broker still
        # enforces a hard bounded timeout and serializes privileged operations.
        result = stream_helper(helper_args, record, timeout=14400, stdin_text=helper_stdin_text)
        if result.returncode != 0:
            detail = _failure_detail(result.stdout)
            suffix = f': {detail}' if detail else ''
            raise RuntimeError(f'Privileged helper failed with exit code {result.returncode}{suffix}')
        return {'exit_code': result.returncode}
    if helper_stdin_text is not None:
        raise RuntimeError('stdin payload is supported only for the privileged helper transport')
    job_store.log(job_id, '+ ' + ' '.join(args))
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    output_tail: list[str] = []
    if proc.stdout:
        for line in proc.stdout:
            job_store.log(job_id, line)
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


def _command_version(command: list[str]) -> str | None:
    try:
        p = subprocess.run(command, capture_output=True, text=True, timeout=4)
        text = (p.stdout or p.stderr or '').strip().splitlines()
        return text[0][:180] if text else None
    except Exception:
        return None


def _http_ok(url: str, timeout: float = 1.5) -> bool:
    try:
        r = httpx.get(url, timeout=timeout, trust_env=False)
        return 200 <= r.status_code < 400
    except Exception:
        return False


def system_update_status() -> dict[str, Any]:
    default = {
        'schema': 'aim-os-system-updates-v55', 'state': 'never_checked',
        'hostname': os.uname().nodename if hasattr(os, 'uname') else '',
        'role': _aim_env_value('AIM_OS_ROLE') or 'solo', 'package_manager': 'unknown',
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
    return default


def _binary_resolves_under(binary: str | None, root: Path) -> bool:
    if not binary:
        return False
    try:
        resolved = Path(binary).resolve(strict=False)
        managed = root.resolve(strict=False)
        return resolved == managed or managed in resolved.parents
    except Exception:
        return False


def runtime_status() -> list[dict[str, Any]]:
    physical=runtime_policy.installed()
    ollama_binary=runtime_policy.binary('ollama')
    ollama_installed = physical['ollama']
    explicit=node_policy.load()
    ollama_service = _service_active('ollama.service') if ollama_installed else False
    ollama_api = _http_ok('http://127.0.0.1:11434/api/version') if ollama_installed else False
    ollama_version = _command_version([ollama_binary, '--version']) if ollama_binary else None
    if ollama_api:
        try:
            r = httpx.get('http://127.0.0.1:11434/api/version', timeout=1.5)
            ollama_version = r.json().get('version') or ollama_version
        except Exception:
            pass
    docker_installed = physical['docker']
    docker_service = _service_active('docker.service') if docker_installed else False
    llama_unified = next((str(p) for p in runtime_policy.candidates('llama_cpp') if p.name=='llama' and runtime_policy.executable(p)),None)
    llama_cli = shutil.which('llama-cli') or llama_unified
    llama_server = shutil.which('llama-server')
    llama_service = _service_active('aim-os-llama.service') if llama_server else False
    llama_api = _http_ok('http://127.0.0.1:8081/models') if llama_service else False
    runtime_layout_path = runtime_policy.LLAMA_ROOT / '.aim-os-runtime-layout.json'
    try:
        runtime_layout = json.loads(runtime_layout_path.read_text(encoding='utf-8')) if runtime_layout_path.is_file() else {}
    except Exception:
        runtime_layout = {}
    llama_managed = _binary_resolves_under(llama_unified, runtime_policy.LLAMA_ROOT)
    llama_runtime_ready = bool(
        llama_managed and
        runtime_layout.get('build_tree_relocatable') is True and
        runtime_layout.get('loader_contract') == '$ORIGIN'
    )
    llama_https = bool(llama_managed and runtime_policy.safe_file(runtime_policy.LLAMA_ROOT / '.aim-os-https-enabled') and llama_runtime_ready)
    cluster_mode = bool(explicit) or str(os.getenv('AIM_OS_MODE', 'solo')).strip().lower() == 'cluster'
    llama_installed = physical['llama_cpp']
    llama_management_ready = bool(llama_managed and llama_https and llama_runtime_ready)
    llama_execution_state = (
        'disabled-by-cluster-policy' if cluster_mode and llama_management_ready else
        'management-tooling-missing' if cluster_mode else
        'running' if llama_api else
        'stopped' if llama_installed else
        'missing'
    )
    llama_summary = (
        'Coordinator GGUF management toolchain; cluster inference executes on approved workers.'
        if cluster_mode else
        'Recommended standalone inference engine with a managed AIM OS router. Ollama is not required.'
    )
    llama_detail = (
        'Cluster policy intentionally keeps the coordinator llama.cpp inference service stopped. The coordinator owns the authoritative GGUF library and securely stages model artifacts to approved workers. Workers start their loopback execution leader on 127.0.0.1:18081 on demand for a request; raw network llama.cpp RPC remains disabled.'
        if cluster_mode else
        'AIM OS uses llama.cpp router mode on 127.0.0.1:8081 with runtime-authoritative context fitting. Managed Hugging Face pulls require a TLS-enabled build and a GGUF-compatible repository. Ollama is an alternative first-class model catalog/runtime when installed.'
    )
    items = [
        {
            'id': 'llama_cpp', 'name': 'llama.cpp', 'kind': 'llm-runtime', 'owner': 'coordinator', 'plane': 'control-storage',
            'installed': llama_installed, 'running': llama_service, 'healthy': llama_api, 'https_supported': llama_https,
            'management_tooling_ready': llama_management_ready,
            'runtime_loader_ready': llama_runtime_ready,
            'runtime_layout': runtime_layout,
            'version': _command_version([llama_unified or llama_cli, '--version']) if (llama_runtime_ready and (llama_unified or llama_cli)) else None,
            'managed': True, 'service_managed': True, 'rpc_capable': True, 'recommended': True, 'optional': True,
            'endpoint': 'http://127.0.0.1:8081',
            'local_execution_allowed': not cluster_mode,
            'execution_scope': 'approved-workers' if cluster_mode else 'local-unit',
            'execution_state': llama_execution_state,
            'worker_execution_endpoint': 'http://127.0.0.1:18081' if cluster_mode else None,
            'summary': llama_summary,
            'detail': llama_detail,
            'model_store': str(LLAMA_MODEL_ROOT),
            'capabilities': ['chat', 'gguf', 'managed-hf-pulls', 'openai-compatible-server', 'router-mode', 'distributed-rpc-client'],
        },
        {
            'id': 'ollama', 'name': 'Ollama', 'kind': 'llm-runtime', 'owner': 'coordinator', 'plane': 'control-storage',
            'installed': ollama_installed, 'running': ollama_service, 'healthy': bool(ollama_binary) if explicit else ollama_api, 'version': ollama_version,
            'managed': True, 'service_managed': not bool(explicit), 'daemonless':bool(explicit), 'endpoint': None if explicit else 'http://127.0.0.1:11434', 'recommended': False, 'optional': True,
            'local_execution_allowed': not cluster_mode,
            'execution_scope': 'approved-workers-via-gguf-bridge' if cluster_mode else 'local-unit',
            'execution_state': ('missing' if not ollama_installed else 'installed-management-only' if explicit else 'management-catalog-ready' if cluster_mode and ollama_api else 'management-catalog-stopped' if cluster_mode and ollama_installed else 'running' if ollama_api else 'stopped' if ollama_installed else 'missing'),
            'summary': ('Optional Ollama CLI and daemonless model library; install explicitly before use.' if explicit else 'Ollama Library catalog/storage runtime; Cluster execution is securely bridged to approved AIM llama.cpp workers.' if cluster_mode else 'Optional Ollama-native model catalog and inference runtime.'),
            'detail': ('Not preinstalled. Explicit installation adds the Ollama CLI without starting a serving process on the Orchestrator. Compatible model blobs are downloaded from the public registry and inference executes only on Collaborators. Uninstall preserves models.' if explicit else 'The coordinator may keep Ollama bound to loopback for search, pulls and authoritative model storage. In Cluster mode, compatible GGUF model blobs are staged through the AIM mTLS fabric and executed by approved workers; Ollama itself is never exposed as a multi-host RPC service.' if cluster_mode else 'Use Ollama Library names such as qwen3:4b. AIM OS applies the same hardware-fit and model-selection policy used by the GGUF browser.'),
            'model_store': str(OLLAMA_MODEL_ROOT), 'capabilities': ['chat', 'embeddings', 'ollama-api', 'managed-model-pulls', 'model-browser', 'gguf-storage', 'cluster-gguf-bridge'],
        },
        {
            'id': 'docker', 'name': 'Docker Engine', 'kind': 'app-runtime', 'owner': 'coordinator', 'plane': 'control-storage',
            'installed': docker_installed, 'running': docker_service, 'healthy': docker_service,
            'version': _command_version(['docker', '--version']) if docker_installed else None,
            'managed': True, 'service_managed': True, 'recommended': False, 'optional': True,
            'summary': 'Optional container runtime. Open WebUI can be installed natively without Docker.',
            'detail': 'Keep Docker only for OCI applications or agent sandboxing that explicitly needs it.',
            'capabilities': ['oci-apps', 'optional-agent-sandbox'],
        },
    ]
    for item in items:
        item['inventory_errors']=runtime_policy.probe_errors(item['id'])
        item['installed_paths']=runtime_policy.evidence(item['id'])
        item['conflicts']=[name for name,present in physical.items() if present and name!=item['id']]
        item['install_blocked']=bool(item['conflicts'])
        item['exclusive_runtime_policy']=True
    return items


def _ollama_manifest_path(name: str) -> Path | None:
    raw = str(name or '').strip()
    if not raw:
        return None
    base, tag = (raw.rsplit(':', 1) + ['latest'])[:2] if ':' in raw.rsplit('/', 1)[-1] else (raw, 'latest')
    parts = [x for x in base.split('/') if x]
    if len(parts) == 1:
        namespace, model = 'library', parts[0]
    elif len(parts) == 2:
        namespace, model = parts
    else:
        return None
    candidates = [
        OLLAMA_MODEL_ROOT / 'manifests' / 'registry.ollama.ai' / namespace / model / tag,
        Path.home() / '.ollama' / 'models' / 'manifests' / 'registry.ollama.ai' / namespace / model / tag,
        Path('/usr/share/ollama/.ollama/models/manifests/registry.ollama.ai') / namespace / model / tag,
    ]
    return next((x for x in candidates if x.is_file()), None)


def _ollama_manifest_artifacts(name: str) -> list[dict[str, Any]]:
    manifest = _ollama_manifest_path(name)
    if manifest is None:
        return []
    try:
        data = json.loads(manifest.read_text(encoding='utf-8'))
    except Exception:
        return []
    blob_roots = [manifest.parents[4] / 'blobs', OLLAMA_MODEL_ROOT / 'blobs', Path.home() / '.ollama/models/blobs', Path('/usr/share/ollama/.ollama/models/blobs')]
    out: list[dict[str, Any]] = []
    for layer in data.get('layers') or []:
        if not isinstance(layer, dict):
            continue
        digest = str(layer.get('digest') or '')
        if not re.fullmatch(r'sha256:[0-9a-fA-F]{64}', digest):
            continue
        filename = digest.replace(':', '-')
        blob = next((root / filename for root in blob_roots if (root / filename).is_file()), None)
        if blob is None:
            continue
        media = str(layer.get('mediaType') or '')
        gguf = False
        try:
            with blob.open('rb') as fh:
                gguf = fh.read(4) == b'GGUF'
        except Exception:
            pass
        out.append({'path': str(blob), 'digest': digest, 'media_type': media, 'size': int(layer.get('size') or blob.stat().st_size), 'gguf': gguf, 'primary_model': 'image.model' in media})
    return out


def ollama_models_sync() -> list[dict[str, Any]]:
    try:
        if node_policy.load():
            from .model_store_v59 import inventory
            data={'models':inventory()}
        else:
            r = httpx.get('http://127.0.0.1:11434/api/tags', timeout=5)
            r.raise_for_status()
            data = r.json()
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    for item in data.get('models') or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get('name') or item.get('model') or '').strip()
        if not name:
            continue
        artifacts = _ollama_manifest_artifacts(name)
        primary = next((x for x in artifacts if x.get('primary_model') and x.get('gguf')), None) or next((x for x in artifacts if x.get('gguf')), None)
        details = item.get('details') or {}
        out.append({
            'name': name, 'model': name, 'runtime': 'ollama', 'inference_id': name,
            'size': int(item.get('size') or 0), 'digest': item.get('digest'),
            'modified_at': item.get('modified_at'), 'details': details,
            'quantization': details.get('quantization_level'), 'parameter_size': details.get('parameter_size'),
            'family': details.get('family'), 'families': details.get('families') or [],
            'status': 'available', 'owner': 'coordinator', 'store': str(OLLAMA_MODEL_ROOT),
            'artifacts': artifacts, 'files': [x['path'] for x in artifacts if x.get('gguf')],
            'artifact_path': primary.get('path') if primary else None,
            'cluster_bridge_ready': bool(primary),
        })
    return out


async def ollama_models() -> list[dict[str, Any]]:
    return await asyncio.to_thread(ollama_models_sync)



def _llama_router_models(reload: bool = False) -> list[dict[str, Any]]:
    """Return the router's authoritative model identities.

    Router-mode llama.cpp routes POST requests strictly by the JSON ``model`` field.
    AIM OS therefore treats ``GET /models`` as the source of truth for the inference
    identity instead of assuming the user-entered Hugging Face source is identical.
    """
    url = 'http://127.0.0.1:8081/models' + ('?reload=1' if reload else '')
    try:
        r = httpx.get(url, timeout=5)
        if not r.is_success:
            return []
        data = r.json()
        return [x for x in (data.get('data') or []) if isinstance(x, dict) and x.get('id')]
    except Exception:
        return []


def _norm_path(value: str) -> str:
    try:
        return str(Path(value).resolve(strict=False))
    except Exception:
        return str(value or '')


def _safe_llama_lexical_path(value: str) -> Path | None:
    """Return an AIM-managed lexical path while enforcing resolved containment.

    Hugging Face snapshot entries are normally symlinks to content-addressed blobs.
    Do not collapse the lexical *.gguf snapshot path into the extensionless blob path.
    """
    try:
        raw = Path(str(value or ''))
        if not raw.is_absolute():
            return None
        root = LLAMA_MODEL_ROOT.resolve(strict=False)
        lexical = Path(os.path.abspath(str(raw)))
        if os.path.commonpath([str(lexical), str(root)]) != str(root):
            return None
        resolved = lexical.resolve(strict=False)
        if os.path.commonpath([str(resolved), str(root)]) != str(root):
            return None
        return lexical
    except Exception:
        return None


def _readable_llama_gguf(value: str) -> Path | None:
    path = _safe_llama_lexical_path(value)
    if path is None or path.suffix.lower() != '.gguf' or not path.is_file():
        return None
    try:
        with path.open('rb') as f:
            if f.read(4) != b'GGUF':
                return None
    except Exception:
        return None
    return path


def _hf_cache_repo_candidates(source: str) -> list[Path]:
    source = str(source or '').strip()
    match = re.fullmatch(r'([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)(?::([A-Za-z0-9_.-]+))?', source)
    if not match:
        return []
    owner, repo, _quant = match.groups()
    repo_dir = LLAMA_MODEL_ROOT / 'cache' / f'models--{owner}--{repo}'
    snapshots = repo_dir / 'snapshots'
    if not snapshots.is_dir():
        return []
    result: list[Path] = []
    try:
        for item in snapshots.rglob('*'):
            if item.suffix.lower() != '.gguf':
                continue
            safe = _readable_llama_gguf(str(item))
            if safe is not None:
                result.append(safe)
    except Exception:
        return []
    return sorted(dict.fromkeys(result), key=lambda x: str(x))


def _repair_llama_registry_files(source: str, entry: dict[str, Any]) -> list[str]:
    """Recover pre-0.8.1 registry entries that stored HF blob targets.

    Older AIM OS code resolved the snapshot symlink before writing registry.json.
    llama.cpp then appeared installed, but secure fabric staging ignored the extensionless
    blob path.  Match the blob back to its safe *.gguf snapshot path without network I/O.
    """
    raw_files = [str(x) for x in (entry.get('files') or []) if str(x).strip()]
    recovered: list[Path] = []
    for value in raw_files:
        good = _readable_llama_gguf(value)
        if good is not None:
            recovered.append(good)
    router_path = str(entry.get('router_model_path') or '').strip()
    if router_path:
        good = _readable_llama_gguf(router_path)
        if good is not None:
            recovered.append(good)
    if recovered:
        return sorted({str(x) for x in recovered})

    candidates = _hf_cache_repo_candidates(source)
    if not candidates:
        return []

    # Strongest recovery signal: old registry path is the resolved blob target of a
    # current Hugging Face snapshot symlink. This is exact and supports repositories
    # that contain several quantizations without guessing.
    target_resolved: set[str] = set()
    for value in raw_files:
        safe = _safe_llama_lexical_path(value)
        if safe is not None and safe.is_file():
            try:
                target_resolved.add(str(safe.resolve(strict=True)))
            except Exception:
                pass
    matched = []
    for candidate in candidates:
        try:
            if str(candidate.resolve(strict=True)) in target_resolved:
                matched.append(candidate)
        except Exception:
            continue
    if len(matched) == 1:
        return [str(matched[0])]

    # Explicit owner/repo:quant sources are also unambiguous even if a legacy registry
    # lost the blob target. Keep repo-only sources conservative when multiple GGUFs exist.
    m = re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?::([A-Za-z0-9_.-]+))?', source)
    quant = (m.group(1) if m else None) or ''
    if quant:
        q = quant.lower().replace('-', '_')
        qmatches = [x for x in candidates if q in x.name.lower().replace('-', '_')]
        if len(qmatches) == 1:
            return [str(qmatches[0])]
    if len(candidates) == 1:
        return [str(candidates[0])]
    return []


def _resolve_llama_router_model(source: str, *, reload: bool = True) -> tuple[str, dict[str, Any]]:
    """Resolve an AIM model source to the exact model id used by llama.cpp router.

    Resolution is deliberately conservative and works for already-downloaded 0.5.8-
    0.5.10 models, including sources entered without an explicit ``:quant`` suffix.
    """
    source = str(source or '').strip()
    if not source:
        raise HTTPException(400, 'llama.cpp model is required')

    try:
        registry = json.loads(LLAMA_MODEL_REGISTRY.read_text(encoding='utf-8'))
        if not isinstance(registry, dict):
            registry = {}
    except Exception:
        registry = {}

    entry = registry.get(source) if isinstance(registry.get(source), dict) else {}
    models = _llama_router_models(reload=reload)
    by_id = {str(x.get('id')): x for x in models if x.get('id')}

    # 1. Exact router id already requested.
    if source in by_id:
        return source, by_id[source]

    # 2. Persisted router identity from a previous successful resolution.
    persisted = str(entry.get('router_model_id') or '').strip()
    if persisted and persisted in by_id:
        return persisted, by_id[persisted]

    # 3. Strongest retroactive match: downloaded file path <-> router model path.
    registered_files = {_norm_path(str(x)) for x in (entry.get('files') or []) if str(x).strip()}
    if registered_files:
        matches = []
        for item in models:
            path = str(item.get('path') or '').strip()
            if path and _norm_path(path) in registered_files:
                matches.append(item)
        if len(matches) == 1:
            rid = str(matches[0]['id'])
            # Opportunistically repair the registry so future requests are O(1).
            try:
                entry = dict(entry)
                entry['router_model_id'] = rid
                entry['router_model_path'] = str(matches[0].get('path') or '')
                entry['router_identity_updated_at'] = time.time()
                registry[source] = entry
                _atomic_write(LLAMA_MODEL_REGISTRY, registry)
            except Exception:
                pass
            return rid, matches[0]

    # 4. Common case: user pulled owner/repo with no quant, while router exposes
    #    owner/repo:Q4_K_M (or another selected quantization).
    if ':' not in source:
        matches = [x for x in models if str(x.get('id') or '').startswith(source + ':')]
        if len(matches) == 1:
            rid = str(matches[0]['id'])
            try:
                if entry:
                    entry = dict(entry)
                    entry['router_model_id'] = rid
                    entry['router_model_path'] = str(matches[0].get('path') or '')
                    entry['router_identity_updated_at'] = time.time()
                    registry[source] = entry
                    _atomic_write(LLAMA_MODEL_REGISTRY, registry)
            except Exception:
                pass
            return rid, matches[0]
        if len(matches) > 1:
            ids = ', '.join(str(x.get('id')) for x in matches[:12])
            raise HTTPException(
                409,
                f'AIM OS found multiple llama.cpp router variants for {source}: {ids}. '
                'Select/pull an explicit owner/repo:quant model so inference is unambiguous.',
            )

    available = ', '.join(sorted(by_id)[:12]) or 'none'
    raise HTTPException(
        409,
        f'llama.cpp router cannot resolve AIM model {source!r}. Available router model ids: {available}. '
        'Refresh Models or pull the GGUF model again; no re-download is required when the existing cache entry can be matched.',
    )


def _llama_error_detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
        if isinstance(payload, dict):
            err = payload.get('error')
            if isinstance(err, dict):
                return str(err.get('message') or err.get('detail') or err)
            if err:
                return str(err)
            return str(payload.get('message') or payload.get('detail') or payload)
    except Exception:
        pass
    text = (response.text or '').strip()
    return text[:2000] if text else f'HTTP {response.status_code}'


def _llama_model_status(item: dict[str, Any]) -> str:
    status = item.get('status')
    if isinstance(status, dict):
        return str(status.get('value') or '')
    return str(status or '')


def _llama_status_payload(item: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(item, dict):
        return {}
    status = item.get('status')
    if isinstance(status, dict):
        return dict(status)
    return {'value': str(status or '')}


def _llama_diag(router_model: str) -> dict[str, Any]:
    """Collect privileged, sanitized loader diagnostics after a failed child load."""
    try:
        p = run_helper(['runtime', 'diagnose', 'llama_cpp', router_model], timeout=20)
        lines = [x.strip() for x in (p.stdout or '').splitlines() if x.strip()]
        for line in reversed(lines):
            try:
                value = json.loads(line)
                if isinstance(value, dict):
                    return value
            except Exception:
                continue
        return {'exit_code': p.returncode, 'stderr': (p.stderr or '')[-3000:]}
    except Exception as exc:
        return {'diagnostic_error': str(exc)}


def _llama_failure_text(router_model: str, item: dict[str, Any] | None = None) -> str:
    status = _llama_status_payload(item)
    diag = _llama_diag(router_model)
    parts = [f'llama.cpp model {router_model} failed to load']
    if status:
        value = status.get('value')
        failed = status.get('failed')
        exit_code = status.get('exit_code')
        bits = []
        if value: bits.append(f'status={value}')
        if failed is not None: bits.append(f'failed={failed}')
        if exit_code is not None: bits.append(f'exit_code={exit_code}')
        if bits: parts.append('router ' + ', '.join(bits))
    model = diag.get('model') if isinstance(diag.get('model'), dict) else {}
    if model:
        if model.get('path'): parts.append(f"path={model.get('path')}")
        if model.get('size_bytes') is not None: parts.append(f"size={model.get('size_bytes')} bytes")
        if model.get('readable_as_aimmesh') is False: parts.append('model file is not readable by aimmesh')
    mem = diag.get('memory') if isinstance(diag.get('memory'), dict) else {}
    if mem.get('available_bytes') is not None:
        parts.append(f"memory_available={mem.get('available_bytes')} bytes")
    likely = str(diag.get('likely_cause') or '').strip()
    if likely: parts.append('likely cause: ' + likely)
    excerpt = str(diag.get('journal_excerpt') or '').strip()
    if excerpt:
        # Preserve the useful tail without flooding the API response.
        compact = ' | '.join(x.strip() for x in excerpt.splitlines()[-12:] if x.strip())
        if compact: parts.append('loader log: ' + compact[:3500])
    return '; '.join(parts)


async def _wait_llama_router_loaded(client: httpx.AsyncClient, router_model: str, timeout: float = 300.0) -> dict[str, Any]:
    """Wait until router child reaches loaded or a terminal failed state.

    llama.cpp router model loading is asynchronous: POST /models/load can acknowledge
    the request before the child instance is ready.  Never race chat against loading.
    """
    deadline = time.monotonic() + max(5.0, timeout)
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        try:
            r = await client.get('http://127.0.0.1:8081/models', timeout=5)
            if r.is_success:
                for item in (r.json().get('data') or []):
                    if isinstance(item, dict) and str(item.get('id') or '') == router_model:
                        last = item
                        status = _llama_status_payload(item)
                        value = str(status.get('value') or '')
                        if value == 'loaded':
                            return item
                        if bool(status.get('failed')):
                            raise HTTPException(502, _llama_failure_text(router_model, item))
                        break
        except HTTPException:
            raise
        except Exception:
            pass
        await asyncio.sleep(0.5)
    status = _llama_status_payload(last)
    raise HTTPException(
        504,
        f'llama.cpp timed out waiting for {router_model} to load after {int(timeout)}s; '
        f'last_status={json.dumps(status, separators=(",", ":"))}',
    )

def llama_models() -> list[dict[str, Any]]:
    try:
        registry = json.loads(LLAMA_MODEL_REGISTRY.read_text(encoding='utf-8'))
        if not isinstance(registry, dict):
            registry = {}
    except Exception:
        registry = {}

    live_items = _llama_router_models(reload=True)
    live_by_id = {str(x.get('id')): x for x in live_items if x.get('id')}
    result = []
    registry_dirty = False
    from .audio_bridge_v21 import is_audio_repository_model
    for source, entry in sorted(registry.items()):
        if not isinstance(entry, dict):
            continue
        # Audio.cpp's multi-model repository has no valid chat inference ID.
        # Hide it even when a legacy metadata reader cannot inspect its GGUF.
        if is_audio_repository_model(source):
            continue
        original_files = [str(x) for x in entry.get('files') or []]
        repaired_files = _repair_llama_registry_files(source, entry)
        files = repaired_files or original_files
        if repaired_files and repaired_files != original_files:
            entry = dict(entry)
            entry['files'] = repaired_files
            entry['artifact_format'] = 'gguf'
            entry['artifact_path_mode'] = 'hf-snapshot-lexical'
            entry['artifact_repaired_at'] = time.time()
            registry[source] = entry
            registry_dirty = True
        size = 0
        readable_count = 0
        for value in files:
            try:
                fp = _readable_llama_gguf(value)
                if fp is not None:
                    readable_count += 1
                    size += fp.stat().st_size
            except Exception:
                pass

        # Audio.cpp GGUFs belong to audio endpoints, never text-chat catalogs.
        from .audio_bridge_v21 import architecture as _gguf_architecture_v21
        if any(_gguf_architecture_v21(p) == 'audiocpp' for p in files if Path(p).is_file()):
            continue
        router_id = str(entry.get('router_model_id') or '').strip()
        info = live_by_id.get(router_id) if router_id else None
        if info is None:
            # Resolve without raising so model inventory remains readable even if the
            # router is temporarily restarting.
            try:
                router_id, info = _resolve_llama_router_model(source, reload=False)
            except Exception:
                router_id, info = '', {}
        info = info or {}
        status = _llama_model_status(info) or ('available' if readable_count else 'unavailable')
        result.append({
            'name': source,
            'model': source,
            'inference_id': router_id or source,
            'runtime': 'llama_cpp',
            'owner': 'coordinator',
            'size': size,
            'digest': '',
            'store': str(LLAMA_MODEL_ROOT),
            'files': files,
            'status': status,
            'router_status': _llama_model_status(info),
            'router_path': str(info.get('path') or entry.get('router_model_path') or ''),
            'details': info.get('architecture') or {},
        })
    if registry_dirty:
        try:
            _atomic_write(LLAMA_MODEL_REGISTRY, registry)
        except Exception:
            pass
    return result


async def all_models() -> list[dict[str, Any]]:
    items = llama_models()
    items.extend(await ollama_models())
    items.sort(key=lambda x: (0 if x.get('runtime') == 'llama_cpp' else 1, str(x.get('name') or '')))
    return items



def _ollama_models_sync() -> list[dict[str, Any]]:
    # Compatibility wrapper for older internal callers.
    return ollama_models_sync()


def active_model_catalog() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for item in llama_models():
        items.append({
            'name': str(item.get('name') or ''),
            'runtime': 'llama_cpp',
            'inference_id': str(item.get('inference_id') or item.get('name') or ''),
            'status': str(item.get('status') or 'available'),
            'size': int(item.get('size') or 0),
        })
    items.extend(_ollama_models_sync())
    items = [x for x in items if x.get('name')]
    items.sort(key=lambda x: (str(x.get('runtime')), str(x.get('name'))))
    return items


def consumer_sync_status() -> dict[str, Any]:
    try:
        data = json.loads(CONSUMER_SYNC_PATH.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def last_model_delete_status() -> dict[str, Any]:
    try:
        data = json.loads(MODEL_DELETE_RECEIPT.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _agent_config_metadata(path: Path) -> tuple[bool | None, str | None]:
    """Probe only file metadata, never read a private agent config or its secrets.

    The coordinator may run as aimmesh while each agent's 0700 state directory
    belongs to aimagent.  An inaccessible path is UNKNOWN, not 'setup missing',
    and must not fail a successful installation of an unrelated application.
    """
    try:
        # A config symlink is not authoritative setup evidence. Never follow an
        # agent-controlled link outside its own private state directory.
        if path.is_symlink():
            return None, 'Agent configuration is a symlink; verify as aimagent'
        mode = path.stat().st_mode
    except FileNotFoundError:
        return False, None
    except OSError as exc:
        return None, f'Configuration access unavailable ({type(exc).__name__}); check as aimagent'
    if not stat.S_ISREG(mode):
        return None, 'Agent configuration is not a regular file'
    return True, None


def interface_agent_status() -> list[dict[str, Any]]:
    openwebui_bin = INTERFACE_ROOT / 'open-webui' / 'venv' / 'bin' / 'open-webui'
    openwebui_native_access_error: str | None = None
    try:
        openwebui_native_installed = openwebui_bin.exists() or openwebui_bin.parents[1].is_symlink() or Path('/etc/systemd/system/aim-os-open-webui.service').is_file()
        if openwebui_native_installed and not openwebui_bin.is_file():
            openwebui_native_access_error='Native Open WebUI code is missing; repair or remove this installation'
    except OSError as exc:
        # Optional interface discovery must never poison the coordinator's aggregate
        # health probe.  Report the component as unavailable and preserve the exact
        # discovery error for the UI/diagnostics instead of raising out of the probe.
        try:openwebui_native_installed=Path('/etc/systemd/system/aim-os-open-webui.service').is_file()
        except OSError:openwebui_native_installed=False
        openwebui_native_access_error = f'{type(exc).__name__}: {exc}'
    openwebui_native_running = _service_active('aim-os-open-webui.service') if openwebui_native_installed else False
    openwebui_native_healthy = openwebui_native_running and _http_ok('http://127.0.0.1:8080/health', 2.0)
    docker_openwebui_running = False
    docker_openwebui_installed = False
    try:
        receipt=json.loads((APP_ROOT/'open-webui/manifest.installed.json').read_text())
        docker_openwebui_installed=isinstance(receipt,dict) and receipt.get('id')=='open-webui' and receipt.get('installed',True) is True
    except (OSError,ValueError):pass
    if shutil.which('docker'):
        try:
            p = subprocess.run(['docker', 'inspect', '-f', '{{.State.Running}}', 'aimapp-open-webui'], capture_output=True, text=True, timeout=4)
            docker_openwebui_installed = docker_openwebui_installed or p.returncode == 0
            docker_openwebui_running = p.returncode == 0 and (p.stdout or '').strip().lower() == 'true'
        except Exception:
            pass
    openclaw = shutil.which('openclaw')
    hermes = shutil.which('hermes')
    openclaw_config = AGENT_ROOT / '.openclaw' / 'openclaw.json'
    hermes_config = AGENT_ROOT / 'hermes' / 'config.yaml'
    openclaw_present, openclaw_config_error = _agent_config_metadata(openclaw_config)
    hermes_present, hermes_config_error = _agent_config_metadata(hermes_config)
    openclaw_running = _service_active('aim-os-openclaw.service') if openclaw else False
    openclaw_healthy = openclaw_running and _http_ok('http://127.0.0.1:18789/', 2.0)
    hermes_running = _service_active('aim-os-hermes.service') if hermes else False
    hermes_dashboard_running = _service_active('aim-os-hermes-dashboard.service') if hermes else False
    hermes_dashboard_healthy = hermes_dashboard_running and _http_ok('http://127.0.0.1:9119/', 2.0)
    openwebui_methods = [m for m, present in [('native', openwebui_native_installed), ('docker', docker_openwebui_installed)] if present]
    items = [
        {
            'id': 'open-webui', 'name': 'Open WebUI', 'category': 'interface', 'owner': 'coordinator',
            'installed': bool(openwebui_methods),
            'running': openwebui_native_running or docker_openwebui_running,
            'healthy': openwebui_native_healthy or (docker_openwebui_running and _http_ok('http://127.0.0.1:8080/health',2.0)),
            'install_method': openwebui_methods[0] if len(openwebui_methods) == 1 else (openwebui_methods[0] if openwebui_methods else None),
            'installed_methods': openwebui_methods, 'method_conflict': len(openwebui_methods) > 1,
            'available_methods': ['native', 'docker'], 'recommended_method': 'native',
            'endpoint': 'http://0.0.0.0:8080', 'requires_setup': False,
            'native_service_healthy': openwebui_native_healthy,
            'launch_port': 8080, 'launch_path': '/', 'launch_surface': 'web-interface',
            'description': 'Stable multi-user web interface. Native Python/uv installation does not require Docker.',
            'provider_note': 'Can connect to coordinator Ollama or an OpenAI-compatible endpoint such as llama.cpp llama-server. Docker is not required for the native method.',
        },
        {
            'id': 'openclaw', 'name': 'OpenClaw', 'category': 'agent', 'owner': 'coordinator',
            'installed': bool(openclaw), 'running': openclaw_running,
            'healthy': openclaw_healthy,
            'version': _command_version([openclaw, '--version']) if openclaw else None,
            'install_method': 'native', 'available_methods': ['native'], 'recommended_method': 'native',
            'requires_setup': openclaw_present is False, 'setup_status': ('unknown' if openclaw_present is None else 'complete' if openclaw_present else 'required'), 'discovery_error': openclaw_config_error, 'endpoint': 'http://0.0.0.0:18789',
            'launch_port': 18789, 'launch_path': '/', 'launch_surface': 'gateway-dashboard',
            'setup_command': 'sudo -u aimagent -H openclaw onboard',
            'description': 'Personal autonomous assistant with Gateway, skills, tools and messaging channels.',
            'provider_note': 'In cluster mode, use the AIM broker at http://127.0.0.1:7800/aim/v06/openai/v1. Approved online workers execute inference; the coordinator remains broker/storage only.',
            'security_note': 'Agent tools can act on the host. Configure permissions/sandboxing before exposing the Gateway.',
        },
        {
            'id': 'hermes', 'name': 'Hermes Agent', 'category': 'agent', 'owner': 'coordinator',
            'installed': bool(hermes), 'running': hermes_running,
            'healthy': hermes_running,
            'version': _command_version([hermes, '--version']) if hermes else None,
            'install_method': 'native', 'available_methods': ['native'], 'recommended_method': 'native',
            'requires_setup': hermes_present is False, 'setup_status': ('unknown' if hermes_present is None else 'complete' if hermes_present else 'required'), 'discovery_error': hermes_config_error, 'endpoint': ('http://0.0.0.0:9119' if hermes_dashboard_running else None),
            'dashboard_running': hermes_dashboard_running, 'dashboard_healthy': hermes_dashboard_healthy,
            'launch_port': 9119, 'launch_path': '/', 'launch_surface': 'web-dashboard',
            'setup_command': 'sudo -u aimagent -H env HERMES_HOME=/var/lib/aim-os/agents/hermes hermes setup',
            'description': 'Autonomous agent with persistent memory, skills, gateways, scheduled work and multiple model providers.',
            'provider_note': 'Use the AIM OpenAI-compatible broker at http://127.0.0.1:7800/aim/v06/openai/v1. In cluster mode, do not target coordinator-local llama.cpp or Ollama endpoints.',
            'security_note': 'Configure tool permissions and sandboxing deliberately before unattended use.',
        },
    ]
    if openwebui_native_access_error:
        items[0]['discovery_error'] = openwebui_native_access_error
        items[0]['requires_setup'] = True

<<<<<<< Updated upstream
=======
    physical=runtime_policy.installed();docker_installed=bool(physical.get('docker'))
    # llama.cpp and Ollama cannot coexist. Report the conflict and disable both
    # LibreChat methods until the conflicting runtime is removed.
    native_req=runtime_policy.librechat_requirement('native',physical)
    docker_req=runtime_policy.librechat_requirement('docker',physical)
    runtime_conflict=bool(native_req['conflict'] or docker_req['conflict'])
    native_ready=native_req['installed'];docker_runtime_ready=docker_req['installed']
>>>>>>> Stashed changes
    libre=librechat_v63.status();libre_installed=bool(libre.get('installed'))
    libre_healthy=libre_installed and _http_ok('http://127.0.0.1:3080/health',2.0)
<<<<<<< Updated upstream
    items.append({'id':'librechat','name':'LibreChat','category':'interface','owner':'coordinator',
        'installed':libre_installed,'running':libre_healthy,
        'healthy':libre_healthy,'install_method':'docker','available_methods':['docker'],'recommended_method':'docker',
        'requires_runtime':'docker','requires_setup':False,'launch_port':3080,'launch_path':'/',
        'endpoint':'http://0.0.0.0:3080','description':'LibreChat with persistent MongoDB and the AIM worker broker. Docker is required; install it explicitly in Runtimes. Create your LibreChat account on first launch.',
        'provider_note':'Uses the AIM broker; no local inference runtime or engine is deployed.'})
=======
    libre_recommended='docker' if docker_runtime_ready else 'native'
    libre_requires='ollama' if libre_recommended=='docker' else 'llama_cpp'
    libre_prereq_ok=docker_runtime_ready if libre_recommended=='docker' else native_ready
    items.append({'id':'librechat','name':'LibreChat','category':'interface','owner':'coordinator',
        'installed':libre_installed,'running':libre_healthy,
        'healthy':libre_healthy,'install_method':libre.get('install_method') or (libre_methods[0] if libre_methods else None),
        'installed_methods':libre_methods,'method_status':libre.get('method_status') or {},
        'available_methods':['native','docker'],'recommended_method':libre_recommended,
        'requires_runtime':libre_requires,'prerequisites_ready':libre_prereq_ok,'runtime_conflict':runtime_conflict,
        'method_requirements':{
            'native':{'runtime':native_req['runtime'],'label':'llama.cpp','installed':native_ready,'conflict':native_req['conflict'],'docker_required':False,
                'reason':'Native no-Docker install runs directly with llama.cpp on this Coordinator.'},
            'docker':{'runtime':docker_req['runtime'],'label':'Ollama','installed':docker_runtime_ready,'conflict':docker_req['conflict'],'docker_installed':docker_installed,'docker_auto_install':True,
                'reason':'Docker Compose install requires Ollama on this Coordinator; AIM OS installs Docker automatically when it is missing.'}},
        'requires_setup':False,'launch_port':3080,'launch_path':'/',
        'endpoint':'http://0.0.0.0:3080','description':'LibreChat with persistent MongoDB and the AIM worker broker. Native method runs without Docker when llama.cpp is installed. Docker method runs with Ollama; Docker is installed automatically. Create your LibreChat account on first launch.',
        'provider_note':'Uses the AIM broker; no local inference engine is deployed by LibreChat.'})
>>>>>>> Stashed changes
    sync = consumer_sync_status()
    for item in items:
        detail = sync.get(str(item.get('id') or '').replace('-', '_')) or sync.get(str(item.get('id') or '')) or {}
        if isinstance(detail, dict) and detail:
            item['model_sync'] = detail
            if detail.get('needs_model_reselection'):
                item['requires_model_reselection'] = True
                item['requires_setup'] = True
    return items


def app_list() -> list[dict[str, Any]]:
    if shutil.which('docker') is None:
        return []
    try:
        p = subprocess.run(['docker', 'ps', '-a', '--filter', 'name=aimapp-', '--format', '{{json .}}'], capture_output=True, text=True, timeout=5)
    except Exception:
        return []
    apps = []
    for line in (p.stdout or '').splitlines():
        try:
            item = json.loads(line)
        except Exception:
            continue
        if not isinstance(item,dict):continue
        name = item.get('Names') or ''
        # Compose services and transaction candidates have dedicated lifecycle owners.
        if name in {'aimapp-librechat','aimapp-librechat-mongodb'} or re.search(r'-(pending|previous)-[0-9a-f]{12}$',name):continue
        apps.append({
            'id': name.removeprefix('aimapp-'), 'container': name, 'image': item.get('Image'), 'status': item.get('Status'),
            'state': item.get('State'), 'ports': item.get('Ports'), 'running': str(item.get('State', '')).lower() == 'running',
            'owner': 'coordinator', 'plane': 'control-storage',
        })
    return apps


_MODEL_RE = re.compile(r'^[A-Za-z0-9._:/@+-]{1,200}$')
_APP_ID_RE = re.compile(r'^[a-z0-9][a-z0-9._-]{0,62}$')


def _ollama_chat_payload(model,messages,options,max_tokens):
    import copy
    converted=copy.deepcopy(messages);names={}
    for msg in converted:
        for call in msg.get('tool_calls') or []:
            fn=call.get('function') or {};names[call.get('id')]=fn.get('name')
            if isinstance(fn.get('arguments'),str):
                try:fn['arguments']=json.loads(fn['arguments'])
                except ValueError:raise HTTPException(400,'Tool arguments must be valid JSON')
        if msg.get('role')=='tool' and msg.get('tool_call_id') in names:msg['tool_name']=names[msg['tool_call_id']]
    choice=options.get('tool_choice','auto')
    if choice not in ('auto','none'):raise HTTPException(400,'Native Ollama accepts automatic tool selection; use llama.cpp for forced tool selection')
    payload={'model':model,'messages':converted,'stream':False,'options':{k:options[k] for k in ('temperature','top_p','top_k','min_p','seed','stop','repeat_penalty') if k in options}}
    if max_tokens and int(max_tokens)>0:payload['options']['num_predict']=int(max_tokens)
    if options.get('tools') and choice!='none':payload['tools']=options['tools']
    response=options.get('response_format') or {}
    if response.get('type')=='json_object':payload['format']='json'
    elif response.get('type')=='json_schema':payload['format']=(response.get('json_schema') or {}).get('schema') or {}
    return payload

class CentralServices:
    def __init__(self, telemetry=None, autopilot=None) -> None:
        STATE_ROOT.mkdir(parents=True, exist_ok=True)
        MODEL_ROOT.mkdir(parents=True, exist_ok=True)
        APP_ROOT.mkdir(parents=True, exist_ok=True)
        self.jobs = JobStore()
        self.telemetry = telemetry
        self.autopilot = autopilot
        # Keep a canonical active-model snapshot available even before the first mutation.
        try:
            _atomic_write(ACTIVE_MODELS_PATH, {'updated_at': time.time(), 'models': active_model_catalog()})
        except Exception:
            pass
        threading.Thread(target=self._startup_model_consumer_sync, name='aim-model-consumer-sync', daemon=True).start()

    def _startup_model_consumer_sync(self) -> None:
        # Repair stale Open WebUI/agent catalogs from upgrades or out-of-band model
        # changes without blocking coordinator startup.
        time.sleep(6)
        job_id = ''
        try:
            job = self.jobs.create('model.reconcile.startup', {'owner': 'coordinator', 'reason': 'startup'})
            job_id = job['id']
            self.jobs.update(job_id, state='running', progress=10, message='Reconciling active models after coordinator startup', started_at=time.time())
            report = self._sync_model_consumers(job_id)
            self.jobs.update(job_id, state='succeeded', progress=100, message='Model consumers synchronized', result={'consumer_sync': report, 'models': active_model_catalog()}, finished_at=time.time())
        except Exception as exc:
            try:
                self.jobs.log(job_id, f'ERROR: startup model consumer sync failed: {exc}')
                self.jobs.update(job_id, state='failed', progress=100, message='Startup model consumer sync failed', error=str(exc), finished_at=time.time())
            except Exception:
                pass

    def _sync_model_consumers(self, job_id: str, *, removed: dict[str, Any] | None = None) -> dict[str, Any]:
        active = active_model_catalog()
        payload = {'active': active, 'removed': removed or {}}
        encoded = base64.b64encode(json.dumps(payload, separators=(',', ':'), ensure_ascii=False).encode('utf-8')).decode('ascii')
        self.jobs.update(job_id, progress=96, message='Reconciling Open WebUI and agent model catalogs')
        _run_stream(self.jobs, job_id, [HELPER, 'consumer', 'sync', encoded])
        return consumer_sync_status()

    def _purge_deleted_model_policy(self, removed: dict[str, Any]) -> dict[str, Any]:
        store = self.autopilot
        if store is None:
            raise RuntimeError('Autopilot state is unavailable; refusing to leave deletion policy references unreconciled')
        runtime = str(removed.get('runtime') or '').strip().lower()
        aliases: set[str] = set()
        for key in ('name', 'inference_id', 'router_model_id'):
            value = str(removed.get(key) or '').strip().lower()
            if value:
                aliases.add(value)
        if runtime == 'ollama':
            for value in list(aliases):
                bare = value.removeprefix('ollama/')
                aliases.add(bare)
                aliases.add('ollama/' + bare)
                leaf = bare.rsplit('/', 1)[-1]
                if ':' not in leaf:
                    aliases.add(bare + ':latest')
                    aliases.add('ollama/' + bare + ':latest')
                elif bare.endswith(':latest'):
                    aliases.add(bare[:-7])
                    aliases.add('ollama/' + bare[:-7])
        elif runtime == 'llama_cpp':
            for value in list(aliases):
                bare = value.removeprefix('llama_cpp/').removeprefix('llama.cpp/').removeprefix('llama/')
                aliases.update({bare, 'llama_cpp/' + bare, 'llama.cpp/' + bare, 'llama/' + bare})

        def matches(value: object) -> bool:
            low = str(value or '').strip().lower()
            if not low:
                return False
            if low in aliases:
                return True
            if '|' in low:
                prefix, tail = low.split('|', 1)
                return prefix == runtime and tail in aliases
            return False

        before_desired = list(store.config.get('desired_models') or [])
        after_desired = [x for x in before_desired if not matches(x)]
        before_usage = dict(store.usage)
        after_usage = {k: v for k, v in before_usage.items() if not matches(k)}
        store.config['desired_models'] = after_desired
        store.usage = after_usage
        store.save()
        return {
            'desired_models_removed': len(before_desired) - len(after_desired),
            'usage_records_removed': len(before_usage) - len(after_usage),
            'live_policy_references_remaining': any(matches(x) for x in store.config.get('desired_models') or []) or any(matches(x) for x in store.usage),
        }


    def _reconcile_artifact_index(self, removed: dict[str, Any] | None = None) -> dict[str, Any]:
        # The secure-fabric artifact index is a cache of live central model files, not
        # an audit log. Remove entries for the deleted model and any entry whose local
        # source file no longer exists so model deletion cannot leave stale SHA/path
        # references that later appear restorable or downloadable.
        try:
            raw = json.loads(ARTIFACT_INDEX_PATH.read_text(encoding='utf-8')) if ARTIFACT_INDEX_PATH.exists() else {}
        except Exception:
            raw = {}
        index = raw if isinstance(raw, dict) else {}
        removed = removed or {}
        runtime = str(removed.get('runtime') or '').strip().lower()
        aliases = {
            str(removed.get(key) or '').strip().lower()
            for key in ('name', 'inference_id', 'router_model_id')
            if str(removed.get(key) or '').strip()
        }
        kept: dict[str, Any] = {}
        deleted_keys: list[str] = []
        deleted_digests: set[str] = set()
        for key, value in index.items():
            rec = value if isinstance(value, dict) else {}
            path = Path(str(rec.get('path') or key))
            rec_model = str(rec.get('model') or '').strip().lower()
            path_text = str(path)
            runtime_matches = (
                not runtime
                or (runtime == 'llama_cpp' and '/models/llama.cpp/' in path_text)
                or (runtime == 'ollama' and '/models/ollama/' in path_text)
            )
            model_matches = bool(aliases and runtime_matches and rec_model in aliases)
            malformed = not isinstance(value, dict)
            missing = not path.is_file()
            if model_matches or malformed or missing:
                deleted_keys.append(str(key))
                digest = str(rec.get('sha256') or '').strip().lower()
                if re.fullmatch(r'[0-9a-f]{64}', digest):
                    deleted_digests.add(digest)
                continue
            kept[str(key)] = value
        changed = len(kept) != len(index) or not isinstance(raw, dict)
        if changed:
            _atomic_write(ARTIFACT_INDEX_PATH, kept)
        return {
            'entries_removed': len(deleted_keys),
            'entries_remaining': len(kept),
            'digests_unreferenced_by_index': sorted(deleted_digests),
            'live_missing_path_references_remaining': any(not Path(str((v or {}).get('path') or k)).is_file() for k, v in kept.items() if isinstance(v, dict)),
        }

    def model_reconcile(self) -> dict[str, Any]:
        job = self.jobs.create('model.reconcile', {'owner': 'coordinator'})
        def work(job_id: str):
            self.jobs.update(job_id, progress=90, message='Pruning stale model artifact index references')
            artifact_cleanup = self._reconcile_artifact_index()
            report = self._sync_model_consumers(job_id)
            return {'models': active_model_catalog(), 'artifact_index_cleanup': artifact_cleanup, 'consumer_sync': report}
        self.jobs.background(job, work)
        return job

    def runtime_action(self, runtime_id: str, action: str) -> dict[str, Any]:
        runtime_id = runtime_id.strip().lower()
        action = action.strip().lower()
        if node_policy.load() and runtime_id in {'ollama','llama_cpp'} and action in {'start','restart'}:
            raise HTTPException(409,'Orchestrator model storage is daemonless; inference executes only on Collaborators')
        if runtime_id not in {'ollama', 'docker', 'llama_cpp'}:
            raise HTTPException(400, 'Unsupported managed runtime')
        if action not in {'install', 'uninstall', 'start', 'stop', 'restart'}:
            raise HTTPException(400, 'Unsupported runtime action')
        cluster_mode = str(_aim_env_value('AIM_OS_MODE') or os.getenv('AIM_OS_MODE') or 'solo').strip().lower() == 'cluster'
        if cluster_mode and runtime_id == 'llama_cpp' and action in {'start','restart'}:
            raise HTTPException(409, 'Cluster Coordinator inference is disabled. llama.cpp may be installed as central model-management tooling, but execution runs only on approved online workers.')
        pending = next((
            j for j in self.jobs.list()
            if str(j.get('kind') or '').startswith('runtime.')
            and j.get('state') in {'queued', 'running'}
        ), None)
        if pending:
            raise HTTPException(409, f'Another runtime operation is active: {pending.get("id")}')
        if action in {'install','start','restart'}:
            try:runtime_policy.require_exclusive(runtime_id,require_installed=action!='install')
            except ValueError as exc:raise HTTPException(409,str(exc))
        if action=='uninstall' and any(j.get('kind')=='model.pull' and j.get('state') in {'queued','running'} for j in self.jobs.list()):
            raise HTTPException(409,'Wait for active model downloads before uninstalling a runtime')
        job = self.jobs.create(f'runtime.{action}', {'runtime': runtime_id, 'owner': 'coordinator'})

        def work(job_id: str):
            self.jobs.update(job_id, progress=20, message=f'{action.title()} {runtime_id} on coordinator')
            result = _run_stream(self.jobs, job_id, [HELPER, 'runtime', action, runtime_id])
            # Installing llama.cpp on a Cluster Coordinator provides the downloader/
            # model tooling, but the helper installer also creates a local service.
            # Reassert the broker/storage role before the job can succeed.
            self.jobs.update(job_id, progress=90, message='Refreshing coordinator runtime state')
            runtime_state = None
            readiness_deadline = time.monotonic() + (30 if action == 'install' else 0)
            while True:
                runtime_state = next((x for x in runtime_status() if x['id'] == runtime_id), None)
                ready = bool(runtime_state and runtime_state.get('installed'))
                if runtime_id == 'llama_cpp':
                    ready = ready and bool(runtime_state.get('management_tooling_ready'))
                elif runtime_id in {'ollama', 'docker'}:
                    ready = ready and bool(runtime_state.get('healthy'))
                if action != 'install' or ready or time.monotonic() >= readiness_deadline:
                    break
                self.jobs.update(job_id, message=f'Waiting for {runtime_id} readiness')
                time.sleep(1)
            result['runtime'] = runtime_state
            if action=='uninstall' and runtime_state and runtime_state.get('installed'):
                raise RuntimeError('Runtime removal incomplete: '+runtime_id+' still has installed executable paths')
            if action == 'install':
                if not runtime_state or not runtime_state.get('installed'):
                    raise RuntimeError(f'{runtime_id} install command completed but runtime inventory still reports it missing')
                if runtime_id == 'llama_cpp' and not runtime_state.get('management_tooling_ready'):
                    raise RuntimeError('llama.cpp build completed but the HTTPS downloader or relocatable loader contract did not validate')
                if runtime_id == 'ollama' and not runtime_state.get('healthy'):
                    raise RuntimeError('Ollama install completed but its loopback API is not healthy on 127.0.0.1:11434')
                if runtime_id == 'docker' and not runtime_state.get('healthy'):
                    raise RuntimeError('Docker install completed but docker.service is not active')
            return result

        self.jobs.background(job, work)
        return job

    def system_update_action(self, action: str) -> dict[str, Any]:
        action = str(action or '').strip().lower()
        if action not in {'check', 'install'}:
            raise HTTPException(400, 'System update action must be check or install')
        pending = next((
            job for job in self.jobs.list()
            if str(job.get('kind') or '').startswith('system.updates.')
            and job.get('state') in {'queued', 'running'}
        ), None)
        if pending:
            raise HTTPException(409, f'System update operation already active on coordinator: {pending.get("id")}')
        job = self.jobs.create(f'system.updates.{action}', {'target': 'coordinator', 'owner': 'coordinator'})

        def work(job_id: str):
            message = 'Refreshing package metadata and checking for updates' if action == 'check' else 'Installing available system updates'
            self.jobs.update(job_id, progress=15, message=message)
            result = _run_stream(self.jobs, job_id, [HELPER, 'system', f'updates-{action}'])
            self.jobs.update(job_id, progress=95, message='Refreshing system update status')
            result['system_updates'] = system_update_status()
            return result

        self.jobs.background(job, work)
        return job

    def interface_agent_action(self, component_id: str, action: str, method: str = 'native') -> dict[str, Any]:
        component_id = str(component_id or '').strip().lower()
        action = str(action or '').strip().lower()
        method = str(method or 'native').strip().lower()
        if component_id not in {'open-webui', 'openclaw', 'hermes','librechat'}:
            raise HTTPException(400, 'Unsupported interface/agent')
        if action not in {'install', 'uninstall', 'start', 'stop', 'restart'}:
            raise HTTPException(400, 'Unsupported interface/agent action')
        if component_id=='librechat':
            method='docker'
            if action in {'install','start','restart'}:
<<<<<<< Updated upstream
                try:runtime_policy.require_exclusive('docker',require_installed=True)
                except ValueError as exc:raise HTTPException(409,str(exc))
        if component_id not in {'open-webui','librechat'} and method != 'native':
            raise HTTPException(400, 'Selected agent supports native installation only')
=======
                req=runtime_policy.librechat_requirement(method,physical)
                if not req['present']:
                    if method=='native':
                        raise HTTPException(409, 'LibreChat native method requires llama.cpp. Install llama.cpp in Runtimes first, or install Ollama and choose the Docker method.')
                    raise HTTPException(409, 'LibreChat Docker method requires Ollama. Install Ollama in Runtimes first; AIM OS installs Docker automatically when it is missing.')
                try:runtime_policy.require_exclusive(req['runtime'])
                except ValueError as exc:raise HTTPException(409,str(exc))
        if component_id not in {'open-webui','librechat'}:
            method = explicit or 'native'
            if method != 'native':
                raise HTTPException(400, 'Selected agent supports native installation only')
        elif component_id == 'open-webui':
            method = explicit or 'native'
>>>>>>> Stashed changes
        if component_id == 'open-webui' and method not in {'native', 'docker'}:
            raise HTTPException(400, 'Open WebUI method must be native or docker')
        if component_id=='open-webui' and method=='docker' and action in {'install','start','restart'}:
            try:runtime_policy.require_exclusive('docker',require_installed=True)
            except ValueError as exc:raise HTTPException(409,str(exc))
        if component_id == 'open-webui':
            current = next((x for x in interface_agent_status() if x.get('id') == 'open-webui'), {})
            installed_methods = list(current.get('installed_methods') or [])
            if len(installed_methods) > 1 and action not in {'stop', 'uninstall'}:
                raise HTTPException(409, 'Both Open WebUI installation methods are present. Stop/uninstall one method before continuing.')
            if action == 'install' and installed_methods and method not in installed_methods:
                raise HTTPException(409, f'Open WebUI is already installed via {installed_methods[0]}. Uninstall that method first; AIM OS preserves its data.')
            if action in {'start', 'stop', 'restart', 'uninstall'} and installed_methods and method not in installed_methods:
                raise HTTPException(409, f'Open WebUI is installed via {installed_methods[0]}, not {method}. Select the installed method.')
        job = self.jobs.create(f'experience.{action}', {'component': component_id, 'method': method, 'owner': 'coordinator'})

        def work(job_id: str):
            self.jobs.update(job_id, progress=15, message=f'{action.title()} {component_id} ({method}) on coordinator')
            if component_id=='librechat':
                result=_run_stream(self.jobs,job_id,[HELPER,'interface',action,'librechat'])
            elif component_id == 'open-webui' and method == 'docker':
                if action == 'install':
                    manifest = {
                        'id': 'open-webui', 'name': 'Open WebUI', 'image': 'ghcr.io/open-webui/open-webui:main',
                        'ports': [], 'env': {'ENABLE_OLLAMA_API': 'False', 'OLLAMA_BASE_URL': '', 'ENABLE_OPENAI_API': 'True', 'OPENAI_API_BASE_URL': 'http://127.0.0.1:7800/aim/v06/openai/v1', 'OPENAI_API_KEY': _aim_env_value('AIM_INTERFACE_KEY'), 'ENABLE_BASE_MODELS_CACHE': 'False', 'MODELS_CACHE_TTL': '5'},
                        'volumes': [{'name': 'data', 'target': '/app/backend/data'}],
                        'add_host_gateway': False, 'network_mode': 'host',
                    }
                    payload = json.dumps(manifest, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
                    result = _run_stream(self.jobs, job_id, [HELPER, 'app', 'install'], helper_stdin_text=payload)
                elif action == 'uninstall':
                    result = _run_stream(self.jobs, job_id, [HELPER, 'app', 'remove', 'open-webui'])
                else:
                    result = _run_stream(self.jobs, job_id, [HELPER, 'app', action, 'open-webui'])
            else:
                family = 'interface' if component_id == 'open-webui' else 'agent'
                result = _run_stream(self.jobs, job_id, [HELPER, family, action, component_id])
            self.jobs.update(job_id, progress=90, message='Refreshing interface/agent state')
            result['component'] = next((x for x in interface_agent_status() if x['id'] == component_id), None)
            component=result['component'] or {}
            if action=='install' and not component.get('installed'):
                raise RuntimeError('Installer exited without a discoverable '+component_id+' installation; inspect the job log')
            if action in {'start','restart'} and not component.get('running'):
                raise RuntimeError(component_id+' did not remain running after '+action)
            if action in {'start','restart'} and component_id in {'open-webui','librechat'} and not component.get('healthy'):
                raise RuntimeError(component_id+' did not pass its application health check')
            if action=='stop' and component.get('running'):
                raise RuntimeError(component_id+' is still running after Stop')
            if action=='uninstall' and (method in component.get('installed_methods',[]) if component_id=='open-webui' else component.get('installed')):
                raise RuntimeError(component_id+' removal is incomplete; installation is still discoverable')
            return result

        self.jobs.background(job, work)
        return job

    def model_pull(self, model: str, runtime: str = 'ollama') -> dict[str, Any]:
        model = str(model or '').strip()
        runtime = str(runtime or 'ollama').strip().lower()
        if runtime not in {'ollama', 'llama_cpp'}:
            raise HTTPException(400, 'runtime must be ollama or llama_cpp')
        try:runtime_policy.require_exclusive(runtime,require_installed=True)
        except ValueError as exc:raise HTTPException(409,str(exc))
        if runtime == 'ollama':
            if not _MODEL_RE.fullmatch(model):
                raise HTTPException(400, 'Invalid Ollama model name')
            # Catalog browsing and selection are runtime-independent. The queued pull
            # converges the optional Ollama runtime automatically if it is absent/stopped.
        else:
            if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?::[A-Za-z0-9_.-]+)?', model):
                raise HTTPException(400, 'llama.cpp pull expects Hugging Face GGUF repo syntax: owner/repo[:quant]')
            status = next((x for x in runtime_status() if x.get('id') == 'llama_cpp'), {})
            if not status.get('management_tooling_ready'):
                raise HTTPException(409, 'The coordinator llama.cpp GGUF management/downloader toolchain is not ready. Use Runtimes -> llama.cpp -> Install/Update, or rerun the AIM OS repair to self-heal it. Cluster inference remains worker-only.')
        job = self.jobs.create('model.pull', {'model': model, 'runtime': runtime, 'owner': 'coordinator'})

        def work(job_id: str):
            if node_policy.load() and runtime=='ollama':
                result=_run_stream(self.jobs,job_id,[HELPER,'model','pull','ollama',model])
                result.update(model=model,runtime=runtime,installed=True,daemonless=True)
                result['consumer_sync']=self._sync_model_consumers(job_id)
                return result
            self.jobs.update(job_id, progress=10, message=f'Pulling {model} into central {runtime} model store')
            if runtime == 'llama_cpp':
                result = _run_stream(self.jobs, job_id, [HELPER, 'model', 'pull', 'llama_cpp', model])
                self.jobs.update(job_id, progress=92, message='Refreshing llama.cpp model router')
                result['model'] = model; result['runtime'] = runtime; result['installed'] = True; result['owner'] = 'coordinator'
                result['consumer_sync'] = self._sync_model_consumers(job_id)
                return result
            status = next((x for x in runtime_status() if x.get('id') == 'ollama'), {})
            if not status.get('installed'):
                raise RuntimeError('Install Ollama explicitly from Runtimes first')
            if not status.get('healthy'):
                raise RuntimeError('Ollama is stopped; start it explicitly from Runtimes')
            status = next((x for x in runtime_status() if x.get('id') == 'ollama'), {})
            if not status.get('installed') or not status.get('healthy'):
                raise RuntimeError('Ollama runtime convergence did not produce a healthy loopback API on 127.0.0.1:11434')
            self.jobs.update(job_id, progress=10, message=f'Pulling {model} into central Ollama model store')
            with httpx.Client(timeout=None) as client:
                with client.stream('POST', 'http://127.0.0.1:11434/api/pull', json={'model': model}) as r:
                    r.raise_for_status()
                    seen = 0
                    for line in r.iter_lines():
                        if not line: continue
                        seen += 1; self.jobs.log(job_id, line)
                        try:
                            event = json.loads(line); total = event.get('total') or 0; completed = event.get('completed') or 0
                            if total and completed:
                                pct = 10 + min(85, int(completed * 85 / total))
                                self.jobs.update(job_id, progress=pct, message=event.get('status') or 'Pulling model')
                        except Exception:
                            if seen % 5 == 0: self.jobs.update(job_id, progress=min(90, 10 + seen), message='Pulling model')
            result = {'model': model, 'runtime': runtime, 'installed': True, 'owner': 'coordinator', 'store': str(MODEL_ROOT / 'ollama')}
            cluster_mode = str(_aim_env_value('AIM_OS_MODE') or os.getenv('AIM_OS_MODE') or 'solo').strip().lower() == 'cluster'
            if cluster_mode:
                # Cluster execution of an Ollama-selected model is intentionally bridged
                # through the existing signed/mTLS GGUF fabric.  Verify the just-pulled
                # Ollama manifest resolves to a readable GGUF blob before calling the job
                # successful; otherwise an apparently compatible catalog entry could fail
                # only when the first inference request is dispatched.
                def canon(value: str) -> str:
                    value = str(value or '').strip().lower()
                    return value if ':' in value.rsplit('/', 1)[-1] else value + ':latest'
                pulled = next((x for x in ollama_models_sync() if canon(x.get('name')) == canon(model)), None)
                if not pulled or not pulled.get('cluster_bridge_ready') or not pulled.get('artifact_path'):
                    cleanup_error = ''
                    try:
                        _run_stream(self.jobs, job_id, [HELPER, 'model', 'delete', 'ollama', model])
                    except Exception as exc:
                        cleanup_error = f' Cleanup warning: {exc}'
                    raise RuntimeError(
                        'Ollama pull completed, but the selected model did not expose a readable GGUF model blob for AIM secure Cluster execution. '
                        'The incompatible pull was removed where possible.' + cleanup_error
                    )
                result['cluster_bridge_ready'] = True
                result['artifact_path'] = pulled.get('artifact_path')
            result['consumer_sync'] = self._sync_model_consumers(job_id)
            return result

        self.jobs.background(job, work)
        return job

    def model_delete(self, model: str, runtime: str = 'ollama') -> dict[str, Any]:
        model = str(model or '').strip(); runtime = str(runtime or 'ollama').strip().lower()
        if runtime not in {'ollama', 'llama_cpp'}:
            raise HTTPException(400, 'runtime must be ollama or llama_cpp')
        if not model:
            raise HTTPException(400, 'model is required')
        if runtime == 'ollama' and not _MODEL_RE.fullmatch(model):
            raise HTTPException(400, 'Invalid Ollama model name')
        if runtime == 'llama_cpp' and not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?::[A-Za-z0-9_.-]+)?', model):
            raise HTTPException(400, 'Invalid llama.cpp model source')

        # Capture all known aliases before the registry/runtime entry is removed so
        # consumers can invalidate a selected router ID as well as the source name.
        removed: dict[str, Any] = {'runtime': runtime, 'name': model}
        if runtime == 'llama_cpp':
            try:
                router_id, info = _resolve_llama_router_model(model, reload=False)
                removed['inference_id'] = router_id
                removed['router_model_id'] = router_id
                removed['router_path'] = str(info.get('path') or '')
            except Exception:
                try:
                    registry = json.loads(LLAMA_MODEL_REGISTRY.read_text(encoding='utf-8')) if LLAMA_MODEL_REGISTRY.exists() else {}
                    entry = registry.get(model) if isinstance(registry, dict) else None
                    if isinstance(entry, dict):
                        removed['inference_id'] = str(entry.get('router_model_id') or '')
                        removed['router_model_id'] = str(entry.get('router_model_id') or '')
                except Exception:
                    pass

        job = self.jobs.create('model.delete', {'model': model, 'runtime': runtime, 'owner': 'coordinator'})

        def work(job_id: str):
            self.jobs.update(job_id, progress=10, message=f'Unloading and deleting {model} from {runtime}')
            result = _run_stream(self.jobs, job_id, [HELPER, 'model', 'delete', runtime, model])
            receipt: dict[str, Any] = {}
            try:
                raw = json.loads(MODEL_DELETE_RECEIPT.read_text(encoding='utf-8'))
                if isinstance(raw, dict) and raw.get('model') == model and raw.get('runtime') == runtime:
                    receipt = raw
            except Exception:
                pass
            self.jobs.update(job_id, progress=90, message='Verifying authoritative model inventory')
            active = active_model_catalog()
            stale = [x for x in active if x.get('runtime') == runtime and (x.get('name') == model or x.get('inference_id') in {removed.get('inference_id'), removed.get('router_model_id')})]
            if stale:
                raise RuntimeError(f'Deleted model is still present in authoritative inventory: {stale}')
            self.jobs.update(job_id, progress=93, message='Pruning deleted model artifact index references')
            artifact_cleanup = self._reconcile_artifact_index(removed)
            if artifact_cleanup.get('live_missing_path_references_remaining'):
                raise RuntimeError('Model artifact index still contains missing-path references after cleanup')
            self.jobs.update(job_id, progress=94, message='Purging deleted model from desired-model and usage policy state')
            policy_cleanup = self._purge_deleted_model_policy(removed)
            if policy_cleanup.get('live_policy_references_remaining'):
                raise RuntimeError('Deleted model still has active autopilot policy references after cleanup')
            consumer = self._sync_model_consumers(job_id, removed=removed)
            result.update(receipt)
            result.update({'model': model, 'runtime': runtime, 'deleted': True, 'owner': 'coordinator', 'artifact_index_cleanup': artifact_cleanup, 'policy_cleanup': policy_cleanup, 'consumer_sync': consumer, 'active_models': active})
            return result

        self.jobs.background(job, work)
        return job


    def app_install(self, manifest: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(manifest, dict):
            raise HTTPException(400, 'manifest is required')
        payload = json.dumps(manifest, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        job = self.jobs.create('app.install', {'id': manifest.get('id'), 'image': manifest.get('image'), 'owner': 'coordinator'})

        def work(job_id: str):
            self.jobs.update(job_id, progress=15, message='Installing OCI application on coordinator')
            return _run_stream(self.jobs, job_id, [HELPER, 'app', 'install'], helper_stdin_text=payload)

        self.jobs.background(job, work)
        return job

    def app_action(self, app_id: str, action: str) -> dict[str, Any]:
        app_id = app_id.strip().lower()
        action = action.strip().lower()
        if not _APP_ID_RE.fullmatch(app_id):
            raise HTTPException(400, 'Invalid app id')
        if action not in {'start', 'stop', 'restart', 'remove'}:
            raise HTTPException(400, 'Unsupported app action')
        job = self.jobs.create(f'app.{action}', {'id': app_id, 'owner': 'coordinator'})

        def work(job_id: str):
            return _run_stream(self.jobs, job_id, [HELPER, 'app', action, app_id])

        self.jobs.background(job, work)
        return job

    async def chat(self, model: str, message: str, system: str = '', runtime: str = 'ollama', max_tokens: int | None = None, messages=None,generation_options=None) -> dict[str, Any]:
        generation_options=dict(generation_options or {})
        supplied_messages=messages
        if node_policy.load():raise HTTPException(409,'Local inference is prohibited; dispatch through the Collaborator fabric')
        if str(os.getenv('AIM_OS_MODE') or 'solo').strip().lower() == 'cluster':
            raise HTTPException(409, 'Coordinator inference is disabled by AIM OS 0.8.1 cluster policy. Requests must execute on approved online workers.')
        model = str(model or '').strip(); message = str(message or ''); system = str(system or '')
        runtime = str(runtime or 'ollama').strip().lower()
        if not model or not message: raise HTTPException(400, 'model and message are required')
        if runtime not in {'ollama', 'llama_cpp'}: raise HTTPException(400, 'runtime must be ollama or llama_cpp')
        messages = []
        if system: messages.append({'role': 'system', 'content': system})
        messages.append({'role':'user','content':message})
        if supplied_messages is not None:messages=supplied_messages
        started = time.perf_counter()
        request_id = self.telemetry.start(runtime, model) if self.telemetry else None
        if request_id:
            self.telemetry.stage(request_id, 'routing', f'Resolving {runtime} model and runtime', 'coordinator')
            self.telemetry.stage(request_id, 'compute-selection', 'Solo mode: this unit is both coordinator and compute worker; local inference is permitted.', 'scheduler')
        try:
            async with httpx.AsyncClient(timeout=300) as client:
                if runtime == 'llama_cpp':
                    router_model, router_info = _resolve_llama_router_model(model, reload=True)
                    if request_id:
                        self.telemetry.stage(request_id, 'model-resolved', f'Router model: {router_model}', 'coordinator')
                    status = _llama_model_status(router_info)
                    if status != 'loaded':
                        if request_id:
                            self.telemetry.stage(request_id, 'model-load', f'Loading {router_model} into coordinator llama.cpp router', 'coordinator')
                        # If a load is already in progress, do not issue a competing load.
                        if status not in {'loading', 'downloading'}:
                            load = await client.post(
                                'http://127.0.0.1:8081/models/load',
                                json={'model': router_model},
                                timeout=30,
                            )
                            if not load.is_success:
                                latest = _llama_router_models(reload=False)
                                item = next((x for x in latest if str(x.get('id') or '') == router_model), router_info)
                                raise HTTPException(
                                    502,
                                    f'llama.cpp could not start loading {router_model}: {_llama_error_detail(load)}; '
                                    + _llama_failure_text(router_model, item),
                                )
                        router_info = await _wait_llama_router_loaded(client, router_model, timeout=300)
                        if request_id:
                            self.telemetry.stage(request_id, 'model-ready', f'{router_model} is loaded and ready', 'coordinator')
                    if request_id:
                        self.telemetry.stage(request_id, 'inference', 'llama.cpp is evaluating prompt and generating tokens', 'coordinator')
                    chat_payload={**generation_options,'model':router_model,'messages':messages,'stream':False}
                    try:
                        requested_max = int(max_tokens) if max_tokens is not None else -1
                    except Exception:
                        requested_max = -1
                    if requested_max > 0:
                        # Explicit caller ceiling only.  Omission means no AIM OS
                        # generation cap; llama.cpp stops at EOS or real context/runtime capacity.
                        chat_payload['max_tokens'] = requested_max
                    r = await client.post(
                        'http://127.0.0.1:8081/v1/chat/completions',
                        json=chat_payload,
                    )
                    # A concurrent router transition can transiently return Loading model.
                    if r.status_code == 503 and 'loading model' in _llama_error_detail(r).lower():
                        await _wait_llama_router_loaded(client, router_model, timeout=300)
                        r = await client.post(
                            'http://127.0.0.1:8081/v1/chat/completions',
                            json=chat_payload,
                        )
                    if not r.is_success:
                        detail = _llama_error_detail(r)
                        if 'failed to load' in detail.lower():
                            latest = _llama_router_models(reload=False)
                            item = next((x for x in latest if str(x.get('id') or '') == router_model), router_info)
                            detail = _llama_failure_text(router_model, item)
                        raise HTTPException(
                            502,
                            f'llama.cpp chat rejected model {router_model}: {detail}',
                        )
                    data = r.json()
                    choices = data.get('choices') or []
                    content = (((choices[0] or {}).get('message') or {}).get('content') if choices else '') or ''
                    timings = data.get('timings') or {}
                    usage = data.get('usage') or {}
                    prompt_tps = timings.get('prompt_per_second')
                    generation_tps = timings.get('predicted_per_second')
                    prompt_n = int(timings.get('prompt_n') or usage.get('prompt_tokens') or 0)
                    predicted_n = int(timings.get('predicted_n') or usage.get('completion_tokens') or 0)
                    elapsed_ms = float(timings.get('prompt_ms') or 0) + float(timings.get('predicted_ms') or 0)
                    combined_tps = round((prompt_n + predicted_n) * 1000.0 / elapsed_ms, 2) if elapsed_ms > 0 else None
                    metrics = {
                        'usage': usage, 'timings': timings, 'router_model': router_model,
                        'prompt_tps': prompt_tps, 'generation_tps': generation_tps,
                        'combined_tps': combined_tps,
                    }
                else:
                    if request_id:
                        self.telemetry.stage(request_id, 'inference', 'Ollama is evaluating prompt and generating tokens', 'coordinator')
                    r = await client.post('http://127.0.0.1:11434/api/chat', json=_ollama_chat_payload(model,messages,generation_options,max_tokens))
                    r.raise_for_status(); data = r.json()
                    for tool in (data.get('message') or {}).get('tool_calls') or []:
                        tool.setdefault('id','call-'+uuid.uuid4().hex[:20]);tool.setdefault('type','function')
                        args=(tool.get('function') or {}).get('arguments')
                        if isinstance(args,dict):tool['function']['arguments']=json.dumps(args)
                    content = (data.get('message') or {}).get('content') or ''
                    prompt_n = int(data.get('prompt_eval_count') or 0)
                    prompt_duration = float(data.get('prompt_eval_duration') or 0)
                    eval_n = int(data.get('eval_count') or 0)
                    eval_duration = float(data.get('eval_duration') or 0)
                    prompt_tps = round(prompt_n * 1e9 / prompt_duration, 2) if prompt_n and prompt_duration else None
                    generation_tps = round(eval_n * 1e9 / eval_duration, 2) if eval_n and eval_duration else None
                    total_duration = float(data.get('total_duration') or 0)
                    combined_tps = round((prompt_n + eval_n) * 1e9 / total_duration, 2) if (prompt_n + eval_n) and total_duration else None
                    metrics = {
                        'total_duration': data.get('total_duration'), 'load_duration': data.get('load_duration'),
                        'prompt_eval_count': prompt_n, 'prompt_eval_duration': data.get('prompt_eval_duration'),
                        'eval_count': eval_n, 'eval_duration': data.get('eval_duration'),
                        'prompt_tps': prompt_tps, 'generation_tps': generation_tps, 'combined_tps': combined_tps,
                        'usage': {'prompt_tokens': prompt_n, 'completion_tokens': eval_n, 'total_tokens': prompt_n + eval_n},
                    }
        except HTTPException as exc:
            if request_id and self.telemetry:
                self.telemetry.fail(request_id, exc.detail)
            raise
        except httpx.HTTPStatusError as exc:
            endpoint = 'llama.cpp router' if runtime == 'llama_cpp' else 'Ollama'
            detail = _llama_error_detail(exc.response) if exc.response is not None else str(exc)
            if request_id and self.telemetry:
                self.telemetry.fail(request_id, detail)
            raise HTTPException(502, f'Coordinator {endpoint} chat failed: {detail}')
        except Exception as exc:
            endpoint = 'llama.cpp router' if runtime == 'llama_cpp' else 'Ollama'
            if request_id and self.telemetry:
                self.telemetry.fail(request_id, str(exc))
            raise HTTPException(502, f'Coordinator {endpoint} chat failed: {exc}')
        latency_ms = round((time.perf_counter()-started)*1000,2)
        if request_id and self.telemetry:
            self.telemetry.finish(request_id, metrics, latency_ms, workers=[], distributed=False)
        return {
            'request_id': request_id, 'model': model, 'runtime': runtime, 'message': content,
            'latency_ms': latency_ms, 'owner': 'coordinator', 'execution_plane': 'coordinator-runtime',
            'distributed':False,'workers':[],'metrics':metrics,'raw_choices':data.get('choices') or ([{'index':0,'message':data.get('message') or {'role':'assistant','content':content},'finish_reason':'stop'}] if runtime=='ollama' else []),'raw_usage':data.get('usage') or metrics.get('usage') or {},
        }

    def diagnostics(self) -> dict[str, Any]:
        # Diagnostics is an observational endpoint. A broken optional probe must be
        # reported as degraded data instead of collapsing the whole endpoint to 500.
        probe_errors: dict[str, dict[str, str]] = {}

        def error_detail(label: str, exc: Exception) -> dict[str, str]:
            detail = str(exc).strip() or repr(exc)
            return {'probe': label, 'type': type(exc).__name__, 'detail': detail[:1200]}

        def safe_probe(label: str, fn: Callable[[], Any], fallback: Any) -> Any:
            try:
                return fn()
            except Exception as exc:
                probe_errors[label] = error_detail(label, exc)
                return fallback

        def cmd(args: list[str]) -> dict[str, Any]:
            try:
                p = subprocess.run(args, capture_output=True, text=True, timeout=5)
                return {'exit_code': p.returncode, 'stdout': (p.stdout or '')[-12000:], 'stderr': (p.stderr or '')[-4000:]}
            except Exception as exc:
                return {'exit_code': -1, 'stdout': '', 'stderr': str(exc)[:1200]}

        runtimes = safe_probe('runtimes', runtime_status, [])
        interfaces_agents = safe_probe('interfaces_agents', interface_agent_status, [])
        apps = safe_probe('apps', app_list, [])
        recent_jobs = safe_probe('recent_jobs', lambda: self.jobs.list()[:20], [])
        result = {
            'timestamp': time.time(), 'role': 'coordinator', 'plane': 'control-storage',
            'coordinator_service_active': _service_active('aim-mesh-coordinator.service'),
            'network': cmd(['ip', '-br', 'addr']), 'routes': cmd(['ip', '-4', 'route']),
            'disk_root': cmd(['df', '-h', '/']), 'disk_model_store': cmd(['df', '-h', str(MODEL_ROOT)]),
            'runtimes': runtimes, 'interfaces_agents': interfaces_agents, 'apps': apps, 'recent_jobs': recent_jobs,
            'model_store': str(MODEL_ROOT), 'app_store': str(APP_ROOT),
            'status': 'degraded' if probe_errors else 'ok',
            'degraded': bool(probe_errors),
            'probe_errors': probe_errors,
        }
        return result
