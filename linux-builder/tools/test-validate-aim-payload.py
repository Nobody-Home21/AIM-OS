#!/usr/bin/env python3
import hashlib, io, json, subprocess, sys, tarfile, tempfile, zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VALIDATOR = ROOT / 'validate-aim-payload.py'
MESH_VERSION='0.15.2'
MESH_NAME='AIM-Mesh-v0.15.2-fabric-identity-recovery.zip'
MESH_CAPS=[
 'service_account_key_validation','rfc5280_key_identifiers',
 'legacy_private_ca_strict_runtime_compatibility','idempotent_package_bootstrap',
 'aim_os_managed_install_guard','exact_version_compatibility_contract',
 'canonical_artifact_required','firewall_opt_in'
]

def run(*args):
    return subprocess.run([sys.executable, str(VALIDATOR), *map(str,args)], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

def mesh_zip():
    pyproject='''[project]\nname = "aim-mesh"\nversion = "0.15.2"\ndependencies = [\n "fastapi>=0.115",\n "uvicorn[standard]>=0.30",\n "httpx>=0.27"\n]\n'''.encode()
    pysha=hashlib.sha256(pyproject).hexdigest()
    manifest={
      'schema':'aim-mesh-release-v2','product':'AIM Mesh test','version':MESH_VERSION,
      'build_id':'aim-mesh-0.15.2-test','paired_aim_os':'0.8.1',
      'architecture':'commercial-symbiotic-secure-stack-fabric','api_contract':'aim-os-mesh-extension-v05',
      'capabilities':{**{k:True for k in MESH_CAPS},'raw_rpc_network_exposure':False},
      'files':[{'path':'pyproject.toml','sha256':pysha,'bytes':len(pyproject)}]
    }
    man=(json.dumps(manifest,indent=2)+'\n').encode()
    checks=(f'{pysha}  pyproject.toml\n{hashlib.sha256(man).hexdigest()}  RELEASE-MANIFEST.json\n').encode()
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,'w',zipfile.ZIP_DEFLATED) as z:
        z.writestr('AIM-Mesh-test/pyproject.toml',pyproject)
        z.writestr('AIM-Mesh-test/RELEASE-MANIFEST.json',man)
        z.writestr('AIM-Mesh-test/CHECKSUMS.sha256',checks)
    return buf.getvalue()

def os_manifest(mesh_sha, copies=1):
    return {
      'product':'AIM OS test','version':'0.8.1','aim_mesh_version':MESH_VERSION,
      'aim_mesh_compatibility':{
        'schema':'aim-os-mesh-compat-v1','required_version':MESH_VERSION,'paired_aim_os':'0.8.1',
        'architecture':'commercial-symbiotic-secure-stack-fabric','api_contract':'aim-os-mesh-extension-v05',
        'canonical_sha256':mesh_sha,'canonical_filename':MESH_NAME,'required_capabilities':MESH_CAPS,
        'required_embedded_copies':copies
      }
    }

