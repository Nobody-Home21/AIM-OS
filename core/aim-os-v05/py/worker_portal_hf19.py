"""Small, authenticated HTTPS enrollment portal for a Collaborator.

This service deliberately has no general command, path, shell or application API.
The per-node access key is available only to local root administration. Enrollment
itself remains in the shared enrollment engine, including its durable history and
explicit replacement/backup policy.
"""
from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import ssl
import stat
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    from . import enrollment_v59 as enrollment, role_policy_v59 as policy
    from . import enrollment_discovery_hf19 as discovery
except ImportError:
    import enrollment_v59 as enrollment
    import role_policy_v59 as policy
    import enrollment_discovery_hf19 as discovery

ROOT = Path('/etc/aim-os/worker-enrollment')
HELPER = '/usr/local/sbin/aim-os-node-helper-v05'
PORT = 7846
MAX_BODY = 80 * 1024
HELPER_TIMEOUT = 360
ACTION_LOCK = threading.Lock()


def private_root():
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = ROOT.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0:
        raise ValueError('Portal state must be a root-owned real directory')
    ROOT.chmod(0o700)
    return ROOT


def access_key():
    path = private_root() / 'access.key'
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, 'w') as stream:
            stream.write(secrets.token_urlsafe(32) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise ValueError('Portal access key must be a root-owned private regular file')
    value = path.read_text().strip()
    if not re.fullmatch(r'[A-Za-z0-9_-]{43}', value):
        raise ValueError('Portal access key is invalid; inspect local configuration')
    return value


def certificate():
    root = private_root()
    cert, key = root / 'server.crt', root / 'server.key'
    for path in (cert, key):
        if path.exists() or path.is_symlink():
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0:
                raise ValueError('Portal TLS files must be root-owned regular files')
    if cert.exists() != key.exists():
        raise ValueError('Portal TLS certificate/key pair is incomplete; restore both files')
    if not cert.exists():
        names = ['IP:127.0.0.1', 'IP:::1', 'DNS:localhost']
        for host in (policy.read_env().get('AIM_ADVERTISE_HOST', ''), socket.gethostname()):
            if not host:
                continue
            try:
                names.append('IP:' + str(ipaddress.ip_address(host)))
            except ValueError:
                if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]{0,252}', host):
                    names.append('DNS:' + host)
        # A private staging directory keeps partial generation out of active paths.
        with tempfile.TemporaryDirectory(prefix='.tls-', dir=root) as directory:
            staged = Path(directory)
            subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:3072', '-sha256',
                '-nodes', '-days', '365', '-keyout', str(staged / 'key'), '-out', str(staged / 'cert'),
                '-subj', '/CN=AIM Worker Enrollment', '-addext', 'subjectAltName=' + ','.join(names)],
                check=True, capture_output=True, timeout=45)
            (staged / 'key').chmod(0o600)
            (staged / 'cert').chmod(0o644)
            os.replace(staged / 'key', key)
            os.replace(staged / 'cert', cert)
    key.chmod(0o600)
    return cert, key


def fingerprint():
    cert, _ = certificate()
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()


