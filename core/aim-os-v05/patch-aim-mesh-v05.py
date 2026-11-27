#!/usr/bin/env python3
from __future__ import annotations
import argparse, os, shutil, subprocess, sys, tempfile, time
from pathlib import Path
MARKER='AIM_OS_V05_EXTENSION'; PYTHON=Path('/opt/aim-mesh/.venv/bin/python')
def fail(m:str)->None: raise SystemExit(m)
def _atomic_text(path:Path,text:str,mode:int|None=None,preserve_from:Path|None=None)->None:
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,raw=tempfile.mkstemp(prefix='.'+path.name+'.',dir=str(path.parent)); tmp=Path(raw)
    try:
        with os.fdopen(fd,'w',encoding='utf-8',newline='\n') as stream:
            stream.write(text); stream.flush(); os.fsync(stream.fileno())
        if preserve_from is not None and preserve_from.exists():
            st=preserve_from.stat(); os.chmod(tmp, st.st_mode & 0o7777)
            try: os.chown(tmp, st.st_uid, st.st_gid)
            except PermissionError: pass
        if mode is not None: os.chmod(tmp,mode)
        os.replace(tmp,path)
    except Exception:
        try: os.close(fd)
        except OSError: pass
        tmp.unlink(missing_ok=True); raise

def copy_file(s:Path,t:Path,mode:int|None=None)->None:
    if not s.is_file(): fail(f'missing source: {s}')
    t.parent.mkdir(parents=True,exist_ok=True)
    fd,raw=tempfile.mkstemp(prefix='.'+t.name+'.',dir=str(t.parent)); os.close(fd); tmp=Path(raw)
    try:
        shutil.copy2(s,tmp)
        if mode is not None: os.chmod(tmp,mode)
        os.replace(tmp,t)
    except Exception:
        tmp.unlink(missing_ok=True); raise
def package_dir()->Path:
    if not PYTHON.is_file(): fail(f'AIM Mesh Python not found: {PYTHON}')
    p=subprocess.run([str(PYTHON),'-c','import aim_mesh,pathlib; print(pathlib.Path(aim_mesh.__file__).resolve().parent)'],cwd='/opt/aim-mesh',text=True,capture_output=True)
    if p.returncode!=0: sys.stderr.write(p.stdout); sys.stderr.write(p.stderr); fail('AIM Mesh package cannot be imported')
    q=Path(p.stdout.strip())
    if not q.is_dir(): fail(f'AIM Mesh package directory not found: {q}')
    return q
def patch_python(path:Path,import_anchor:str,import_line:str,call_anchor:str,call_line:str,backup_stamp:int|None=None)->Path|None:
    if not path.is_file(): fail(f'python module not found: {path}')
    text=path.read_text(encoding='utf-8')
    if MARKER in text and import_line in text and call_line.strip() in text: return None
    stamp=int(time.time()) if backup_stamp is None else int(backup_stamp)
    backup=path.with_name(path.name+f'.v080-{stamp}.bak'); shutil.copy2(path,backup)
    if import_line not in text:
        if import_anchor not in text: fail(f'import anchor not found in {path}: {import_anchor}')
        text=text.replace(import_anchor,import_anchor+'\n'+import_line,1)
    if call_line.strip() not in text:
        if call_anchor not in text: fail(f'call anchor not found in {path}: {call_anchor}')
        text=text.replace(call_anchor,call_anchor+'\n'+call_line,1)
    _atomic_text(path,text,preserve_from=path); return backup
def validate_import(module:str)->None:
    p=subprocess.run([str(PYTHON),'-c',f'import {module}; print({module}.__name__)'],cwd='/opt/aim-mesh',text=True,capture_output=True)
    if p.returncode!=0: sys.stderr.write(p.stdout); sys.stderr.write(p.stderr); fail(f'failed to import {module}')
