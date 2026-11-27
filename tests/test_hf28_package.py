"""HF28 exact module parity and disabled-by-default installation checks."""
import hashlib
import io
from pathlib import Path
import tarfile
import zipfile
ROOT=Path(__file__).resolve().parents[1]
CORE=ROOT/'core/aim-os-v05'
FILES=['py/capability_core_v28.py','py/capability_mcp_v28.py','py/capability_admin_v28.py','systemd/aim-os-capabilities-mcp.service']

def test_hf28_linux_seal_parity():
 with tarfile.open(ROOT/'installers/linux/payload/aim-os-shared-core-v08.tar.gz','r:gz') as tar:
  for name in FILES:
   assert tar.extractfile('aim-os-v05/'+name).read()==(CORE/name).read_bytes()

def test_hf28_windows_seal_parity():
 with zipfile.ZipFile(ROOT/'installers/windows-vm/payload/aim-os-shared-core-v08.zip') as z:
  for name in FILES:
   assert z.read('aim-os-v05/'+name)==(CORE/name).read_bytes()

def test_hf28_nested_payload_parity():
 with zipfile.ZipFile(ROOT/'payload/AIM-OS-0.8.1-v65-HF28-Cumulative.zip') as z:
  for name in FILES:
   assert z.read('AIM-OS-0.8.1-v65-HF28-Full-Source/core/aim-os-v05/'+name)==(CORE/name).read_bytes()

def test_hf28_patch_stages_but_never_enables():
 patch=(CORE/'patch-aim-mesh-v05.py').read_text()
 assert 'capability_admin_v28' in patch
 assert "if a.role in {'coordinator','solo'}" in patch
 assert 'copy_file(root/\'systemd\'/\'aim-os-capabilities-mcp.service\'' in patch
 assert 'systemctl enable aim-os-capabilities-mcp.service' not in patch
 unit=(CORE/'systemd/aim-os-capabilities-mcp.service').read_text()
 assert 'User=aimcap' in unit and 'ProtectSystem=strict' in unit
 assert '127.0.0.1' in (CORE/'py/capability_mcp_v28.py').read_text()

def test_hf28_hotfix_manifest():
 fix=ROOT/'hotfixes/HF28-Scoped-Capabilities'
 for line in (fix/'MANIFEST.sha256').read_text().splitlines():
  digest,name=line.split(maxsplit=1)
  assert hashlib.sha256((fix/name).read_bytes()).hexdigest()==digest
 for file in FILES[:3]:
  name=Path(file).name
  assert (CORE/file).read_bytes()==(fix/'files'/name).read_bytes()
