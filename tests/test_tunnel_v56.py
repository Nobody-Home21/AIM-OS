import asyncio,ssl
from aim_mesh.fabric_identity import DeviceIdentity,FabricCertificateAuthority
from aim_mesh.fabric_leases import FabricLeaseSigner
from aim_mesh import secure_tunnel as tunnel

def test_real_mtls_tunnel_ownership_and_live_shutdown(tmp_path,monkeypatch):
 ca=FabricCertificateAuthority(tmp_path/'ca');signer=FabricLeaseSigner(tmp_path/'signer')
 def device(name):
  d=DeviceIdentity(tmp_path/name)
  d.install_credentials(certificate_pem=ca.issue_csr(d.csr_pem(name,addresses=['127.0.0.1']),node_id=name),ca_pem=ca.ca_pem,lease_public_key_pem=signer.public_pem)
  return d
 worker,leader=device('worker'),device('leader')
 ctx=ssl.create_default_context(cafile=str(leader.ca_path));ctx.load_cert_chain(str(leader.cert_path),str(leader.key_path))
 monkeypatch.setattr(tunnel,'device_client_ssl_context',lambda:ctx)
 async def run():
  writers=set()
  async def echo(r,w):
   writers.add(w)
   try:
    while data:=await r.read(1024):w.write(data);await w.drain()
   finally:w.close();writers.discard(w)
  backend=await asyncio.start_server(echo,'127.0.0.1',0)
  server=tunnel.SecureRPCTunnelServer(node_id='worker',host='127.0.0.1',port=0,certfile=str(worker.cert_path),keyfile=str(worker.key_path),cafile=str(worker.ca_path),lease_public_key=str(worker.lease_public_key_path),target_port=backend.sockets[0].getsockname()[1])
  server.workload_authorizer=lambda lease:lease['request_id']=='current'
  await server.start();url='https://127.0.0.1:'+str(server.server.sockets[0].getsockname()[1]);manager=tunnel.SecureTunnelClientManager()
  try:
   for rid,source,allowed in [('stale','leader',False),('current','other',False),('current','leader',True)]:
    lease=signer.issue(operation='rpc-tunnel',target_node_id='worker',source_node_id=source,request_id=rid)
    endpoint=await manager.open(key=rid,remote_url=url,lease=lease);host,port=endpoint.rsplit(':',1)
    r,w=await asyncio.open_connection(host,int(port));w.write(b'test');await w.drain()
    result=await asyncio.wait_for(r.read(4),2)
    assert result==(b'test' if allowed else b'')
    if not allowed:assert ('active shard reservation' if source=='leader' else 'source mismatch') in server.last_error
    await asyncio.wait_for(manager.close(rid),3);w.close()
   await asyncio.wait_for(server.stop(),3)
   assert not server.tasks and not manager.tunnels
  finally:
   await manager.close_all();await server.stop()
   for w in list(writers):w.close()
   backend.close();await backend.wait_closed()
 asyncio.run(run())
