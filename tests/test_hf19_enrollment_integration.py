"""HF19 approval-to-native-enrollment seam, using actual coordinator ASGI routes.

Real: request store, API authorization, bundle export, one-use token issuance,
AES-GCM approval, worker join, Ed25519 PKI, atomic persistence and activation logic.
Substituted: LAN/TCP routing with TestClient; service/account operations with local
fixtures. ASGI lifespan is intentionally not entered, so no daemons are launched.
"""
from __future__ import annotations
import contextlib
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import ssl
import subprocess
import urllib.parse

from fastapi.testclient import TestClient
from aim_mesh import enrollment_v59 as enrollment, enrollment_discovery_hf19 as discovery
from aim_mesh import privileged_client_v14, role_policy_v59 as policy
from aim_mesh.coordinator import create_coordinator
from aim_mesh.fabric_leases import FabricLeaseVerifier
from aim_mesh.security import AgentCredentialStore
from test_v59 import root_owned_fixture_files


def test_discovery_approval_commits_native_coordinator_credentials(tmp_path,monkeypatch):
    admin='integration-admin-'+'a'*32
    cluster='integration-cluster-'+'b'*32
    coordinator=tmp_path/'coordinator';worker=tmp_path/'worker'
    address='192.168.50.10';worker_address='192.168.50.20'
    service={'active':False};service_calls=[];routed=[];exported=[]
    for base,role in ((coordinator,'orchestrator'),(worker,'collaborator')):
        policy.atomic(base/'etc/node.json',policy.profile(role))
        values={'AIM_MESH_STATE_DIR':str(base/'mesh'),'AIM_ADVERTISE_HOST':address if role=='orchestrator' else worker_address,
                'AIM_COORDINATOR_PORT':'7800','AIM_OS_ROLE':'coordinator' if role=='orchestrator' else 'worker'}
        if role=='orchestrator':values.update(AIM_ADMIN_KEY=admin,AIM_CLUSTER_KEY=cluster)
        policy.atomic(base/'etc/aim.env',''.join(f'{k}={v}\n' for k,v in values.items()),0o640)

    @contextlib.contextmanager
    def node_context(base):
        # Two virtual appliances have independent installed environment/role files.
        # The ASGI request is synchronous to the caller, so no scope overlaps.
        with monkeypatch.context() as scoped:
            for attr,path in (('CONFIG',base/'etc/node.json'),('ENV',base/'etc/aim.env'),
                              ('STATE',base/'roles'),('SYSTEMD',base/'systemd')):
                scoped.setattr(policy,attr,path)
            scoped.setattr(enrollment,'TLS',base/'tls')
            scoped.setattr(enrollment,'CA',base/'etc/coordinator-ca.crt')
            scoped.setattr(enrollment,'LEGACY_STATE',base/'root-home/.aim-mesh')
            scoped.setenv('AIM_MESH_STATE_DIR',str(base/'mesh'))
            scoped.setenv('AIM_OS_MODE','cluster')
            yield

    def ctl(*args,check=True):
        service_calls.append(('systemctl',*args))
        result=0
        if args[0]=='is-active' and args[-1]=='aim-mesh-agent.service':result=0 if service['active'] else 3
        return subprocess.CompletedProcess(args,result,'','')
    monkeypatch.setattr(policy,'ctl',ctl)
    real_run=subprocess.run
    def service_run(args,**kwargs):
        if args[0]==enrollment.HELPER:
            assert args[1:] in (['unit','prepare-profile','collaborator'],['unit','convert','worker'])
            service_calls.append(tuple(args));service['active']=True
            return subprocess.CompletedProcess(args,0,'{}','')
        assert args[0]=='openssl', 'Unexpected external command: '+repr(args)
        return real_run(args,**kwargs)
    monkeypatch.setattr(enrollment.subprocess,'run',service_run)
    monkeypatch.setattr(os,'chown',lambda *args,**kwargs:None)
    monkeypatch.setattr(os,'geteuid',lambda:0)
    monkeypatch.setattr(pwd,'getpwnam',lambda name:pwd.struct_passwd((name,'x',os.getuid(),os.getgid(),'','/tmp','/bin/false')))
    monkeypatch.setattr(grp,'getgrnam',lambda name:grp.struct_group((name,'x',os.getgid(),[])))
    monkeypatch.setattr(discovery,'SERVER_ROOT',coordinator/'requests')
    monkeypatch.setattr(discovery,'CLIENT_ROOT',worker/'discovery')

    def api_request(path,body=None,token=''):
        headers={'Authorization':'Bearer '+token} if token else {}
        with node_context(coordinator):
            response=client.request('POST' if body is not None else 'GET',path,json=body,headers=headers)
        assert response.status_code==200, (path,response.status_code,response.text)
        return response.json()

    def native_network(url,body=None,token='',context=None):
        parsed=urllib.parse.urlsplit(url)
        assert parsed.path in {'/aim/v1/enrollment-tokens','/aim/v1/enroll'}
        if parsed.path.endswith('/enroll'):
            assert parsed.scheme=='https' and parsed.hostname==address
            assert context.verify_mode==ssl.CERT_REQUIRED and context.check_hostname
        else:
            assert parsed.scheme=='http' and parsed.hostname=='127.0.0.1'
        routed.append(parsed.path)
        return api_request(parsed.path,body,token)
    monkeypatch.setattr(enrollment,'request',native_network)

    def export_helper(args,**kwargs):
        # Replace only the privileged IPC/process boundary; execute the real
        # exporter and native token endpoint, including a real TLS certificate.
        assert args==['enrollment','export-stdout']
        with node_context(coordinator):
            output=coordinator/('bundle-'+str(len(exported))+'.json')
            enrollment.export_bundle(output)
            raw=output.read_text();exported.append(json.loads(raw));output.unlink()
        return subprocess.CompletedProcess(args,0,raw,'')
    monkeypatch.setattr(privileged_client_v14,'run_helper',export_helper)

    with node_context(coordinator):
        app=create_coordinator(admin_key=admin,cluster_key=cluster)
        discovery.install_api(app)
    client=TestClient(app,client=('127.0.0.1',48500))
    candidate=discovery.candidate_from_beacon({'product':'aim-os','role':'coordinator',
        'enrollment_request_version':19,'control_url':'http://'+address+':7800','name':'coordinator'},address)
    monkeypatch.setattr(discovery,'discover',lambda timeout:[candidate])
    monkeypatch.setattr(discovery,'_request',lambda url,path,body=None,token='':api_request(path,body,token))

    with node_context(worker):
        assert enrollment.can_auto_enroll() and not policy.enrolled()
        assert discovery.run_once()['state']=='pending'
        local=discovery._client();request=local['request'];code=local['pairing_code']
        rid=request['request_id'];poll_token=local['poll_token']
        assert not (worker/'mesh/credentials.json').exists()
        assert not exported and not routed

    with node_context(coordinator):
        route=discovery.API+'/requests/'+rid
        assert client.post(route+'/approve',json={'pairing_code':code}).status_code==403
        approved=client.post(route+'/approve',json={'pairing_code':code},headers={'Authorization':'Bearer '+admin})
        assert approved.status_code==200,approved.text
        assert approved.json()['state']=='approved'
        poll=client.get(route+'/poll',headers={'Authorization':'Bearer '+poll_token})
        envelope=poll.json()['envelope']
        assert code not in discovery.RequestStore().path.read_text()
        assert cluster not in poll.text and exported[0]['token'] not in poll.text
        assert discovery.decrypt_bundle(code,request,envelope)['cluster_key']==cluster

    with node_context(worker):
        finished=discovery.run_once()
        assert finished['state']=='completed' and not finished.get('last_error'),finished
        assert policy.enrolled() and not enrollment.can_auto_enroll()
        assert enrollment.status()['service_active'] is True
        node_id=finished['enrolled_node_id']
        # Reload via the native runtime's own reader, not a test JSON substitute.
        credentials=AgentCredentialStore()
        assert credentials.node_key and credentials.data['coordinator']=='https://'+address+':7845'
        assert credentials.fabric['keyfile']==str(worker/'mesh/fabric/device-ed25519.pem')
        assert credentials.fabric['certfile']==str(worker/'mesh/fabric/device.crt')
        assert app.state.security.verify_node(node_id,credentials.node_key)
        verifier=FabricLeaseVerifier(Path(credentials.fabric['lease_public_key']).read_bytes())
        signed=app.state.fabric_leases.issue(operation='integration-check',target_node_id=node_id)
        assert verifier.verify(signed,operation='integration-check',target_node_id=node_id)['target']==node_id
        before=list(routed)
        assert discovery.run_once()['state']=='completed'
        assert routed==before  # Never consumes a second native token or replaces membership.
        assert 'pairing_code' not in discovery._client()
        assert not list((worker/'discovery').glob('approved-*'))
        assert not enrollment._response_path().exists()

    assert routed==['/aim/v1/enrollment-tokens','/aim/v1/enroll']
    with node_context(coordinator):
        assert discovery.RequestStore().list()[0]['state']=='completed'
        assert 'envelope' not in discovery.RequestStore().poll(rid,poll_token)
        token_hash=hashlib.sha256(exported[0]['token'].encode()).hexdigest()
        assert app.state.security.data['enrollment_tokens'][token_hash]['used'] is True
        # Exercise the canonical API's one-use rejection after the full flow.
        replay=client.post('/aim/v1/enroll',json={'token':exported[0]['token'],'node_id':node_id,'node_name':'replay','identity':{}})
        assert replay.status_code==400 and 'already used' in replay.text
    assert any(call[1:]==('unit','convert','worker') for call in service_calls if call[0]==enrollment.HELPER)
    client.close()
