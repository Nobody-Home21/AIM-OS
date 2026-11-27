from pathlib import Path
import importlib.util
import pytest

SOURCE=Path(__file__).resolve().parents[1]/'core/aim-os-v05/py/hardware_converger_v41.py'
spec=importlib.util.spec_from_file_location('headless_hardware',SOURCE)
hardware=importlib.util.module_from_spec(spec);spec.loader.exec_module(hardware)


def resolve(monkeypatch,available,os_id='debian',role='worker'):
    monkeypatch.setattr(hardware,'package_manager',lambda:'apt')
    monkeypatch.setattr(hardware,'role',lambda:role)
    monkeypatch.setattr(hardware,'aim_mode',lambda:'cluster')
    monkeypatch.setattr(hardware,'first_resolvable',lambda names,*args:next((x for x in names if x in available),None))
    monkeypatch.setattr(hardware,'atomic_json',lambda *args,**kwargs:None)
    monkeypatch.setattr(hardware,'_ubuntu_recommended_nvidia',lambda:'nvidia-driver-550-server')
    inventory={'host':{'os':{'id':os_id}},'cpu':{'virtualized':True},'gpus':[{'gpu_vendor':'nvidia','address':'0000:01:00.0'}]}
    return hardware.resolve_desired(inventory)


def test_debian_worker_gets_kernel_module_and_headless_runtime(monkeypatch):
    available={'nvidia-kernel-dkms','nvidia-driver','libcuda1','nvidia-vulkan-icd','nvidia-smi','nvidia-cuda-toolkit'}
    desired=resolve(monkeypatch,available)
    assert desired['accelerators'][0]['driver']=='nvidia-kernel-dkms'
    runtime=set(desired['accelerators'][0]['runtime_packages'])
    assert runtime=={'libcuda1','nvidia-vulkan-icd','nvidia-smi','nvidia-cuda-toolkit'}
    assert 'nvidia-driver' not in {x['name'] for x in desired['packages']}
    assert {x['name'] for x in desired['packages'] if x['group']=='gpu-runtime'}=={'libcuda1','nvidia-vulkan-icd','nvidia-smi'}


def test_debian_does_not_fall_back_to_desktop_metapackage(monkeypatch):
    desired=resolve(monkeypatch,{'nvidia-driver'})
    assert desired['accelerators'][0]['driver']==''
    assert next(x for x in desired['packages'] if x['group']=='gpu-driver')['resolution']=='repository-missing'


def test_master_does_not_request_compute_runtime(monkeypatch):
    desired=resolve(monkeypatch,{'nvidia-kernel-dkms','libcuda1','nvidia-vulkan-icd','nvidia-smi','nvidia-cuda-toolkit'},role='coordinator')
    assert desired['accelerators'][0]['runtime_packages']==[]
    assert not [x for x in desired['packages'] if x['group'] in ('gpu-runtime','gpu-toolchain')]


def test_ubuntu_recommended_driver_selection_is_preserved(monkeypatch):
    desired=resolve(monkeypatch,{'nvidia-driver-550-server'},os_id='ubuntu')
    assert desired['accelerators'][0]['driver']=='nvidia-driver-550-server'
