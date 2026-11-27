"""File-based enrollment with a pinned TLS entry point; workers never need admin keys."""
from __future__ import annotations
import argparse, contextlib, fcntl, hashlib, http.client, ipaddress, json, os, re, ssl, stat
import subprocess, sys, time, urllib.parse, urllib.request
from pathlib import Path
try:from . import role_policy_v59 as policy
except ImportError:import role_policy_v59 as policy
TLS=Path('/etc/aim-os/tls');CA=Path('/etc/aim-os/coordinator-ca.crt')
LEGACY_STATE=Path('/root/.aim-mesh')
HELPER='/usr/local/sbin/aim-os-node-helper-v05'
IDENTITY_FILES=('device.crt','device-ed25519.pem','cluster-ca.crt','lease-signing-public.pem')


def _history_path():return policy.STATE/'enrollment-history.json'
def _response_path():return policy.STATE/'enrollment-response.json'


@contextlib.contextmanager
def operation_lock():
    """Serialize enrollment, recovery and explicit replacement independently of role changes."""
    policy.STATE.mkdir(parents=True,exist_ok=True);policy.STATE.chmod(0o700)
    with (policy.STATE/'enrollment.lock').open('a') as stream:
        os.fchmod(stream.fileno(),0o600);fcntl.flock(stream,fcntl.LOCK_EX)
        yield


def _private_json(path, *, required=False):
    try:
        st=path.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_size>1024*1024:
            raise ValueError('Invalid enrollment state file; manual recovery is required')
        value=json.loads(path.read_text())
        if not isinstance(value,dict):raise ValueError('Invalid enrollment state object')
        return value
    except FileNotFoundError:
        if required:raise ValueError('Enrollment identity is incomplete; use the enrollment portal')
        return {}


def _history(**updates):
    value=_private_json(_history_path())
    value.update(schema='aim.enrollment.history.v66',updated_at=time.time(),**updates)
    policy.atomic(_history_path(),value,0o600)
    return value


def _evidence(root):
    paths=[root/'fabric'/n for n in IDENTITY_FILES]+[root/'credentials.json']
    return [p for p in paths if p.exists() or p.is_symlink()]


def status():
    """Read-only, secret-free admission state; coordinator reachability never resets it."""
    root=policy.mesh_state_dir();env=policy.read_env();error=''
    recovery_history=any(policy.STATE.glob('detached-*')) or any(policy.STATE.glob('legacy-recovery-*'))
    history_present=_history_path().exists() or _history_path().is_symlink() or recovery_history
    try:history=_private_json(_history_path())
    except (ValueError,OSError):history={'state':'invalid'};error='Enrollment history requires manual recovery'
    current=_evidence(root)
    legacy=_evidence(LEGACY_STATE) if LEGACY_STATE!=root else []
    try:credentials=_private_json(root/'credentials.json')
    except (ValueError,OSError):credentials={};error='Enrollment credentials require manual recovery'
    enrolled=policy.enrolled()
    coordinator=str(credentials.get('coordinator') or env.get('AIM_COORDINATOR_URL') or history.get('coordinator') or '')
    # A pre-HF19 installation has no history marker. Any credential artifact,
    # partial identity, retained HTTPS trust or coordinator binding blocks discovery.
    evidence=bool(current or legacy or CA.exists() or CA.is_symlink() or coordinator)
    ever=bool(history.get('ever_enrolled') or evidence or history_present)
    if enrolled:state='enrolled'
    elif current:state='enrollment_incomplete'
    elif legacy:state='legacy_recovery_required'
    elif history.get('state')=='detached' or recovery_history:state='detached'
    elif evidence or history_present:state='enrollment_incomplete'
    else:state='new'
    node={}
    try:node=_private_json(root/'node.json')
    except (ValueError,OSError):pass
    profile=policy.load() or {}
    service_active=False
    if enrolled:
        try:
            probe=policy.ctl('is-active','--quiet','aim-mesh-agent.service',check=False)
            service_active=(probe.returncode==0) if probe.returncode in {0,3,4} else None
        except (OSError,subprocess.SubprocessError):service_active=None
    return {'schema':'aim.enrollment.status.v66','state':state,'enrolled':enrolled,
            'ever_enrolled':ever,'automatic_enrollment_allowed':state=='new' and not error and profile.get('role')=='collaborator',
            'role':profile.get('role','unconfigured'),
            'coordinator':coordinator,'node_id':str(node.get('node_id') or history.get('node_id') or profile.get('node_id') or ''),
            'activation_required':enrolled and service_active is not True,'service_active':service_active,
            'service_status':'unknown' if service_active is None else 'running' if service_active else 'stopped',
            'legacy_recovery_available':bool(legacy),'state_directory':str(root),
            'approval_required':bool(history.get('approval_required',True)),'error':error}


