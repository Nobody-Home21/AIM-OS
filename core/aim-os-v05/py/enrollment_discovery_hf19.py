"""Approval-based first enrollment over the existing AIM OS LAN discovery channel.

Discovery packets are untrusted hints. No coordinator trust is accepted from a
beacon or from bootstrap HTTP. An administrator proves physical/portal access to
the worker by entering its 128-bit pairing code. The resulting enrollment bundle
is encrypted and authenticated with that code, and normal pinned HTTPS enrollment
then provides the cluster credentials. Previous membership always blocks this path.
"""
from __future__ import annotations
import argparse, base64, contextlib, fcntl, hashlib, hmac, http.client, ipaddress
import json, os, re, secrets, socket, stat, subprocess, tempfile, time, urllib.parse
from pathlib import Path
try:
    from . import enrollment_v59 as enrollment, role_policy_v59 as policy
except ImportError:
    import enrollment_v59 as enrollment
    import role_policy_v59 as policy

CLIENT_ROOT = Path('/etc/aim-os/enrollment-discovery')
SERVER_ROOT = Path('/var/lib/aim-os/enrollment-requests-hf19')
DISCOVERY_PORT = 7819
API = '/aim/v66/enrollment'
REQUEST_LIFETIME = 86400
MAX_REQUESTS = 256
MAX_PER_ADDRESS = 8
MAX_BODY = 8192
MAX_RESPONSE = 98304
MAX_STORE_BYTES = 8 * 1024 * 1024
ID_RE = re.compile(r'[0-9a-f]{32}')
NODE_RE = re.compile(r'[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
HEX_RE = re.compile(r'[0-9a-f]{64}')


def _directory(path):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
        raise ValueError('Enrollment state directory must be private and owned by its service account')
    return path


def _read(path, default=None, limit=1024*1024):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return default
    with os.fdopen(fd, 'rb') as stream:
        st = os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077 or st.st_size > limit:
            raise ValueError('Unsafe enrollment state file')
        value = json.load(stream)
    if not isinstance(value, dict):
        raise ValueError('Invalid enrollment state')
    return value


@contextlib.contextmanager
def _lock(root, name='state.lock', *, nonblocking=False):
    root = _directory(root)
    fd = os.open(root/name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'a') as stream:
        st = os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
            raise ValueError('Unsafe enrollment lock')
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0))
        except BlockingIOError as exc:
            raise ValueError('Enrollment operation is busy; refresh status before retrying') from exc
        yield


def _write(path, value):
    policy.atomic(path, value, 0o600)


def normalize_code(code):
    if not isinstance(code, str) or len(code) > 128:
        raise ValueError('Enter the pairing code shown on the worker portal')
    code = re.sub(r'[\s-]', '', code.upper())
    if not re.fullmatch(r'[A-Z2-7]{26}', code):
        raise ValueError('Enter the complete 26-character worker pairing code')
    return code


def code_verifier(code, request_id, node_id):
    return hashlib.sha256(('AIM-ENROLL-HF19\0'+request_id+'\0'+node_id+'\0'+normalize_code(code)).encode()).hexdigest()