def helper(*args):
    command = [HELPER, 'enrollment', *args]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, start_new_session=True)
    try:
        stdout, stderr = process.communicate(timeout=HELPER_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        # The helper launches the shared enrollment CLI as a child. Stop the
        # complete owned process group so an abandoned HTTP action cannot leave
        # an untracked enrollment process running in the background.
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.communicate(timeout=5)
        raise ValueError('Enrollment action timed out. Refresh status before retrying; existing credentials are retained.') from exc
    result = subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
    response = None
    for line in reversed(result.stdout.splitlines()):
        try:
            candidate = json.loads(line)
            if isinstance(candidate, dict):
                response = candidate
                break
        except ValueError:
            continue
    if result.returncode:
        # Never echo subprocess output, uploaded tokens or PEM into the browser.
        detail = (response or {}).get('error')
        if not isinstance(detail, str) or len(detail) > 600:
            detail = 'Enrollment could not complete. Refresh status; use aim-os-enroll status or the local journal for diagnostics.'
        raise ValueError(detail)
    if response is None:
        raise ValueError('Enrollment returned no status. Refresh before retrying.')
    return response


def portal_status():
    data = enrollment.status()
    data['hostname'] = socket.gethostname()
    try:
        data['agent_running'] = subprocess.run(['systemctl', 'is-active', '--quiet',
            'aim-mesh-agent.service'], capture_output=True, timeout=3).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        data['agent_running'] = None
        data['service_status_error'] = 'Worker service status is temporarily unavailable'
    data['pairing_code'] = ''
    try:
        data['discovery'] = discovery.status()
        if data.get('automatic_enrollment_allowed'):
            data['pairing_code'] = discovery.pairing_code()
    except (OSError, ValueError):
        data['discovery'] = {'state': 'blocked', 'error': 'Discovery needs local administrator attention. Enrollment upload and recovery remain available.'}
    return data


def upload(body):
    if not isinstance(body, dict) or not isinstance(body.get('bundle'), dict):
        raise ValueError('Choose a valid enrollment JSON file')
    raw = json.dumps(body['bundle'], allow_nan=False).encode()
    if len(raw) > 65536:
        raise ValueError('Enrollment file exceeds 64 KiB')
    root = private_root()
    fd, filename = tempfile.mkstemp(prefix='.upload-', suffix='.json', dir=root)
    path = Path(filename)
    try:
        with os.fdopen(fd, 'wb') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        enrollment.read_bundle(path)  # Validate before any explicit detach.
        current = enrollment.status()
        args = ['join', str(path)]
        replacing = not current.get('automatic_enrollment_allowed', False)
        if replacing:
            expected = 'REPLACE ' + str(current.get('node_id') or socket.gethostname())
            if body.get('confirmation') != expected:
                raise ValueError('Existing enrollment is protected. Type ' + expected + ' to replace it deliberately.')
            reason = body.get('previous_membership')
            if reason not in {'revoked', 'unreachable'}:
                raise ValueError('Confirm the previous membership was revoked or its coordinator is unreachable')
            args.extend(['--replace-existing', '--membership-revoked' if reason == 'revoked'
                         else '--previous-coordinator-unreachable'])
        return helper(*args)
    finally:
        path.unlink(missing_ok=True)


PAGE = r'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>AIM OS · Worker enrollment</title><link rel="stylesheet" href="/portal.css"></head>
<body><main><header><span class="mark">AIM</span><div><p class="eyebrow">AIM OS · COLLABORATOR</p><h1>Worker enrollment</h1><p class="sub">Connect this worker to its Orchestrator.</p></div></header>
<section id="login"><h2>Open this worker's portal</h2><p>Get the access key from this worker's root console: <code>aim-os-enroll portal-key</code></p><form id="loginForm"><label for="key">Portal access key</label><div class="line"><input id="key" type="password" autocomplete="off" required><button>Unlock portal</button></div></form></section>
<div id="workspace" hidden><section><div class="heading"><h2 id="nodeTitle">This worker</h2><div><button id="refresh" class="secondary">Refresh</button> <button id="logout" class="secondary">Lock portal</button></div></div><p id="state" class="badge">Checking enrollment…</p><dl><dt>Node ID</dt><dd id="nodeId">—</dd><dt>Coordinator</dt><dd id="coordinator">—</dd><dt>Worker service</dt><dd id="service">—</dd><dt>Automatic enrollment</dt><dd id="automatic">—</dd></dl><p id="stateHint"></p><button id="resume" class="secondary">Recover / start existing enrollment</button></section>
<section id="autoSection"><h2>Automatic discovery</h2><p>A fresh worker requests enrollment from a compatible coordinator on the same network. In that coordinator's Control Center, approve this request using the pairing code below. Enrollment then completes automatically.</p><p class="sub">The coordinator's existing worker approval step still controls permission to run workloads.</p><p id="discoveryState"></p><label for="pairing">Pairing code for coordinator approval</label><div class="line"><input id="pairing" readonly autocomplete="off"><button id="copy" class="secondary">Copy</button></div><p class="sub">Enter this code only in the intended coordinator's Control Center.</p><div id="candidates"></div><div class="actions"><button id="scan" class="secondary">Check discovery now</button><button id="reset" class="secondary">Create new request</button></div></section>
<section><h2>Upload enrollment file</h2><p>Export a fresh <code>aim-enrollment.json</code> from the intended coordinator. Uploading validates the package and completes enrollment using its pinned HTTPS certificate.</p><form id="uploadForm"><label for="file">Enrollment JSON · up to 64 KiB</label><input id="file" type="file" accept=".json,application/json" required><div id="replacement" hidden><p class="notice">This worker has enrollment history. Its current identity will be backed up before deliberate replacement. If the old coordinator is unreachable, revoke its old membership when access returns.</p><label for="previousMembership">Previous membership</label><select id="previousMembership"><option value="">Choose an acknowledgment</option><option value="revoked">I revoked the old membership</option><option value="unreachable">The previous coordinator is unreachable</option></select><label id="confirmationLabel" for="confirmation"></label><input id="confirmation" autocomplete="off"></div><button id="upload" type="submit">Upload and enroll</button></form></section></div>
<p id="message" role="status" aria-live="polite"></p><footer>Enrollment administration only · existing identities remain protected when a coordinator is offline.</footer></main><script src="/portal.js" defer></script></body></html>'''

CSS = '''*{box-sizing:border-box}body{margin:0;background:#101722;color:#e6edf5;font:15px/1.55 system-ui,sans-serif}main{max-width:960px;margin:auto;padding:36px 24px 28px}header{display:flex;gap:20px;align-items:center;margin-bottom:28px}.mark{display:grid;place-items:center;width:70px;height:70px;background:#71e2cd;color:#10251f;font-size:22px;font-weight:800;border-radius:18px;flex-shrink:0}h1{font-size:32px;letter-spacing:-.8px;margin:2px 0}h2{font-size:20px;margin:0 0 14px}.eyebrow{font-size:12px;letter-spacing:1.8px;color:#84cfc4;margin:0}.sub,footer{color:#a5b5c8}.sub{margin:4px 0}section{padding:26px;background:#192331;border:1px solid #304155;border-radius:16px;margin-bottom:20px}p{margin:10px 0 18px}label{display:block;font-weight:600;margin:18px 0 7px}input,select,button{font:inherit;border-radius:8px;border:1px solid #486078;min-height:44px}input,select{background:#101a27;color:#e6edf5;width:100%;padding:10px 12px}input[type=file]{margin-bottom:18px}button{background:#80dfce;color:#10251f;font-weight:650;padding:9px 16px;cursor:pointer;white-space:normal}.secondary{background:#25374b;color:#e6edf5}button:disabled{opacity:.5;cursor:wait}.line,.heading,.actions{display:flex;align-items:center;gap:12px}.line input{min-width:0;flex:1}.heading{justify-content:space-between;flex-wrap:wrap}.actions{flex-wrap:wrap;margin-top:20px}.heading h2{margin:0;min-width:0;max-width:100%;overflow-wrap:anywhere}.badge{display:inline-block;background:#294353;color:#b9eced;border-radius:20px;padding:5px 12px}dl{display:grid;grid-template-columns:160px minmax(0,1fr);gap:9px 16px}dt{color:#a5b5c8}dd{margin:0;overflow-wrap:anywhere}code{color:#bfe7e6;overflow-wrap:anywhere}.notice{background:#483b23;border-left:3px solid #edc578;padding:14px;border-radius:6px}#message{white-space:pre-wrap;overflow-wrap:anywhere;padding:10px 0}#pairing{letter-spacing:1px;font-family:ui-monospace,monospace}#candidates button{display:block;width:100%;text-align:left;margin:10px 0;overflow-wrap:anywhere}footer{font-size:13px;margin-top:28px}[hidden]{display:none!important}:focus-visible{outline:3px solid #a8f4e7;outline-offset:3px}@media(max-width:600px){main{padding:22px 14px}header{gap:12px}.mark{width:54px;height:54px}h1{font-size:26px}section{padding:20px 16px}.line{align-items:stretch;flex-direction:column}dl{grid-template-columns:1fr;gap:3px}dd{margin-bottom:10px}}'''

JS = r'''"use strict";
let token='', snapshot=null, busy=false, session=0, statusVersion=0, refreshSerial=0, refreshing=0;
const requests=new Set();
const $=id=>document.getElementById(id);
const message=value=>{$('message').textContent=value;};
class StaleSession extends Error {}
function enableButtons(){document.querySelectorAll('button').forEach(b=>b.disabled=false);if(snapshot)$('resume').disabled=!snapshot.enrolled&&!snapshot.activation_required&&!snapshot.ever_enrolled;}
function lock(reason='Portal locked.'){
  session++;statusVersion++;token='';snapshot=null;busy=false;
  requests.forEach(controller=>controller.abort());requests.clear();
  $('workspace').hidden=true;$('login').hidden=false;$('key').value='';$('pairing').value='';
  $('file').value='';$('confirmation').value='';$('previousMembership').value='';$('candidates').replaceChildren();enableButtons();message(reason);
}
async function api(path,body){
  const epoch=session, key=token, controller=new AbortController();requests.add(controller);
  const options={headers:{Authorization:'Bearer '+key},cache:'no-store',signal:controller.signal};
  if(body!==undefined){options.method='POST';options.headers['Content-Type']='application/json';options.body=JSON.stringify(body);}
  try{
    const response=await fetch(path,options), data=await response.json();
    if(epoch!==session||key!==token)throw new StaleSession();
    if(response.status===401){lock('Portal locked. Enter the access key from this worker.');throw new StaleSession();}
    if(!response.ok)throw Error(data.error||'Request failed');
    return data;
  }finally{requests.delete(controller);}
}
function text(id,value){$(id).textContent=value===undefined||value===null||value===''?'—':String(value);}
function render(data){
  snapshot=data;$('login').hidden=true;$('workspace').hidden=false;
  text('nodeTitle',data.hostname||'This worker');text('state',String(data.state||'Unknown').replaceAll('_',' '));
  text('nodeId',data.node_id);text('coordinator',data.coordinator||'No coordinator configured');
  text('service',data.agent_running===null?'Status unavailable':data.agent_running?'Running':'Stopped');
  text('automatic',data.automatic_enrollment_allowed?'Allowed for this fresh worker':'Locked by existing enrollment/history');
  text('stateHint',data.activation_required?'Credentials are present. Recover/start can finish activation without joining again.':data.enrolled?'Existing enrollment is retained even if the coordinator is offline.':'Use automatic discovery or an enrollment file.');
  $('resume').disabled=!data.enrolled&&!data.activation_required&&!data.ever_enrolled;
  $('autoSection').hidden=!data.automatic_enrollment_allowed;
  $('pairing').value=data.pairing_code||'Preparing pairing request…';
  const d=data.discovery||{};text('discoveryState',d.message||d.last_error||d.error||d.state||d.status||'Waiting for a compatible coordinator broadcast.');
  const list=$('candidates');list.replaceChildren();
  for(const item of d.candidates||[]){
    const url=typeof item==='string'?item:item.control_url||item.url||item.coordinator||'';
    if(!url)continue;
    const button=document.createElement('button');button.className='secondary';button.type='button';
    button.textContent='Select '+(item.name||item.node_name||url)+' · '+url;
    button.addEventListener('click',()=>action(()=>api('/api/discovery/select',{url})));list.append(button);
  }
  const replacing=!data.automatic_enrollment_allowed;$('replacement').hidden=!replacing;
  text('confirmationLabel','Type REPLACE '+(data.node_id||data.hostname)+' to confirm replacement');
  $('upload').textContent=replacing?'Back up identity and re-enroll':'Upload and enroll';
}
async function refresh(){
  const epoch=session,version=statusVersion,serial=++refreshSerial;refreshing++;
  try{
    const data=await api('/api/status');
    if(epoch===session&&version===statusVersion&&serial===refreshSerial&&token)render(data);
  }finally{refreshing--;}
}
async function action(fn){
  if(busy)return;
  const epoch=session;statusVersion++;busy=true;
  document.querySelectorAll('button').forEach(b=>{if(b.id!=='logout')b.disabled=true;});message('Working…');
  try{
    const result=await fn();if(epoch!==session)return;
    message(result.message||(result.enrolled?'Enrollment credentials saved. Check the coordinator for worker approval.':'Action completed.'));
    await refresh();
  }catch(error){
    if(epoch!==session||error instanceof StaleSession||error.name==='AbortError')return;
    const detail=error.message;
    if(token){try{await refresh();}catch(ignore){}}
    if(epoch===session)message(detail);
  }finally{if(epoch===session){busy=false;enableButtons();}}
}
$('loginForm').addEventListener('submit',event=>{
  event.preventDefault();session++;token=$('key').value.trim();
  action(async()=>{await refresh();$('key').value='';return {message:'Portal unlocked.'};});
});
$('logout').addEventListener('click',()=>lock());
$('refresh').addEventListener('click',()=>action(()=>api('/api/status')));
$('resume').addEventListener('click',()=>action(()=>api('/api/resume',{})));
$('scan').addEventListener('click',()=>action(()=>api('/api/discovery/check',{})));
$('reset').addEventListener('click',()=>{
  if(confirm('Replace this pending request and pairing code? Its previous approval will no longer be used.'))
    action(()=>api('/api/discovery/reset',{}));
});
$('copy').addEventListener('click',async()=>{
  try{await navigator.clipboard.writeText($('pairing').value);message('Pairing code copied.');}
  catch(error){$('pairing').select();message('Select and copy the pairing code.');}
});
$('uploadForm').addEventListener('submit',event=>{
  event.preventDefault();action(async()=>{
    const file=$('file').files[0];if(!file||file.size>65536)throw Error('Choose an enrollment JSON file no larger than 64 KiB.');
    let bundle;try{bundle=JSON.parse(await file.text());}catch(error){throw Error('The selected file is not valid JSON.');}
    const result=await api('/api/enroll',{bundle,confirmation:$('confirmation').value,previous_membership:$('previousMembership').value});
    $('file').value='';$('confirmation').value='';return result;
  });
});
setInterval(()=>{if(token&&!busy&&!refreshing)refresh().catch(error=>{if(!(error instanceof StaleSession)&&error.name!=='AbortError')message(error.message);});},10000);
'''


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 16

    def __init__(self, address, handler, key, tls=None):
        self.key = key
        self.tls = tls
        self.slots = threading.BoundedSemaphore(16)
        self.failures = {}
        self.failure_lock = threading.Lock()
        super().__init__(address, handler)

    def get_request(self):
        conn, address = super().get_request()
        conn.settimeout(15)
        if self.tls:
            conn = self.tls.wrap_socket(conn, server_side=True, do_handshake_on_connect=False)
        return conn, address

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def handle_error(self, request, address):
        pass  # No request bodies, authorization headers or pairing codes in logs.


class Handler(BaseHTTPRequestHandler):
    server_version = 'AIM-Enrollment'
    sys_version = ''
    protocol_version = 'HTTP/1.0'

    def setup(self):
        if isinstance(self.request, ssl.SSLSocket):
            self.request.do_handshake()
        super().setup()

    def log_message(self, *args):
        pass

    def send(self, status, value, content_type='application/json'):
        raw = json.dumps(value, allow_nan=False).encode() if content_type == 'application/json' else value.encode()
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(raw)

    def authenticated(self):
        source = self.client_address[0]
        now = time.monotonic()
        with self.server.failure_lock:
            self.server.failures = {k: v for k, v in self.server.failures.items() if now - v[0] < 60}
            row = self.server.failures.get(source, (now, 0))
            if row[1] >= 10:
                self.send(429, {'error': 'Too many invalid access keys. Wait one minute.'})
                return False
        supplied = self.headers.get('Authorization', '')
        if not secrets.compare_digest(supplied, 'Bearer ' + self.server.key):
            with self.server.failure_lock:
                if len(self.server.failures) >= 1024:
                    self.server.failures.pop(next(iter(self.server.failures)))
                self.server.failures[source] = (row[0], row[1] + 1)
            self.send(401, {'error': 'Portal access key required'})
            return False
        # Browser calls must remain same-origin; no cookies, URL keys or CORS.
        origin = self.headers.get('Origin')
        if origin:
            expected_scheme = 'https' if self.server.tls else 'http'
            if origin != expected_scheme + '://' + self.headers.get('Host', ''):
                self.send(403, {'error': 'Cross-origin enrollment request rejected'})
                return False
        return True

    def do_GET(self):
        if self.path in {'/', '/enroll'}:
            self.send(200, PAGE, 'text/html; charset=utf-8')
        elif self.path == '/portal.css':
            self.send(200, CSS, 'text/css; charset=utf-8')
        elif self.path == '/portal.js':
            self.send(200, JS, 'text/javascript; charset=utf-8')
        elif self.path == '/api/status':
            if not self.authenticated():
                return
            try:
                self.send(200, portal_status())
            except Exception:
                self.send(503, {'error': 'Cannot read worker state. Inspect aim-os-enroll status on the local console.'})
        else:
            self.send(404, {'error': 'Not found'})

    def do_POST(self):
        if not self.authenticated():
            return
        if self.path not in {'/api/enroll', '/api/resume', '/api/discovery/check', '/api/discovery/select', '/api/discovery/reset'}:
            self.send(404, {'error': 'Not found'})
            return
        if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) != 1:
            self.send(400, {'error': 'A single Content-Length is required'})
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self.send(413, {'error': 'Upload exceeds the request limit'})
            return
        if self.headers.get_content_type() != 'application/json':
            self.send(415, {'error': 'JSON content type required'})
            return
        if not ACTION_LOCK.acquire(blocking=False):
            self.send(409, {'error': 'An enrollment action is already running. Refresh status.'})
            return
        try:
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ValueError('Incomplete request body')
            body = json.loads(raw, parse_constant=lambda x: (_ for _ in ()).throw(ValueError('Invalid JSON number')))
            if not isinstance(body, dict):
                raise ValueError('Request must be a JSON object')
            if self.path == '/api/enroll':
                result = upload(body)
            elif self.path == '/api/resume':
                result = helper('resume')
            else:
                if not enrollment.status().get('automatic_enrollment_allowed'):
                    raise ValueError('Automatic enrollment is locked by existing enrollment history. Use explicit upload/recovery.')
                if self.path == '/api/discovery/select':
                    url = body.get('url')
                    if not isinstance(url, str) or len(url) > 2048:
                        raise ValueError('Choose a discovered coordinator')
                    result = discovery.select_candidate(url)
                elif self.path == '/api/discovery/reset':
                    result = discovery.reset_request()
                else:
                    result = discovery.run_once(discovery_timeout=2.0)
                result = result if isinstance(result, dict) else {'message': 'Discovery updated.'}
            self.send(200, result)
        except (ValueError, OSError) as exc:
            self.send(409, {'error': str(exc)[:600]})
        except Exception:
            self.send(500, {'error': 'Action could not complete. Refresh status and inspect the local enrollment journal.'})
        finally:
            ACTION_LOCK.release()


def serve(host='0.0.0.0', port=PORT):
    data = policy.load()
    if not data or data.get('role') != 'collaborator':
        raise ValueError('The worker enrollment portal requires the Collaborator role')
    cert, key = certificate()
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(cert, key)
    server = Server((host, port), Handler, access_key(), tls)
    server.serve_forever(poll_interval=0.5)


def main(argv=None):
    parser = argparse.ArgumentParser(description='AIM worker enrollment portal')
    parser.add_argument('action', choices=['serve', 'key', 'fingerprint', 'setup'])
    parser.add_argument('--port', type=int, default=PORT)
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        raise ValueError('Root administration required')
    if args.action == 'key':
        print(access_key())
    elif args.action == 'fingerprint':
        print(fingerprint())
    elif args.action == 'setup':
        access_key()
        certificate()
    else:
        serve(port=args.port)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print('Worker enrollment portal: ' + str(exc), file=__import__('sys').stderr)
        raise SystemExit(2)
