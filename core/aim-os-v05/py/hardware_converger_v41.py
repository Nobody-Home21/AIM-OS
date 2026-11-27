#!/usr/bin/env python3
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

SCHEMA = 'aim-hardware-enablement-v41'
STATE_ROOT = Path(os.getenv('AIM_HARDWARE_STATE_DIR') or '/var/lib/aim-os/hardware')
PACK_ROOT = Path(os.getenv('AIM_HARDWARE_PACK_ROOT') or '/var/lib/aim-os/hardware-packs')
PACK_INBOX = PACK_ROOT / 'inbox'
PACK_CACHE = Path(os.getenv('AIM_HARDWARE_PACK_CACHE') or '/var/cache/aim-os/hardware-packs')
PACK_INDEX = PACK_CACHE / 'index-v01.json'
CATALOG_PATH = Path(os.getenv('AIM_HARDWARE_CATALOG') or '/usr/local/share/aim-os/hardware-enablement-catalog-v01.json')
TRUST_KEY = Path(os.getenv('AIM_HARDWARE_PACK_TRUST_KEY') or '/etc/aim-os/hardware-pack-trust.pem')
INVENTORY_PATH = STATE_ROOT / 'inventory-v01.json'
DESIRED_PATH = STATE_ROOT / 'desired-v01.json'
CONVERGENCE_PATH = STATE_ROOT / 'convergence-v01.json'
RECEIPT_ROOT = STATE_ROOT / 'receipts'
PAUSE_PATH = STATE_ROOT / 'paused'
LOCK_PATH = Path('/run/aim-os/hardware-converger.lock')
WORKER_LLAMA_ROOT = Path('/opt/aim-os/compute/llama.cpp')
SOLO_LLAMA_ROOT = Path('/opt/llama.cpp')
HELPER = '/usr/local/sbin/aim-os-node-helper-v05'
AIM_ENV = Path('/etc/aim-mesh/aim.env')

GPU_VENDORS = {'10de': 'nvidia', '1002': 'amd', '8086': 'intel'}
NETWORK_CLASSES = ('0200', '0280')
STORAGE_CLASSES = ('0100', '0106', '0107', '0108')


def now() -> float:
    return time.time()


