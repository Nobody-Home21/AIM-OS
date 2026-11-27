#!/usr/bin/env python3
"""Rebuild v65 seals and nested payloads from source; never install or modify the OS.

Run from an extracted complete master bundle: python3 tools/rebuild-release.py.
Generated archives use stable ordering, timestamps and permissions. Run validation
separately; recreating checksums is not a substitute for running the tests.
"""
from __future__ import annotations
import base64,gzip,hashlib,io,json,re,stat,subprocess,sys,tarfile,zipfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
APP_NAME='AIM-OS-0.8.1-v65-HF28-Cumulative.zip'
APP_ROOT='AIM-OS-0.8.1-v65-HF28-Full-Source'
EXCLUDE={'.git','.pytest_cache','__pycache__'}

def files(base):
    for path in sorted(base.rglob('*')):
        if EXCLUDE.intersection(path.relative_to(base).parts):continue
        if path.is_symlink():raise ValueError('Release source contains symlink: '+str(path))
        if path.is_file():yield path

def sha(data):return hashlib.sha256(data).hexdigest()
def digest(path):return sha(path.read_bytes())
def dump(value):return json.dumps(value,indent=2,sort_keys=True)+'\n'
def mode(name):return 0o755 if name.endswith('.sh') or '/bin/' in '/'+name else 0o644

def zip_bytes(entries):
    output=io.BytesIO()
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED,compresslevel=9) as archive:
        for name,data in sorted(entries.items()):
            info=zipfile.ZipInfo(name,(1980,1,1,0,0,0));info.create_system=3
            info.external_attr=(stat.S_IFREG|mode(name))<<16;info.compress_type=zipfile.ZIP_DEFLATED
            archive.writestr(info,data)
    return output.getvalue()

def checksums(entries):return ''.join(sha(data)+'  '+name+'\n' for name,data in sorted(entries.items())).encode()
def write_json(path,value):path.write_text(dump(value),encoding='utf8')