def main():
    with tempfile.TemporaryDirectory(prefix='aim-validator-test.') as td:
        td=Path(td); mesh=mesh_zip(); mesh_sha=hashlib.sha256(mesh).hexdigest()
        good=td/'good.zip'
        with zipfile.ZipFile(good,'w',zipfile.ZIP_DEFLATED) as z:
            info=zipfile.ZipInfo('Release/installers/linux/Install-AIMOS-0.8-Linux.sh')
            info.external_attr=0o100644 << 16
            z.writestr(info, '''#!/usr/bin/env bash
PORT=7800
# --role --advertise-host aim-mesh-coordinator.service
command -v sha256sum >/dev/null 2>&1 || { echo required >&2; exit 1; }
prereqs_ready(){ command -v python3 >/dev/null 2>&1 && command -v pip3 >/dev/null 2>&1 && command -v curl >/dev/null 2>&1 && command -v unzip >/dev/null 2>&1 && command -v sudo >/dev/null 2>&1 && command -v ip >/dev/null 2>&1 && command -v openssl >/dev/null 2>&1 && command -v runuser >/dev/null 2>&1 && command -v setpriv >/dev/null 2>&1; if command -v apt-get >/dev/null 2>&1; then :; fi; }
if command -v ollama >/dev/null 2>&1; then echo optional; fi
if command -v ufw >/dev/null 2>&1; then echo optional; fi
''')
            z.writestr('Release/manifest.json',json.dumps(os_manifest(mesh_sha)))
            z.writestr('Release/installers/linux/payload/'+MESH_NAME,mesh)
        r=run('--zip',good)
        assert r.returncode==0,(r.stdout,r.stderr)
        d=json.loads(r.stdout)
        assert d['schema']=='aim-os-release-preflight-v3'
        assert d['preferred_installer'].endswith('installers/linux/Install-AIMOS-0.8-Linux.sh')
        assert d['control_center_port']==7800
        assert d['mesh_version']==MESH_VERSION
        assert d['mesh_sha256']==mesh_sha
        assert d['mesh_build_id']=='aim-mesh-0.15.2-test'
        assert d['mesh_paired_aim_os']=='0.8.1'
        assert d['mesh_nested_checksums_verified']==2
        assert 'uvicorn[standard]>=0.30' in d['mesh_dependencies']
        assert 'sha256sum' in d['installer_hard_required_commands']
        assert 'python3' in d['installer_hard_required_commands']
        assert 'ollama' in d['installer_optional_command_probes']
        assert 'ufw' in d['installer_optional_command_probes']
        assert 'apt-get' in d['installer_platform_commands']

        # Sealed shared-core layout must match what Install-AIMOS extracts.
        bad_sealed=td/'bad-sealed-layout.zip'
        bad_tar=io.BytesIO()
        with tarfile.open(fileobj=bad_tar,mode='w:gz') as tf:
            for name in ('core/aim-os-v05/bin/aim-os-node-helper-v05','core/aim-os-v05/patch-aim-mesh-v05.py','core/patches/patch-enrollment-http-v8.py'):
                raw=b'x'; ti=tarfile.TarInfo(name); ti.size=len(raw); tf.addfile(ti,io.BytesIO(raw))
        with zipfile.ZipFile(bad_sealed,'w',zipfile.ZIP_DEFLATED) as z:
            z.writestr('Release/installers/linux/Install-AIMOS-0.8-Linux.sh','PORT=7800\n# --role --advertise-host aim-mesh-coordinator.service\n')
            z.writestr('Release/manifest.json',json.dumps(os_manifest(mesh_sha)))
            z.writestr('Release/installers/linux/payload/'+MESH_NAME,mesh)
            z.writestr('Release/installers/linux/payload/aim-os-shared-core-v08.tar.gz',bad_tar.getvalue())
        rr=run('--zip',bad_sealed)
        assert rr.returncode!=0 and 'obsolete core/' in rr.stderr,(rr.stdout,rr.stderr)

        # Exact artifact identity is mandatory.
        wrong=td/'wrong-mesh.zip'
        with zipfile.ZipFile(wrong,'w',zipfile.ZIP_DEFLATED) as z:
            z.writestr('Release/installers/linux/Install-AIMOS-0.8-Linux.sh','PORT=7800\n# --role --advertise-host aim-mesh-coordinator.service\n')
            z.writestr('Release/manifest.json',json.dumps(os_manifest('0'*64)))
            z.writestr('Release/installers/linux/payload/'+MESH_NAME,mesh)
        assert run('--zip',wrong).returncode!=0

        unsafe=td/'unsafe.zip'
        with zipfile.ZipFile(unsafe,'w',zipfile.ZIP_DEFLATED) as z: z.writestr('../escape','x')
        assert run('--zip',unsafe).returncode!=0

        dangling=td/'dangling.zip'
        with zipfile.ZipFile(dangling,'w',zipfile.ZIP_DEFLATED) as z:
            z.writestr('Release/Install-Linux.sh','#!/usr/bin/env bash\nexec "$ROOT/installers/linux/Install-AIMOS-0.8-Linux.sh" "$@"\n')
            z.writestr('Release/manifest.json',json.dumps(os_manifest(mesh_sha)))
            z.writestr('Release/payload/'+MESH_NAME,mesh)
        assert run('--zip',dangling).returncode!=0
    print('AIM payload validator regression tests passed')

if __name__=='__main__': main()