def can_auto_enroll():return status()['automatic_enrollment_allowed']


def _runtime_permissions(root):
    """The worker service runs as aimmesh and must be able to read its own identity."""
    import grp,pwd
    try:uid=pwd.getpwnam('aimmesh').pw_uid;gid=grp.getgrnam('aimmesh').gr_gid
    except KeyError:raise ValueError('The aimmesh service account is missing; repair the AIM OS installation')
    for directory in (root,root/'fabric'):
        if directory.is_symlink():raise ValueError('Enrollment identity directory must not be a symlink')
        directory.mkdir(parents=True,exist_ok=True);directory.chmod(0o750);os.chown(directory,uid,gid)
    for path in [root/'fabric'/n for n in IDENTITY_FILES]+[root/'credentials.json',root/'node.json']:
        if path.exists():
            if not stat.S_ISREG(path.lstat().st_mode):raise ValueError('Enrollment identity must be a regular file')
            path.chmod(0o600 if path.name in {'device-ed25519.pem','credentials.json'} else 0o644)
            os.chown(path,uid,gid)
    if policy.ENV.exists():policy.ENV.chmod(0o640);os.chown(policy.ENV,0,gid)


def _device_identity(root, *, create=False):
    from aim_mesh.fabric_identity import DeviceIdentity
    key=root/'fabric/device-ed25519.pem'
    if not key.exists():
        if not create:raise ValueError('Saved private identity key is missing; it will not be regenerated')
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        material=Ed25519PrivateKey.generate().private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,serialization.NoEncryption()).decode('ascii')
        # Upstream's generic writer chmods after writing. The appliance must keep
        # private key bytes at 0600 from the moment the temporary file is created.
        policy.atomic(key,material,0o600)
    if not stat.S_ISREG(key.lstat().st_mode):raise ValueError('Private identity key must be a regular file')
    return DeviceIdentity(root/'fabric')


def _validate_result(identity,node_id,result):
    """Verify all credentials before committing any remote enrollment response."""
    from datetime import datetime,timezone
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.x509.oid import ExtendedKeyUsageOID
    from aim_mesh.fabric_identity import public_fingerprint
    if not isinstance(result,dict) or str(result.get('node_id',node_id))!=node_id:
        raise ValueError('Enrollment response does not match this node')
    key=result.get('node_key')
    if not isinstance(key,str) or not 16<=len(key)<=4096 or any(c.isspace() for c in key):
        raise ValueError('Invalid worker credential in enrollment response')
    try:
        cert=x509.load_pem_x509_certificate(result['fabric_certificate_pem'].encode('ascii'))
        ca=x509.load_pem_x509_certificate(result['fabric_ca_pem'].encode('ascii'))
        lease=serialization.load_pem_public_key(result['fabric_lease_public_key_pem'].encode('ascii'))
        if not all(isinstance(k,Ed25519PublicKey) for k in (cert.public_key(),ca.public_key(),lease)):
            raise ValueError('Unsupported fabric identity key type')
        if public_fingerprint(cert.public_key())!=identity.fingerprint:raise ValueError('Certificate does not match this worker')
        if cert.issuer!=ca.subject or not ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca:
            raise ValueError('Invalid fabric certificate authority')
        ca.public_key().verify(cert.signature,cert.tbs_certificate_bytes)
        now=datetime.now(timezone.utc)
        for item in (cert,ca):
            if not item.not_valid_before_utc<=now<item.not_valid_after_utc:raise ValueError('Fabric certificate is outside its validity period')
        names=cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        if 'urn:aimmesh:node:'+node_id not in names.get_values_for_type(x509.UniformResourceIdentifier):
            raise ValueError('Fabric certificate is bound to a different node')
        usage=cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        if ExtendedKeyUsageOID.CLIENT_AUTH not in usage or ExtendedKeyUsageOID.SERVER_AUTH not in usage:
            raise ValueError('Fabric certificate lacks mutual TLS usages')
    except (KeyError,TypeError,AttributeError,UnicodeError) as exc:
        raise ValueError('Incomplete enrollment credential response') from exc


