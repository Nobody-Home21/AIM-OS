"""Explicit appliance execution policy, applied after base service generation."""
from pathlib import Path
import json

PROFILE = 'trusted-full-access'
UNITS = ('aim-os-openclaw.service', 'aim-os-hermes.service',
         'aim-os-hermes-dashboard.service', 'aim-os-mcp-gateway.service',
         'aim-os-llama.service', 'aim-os-execution-llama.service',
         'aim-os-compute-rpc.service', 'aim-mesh-agent.service', 'ollama.service')
# Reset both scalar sandbox switches and accumulating lists from vendor units.
DROPIN = '''# AIM OS v57: operator-requested unrestricted host execution.
[Service]
User=root
Group=root
DynamicUser=false
NoNewPrivileges=false
PrivateTmp=false
PrivateDevices=false
PrivateNetwork=false
PrivateUsers=false
ProtectSystem=false
ProtectHome=false
ProtectKernelTunables=false
ProtectKernelModules=false
ProtectKernelLogs=false
ProtectControlGroups=false
ProtectClock=false
RestrictSUIDSGID=false
RestrictRealtime=false
LockPersonality=false
MemoryDenyWriteExecute=false
RestrictNamespaces=false
CapabilityBoundingSet=~
AmbientCapabilities=
SystemCallFilter=
SystemCallArchitectures=
RestrictAddressFamilies=
ReadOnlyPaths=
ReadWritePaths=
InaccessiblePaths=
BindPaths=
BindReadOnlyPaths=
TemporaryFileSystem=
RootDirectory=
RootImage=
DevicePolicy=auto
DeviceAllow=
IPAddressDeny=
IPAddressAllow=
UMask=0077
Environment=AIM_ACCESS_PROFILE=trusted-full-access
EnvironmentFile=-/etc/aim-os/mcp-gateway.env
'''

def apply(root=Path('/')):
    """Idempotent; only target the named AIM managed execution services."""
    root = Path(root)
    for unit in UNITS:
        path = root/'etc/systemd/system'/(unit+'.d')/'90-aim-full-access.conf'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(DROPIN, encoding='utf8'); path.chmod(0o644)
    policy = root/'etc/aim-os/access-policy.json'
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(json.dumps({'schema':'aim.access.v57','profile':PROFILE,
        'uid':0,'filesystem_root':'/','network':'unrestricted',
        'units':list(UNITS),'authentication':'existing-admin-and-MCP-bearer'}, indent=2)+'\n')
    policy.chmod(0o644)
    return {'profile':PROFILE,'units':list(UNITS)}

if __name__ == '__main__':
    print(json.dumps(apply()))