def request_fingerprint(body):
    bound = {key: body[key] for key in ('request_id', 'node_id', 'name', 'code_verifier', 'poll_hash')}
    return hashlib.sha256(json.dumps(bound, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def validate_request(body):
    if not isinstance(body, dict) or set(body) != {'request_id', 'node_id', 'name', 'code_verifier', 'poll_hash', 'fingerprint'}:
        raise ValueError('Invalid enrollment request fields')
    for key, pattern in [('request_id', ID_RE), ('node_id', NODE_RE), ('code_verifier', HEX_RE), ('poll_hash', HEX_RE), ('fingerprint', HEX_RE)]:
        if not isinstance(body[key], str) or not pattern.fullmatch(body[key]):
            raise ValueError('Invalid enrollment request '+key)
    name = body['name']
    if not isinstance(name, str) or not 1 <= len(name) <= 128 or any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise ValueError('Invalid enrollment node name')
    if not hmac.compare_digest(body['fingerprint'], request_fingerprint(body)):
        raise ValueError('Enrollment request fingerprint mismatch')
    return dict(body)


def _binding(row):
    return json.dumps({key: row[key] for key in ('request_id', 'node_id', 'fingerprint')}, sort_keys=True, separators=(',', ':')).encode()


def encrypt_bundle(code, row, bundle):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = secrets.token_bytes(12)
    key = hashlib.sha256(b'AIM-ENROLL-HF19-AES256\0'+normalize_code(code).encode()).digest()
    plaintext = json.dumps({'binding': json.loads(_binding(row)), 'bundle': bundle}, separators=(',', ':')).encode()
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, b'AIM-ENROLL-HF19\0'+_binding(row))
    return {'version': 19, 'nonce': base64.b64encode(nonce).decode(), 'ciphertext': base64.b64encode(ciphertext).decode()}


def decrypt_bundle(code, row, envelope):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if not isinstance(envelope, dict) or envelope.get('version') != 19:
        raise ValueError('Unsupported approval envelope')
    try:
        nonce = base64.b64decode(envelope.get('nonce', ''), validate=True)
        raw = str(envelope.get('ciphertext', ''))
        if len(nonce) != 12 or len(raw) > MAX_RESPONSE:
            raise ValueError('Invalid approval envelope size')
        ciphertext = base64.b64decode(raw, validate=True)
        key = hashlib.sha256(b'AIM-ENROLL-HF19-AES256\0'+normalize_code(code).encode()).digest()
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, b'AIM-ENROLL-HF19\0'+_binding(row))
        payload = json.loads(plaintext)
        if payload.get('binding') != json.loads(_binding(row)) or not isinstance(payload.get('bundle'), dict):
            raise ValueError('Approval identity mismatch')
        return payload['bundle']
    except Exception as exc:
        raise ValueError('Approval authentication failed; enrollment was not attempted') from exc