def _commit_response(record):
    root=policy.mesh_state_dir()
    if record.get('state_directory')!=str(root):raise ValueError('Enrollment state directory changed; inspect the saved transaction')
    identity=_device_identity(root);node_id=str(record['node_id']);body=record['bundle'];result=record['response']
    if _private_json(root/'node.json',required=True).get('node_id')!=node_id:
        raise ValueError('Saved enrollment transaction does not match the local node identity')
    _validate_result(identity,node_id,result)
    identity.install_credentials(certificate_pem=result['fabric_certificate_pem'],ca_pem=result['fabric_ca_pem'],
                                 lease_public_key_pem=result['fabric_lease_public_key_pem'])
    credentials={'coordinator':body['coordinator'],'node_key':result['node_key'],'fabric':{
        'certfile':str(identity.cert_path),'keyfile':str(identity.key_path),'cafile':str(identity.ca_path),
        'lease_public_key':str(identity.lease_public_key_path),'fingerprint':identity.fingerprint}}
    policy.atomic(root/'credentials.json',credentials,0o600)
    policy.atomic(CA,body['tls_ca_pem'])
    env=policy.read_env();env.update(AIM_MESH_STATE_DIR=str(root),AIM_COORDINATOR_URL=body['coordinator'],
        AIM_CLUSTER_KEY=body['cluster_key'],AIM_SSL_CERTFILE=str(identity.cert_path),
        AIM_SSL_KEYFILE=str(identity.key_path),AIM_SSL_CA_CERTS=str(identity.ca_path),AIM_SSL_CERT_REQS='2',
        AIM_FABRIC_MTLS='1',AIM_FABRIC_LEASE_REQUIRED='1',AIM_SECURE_FABRIC='1')
    policy.atomic(policy.ENV,''.join(f'{k}={v}\n' for k,v in env.items()),0o640)
    _runtime_permissions(root)
    if record.get('new_enrollment'):
        # Explicit replacement drains the old worker before detaching. Once a new
        # enrollment has committed, remove that temporary drain; remote scheduling
        # still requires the coordinator's ordinary membership approval.
        with policy.lock():
            data=policy.load()
            if data and data.get('draining'):policy.atomic(policy.CONFIG,policy.profile('collaborator',data,draining=False))
    _history(state='enrolled',ever_enrolled=True,coordinator=body['coordinator'],node_id=node_id,
             approval_required=not bool(record.get('approved',False)),activation='pending')
    _response_path().unlink(missing_ok=True)
    return {'enrolled':True,'node_id':node_id,'approval_required':not bool(record.get('approved',False)),
            'activation_required':True,'coordinator':body['coordinator']}

def request(url, body=None, token='', context=None):
    headers={'Content-Type':'application/json'}
    if token:headers['Authorization']='Bearer '+token
    req=urllib.request.Request(url,data=json.dumps(body).encode() if body is not None else None,headers=headers)
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,*args,**kwargs):raise ValueError('Enrollment endpoint redirects are not permitted')
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect(),urllib.request.HTTPSHandler(context=context))
    with opener.open(req,timeout=30) as response:
        raw=response.read(1024*1024+1)
        if len(raw)>1024*1024:raise ValueError('Enrollment response exceeds the size limit')
        result=json.loads(raw)
        if not isinstance(result,dict):raise ValueError('Enrollment endpoint returned an invalid response')
        return result

