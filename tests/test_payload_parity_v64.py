"""Reject stale/tampered sealed archives before creating installation media."""
import hashlib,importlib.util,io,tarfile,zipfile
from pathlib import Path
import pytest
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('audit_payload',ROOT/'linux-builder/tools/validate-aim-payload.py')
validator=importlib.util.module_from_spec(spec);spec.loader.exec_module(validator)
REQUIRED=['aim-os-v05/bin/aim-os-node-helper-v05','aim-os-v05/patch-aim-mesh-v05.py','patches/patch-enrollment-http-v8.py']

def archive(tmp_path,source=b'code',windows=b'code',duplicate=False):
    tar=io.BytesIO()
    with tarfile.open(fileobj=tar,mode='w:gz') as sealed:
        for name in REQUIRED+([REQUIRED[0]] if duplicate else []):
            item=tarfile.TarInfo(name);item.size=4;sealed.addfile(item,io.BytesIO(b'code'))
    win=io.BytesIO()
    with zipfile.ZipFile(win,'w') as sealed:
        for name in REQUIRED:sealed.writestr(name,windows)
    path=tmp_path/'payload.zip'
    with zipfile.ZipFile(path,'w') as outer:
        outer.writestr('installers/linux/payload/aim-os-shared-core-v08.tar.gz',tar.getvalue())
        outer.writestr('installers/windows-vm/payload/aim-os-shared-core-v08.zip',win.getvalue())
        outer.writestr('core/'+REQUIRED[0],source)
    return path

@pytest.mark.parametrize('source,windows,message',[(b'stale',b'code','differs from source'),(b'code',b'new!','differs from source')])
def test_sealed_core_must_match_checked_source(tmp_path,source,windows,message):
    with zipfile.ZipFile(archive(tmp_path,source,windows)) as z:
        with pytest.raises(validator.ValidationError,match=message):validator.validate_sealed_shared_cores(z,validator.index_zip(z,'fixture'),'')

def test_duplicate_linux_member_is_rejected(tmp_path):
    with zipfile.ZipFile(archive(tmp_path,duplicate=True)) as z:
        with pytest.raises(validator.ValidationError,match='duplicate path'):validator.validate_sealed_shared_cores(z,validator.index_zip(z,'fixture'),'')

def test_matching_seals_are_accepted(tmp_path):
    with zipfile.ZipFile(archive(tmp_path)) as z:
        assert set(validator.validate_sealed_shared_cores(z,validator.index_zip(z,'fixture'),''))=={'linux','windows'}