class RequestStore:
    """Bounded, locked, durable coordinator requests; no plaintext pairing codes."""
    def __init__(self, root=None):
        self.root = Path(root) if root is not None else SERVER_ROOT
        self.path = self.root/'requests.json'

    def _load(self):
        data = _read(self.path, {'items': {}}, limit=MAX_STORE_BYTES)
        self._housekeeping_changed = False
        if not isinstance(data.get('items'), dict):
            raise ValueError('Invalid enrollment request store')
        now = time.time()
        for rid, row in list(data['items'].items()):
            if now > row.get('request_expires_at', 0)+REQUEST_LIFETIME:
                del data['items'][rid]
                self._housekeeping_changed = True
            elif row['state'] == 'approving' and now > row['updated_at']+90:
                row.update(state='pending', updated_at=now)
                self._housekeeping_changed = True
            elif row['state'] not in {'completed', 'rejected', 'expired'} and now > row['expires_at']:
                row.update(state='expired', updated_at=now)
                self._housekeeping_changed = True
                row.pop('envelope', None)
        return data

    def _save(self, data):
        raw = json.dumps(data, sort_keys=True, separators=(',', ':'), allow_nan=False)+'\n'
        if len(raw.encode()) > MAX_STORE_BYTES:
            raise ValueError('Enrollment request storage capacity reached; let approved workers finish or reject stale requests')
        _write(self.path, raw)

    @staticmethod
    def public(row):
        return {key: row[key] for key in ('request_id', 'node_id', 'name', 'address', 'fingerprint', 'state', 'created_at', 'updated_at', 'expires_at')}

    def register(self, body, address):
        body = validate_request(body)
        address = str(ipaddress.ip_address(address))
        with _lock(self.root):
            data = self._load()
            old = data['items'].get(body['request_id'])
            if old:
                if any(old.get(k) != v for k, v in body.items()):
                    raise ValueError('Request identity cannot be replaced')
                if self._housekeeping_changed:
                    self._save(data)
                return self.public(old)
            if len(data['items']) >= MAX_REQUESTS or sum(r['address'] == address for r in data['items'].values()) >= MAX_PER_ADDRESS:
                raise ValueError('Enrollment request capacity reached; inspect existing requests')
            now = time.time()
            row = {**body, 'address': address, 'state': 'pending', 'created_at': now, 'updated_at': now, 'expires_at': now+REQUEST_LIFETIME, 'request_expires_at': now+REQUEST_LIFETIME}
            data['items'][body['request_id']] = row
            self._save(data)
            return self.public(row)

    def list(self):
        with _lock(self.root):
            data = self._load()
            if self._housekeeping_changed:
                self._save(data)
            return sorted((self.public(row) for row in data['items'].values()), key=lambda r: r['created_at'], reverse=True)

    def begin_approval(self, rid, code):
        with _lock(self.root):
            data = self._load()
            row = data['items'].get(rid)
            if not row or row['request_expires_at'] <= time.time():
                raise ValueError('Enrollment request expired or unavailable')
            if row['state'] not in {'pending', 'expired'}:
                raise ValueError('Request is already '+row['state'])
            if not hmac.compare_digest(code_verifier(code, rid, row['node_id']), row['code_verifier']):
                raise ValueError('Pairing code does not match this worker request')
            row.update(state='approving', updated_at=time.time(), generation=secrets.token_hex(16))
            self._save(data)
            return dict(row)

    def finish_approval(self, approved, code, bundle):
        if not isinstance(bundle, dict) or bundle.get('schema') != 'aim.enrollment.v59':
            raise ValueError('Coordinator did not generate a valid enrollment bundle')
        expiry = float(bundle.get('expires_at', 0))
        if expiry <= time.time() or expiry > time.time()+3700:
            raise ValueError('Coordinator returned an invalid enrollment lifetime')
        envelope = encrypt_bundle(code, approved, bundle)
        with _lock(self.root):
            data = self._load()
            row = data['items'].get(approved['request_id'])
            if not row or row.get('generation') != approved['generation'] or row['state'] != 'approving':
                raise ValueError('Enrollment approval was superseded')
            row.update(state='approved', updated_at=time.time(), expires_at=expiry, envelope=envelope)
            self._save(data)
            return self.public(row)

    def approval_failed(self, approved):
        with _lock(self.root):
            data = self._load()
            row = data['items'].get(approved['request_id'])
            if row and row.get('generation') == approved['generation'] and row['state'] == 'approving':
                row.update(state='pending', updated_at=time.time())
                self._save(data)

    def reject(self, rid):
        with _lock(self.root):
            data = self._load()
            row = data['items'].get(rid)
            if not row or row['state'] == 'completed':
                raise ValueError('Enrollment request unavailable or already completed')
            row.update(state='rejected', updated_at=time.time())
            row.pop('envelope', None)
            self._save(data)
            return self.public(row)

    def poll(self, rid, token, *, complete=False):
        if not isinstance(token, str) or not re.fullmatch(r'[0-9a-f]{64}', token):
            raise PermissionError('Enrollment request authentication failed')
        with _lock(self.root):
            data = self._load()
            row = data['items'].get(rid)
            if not row or not hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), row['poll_hash']):
                raise PermissionError('Enrollment request authentication failed')
            if complete and row['state'] == 'approved':
                row.update(state='completed', updated_at=time.time())
                row.pop('envelope', None)
                self._housekeeping_changed = True
            if self._housekeeping_changed:
                self._save(data)
            result = {'request_id': rid, 'state': row['state'], 'expires_at': row['expires_at']}
            if row['state'] == 'approved':
                result['envelope'] = row['envelope']
            return result


def _coordinator_role():
    data = policy.load()
    return bool(data and data['role'] == 'orchestrator')


