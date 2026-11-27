"""Real crypto, persistent state, API authorization and virgin-worker orchestration."""
import asyncio, base64, hashlib, json, secrets, subprocess, time
from types import SimpleNamespace
import httpx
import pytest
from fastapi import FastAPI
from aim_mesh import enrollment_discovery_hf19 as d


def proposal(name='worker-one', node_id='a'*32):
    code = base64.b32encode(secrets.token_bytes(16)).decode().rstrip('=')
    token = secrets.token_hex(32)
    request = {'request_id': secrets.token_hex(16), 'node_id': node_id, 'name': name, 'poll_hash': hashlib.sha256(token.encode()).hexdigest()}
    request['code_verifier'] = d.code_verifier(code, request['request_id'], request['node_id'])
    request['fingerprint'] = d.request_fingerprint(request)
    return request, code, token


def bundle():
    return {'schema': 'aim.enrollment.v59', 'expires_at': time.time()+900, 'token': 'secret-token', 'cluster_key': 'secret-cluster', 'tls_ca_pem': 'trust-pem', 'coordinator': 'https://192.168.50.1:7845'}


def test_real_authenticated_envelope_binds_code_request_and_node():
    row, code, _ = proposal()
    encrypted = d.encrypt_bundle(code, row, bundle())
    assert 'secret-token' not in json.dumps(encrypted)
    assert d.decrypt_bundle(code, row, encrypted)['token'] == 'secret-token'
    for badcode, badrow in [('A'*26, row), (code, {**row, 'request_id': 'f'*32}), (code, {**row, 'node_id': 'b'*32}), (code, {**row, 'fingerprint': '1'*64})]:
        with pytest.raises(ValueError, match='authentication failed'):
            d.decrypt_bundle(badcode, badrow, encrypted)
    for bad in [{**encrypted, 'ciphertext': 'A'*200000}, {**encrypted, 'nonce': 'AA=='}, {'version': 1}]:
        with pytest.raises(ValueError):
            d.decrypt_bundle(code, row, bad)


def test_store_approval_requires_exact_worker_code_and_never_persists_it(tmp_path):
    store = d.RequestStore(tmp_path/'requests')
    row, code, token = proposal()
    assert store.register(row, '192.168.50.20')['state'] == 'pending'
    with pytest.raises(ValueError, match='does not match'):
        store.begin_approval(row['request_id'], 'A'*26)
    approved = store.begin_approval(row['request_id'], code)
    store.finish_approval(approved, code, bundle())
    saved = store.path.read_text()
    assert code not in saved and 'secret-cluster' not in saved and 'secret-token' not in saved
    public = store.list()[0]
    assert not {'code_verifier', 'poll_hash', 'envelope', 'generation'}.intersection(public)
    with pytest.raises(PermissionError):
        store.poll(row['request_id'], '0'*64)
    poll = store.poll(row['request_id'], token)
    assert d.decrypt_bundle(code, row, poll['envelope'])['cluster_key'] == 'secret-cluster'
    assert store.poll(row['request_id'], token, complete=True)['state'] == 'completed'
    assert 'envelope' not in store.poll(row['request_id'], token)


def test_request_identity_is_immutable_and_store_survives_restart(tmp_path):
    root = tmp_path/'requests'
    store = d.RequestStore(root)
    row, code, token = proposal()
    store.register(row, '192.168.50.20')
    other = {**row, 'name': 'evil'}
    other['fingerprint'] = d.request_fingerprint(other)
    with pytest.raises(ValueError, match='cannot be replaced'):
        store.register(other, '192.168.50.20')
    again = d.RequestStore(root)
    assert again.list()[0]['name'] == row['name']
    assert again.poll(row['request_id'], token)['state'] == 'pending'
    assert again.begin_approval(row['request_id'], code)['state'] == 'approving'


def test_request_capacity_and_expiry_are_bounded(tmp_path, monkeypatch):
    store = d.RequestStore(tmp_path/'requests')
    monkeypatch.setattr(d, 'MAX_PER_ADDRESS', 2)
    for _ in range(2):
        row, _, _ = proposal()
        store.register(row, '192.168.50.20')
    with pytest.raises(ValueError, match='capacity'):
        store.register(proposal()[0], '192.168.50.20')
    first = store.list()[0]
    store.reject(first['request_id'])
    with pytest.raises(ValueError, match='capacity'):
        store.register(proposal()[0], '192.168.50.20')
    real = time.time()
    monkeypatch.setattr(d.time, 'time', lambda: real+d.REQUEST_LIFETIME+10)
    assert all(row['state'] in {'expired', 'rejected'} for row in store.list())