def configure_tls(host):
    # A dedicated TLS entry point preserves existing loopback application URLs.
    try:ipaddress.ip_address(host);san='IP:'+host
    except ValueError:
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]{0,252}',host):raise ValueError('Invalid Orchestrator hostname')
        san='DNS:'+host
    TLS.mkdir(parents=True,exist_ok=True);TLS.chmod(0o750)
    cert=TLS/'server.crt';key=TLS/'server.key'
    if not cert.exists() or not key.exists():
        subprocess.run(['openssl','req','-x509','-newkey','rsa:3072','-sha256','-nodes','-days','825',
                        '-keyout',str(key),'-out',str(cert),'-subj','/CN=AIM Orchestrator',
                        '-addext','subjectAltName='+san+',IP:127.0.0.1,DNS:localhost'],check=True,capture_output=True)
        key.chmod(0o600);cert.chmod(0o644)
    # Verify hostname before exporting trust; address changes require deliberate
    # certificate replacement and re-pairing, never silently weaken verification.
    try:ipaddress.ip_address(host);check='-checkip'
    except ValueError:check='-checkhost'
    subprocess.run(['openssl','x509','-in',str(cert),'-noout',check,host],check=True,capture_output=True)
    env=policy.read_env();backend=int(env.get('AIM_COORDINATOR_PORT','7800'))
    unit=('[Unit]\nDescription=AIM authenticated fabric TLS entry point\nAfter=aim-mesh-coordinator.service\n'
          'Requires=aim-mesh-coordinator.service\n[Service]\nUser=root\nGroup=root\n'
          'ExecStart=/usr/bin/python3 /usr/local/lib/aim-os/enrollment_v59.py serve --backend-port '+str(backend)+'\n'
          'Restart=on-failure\nRestartSec=3\nNoNewPrivileges=yes\nPrivateTmp=yes\n'
          '[Install]\nWantedBy=multi-user.target\n')
    policy.atomic(policy.SYSTEMD/'aim-os-fabric-https.service',unit)
    data=policy.load()
    if data:policy.write_guards(data)
    policy.ctl('daemon-reload');policy.ctl('enable','--now','aim-os-fabric-https.service')
    return cert