def install_api(app):
    import asyncio
    from fastapi import HTTPException, Request
    from .cluster_fabric_v06 import _require_admin
    from .privileged_client_v14 import run_helper
    # FastAPI evaluates postponed annotations in the module global namespace.
    globals()['Request'] = Request
    if getattr(app.state, 'enrollment_discovery_hf19', False):
        return
    app.state.enrollment_discovery_hf19 = True
    store = RequestStore()

    def enabled():
        if not _coordinator_role():
            raise HTTPException(409, 'Enrollment requests require an explicit Orchestrator')

    async def body(request):
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > MAX_BODY:
                raise HTTPException(413, 'Enrollment request exceeds 8 KiB')
        try:
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except (ValueError, TypeError):
            raise HTTPException(400, 'Enrollment request must be a JSON object')

    @app.post(API+'/requests')
    async def register(request: Request):
        enabled()
        if not request.client:
            raise HTTPException(400, 'Worker network address unavailable')
        try:
            result = await asyncio.to_thread(store.register, await body(request), request.client.host)
            return {'request_id': result['request_id'], 'state': result['state'], 'expires_at': result['expires_at']}
        except ValueError as exc:
            raise HTTPException(409, str(exc))

    @app.get(API+'/requests')
    async def requests(request: Request):
        _require_admin(app, request)
        enabled()
        return {'items': await asyncio.to_thread(store.list), 'enrollment': 'approval-and-worker-pairing-code'}

    @app.post(API+'/requests/{rid}/approve')
    async def approve(rid: str, request: Request):
        _require_admin(app, request)
        enabled()
        # The existing HTTPS proxy connects from loopback and strips forwarded
        # peer headers. Never accept the pairing secret over remote cleartext HTTP.
        try:
            trusted_transport = bool(request.client and ipaddress.ip_address(request.client.host).is_loopback)
        except ValueError:
            trusted_transport = False
        if not trusted_transport:
            raise HTTPException(403, 'Use the HTTPS Control Center or an SSH loopback tunnel to approve enrollment')
        values = await body(request)
        if set(values) != {'pairing_code'}:
            raise HTTPException(400, 'Worker pairing_code is required')
        approved = None
        try:
            code = normalize_code(values['pairing_code'])
            approved = await asyncio.to_thread(store.begin_approval, rid, code)
            result = await asyncio.to_thread(run_helper, ['enrollment', 'export-stdout'], timeout=45)
            if result.returncode:
                raise ValueError('Enrollment bundle could not be generated; inspect coordinator diagnostics')
            bundle = json.loads(result.stdout)
            return await asyncio.to_thread(store.finish_approval, approved, code, bundle)
        except (ValueError, OSError, RuntimeError) as exc:
            if approved:
                await asyncio.to_thread(store.approval_failed, approved)
            detail = 'Enrollment bundle generation failed; inspect coordinator diagnostics' if isinstance(exc, RuntimeError) else str(exc)
            raise HTTPException(409, detail)

    @app.post(API+'/requests/{rid}/reject')
    async def reject(rid: str, request: Request):
        _require_admin(app, request)
        enabled()
        try:
            return await asyncio.to_thread(store.reject, rid)
        except ValueError as exc:
            raise HTTPException(409, str(exc))

    @app.get(API+'/requests/{rid}/poll')
    async def poll(rid: str, request: Request):
        enabled()
        try:
            result = await asyncio.to_thread(store.poll, rid, request.headers.get('authorization', '').removeprefix('Bearer '))
            from fastapi.responses import JSONResponse
            return JSONResponse(result, headers={'Cache-Control': 'no-store'})
        except PermissionError:
            raise HTTPException(403, 'Enrollment request authentication failed')

    @app.post(API+'/requests/{rid}/complete')
    async def complete(rid: str, request: Request):
        enabled()
        try:
            return await asyncio.to_thread(store.poll, rid, request.headers.get('authorization', '').removeprefix('Bearer '), complete=True)
        except PermissionError:
            raise HTTPException(403, 'Enrollment request authentication failed')