def test_approval_crash_recovers_and_reject_race_wins(tmp_path, monkeypatch):
    store = d.RequestStore(tmp_path/'requests')
    row, code, token = proposal()
    store.register(row, '192.168.50.20')
    approved = store.begin_approval(row['request_id'], code)
    now = time.time()
    monkeypatch.setattr(d.time, 'time', lambda: now+91)
    assert store.poll(row['request_id'], token)['state'] == 'pending'
    fresh = store.begin_approval(row['request_id'], code)
    store.reject(row['request_id'])
    with pytest.raises(ValueError, match='superseded'):
        store.finish_approval(fresh, code, bundle())
    assert store.poll(row['request_id'], token)['state'] == 'rejected'
    assert approved['generation'] != fresh['generation']


@pytest.mark.parametrize('body', [None, [], {}, {'request_id': 'x'}, {'name': 'bad\nname'}])
def test_malformed_requests_rejected(body):
    with pytest.raises(ValueError):
        d.validate_request(body)


def beacon(url='http://192.168.50.1:7800'):
    return {'product': 'aim-os', 'role': 'coordinator', 'enrollment_request_version': 19, 'control_url': url, 'name': 'orchestrator'}


def test_discovery_only_contacts_packet_peer_never_dns_or_advertised_third_party():
    peer = '192.168.50.1'
    assert d.candidate_from_beacon(beacon(), peer)['url'] == 'http://192.168.50.1:7800'
    assert d.candidate_from_beacon(beacon('http://ignored-name.test:7800'), peer)['url'] == 'http://192.168.50.1:7800'
    for url in ['http://127.0.0.1:7800', 'http://169.254.169.254:7800', 'http://192.168.50.2:7800', 'http://user:password@192.168.50.1:7800', 'http://192.168.50.1:7800/path', 'http://192.168.50.1:7800?x=1', 'http://192.168.50.1:22', 'https://192.168.50.1:7800']:
        assert d.candidate_from_beacon(beacon(url), peer) is None, url
    assert d.candidate_from_beacon({**beacon(), 'role': 'worker'}, peer) is None
    assert d.candidate_from_beacon({**beacon(), 'enrollment_request_version': 18}, peer) is None


@pytest.fixture
def worker(tmp_path, monkeypatch):
    monkeypatch.setattr(d, 'CLIENT_ROOT', tmp_path/'client')
    membership = {'automatic_enrollment_allowed': True, 'enrolled': False}
    monkeypatch.setattr(d.enrollment, 'status', lambda: dict(membership))
    monkeypatch.setattr(d.enrollment, 'can_auto_enroll', lambda: membership['automatic_enrollment_allowed'])
    monkeypatch.setattr(d.policy, 'load', lambda: {'role': 'collaborator', 'node_id': 'a'*32})
    events = []
    monkeypatch.setattr(d, 'discover', lambda timeout: [d.candidate_from_beacon(beacon(), '192.168.50.1')])
    def joined(path, automatic=False):
        assert automatic
        assert path.stat().st_mode & 0o777 == 0o600
        assert json.loads(path.read_text())['token'] == 'secret-token'
        events.append('join')
        membership.update(automatic_enrollment_allowed=False, enrolled=True)
        return {'enrolled': True, 'node_id': 'native-node'}
    monkeypatch.setattr(d.enrollment, 'join', joined)
    def activate(joined):
        assert joined['enrolled']
        events.append('activate')
        return {**joined, 'activation_required': False, 'service_active': True}
    monkeypatch.setattr(d.enrollment, 'activate', activate)
    return membership, events


