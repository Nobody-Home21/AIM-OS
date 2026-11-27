"""AIM OS opt-in audio.cpp TTS/ASR bridge; no audio workloads in text-chat catalog.

The audio.cpp server is a separate, administrator-installed runtime. Its GGUF
architecture and family are not interchangeable with llama.cpp. This module
exposes authenticated coordinator/worker endpoints without exposing the local
loopback audio.cpp listener across the cluster.
"""
from __future__ import annotations
import asyncio
import base64
import binascii
import hashlib
import json
import os
import re
import struct
import time
import uuid
from email.parser import BytesParser
from email import policy
from pathlib import Path
from typing import Any

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import Response

CONFIG_PATH = Path('/etc/aim-os/audio-cpp.json')
MAX_AUDIO_BYTES = 16 * 1024 * 1024
MAX_SPEECH_BYTES = 48 * 1024 * 1024
MAX_MODEL_NAME = 128
AUDIO_PORT = 18082

# Audio.cpp's shared Hugging Face repository is a multi-family collection of
# audio workloads, not a single generative text-chat model.  Never advertise
# or dispatch it through the llama.cpp chat catalog, even when legacy GGUF
# metadata cannot be fully inspected.  This can only deny execution.
KNOWN_AUDIO_REPOSITORIES = frozenset({'audio-cpp/audio.cpp-gguf'})

def is_audio_repository_model(model: str) -> bool:
    repo = str(model or '').strip().split(':', 1)[0].lower()
    return repo in KNOWN_AUDIO_REPOSITORIES



# Bounded, streaming GGUF v2/v3 metadata reader.  Tokenizers commonly contain
# 100,000+ vocabulary strings; such arrays are skipped rather than materialized.
GGUF_METADATA_LIMIT = 512 * 1024 * 1024
GGUF_STRING_LIMIT = 64 * 1024 * 1024
GGUF_ARRAY_LIMIT = 4_000_000
GGUF_ENTRY_LIMIT = 1_000_000
GGUF_SCALARS = {0:'B', 1:'b', 2:'H', 3:'h', 4:'I', 5:'i', 6:'f', 7:'?', 10:'Q', 11:'q', 12:'d'}