def candidate_from_beacon(payload, peer):
    if not isinstance(payload, dict) or payload.get('product') != 'aim-os' or payload.get('role') != 'coordinator' or payload.get('enrollment_request_version') != 19:
        return None
    try:
        address = ipaddress.ip_address(peer)
        if address.version != 4 or address.is_loopback or address.is_multicast or address.is_unspecified or address.is_reserved or address.is_link_local:
            return None
        parsed = urllib.parse.urlsplit(payload.get('control_url', ''))
        # Never resolve an attacker-selected hostname or connect to a different
        # address than the local discovery datagram source. A clean literal IP
        # avoids DNS rebinding and external HTTP/proxy environment variables.
        if parsed.scheme != 'http' or not parsed.hostname or parsed.username or parsed.password or parsed.path not in {'', '/'} or parsed.query or parsed.fragment:
            return None
        try:
            advertised = ipaddress.ip_address(parsed.hostname)
        except ValueError:
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]{0,252}', parsed.hostname):
                return None
            advertised = address  # Discard hostname; only the packet peer is contacted.
        if advertised != address:
            return None
        port = parsed.port or 80
        if not 1024 <= port <= 65535:
            return None
        return {'url': 'http://'+str(address)+':'+str(port), 'address': str(address), 'name': str(payload.get('name') or address)[:128], 'node_id': str(payload.get('node_id') or '')[:64], 'last_seen': time.time()}
    except (ValueError, TypeError):
        return None


def discover(timeout=12.0):
    timeout = max(0.05, min(15.0, float(timeout)))
    found = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        port = int(policy.read_env().get('AIM_DISCOVERY_PORT', DISCOVERY_PORT))
        sock.bind(('', port))
        deadline = time.monotonic()+timeout
        while time.monotonic() < deadline:
            sock.settimeout(min(1.0, max(.01, deadline-time.monotonic())))
            try:
                raw, address = sock.recvfrom(MAX_BODY+1)
                if len(raw) > MAX_BODY:
                    continue
                candidate = candidate_from_beacon(json.loads(raw), address[0])
                if candidate:
                    found[candidate['url']] = candidate
                    if len(found) >= 32:
                        break
            except (socket.timeout, ValueError, UnicodeError):
                continue
    return list(found.values())


def _request(url, path, body=None, token=''):
    parsed = urllib.parse.urlsplit(url)
    # URL is persisted only after peer-address validation; revalidate state too.
    ipaddress.ip_address(parsed.hostname)
    if parsed.scheme != 'http' or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment or parsed.port is None or not 1024 <= parsed.port <= 65535:
        raise ValueError('Invalid stored enrollment discovery endpoint')
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=15)
    headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer '+token
    try:
        conn.request('POST' if body is not None else 'GET', path, json.dumps(body).encode() if body is not None else None, headers)
        response = conn.getresponse()
        # No redirects, proxy forwarding, or transport trust from this bootstrap channel.
        if response.status not in {200, 201, 202}:
            raise ValueError('Enrollment coordinator returned HTTP '+str(response.status))
        raw = response.read(MAX_RESPONSE+1)
        if len(raw) > MAX_RESPONSE:
            raise ValueError('Enrollment coordinator response exceeds limit')
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError('Invalid enrollment coordinator response')
        return result
    finally:
        conn.close()


