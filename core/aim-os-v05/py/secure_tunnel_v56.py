from __future__ import annotations

import asyncio
import ssl
import socket
from cryptography import x509
from cryptography.x509.oid import ExtensionOID
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .fabric_http import device_client_ssl_context
from .fabric_leases import FabricLeaseVerifier


async def _relay(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        sock = writer.get_extra_info('socket')
        if sock:
            sock.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
            sock.setsockopt(socket.SOL_SOCKET,socket.SO_KEEPALIVE,1)
        while True:
            data = await reader.read(1024 * 256)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        try:
            writer.close()
            await asyncio.wait_for(writer.wait_closed(),2)
        except Exception:
            pass


class SecureRPCTunnelServer:
    """mTLS + workload-lease wrapper around a loopback-only llama.cpp RPC server."""

    def __init__(self, *, node_id: str, host: str, port: int, certfile: str, keyfile: str, cafile: str, lease_public_key: str, target_host: str = '127.0.0.1', target_port: int = 50052):
        self.node_id = node_id
        self.host = host
        self.port = port
        self.certfile = certfile
        self.keyfile = keyfile
        self.cafile = cafile
        self.lease_public_key = lease_public_key
        self.target_host = target_host
        self.target_port = target_port
        self.server: asyncio.AbstractServer | None = None
        self.connections = 0
        self.last_error = ''
        self.tasks: set[asyncio.Task] = set()
        self.workload_authorizer = None

    def ssl_context(self) -> ssl.SSLContext:
        ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(self.certfile, self.keyfile)
        ctx.load_verify_locations(self.cafile)
        ctx.verify_mode = ssl.CERT_REQUIRED
        return ctx

    async def start(self) -> None:
        if self.server:
            return
        self.server = await asyncio.start_server(self._handle, self.host, self.port, ssl=self.ssl_context())

    async def stop(self) -> None:
        if self.server:
            server=self.server;self.server=None;server.close()
            await asyncio.sleep(0)
            await self.close_connections()
            await asyncio.wait_for(server.wait_closed(),3)

    async def close_connections(self) -> None:
        tasks=list(self.tasks)
        for task in tasks:task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task=asyncio.current_task();self.tasks.add(task)
        self.connections += 1
        try:
            line = await asyncio.wait_for(reader.readline(), timeout=5)
            if len(line) > 16384:
                raise ValueError('AIM Fabric lease header too large')
            token = line.decode('ascii', 'strict').strip()
            ssl_object = writer.get_extra_info('ssl_object')
            peer_der = ssl_object.getpeercert(binary_form=True) if ssl_object else None
            if not peer_der:
                raise ValueError('AIM Fabric mTLS peer certificate is required')
            cert = x509.load_der_x509_certificate(peer_der)
            peer_node_id = ''
            try:
                sans = cert.extensions.get_extension_for_oid(ExtensionOID.SUBJECT_ALTERNATIVE_NAME).value
                prefix = 'urn:aimmesh:node:'
                identities=[uri[len(prefix):] for uri in sans.get_values_for_type(x509.UniformResourceIdentifier) if uri.startswith(prefix)]
                if len(identities)==1:peer_node_id=identities[0]
            except Exception:
                peer_node_id = ''
            if not peer_node_id:
                raise ValueError('AIM Fabric peer certificate must have exactly one node identity URI')
            verifier = FabricLeaseVerifier(Path(self.lease_public_key).read_bytes())
            lease=verifier.verify(token, operation='rpc-tunnel', target_node_id=self.node_id, source_node_id=peer_node_id)
            # The delegated tunnel token outlives individual HA heartbeats.
            # Its current request/term authority comes from the renewable durable
            # shard owner, checked below and revoked by the worker expiry watcher.
            if not self.workload_authorizer or not self.workload_authorizer(lease):raise ValueError('RPC tunnel does not own the active shard reservation')
            target_r, target_w = await asyncio.wait_for(asyncio.open_connection(self.target_host, self.target_port),12)
            await asyncio.gather(_relay(reader, target_w), _relay(target_r, writer))
        except Exception as exc:
            self.last_error = str(exc)
            try:
                writer.close(); await asyncio.wait_for(writer.wait_closed(),2)
            except Exception:
                pass
        finally:
            # Cancellation may happen during authentication or target connect,
            # before either relay owns this TLS writer.
            writer.close()
            try: await asyncio.wait_for(writer.wait_closed(), 2)
            except (Exception, asyncio.CancelledError): pass
            self.connections = max(0, self.connections - 1)
            self.tasks.discard(task)

    def status(self) -> dict[str, Any]:
        return {
            'enabled': self.server is not None,
            'host': self.host,
            'port': self.port,
            'target': f'{self.target_host}:{self.target_port}',
            'active_connections': self.connections,
            'mtls_required': True,
            'lease_required': True,
            'last_error': self.last_error or None,
        }


@dataclass
class LocalTunnel:
    key: str
    server: asyncio.AbstractServer
    host: str
    port: int


class SecureTunnelClientManager:
    """Creates loopback endpoints that forward llama.cpp RPC over mTLS to peers."""

    def __init__(self):
        self.tunnels: dict[str, LocalTunnel] = {}
        self.tasks: dict[str,set[asyncio.Task]] = {}
        self.guard = asyncio.Lock()

    async def open(self, **kwargs) -> str:
        async with self.guard:return await self._open(**kwargs)

    async def _open(self, *, key: str, remote_url: str, lease: str) -> str:
        if key in self.tunnels:
            t = self.tunnels[key]
            return f'{t.host}:{t.port}'
        parsed = urlparse(remote_url if '://' in remote_url else 'https://' + remote_url)
        host = parsed.hostname
        port = parsed.port or 7844
        if not host:
            raise ValueError('Invalid AIM Fabric tunnel URL')
        ssl_ctx = device_client_ssl_context()

        async def handle(local_r: asyncio.StreamReader, local_w: asyncio.StreamWriter) -> None:
            task=asyncio.current_task();self.tasks.setdefault(key,set()).add(task)
            remote_w=None
            try:
                if key not in self.tunnels:return
                remote_r, remote_w = await asyncio.wait_for(asyncio.open_connection(host, port, ssl=ssl_ctx, server_hostname=host,ssl_handshake_timeout=5),12)
                remote_w.write((lease + '\n').encode('ascii'))
                await remote_w.drain()
                await asyncio.gather(_relay(local_r, remote_w), _relay(remote_r, local_w))
            except Exception:
                try:
                    local_w.close(); await local_w.wait_closed()
                except Exception:
                    pass

            finally:
                if remote_w:remote_w.close()
                local_w.close()
                self.tasks.get(key,set()).discard(task)

        server = await asyncio.start_server(handle, '127.0.0.1', 0)
        sock = next(iter(server.sockets or []), None)
        if not sock:
            server.close(); await server.wait_closed(); raise RuntimeError('Could not allocate local AIM Fabric tunnel endpoint')
        local_port = int(sock.getsockname()[1])
        self.tunnels[key] = LocalTunnel(key, server, '127.0.0.1', local_port)
        return f'127.0.0.1:{local_port}'

    async def close(self, key: str) -> None:
        t = self.tunnels.pop(key, None)
        if t:
            t.server.close()
            await asyncio.sleep(0)
            tasks=list(self.tasks.pop(key,set()))
            for task in tasks:task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
            await asyncio.wait_for(t.server.wait_closed(),3)

    async def close_all(self) -> None:
        for key in list(self.tunnels):
            await self.close(key)

    def status(self) -> dict[str, Any]:
        return {'open_tunnels': [{'key': k, 'endpoint': f'{v.host}:{v.port}'} for k, v in self.tunnels.items()]}