def test_virgin_worker_automatically_enrolls_only_after_bound_approval(worker, monkeypatch):
    membership, events = worker
    approved = {'value': False}
    def request(url, path, body=None, token=''):
        local = d._client()
        row = local['request']
        if path.endswith('/requests'):
            events.append('request')
            return {'state': 'pending', 'request_id': row['request_id']}
        if path.endswith('/complete'):
            events.append('complete')
            return {'state': 'completed'}
        result = {'request_id': row['request_id'], 'state': 'approved' if approved['value'] else 'pending'}
        if approved['value']:
            result['envelope'] = d.encrypt_bundle(local['pairing_code'], row, bundle())
        return result
    monkeypatch.setattr(d, '_request', request)
    assert d.run_once()['state'] == 'pending'
    assert events == ['request']
    approved['value'] = True
    assert d.run_once()['state'] == 'completed'
    assert events == ['request', 'join', 'complete', 'activate']
    assert not list(d.CLIENT_ROOT.glob('approved-*'))
    assert 'pairing_code' not in d._client()
    assert d.run_once()['state'] == 'completed'
    assert events == ['request', 'join', 'complete', 'activate']


@pytest.mark.parametrize('membership_state', ['enrolled', 'partial', 'detached', 'unreachable'])
def test_previous_membership_never_discovers_or_overwrites(worker, monkeypatch, membership_state):
    membership, events = worker
    membership.update(automatic_enrollment_allowed=False, enrolled=membership_state == 'enrolled')
    monkeypatch.setattr(d, 'discover', lambda timeout: pytest.fail('Existing membership triggered discovery'))
    assert d.run_once()['state'] == 'disabled-existing-membership'
    with pytest.raises(ValueError, match='Previous enrollment'):
        d.reset_request()
    assert not events


def test_multiple_coordinators_require_portal_selection(worker, monkeypatch):
    monkeypatch.setattr(d, 'discover', lambda timeout: [d.candidate_from_beacon(beacon(), '192.168.50.1'), d.candidate_from_beacon(beacon('http://192.168.50.2:7800'), '192.168.50.2')])
    monkeypatch.setattr(d, '_request', lambda *args, **kwargs: pytest.fail('Ambiguous coordinator was selected automatically'))
    assert d.run_once()['state'] == 'selection-required'
    assert d.select_candidate('http://192.168.50.2:7800')['coordinator'] == 'http://192.168.50.2:7800'
    with pytest.raises(ValueError, match='recently discovered'):
        d.select_candidate('http://127.0.0.1:7800')


def test_forged_approval_never_enrolls(worker, monkeypatch):
    def request(url, path, body=None, token=''):
        row = d._client()['request']
        if path.endswith('/requests'):
            return {'state': 'pending'}
        return {'request_id': row['request_id'], 'state': 'approved', 'envelope': d.encrypt_bundle('A'*26, row, bundle())}
    monkeypatch.setattr(d, '_request', request)
    result = d.run_once()
    assert result['state'] == 'pending'
    assert result['last_error']
    assert not worker[1]


def test_api_admin_authorization_and_opaque_bootstrap(tmp_path, monkeypatch):
    from aim_mesh import privileged_client_v14
    monkeypatch.setattr(d, 'SERVER_ROOT', tmp_path/'server')
    monkeypatch.setattr(d, '_coordinator_role', lambda: True)
    export_calls = []
    def helper(args, **kwargs):
        export_calls.append(args)
        return subprocess.CompletedProcess(args, 0, json.dumps(bundle()), '')
    monkeypatch.setattr(privileged_client_v14, 'run_helper', helper)
    app = FastAPI()
    app.state.security = SimpleNamespace(verify_admin=lambda key: key == 'admin')
    d.install_api(app)
    row, code, token = proposal()
    async def run():
        transport = httpx.ASGITransport(app=app, client=('127.0.0.1', 48111))
        async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
            assert (await client.get(d.API+'/requests')).status_code == 403
            assert (await client.post(d.API+'/requests', json=row)).status_code == 200
            route = d.API+'/requests/'+row['request_id']
            assert (await client.post(route+'/approve', json={'pairing_code': code})).status_code == 403
            headers = {'Authorization': 'Bearer admin'}
            assert (await client.post(route+'/approve', headers=headers, json={'pairing_code': 'A'*26})).status_code == 409
            assert not export_calls
            response = await client.post(route+'/approve', headers=headers, json={'pairing_code': code})
            assert response.status_code == 200, response.text
            assert response.json()['state'] == 'approved'
            assert (await client.get(route+'/poll')).status_code == 403
            response = await client.get(route+'/poll', headers={'Authorization': 'Bearer '+token})
            assert response.status_code == 200
            assert response.headers['cache-control'] == 'no-store'
            assert 'secret-token' not in response.text
            assert d.decrypt_bundle(code, row, response.json()['envelope'])['token'] == 'secret-token'
            response = await client.get(d.API+'/requests', headers=headers)
            assert not {'code_verifier', 'poll_hash', 'envelope'}.intersection(response.json()['items'][0])
            assert (await client.post(d.API+'/requests', content=b' '*9000)).status_code == 413
    asyncio.run(run())
    assert export_calls == [['enrollment', 'export-stdout']]