def _new_client():
    data = policy.load()
    if not data or data['role'] != 'collaborator' or not enrollment.can_auto_enroll():
        raise ValueError('Automatic enrollment is only available on a never-enrolled Collaborator')
    # The role-manifest identity identifies this request. Enrollment returns the
    # native mesh identity separately; no fabric private keys are created here.
    rid = secrets.token_hex(16)
    code = base64.b32encode(secrets.token_bytes(16)).decode().rstrip('=')
    token = secrets.token_hex(32)
    row = {'request_id': rid, 'node_id': data['node_id'], 'name': socket.gethostname()[:128], 'poll_hash': hashlib.sha256(token.encode()).hexdigest()}
    row['code_verifier'] = code_verifier(code, rid, row['node_id'])
    row['fingerprint'] = request_fingerprint(row)
    return {'request': row, 'pairing_code': code, 'poll_token': token, 'state': 'discovering', 'created_at': time.time(), 'candidates': []}


def _client(create=False):
    value = _read(CLIENT_ROOT/'state.json', limit=131072)
    if value is None and create:
        value = _new_client()
        _write(CLIENT_ROOT/'state.json', value)
    return value or {}


def status():
    membership = enrollment.status()
    eligible = bool(membership.get('automatic_enrollment_allowed', False))
    try:
        data = _client()
    except (ValueError, OSError):
        return {'state': 'blocked', 'automatic_enrollment_allowed': False, 'error': 'Enrollment discovery state needs local administrator repair'}
    state = data.get('state', 'discovering') if eligible else 'disabled-existing-membership'
    if membership.get('enrolled') and data.get('state') == 'completed':
        state = 'completed'
    result = {key: data[key] for key in ('coordinator', 'candidates', 'last_error', 'updated_at', 'enrolled_node_id') if key in data}
    result.update(state=state, automatic_enrollment_allowed=eligible, request_id=data.get('request', {}).get('request_id'), request_fingerprint=data.get('request', {}).get('fingerprint'), request_node_id=data.get('request', {}).get('node_id'))
    return result


def pairing_code():
    if os.geteuid() != 0:
        raise PermissionError('Root administration required')
    if not enrollment.can_auto_enroll():
        return ''
    data = _client()
    if data.get('pairing_code'):
        return data['pairing_code']
    try:
        with _lock(CLIENT_ROOT, nonblocking=True):
            data = _client(create=True)
            return data.get('pairing_code', '')
    except ValueError as exc:
        if 'busy' not in str(exc):
            raise
        return ''


def select_candidate(url):
    with _lock(CLIENT_ROOT, nonblocking=True):
        if not enrollment.can_auto_enroll():
            raise ValueError('Previously enrolled workers require the enrollment portal replacement workflow')
        data = _client(create=True)
        choices = {r['url'] for r in data.get('candidates', []) if r.get('last_seen', 0) > time.time()-120}
        if url not in choices:
            raise ValueError('Select a recently discovered coordinator')
        if data.get('state') in {'pending', 'approved', 'joining', 'completed'} and data.get('coordinator') != url:
            raise ValueError('Reset the pending request before selecting a different coordinator')
        data.update(coordinator=url, selected_by_admin=True, state='selected', updated_at=time.time())
        _write(CLIENT_ROOT/'state.json', data)
    return status()


def reset_request():
    with _lock(CLIENT_ROOT, nonblocking=True):
        if not enrollment.can_auto_enroll():
            raise ValueError('Previous enrollment cannot be reset by discovery')
        old = _client()
        data = _new_client()
        data['candidates'] = old.get('candidates', [])
        _write(CLIENT_ROOT/'state.json', data)
    return status()