def main()->None:
    ap=argparse.ArgumentParser(); ap.add_argument('--role',choices=['coordinator','worker','solo'],required=True); ap.add_argument('--source-root',required=True); a=ap.parse_args()
    root=Path(a.source_root); pyroot=root/'py'; binroot=root/'bin'; pkg=package_dir()
    # AIM OS 0.8 relies on native AIM Mesh v0.15 fabric identity, membership,
    # mTLS client helpers and signed workload leases. Refuse a partial upgrade.
    ver=subprocess.run([str(PYTHON),'-c','import aim_mesh; print(getattr(aim_mesh,"__version__","0"))'],cwd='/opt/aim-mesh',text=True,capture_output=True)
    mesh_version=ver.stdout.strip() if ver.returncode==0 else '0'
    if mesh_version != '0.15.2':
        fail(f'AIM OS 0.8.1 v55 requires AIM Mesh 0.15.2; installed={mesh_version}')
    # HF12: older ISO late stage leaked umask 077 and created this as 0700.
    role_root=Path('/etc/aim-os'); role_root.mkdir(parents=True,exist_ok=True); role_root.chmod(0o755)
    import importlib.util
    runtime_spec=importlib.util.spec_from_file_location('aim_runtime_install',pyroot/'runtime_policy_v62.py')
    runtime_module=importlib.util.module_from_spec(runtime_spec);runtime_spec.loader.exec_module(runtime_module)
    runtime_module.publish_llama(Path('/opt/llama.cpp'))
    # Hardened units use ReadWritePaths= for these locations. systemd treats a
    # missing ReadWritePaths target as a namespace setup failure, so every role
    # must materialize the paths before any hardened service is enabled/restarted.
    runtime_roots=[
        (Path('/var/lib/aim-mesh'),0o750),
        (Path('/var/lib/aim-os'),0o755),
        (Path('/var/lib/aim-os/models'),0o755),
        (Path('/var/lib/aim-os/apps'),0o755),
        (Path('/var/cache/aim-os'),0o750),
    ]
    for runtime_root,mode in runtime_roots:
        runtime_root.mkdir(parents=True,exist_ok=True)
        try: shutil.chown(runtime_root,user='aimmesh',group='aimmesh')
        except Exception: pass
        try: os.chmod(runtime_root,mode)
        except Exception: pass

    # The privileged helper broker uses UMask=0077. Repair/create the shared
    # executable ancestry independently of state ownership so coordinator and
    # interface service accounts can traverse /opt/aim-os after upgrades.
    for exec_root in (Path('/opt/aim-os'), Path('/opt/aim-os/interfaces'), Path('/opt/aim-os/python')):
        exec_root.mkdir(parents=True,exist_ok=True)
        os.chmod(exec_root,0o755)
    openwebui_root=Path('/opt/aim-os/interfaces/open-webui')
    if openwebui_root.is_dir():
        os.chmod(openwebui_root,0o755)

    # HF27 web-only MCP service is staged but never activated without deliberate admin provisioning.
    copy_file(root/'systemd'/'aim-os-web-mcp.service',Path('/etc/systemd/system/aim-os-web-mcp.service'),0o644)
    # HF28 opt-in identity-scoped capabilities are a separate non-root MCP service.
    # Stage only on coordinator/solo nodes; never activate without provisioning.
    if a.role in {'coordinator','solo'}:
        for name in ('capability_core_v28','capability_mcp_v28','capability_admin_v28'):
            copy_file(pyroot/(name+'.py'),Path('/usr/local/lib/aim-os')/(name+'.py'),0o644)
        copy_file(root/'systemd'/'aim-os-capabilities-mcp.service',
                  Path('/etc/systemd/system/aim-os-capabilities-mcp.service'),0o644)
    copy_file(binroot/'aim-os-node-helper-v05',Path('/usr/local/sbin/aim-os-node-helper-v05'),0o755)
    copy_file(binroot/'aim-os-agent',Path('/usr/local/sbin/aim-os-agent'),0o755)
    copy_file(binroot/'aim-os-status',Path('/usr/local/bin/aim-os-status'),0o755)
    copy_file(binroot/'aim-os-openwebui-diagnose',Path('/usr/local/sbin/aim-os-openwebui-diagnose'),0o750)
    copy_file(binroot/'aim-os-key',Path('/usr/local/sbin/aim-os-key'),0o750)
    copy_file(binroot/'aim-os-root-welcome',Path('/usr/local/sbin/aim-os-root-welcome'),0o700)
    _atomic_text(Path('/etc/profile.d/90-aim-os-root-welcome.sh'),
        '# AIM OS root-only interactive login banner.\n'
        'if [ "$(id -u 2>/dev/null)" = "0" ] && [ -t 1 ] && [ "${AIM_ROOT_WELCOME_SHOWN:-0}" != "1" ]; then\n'
        '  AIM_ROOT_WELCOME_SHOWN=1; export AIM_ROOT_WELCOME_SHOWN\n'
        '  /usr/local/sbin/aim-os-root-welcome 2>/dev/null || true\n'
        'fi\n', mode=0o644)
    copy_file(binroot/'aim-os-privileged-broker-v14',Path('/usr/local/sbin/aim-os-privileged-broker-v14'),0o755)
    copy_file(pyroot/'node_control_v05.py',pkg/'node_control_v05.py',0o644); copy_file(pyroot/'control_plane_v05.py',pkg/'control_plane_v05.py',0o644); copy_file(pyroot/'central_services_v05.py',pkg/'central_services_v05.py',0o644); copy_file(pyroot/'cluster_fabric_v06.py',pkg/'cluster_fabric_v06.py',0o644); copy_file(pyroot/'commercial_fabric_v08.py',pkg/'commercial_fabric_v08.py',0o644); copy_file(pyroot/'privileged_client_v14.py',pkg/'privileged_client_v14.py',0o644)
    # v64 first-run guard is imported during coordinator app creation; install it before startup.
    copy_file(pyroot/'bootstrap_guard_v64.py',pkg/'bootstrap_guard_v64.py',0o644)
    # HF21: audio API/worker bridge is an AIM OS package module, not a llama.cpp extension.
    copy_file(pyroot/'audio_bridge_v21.py',pkg/'audio_bridge_v21.py',0o644)
    for name in ('adaptive_fabric_v56','distributed_v56','secure_tunnel_v56','extensions_v56','cache_v56','worker_safety_v56','streaming_v56','tool_call_guard_v23','web_tools_v27','access_policy_v57','host_tools_v57','agent_runner_v57','agent_state_v58','agent_backup_v58','role_policy_v59','runtime_policy_v62','librechat_v63','system_power_v63','model_store_v59','enrollment_v59','enrollment_discovery_hf19','enrollment_setup_hf19','worker_portal_hf19','role_api_v59','worker_cache_v59','remote_tools_v59'):
        target={'distributed_v56':'distributed','secure_tunnel_v56':'secure_tunnel'}.get(name,name)
        copy_file(pyroot/(name+'.py'),pkg/(target+'.py'),0o644)
    for name in ('mcp_gateway_v56','web_tools_v27','web_mcp_v27','extensions_helper_v56','access_policy_v57','host_tools_v57','agent_runner_v57','agent_state_v58','agent_backup_v58','role_policy_v59','runtime_policy_v62','librechat_v63','system_power_v63','model_store_v59','enrollment_v59','enrollment_discovery_hf19','enrollment_setup_hf19','worker_portal_hf19','remote_tools_v59'):
        copy_file(pyroot/(name+'.py'),Path('/usr/local/lib/aim-os')/(name+'.py'),0o755)
    for name in ('aim-os-role','aim-os-role-check','aim-os-enroll'):
        copy_file(binroot/name,Path('/usr/local/sbin')/name,0o755)
    # Adopt the requested profile on upgrade, never infer role from hardware.
    import importlib.util
    spec=importlib.util.spec_from_file_location('aim_role_install',pyroot/'role_policy_v59.py')
    roles=importlib.util.module_from_spec(spec);spec.loader.exec_module(roles)
    prior=roles.load()
    requested='collaborator' if a.role=='worker' else 'orchestrator'
    if prior and prior['role'] not in {'unconfigured',requested}:
        fail('Installed role differs; use aim-os-role apply for a deliberate conversion')
    roles.apply(requested,activate=False)
    # Stage the worker portal and discovery units; final installer/repair starts
    # them only after the node's advertise address and enrollment state are ready.
    subprocess.run([str(PYTHON),'/usr/local/lib/aim-os/enrollment_setup_hf19.py',requested],check=True)
    recovery=Path('/etc/systemd/system/aim-os-role-recovery.service')
    _atomic_text(recovery,'[Unit]\nDescription=Recover interrupted AIM role transactions\nBefore=aim-mesh-agent.service aim-mesh-coordinator.service aim-os-fabric-https.service\nAfter=local-fs.target\n[Service]\nType=oneshot\nExecStart=/usr/local/sbin/aim-os-role recover\n[Install]\nWantedBy=multi-user.target\n',mode=0o644)
    subprocess.run(['systemctl','enable','aim-os-role-recovery.service'],check=True)
    os.chmod('/usr/local/lib/aim-os',0o755)
    subprocess.run([str(PYTHON),'/usr/local/lib/aim-os/access_policy_v57.py'],check=True)
    # HF21: make the optional audio.cpp unit available to Collaborators only.
    # Do not start or enable it until a compatible binary and model are configured.
    if requested=='collaborator':
        audio_unit=Path('/etc/systemd/system/aim-os-audio-cpp.service')
        if not audio_unit.exists():
            copy_file(root/'systemd'/'aim-os-audio-cpp.service',audio_unit,0o644)
    subprocess.run(['systemctl','daemon-reload'],check=True)
    for group in ('render','video'):
        if subprocess.run(['getent','group',group],capture_output=True).returncode==0:
            subprocess.run(['usermod','-aG',group,'aimmesh'],check=True)
    supervisor_src=pyroot/'ha_supervisor_v08.py'; supervisor_dst=Path('/usr/local/lib/aim-os/ha_supervisor_v08.py'); copy_file(supervisor_src,supervisor_dst,0o755)
    hardware_src=pyroot/'hardware_converger_v41.py'; hardware_dst=Path('/usr/local/lib/aim-os/hardware_converger_v41.py'); copy_file(hardware_src,hardware_dst,0o755)
    catalog_src=root/'catalog'/'hardware-enablement-catalog-v01.json'; catalog_dst=Path('/usr/local/share/aim-os/hardware-enablement-catalog-v01.json'); copy_file(catalog_src,catalog_dst,0o644)
    # v14 preserves NoNewPrivileges=true on AIM Mesh services. Privileged helper
    # requests cross a root-owned local AF_UNIX broker instead of sudo/setuid.
    Path('/etc/sudoers.d/aim-os-v05').unlink(missing_ok=True)
    broker_unit=Path('/etc/systemd/system/aim-os-privileged-broker.service')
    _atomic_text(broker_unit,
        '[Unit]\nDescription=AIM OS Local Privileged Helper Broker\nAfter=local-fs.target\nBefore=aim-mesh-agent.service aim-mesh-coordinator.service\n\n'
        '[Service]\nType=simple\nUser=root\nGroup=root\nExecStart=/usr/local/sbin/aim-os-privileged-broker-v14\nRestart=always\nRestartSec=2\nNoNewPrivileges=true\nPrivateTmp=true\nProtectHome=true\nUMask=0077\n\n'
        '[Install]\nWantedBy=multi-user.target\n', mode=0o644)
    subprocess.run(['systemctl','daemon-reload'],check=False)
    subprocess.run(['systemctl','enable','aim-os-privileged-broker.service'],check=True)
    subprocess.run(['systemctl','restart','aim-os-privileged-broker.service'],check=True)
    for _ in range(50):
        if Path('/run/aim-os/privileged-helper.sock').exists(): break
        time.sleep(0.1)
    if not Path('/run/aim-os/privileged-helper.sock').exists(): fail('AIM OS privileged helper broker socket did not become ready')
    for service_name in ('aim-mesh-agent.service','aim-mesh-coordinator.service'):
        dropin=Path('/etc/systemd/system')/(service_name+'.d')/'20-aim-os-privileged-broker.conf'
        dropin.parent.mkdir(parents=True,exist_ok=True)
        _atomic_text(dropin,
            '[Unit]\nRequires=aim-os-privileged-broker.service\nAfter=aim-os-privileged-broker.service\n\n'
            '[Service]\nNoNewPrivileges=true\n',
            mode=0o644)
    subprocess.run(['systemctl','daemon-reload'],check=False)
    ha_unit=Path('/etc/systemd/system/aim-os-ha-supervisor.service')
    _atomic_text(ha_unit,
        '[Unit]\nDescription=AIM OS 0.8 Quorum HA Failover Supervisor\nAfter=network-online.target aim-mesh-agent.service aim-mesh-coordinator.service\nWants=network-online.target\n\n'
        '[Service]\nType=simple\nUser=root\nGroup=root\nEnvironmentFile=-/etc/aim-mesh/aim.env\nExecStart=/opt/aim-mesh/.venv/bin/python /usr/local/lib/aim-os/ha_supervisor_v08.py\nRestart=always\nRestartSec=5\nNoNewPrivileges=true\nPrivateTmp=true\nProtectSystem=strict\nProtectHome=true\nProtectKernelTunables=true\nProtectKernelModules=true\nProtectControlGroups=true\nReadWritePaths=/var/lib/aim-mesh /var/lib/aim-os /var/cache/aim-os /etc/aim-mesh /etc/systemd/system\n\n'
        '[Install]\nWantedBy=multi-user.target\n', mode=0o644)
    subprocess.run(['systemctl','daemon-reload'],check=False)
    subprocess.run(['systemctl','enable','--now','--no-block','aim-os-ha-supervisor.service'],check=False)
    # Hardware enablement is an independent maintenance plane.  It never gates
    # AIM Mesh startup: inventory works offline, while package/driver convergence is
    # retried asynchronously and yields to active compute/package-manager work.
    hw_state=Path('/var/lib/aim-os/hardware'); hw_state.mkdir(parents=True,exist_ok=True)
    hw_pack=Path('/var/lib/aim-os/hardware-packs/inbox'); hw_pack.mkdir(parents=True,exist_ok=True)
    hw_cache=Path('/var/cache/aim-os/hardware-packs'); hw_cache.mkdir(parents=True,exist_ok=True)
    for d in (hw_state,hw_pack.parent,hw_pack,hw_cache):
        try: shutil.chown(d,user='root',group='aimmesh')
        except Exception: pass
        try: os.chmod(d,0o750)
        except Exception: pass
    hw_service=Path('/etc/systemd/system/aim-os-hardware-converger.service')
    _atomic_text(hw_service,
        '[Unit]\nDescription=AIM OS Hardware Enablement Maintenance Plane\nAfter=local-fs.target aim-os-privileged-broker.service\nWants=aim-os-privileged-broker.service\n\n'
        '[Service]\nType=oneshot\nUser=root\nGroup=root\nEnvironmentFile=-/etc/aim-mesh/aim.env\nUMask=0027\nExecStart=/opt/aim-mesh/.venv/bin/python /usr/local/lib/aim-os/hardware_converger_v41.py converge\n'
        'Nice=10\nIOSchedulingClass=idle\nCPUWeight=10\nIOWeight=10\nOOMScoreAdjust=500\nTimeoutStartSec=3600\nPrivateTmp=true\n\n', mode=0o644)
    hw_timer=Path('/etc/systemd/system/aim-os-hardware-converger.timer')
    _atomic_text(hw_timer,
        '[Unit]\nDescription=AIM OS Hardware Enablement Retry Timer\n\n'
        '[Timer]\nOnBootSec=75s\nOnUnitInactiveSec=3min\nRandomizedDelaySec=45s\nAccuracySec=15s\nPersistent=true\nUnit=aim-os-hardware-converger.service\n\n'
        '[Install]\nWantedBy=timers.target\n', mode=0o644)
    udev=Path('/etc/udev/rules.d/99-aim-os-hardware-converger.rules')
    _atomic_text(udev,
        '# AIM OS hardware hotplug convergence.  The target service is oneshot and non-blocking to udev.\n'
        'ACTION=="add", SUBSYSTEM=="pci", TAG+="systemd", ENV{SYSTEMD_WANTS}+="aim-os-hardware-converger.service"\n'
        'ACTION=="remove", SUBSYSTEM=="pci", TAG+="systemd", ENV{SYSTEMD_WANTS}+="aim-os-hardware-converger.service"\n'
        'ACTION=="change", SUBSYSTEM=="pci", TAG+="systemd", ENV{SYSTEMD_WANTS}+="aim-os-hardware-converger.service"\n'
        'ACTION=="add", SUBSYSTEM=="drm", TAG+="systemd", ENV{SYSTEMD_WANTS}+="aim-os-hardware-converger.service"\n'
        'ACTION=="remove", SUBSYSTEM=="drm", TAG+="systemd", ENV{SYSTEMD_WANTS}+="aim-os-hardware-converger.service"\n'
        'ACTION=="add", SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", TAG+="systemd", ENV{SYSTEMD_WANTS}+="aim-os-hardware-converger.service"\n'
        'ACTION=="remove", SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", TAG+="systemd", ENV{SYSTEMD_WANTS}+="aim-os-hardware-converger.service"\n', mode=0o644)
    subprocess.run(['systemctl','daemon-reload'],check=False)
    subprocess.run(['systemctl','enable','--now','aim-os-hardware-converger.timer'],check=False)
    if shutil.which('udevadm'):
        subprocess.run(['udevadm','control','--reload-rules'],check=False)
    # System package metadata is refreshed automatically, but package installation
    # and reboots always remain explicit administrator actions in Control Center.
    update_service=Path('/etc/systemd/system/aim-os-system-update-check.service')
    _atomic_text(update_service,
        '[Unit]\nDescription=AIM OS System Update Availability Check\nAfter=network-online.target aim-os-privileged-broker.service\nWants=network-online.target aim-os-privileged-broker.service\n\n'
        '[Service]\nType=oneshot\nUser=root\nGroup=root\nExecStart=/usr/local/sbin/aim-os-node-helper-v05 system updates-check\n'
        'Nice=10\nIOSchedulingClass=idle\nCPUWeight=10\nIOWeight=10\nTimeoutStartSec=1800\nPrivateTmp=true\n\n', mode=0o644)
    update_timer=Path('/etc/systemd/system/aim-os-system-update-check.timer')
    _atomic_text(update_timer,
        '[Unit]\nDescription=AIM OS Automatic System Update Check Timer\n\n'
        '[Timer]\nOnBootSec=5min\nOnUnitInactiveSec=6h\nRandomizedDelaySec=30min\nAccuracySec=5min\nPersistent=true\nUnit=aim-os-system-update-check.service\n\n'
        '[Install]\nWantedBy=timers.target\n', mode=0o644)
    subprocess.run(['systemctl','daemon-reload'],check=False)
    subprocess.run(['systemctl','enable','--now','aim-os-system-update-check.timer'],check=False)
    # 0.8 patches both entry points on every unit so role conversion is transactional
    # and never requires reinstalling AIM Mesh after the appliance changes role.
    backup_stamp=int(time.time())
    bc=patch_python(pkg/'coordinator.py','from .topology_monitor import TopologyMonitor','from .control_plane_v05 import install_control_plane_v05  # AIM_OS_V05_EXTENSION','    app.state.storage_intelligence=None','    install_control_plane_v05(app)  # AIM_OS_V05_EXTENSION',backup_stamp)
    ba=patch_python(pkg/'agent.py','from .diagnostics import agent_diagnostics','from .node_control_v05 import install_node_control_v05  # AIM_OS_V05_EXTENSION','    app.state.backends = backends','    install_node_control_v05(app)  # AIM_OS_V05_EXTENSION',backup_stamp)
    for native_name in ('agent.py','fabric_bootstrap.py'):
        native=pkg/native_name;text=native.read_text()
        if 'AIM_OS_V59_COORDINATOR_TLS' not in text:
            text='from .role_policy_v59 import coordinator_verify  # AIM_OS_V59_COORDINATOR_TLS\n'+text if not text.startswith('from __future__') else text.replace('from __future__ import annotations','from __future__ import annotations\nfrom .role_policy_v59 import coordinator_verify  # AIM_OS_V59_COORDINATOR_TLS',1)
            text=text.replace('httpx.AsyncClient(timeout=', 'httpx.AsyncClient(verify=coordinator_verify(), timeout=')
            text=text.replace('httpx.Client(timeout=', 'httpx.Client(verify=coordinator_verify(), timeout=')
            _atomic_text(native,text,preserve_from=native)
    validate_import('aim_mesh.tool_call_guard_v23')
    validate_import('aim_mesh.audio_bridge_v21')
    validate_import('aim_mesh.bootstrap_guard_v64');
    validate_import('aim_mesh.privileged_client_v14'); validate_import('aim_mesh.control_plane_v05'); validate_import('aim_mesh.central_services_v05'); validate_import('aim_mesh.cluster_fabric_v06'); validate_import('aim_mesh.commercial_fabric_v08'); validate_import('aim_mesh.node_control_v05')
    if bc: print(f'COORDINATOR_BACKUP={bc}')
    if ba: print(f'WORKER_BACKUP={ba}')
    print(f'AIM_OS_V081_COMMERCIAL_FABRIC_PATCH_OK role={a.role} package={pkg}')
if __name__=='__main__': main()