def test_configured_management_port_is_preserved():
    candidate = d.candidate_from_beacon(beacon('http://192.168.50.1:8780'), '192.168.50.1')
    assert candidate['url'] == 'http://192.168.50.1:8780'


def test_bootstrap_http_rejects_redirect_and_oversized_body(monkeypatch):
    class Response:
        status = 302
        def read(self, limit):
            return b'{}'
    response = Response()
    class Connection:
        def __init__(self, host, port, timeout):
            assert host == '192.168.50.1'
        def request(self, method, path, body, headers):
            assert 'secret-token' not in str(body)
        def getresponse(self):
            return response
        def close(self):
            pass
    monkeypatch.setattr(d.http.client, 'HTTPConnection', Connection)
    with pytest.raises(ValueError, match='HTTP 302'):
        d._request('http://192.168.50.1:7800', '/aim/v66/enrollment/requests')
    response.status = 200
    response.read = lambda limit: b' '*(d.MAX_RESPONSE+1)
    with pytest.raises(ValueError, match='exceeds limit'):
        d._request('http://192.168.50.1:7800', '/aim/v66/enrollment/requests')


def test_state_symlinks_and_open_permissions_are_rejected(tmp_path):
    root = tmp_path/'state'
    root.mkdir(mode=0o700)
    target = tmp_path/'target'
    target.write_text('{}')
    target.chmod(0o600)
    (root/'requests.json').symlink_to(target)
    with pytest.raises(OSError):
        d.RequestStore(root).list()
    (root/'requests.json').unlink()
    root.chmod(0o755)
    with pytest.raises(ValueError, match='private'):
        d.RequestStore(root).list()


def test_join_race_rechecks_history_before_writing_credentials(worker, monkeypatch):
    membership, events = worker
    def request(url, path, body=None, token=''):
        local = d._client()
        row = local['request']
        if path.endswith('/requests'):
            return {'state': 'pending'}
        return {'request_id': row['request_id'], 'state': 'approved', 'envelope': d.encrypt_bundle(local['pairing_code'], row, bundle())}
    def concurrent_manual_join(path, automatic=False):
        membership.update(automatic_enrollment_allowed=False, enrolled=True)
        raise ValueError('Another enrollment already committed')
    monkeypatch.setattr(d, '_request', request)
    monkeypatch.setattr(d.enrollment, 'join', concurrent_manual_join)
    result = d.run_once()
    assert result['state'] == 'completed'
    assert result['last_error']
    assert not events
    assert not list(d.CLIENT_ROOT.glob('approved-*'))


def test_approve_rejects_cleartext_remote_peer_even_with_admin_key(tmp_path, monkeypatch):
    monkeypatch.setattr(d, 'SERVER_ROOT', tmp_path/'server')
    monkeypatch.setattr(d, '_coordinator_role', lambda: True)
    app = FastAPI()
    app.state.security = SimpleNamespace(verify_admin=lambda key: key == 'admin')
    d.install_api(app)
    async def run():
        transport = httpx.ASGITransport(app=app, client=('192.168.50.20', 48111))
        async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
            response = await client.post(d.API+'/requests/'+'a'*32+'/approve', headers={'Authorization': 'Bearer admin', 'X-Forwarded-For': '127.0.0.1', 'X-Forwarded-Proto': 'https'}, json={'pairing_code': 'A'*26})
            assert response.status_code == 403
            assert 'HTTPS Control Center' in response.text
    asyncio.run(run())