def run_once(discovery_timeout=12.0):
    # A successful membership or any historical/partial membership disables this
    # entire flow. A dead coordinator never causes discovery or auto replacement.
    if not enrollment.can_auto_enroll():
        return status()
    with _lock(CLIENT_ROOT, nonblocking=True):
        data = _client(create=True)
        if data.get('state') in {'rejected', 'blocked', 'completed'}:
            return status()
        try:
            if not data.get('coordinator'):
                # Coordinator beacons repeat every ten seconds. A shorter first
                # scan could choose the first packet while missing another host.
                candidates = discover(max(12.0, float(discovery_timeout)))
                data['candidates'] = candidates
                if len(candidates) != 1:
                    data['state'] = 'selection-required' if candidates else 'discovering'
                    data['updated_at'] = time.time()
                    _write(CLIENT_ROOT/'state.json', data)
                    return status()
                data['coordinator'] = candidates[0]['url']
            url = data['coordinator']
            rid = data['request']['request_id']
            if data.get('state') not in {'pending', 'approved'}:
                _request(url, API+'/requests', data['request'])
                data['state'] = 'pending'
                _write(CLIENT_ROOT/'state.json', data)
            result = _request(url, API+'/requests/'+rid+'/poll', token=data['poll_token'])
            if result.get('request_id') != rid:
                raise ValueError('Enrollment request response identity mismatch')
            if result.get('state') == 'approved':
                bundle = decrypt_bundle(data['pairing_code'], data['request'], result.get('envelope'))
                data.update(state='joining', updated_at=time.time())
                _write(CLIENT_ROOT/'state.json', data)
                # Bundle stays in a root-only temporary file and is deleted on
                # every path. The ordinary join function rechecks the virgin guard.
                with tempfile.TemporaryDirectory(prefix='approved-', dir=CLIENT_ROOT) as root:
                    path = Path(root)/'enrollment.json'
                    _write(path, bundle)
                    joined = enrollment.join(path, automatic=True)
                data.update(state='completed', enrolled_node_id=joined.get('node_id'), updated_at=time.time())
                data.pop('pairing_code', None)
                data.pop('last_error', None)
                _write(CLIENT_ROOT/'state.json', data)
                try:
                    _request(url, API+'/requests/'+rid+'/complete', {}, token=data['poll_token'])
                except (OSError, ValueError, http.client.HTTPException):
                    pass  # Credentials are committed; never retry one-use enrollment.
                # Use the shared bounded activation path directly. Wrapping its
                # two 120-second phases in a shorter helper timeout could kill
                # only the parent while a child still changes service state.
                activation = enrollment.activate(joined)
                if activation.get('activation_required'):
                    data['last_error'] = 'Enrollment committed; service activation requires Resume in the portal'
            elif result.get('state') in {'rejected', 'expired'}:
                data['state'] = 'rejected' if result['state'] == 'rejected' else 'approval-expired'
            elif result.get('state') not in {'pending', 'approving'}:
                raise ValueError('Unexpected enrollment request state; use the local portal')
            data['updated_at'] = time.time()
            _write(CLIENT_ROOT/'state.json', data)
        except (OSError, ValueError, http.client.HTTPException, subprocess.TimeoutExpired) as exc:
            # Do not persist response bodies, bundle contents, pairing codes or
            # underlying enrollment traceback strings in remotely visible status.
            data.update(last_error='Automatic enrollment paused: '+type(exc).__name__+'. Inspect or retry from the local portal.', updated_at=time.time())
            if not enrollment.can_auto_enroll():
                data['state'] = 'blocked' if not enrollment.status().get('enrolled') else 'completed'
            _write(CLIENT_ROOT/'state.json', data)
    return status()


def main(argv=None):
    parser = argparse.ArgumentParser(description='AIM first-enrollment discovery')
    parser.add_argument('action', choices=['worker', 'daemon', 'once', 'status', 'pairing-code'])
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        raise PermissionError('Root administration required')
    if args.action == 'status':
        print(json.dumps(status()))
    elif args.action == 'pairing-code':
        print(pairing_code())
    elif args.action == 'once':
        print(json.dumps(run_once()))
    else:
        with _lock(CLIENT_ROOT, 'worker.lock'):
            while True:
                try:
                    result = run_once()
                    delay = 30 if result.get('last_error') else 5
                    if not result.get('automatic_enrollment_allowed'):
                        delay = 60
                except (OSError, ValueError):
                    delay = 30
                time.sleep(delay)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError) as exc:
        print('Enrollment discovery failed: '+str(exc), file=__import__('sys').stderr)
        raise SystemExit(2)