def gguf_metadata(path: str | Path, wanted: tuple[str, ...] = ('general.architecture', 'audiocpp.family', 'audiocpp.task')) -> dict[str, Any]:
    """Inspect GGUF metadata with bounded I/O and without loading tokenizer arrays.

    Metadata is checked to its end, including skipped values.  Tensor data is
    deliberately not parsed: the selected inference runtime validates tensors.
    """
    result: dict[str, Any] = {}
    keys = frozenset(wanted)
    with Path(path).open('rb') as f:
        file_length = os.fstat(f.fileno()).st_size
        if f.read(4) != b'GGUF':
            raise ValueError('Missing GGUF magic')
        header = f.read(20)
        if len(header) != 20:
            raise ValueError('Truncated GGUF header')
        version, tensor_count, entry_count = struct.unpack('<IQQ', header)
        if version not in (2, 3):
            raise ValueError('Unsupported GGUF metadata version')
        if tensor_count > 2_000_000 or entry_count > GGUF_ENTRY_LIMIT:
            raise ValueError('GGUF header exceeds safety limits')
        limit = min(file_length, GGUF_METADATA_LIMIT)

        def bounded(n: int):
            if n < 0 or f.tell() + n > limit:
                raise ValueError('Truncated or oversized GGUF metadata')

        def read(n: int) -> bytes:
            bounded(n)
            data = f.read(n)
            if len(data) != n:
                raise ValueError('Truncated GGUF field')
            return data

        def skip(n: int):
            bounded(n)
            f.seek(n, os.SEEK_CUR)

        def string(capture: bool, maximum: int = GGUF_STRING_LIMIT):
            length = struct.unpack('<Q', read(8))[0]
            if length > maximum:
                raise ValueError('GGUF string exceeds safety limit')
            if capture:
                try:
                    return read(length).decode('utf-8', 'strict')
                except UnicodeDecodeError as exc:
                    raise ValueError('Invalid GGUF UTF-8 metadata') from exc
            skip(length)
            return None

        def value(kind: int, capture: bool):
            if kind == 8:
                return string(capture, maximum=8192 if capture else GGUF_STRING_LIMIT)
            if kind == 9:
                element_kind, count = struct.unpack('<IQ', read(12))
                # GGUF arrays contain scalar values or strings, never nested arrays.
                if element_kind == 9 or (element_kind not in GGUF_SCALARS and element_kind != 8):
                    raise ValueError('Unsupported GGUF array element type')
                if count > GGUF_ARRAY_LIMIT and element_kind == 8:
                    raise ValueError(f'GGUF string array exceeds safety limit: count={count}, max={GGUF_ARRAY_LIMIT}')
                # Fixed-width arrays can be skipped in O(1), without allocating
                # memory.  The metadata byte boundary and file size provide the
                # meaningful bound, not a tokenizer-array element-count guess.
                if element_kind != 8:
                    item_size = struct.calcsize('<' + GGUF_SCALARS[element_kind])
                    if count > max(0, limit - f.tell()) // item_size:
                        raise ValueError(f'GGUF fixed-width array exceeds readable metadata: count={count}, item_bytes={item_size}')
                if capture:
                    raise ValueError('Expected a scalar GGUF metadata value')
                if element_kind == 8:
                    for _ in range(count):
                        string(False)
                else:
                    skip(count * struct.calcsize('<' + GGUF_SCALARS[element_kind]))
                return None
            if kind not in GGUF_SCALARS:
                raise ValueError('Unsupported GGUF metadata value type')
            fmt = '<' + GGUF_SCALARS[kind]
            raw = read(struct.calcsize(fmt)) if capture else None
            if raw is None:
                skip(struct.calcsize(fmt))
                return None
            return struct.unpack(fmt, raw)[0]

        for _ in range(entry_count):
            key = string(True, maximum=1024)
            kind = struct.unpack('<I', read(4))[0]
            try:
                if key in keys:
                    if key in result:
                        raise ValueError('Duplicate GGUF routing metadata key')
                    result[key] = value(kind, True)
                else:
                    value(kind, False)
            except ValueError as exc:
                # Explain which field failed; never silently accept malformed
                # lengths or infer a model family from a failed read.
                raise ValueError(f'GGUF metadata key {key[:100]!r}: {exc}') from exc
    return result


def model_gguf_path(path: str | Path) -> Path:
    root = Path(path)
    if root.is_file(): return root
    if root.is_dir():
        preferred = root/'model.gguf'
        if preferred.is_file(): return preferred
        candidates = sorted(x for x in root.glob('*.gguf') if x.is_file())
        if len(candidates) == 1: return candidates[0]
    raise ValueError('Model path must be a GGUF file or an unambiguous package directory')

def architecture(path: str | Path) -> str:
    try:
        return str(gguf_metadata(path).get('general.architecture') or '').strip().lower()
    except (OSError, ValueError, struct.error):
        return ''


def refuse_audio_in_chat(path: str | Path, runtime: str = 'llama_cpp') -> None:
    try:
        name = str(gguf_metadata(path).get('general.architecture') or '').strip().lower()
    except (OSError, ValueError, struct.error) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else 'GGUF file cannot be read'
        raise HTTPException(409, f'GGUF metadata validation failed: {reason}. Verify the model artifact and runtime compatibility.') from exc
    if not name:
        raise HTTPException(409, 'GGUF metadata has no general.architecture; model execution denied before worker reservation')
    if name == 'audiocpp':
        raise HTTPException(409,
            f'GGUF architecture audiocpp is an audio.cpp model, not a {runtime} chat model. '
            'Configure it on a Collaborator with audio.cpp, then use /aim/v21/openai/v1/audio/speech '
            'or /aim/v21/openai/v1/audio/transcriptions. Audio models cannot be used via chat/completions.')