def export_bundle(destination,ttl=900):
    data=policy.load()
    if not data or data['role']!='orchestrator':raise ValueError('Enrollment packages require an Orchestrator')
    if not 60<=ttl<=3600:raise ValueError('Enrollment lifetime must be 60–3600 seconds')
    env=policy.read_env();host=env.get('AIM_ADVERTISE_HOST','')
    if not host:raise ValueError('Set the Orchestrator advertise address before enrollment')
    cert=configure_tls(host)
    token=request('http://127.0.0.1:'+env.get('AIM_COORDINATOR_PORT','7800')+'/aim/v1/enrollment-tokens',
                  {'ttl_seconds':ttl},env.get('AIM_ADMIN_KEY',''))
    pem=cert.read_text();host='['+host+']' if ':' in host else host
    body={'schema':'aim.enrollment.v59','coordinator':'https://'+host+':7845',
          'tls_ca_pem':pem,'tls_ca_sha256':hashlib.sha256(pem.encode()).hexdigest(),
          'token':token['token'],'cluster_key':env.get('AIM_CLUSTER_KEY',''),'expires_at':time.time()+ttl}
    dest=Path(destination)
    # Never replace an existing package, symlink or unrelated file.
    fd=os.open(dest,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as stream:json.dump(body,stream);stream.write('\n')
    return {'file':str(dest),'expires_at':body['expires_at'],'approval_required':True,'single_use':True}

def read_bundle(path):
    import math
    path=Path(path)
    fd=os.open(path,os.O_RDONLY|getattr(os,'O_NOFOLLOW',0))
    with os.fdopen(fd,'rb') as stream:
        st=os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_mode&0o077 or st.st_uid!=0 or st.st_size>65536:
            raise ValueError('Enrollment file must be a root-owned regular file with mode 0600 and at most 64 KiB')
        raw=stream.read(65537)
    if len(raw)>65536:raise ValueError('Enrollment file exceeds 64 KiB')
    body=json.loads(raw)
    if not isinstance(body,dict):raise ValueError('Enrollment file must contain a JSON object')
    expires=body.get('expires_at')
    if (body.get('schema')!='aim.enrollment.v59' or type(expires) not in (int,float)
            or not math.isfinite(expires) or expires<=time.time()):raise ValueError('Enrollment file expired or invalid')
    u=urllib.parse.urlsplit(body.get('coordinator',''))
    if (u.scheme!='https' or not u.hostname or u.username or u.password or u.path not in {'','/'}
            or u.query or u.fragment or u.port==0):raise ValueError('Enrollment requires a clean HTTPS endpoint')
    pem=body.get('tls_ca_pem','')
    if not isinstance(pem,str) or hashlib.sha256(pem.encode()).hexdigest()!=body.get('tls_ca_sha256'):
        raise ValueError('Enrollment trust checksum mismatch')
    ssl.create_default_context(cadata=pem)
    for name in ('token','cluster_key'):
        value=body.get(name)
        if not isinstance(value,str) or not 16<=len(value)<=4096 or any(c.isspace() for c in value):raise ValueError('Invalid enrollment credential')
    body['coordinator']=body['coordinator'].rstrip('/')
    return body


def join(path, *, automatic=False, replace_existing=False, membership_revoked=False,
         previous_coordinator_unreachable=False):
    from aim_mesh.identity import load_or_create_node_id
    # Validate replacement input before stopping any service or moving old state.
    body=read_bundle(path)
    with operation_lock():
        data=policy.load()
        if not data or data['role']!='collaborator':raise ValueError('Select Collaborator before joining')
        prior=status()
        if automatic and (replace_existing or not prior['automatic_enrollment_allowed']):
            raise ValueError('Automatic enrollment is only permitted for a never-enrolled worker; use the enrollment portal')
        env=policy.read_env();advertise=env.get('AIM_ADVERTISE_HOST','')
        if not advertise:raise ValueError('Worker advertise address is not configured')
        # Validate local installation prerequisites before detaching an old cluster.
        try:ipaddress.ip_address(advertise)
        except ValueError:raise ValueError('Worker advertise address must be an IP address')
        root=policy.mesh_state_dir();_runtime_permissions(root)
        if replace_existing:
            if not (membership_revoked or previous_coordinator_unreachable):
                raise ValueError('Replacement requires acknowledgement that old membership was revoked or the previous coordinator is unreachable')
            _detach_locked(membership_revoked,previous_coordinator_unreachable)
        elif prior['state'] not in {'new','detached'}:
            raise ValueError('Existing or partial enrollment is protected; use resume to recover or explicit replacement in the enrollment portal')
        _history(state='requesting',ever_enrolled=prior['ever_enrolled'],coordinator=body['coordinator'],
                 activation='pending',automatic=automatic,approval_required=True)
        identity=_device_identity(root,create=True);node_id=load_or_create_node_id(root);name=os.uname().nodename
        _history(node_id=node_id)
        csr=identity.csr_pem(node_id,name,[advertise,'127.0.0.1',name])
        try:
            result=request(body['coordinator']+'/aim/v1/enroll',{
                'token':body['token'],'node_id':node_id,'node_name':name,'csr_pem':csr,
                'identity':{'hostname':name,'device_fingerprint':identity.fingerprint,'fabric_mtls':True}},
                context=ssl.create_default_context(cadata=body['tls_ca_pem']))
        except Exception:
            # A lost reply may have consumed the token remotely. Never discard this
            # evidence and let discovery silently select another coordinator.
            _history(state='response_unknown')
            raise
        _validate_result(identity,node_id,result)
        record={'schema':'aim.enrollment.response.v66','state_directory':str(root),'node_id':node_id,
                'bundle':body,'response':result,'approved':False,'new_enrollment':True}
        policy.atomic(_response_path(),record,0o600)
        _history(state='response_saved',ever_enrolled=True)
        return _commit_response(record)


def _existing_record(root):
    # Do not instantiate DeviceIdentity until its key is proven present: its
    # constructor would otherwise generate a replacement and destroy the diagnosis.
    paths=[root/'fabric'/n for n in IDENTITY_FILES]+[root/'credentials.json',root/'node.json']
    if not all(p.exists() and stat.S_ISREG(p.lstat().st_mode) for p in paths):
        raise ValueError('Saved enrollment identity is incomplete; use explicit replacement in the enrollment portal')
    credentials=_private_json(root/'credentials.json',required=True)
    node=_private_json(root/'node.json',required=True);node_id=str(node.get('node_id',''))
    if not node_id:raise ValueError('Saved enrollment node identity is missing')
    identity=_device_identity(root)
    result={'node_id':node_id,'node_key':credentials.get('node_key'),
            'fabric_certificate_pem':(root/'fabric/device.crt').read_text(),
            'fabric_ca_pem':(root/'fabric/cluster-ca.crt').read_text(),
            'fabric_lease_public_key_pem':(root/'fabric/lease-signing-public.pem').read_text()}
    _validate_result(identity,node_id,result)
    coordinator=credentials.get('coordinator','');env=policy.read_env()
    u=urllib.parse.urlsplit(coordinator)
    if u.scheme!='https' or not u.hostname or u.username or u.password or u.query or u.fragment:
        raise ValueError('Saved enrollment coordinator is invalid')
    if env.get('AIM_COORDINATOR_URL') not in ('',None,coordinator):
        raise ValueError('Saved identity and environment refer to different coordinators; manual recovery is required')
    if not CA.is_file() or CA.is_symlink():raise ValueError('Saved coordinator TLS trust is missing; use explicit replacement in the enrollment portal')
    pem=CA.read_text();ssl.create_default_context(cadata=pem)
    cluster_key=env.get('AIM_CLUSTER_KEY','')
    if not cluster_key or len(cluster_key)<16:raise ValueError('Saved cluster credential is missing; use explicit replacement in the enrollment portal')
    return {'schema':'aim.enrollment.response.v66','state_directory':str(policy.mesh_state_dir()),'node_id':node_id,
            'bundle':{'coordinator':coordinator,'tls_ca_pem':pem,'cluster_key':cluster_key},'response':result}


def resume():
    """Recover an interrupted local commit or the HF18 root-HOME identity mismatch."""
    import shutil,uuid
    with operation_lock():
        data=policy.load()
        if not data or data['role']!='collaborator':raise ValueError('Enrollment recovery requires a Collaborator')
        root=policy.mesh_state_dir()
        if _response_path().exists():
            return _commit_response(_private_json(_response_path(),required=True))
        if policy.enrolled():
            record=_existing_record(root)
            old=_private_json(_history_path());record['approved']=not old.get('approval_required',True)
            return _commit_response(record)
        if LEGACY_STATE!=root and _evidence(LEGACY_STATE):
            if _evidence(root):raise ValueError('Both installed and legacy enrollment identities exist; manual recovery is required')
            record=_existing_record(LEGACY_STATE)
            recovery=policy.STATE/('legacy-recovery-'+uuid.uuid4().hex);recovery.mkdir(mode=0o700)
            # Copy only known identity files. Preserve both the original root-home
            # identity and any pre-enrollment node ID in a restricted recovery copy.
            for relative in ['node.json','credentials.json']+['fabric/'+n for n in IDENTITY_FILES]:
                source=LEGACY_STATE/relative;backup=recovery/'legacy'/relative;backup.parent.mkdir(parents=True,exist_ok=True)
                shutil.copy2(source,backup)
            root.mkdir(parents=True,exist_ok=True)
            if (root/'node.json').exists():shutil.copy2(root/'node.json',recovery/'previous-node.json')
            for relative in ['node.json','fabric/device-ed25519.pem']:
                source=LEGACY_STATE/relative;policy.atomic(root/relative,source.read_text(),0o600)
            policy.atomic(_response_path(),record,0o600)
            result=_commit_response(record)
            result.update(recovered_legacy_identity=True,recovery_directory=str(recovery))
            return result
        raise ValueError('No complete saved enrollment can be resumed; use the enrollment portal for an explicit replacement')


def _detach_locked(membership_revoked=False,previous_coordinator_unreachable=False):
    import shutil,uuid
    data=policy.load()
    if not data or data['role']!='collaborator':raise ValueError('Detach requires a Collaborator')
    if not (membership_revoked or previous_coordinator_unreachable):
        raise ValueError('Revoke old membership first, or explicitly acknowledge that the previous coordinator is unreachable')
    with policy.lock():
        if policy.owner_busy():raise ValueError('Drain and finish active workloads before detaching')
        prior=status();root=policy.mesh_state_dir()
        for name in ('aim-mesh-agent.service','aim-os-execution-llama.service','aim-os-compute-rpc.service'):
            policy.ctl('stop',name,check=False)
            if policy.active(name):raise ValueError('Cannot detach while worker service remains active: '+name)
            policy.ctl('disable',name,check=False)
        recovery=policy.STATE/('detached-'+uuid.uuid4().hex);recovery.mkdir(mode=0o700)
        sources=[('installed',root)]
        if LEGACY_STATE!=root and _evidence(LEGACY_STATE):sources.append(('legacy',LEGACY_STATE))
        # Write the persistent guard before moving the first credential. A partial
        # detach remains ineligible for automatic discovery after power loss.
        _history(state='detaching',ever_enrolled=True,coordinator=prior['coordinator'],
                 detached_at=time.time(),membership_revoked=bool(membership_revoked),
                 previous_coordinator_unreachable=bool(previous_coordinator_unreachable),recovery_directory=str(recovery))
        if policy.ENV.exists():shutil.copy2(policy.ENV,recovery/'aim.env');(recovery/'aim.env').chmod(0o600)
        for label,source in sources:
            target=recovery/label;target.mkdir(mode=0o700)
            for name in ('fabric','credentials.json','node.json'):
                path=source/name
                if path.exists() or path.is_symlink():shutil.move(str(path),str(target/name))
        for path in (CA,_response_path()):
            if path.exists() or path.is_symlink():shutil.move(str(path),str(recovery/path.name))
        env=policy.read_env()
        for key in ('AIM_COORDINATOR_URL','AIM_CLUSTER_KEY','AIM_ADMIN_KEY','AIM_INTERFACE_KEY','AIM_SSL_CERTFILE','AIM_SSL_KEYFILE','AIM_SSL_CA_CERTS'):
            env[key]=''
        env['AIM_SSL_CERT_REQS']='0';policy.atomic(policy.ENV,''.join(f'{k}={v}\n' for k,v in env.items()),0o640)
        _runtime_permissions(root)
        policy.atomic(policy.CONFIG,policy.profile('collaborator',data,draining=True))
        _history(state='detached',ever_enrolled=True,activation='stopped')
    return {'detached':True,'recovery_directory':str(recovery),'awaiting_enrollment':True,
            'automatic_enrollment_allowed':False,'old_membership_revocation_pending':bool(previous_coordinator_unreachable and not membership_revoked)}


def detach(membership_revoked=False,previous_coordinator_unreachable=False):
    with operation_lock():return _detach_locked(membership_revoked,previous_coordinator_unreachable)


def activate(result):
    """Publish success only after unit preparation and role activation complete."""
    with operation_lock():
        try:
            if not policy.enrolled():raise ValueError('Enrollment credentials are incomplete')
            env={**os.environ,**policy.read_env(),'AIM_MESH_STATE_DIR':str(policy.mesh_state_dir())}
            for args in (['unit','prepare-profile','collaborator'],['unit','convert','worker']):
                proc=subprocess.run([HELPER,*args],env=env,capture_output=True,text=True,timeout=120)
                if proc.returncode:raise ValueError('Worker service or SSH policy could not be activated; inspect local service diagnostics')
            if not policy.active('aim-mesh-agent.service'):raise ValueError('Worker agent did not become active')
            _history(activation='active')
            return {**result,'activation_required':False,'service_active':True}
        except (OSError,ValueError,subprocess.TimeoutExpired):
            _history(activation='failed')
            return {**result,'activation_required':True,'service_active':False,
                    'error':'Enrollment credentials are saved, but worker activation failed. Run aim-os-enroll resume after correcting local service diagnostics.'}


def serve(port,backend_port):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    class Handler(BaseHTTPRequestHandler):
        protocol_version='HTTP/1.0'
        def setup(self):
            super().setup();self.connection.settimeout(30)
        def log_message(self,*args):pass  # Enrollment secrets never enter request logs.
        def proxy(self):
            # The inline Control Center has no external asset routes. Serve only
            # that exact page plus the existing authenticated machine API surface.
            # A LAN administrator can approve enrollment over pinned HTTPS.
            if self.path=='/control/' and self.command=='GET':
                self.send_response(308);self.send_header('Location','/control');self.send_header('Content-Length','0');self.end_headers();return
            if not (self.path in {'/health','/control'} or self.path.startswith('/aim/')):
                self.send_error(404);return
            try:
                if self.headers.get('Transfer-Encoding'):self.send_error(400);return
                if len(self.headers.get_all('Content-Length',[]))>1:self.send_error(400);return
                length=int(self.headers.get('Content-Length','0'))
                if length<0 or length>1024**2:self.send_error(413);return
                body=self.rfile.read(length) if length else None
                if body is not None and len(body)!=length:self.send_error(400);return
                # Uvicorn may trust loopback proxy metadata. Strip all client
                # supplied forwarding headers so a peer cannot forge that trust.
                blocked={'host','connection','transfer-encoding','upgrade','proxy-authorization','proxy-connection','forwarded','x-real-ip'}
                headers={k:v for k,v in self.headers.items() if k.lower() not in blocked and not k.lower().startswith('x-forwarded-')}
                conn=http.client.HTTPConnection('127.0.0.1',backend_port,timeout=120)
                try:
                    conn.request(self.command,self.path,body,headers);response=conn.getresponse()
                    self.send_response(response.status)
                    for key,value in response.getheaders():
                        if key.lower() not in {'connection','transfer-encoding'}:self.send_header(key,value)
                    self.send_header('Connection','close');self.end_headers()
                    while True:
                        chunk=response.read(256*1024)
                        if not chunk:break
                        self.wfile.write(chunk)
                finally:conn.close()
            except (OSError,ValueError,http.client.HTTPException):self.close_connection=True
        do_GET=do_POST=do_DELETE=do_PUT=do_PATCH=proxy
    context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.minimum_version=ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(TLS/'server.crt',TLS/'server.key')
    class SecureServer(ThreadingHTTPServer):
        daemon_threads=True
        slots=threading.BoundedSemaphore(64)
        def process_request(self,request,client_address):
            if not self.slots.acquire(blocking=False):request.close();return
            try:super().process_request(request,client_address)
            except BaseException:self.slots.release();request.close();raise
        def process_request_thread(self,request,client_address):
            wrapped=None
            try:
                # Never perform the TLS handshake on the listener's accept path.
                # An idle plaintext peer has a five-second deadline and consumes
                # one bounded worker, not the complete enrollment service.
                request.settimeout(5)
                wrapped=context.wrap_socket(request,server_side=True,do_handshake_on_connect=False)
                wrapped.do_handshake()
                super().process_request_thread(wrapped,client_address)
            except (OSError,ssl.SSLError):pass
            finally:
                if wrapped is not None:wrapped.close()
                else:request.close()
                self.slots.release()
    SecureServer(('0.0.0.0',port),Handler).serve_forever()

def main():
    parser=argparse.ArgumentParser();sub=parser.add_subparsers(dest='action',required=True)
    p=sub.add_parser('export');p.add_argument('destination');p.add_argument('--ttl',type=int,default=900)
    p=sub.add_parser('join');p.add_argument('file');p.add_argument('--replace-existing',action='store_true')
    p.add_argument('--membership-revoked',action='store_true');p.add_argument('--previous-coordinator-unreachable',action='store_true')
    sub.add_parser('status');sub.add_parser('resume');sub.add_parser('recover')
    sub.add_parser('export-stdout')
    p=sub.add_parser('detach');p.add_argument('--membership-revoked',action='store_true');p.add_argument('--previous-coordinator-unreachable',action='store_true')
    p=sub.add_parser('serve');p.add_argument('--port',type=int,default=7845);p.add_argument('--backend-port',type=int,default=7800)
    args=parser.parse_args()
    if os.geteuid()!=0:raise ValueError('Root administration required')
    if args.action=='serve':serve(args.port,args.backend_port)
    elif args.action=='status':print(json.dumps(status()))
    elif args.action=='detach':print(json.dumps(detach(args.membership_revoked,args.previous_coordinator_unreachable)))
    elif args.action=='export-stdout':
        import tempfile
        with tempfile.TemporaryDirectory(prefix='aim-enrollment-') as directory:
            dest=Path(directory)/'enrollment.json';export_bundle(dest);print(dest.read_text())
    elif args.action=='export':print(json.dumps(export_bundle(args.destination,args.ttl)))
    else:
        result=resume() if args.action in {'resume','recover'} else join(args.file,replace_existing=args.replace_existing,
                membership_revoked=args.membership_revoked,previous_coordinator_unreachable=args.previous_coordinator_unreachable)
        result=activate(result);print(json.dumps(result))
        if result.get('activation_required'):raise SystemExit(2)

if __name__=='__main__':
    try:main()
    except Exception as exc:print('Enrollment failed: '+str(exc),file=sys.stderr);raise SystemExit(2)