def test_helper_failure_restores_pending_and_redacts_broker_error(tmp_path, monkeypatch):
    from aim_mesh import privileged_client_v14
    monkeypatch.setattr(d, 'SERVER_ROOT', tmp_path/'server')
    monkeypatch.setattr(d, '_coordinator_role', lambda: True)
    def failed(*args, **kwargs):
        raise RuntimeError('broker-raw-secret-do-not-echo')
    monkeypatch.setattr(privileged_client_v14, 'run_helper', failed)
    app = FastAPI()
    app.state.security = SimpleNamespace(verify_admin=lambda key: key == 'admin')
    d.install_api(app)
    row, code, _ = proposal()
    async def run():
        transport = httpx.ASGITransport(app=app, client=('127.0.0.1', 48111))
        async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
            assert (await client.post(d.API+'/requests', json=row)).status_code == 200
            response = await client.post(d.API+'/requests/'+row['request_id']+'/approve', headers={'Authorization': 'Bearer admin'}, json={'pairing_code': code})
            assert response.status_code == 409
            assert 'broker-raw-secret' not in response.text
            response = await client.get(d.API+'/requests', headers={'Authorization': 'Bearer admin'})
            assert response.json()['items'][0]['state'] == 'pending'
    asyncio.run(run())


def test_many_large_approved_bundles_remain_readable_and_pending_polls_do_not_rewrite(tmp_path, monkeypatch):
    store = d.RequestStore(tmp_path/'requests')
    rows = []
    for index in range(20):
        row, code, token = proposal(name='worker-'+str(index))
        store.register(row, '192.168.50.'+str(20+index))
        approved = store.begin_approval(row['request_id'], code)
        large = {**bundle(), 'tls_ca_pem': 'C'*60000}
        store.finish_approval(approved, code, large)
        rows.append((row, code, token))
    assert store.path.stat().st_size > 1024*1024
    assert len(d.RequestStore(store.root).list()) == 20
    monkeypatch.setattr(store, '_save', lambda data: pytest.fail('Read-only polling rewrote the full request store'))
    row, code, token = rows[0]
    result = store.poll(row['request_id'], token)
    assert len(d.decrypt_bundle(code, row, result['envelope'])['tls_ca_pem']) == 60000


def test_aggregate_capacity_rejection_preserves_existing_readable_store(tmp_path, monkeypatch):
    store = d.RequestStore(tmp_path/'requests')
    row, code, token = proposal()
    store.register(row, '192.168.50.20')
    approved = store.begin_approval(row['request_id'], code)
    before = store.path.read_bytes()
    monkeypatch.setattr(d, 'MAX_STORE_BYTES', 4096)
    with pytest.raises(ValueError, match='storage capacity'):
        store.finish_approval(approved, code, {**bundle(), 'tls_ca_pem': 'C'*60000})
    assert store.path.read_bytes() == before
    store.approval_failed(approved)
    assert store.poll(row['request_id'], token)['state'] == 'pending'


def test_pairing_code_read_does_not_wait_for_long_running_worker_action(worker, monkeypatch):
    monkeypatch.setattr(d.os, 'geteuid', lambda: 0)
    # This CI account need not be root; only this test's private fixture metadata
    # is emulated, matching the production root-service boundary.
    original_read = d._read
    def fake_read(path, default=None, limit=1024*1024):
        if path == d.CLIENT_ROOT/'state.json':
            return {'pairing_code': 'A'*26}
        return original_read(path, default, limit)
    monkeypatch.setattr(d, '_read', fake_read)
    monkeypatch.setattr(d, '_lock', lambda *args, **kwargs: pytest.fail('Existing pairing-code read acquired long-running state lock'))
    assert d.pairing_code() == 'A'*26


def test_activation_failure_keeps_membership_and_requires_resume(worker, monkeypatch):
    membership, events = worker
    def request(url, path, body=None, token=''):
        local = d._client()
        row = local['request']
        if path.endswith('/requests'):
            return {'state': 'pending'}
        if path.endswith('/complete'):
            return {'state': 'completed'}
        return {'request_id': row['request_id'], 'state': 'approved', 'envelope': d.encrypt_bundle(local['pairing_code'], row, bundle())}
    monkeypatch.setattr(d, '_request', request)
    monkeypatch.setattr(d.enrollment, 'activate', lambda joined: {**joined, 'activation_required': True, 'service_active': False})
    result = d.run_once()
    assert result['state'] == 'completed'
    assert 'Resume' in result['last_error']
    assert membership['enrolled'] and not membership['automatic_enrollment_allowed']
    assert events == ['join']
    d.run_once()
    assert events == ['join']