def atomic_json(path: Path, data: Any, mode: int = 0o640) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, raw = tempfile.mkstemp(prefix='.' + path.name + '.', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
            json.dump(data, stream, indent=2, sort_keys=True)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(raw, mode)
        if os.geteuid() == 0:
            try: shutil.chown(raw, user='root', group='aimmesh')
            except Exception: pass
        os.replace(raw, path)
    finally:
        try: os.unlink(raw)
        except FileNotFoundError: pass


def read_json(path: Path, default: Any) -> Any:
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        return value
    except Exception:
        return default


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        while True:
            block = stream.read(1024 * 1024)
            if not block: break
            digest.update(block)
    return digest.hexdigest()


def run(args: list[str], timeout: int = 20, check: bool = False, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    merged = os.environ.copy()
    merged.update({'DEBIAN_FRONTEND': 'noninteractive', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8'})
    if env:
        merged.update(env)
    command = list(args)
    if os.geteuid() == 0 and shutil.which('ionice') and command and command[0] not in {'ionice', 'nice'}:
        command = ['ionice', '-c3', 'nice', '-n', '10', *command]
    proc = subprocess.run(command, capture_output=True, text=True, timeout=timeout, env=merged)
    if check and proc.returncode != 0:
        raise RuntimeError((proc.stdout + proc.stderr)[-4000:] or f'command failed: {args[0]}')
    return proc


def command(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for root in ('/opt/rocm/bin', '/opt/intel/oneapi/compiler/latest/bin', '/usr/local/cuda/bin'):
        p = Path(root) / name
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


def os_release() -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        for line in Path('/etc/os-release').read_text(encoding='utf-8').splitlines():
            if '=' in line:
                k, v = line.split('=', 1)
                out[k] = v.strip().strip('"')
    except Exception:
        pass
    return out


def _aim_env_value(key: str) -> str:
    try:
        for line in AIM_ENV.read_text(encoding='utf-8').splitlines():
            if line.startswith(key + '='):
                return line.split('=', 1)[1].strip()
    except Exception:
        pass
    return str(os.getenv(key) or '').strip()


def role() -> str:
    return _aim_env_value('AIM_OS_ROLE').lower()


def aim_mode() -> str:
    return (_aim_env_value('AIM_OS_MODE') or ('cluster' if role() == 'worker' else ('solo' if role() == 'coordinator' else ''))).lower()


def managed_llama_root() -> Path:
    return WORKER_LLAMA_ROOT if role() == 'worker' else SOLO_LLAMA_ROOT


def mem_total() -> int:
    try:
        for line in Path('/proc/meminfo').read_text(encoding='utf-8').splitlines():
            if line.startswith('MemTotal:'):
                return int(line.split()[1]) * 1024
    except Exception:
        pass
    return 0


def cpu_inventory() -> dict[str, Any]:
    vendor = model = ''
    flags: set[str] = set()
    microcodes: set[str] = set()
    physical_ids: set[str] = set()
    cores: set[tuple[str, str]] = set()
    current: dict[str, str] = {}
    try:
        for raw in Path('/proc/cpuinfo').read_text(encoding='utf-8', errors='replace').splitlines() + ['']:
            line = raw.strip()
            if not line:
                if current:
                    vendor = vendor or current.get('vendor_id', current.get('CPU implementer', ''))
                    model = model or current.get('model name', current.get('Processor', ''))
                    flags.update((current.get('flags') or current.get('Features') or '').split())
                    if current.get('microcode'):
                        microcodes.add(current['microcode'])
                    phys = current.get('physical id', '0')
                    core = current.get('core id', current.get('processor', '0'))
                    physical_ids.add(phys); cores.add((phys, core))
                    current = {}
                continue
            if ':' in raw:
                k, v = raw.split(':', 1); current[k.strip()] = v.strip()
    except Exception:
        pass
    return {
        'vendor': vendor, 'model': model, 'architecture': platform.machine(),
        'logical_cores': os.cpu_count() or 0, 'physical_packages': max(1, len(physical_ids)) if vendor else 0,
        'physical_cores': len(cores), 'flags': sorted(flags), 'microcode_revisions': sorted(microcodes), 'virtualized': 'hypervisor' in flags,
        'features': {k: k in flags for k in ('avx', 'avx2', 'avx512f', 'amx_tile', 'aes', 'fma')},
    }


def secure_boot_state() -> dict[str, Any]:
    mokutil = command('mokutil')
    if mokutil:
        try:
            p = run([mokutil, '--sb-state'], timeout=5)
            text = (p.stdout + p.stderr).strip()
            enabled = 'enabled' in text.lower() and 'disabled' not in text.lower()
            return {'known': p.returncode == 0, 'enabled': enabled if p.returncode == 0 else None, 'source': 'mokutil', 'detail': text[:500]}
        except Exception:
            pass
    efi = Path('/sys/firmware/efi/efivars')
    if efi.exists():
        hits = list(efi.glob('SecureBoot-*'))
        if hits:
            try:
                raw = hits[0].read_bytes()
                return {'known': True, 'enabled': bool(raw[-1]) if raw else None, 'source': 'efivarfs'}
            except Exception:
                pass
    return {'known': False, 'enabled': None, 'source': 'unavailable'}


def _pci_sysfs() -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    root = Path('/sys/bus/pci/devices')
    if not root.is_dir():
        return result
    for dev in sorted(root.iterdir()):
        try:
            vendor = (dev / 'vendor').read_text().strip().replace('0x', '').lower()
            device = (dev / 'device').read_text().strip().replace('0x', '').lower()
            class_code = (dev / 'class').read_text().strip().replace('0x', '').lower()
            subsys_vendor = (dev / 'subsystem_vendor').read_text().strip().replace('0x', '').lower() if (dev / 'subsystem_vendor').exists() else ''
            subsys_device = (dev / 'subsystem_device').read_text().strip().replace('0x', '').lower() if (dev / 'subsystem_device').exists() else ''
            drv = ''
            if (dev / 'driver').is_symlink():
                drv = (dev / 'driver').resolve().name
            iommu_group = ''
            if (dev / 'iommu_group').is_symlink():
                try: iommu_group = (dev / 'iommu_group').resolve().name
                except Exception: pass
            try: modalias = (dev / 'modalias').read_text(encoding='utf-8', errors='replace').strip()
            except Exception: modalias = ''
            result.append({'address': dev.name, 'vendor_id': vendor, 'device_id': device, 'class': class_code,
                           'subsystem_vendor_id': subsys_vendor, 'subsystem_device_id': subsys_device, 'kernel_driver': drv,
                           'iommu_group': iommu_group, 'modalias': modalias})
        except Exception:
            continue
    return result


def pci_inventory() -> list[dict[str, Any]]:
    items = _pci_sysfs()
    names: dict[str, str] = {}
    lspci = command('lspci')
    if lspci:
        try:
            p = run([lspci, '-Dnn'], timeout=10)
            for line in p.stdout.splitlines():
                if ' ' not in line: continue
                addr, desc = line.split(' ', 1); names[addr] = desc.strip()
        except Exception:
            pass
    for item in items:
        item['description'] = names.get(item['address'], '')
        vendor = item.get('vendor_id', '')
        cls = item.get('class', '')[:4]
        if vendor in GPU_VENDORS and cls in {'0300', '0302', '0380'}:
            item['kind'] = 'gpu'; item['gpu_vendor'] = GPU_VENDORS[vendor]
        elif cls.startswith('12') or any(tag in str(item['description']).lower() for tag in ('neural processor', 'npu', 'ai accelerator')):
            item['kind'] = 'accelerator'
        elif cls in NETWORK_CLASSES:
            item['kind'] = 'network'
        elif cls in STORAGE_CLASSES:
            item['kind'] = 'storage'
        else:
            item['kind'] = 'other'
        if item.get('kind') in {'gpu', 'accelerator', 'network', 'storage'} and item.get('modalias') and command('modprobe'):
            try:
                probe = run(['modprobe', '-R', str(item['modalias'])], timeout=5)
                item['candidate_modules'] = [x.strip() for x in probe.stdout.splitlines() if x.strip()][:16] if probe.returncode == 0 else []
            except Exception:
                item['candidate_modules'] = []
    return items


def _drm_memory_for_pci(address: str) -> tuple[int, int]:
    total = used = 0
    drm = Path('/sys/bus/pci/devices') / address / 'drm'
    if not drm.is_dir(): return total, used
    for card in drm.glob('card*'):
        dev = card / 'device'
        for name, target in (('mem_info_vram_total', 'total'), ('mem_info_vram_used', 'used')):
            p = dev / name
            if p.is_file():
                try:
                    value = int(p.read_text().strip())
                    if target == 'total': total = max(total, value)
                    else: used = max(used, value)
                except Exception: pass
    return total, used


def _normalize_pci_address(value: str) -> str:
    raw = str(value or '').strip().lower()
    # nvidia-smi commonly emits an 8-hex-digit PCI domain while sysfs uses four.
    m = re.match(r'^(?:0x)?([0-9a-f]{4,8}):([0-9a-f]{2}):([0-9a-f]{2})\.([0-7])$', raw)
    if not m:
        return raw
    return f'{int(m.group(1),16) & 0xffff:04x}:{m.group(2)}:{m.group(3)}.{m.group(4)}'


def gpu_runtime_inventory(pci: list[dict[str, Any]]) -> list[dict[str, Any]]:
    gpus: list[dict[str, Any]] = []
    nvidia_rows: dict[str, list[str]] = {}
    nvidia = command('nvidia-smi')
    if nvidia:
        queries = [
            'pci.bus_id,name,driver_version,memory.total,memory.used,compute_cap',
            'pci.bus_id,name,driver_version,memory.total,memory.used',
        ]
        for query in queries:
            try:
                p = run([nvidia, f'--query-gpu={query}', '--format=csv,noheader,nounits'], timeout=8)
                if p.returncode == 0:
                    for line in p.stdout.splitlines():
                        if not line.strip(): continue
                        cols = [x.strip() for x in line.split(',')]
                        if len(cols) >= 5:
                            nvidia_rows[_normalize_pci_address(cols[0])] = cols
                    if nvidia_rows: break
            except Exception:
                pass
    for dev in [x for x in pci if x.get('kind') == 'gpu']:
        vendor = str(dev.get('gpu_vendor') or '')
        total, used = _drm_memory_for_pci(str(dev.get('address') or ''))
        row: dict[str, Any] = {**dev, 'memory_total_bytes': total, 'memory_used_bytes': used, 'driver_ready': bool(dev.get('kernel_driver'))}
        if vendor == 'nvidia':
            matching = nvidia_rows.get(_normalize_pci_address(str(dev.get('address') or '')))
            if matching and len(matching) >= 5:
                try: total = int(float(matching[3])) * 1024 * 1024
                except Exception: pass
                try: used = int(float(matching[4])) * 1024 * 1024
                except Exception: pass
                row.update({'name': matching[1], 'driver_version': matching[2], 'memory_total_bytes': total, 'memory_used_bytes': used,
                            'compute_capability': matching[5] if len(matching) >= 6 else None, 'vendor_probe': 'nvidia-smi', 'driver_ready': True})
            row['cuda_toolkit'] = bool(command('nvcc'))
        elif vendor == 'amd':
            row['rocm_runtime'] = bool(command('rocminfo') or command('amd-smi') or command('rocm-smi'))
            row['hip_toolchain'] = bool(command('hipcc'))
            row['vulkan_runtime'] = bool(command('vulkaninfo'))
            row['driver_ready'] = str(dev.get('kernel_driver') or '') in {'amdgpu'}
        elif vendor == 'intel':
            row['sycl_runtime'] = bool(command('sycl-ls') or command('icpx'))
            row['vulkan_runtime'] = bool(command('vulkaninfo'))
            row['driver_ready'] = str(dev.get('kernel_driver') or '') in {'i915', 'xe'}
            if not total:
                # Integrated GPUs borrow system RAM. Advertise a conservative scheduling
                # aperture instead of claiming the whole host memory as VRAM.
                total = min(int(mem_total() * 0.25), 8 * 1024**3)
                row['memory_total_bytes'] = total
                row['shared_memory'] = True
        gpus.append(row)
    return gpus

def usb_inventory() -> list[dict[str, Any]]:
    """Enumerate USB devices directly from sysfs; no network/tools are required."""
    out: list[dict[str, Any]] = []
    root = Path('/sys/bus/usb/devices')
    if not root.is_dir():
        return out
    for dev in sorted(root.iterdir()):
        vid = dev / 'idVendor'; pid = dev / 'idProduct'
        if not vid.is_file() or not pid.is_file():
            continue
        def txt(name: str) -> str:
            try: return (dev / name).read_text(encoding='utf-8', errors='replace').strip()
            except Exception: return ''
        drv = ''
        try:
            if (dev / 'driver').is_symlink(): drv = (dev / 'driver').resolve().name
        except Exception: pass
        out.append({'sysfs': dev.name, 'vendor_id': txt('idVendor').lower(), 'product_id': txt('idProduct').lower(),
                    'manufacturer': txt('manufacturer'), 'product': txt('product'), 'serial': txt('serial'),
                    'device_class': txt('bDeviceClass'), 'kernel_driver': drv})
    return out


def driver_gaps(pci: list[dict[str, Any]]) -> list[dict[str, Any]]:
    gaps = []
    for dev in pci:
        kind = str(dev.get('kind') or '')
        if kind not in {'gpu', 'accelerator', 'network', 'storage'} or dev.get('kernel_driver'):
            continue
        gaps.append({'address': dev.get('address'), 'kind': kind, 'vendor_id': dev.get('vendor_id'),
                     'device_id': dev.get('device_id'), 'description': dev.get('description') or '',
                     'reason': 'no-kernel-driver-bound'})
    return gaps


def firmware_failures() -> list[str]:
    journalctl = command('journalctl')
    if not journalctl:
        return []
    try:
        p = run([journalctl, '-k', '-b', '--no-pager', '-n', '600'], timeout=12)
        hits = []
        for line in p.stdout.splitlines():
            low = line.lower()
            if 'firmware' in low and any(x in low for x in ('failed', 'missing', 'not found', 'error', 'direct firmware load')):
                hits.append(line[-1000:])
        return hits[-80:]
    except Exception:
        return []


def network_devices(pci: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for dev in pci:
        if dev.get('kind') != 'network': continue
        item = dict(dev)
        iface_names = []
        p = Path('/sys/bus/pci/devices') / str(dev.get('address')) / 'net'
        if p.is_dir(): iface_names = [x.name for x in p.iterdir()]
        item['interfaces'] = iface_names
        out.append(item)
    return out


def storage_devices(pci: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [dict(x) for x in pci if x.get('kind') == 'storage']


def dmi_inventory() -> dict[str, str]:
    root = Path('/sys/class/dmi/id')
    fields = ('sys_vendor', 'product_name', 'product_version', 'product_uuid', 'board_vendor', 'board_name', 'board_version',
              'bios_vendor', 'bios_version', 'bios_date', 'chassis_type')
    out: dict[str, str] = {}
    for name in fields:
        try:
            p = root / name
            if p.is_file(): out[name] = p.read_text(encoding='utf-8', errors='replace').strip()[:512]
        except Exception: pass
    return out


def network_interface_inventory() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    root = Path('/sys/class/net')
    if not root.is_dir(): return out
    for iface in sorted(root.iterdir()):
        name = iface.name
        def text(rel: str) -> str:
            try: return (iface / rel).read_text(encoding='utf-8', errors='replace').strip()
            except Exception: return ''
        driver = ''
        try:
            if (iface/'device'/'driver').is_symlink(): driver = (iface/'device'/'driver').resolve().name
        except Exception: pass
        speed = None
        try:
            raw = text('speed'); value = int(raw)
            if value >= 0: speed = value
        except Exception: pass
        out.append({'name': name, 'operstate': text('operstate'), 'address': text('address'), 'mtu': int(text('mtu') or 0),
                    'speed_mbps': speed, 'driver': driver, 'wireless': (iface/'wireless').exists(),
                    'device_path': str((iface/'device').resolve()) if (iface/'device').exists() else ''})
    return out


def block_device_inventory() -> list[dict[str, Any]]:
    lsblk = command('lsblk')
    if lsblk:
        try:
            proc = run([lsblk, '-J', '-b', '-o', 'NAME,TYPE,SIZE,ROTA,MODEL,TRAN,FSTYPE,MOUNTPOINT,PKNAME'], timeout=10)
            parsed = json.loads(proc.stdout) if proc.returncode == 0 else {}
            if isinstance(parsed, dict) and isinstance(parsed.get('blockdevices'), list):
                return parsed['blockdevices']
        except Exception: pass
    out: list[dict[str, Any]] = []
    root = Path('/sys/block')
    if not root.is_dir(): return out
    for dev in sorted(root.iterdir()):
        try:
            sectors = int((dev/'size').read_text().strip()); logical = int((dev/'queue'/'logical_block_size').read_text().strip())
            rota = (dev/'queue'/'rotational').read_text().strip() == '1'
            model = (dev/'device'/'model').read_text(encoding='utf-8', errors='replace').strip() if (dev/'device'/'model').is_file() else ''
            out.append({'name': dev.name, 'type': 'disk', 'size': sectors * logical, 'rota': rota, 'model': model})
        except Exception: continue
    return out


def _installed_package_version(name: str) -> str:
    if command('dpkg-query'):
        try:
            p = run(['dpkg-query', '-W', '-f=${db:Status-Abbrev} ${Version}', name], timeout=5)
            if p.returncode == 0 and p.stdout.startswith('ii '): return p.stdout[3:].strip()
        except Exception: pass
    if command('rpm'):
        try:
            p = run(['rpm', '-q', '--qf', '%{VERSION}-%{RELEASE}', name], timeout=5)
            if p.returncode == 0: return p.stdout.strip()
        except Exception: pass
    return ''


def microcode_inventory(cpu: dict[str, Any]) -> dict[str, Any]:
    vendor = str(cpu.get('vendor') or '').lower(); virtualized = bool(cpu.get('virtualized'))
    candidates: list[str] = []
    if 'intel' in vendor or 'genuineintel' in vendor:
        candidates = ['intel-microcode', 'microcode_ctl']
    elif 'amd' in vendor or 'authenticamd' in vendor:
        candidates = ['amd64-microcode', 'microcode_ctl']
    installed = [{'package': p, 'version': v} for p in candidates if (v := _installed_package_version(p))]
    return {'vendor': cpu.get('vendor'), 'loaded_revisions': cpu.get('microcode_revisions') or [], 'virtualized': virtualized,
            'package_candidates': candidates, 'installed_packages': installed, 'remediation_applicable': bool(candidates and not virtualized)}


def scan_inventory() -> dict[str, Any]:
    release = os_release(); cpu = cpu_inventory(); pci = pci_inventory(); gpus = gpu_runtime_inventory(pci)
    inventory = {
        'schema': SCHEMA, 'inventory_version': 1, 'scanned_at': now(), 'offline_capable_scan': True,
        'host': {'hostname': socket.gethostname(), 'kernel': platform.release(), 'architecture': platform.machine(), 'role': role(),
                 'os': {'id': release.get('ID', ''), 'version_id': release.get('VERSION_ID', ''), 'id_like': release.get('ID_LIKE', ''), 'pretty_name': release.get('PRETTY_NAME', '')},
                 'secure_boot': secure_boot_state(), 'memory_total_bytes': mem_total(), 'dmi': dmi_inventory()},
        'cpu': cpu, 'microcode': microcode_inventory(cpu), 'pci': pci, 'gpus': gpus,
        'network_devices': network_devices(pci), 'network_interfaces': network_interface_inventory(),
        'storage_devices': storage_devices(pci), 'block_devices': block_device_inventory(), 'usb_devices': usb_inventory(),
        'processing_accelerators': [dict(x) for x in pci if x.get('kind') == 'accelerator'],
        'driver_gaps': driver_gaps(pci), 'firmware_failures': firmware_failures(),
    }
    fp_basis = {'cpu_vendor': inventory['cpu'].get('vendor'), 'cpu_model': inventory['cpu'].get('model'),
                'pci': [(x.get('address'),x.get('vendor_id'),x.get('device_id'),x.get('subsystem_vendor_id'),x.get('subsystem_device_id')) for x in pci]}
    inventory['hardware_fingerprint'] = hashlib.sha256(json.dumps(fp_basis,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    atomic_json(INVENTORY_PATH, inventory)
    return inventory


def package_manager() -> str:
    if command('apt-get') and command('dpkg-query'): return 'apt'
    if command('dnf') and command('rpm'): return 'dnf'
    return 'unsupported'


def package_installed(name: str, manager: str) -> bool:
    if manager == 'apt':
        p = run(['dpkg-query', '-W', '-f=${db:Status-Abbrev}', name], timeout=8)
        return p.returncode == 0 and p.stdout.startswith('ii')
    if manager == 'dnf':
        return run(['rpm', '-q', name], timeout=8).returncode == 0
    return False


def package_available(name: str, manager: str) -> bool:
    if manager == 'apt':
        p = run(['apt-cache', 'policy', name], timeout=12)
        return p.returncode == 0 and bool(re.search(r'^\s*Candidate:\s*(?!\(none\))\S+', p.stdout, re.M))
    if manager == 'dnf':
        return run(['dnf', '-q', '--cacheonly', 'list', '--available', name], timeout=20).returncode == 0 or package_installed(name, manager)
    return False


def first_available(names: list[str], manager: str) -> str | None:
    for name in names:
        if package_installed(name, manager) or package_available(name, manager):
            return name
    return None


def first_resolvable(names: list[str], manager: str, pack_index: dict[str, str] | None = None) -> str | None:
    pack_index = pack_index or {}
    for name in names:
        if package_installed(name, manager) or package_available(name, manager):
            return name
        if name in pack_index:
            return pack_index[name]
    return None


def _ubuntu_recommended_nvidia() -> str | None:
    tool = command('ubuntu-drivers')
    if not tool: return None
    try:
        p = run([tool, 'devices'], timeout=30)
        for line in p.stdout.splitlines():
            if 'recommended' in line:
                m = re.search(r'\b(nvidia-driver-[0-9]+(?:-server)?)\b', line)
                if m: return m.group(1)
    except Exception: pass
    return None


def resolve_desired(inventory: dict[str, Any], pack_index: dict[str, str] | None = None) -> dict[str, Any]:
    manager = package_manager(); release = inventory.get('host', {}).get('os', {}); os_id = str(release.get('id') or '')
    cpu_vendor = str(inventory.get('cpu', {}).get('vendor') or '').lower()
    virtualized = bool(inventory.get('cpu', {}).get('virtualized'))
    packages: list[dict[str, str]] = []
    def want(group: str, candidates: list[str], reason: str, required: bool = False) -> None:
        name = first_resolvable(candidates, manager, pack_index)
        packages.append({'group': group, 'name': name or '', 'candidates': ','.join(candidates), 'reason': reason,
                         'required': 'yes' if required else 'no', 'resolution': 'available' if name else 'repository-missing'})

    if manager == 'apt':
        for name in ('pciutils', 'usbutils', 'dmidecode', 'ethtool', 'mokutil'):
            want('inventory', [name], 'hardware discovery support')
        if not virtualized and ('intel' in cpu_vendor or 'genuineintel' in cpu_vendor):
            want('microcode', ['intel-microcode'], 'Intel CPU microcode', required=True)
        elif not virtualized and ('amd' in cpu_vendor or 'authenticamd' in cpu_vendor):
            want('microcode', ['amd64-microcode'], 'AMD CPU microcode', required=True)
        # Ubuntu carries linux-firmware; Debian may split free/non-free firmware.
        want('firmware', ['linux-firmware', 'firmware-linux', 'firmware-linux-nonfree'], 'kernel device firmware', required=bool(inventory.get('firmware_failures')))
    elif manager == 'dnf':
        for name in ('pciutils', 'usbutils', 'dmidecode', 'ethtool', 'mokutil'):
            want('inventory', [name], 'hardware discovery support')
        if not virtualized and ('intel' in cpu_vendor or 'genuineintel' in cpu_vendor):
            want('microcode', ['microcode_ctl'], 'CPU microcode', required=True)
        elif not virtualized and ('amd' in cpu_vendor or 'authenticamd' in cpu_vendor):
            want('microcode', ['microcode_ctl'], 'CPU microcode', required=True)
        want('firmware', ['linux-firmware'], 'kernel device firmware', required=bool(inventory.get('firmware_failures')))

    # Common distribution kernel-extra modules cover many NIC/storage devices that
    # are not in a minimal image.  AIM does not guess third-party drivers from PCI
    # IDs; it installs only the distro's kernel-matched module bundle when a
    # network/storage controller is unbound and reports anything still unresolved.
    nongpu_gaps = [x for x in (inventory.get('driver_gaps') or []) if x.get('kind') in {'network','storage','accelerator'}]
    if nongpu_gaps:
        if manager == 'apt':
            want('kernel-modules', [f'linux-modules-extra-{platform.release()}', 'linux-modules-extra-generic'],
                 'distribution kernel modules for unbound network/storage/accelerator hardware', required=True)
        elif manager == 'dnf':
            want('kernel-modules', [f'kernel-modules-extra-{platform.release()}', 'kernel-modules-extra'],
                 'distribution kernel modules for unbound network/storage/accelerator hardware', required=True)


    accelerators: list[dict[str, Any]] = []
    execution_role = role() == 'worker' or (role() == 'coordinator' and aim_mode() == 'solo')
    if execution_role and (inventory.get('gpus') or []):
        if manager == 'apt':
            for candidates, reason in [(['git'], 'llama.cpp source management'), (['cmake'], 'llama.cpp accelerator build'),
                                       (['build-essential'], 'native accelerator build toolchain')]:
                want('compute-build', candidates, reason, required=True)
        elif manager == 'dnf':
            for candidates, reason in [(['git'], 'llama.cpp source management'), (['cmake'], 'llama.cpp accelerator build'),
                                       (['gcc'], 'native accelerator compiler'), (['gcc-c++'], 'native accelerator C++ compiler'),
                                       (['make'], 'native accelerator build tool')]:
                want('compute-build', candidates, reason, required=True)
    for gpu in inventory.get('gpus') or []:
        vendor = str(gpu.get('gpu_vendor') or '')
        acc: dict[str, Any] = {'address': gpu.get('address'), 'vendor': vendor, 'device_id': gpu.get('device_id'), 'driver': '',
                               'runtime_packages': [], 'preferred_backend': 'cpu', 'fallback_backend': 'cpu'}
        if vendor == 'nvidia':
            recommended = _ubuntu_recommended_nvidia() if os_id == 'ubuntu' and manager == 'apt' else None
            # Debian's nvidia-driver metapackage requires an Xorg server. AIM's
            # compute appliance uses the kernel module and explicit userspace
            # components instead, including the Vulkan fallback ICD.
            headless_debian = manager == 'apt' and os_id == 'debian'
            driver_candidates = (['nvidia-kernel-dkms', 'nvidia-open-kernel-dkms'] if headless_debian else
                                 ([recommended] if recommended else []) + (['nvidia-driver'] if manager == 'apt' else ['akmod-nvidia', 'xorg-x11-drv-nvidia']))
            driver = first_resolvable([x for x in driver_candidates if x], manager, pack_index)
            toolkit = first_resolvable(['nvidia-cuda-toolkit', 'cuda-toolkit'] if manager == 'apt' else ['cuda-toolkit'], manager, pack_index)
            runtime = [toolkit] if toolkit else []
            if headless_debian:
                for name in ('libcuda1', 'nvidia-vulkan-icd', 'nvidia-smi'):
                    resolved = first_resolvable([name], manager, pack_index)
                    if resolved:
                        runtime.append(resolved)
                    if execution_role:
                        packages.append({'group': 'gpu-runtime', 'name': resolved or '', 'candidates': name,
                                         'reason': 'headless NVIDIA compute userspace', 'required': 'yes',
                                         'resolution': 'available' if resolved else 'repository-missing'})
            acc.update({'driver': driver or '', 'runtime_packages': runtime, 'preferred_backend': 'cuda', 'fallback_backend': 'vulkan'})
            packages.append({'group': 'gpu-driver', 'name': driver or '', 'candidates': ','.join(driver_candidates), 'reason': 'NVIDIA kernel/userspace driver', 'required': 'yes', 'resolution': 'available' if driver else 'repository-missing'})
            kernel_headers = first_resolvable([f'linux-headers-{platform.release()}', 'linux-headers-generic'] if manager == 'apt' else [f'kernel-devel-{platform.release()}', 'kernel-devel'], manager, pack_index)
            packages.append({'group':'kernel-devel','name':kernel_headers or '','candidates':f'headers-for-{platform.release()}','reason':'GPU kernel module build prerequisites','required':'yes','resolution':'available' if kernel_headers else 'repository-missing'})
            if execution_role:
                if toolkit:
                    packages.append({'group': 'gpu-toolchain', 'name': toolkit, 'candidates': toolkit, 'reason': 'llama.cpp CUDA build toolchain', 'required': 'yes', 'resolution': 'available'})
                else:
                    packages.append({'group': 'gpu-toolchain', 'name': '', 'candidates': 'nvidia-cuda-toolkit,cuda-toolkit', 'reason': 'llama.cpp CUDA build toolchain', 'required': 'yes', 'resolution': 'repository-missing'})
            else:
                acc.update({'runtime_packages': [], 'preferred_backend': 'cpu', 'fallback_backend': 'cpu'})
        elif vendor == 'amd':
            if not execution_role:
                accelerators.append(acc)
                continue
            if manager == 'apt':
                hip = first_resolvable(['rocm-hip-sdk', 'rocm-hip-runtime-devel', 'hipcc'], manager, pack_index)
                vulkan = [x for x in [first_resolvable(['libvulkan-dev'], manager, pack_index), first_resolvable(['glslc', 'glslang-tools'], manager, pack_index), first_resolvable(['mesa-vulkan-drivers'], manager, pack_index), first_resolvable(['vulkan-tools'], manager, pack_index)] if x]
            else:
                hip = first_resolvable(['rocm-hip-devel', 'rocm-hip-runtime-devel'], manager, pack_index)
                vulkan = [x for x in [first_resolvable(['vulkan-loader-devel'], manager, pack_index), first_resolvable(['glslc', 'glslang'], manager, pack_index), first_resolvable(['mesa-vulkan-drivers'], manager, pack_index), first_resolvable(['vulkan-tools'], manager, pack_index)] if x]
            if hip:
                packages.append({'group': 'gpu-toolchain', 'name': hip, 'candidates': hip, 'reason': 'ROCm/HIP runtime and compiler', 'required': 'yes', 'resolution': 'available'})
                acc.update({'runtime_packages': [hip], 'preferred_backend': 'hip', 'fallback_backend': 'vulkan'})
            else:
                for p in vulkan:
                    packages.append({'group': 'gpu-toolchain', 'name': p, 'candidates': p, 'reason': 'AMD Vulkan compute fallback', 'required': 'yes', 'resolution': 'available'})
                acc.update({'runtime_packages': vulkan, 'preferred_backend': 'vulkan' if vulkan else 'cpu', 'fallback_backend': 'cpu'})
                if not vulkan:
                    packages.append({'group':'gpu-toolchain','name':'','candidates':'ROCm/HIP or Vulkan','reason':'AMD accelerated llama.cpp backend','required':'yes','resolution':'repository-missing'})
        elif vendor == 'intel':
            if not execution_role:
                accelerators.append(acc)
                continue
            if manager == 'apt':
                sycl = first_resolvable(['intel-oneapi-compiler-dpcpp-cpp', 'intel-oneapi-runtime-dpcpp-cpp'], manager, pack_index)
                vulkan = [x for x in [first_resolvable(['intel-opencl-icd'], manager, pack_index), first_resolvable(['intel-level-zero-gpu'], manager, pack_index), first_resolvable(['libvulkan-dev'], manager, pack_index),first_resolvable(['glslc','glslang-tools'],manager,pack_index), first_resolvable(['mesa-vulkan-drivers'], manager, pack_index), first_resolvable(['vulkan-tools'], manager, pack_index)] if x]
            else:
                sycl = first_resolvable(['intel-oneapi-compiler-dpcpp-cpp'], manager, pack_index)
                vulkan = [x for x in [first_resolvable(['intel-compute-runtime'], manager, pack_index), first_resolvable(['level-zero'], manager, pack_index), first_resolvable(['vulkan-loader-devel'], manager, pack_index), first_resolvable(['mesa-vulkan-drivers'], manager, pack_index), first_resolvable(['vulkan-tools'], manager, pack_index)] if x]
            if sycl:
                packages.append({'group': 'gpu-toolchain', 'name': sycl, 'candidates': sycl, 'reason': 'Intel SYCL toolchain', 'required': 'yes', 'resolution': 'available'})
                acc.update({'runtime_packages': [sycl] + vulkan, 'preferred_backend': 'sycl', 'fallback_backend': 'vulkan'})
            else:
                for p in vulkan:
                    packages.append({'group': 'gpu-toolchain', 'name': p, 'candidates': p, 'reason': 'Intel Vulkan/Level Zero compute runtime', 'required': 'yes', 'resolution': 'available'})
                acc.update({'runtime_packages': vulkan, 'preferred_backend': 'vulkan' if vulkan else 'cpu', 'fallback_backend': 'cpu'})
                if not vulkan:
                    packages.append({'group':'gpu-toolchain','name':'','candidates':'oneAPI/SYCL or Vulkan/Level Zero','reason':'Intel accelerated llama.cpp backend','required':'yes','resolution':'repository-missing'})
        accelerators.append(acc)

    dedup: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for p in packages:
        key = (p.get('group', ''), p.get('name', ''), p.get('candidates', ''))
        if key not in seen:
            seen.add(key); dedup.append(p)
    desired = {'schema': SCHEMA, 'desired_version': 1, 'resolved_at': now(), 'package_manager': manager,
               'packages': dedup, 'accelerators': accelerators,
               'policy': {'plane': 'maintenance', 'auto_install': True, 'auto_reboot': False, 'network_failure_non_blocking': True,
                          'retry_seconds': 180, 'scheduler_requires_verified_accelerator': True}}
    atomic_json(DESIRED_PATH, desired)
    return desired


def _repo_urls() -> list[str]:
    urls: list[str] = []
    if package_manager() == 'apt':
        files = [Path('/etc/apt/sources.list')] + sorted(Path('/etc/apt/sources.list.d').glob('*')) if Path('/etc/apt/sources.list.d').exists() else [Path('/etc/apt/sources.list')]
        for path in files:
            if not path.is_file(): continue
            try: text = path.read_text(encoding='utf-8', errors='replace')
            except Exception: continue
            for line in text.splitlines():
                line = line.strip()
                if not line or line.startswith('#'): continue
                if line.startswith(('deb ', 'deb\t')):
                    for tok in line.split():
                        if tok.startswith(('http://', 'https://', 'file:')): urls.append(tok); break
                elif line.lower().startswith('uris:'):
                    urls.extend([x for x in line.split(':', 1)[1].split() if x.startswith(('http://', 'https://', 'file:'))])
    else:
        for path in sorted(Path('/etc/yum.repos.d').glob('*.repo')) if Path('/etc/yum.repos.d').exists() else []:
            try: text = path.read_text(encoding='utf-8', errors='replace')
            except Exception: continue
            for line in text.splitlines():
                line = line.strip()
                if line.startswith(('baseurl=', 'mirrorlist=', 'metalink=')):
                    value = line.split('=', 1)[1].strip()
                    if value.startswith(('http://', 'https://', 'file:')): urls.append(value)
    out = []
    for u in urls:
        u = u.replace('$basearch', platform.machine()).replace('$releasever', os_release().get('VERSION_ID', ''))
        if u not in out: out.append(u)
    return out[:8]


def network_probe() -> dict[str, Any]:
    result: dict[str, Any] = {'checked_at': now(), 'link': False, 'default_route': False, 'dns': False, 'repository': False, 'repository_url': None, 'error': None}
    try:
        nets = [x for x in Path('/sys/class/net').iterdir() if x.name != 'lo']
        result['link'] = any((x / 'operstate').read_text().strip() in {'up', 'unknown'} for x in nets if (x / 'operstate').exists())
    except Exception: pass
    ip = command('ip')
    if ip:
        try: result['default_route'] = run([ip, 'route', 'show', 'default'], timeout=5).returncode == 0 and bool(run([ip, 'route', 'show', 'default'], timeout=5).stdout.strip())
        except Exception: pass
    urls = _repo_urls()
    for url in urls:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme == 'file':
            local_path = Path(urllib.request.url2pathname(parsed.path))
            if local_path.exists():
                result['repository'] = True; result['repository_url'] = url; result['error'] = None; break
            result['error'] = f'Local repository path unavailable: {local_path}'
            continue
        host = parsed.hostname
        if not host: continue
        try:
            socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == 'https' else 80), type=socket.SOCK_STREAM)
            result['dns'] = True
        except Exception as exc:
            result['error'] = f'DNS: {exc}'
            continue
        try:
            root_url = f'{parsed.scheme}://{parsed.netloc}/'
            req = urllib.request.Request(root_url, method='HEAD', headers={'User-Agent': 'AIM-OS-Hardware-Converger/0.8.1'})
            with urllib.request.urlopen(req, timeout=6) as resp:
                if 200 <= int(getattr(resp, 'status', 200)) < 500:
                    result['repository'] = True; result['repository_url'] = url; result['error'] = None; break
        except urllib.error.HTTPError as exc:
            if 200 <= int(exc.code) < 500:
                result['repository'] = True; result['repository_url'] = url; result['error'] = None; break
            result['error'] = f'Repository HTTP {exc.code}'
        except Exception as exc:
            result['error'] = f'Repository: {exc}'
    return result


def package_manager_busy() -> bool:
    if package_manager() == 'apt':
        fuser = command('fuser')
        if fuser:
            for lock in ('/var/lib/dpkg/lock-frontend', '/var/lib/dpkg/lock', '/var/cache/apt/archives/lock'):
                if Path(lock).exists() and run([fuser, '-s', lock], timeout=4).returncode == 0:
                    return True
        pgrep = command('pgrep')
        return bool(pgrep and run([pgrep, '-f', r'(apt|apt-get|dpkg)'], timeout=4).returncode == 0)
    if package_manager() == 'dnf':
        pgrep = command('pgrep')
        return bool(pgrep and run([pgrep, '-f', r'(dnf|yum|rpm)'], timeout=4).returncode == 0)
    return False


def node_busy() -> bool:
    owner=read_json(Path('/var/lib/aim-mesh/execution-owner-v56.json'),{})
    if owner.get('request_id'):return True
    if command('systemctl') and run(['systemctl','is-active','--quiet','aim-os-execution-llama.service'], timeout=5).returncode == 0:
        return True
    jobs = read_json(Path('/var/lib/aim-mesh/compute-jobs-v05.json'), {})
    if isinstance(jobs, dict) and any(isinstance(j, dict) and j.get('state') in {'queued', 'running'} for j in jobs.values()):
        return True
    telem = read_json(Path('/var/lib/aim-mesh/inference-telemetry-v40.json'), {})
    current = telem.get('current') if isinstance(telem, dict) else None
    return bool(isinstance(current, dict) and current.get('state') in {'running', 'queued'})


def _safe_tar_members(path: Path) -> tuple[bool, list[str]]:
    tar = command('tar')
    if not tar: return False, []
    try:
        p = run([tar, '-tf', str(path)], timeout=60)
        if p.returncode != 0: return False, []
        names = [x.strip() for x in p.stdout.splitlines() if x.strip()]
        for name in names:
            pp = Path(name)
            if pp.is_absolute() or '..' in pp.parts:
                return False, names
        verbose = run([tar, '-tvf', str(path)], timeout=60)
        if verbose.returncode != 0: return False, names
        # Hardware packs intentionally support only regular files/directories.
        # Reject symlink/hardlink/device/FIFO members so extraction cannot redirect
        # a later package or manifest path outside the temporary verification root.
        for line in verbose.stdout.splitlines():
            if line and line[0] not in {'-', 'd'}:
                return False, names
        return True, names
    except Exception:
        return False, []

def _pack_compatibility(manifest: dict[str, Any]) -> tuple[bool, str]:
    compat = manifest.get('compatibility')
    if not isinstance(compat, dict):
        return False, 'hardware pack compatibility policy is missing'
    managers = {str(x).strip().lower() for x in (compat.get('package_managers') or []) if str(x).strip()}
    arches = {str(x).strip().lower() for x in (compat.get('architectures') or []) if str(x).strip()}
    os_ids = {str(x).strip().lower() for x in (compat.get('os_ids') or []) if str(x).strip()}
    versions = {str(x).strip().lower() for x in (compat.get('os_versions') or []) if str(x).strip()}
    if not managers or not arches or not os_ids:
        return False, 'hardware pack must declare package_managers, architectures and os_ids'
    manager = package_manager().lower()
    if manager not in managers:
        return False, f'hardware pack package manager mismatch: host={manager}'
    machine = platform.machine().lower()
    arch_aliases = {machine}
    if machine in {'x86_64', 'amd64'}: arch_aliases.update({'x86_64', 'amd64'})
    if machine in {'aarch64', 'arm64'}: arch_aliases.update({'aarch64', 'arm64'})
    if not arch_aliases.intersection(arches):
        return False, f'hardware pack architecture mismatch: host={machine}'
    release = os_release(); host_ids = {str(release.get('ID') or '').lower()}
    host_ids.update(str(release.get('ID_LIKE') or '').lower().split())
    if not host_ids.intersection(os_ids):
        return False, f'hardware pack OS mismatch: host={release.get("ID") or "unknown"}'
    version = str(release.get('VERSION_ID') or '').lower()
    if versions and version not in versions:
        return False, f'hardware pack OS version mismatch: host={version or "unknown"}'
    return True, 'compatible'


def verify_hardware_pack(path: Path) -> dict[str, Any]:
    try:
        source_stat = path.stat()
        source_identity = {'source_size': source_stat.st_size, 'source_mtime_ns': source_stat.st_mtime_ns}
    except Exception:
        source_identity = {'source_size': None, 'source_mtime_ns': None}
    receipt: dict[str, Any] = {'path': str(path), 'verified': False, 'checked_at': now(), **source_identity}
    if not TRUST_KEY.is_file():
        receipt['error'] = f'trust key missing: {TRUST_KEY}'; return receipt
    ok, names = _safe_tar_members(path)
    if not ok or 'manifest.json' not in names or 'manifest.sig' not in names:
        receipt['error'] = 'unsafe or incomplete hardware pack'; return receipt
    tmp = Path(tempfile.mkdtemp(prefix='aim-hwpack-'))
    try:
        # The archive is not trusted yet. Extract only the two root metadata files
        # first, verify the signed manifest, and only then extract package payloads.
        meta = run(['tar', '--no-same-owner', '--no-same-permissions', '-xf', str(path), '-C', str(tmp), 'manifest.json', 'manifest.sig'], timeout=60)
        if meta.returncode != 0:
            receipt['error'] = (meta.stdout + meta.stderr)[-1200:]; return receipt
        sig = run(['openssl', 'dgst', '-sha256', '-verify', str(TRUST_KEY), '-signature', str(tmp/'manifest.sig'), str(tmp/'manifest.json')], timeout=15)
        if sig.returncode != 0:
            receipt['error'] = 'hardware pack signature verification failed'; return receipt
        manifest = read_json(tmp/'manifest.json', {})
        if not isinstance(manifest, dict) or manifest.get('schema') != 'aim-hardware-pack-v01' or not manifest.get('pack_id'):
            receipt['error'] = 'invalid hardware pack manifest/schema'; return receipt
        compatible, why = _pack_compatibility(manifest)
        if not compatible:
            receipt['error'] = why; return receipt
        listed: dict[str, dict[str, Any]] = {}
        for entry in manifest.get('files') or []:
            if not isinstance(entry, dict):
                receipt['error'] = 'invalid hardware pack file entry'; return receipt
            rel = str(entry.get('path') or '')
            pp = Path(rel)
            if not rel or pp.is_absolute() or '..' in pp.parts or rel in {'manifest.json', 'manifest.sig'} or rel in listed:
                receipt['error'] = f'hardware pack manifest path invalid/duplicate: {rel}'; return receipt
            if not re.fullmatch(r'[0-9a-fA-F]{64}', str(entry.get('sha256') or '')):
                receipt['error'] = f'hardware pack hash invalid: {rel}'; return receipt
            try: size = int(entry.get('size'))
            except Exception:
                receipt['error'] = f'hardware pack size invalid: {rel}'; return receipt
            if size < 0:
                receipt['error'] = f'hardware pack size invalid: {rel}'; return receipt
            listed[rel] = entry
        archive_files = {name for name in names if not name.endswith('/')}
        allowed_files = set(listed) | {'manifest.json', 'manifest.sig'}
        if archive_files != allowed_files:
            extra = sorted(archive_files - allowed_files)[:8]
            missing = sorted(allowed_files - archive_files)[:8]
            receipt['error'] = f'hardware pack member coverage mismatch extra={extra} missing={missing}'; return receipt
        for pkg in manifest.get('packages') or []:
            if not isinstance(pkg, dict) or not str(pkg.get('name') or '').strip():
                receipt['error'] = 'invalid hardware pack package entry'; return receipt
            rel = str(pkg.get('file') or '')
            if rel not in listed:
                receipt['error'] = f'hardware pack package file is not signed/listed: {rel}'; return receipt
        extract = run(['tar', '--no-same-owner', '--no-same-permissions', '-xf', str(path), '-C', str(tmp)], timeout=900)
        if extract.returncode != 0:
            receipt['error'] = (extract.stdout + extract.stderr)[-1200:]; return receipt
        for rel, entry in listed.items():
            target = tmp / rel
            if not target.is_file():
                receipt['error'] = f'hardware pack file missing: {rel}'; return receipt
            h = file_sha256(target)
            if h != str(entry.get('sha256') or '').lower():
                receipt['error'] = f'hardware pack hash mismatch: {rel}'; return receipt
            if target.stat().st_size != int(entry['size']):
                receipt['error'] = f'hardware pack size mismatch: {rel}'; return receipt
        pack_id = re.sub(r'[^A-Za-z0-9_.-]', '_', str(manifest['pack_id']))[:120]
        dest = PACK_CACHE / pack_id
        if dest.exists(): shutil.rmtree(dest)
        shutil.copytree(tmp, dest)
        receipt.update({'verified': True, 'pack_id': pack_id, 'manifest': manifest, 'cache_path': str(dest), 'compatibility': why})
        return receipt
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def discover_packs() -> list[dict[str, Any]]:
    PACK_INBOX.mkdir(parents=True, exist_ok=True); PACK_CACHE.mkdir(parents=True, exist_ok=True)
    cached = read_json(PACK_INDEX, {})
    if not isinstance(cached, dict): cached = {}
    records = cached.get('records') if isinstance(cached.get('records'), dict) else {}
    receipts: list[dict[str, Any]] = []
    changed = False
    for path in sorted(PACK_INBOX.iterdir()):
        if not path.is_file() or not any(path.name.endswith(x) for x in ('.tar', '.tar.gz', '.tgz', '.tar.zst', '.tzst')):
            continue
        key = str(path.resolve())
        try: st = path.stat()
        except Exception: continue
        prior = records.get(key) if isinstance(records.get(key), dict) else None
        if prior and prior.get('verified') and int(prior.get('source_size') or -1) == st.st_size and int(prior.get('source_mtime_ns') or -1) == st.st_mtime_ns and Path(str(prior.get('cache_path') or '')).is_dir():
            reused = dict(prior); reused['cache_reused'] = True; receipts.append(reused); continue
        receipt = verify_hardware_pack(path)
        records[key] = receipt; receipts.append(receipt); changed = True
    # Drop records for source archives no longer present so removing a pack from the
    # inbox immediately removes it from the active resolver set. Cached bytes remain
    # inert until the matching signed source is present again.
    live = {str(p.resolve()) for p in PACK_INBOX.iterdir() if p.is_file() and any(p.name.endswith(x) for x in ('.tar','.tar.gz','.tgz','.tar.zst','.tzst'))}
    for key in list(records):
        if key not in live:
            records.pop(key, None); changed = True
    if changed or not PACK_INDEX.exists():
        atomic_json(PACK_INDEX, {'schema':'aim-hardware-pack-cache-v01','updated_at':now(),'records':records}, mode=0o600)
    return receipts


def pack_package_index(packs: list[dict[str, Any]]) -> dict[str, str]:
    """Map package names and signed manifest aliases to native package names."""
    out: dict[str, str] = {}
    for pack in packs:
        if not pack.get('verified'): continue
        manifest = pack.get('manifest') or {}
        for entry in manifest.get('packages') or []:
            name = str(entry.get('name') or '').strip()
            if not name: continue
            out.setdefault(name, name)
            for alias in entry.get('provides') or []:
                alias = str(alias or '').strip()
                if alias: out.setdefault(alias, name)
    return out


def _pack_package_selection(packs: list[dict[str, Any]], package_names: set[str]) -> tuple[list[Path], set[str]]:
    """Return verified native package files plus requested names covered by packs.

    A hardware plan may mix packages supplied by an offline pack with packages
    available only from a configured trusted repository.  Keep those two sources
    distinct so the repository requirements are never accidentally skipped merely
    because one local package happened to exist.
    """
    found: list[Path] = []
    covered: set[str] = set()
    manager = package_manager(); suffix = '.deb' if manager == 'apt' else '.rpm'
    for pack in packs:
        if not pack.get('verified'): continue
        root = Path(str(pack.get('cache_path') or ''))
        manifest = pack.get('manifest') or {}
        for entry in manifest.get('packages') or []:
            native = str(entry.get('name') or '').strip()
            aliases = {str(x or '').strip() for x in (entry.get('provides') or []) if str(x or '').strip()}
            supplied = ({native} | aliases) & package_names if native else aliases & package_names
            if not supplied and native not in package_names:
                continue
            rel = str(entry.get('file') or '')
            pkg = root / rel
            if pkg.is_file() and pkg.suffix == suffix:
                if pkg not in found: found.append(pkg)
                if native in package_names: covered.add(native)
                covered.update(supplied)
        # If this pack satisfies at least one requested package, include the other
        # *explicit manifest package entries* as local dependency candidates.  Do
        # not glob arbitrary .deb/.rpm payloads: every installable local package
        # must be both hash-listed and classified as a package by the signed
        # manifest.  apt/dnf will decide which of these candidates are required.
        if covered:
            for dep in manifest.get('packages') or []:
                if not isinstance(dep, dict):
                    continue
                dep_rel = str(dep.get('file') or '')
                dep_pkg = root / dep_rel
                if dep_pkg.is_file() and dep_pkg.suffix == suffix and dep_pkg not in found:
                    found.append(dep_pkg)
    return found, covered


def _pack_package_files(packs: list[dict[str, Any]], package_names: set[str]) -> list[Path]:
    # Backwards-compatible helper used by validation fixtures.
    return _pack_package_selection(packs, package_names)[0]


def refresh_package_metadata(manager: str, min_age_seconds: int = 900) -> dict[str, Any]:
    stamp = STATE_ROOT / 'last-package-metadata-refresh'
    if stamp.exists() and now() - stamp.stat().st_mtime < min_age_seconds:
        return {'returncode': 0, 'skipped': 'fresh', 'finished_at': now()}
    if manager == 'apt':
        args = ['apt-get', 'update']
    elif manager == 'dnf':
        args = ['dnf', '-q', 'makecache', '--refresh']
    else:
        return {'returncode': 127, 'output': 'unsupported package manager', 'finished_at': now()}
    started = now(); proc = run(args, timeout=900)
    receipt = {'action': 'package-metadata-refresh', 'manager': manager, 'started_at': started, 'finished_at': now(),
               'returncode': proc.returncode, 'output': (proc.stdout + proc.stderr)[-6000:]}
    if proc.returncode == 0:
        stamp.parent.mkdir(parents=True, exist_ok=True); stamp.touch()
        if manager == 'apt':
            # Share the freshness signal with install_packages so a successful
            # resolver refresh is not immediately repeated before installation.
            (STATE_ROOT / 'last-apt-update').touch()
    RECEIPT_ROOT.mkdir(parents=True, exist_ok=True)
    atomic_json(RECEIPT_ROOT / f'metadata-{int(started)}.json', receipt)
    return receipt


def install_packages(names: list[str], packs: list[dict[str, Any]]) -> dict[str, Any]:
    manager = package_manager(); requested = [x for x in names if x]
    receipt = {'requested': requested, 'manager': manager, 'started_at': now(), 'source': None, 'returncode': None, 'output': ''}
    if not requested:
        receipt.update({'returncode': 0, 'source': 'none', 'finished_at': now()}); return receipt
    local, covered = _pack_package_selection(packs, set(requested))
    remaining = [x for x in requested if x not in covered]
    if manager == 'apt':
        if remaining:
            stamp = STATE_ROOT / 'last-apt-update'
            if not stamp.exists() or now() - stamp.stat().st_mtime > 6*3600:
                up = run(['apt-get', 'update'], timeout=900)
                if up.returncode != 0:
                    receipt.update({'returncode': up.returncode, 'source': 'repository+signed-offline-pack' if local else 'repository',
                                    'output': (up.stdout+up.stderr)[-6000:], 'finished_at': now()}); return receipt
                stamp.touch()
        args = ['apt-get', 'install', '-y', '--no-install-recommends', *[str(x) for x in local], *remaining]
    elif manager == 'dnf':
        args = ['dnf', 'install', '-y', *[str(x) for x in local], *remaining]
    else:
        receipt.update({'returncode': 127, 'source': 'unsupported', 'output': 'unsupported package manager', 'finished_at': now()}); return receipt
    receipt['source'] = 'signed-offline-pack' if local and not remaining else ('repository+signed-offline-pack' if local else 'repository')
    receipt['covered_by_pack'] = sorted(covered)
    receipt['repository_packages'] = remaining
    p = run(args, timeout=1800)
    receipt.update({'returncode': p.returncode, 'output': (p.stdout+p.stderr)[-12000:], 'finished_at': now()})
    RECEIPT_ROOT.mkdir(parents=True, exist_ok=True)
    atomic_json(RECEIPT_ROOT / f'packages-{int(receipt["started_at"])}.json', receipt)
    return receipt


_ONEAPI_ENV_CACHE: dict[str, str] | None = None

def _oneapi_environment() -> dict[str, str]:
    global _ONEAPI_ENV_CACHE
    if _ONEAPI_ENV_CACHE is not None:
        return dict(_ONEAPI_ENV_CACHE)
    env: dict[str, str] = {}
    setup = Path('/opt/intel/oneapi/setvars.sh')
    bash = shutil.which('bash')
    if setup.is_file() and bash:
        try:
            proc = subprocess.run([bash, '-lc', '. /opt/intel/oneapi/setvars.sh >/dev/null 2>&1 && env -0'], capture_output=True, timeout=20)
            if proc.returncode == 0:
                for raw in proc.stdout.split(b'\0'):
                    if b'=' in raw:
                        k, v = raw.split(b'=', 1)
                        env[k.decode('utf-8', 'ignore')] = v.decode('utf-8', 'ignore')
        except Exception: pass
    _ONEAPI_ENV_CACHE = env
    return dict(env)


def select_backend(gpu: dict[str, Any]) -> str:
    vendor = str(gpu.get('gpu_vendor') or '')
    if vendor == 'nvidia' and gpu.get('driver_ready') and command('nvcc'):
        return 'cuda'
    if vendor == 'amd' and gpu.get('driver_ready') and command('hipcc') and (command('rocminfo') or command('amd-smi') or command('rocm-smi')):
        return 'hip'
    if vendor == 'intel' and gpu.get('driver_ready') and command('icx') and command('icpx') and command('sycl-ls'):
        return 'sycl'
    if vendor in {'amd','intel','nvidia'} and gpu.get('driver_ready') and command('vulkaninfo'):
        return 'vulkan'
    return 'cpu'


def runtime_backend() -> str:
    p = read_json(managed_llama_root() / '.aim-os-build-provenance.json', {})
    return str(p.get('accelerator_backend') or ('cuda' if p.get('cuda') else 'cpu')).lower() if isinstance(p, dict) else 'cpu'


def _runtime_backend_files(backend: str) -> list[str]:
    build = managed_llama_root() / 'build' / 'bin'
    if not build.is_dir(): return []
    needles = {'cuda': ('cuda',), 'hip': ('hip', 'rocm'), 'vulkan': ('vulkan',), 'sycl': ('sycl',)}.get(backend, ())
    return [str(p) for p in build.glob('libggml-*') if any(n in p.name.lower() for n in needles)]


def _vendor_functional_probe(gpu: dict[str, Any], backend: str) -> dict[str, Any]:
    """Bounded, model-free proof that the vendor userspace stack can see a GPU."""
    attempts: list[list[str]] = []
    if backend == 'cuda' and command('nvidia-smi'):
        attempts = [[command('nvidia-smi') or 'nvidia-smi', '-L']]
    elif backend == 'hip':
        if command('amd-smi'): attempts.append([command('amd-smi') or 'amd-smi', 'list'])
        if command('rocm-smi'): attempts.append([command('rocm-smi') or 'rocm-smi', '--showproductname'])
        if command('rocminfo'): attempts.append([command('rocminfo') or 'rocminfo'])
    elif backend == 'sycl' and command('sycl-ls'):
        attempts = [[command('sycl-ls') or 'sycl-ls']]
    elif backend == 'vulkan' and command('vulkaninfo'):
        attempts = [[command('vulkaninfo') or 'vulkaninfo', '--summary'], [command('vulkaninfo') or 'vulkaninfo']]
    if not attempts:
        return {'ok': False, 'tool': None, 'detail': 'no functional probe tool'}
    for args in attempts:
        try:
            proc = run(args, timeout=15, env=_oneapi_environment() if backend == 'sycl' else None)
            text = (proc.stdout + proc.stderr)[-4000:]
            low = text.lower()
            content_ok = bool(text.strip())
            if backend == 'cuda': content_ok = 'gpu ' in low or 'nvidia' in low
            elif backend == 'hip': content_ok = any(x in low for x in ('gpu', 'gfx', 'amd', 'radeon'))
            elif backend == 'sycl': content_ok = 'gpu' in low or 'level_zero' in low or 'level-zero' in low
            elif backend == 'vulkan': content_ok = any(x in low for x in ('gpu', 'device', 'vulkan'))
            if proc.returncode == 0 and content_ok:
                return {'ok': True, 'tool': Path(args[0]).name, 'detail': text[-1200:]}
        except Exception as exc:
            text = str(exc)
    return {'ok': False, 'tool': Path(attempts[-1][0]).name, 'detail': (text if 'text' in locals() else 'probe failed')[-1200:]}


def _llama_backend_probe(backend: str) -> dict[str, Any]:
    """Verify that AIM's activated llama.cpp binary enumerates the selected backend."""
    binary = managed_llama_root() / 'build' / 'bin' / 'llama-server'
    if backend == 'cpu': return {'ok': True, 'detail': 'CPU fallback'}
    if not binary.is_file(): return {'ok': False, 'detail': 'managed llama-server is missing'}
    try:
        proc = run(['runuser','-u','aimmesh','--',str(binary), '--list-devices'], timeout=20, env=_oneapi_environment() if backend == 'sycl' else None)
        text = (proc.stdout + proc.stderr)[-6000:]
        low = text.lower()
        tokens = {
            'cuda': ('cuda', 'nvidia'),
            'hip': ('rocm', 'hip', 'amd', 'radeon'),
            'vulkan': ('vulkan',),
            'sycl': ('sycl', 'level_zero', 'level-zero'),
        }.get(backend, (backend,))
        lines=[line.lower() for line in text.splitlines() if ':' in line and '(' in line and any(token in line.lower() for token in tokens) and not any(x in line.lower() for x in ('llvmpipe','lavapipe','software','ggml_backend','loaded backend'))]
        ok = proc.returncode == 0 and bool(lines)
        return {'ok': ok, 'returncode': proc.returncode, 'detail': text[-1600:]}
    except Exception as exc:
        return {'ok': False, 'detail': str(exc)[-1600:]}


def verify_accelerators(inventory: dict[str, Any]) -> list[dict[str, Any]]:
    current_runtime = runtime_backend()
    execution_role = role() == 'worker' or (role() == 'coordinator' and aim_mode() == 'solo')
    verified = []
    llama_probes: dict[str, dict[str, Any]] = {}
    for gpu in inventory.get('gpus') or []:
        backend = select_backend(gpu)
        vendor_probe = _vendor_functional_probe(gpu, backend) if backend != 'cpu' else {'ok': False, 'detail': 'accelerator backend not ready'}
        artifacts = _runtime_backend_files(backend)
        runtime_artifacts_ok = current_runtime == backend and bool(artifacts) if backend != 'cpu' else current_runtime == 'cpu'
        if backend not in llama_probes:
            llama_probes[backend] = _llama_backend_probe(backend) if runtime_artifacts_ok else {'ok': False, 'detail': 'AIM llama.cpp backend is not activated'}
        llama_probe = llama_probes[backend]
        functional_ok = bool(backend != 'cpu' and vendor_probe.get('ok') and runtime_artifacts_ok and llama_probe.get('ok'))
        scheduler_ready = bool(execution_role and functional_ok)
        verified.append({
            'address': gpu.get('address'), 'vendor': gpu.get('gpu_vendor'), 'name': gpu.get('name') or gpu.get('description'),
            'driver': gpu.get('kernel_driver'), 'driver_version': gpu.get('driver_version'), 'backend': backend,
            'memory_total_bytes': int(gpu.get('memory_total_bytes') or 0), 'shared_memory': bool(gpu.get('shared_memory')),
            'driver_ready': bool(gpu.get('driver_ready')), 'runtime_backend': current_runtime,
            'backend_artifacts': artifacts, 'functional_probe': functional_ok,
            'vendor_probe': vendor_probe, 'llama_device_probe': llama_probe,
            'scheduler_eligible_role': execution_role, 'scheduler_ready': scheduler_ready,
        })
    return verified


def auxiliary_accelerators(inventory: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for dev in inventory.get('processing_accelerators') or []:
        out.append({'address': dev.get('address'), 'vendor_id': dev.get('vendor_id'), 'device_id': dev.get('device_id'),
                    'name': dev.get('description') or 'Processing accelerator/NPU', 'driver': dev.get('kernel_driver') or '',
                    'driver_ready': bool(dev.get('kernel_driver')), 'backend': 'driver-only', 'functional_probe': bool(dev.get('kernel_driver')),
                    'scheduler_ready': False, 'scheduler_reason': 'No AIM llama.cpp NPU backend is certified in v41.'})
    return out


def _runtime_rebuild_required(target: str, current: str) -> bool:
    if target != current:
        return True
    if target == 'cpu':
        return False
    return not (bool(_runtime_backend_files(target)) and bool(_llama_backend_probe(target).get('ok')))


def rebuild_runtime_if_needed(inventory: dict[str, Any], state: dict[str, Any]) -> bool:
    execution_role = role() == 'worker' or (role() == 'coordinator' and aim_mode() == 'solo')
    if not execution_role or not Path(HELPER).is_file():
        return False
    runtime_root=Path('/opt/aim-os/compute/llama.cpp' if role()=='worker' else '/opt/llama.cpp')
    if not (runtime_root/'build/bin/llama-server').is_file():return False
    desired_backends = [select_backend(g) for g in inventory.get('gpus') or []]
    desired_backends = [x for x in desired_backends if x != 'cpu']
    target = desired_backends[0] if desired_backends else 'cpu'
    current = runtime_backend()
    if current=='vulkan' and target in {'cuda','hip','sycl'} and _llama_backend_probe('vulkan').get('ok'):target='vulkan'
    if not _runtime_rebuild_required(target, current):
        return False
    if node_busy():
        state['state'] = 'waiting-idle'; state['detail'] = f'llama.cpp backend transition {current}->{target} deferred while compute is active'; return False
    env = os.environ.copy(); env['AIM_LLAMA_ACCELERATOR_BACKEND'] = target
    helper_args = [HELPER,'compute','install','llama_worker'] if role() == 'worker' else [HELPER,'runtime','install','llama_cpp']
    p = subprocess.run(['ionice','-c3','nice','-n','10',*helper_args] if command('ionice') else helper_args,
                       capture_output=True, text=True, timeout=14400, env=env)
    receipt = {'at': now(), 'action': 'llama-runtime-rebuild', 'from': current, 'to': target, 'returncode': p.returncode, 'output': (p.stdout+p.stderr)[-12000:]}
    RECEIPT_ROOT.mkdir(parents=True, exist_ok=True); atomic_json(RECEIPT_ROOT/f'runtime-{int(receipt["at"])}.json', receipt)
    if p.returncode != 0 and target in {'cuda','hip','sycl'} and command('vulkaninfo'):
        env['AIM_LLAMA_ACCELERATOR_BACKEND']='vulkan'
        fallback=subprocess.run(helper_args,capture_output=True,text=True,timeout=14400,env=env)
        state['backend_fallback']={'from':target,'to':'vulkan','returncode':fallback.returncode}
        if fallback.returncode==0:return True
    if p.returncode != 0:
        state['state'] = 'failed-retryable'; state['detail'] = f'llama.cpp {target} backend rebuild failed'; state['last_error'] = receipt['output'][-2000:]
        return False
    return True


def _reboot_required() -> bool:
    return Path('/var/run/reboot-required').exists() or Path('/run/reboot-required').exists()


def _status_template() -> dict[str, Any]:
    return {'schema': SCHEMA, 'plane': 'maintenance', 'state': 'unknown', 'detail': '', 'updated_at': now(), 'last_attempt': None,
            'next_attempt_seconds': 180, 'paused': PAUSE_PATH.exists(), 'network': {}, 'package_manager': package_manager(),
            'packages': {}, 'accelerators': [], 'auxiliary_accelerators': [], 'reboot_required': _reboot_required(), 'packs': [], 'non_blocking': True}


def converge(force_scan: bool = False) -> dict[str, Any]:
    STATE_ROOT.mkdir(parents=True, exist_ok=True); RECEIPT_ROOT.mkdir(parents=True, exist_ok=True); PACK_INBOX.mkdir(parents=True, exist_ok=True)
    if os.geteuid() == 0:
        for d in (STATE_ROOT, RECEIPT_ROOT, PACK_ROOT, PACK_INBOX, PACK_CACHE):
            try:
                d.mkdir(parents=True, exist_ok=True); shutil.chown(d, user='root', group='aimmesh'); os.chmod(d, 0o750)
            except Exception: pass
    state = read_json(CONVERGENCE_PATH, _status_template())
    if not isinstance(state, dict): state = _status_template()
    state.update({'schema': SCHEMA, 'plane': 'maintenance', 'last_attempt': now(), 'updated_at': now(), 'paused': PAUSE_PATH.exists(), 'non_blocking': True,
                  'state': 'scanning', 'detail': 'Performing offline hardware inventory in the maintenance plane.'})
    atomic_json(CONVERGENCE_PATH, state)
    # Each maintenance pass performs a fresh offline scan. This keeps timer and udev-triggered
    # convergence authoritative after hotplug without ever waiting for network access.
    inventory = scan_inventory()
    packs = discover_packs()
    pack_index = pack_package_index(packs)
    desired = resolve_desired(inventory, pack_index)
    state.update({'state': 'planned', 'detail': 'Offline inventory is complete and the hardware enablement plan has been resolved.', 'updated_at': now()})
    atomic_json(CONVERGENCE_PATH, state)
    if role() not in {'worker','coordinator'}:
        state['packs'] = [{k: x.get(k) for k in ('path','verified','pack_id','error')} for x in packs]
        state.update({'state':'waiting-aim-role','detail':'AIM OS role has not been committed yet; offline hardware inventory is complete and remediation is deferred.'})
        state['accelerators'] = verify_accelerators(inventory); state['auxiliary_accelerators'] = auxiliary_accelerators(inventory); atomic_json(CONVERGENCE_PATH,state); return state
    state['packs'] = [{k: x.get(k) for k in ('path','verified','pack_id','error')} for x in packs]
    if PAUSE_PATH.exists():
        state.update({'state': 'paused', 'detail': 'Automatic hardware enablement is paused; inventory remains available.'})
        state['accelerators'] = verify_accelerators(inventory); state['auxiliary_accelerators'] = auxiliary_accelerators(inventory); atomic_json(CONVERGENCE_PATH, state); return state

    manager = desired.get('package_manager')
    if manager == 'unsupported':
        state.update({'state': 'degraded-supported-runtime', 'detail': 'No supported package manager; AIM OS continues with currently available hardware.'})
        state['accelerators'] = verify_accelerators(inventory); state['auxiliary_accelerators'] = auxiliary_accelerators(inventory); atomic_json(CONVERGENCE_PATH, state); return state

    package_rows = desired.get('packages') or []
    unresolved_repo = [p for p in package_rows if p.get('required') == 'yes' and not p.get('name')]
    required = [str(p.get('name') or '') for p in package_rows if p.get('name')]
    missing = [p for p in required if not package_installed(p, manager)]
    state['packages'] = {'required': required, 'missing': missing, 'unresolved': unresolved_repo}
    state['network'] = network_probe() if missing or unresolved_repo else {'checked_at': now(), 'repository': None, 'not_required': True}

    # If package names could not be resolved from cached repository metadata, a
    # reachable configured repository gets one bounded background metadata refresh.
    # This is what lets a machine boot offline and later converge when the network
    # returns; the request/control planes never wait for this work.
    if unresolved_repo and state['network'].get('repository'):
        if node_busy():
            state.update({'state': 'waiting-idle', 'detail': 'Repository metadata refresh deferred while compute work is active.'})
            state['accelerators'] = verify_accelerators(inventory); state['auxiliary_accelerators'] = auxiliary_accelerators(inventory); atomic_json(CONVERGENCE_PATH, state); return state
        if package_manager_busy():
            state.update({'state': 'waiting-package-manager', 'detail': 'Repository metadata refresh deferred because the system package manager is busy.'})
            state['accelerators'] = verify_accelerators(inventory); state['auxiliary_accelerators'] = auxiliary_accelerators(inventory); atomic_json(CONVERGENCE_PATH, state); return state
        state.update({'state': 'resolving', 'detail': 'Refreshing configured repository metadata in the background.', 'updated_at': now()}); atomic_json(CONVERGENCE_PATH, state)
        meta = refresh_package_metadata(manager)
        state['last_metadata_refresh'] = {k: meta.get(k) for k in ('finished_at','returncode','skipped')}
        if int(meta.get('returncode') or 0) == 0:
            desired = resolve_desired(inventory, pack_index)
            package_rows = desired.get('packages') or []
            unresolved_repo = [p for p in package_rows if p.get('required') == 'yes' and not p.get('name')]
            required = [str(p.get('name') or '') for p in package_rows if p.get('name')]
            missing = [p for p in required if not package_installed(p, manager)]
            state['packages'] = {'required': required, 'missing': missing, 'unresolved': unresolved_repo}

    if node_busy() and missing:
        state.update({'state': 'waiting-idle', 'detail': 'Hardware package changes deferred while compute work is active.'})
        state['accelerators'] = verify_accelerators(inventory); state['auxiliary_accelerators'] = auxiliary_accelerators(inventory); atomic_json(CONVERGENCE_PATH, state); return state
    if package_manager_busy() and (missing or unresolved_repo):
        state.update({'state': 'waiting-package-manager', 'detail': 'System package manager is busy; hardware enablement will retry without blocking it.'})
        state['accelerators'] = verify_accelerators(inventory); state['auxiliary_accelerators'] = auxiliary_accelerators(inventory); atomic_json(CONVERGENCE_PATH, state); return state

    if missing:
        local_files, local_covered = _pack_package_selection(packs, set(missing))
        repository_needed = [x for x in missing if x not in local_covered]
        if repository_needed and not state['network'].get('repository'):
            state.update({'state': 'waiting-network', 'detail': 'Hardware requirements are resolved but some packages are not in a verified local hardware pack and no configured repository is reachable. AIM OS remains operational and will retry.',
                          'repository_packages_waiting': repository_needed, 'offline_pack_packages_ready': sorted(local_covered)})
            state['accelerators'] = verify_accelerators(inventory); state['auxiliary_accelerators'] = auxiliary_accelerators(inventory); atomic_json(CONVERGENCE_PATH, state); return state
        state.update({'state': 'installing', 'detail': f'Installing {len(missing)} hardware enablement package(s) in maintenance plane.'}); atomic_json(CONVERGENCE_PATH, state)
        receipt = install_packages(missing, packs)
        state['last_package_receipt'] = {k: receipt.get(k) for k in ('started_at','finished_at','returncode','source','requested')}
        if int(receipt.get('returncode') or 0) != 0:
            state.update({'state': 'failed-retryable', 'detail': 'Package installation failed; AIM OS remains available and will retry.', 'last_error': str(receipt.get('output') or '')[-2000:]})
            failed_inventory = scan_inventory(); state['accelerators'] = verify_accelerators(failed_inventory); state['auxiliary_accelerators'] = auxiliary_accelerators(failed_inventory); atomic_json(CONVERGENCE_PATH, state); return state
        inventory = scan_inventory(); desired = resolve_desired(inventory, pack_index)
        package_rows = desired.get('packages') or []
        unresolved_repo = [p for p in package_rows if p.get('required') == 'yes' and not p.get('name')]
        required = [str(p.get('name') or '') for p in package_rows if p.get('name')]
        missing = [p for p in required if not package_installed(p, manager)]
        state['packages'] = {'required': required, 'missing': missing, 'unresolved': unresolved_repo}

    state.update({'state': 'verifying', 'detail': 'Verifying kernel drivers, accelerator userspace and AIM llama.cpp backend admission.', 'updated_at': now()}); atomic_json(CONVERGENCE_PATH, state)
    # Try to activate vendor modules after packages exist. Failure is not fatal; Secure
    # Boot or a new kernel can legitimately require an operator-assisted reboot/enroll.
    for gpu in inventory.get('gpus') or []:
        if gpu.get('gpu_vendor') == 'nvidia' and not gpu.get('driver_ready') and command('modprobe'):
            run(['modprobe', 'nvidia'], timeout=20)
        elif gpu.get('gpu_vendor') == 'amd' and not gpu.get('driver_ready') and command('modprobe'):
            run(['modprobe', 'amdgpu'], timeout=20)
    inventory = scan_inventory()

    before = runtime_backend()
    desired_runtime = [select_backend(g) for g in inventory.get('gpus') or []]
    desired_runtime = next((x for x in desired_runtime if x != 'cpu'), 'cpu')
    if _runtime_rebuild_required(desired_runtime, before) and package_manager_busy():
        state.update({'state': 'waiting-package-manager', 'detail': 'Accelerator runtime rebuild deferred because the system package manager is busy.'})
        state['accelerators'] = verify_accelerators(inventory); state['auxiliary_accelerators'] = auxiliary_accelerators(inventory); state['runtime_backend_before'] = before; state['runtime_backend'] = before
        atomic_json(CONVERGENCE_PATH, state); return state
    rebuilt = rebuild_runtime_if_needed(inventory, state)
    if rebuilt:
        inventory = scan_inventory()
    acc = verify_accelerators(inventory)
    state['accelerators'] = acc
    state['auxiliary_accelerators'] = auxiliary_accelerators(inventory)
    state['runtime_backend_before'] = before; state['runtime_backend'] = runtime_backend()
    state['reboot_required'] = _reboot_required()
    state['firmware_failures'] = inventory.get('firmware_failures') or []

    unresolved_required = [p for p in (desired.get('packages') or []) if p.get('required') == 'yes' and not p.get('name')]
    execution_role = role() == 'worker' or (role() == 'coordinator' and aim_mode() == 'solo')
    gpu_not_ready = [x for x in acc if execution_role and not x.get('scheduler_ready')]
    if state.get('state') in {'waiting-idle', 'failed-retryable'}:
        pass
    elif state['reboot_required'] and gpu_not_ready:
        state.update({'state': 'waiting-reboot', 'detail': 'Hardware packages are installed but activation requires a reboot or Secure Boot action. AIM OS will not reboot automatically.'})
    elif unresolved_required:
        state.update({'state': 'waiting-repository', 'detail': 'Required hardware/accelerator packages are not present in configured trusted repositories or signed hardware packs.'})
    elif gpu_not_ready:
        sb = inventory.get('host', {}).get('secure_boot', {})
        detail = 'Accelerator detected but verification is incomplete; CPU capability remains available.'
        if sb.get('enabled'):
            detail += ' Secure Boot is enabled; signed module/MOK policy may require administrator action.'
        state.update({'state': 'degraded-accelerator', 'detail': detail})
    else:
        state.update({'state': 'complete', 'detail': 'Hardware inventory, firmware/microcode requirements and accelerator runtime are converged and verified.'})
    state['updated_at'] = now(); atomic_json(CONVERGENCE_PATH, state)
    return state


def recent_receipts(limit: int = 10) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not RECEIPT_ROOT.is_dir(): return rows
    try: paths = sorted((x for x in RECEIPT_ROOT.glob('*.json') if x.is_file()), key=lambda x: x.stat().st_mtime, reverse=True)[:max(1, min(limit, 25))]
    except Exception: return rows
    for path in paths:
        item = read_json(path, {})
        if not isinstance(item, dict): continue
        rows.append({'file': path.name, 'action': item.get('action') or ('package-install' if item.get('requested') else 'maintenance'),
                     'started_at': item.get('started_at') or item.get('at'), 'finished_at': item.get('finished_at'),
                     'returncode': item.get('returncode'), 'source': item.get('source'), 'from': item.get('from'), 'to': item.get('to'),
                     'requested': item.get('requested') or [], 'output_tail': str(item.get('output') or '')[-1200:]})
    return rows


def status() -> dict[str, Any]:
    state = read_json(CONVERGENCE_PATH, _status_template())
    inventory = read_json(INVENTORY_PATH, {})
    desired = read_json(DESIRED_PATH, {})
    catalog = read_json(CATALOG_PATH, {})
    return {'schema': SCHEMA, 'state': state, 'inventory': inventory, 'desired': desired, 'receipts': recent_receipts(), 'catalog': catalog,
            'service': {'timer': 'aim-os-hardware-converger.timer', 'retry_seconds': 180, 'jitter_seconds': 45, 'event_driven': True,
                        'plane': 'maintenance', 'blocks_aim_os': False},
            'offline_pack': {'inbox': str(PACK_INBOX), 'cache': str(PACK_CACHE), 'trust_key': str(TRUST_KEY), 'signature_required': True,
                             'schema': 'aim-hardware-pack-v01', 'compatibility_required': True}}


def acquire_lock() -> Any | None:
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd = open(LOCK_PATH, 'a+')
    try:
        fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except BlockingIOError:
        fd.close(); return None


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='action', required=True)
    sub.add_parser('status'); sub.add_parser('scan'); sub.add_parser('converge'); sub.add_parser('pause'); sub.add_parser('resume'); sub.add_parser('queue')
    args = ap.parse_args()
    STATE_ROOT.mkdir(parents=True, exist_ok=True)
    if args.action == 'status':
        print(json.dumps(status(), separators=(',', ':'))); return 0
    if args.action == 'pause':
        PAUSE_PATH.write_text(str(int(now()))+'\n', encoding='utf-8'); os.chmod(PAUSE_PATH, 0o600)
        state = read_json(CONVERGENCE_PATH, _status_template())
        if not isinstance(state, dict): state = _status_template()
        state.update({'paused': True, 'state': 'paused', 'detail': 'Automatic hardware enablement is paused; inventory remains available.', 'updated_at': now()})
        atomic_json(CONVERGENCE_PATH, state)
        print(json.dumps(status(), separators=(',', ':'))); return 0
    if args.action == 'resume':
        PAUSE_PATH.unlink(missing_ok=True)
        state = read_json(CONVERGENCE_PATH, _status_template())
        if not isinstance(state, dict): state = _status_template()
        state.update({'paused': False, 'state': 'queued', 'detail': 'Automatic hardware enablement resumed; background convergence has been queued.', 'updated_at': now()})
        atomic_json(CONVERGENCE_PATH, state)
        print(json.dumps(status(), separators=(',', ':'))); return 0
    if args.action == 'queue':
        state = read_json(CONVERGENCE_PATH, _status_template())
        if not isinstance(state, dict): state = _status_template()
        state.update({'paused': PAUSE_PATH.exists(), 'state': 'paused' if PAUSE_PATH.exists() else 'queued',
                      'detail': 'Automatic hardware enablement is paused; request recorded.' if PAUSE_PATH.exists() else 'Background hardware convergence has been queued.',
                      'updated_at': now()})
        atomic_json(CONVERGENCE_PATH, state)
        print(json.dumps(status(), separators=(',', ':'))); return 0
    lock = acquire_lock()
    if lock is None:
        print(json.dumps({'schema': SCHEMA, 'state': 'already-running', 'plane': 'maintenance'})); return 0
    try:
        if args.action == 'scan':
            inv = scan_inventory(); packs = discover_packs(); resolve_desired(inv, pack_package_index(packs)); print(json.dumps(status(), separators=(',', ':'))); return 0
        result = converge(force_scan=(args.action == 'resume'))
        print(json.dumps(result, separators=(',', ':'))); return 0
    finally:
        lock.close()


if __name__ == '__main__':
    raise SystemExit(main())