def rebuild():
    core={p.relative_to(ROOT/'core').as_posix():p.read_bytes() for p in files(ROOT/'core')}
    tar=io.BytesIO()
    with tarfile.open(fileobj=tar,mode='w') as archive:
        for name,data in sorted(core.items()):
            info=tarfile.TarInfo(name);info.mode=mode(name);info.size=len(data)
            archive.addfile(info,io.BytesIO(data))
    linux=ROOT/'installers/linux/payload/aim-os-shared-core-v08.tar.gz';linux.write_bytes(gzip.compress(tar.getvalue(),mtime=0))
    windows=ROOT/'installers/windows-vm/payload/aim-os-shared-core-v08.zip';windows.write_bytes(zip_bytes(core))
    helper=digest(ROOT/'core/aim-os-v05/bin/aim-os-node-helper-v05')
    patcher=digest(ROOT/'core/aim-os-v05/patch-aim-mesh-v05.py')
    for name in ['installers/linux/Install-AIMOS-0.8-Linux.sh','installers/linux/Repair-AIMOS-0.8-Linux.sh','installers/windows-vm/provision-windows-vm.sh','Repair-HF19-Enrollment.sh']:
        path=ROOT/name;source=path.read_text()
        seal=digest(windows if 'windows-vm' in name else linux)
        for key,value in [('EXPECTED_SHARED_CORE_SHA256',seal),('EXPECTED_HELPER_SHA256',helper),('EXPECTED_PATCHER_SHA256',patcher)]:
            source,count=re.subn(key+r'="[0-9a-f]{64}"',key+'="'+value+'"',source)
            if count!=1:raise ValueError('Expected exactly one '+key+' in '+name)
        path.write_text(source)
    embedded=zip_bytes({p.relative_to(ROOT/'linux-builder').as_posix():p.read_bytes() for p in files(ROOT/'linux-builder')})
    (ROOT/'embedded-linux-builder-r49.zip').write_bytes(embedded)
    path=ROOT/'Build-AIMOS-ISO-Windows.ps1';source=path.read_text()
    source,count=re.subn(r"\$script:EmbeddedPayloadSha256 = '[0-9a-f]{64}'", "$script:EmbeddedPayloadSha256 = '"+sha(embedded)+"'", source)
    if count!=1:raise ValueError('Embedded builder SHA marker missing')
    encoded=base64.b64encode(embedded).decode();lines='\n'.join(encoded[i:i+120] for i in range(0,len(encoded),120))
    source,count=re.subn(r"(\$script:EmbeddedBuilderPayloadBase64 = @'\n).*?(\n'@)",lambda m:m[1]+lines+m[2],source,flags=re.S)
    if count!=1:raise ValueError('Embedded builder data marker missing')
    source=source.replace('AIM-OS-0.8.1-v65-HF19-Enrollment-Portal-and-Discovery.zip',APP_NAME).replace('AIM-OS-0.8.1-v63-HF14-Control-and-Apps.zip',APP_NAME).replace('AIM-OS-0.8.1-v64-HF15-Surgical-Audit.zip',APP_NAME).replace('AIM-OS-0.8.1-v65-HF16-App-Installation-Fixes.zip',APP_NAME).replace('AIM-OS-0.8.1-v65-HF18-App-ISO-Progress-Fixes.zip',APP_NAME).replace('AIM-OS-0.8.1-v65-HF21-Cumulative.zip',APP_NAME).replace('AIM-OS-0.8.1-v65-HF22-Cumulative.zip',APP_NAME).replace('AIM-OS-0.8.1-v65-HF23-Cumulative.zip',APP_NAME).replace('AIM-OS-0.8.1-v65-HF22-Cumulative.zip',APP_NAME).replace('AIM-OS-0.8.1-v65-HF23-Cumulative.zip',APP_NAME).replace('AIM-OS-0.8.1-v65-HF24-Cumulative.zip',APP_NAME).replace('AIM-OS-0.8.1-v65-HF25-Cumulative.zip',APP_NAME).replace('AIM-OS-0.8.1-v65-HF26-Cumulative.zip',APP_NAME).replace('AIM-OS-0.8.1-v65-HF27-Cumulative.zip',APP_NAME).replace('AIM-OS-0.8.1-v63-universal','AIM-OS-0.8.1-v65-universal').replace('AIM-OS-0.8.1-v64-universal','AIM-OS-0.8.1-v65-universal')
    path.write_text(source);(ROOT/'Build-AIMOS-ISO-Windows-r49.ps1').write_bytes(path.read_bytes())
    wizard=ROOT/'Build-Image-Wizard.ps1';wizard.write_text(re.sub(r'Image Builder - HF\d+','Image Builder - HF26',wizard.read_text()).replace('AIM-OS-v63-amd64','AIM-OS-v65-amd64').replace('AIM-OS-v64-amd64','AIM-OS-v65-amd64'))
    members={}
    for directory in ['core','installers','tests','docs','repairs','audit','hotfixes']:
        members.update({p.relative_to(ROOT).as_posix():p.read_bytes() for p in files(ROOT/directory)})
    for name in ['Install-Linux.sh','Install-Windows.ps1','Install-Witness-Linux.sh','README.md','Repair-HF12-Web.sh','Repair-HF19-Enrollment.sh','FULL-SOURCE-HF21.md','FULL-SOURCE-HF22.md','FULL-SOURCE-HF23.md','FULL-SOURCE-HF24.md','FULL-SOURCE-HF25.md','FULL-SOURCE-HF26.md','FULL-SOURCE-HF26-R2.md','FULL-SOURCE-HF27.md','FULL-SOURCE-HF28.md','INTEGRATION-MANIFEST-HF21.json','payload/README.md','payload/AIM-Mesh-v0.15.2-fabric-identity-recovery.zip']:
        members[name]=(ROOT/name).read_bytes()
    manifest=json.loads((ROOT/'manifest.json').read_text())
    manifest.setdefault('historical_qualification_hf18',manifest.get('qualification',{}))
    manifest.update(packaging_revision='v65',product='AIM OS 0.8.1 v65 HF28 cumulative full source (HF19 through HF28)',release_status='release-candidate')
    qualification=ROOT/'audit/hf19/qualification.json'
    if qualification.is_file():
        manifest.setdefault('historical_qualification_hf15',manifest.get('qualification',{}))
        manifest['qualification']=json.loads(qualification.read_text())
    manifest['hf18_iso_app_sanity']={'report':'docs/HF18-ISO-APP-PROGRESS-AUDIT.md','staged_native_updates':True,'docker_container_rollback':True,'managed_agent_cli_preflight':True,'live_deployment':'NOT_EXECUTED'}
    feature={'report':'docs/HF19-ENROLLMENT-AND-UI-AUDIT.md','worker_portal_https_port':7846,
        'coordinator_https_port':7845,'discovery_udp_port':7819,'pairing_approval_required':True,
        'automatic_enrollment':'never-enrolled workers only','existing_identity_recovery':True,
        'durable_enrollment_history':True,'responsive_control_navigation':True,'live_deployment':'NOT_EXECUTED'}
    manifest['hf19_enrollment_and_ui']=feature
    manifest['hf20_admission']={'integrated':True,'source':'hotfixes/HF20-Admission','admin_endpoint':'/aim/v06/cluster/admission','live_qualification':'PENDING'}
    manifest['hf22_gguf_metadata']={'integrated':True,'source':'hotfixes/HF22-GGUF-Metadata','streaming_bounded_parser':True,'validated_v2_v3':True,'real_model_qualification':'PENDING'}
    manifest['hf23_native_tools']={'integrated':True,'source':'hotfixes/HF23-Native-Tools','native_tool_validation':True,'worker_sse_error_integrity':True,'upstream_peg_parser_repaired':False,'live_qualification':'PENDING'}
    manifest['hf23_native_tools']={'integrated':True,'source':'hotfixes/HF23-Native-Tools','native_tool_validation':True,'worker_sse_error_integrity':True,'upstream_peg_parser_repaired':False,'live_qualification':'PENDING'}
    manifest['hf24_audio_tool_routing']={'integrated':True,'source':'hotfixes/HF24-Audio-Tool-Routing','known_audio_repo_chat_guard':True,'json_tool_echo_rejection':True,'bounded_scalar_array_skip':True,'runtime_model_validation':'PENDING'}
    manifest['hf21_audio_cpp']={'integrated':True,'source':'hotfixes/HF21-AudioCpp','gguf_architecture_guard':True,'tts_asr_bridge':True,'optional_worker_unit':True,'runtime_binary_bundled':False,'live_qualification':'PENDING'}
    manifest['hf25_openwebui_reliability']={'integrated':True,'source':'hotfixes/HF25-OpenWebUI-Reliability','no_reconcile_restart':True,'idempotent_native_docker_convergence':True,'secret_safe_diagnostics':True,'live_qualification':'PENDING'}
    manifest['hf27_web_capabilities']={'integrated':True,'web_tools_opt_in':True,'web_only_mcp_port':18091,'privileged_mcp_port':18090,'playwright_chromium_download_required':True,'live_qualification':'PENDING'}
    manifest['hf28_scoped_capabilities']={'integrated':True,'source':'hotfixes/HF28-Scoped-Capabilities','scoped_mcp_port':18092,'disabled_by_default':True,'independent_identity_tokens':True,'read_only_sql':True,'fts_documents':True,'image_forwarding':True,'oauth_pkce_vault':True,'human_approval':True,'sandbox_optional_fail_closed':True,'live_qualification':'PENDING'}
    manifest['hf26_r2_upgrade']={'integrated':True,'source':'hotfixes/HF26-Surgical-Sanity','verified_hf24_to_hf25_transition':True,'accepted_coordinator_helper_baselines':['HF24','HF25','HF26'],'known_streaming_baselines':['HF25','HF26'],'runtime_payload_unchanged':True,'live_qualification':'PENDING'}
    manifest['hf26_surgical_sanity']={'integrated':True,'source':'hotfixes/HF26-Surgical-Sanity','bounded_sse_indexes':True,'stream_terminal_validation':True,'docker_openwebui_secret_preserved':True,'native_openwebui_version_reuse':True,'live_qualification':'PENDING'}
    if isinstance(manifest.get('roles'),dict):
        manifest['roles']['collaborator']='Leased compute plus authenticated enrollment portal; existing identities never automatically replaced; disposable model cache'
    manifest['files']=[{'path':name,'bytes':len(data),'sha256':sha(data)} for name,data in sorted(members.items())]
    write_json(ROOT/'manifest.json',manifest);members['manifest.json']=(ROOT/'manifest.json').read_bytes()
    members['CHECKSUMS.sha256']=checksums(members)
    payload=ROOT/'payload'/APP_NAME;payload.write_bytes(zip_bytes({APP_ROOT+'/'+n:b for n,b in members.items()}))
    # Keep a single current application payload; ISO input auto-resolution requires it.
    for stale in (ROOT/'payload').glob('AIM-OS-*.zip'):
        if stale!=payload:stale.unlink()
    for stale in (ROOT/'payload').glob('AIM-OS-*.preflight.json'):stale.unlink()
    result=subprocess.run([sys.executable,str(ROOT/'linux-builder/tools/validate-aim-payload.py'),'--zip',str(payload)],capture_output=True,text=True)
    if result.returncode:raise RuntimeError(result.stderr or result.stdout)
    preflight=payload.with_suffix('.preflight.json');preflight.write_text(result.stdout)
    builder=json.loads((ROOT/'builder-manifest.json').read_text())
    builder.setdefault('historical_qualification_hf15',builder.get('qualification',{}))
    builder.setdefault('historical_qualification_hf18',builder.get('qualification',{}))
    if qualification.is_file():builder['qualification']=json.loads(qualification.read_text())
    builder.update(release='r49 RC6 HF28 cumulative full-source / application v65',production_ready=False,release_status='release-candidate',embedded_payload_sha256=sha(embedded),windows_wrapper_sha256=digest(path))
    builder['bundled_aim_payload'].update(path=payload.relative_to(ROOT).as_posix(),sha256=digest(payload),packaging_revision='v65',preflight='PASS',preflight_report=preflight.relative_to(ROOT).as_posix())
    builder['hf18_iso_app_sanity']={'report':'docs/HF18-ISO-APP-PROGRESS-AUDIT.md','staged_native_updates':True,'docker_container_rollback':True,'managed_agent_cli_preflight':True,'live_deployment':'NOT_EXECUTED'}
    builder['hf19_enrollment_and_ui']=feature
    builder['hf20_admission']=manifest['hf20_admission']
    builder['hf21_audio_cpp']=manifest['hf21_audio_cpp']
    builder['hf23_native_tools']=manifest['hf23_native_tools']
    builder['hf23_native_tools']=manifest['hf23_native_tools']
    builder['hf22_gguf_metadata']=manifest['hf22_gguf_metadata']
    builder['hf24_audio_tool_routing']=manifest['hf24_audio_tool_routing']
    builder['hf25_openwebui_reliability']=manifest['hf25_openwebui_reliability']
    builder['hf26_surgical_sanity']=manifest['hf26_surgical_sanity']
    builder['hf27_web_capabilities']=manifest['hf27_web_capabilities']
    builder['hf28_scoped_capabilities']=manifest['hf28_scoped_capabilities']
    builder['hf26_r2_upgrade']=manifest['hf26_r2_upgrade']
    builder['files']=sorted({p.relative_to(ROOT).as_posix() for p in files(ROOT) if p.name!='CHECKSUMS.sha256'}|{'builder-manifest.json'})
    write_json(ROOT/'builder-manifest.json',builder)
    outer={p.relative_to(ROOT).as_posix():p.read_bytes() for p in files(ROOT) if p.name!='CHECKSUMS.sha256'}
    (ROOT/'CHECKSUMS.sha256').write_bytes(checksums(outer))
    print(dump({'application_payload':payload.name,'application_sha256':digest(payload),'shared_core_members':len(core),'outer_files':len(outer)}))

if __name__=='__main__':rebuild()
