"""Full canonical coordinator plus production overlays; isolated ASGI route smoke.

Does not start background daemons, install runtimes, or certify systemd startup.
"""
from pathlib import Path
from fastapi.testclient import TestClient

def test_full_coordinator_routes_and_temporary_key_boundary(tmp_path,monkeypatch):
    monkeypatch.setenv('AIM_MESH_STATE_DIR',str(tmp_path/'mesh'))
    monkeypatch.setenv('AIM_OS_MODE','cluster')
    from aim_mesh import central_services_v05 as central,cluster_fabric_v06 as cluster
    from aim_mesh import commercial_fabric_v08 as commercial,role_policy_v59 as policy
    from aim_mesh.coordinator import create_coordinator
    from aim_mesh.control_plane_v05 import install_control_plane_v05
    monkeypatch.setattr(central,'STATE_ROOT',tmp_path/'os')
    monkeypatch.setattr(cluster,'CLUSTER_STATE_PATH',tmp_path/'mesh/cluster-v06.json')
    monkeypatch.setattr(commercial,'OS_STATE',tmp_path/'os')
    monkeypatch.setattr(policy,'CONFIG',tmp_path/'etc/node.json')
    key='aim-bootstrap-'+'a'*32
    app=create_coordinator(admin_key=key,cluster_key='fixture-cluster-key')
    install_control_plane_v05(app)
    client=TestClient(app)
    assert client.get('/control').status_code==200
    assert client.get('/health').status_code==200
    assert client.get('/aim/v05/runtimes').status_code==403
    assert client.get('/aim/v05/runtimes',headers={'Authorization':'Bearer '+key}).status_code==403
    # Native Mesh admin routes use the same server boundary.
    assert client.post('/aim/v1/enrollment-tokens',json={},headers={'Authorization':'Bearer '+key}).status_code==403
    # In-memory completion uses the same reload behavior as the real setup route.
    import hashlib
    app.state.security.data['admin_key_hash']=hashlib.sha256(b'permanent-fixture-key').hexdigest()
    headers={'Authorization':'Bearer permanent-fixture-key'}
    assert client.get('/aim/v05/runtimes',headers=headers).status_code==200
    response=client.get('/aim/v05/interfaces-agents',headers=headers)
    assert response.status_code==200
    assert any(row['id']=='librechat' for row in response.json()['items'])
