#!/usr/bin/env python3
"""Run Mesh baseline and AIM overlays without installing or altering an OS."""
import hashlib,os,shutil,subprocess,sys,tempfile,zipfile
from pathlib import Path
root=Path(__file__).resolve().parents[1]
archive=root/'payload/AIM-Mesh-v0.15.2-fabric-identity-recovery.zip'
if hashlib.sha256(archive.read_bytes()).hexdigest()!='f17726bd7d07d93f812c228b9e429e0bc7e265aa9cec14b8330465ab8efced4a':raise SystemExit('Mesh payload checksum mismatch')
with tempfile.TemporaryDirectory(prefix='aim-regressions-') as tmp:
 tmp=Path(tmp)
 with zipfile.ZipFile(archive) as z:
  for i in z.infolist():
   p=Path(i.filename)
   if p.is_absolute() or '..' in p.parts:raise SystemExit('Unsafe payload path')
  z.extractall(tmp/'mesh')
 mesh=next((tmp/'mesh').glob('*/aim_mesh')).parent
 shutil.copytree(mesh/'aim_mesh',tmp/'runtime/aim_mesh')
 for f in (root/'core/aim-os-v05/py').glob('*.py'):
  name={'distributed_v56.py':'distributed.py','secure_tunnel_v56.py':'secure_tunnel.py'}.get(f.name,f.name)
  shutil.copy2(f,tmp/'runtime/aim_mesh'/name)
 env={**os.environ,'PYTHONPATH':os.pathsep.join(filter(None,[str(tmp/'runtime'),os.environ.get('PYTHONPATH','')]))}
 command=[sys.executable,'-m','pytest','-c',str(root/'tests/pytest.ini'),str(root/'tests'),str(mesh/'tests'),'-q',*sys.argv[1:]]
 raise SystemExit(subprocess.call(command,env=env))
