"""Portable self-check for the Windows preflight; no WSL/Pwsh needed."""
import base64
import hashlib
import json
from pathlib import Path
import re
import unittest
import zipfile

ROOT = Path(__file__).resolve().parent.parent
WRAPPERS = ('Build-AIMOS-ISO-Windows.ps1', 'Build-AIMOS-ISO-Windows-r49.ps1')


def ps_command_contract(source):
    match = re.search(r'\$script:LinuxCommandPaths\s*=\s*@\{(.*?)\}', source, re.S)
    if not match:
        raise AssertionError('command map missing')
    pairs = re.findall(r"(?m)^\s*'([^']+)'\s*=\s*'(/[^']+)'", match.group(1))
    commands = dict(pairs)
    if len(commands) != len(pairs):
        raise AssertionError('duplicate keys in command path map')
    required = []
    for expr in (r'\$requiredLinuxCommands\s*=\s*@\((.*?)\)',
                 r'\$requiredLinuxCommands\s*\+=\s*@\((.*?)\)'):
        block = re.search(expr, source, re.S)
        if not block:
            raise AssertionError('required commands block missing')
        required.extend(re.findall(r"'([^']+)'", block.group(1)))
    return commands, required


class BuilderContract(unittest.TestCase):
    def test_linux_startup_dependencies_are_covered_by_windows_preflight(self):
        linux = (ROOT / 'linux-builder/build-aimos-iso.sh').read_text()
        commands = re.search(r'for c in (bash env .*?); do', linux).group(1).split()
        self.assertLess(linux.index('for c in bash env '), linux.index('bash "$SCRIPT_DIR/selftest-builder.sh"'))
        for wrapper in WRAPPERS:
            mapping, required = ps_command_contract((ROOT / wrapper).read_text())
            self.assertEqual(set(commands) - set(required), set())
            self.assertEqual(set(commands) - mapping.keys(), set())

    def test_windows_entrypoints_are_identical(self):
        self.assertEqual(*[(ROOT / w).read_bytes() for w in WRAPPERS])

    def test_git_and_every_required_command_mapped(self):
        for name in WRAPPERS:
            with self.subTest(name=name):
                data = (ROOT / name).read_text()
                mapping, required = ps_command_contract(data)
                self.assertEqual(mapping.get('git'), '/usr/bin/git')
                self.assertIn('git', required)
                self.assertGreaterEqual(len(required), 20)
                self.assertEqual(set(required) - mapping.keys(), set())
                apt_block = re.search(r'\$requiredAptPackages\s*=\s*@\((.*?)\)', data, re.S)
                self.assertIsNotNone(apt_block)
                self.assertIn('git', re.findall(r"'([^']+)'", apt_block.group(1)))

    def test_accelerator_profiles_are_additive_caches(self):
        script = (ROOT / 'linux-builder/build-aimos-iso.sh').read_text()
        self.assertIn('compute-cpu.txt', script)
        self.assertIn('[[ "$COMPUTE_BUNDLE" != cpu ]]', script)
        self.assertIn('[[ "$COMPUTE_BUNDLE" == cuda ]]', script)
        build = (ROOT / 'linux-builder/tools/build-runtime-bundle.sh').read_text()
        self.assertIn('-DGGML_CUDA=OFF', build)
        self.assertIn('portable_cpu', build)

    def test_runtime_build_failures_preserve_diagnostic_evidence(self):
        builder = (ROOT / 'linux-builder/build-aimos-iso.sh').read_text()
        runtime = (ROOT / 'linux-builder/tools/build-runtime-bundle.sh').read_text()
        self.assertIn('AIM_RUNTIME_DIAGNOSTICS_DIR', builder)
        self.assertIn('RUNTIME_DIAG_DIR="$(mktemp -d', builder)
        self.assertIn('AIM OS runtime-build diagnostics were retained at:', builder)
        self.assertIn('runtime_stage cmake-configure chroot', runtime)
        self.assertIn('runtime_stage cmake-build chroot', runtime)
        self.assertIn('CMakeConfigureLog.yaml', runtime)
        self.assertIn('RUNTIME_DIAGNOSTICS_DIR:', runtime)
        self.assertIn('trap on_runtime_error ERR', runtime)
        for name in WRAPPERS:
            script = (ROOT / name).read_text()
            self.assertIn('runtime-diagnostics.*', script)
            self.assertIn('CMake configuration log:', script)
        self.assertTrue((ROOT / 'linux-builder/tools/test-build-runtime-bundle.py').is_file())

    def test_target_chroot_device_preflight_is_mandatory_in_both_paths(self):
        helpers = (ROOT / 'linux-builder/tools/verify-target-chroot.sh').read_text()
        runtime = (ROOT / 'linux-builder/tools/build-runtime-bundle.sh').read_text()
        wheelhouse = (ROOT / 'linux-builder/tools/build-aim-wheelhouse.sh').read_text()
        self.assertIn('mknod -m 666', helpers)
        self.assertIn('stat -c', helpers)
        self.assertIn('if ! ( : < "$target" )', helpers)
        self.assertIn('nodev', helpers)
        self.assertIn('/usr/bin/ninja', helpers)
        self.assertIn('/bin/sh', helpers)
        self.assertIn('target-chroot-preflight', runtime)
        self.assertIn('target-workspace-selection', runtime)
        self.assertIn('allocate-chroot-workdir.py" runtime', runtime)
        self.assertIn('allocate-chroot-workdir.py" wheelhouse', wheelhouse)
        allocator = (ROOT / 'linux-builder/tools/allocate-chroot-workdir.py').read_text()
        self.assertIn('os.mknod', allocator)
        self.assertIn('os.open', allocator)
        self.assertIn('ST_NODEV', allocator)
        self.assertIn('ST_NOEXEC', allocator)
        self.assertIn('verify-target-chroot.sh" "$ROOTFS" --toolchain', runtime)
        self.assertIn('verify-target-chroot.sh" "$ROOTFS" --devices-only', wheelhouse)

    def test_embedded_builder_hash_and_wrapper_are_consistent(self):
        script = (ROOT / WRAPPERS[0]).read_text()
        hash_match = re.search(r"\$script:EmbeddedPayloadSha256\s*=\s*'([0-9a-f]{64})'", script)
        data_match = re.search(r"\$script:EmbeddedBuilderPayloadBase64\s*=\s*@'\s*(.*?)\s*'@", script, re.S)
        self.assertIsNotNone(hash_match)
        self.assertIsNotNone(data_match)
        data = base64.b64decode(re.sub(r'\s', '', data_match.group(1)), validate=True)
        self.assertEqual(hashlib.sha256(data).hexdigest(), hash_match.group(1))
        self.assertEqual(data, (ROOT / 'embedded-linux-builder-r49.zip').read_bytes())
        with zipfile.ZipFile(ROOT / 'embedded-linux-builder-r49.zip') as archive:
            self.assertIn('build-aimos-iso.sh', archive.namelist())
            self.assertEqual(archive.read('build-aimos-iso.sh'), (ROOT / 'linux-builder/build-aimos-iso.sh').read_bytes())
            self.assertEqual(archive.read('tools/build-runtime-bundle.sh'), (ROOT / 'linux-builder/tools/build-runtime-bundle.sh').read_bytes())
            self.assertEqual(archive.read('tools/test-build-runtime-bundle.py'), (ROOT / 'linux-builder/tools/test-build-runtime-bundle.py').read_bytes())
            self.assertEqual(archive.read('tools/verify-target-chroot.sh'), (ROOT / 'linux-builder/tools/verify-target-chroot.sh').read_bytes())
            for name in ('tools/allocate-chroot-workdir.py', 'tools/test-allocate-chroot-workdir.py', 'tools/build-aim-wheelhouse.sh'):
                self.assertEqual(archive.read(name), (ROOT / 'linux-builder' / name).read_bytes())

    def test_manifest_checksums_derived_from_contents(self):
        manifest = json.loads((ROOT / 'builder-manifest.json').read_text())
        shell = (ROOT / WRAPPERS[0]).read_bytes()
        self.assertEqual(manifest['windows_wrapper_sha256'], hashlib.sha256(shell).hexdigest())
        entries = (ROOT / 'CHECKSUMS.sha256').read_text().splitlines()
        checks = {}
        for row in entries:
            digest, path = row.split('  ', 1)
            self.assertNotIn(path, checks)
            checks[path] = digest
        files = {str(p.relative_to(ROOT)).replace('\\', '/') for p in ROOT.rglob('*') if p.is_file() and p.name != 'CHECKSUMS.sha256' and not {'__pycache__','.git','.pytest_cache'} & set(p.parts)}
        self.assertEqual(set(checks), files)
        for path, digest in checks.items():
            self.assertEqual(hashlib.sha256((ROOT / path).read_bytes()).hexdigest(), digest, path)
        self.assertEqual(set(manifest['files']), files)


if __name__ == '__main__':
    unittest.main(verbosity=2)