def audio_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {'models': [], 'host': '127.0.0.1', 'port': AUDIO_PORT}
    if not isinstance(data, dict) or data.get('host', '127.0.0.1') != '127.0.0.1' or int(data.get('port', AUDIO_PORT)) != AUDIO_PORT:
        raise ValueError('audio.cpp server must bind to 127.0.0.1:18082')
    return data


def registered_models(config: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for m in config.get('models') or []:
        if not isinstance(m, dict): continue
        mid = str(m.get('id') or '')
        family = str(m.get('family') or '')
        task = str(m.get('task') or '')
        p = Path(str(m.get('path') or ''))
        if not re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', mid) or not re.fullmatch(r'[a-z0-9_]{2,64}', family): continue
        if task not in {'tts', 'asr'} or not p.is_absolute(): continue
        try:
            meta = gguf_metadata(model_gguf_path(p), ('general.architecture','audiocpp.family'))
        except (OSError, ValueError, struct.error):
            continue
        if str(meta.get('general.architecture') or '').lower() != 'audiocpp': continue
        embedded_family = str(meta.get('audiocpp.family') or '')
        if embedded_family and embedded_family != family: continue
        out.append({'id':mid,'family':family,'task':task,'architecture':'audiocpp', 'path':str(p)})
    return out


def _matched(config: dict[str, Any], model: str, task: str) -> dict[str, Any]:
    item = next((x for x in registered_models(config) if x['id'] == model and x['task'] == task), None)
    if not item: raise HTTPException(409, f'Audio model {model!r} is not registered as a supported {task} model on this worker')
    return item


def _body_limits(raw: bytes, limit: int):
    if len(raw) > limit: raise HTTPException(413, 'Audio request exceeds configured size limit')


def parse_multipart_upload(body: bytes, content_type: str) -> tuple[str, bytes, str, str]:
    """Parse one bounded WAV multipart upload without external python-multipart."""
    if (len(content_type) > 300 or any(c in content_type for c in '\r\n')
            or not content_type.lower().startswith('multipart/form-data;')):
        raise HTTPException(415, 'Only multipart/form-data audio uploads are supported')
    _body_limits(body, MAX_AUDIO_BYTES)
    try:
        header = content_type.encode('ascii', 'strict')
    except UnicodeEncodeError:
        raise HTTPException(400,'Invalid multipart content type')
    msg = BytesParser(policy=policy.default).parsebytes(
        b'MIME-Version: 1.0\r\nContent-Type: ' + header + b'\r\n\r\n' + body)
    if not msg.is_multipart(): raise HTTPException(400, 'Invalid multipart encoding')
    found: dict[str, bytes] = {}
    for part in msg.iter_parts():
        name = part.get_param('name', header='content-disposition')
        if not name or name not in {'model','language','file'} or name in found: raise HTTPException(400, 'Unexpected or duplicate multipart field')
        value = part.get_payload(decode=True)
        if not isinstance(value, bytes): raise HTTPException(400, 'Invalid multipart field')
        found[name] = value
    try:
        model = found['model'].decode('utf-8')
        language = found.get('language', b'').decode('utf-8')
        audio = found['file']
    except (KeyError, UnicodeDecodeError): raise HTTPException(400, 'model and WAV file required')
    if len(audio) > MAX_AUDIO_BYTES or len(audio) < 12 or audio[:4] != b'RIFF' or audio[8:12] != b'WAVE':
        raise HTTPException(415, 'A RIFF/WAVE audio upload is required')
    if len(model) > MAX_MODEL_NAME or len(language) > 32: raise HTTPException(400, 'Invalid audio input fields')
    return model, audio, language, 'audio/wav'


def _auth_worker(app, request: Request, operation: str) -> dict[str, Any]:
    from .node_control_v05 import _require_workload_lease
    return _require_workload_lease(app, request, operation)

def _require_claimed_model(lease: dict[str, Any], model: str):
    if (lease.get('claims') or {}).get('model') != model:
        raise HTTPException(403, 'Signed audio workload lease model mismatch')


def _worker_owner(app, request_id: str):
    safety = getattr(app.state, 'safety_v56', None)
    owner = (safety or {}).get('owner') or {}
    if (not request_id or owner.get('request_id') != request_id
            or owner.get('role') != 'leader' or owner.get('cleanup_failed')):
        raise HTTPException(409, 'Audio execution requires an active matching leader reservation')
    if float(owner.get('expires_at') or 0) <= time.time():
        raise HTTPException(409, 'Audio execution reservation expired')


def install_worker_audio(app):
    if getattr(app.state, 'audio_v21_installed', False): return
    app.state.audio_v21_installed = True
    state = {'lock':asyncio.Lock()}; app.state.audio_v21 = state

    @app.get('/aim/v21/node/audio/models')
    async def models(request: Request):
        _auth_worker(app, request, 'audio-models')
        try:
            config = audio_config(); registered = registered_models(config)
            async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
                r = await client.get(f'http://127.0.0.1:{AUDIO_PORT}/health')
                listing = await client.get(f'http://127.0.0.1:{AUDIO_PORT}/v1/models')
                ready = r.is_success and listing.is_success and r.json().get('status') == 'ok'
                native = listing.json().get('data') or []
                native_ids = {str(x.get('id') or '') for x in native if isinstance(x,dict)}
                registered = [x for x in registered if x['id'] in native_ids]
        except (ValueError, OSError, AttributeError, httpx.HTTPError):
            registered=[]; ready=False
        return {'runtime':'audio_cpp','ready':ready,'models':[
            {k:v for k,v in m.items() if k != 'path'} for m in registered]}

    @app.post('/aim/v21/node/audio/speech')
    async def speech(request: Request):
        lease = _auth_worker(app, request, 'audio-speech')
        request_id = str(lease.get('request_id') or '')
        _worker_owner(app, request_id)
        raw = await request.body(); _body_limits(raw, 32*1024)
        try: body=json.loads(raw)
        except ValueError: raise HTTPException(400, 'Invalid JSON speech request')
        if not isinstance(body,dict): raise HTTPException(400,'Invalid speech request')
        model = str(body.get('model') or ''); _require_claimed_model(lease, model); _matched(audio_config(),model,'tts')
        content = str(body.get('input') or '')
        if not content or len(content)>10000: raise HTTPException(400,'Speech input must be 1-10000 characters')
        args={k:body[k] for k in ('model','input','voice','speed','response_format') if k in body}
        if 'response_format' in args and args['response_format'] not in {'wav',None}:
            raise HTTPException(400, 'This bridge supports WAV audio output')
        async with state['lock']:
            _worker_owner(app,request_id)
            try:
                async with httpx.AsyncClient(timeout=300.0,trust_env=False) as client:
                    r=await client.post(f'http://127.0.0.1:{AUDIO_PORT}/v1/audio/speech',json=args)
            except httpx.HTTPError as exc: raise HTTPException(502, f'Local audio.cpp speech runtime unavailable: {type(exc).__name__}')
        if not r.is_success: raise HTTPException(502, f'audio.cpp rejected speech request: HTTP {r.status_code}: {r.text[:400]}')
        if len(r.content)>MAX_SPEECH_BYTES or r.content[:4]!=b'RIFF': raise HTTPException(502,'audio.cpp did not return bounded WAV data')
        return Response(content=r.content,media_type='audio/wav')

    @app.post('/aim/v21/node/audio/transcriptions')
    async def transcriptions(request: Request):
        lease = _auth_worker(app, request, 'audio-transcribe')
        request_id = str(lease.get('request_id') or '')
        _worker_owner(app, request_id)
        raw=await request.body(); _body_limits(raw,MAX_AUDIO_BYTES*2)
        try: body=json.loads(raw)
        except ValueError: raise HTTPException(400,'Invalid transcription JSON')
        if not isinstance(body,dict): raise HTTPException(400,'Invalid transcription JSON')
        model=str(body.get('model') or '')
        _require_claimed_model(lease, model)
        _matched(audio_config(),model,'asr')
        try: audio=base64.b64decode(str(body.get('audio_base64') or ''),validate=True)
        except (ValueError, binascii.Error): raise HTTPException(400,'Invalid base64 audio')
        if len(audio)>MAX_AUDIO_BYTES or audio[:4]!=b'RIFF' or audio[8:12]!=b'WAVE': raise HTTPException(415,'WAV audio required')
        language=str(body.get('language') or '')
        if len(language)>32: raise HTTPException(400,'Invalid language')
        form={'model':model}
        if language:form['language']=language
        async with state['lock']:
            _worker_owner(app,request_id)
            try:
                async with httpx.AsyncClient(timeout=300.0,trust_env=False) as client:
                    r=await client.post(f'http://127.0.0.1:{AUDIO_PORT}/v1/audio/transcriptions', data=form,files={'file':('input.wav',audio,'audio/wav')})
            except httpx.HTTPError as exc: raise HTTPException(502,f'Local audio.cpp ASR runtime unavailable: {type(exc).__name__}')
        if not r.is_success: raise HTTPException(502,f'audio.cpp rejected transcription: HTTP {r.status_code}: {r.text[:400]}')
        try: result=r.json()
        except ValueError:raise HTTPException(502,'audio.cpp returned invalid transcription JSON')
        if not isinstance(result,dict) or not isinstance(result.get('text'),str):raise HTTPException(502,'audio.cpp returned no transcript')
        return {'text':result['text'], 'model':model, 'timing':result.get('timing')}


def install_coordinator_audio(app):
    if getattr(app.state,'audio_v21_installed',False): return
    app.state.audio_v21_installed=True
    from .cluster_fabric_v06 import _require_admin, _require_interface_or_admin, _member_eligible, _worker_endpoint, _issue_fabric_lease
    from .fabric_http import coordinator_worker_client

    async def available():
        fabric=app.state.fabric_v06
        workers=await fabric.refresh_workers()
        workers=[w for w in workers if w.get('approved') and w.get('state')=='online' and _member_eligible(app,str(w.get('node_id') or ''),fabric.state)
                 and (w.get('node_profile') or {}).get('role','collaborator') in {'collaborator','worker'} and not (w.get('node_profile') or {}).get('draining')
                 and (w.get('compute') or {}).get('reservation_protocol')=='v56-request-owned-shards']
        headers={'Authorization':f"Bearer {getattr(app.state,'cluster_key','')}"}
        results=[]
        async def probe(w):
            wid=str(w.get('node_id') or '')
            lease=_issue_fabric_lease(app,operation='audio-models',target_node_id=wid,request_id='audio-probe-'+uuid.uuid4().hex[:12],ttl_seconds=30)
            try:
                async with coordinator_worker_client(timeout=5.0) as client:
                    r=await client.get(_worker_endpoint(w)+'/aim/v21/node/audio/models',headers={**headers,'X-AIM-Fabric-Lease':lease})
                if r.is_success:
                    data=r.json()
                    if data.get('ready') and isinstance(data.get('models'),list):return [(w,x) for x in data['models'] if isinstance(x,dict)]
            except (httpx.HTTPError,ValueError,KeyError): pass
            return []
        if workers:
            groups=await asyncio.gather(*(probe(w) for w in workers))
            for group in groups:results.extend(group)
        return results

    @app.get('/aim/v21/audio/models')
    async def models(request: Request):
        _require_admin(app,request)
        items=await available()
        return {'runtime':'audio_cpp','items':[{**x,'node_id':str(w.get('node_id') or ''),'node_name':str(w.get('name') or '')} for w,x in items]}

    async def execute(task: str, model: str, payload: dict[str,Any]):
        items=[(w,x) for w,x in await available() if x.get('id')==model and x.get('task')==task]
        if not items:raise HTTPException(409, f'No Approved + Online audio.cpp worker registered for {task} model {model!r}; check worker audio.cpp service, family and task')
        fabric=app.state.fabric_v06
        workers=[]
        for w,x in items:
            if str(w.get('node_id') or '') not in {str(a.get('node_id') or '') for a in workers}:workers.append(w)
        rid='audio-'+uuid.uuid4().hex[:20]
        leader=None;reserved=False;renew_task=None
        headers={'Authorization':f"Bearer {getattr(app.state,'cluster_key','')}"}
        try:
            # This is the same atomic worker ownership pool used by chat workloads.
            leader,peers=await fabric.pool.acquire(rid,workers,0,timeout=60,allow_sharding=False)
            if peers:raise HTTPException(503,'Audio execution does not support model sharding')
            await fabric._reservation(leader,rid,'reserve','leader')
            reserved=True
            executing_task=asyncio.current_task()
            async def renew():
                try:
                    while True:
                        await asyncio.sleep(3)
                        await fabric._reservation(leader,rid,'renew','leader')
                except asyncio.CancelledError:
                    raise
                except BaseException:
                    fabric._resource_quarantine.add(str(leader.get('node_id') or ''))
                    if executing_task: executing_task.cancel()
                    raise
            renew_task=asyncio.create_task(renew())
            operation='audio-speech' if task=='tts' else 'audio-transcribe'
            lease=_issue_fabric_lease(app,operation=operation,target_node_id=str(leader.get('node_id')),request_id=rid,ttl_seconds=900,claims={'model':model})
            route='speech' if task=='tts' else 'transcriptions'
            async with coordinator_worker_client(timeout=310) as client:
                r=await client.post(_worker_endpoint(leader)+f'/aim/v21/node/audio/{route}',headers={**headers,'X-AIM-Fabric-Lease':lease},json=payload)
            if not r.is_success:
                raise HTTPException(502, f'Audio worker rejected {task}: HTTP {r.status_code}: {r.text[:600]}')
            return r
        except TimeoutError:
            raise HTTPException(503,'Audio.cpp workers are busy; audio admission wait exceeded 60 seconds')
        finally:
            if renew_task:
                renew_task.cancel();await asyncio.gather(renew_task,return_exceptions=True)
            # Cancellation-shielded cleanup prevents stale cross-runtime reservations.
            async def finish():
                if leader and reserved:
                    try: await fabric._reservation(leader,rid,'release','leader')
                    except BaseException: fabric._resource_quarantine.add(str(leader.get('node_id') or ''))
                await fabric.pool.release(rid)
            cleanup=asyncio.create_task(finish())
            try:await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                await cleanup
                raise

    @app.post('/aim/v06/openai/v1/audio/speech')
    @app.post('/aim/v21/openai/v1/audio/speech')
    async def speech(request: Request):
        _require_interface_or_admin(app,request)
        raw=await request.body();_body_limits(raw,32*1024)
        try:body=json.loads(raw)
        except ValueError:raise HTTPException(400,'Invalid speech JSON')
        if not isinstance(body,dict):raise HTTPException(400,'Invalid speech JSON')
        model=str(body.get('model') or '').removeprefix('audio_cpp/')
        if not model or len(model)>MAX_MODEL_NAME: raise HTTPException(400,'Provide an audio.cpp model ID')
        r=await execute('tts',model,{**body,'model':model})
        if len(r.content)>MAX_SPEECH_BYTES or r.content[:4]!=b'RIFF':raise HTTPException(502,'Invalid WAV response from audio worker')
        return Response(content=r.content,media_type='audio/wav')

    @app.post('/aim/v06/openai/v1/audio/transcriptions')
    @app.post('/aim/v21/openai/v1/audio/transcriptions')
    async def transcriptions(request: Request):
        _require_interface_or_admin(app,request)
        raw=await request.body();_body_limits(raw,MAX_AUDIO_BYTES)
        model,wav,language,_=parse_multipart_upload(raw,request.headers.get('content-type',''))
        model=model.removeprefix('audio_cpp/')
        r=await execute('asr',model,{'model':model,'language':language,'audio_base64':base64.b64encode(wav).decode('ascii')})
        try:data=r.json()
        except ValueError:raise HTTPException(502,'Worker returned invalid transcription data')
        return {'text':data['text'],'model':model,'timing':data.get('timing')}
