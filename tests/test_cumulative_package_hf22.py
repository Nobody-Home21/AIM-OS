"""Self-consistency of cumulative HF19+HF20+HF21+HF22+HF23+HF24+HF25 release source and sealed installers."""
import tarfile, zipfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
CORE=ROOT/'core/aim-os-v05'
NAMES=['py/adaptive_fabric_v56.py','py/cluster_fabric_v06.py',
       'py/central_services_v05.py','py/node_control_v05.py',
       'py/audio_bridge_v21.py','py/streaming_v56.py','py/tool_call_guard_v23.py','patch-aim-mesh-v05.py',
       'systemd/aim-os-audio-cpp.service','bin/aim-os-node-helper-v05','bin/aim-os-openwebui-diagnose']

def test_linux_sealed_core_has_exact_patched_sources():
    archive=ROOT/'installers/linux/payload/aim-os-shared-core-v08.tar.gz'
    with tarfile.open(archive) as tar:
        for name in NAMES:
            member=tar.extractfile('aim-os-v05/'+name)
            assert member is not None
            assert member.read()==(CORE/name).read_bytes(),name

def test_windows_sealed_core_has_exact_patched_sources():
    archive=ROOT/'installers/windows-vm/payload/aim-os-shared-core-v08.zip'
    with zipfile.ZipFile(archive) as z:
        for name in NAMES:
            assert z.read('aim-os-v05/'+name)==(CORE/name).read_bytes(),name

def test_nested_application_contains_complete_cumulative_source():
    path=ROOT/'payload/AIM-OS-0.8.1-v65-HF28-Cumulative.zip'
    with zipfile.ZipFile(path) as z:
        for name in NAMES:
            assert z.read('AIM-OS-0.8.1-v65-HF28-Full-Source/core/aim-os-v05/'+name)==(CORE/name).read_bytes(),name
        assert any(x.endswith('tests/test_enrollment_hf19.py') for x in z.namelist())
        assert any(x.endswith('hotfixes/HF21-AudioCpp/README.md') for x in z.namelist())
        assert any(x.endswith('hotfixes/HF22-GGUF-Metadata/README.md') for x in z.namelist())
        assert any(x.endswith('hotfixes/HF23-Native-Tools/README.md') for x in z.namelist())
        assert any(x.endswith('hotfixes/HF24-Audio-Tool-Routing/README.md') for x in z.namelist())
        assert any(x.endswith('hotfixes/HF25-OpenWebUI-Reliability/README.md') for x in z.namelist())

def test_runtime_install_publishes_optional_audio_but_never_enables_it():
    source=(CORE/'patch-aim-mesh-v05.py').read_text()
    assert "copy_file(pyroot/'audio_bridge_v21.py',pkg/'audio_bridge_v21.py'" in source
    assert "if requested=='collaborator':" in source
    assert "copy_file(root/'systemd'/'aim-os-audio-cpp.service'" in source
    stage=source[source.index("if requested=='collaborator':"):source.index("subprocess.run(['systemctl','daemon-reload'],check=True)")]
    assert 'systemctl' not in stage  # install the unit, but do not enable/start it
    unit=(CORE/'systemd/aim-os-audio-cpp.service').read_text()
    assert 'ConditionFileIsExecutable=/usr/local/bin/audiocpp_server' in unit
    assert 'User=aimmesh' in unit

def test_python_modules_have_both_hotfixes():
    coordinator=(CORE/'py/cluster_fabric_v06.py').read_text()
    node=(CORE/'py/node_control_v05.py').read_text()
    assert 'install_coordinator_audio(app)' in coordinator
    assert 'install_worker_audio(app)' in node
    assert "all-workers-reserved" in (CORE/'py/adaptive_fabric_v56.py').read_text()


def test_hf23_fresh_installs_publish_and_import_tool_guard():
    source=(CORE/'patch-aim-mesh-v05.py').read_text()
    assert "'streaming_v56','tool_call_guard_v23'" in source
    assert "validate_import('aim_mesh.tool_call_guard_v23')" in source
    assert 'from .tool_call_guard_v23' in (CORE/'py/streaming_v56.py').read_text()
    assert 'from .tool_call_guard_v23' in (CORE/'py/node_control_v05.py').read_text()
