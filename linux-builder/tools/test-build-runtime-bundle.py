#!/usr/bin/env python3
"""Isolated runtime-bundle integration tests (mock git/mmdebstrap/chroot, no root/network)."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import zipfile

SCRIPT = Path(__file__).with_name('build-runtime-bundle.sh')
PIN = '7e4c0a96880dae4fc4268ad441f8a6446bd5460a'

GIT = r'''#!/usr/bin/env bash
set -euo pipefail
if [[ "$1" == clone ]]; then
  dst="${@: -1}"; mkdir -p "$dst/.git"
  printf '%s\n' 'mock pinned source' > "$dst/SOURCE.txt"
elif [[ "$1" == -C && "$3" == rev-parse ]]; then
  echo "$AIM_MOCK_COMMIT"
elif [[ "$1" == -C && "$3" == reset ]]; then
  exit 0
elif [[ "$1" == -C && "$3" == clean ]]; then
  exit 0
else
  echo 'Unexpected mocked git operation' >&2; exit 89
fi
'''

MMDEBSTRAP = r'''#!/usr/bin/env bash
set -euo pipefail
if [[ "$AIM_MOCK_STAGE" == bootstrap-failure ]]; then
  echo 'E: Target Debian bootstrap failed (mock)' >&2
  exit 58
fi
target="${@: -2:1}"
mkdir -p -- "$target"
echo 'Mock Debian minimal build environment prepared'
'''

PREFLIGHT = r'''#!/usr/bin/env bash
set -euo pipefail
if [[ "${AIM_MOCK_STAGE:-}" == preflight-failure ]]; then
    echo 'ERROR: AIM OS target Debian chroot: missing real /dev/null device (mock)' >&2
    exit 69
fi
[[ "$2" == --toolchain ]] || exit 68
echo 'Mock Ninja subprocess preflight passed'
'''

CHROOT = r'''#!/usr/bin/env bash
set -euo pipefail
root="$1"; shift
loader_override=0
if [[ "$1" == /usr/bin/env ]]; then
  [[ "$2" == LD_LIBRARY_PATH=/opt/llama.cpp/build/bin ]] || exit 63
  loader_override=1
  shift 2
fi
if [[ "$1" == cmake ]]; then
  if [[ "$2" == -S ]]; then
    mkdir -p -- "$root/opt/llama.cpp/build/CMakeFiles"
    echo 'LLAMA_OPENSSL:BOOL=ON' > "$root/opt/llama.cpp/build/CMakeCache.txt"
    echo 'mock CMakeConfigureLog: section' > "$root/opt/llama.cpp/build/CMakeFiles/CMakeConfigureLog.yaml"
    if [[ "$AIM_MOCK_STAGE" == configure-failure ]]; then
      echo 'CMake Error at vendor/cpp-httplib/CMakeLists.txt:42 (message):' >&2
      echo '  A precise test error: mock toolchain is unavailable' >&2
      echo '-- Configuring incomplete, errors occurred!' >&2
      exit 42
    fi
    echo '-- Configuring done'
  elif [[ "$2" == --build ]]; then
    if [[ "$AIM_MOCK_STAGE" == compile-failure ]]; then
      echo 'FAILED: tools/server/server.cpp.o' >&2
      echo 'fatal error: mock build did not compile' >&2
      exit 47
    fi
    mkdir -p -- "$root/opt/llama.cpp/build/bin"
    for name in llama llama-cli llama-server llama-bench ggml-rpc-server; do
      echo '#!/bin/sh' > "$root/opt/llama.cpp/build/bin/$name"
      chmod +x "$root/opt/llama.cpp/build/bin/$name"
    done
    if [[ "$AIM_MOCK_STAGE" != missing-library ]]; then
      echo 'mock shared ELF' > "$root/opt/llama.cpp/build/bin/libllama-server-impl.so"
    fi
    echo 'mock build completed' 
  else echo 'Unknown mocked cmake subcommand' >&2; exit 60; fi
elif [[ "$1" == /opt/llama.cpp/build/bin/llama-server ]]; then
  if [[ "$loader_override" != 1 ]]; then
    echo 'libllama-server-impl.so: cannot open shared object file: No such file or directory' >&2
    exit 127
  fi
  if [[ "$2" == --version ]]; then echo 'llama-server b10434'; else echo 'CPU backend validated'; fi
elif [[ "$1" == readelf ]]; then
  if [[ "$AIM_MOCK_STAGE" == absolute-rpath ]]; then
    echo '0x000000000000001d (RUNPATH) Library runpath: [/old/staging/bin]'
  else
    echo '0x000000000000001d (RUNPATH) Library runpath: [$ORIGIN]'
  fi
elif [[ "$1" == ldd ]]; then
  [[ "$loader_override" == 1 ]] || exit 127
  if [[ "$AIM_MOCK_STAGE" == unresolved-library ]]; then
    echo 'libbroken.so => not found'; exit 0
  fi
  echo 'linux-vdso.so.1 => /lib64/ld-linux-x86-64.so.2'
elif [[ "$1" == dpkg-query ]]; then
  echo -e 'cmake\t3.31\tamd64'
else echo "Unexpected mock chroot command: $*" >&2; exit 61; fi
'''


class RuntimeBundleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='aimos-runtime-tests-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.run_script_dir = self.base / 'runtime-tools'
        self.run_script_dir.mkdir()
        self.run_script = self.run_script_dir / 'build-runtime-bundle.sh'
        # Runtime pipeline mocks do not create real device nodes. Exercise the
        # production allocator separately; substitute only in this test copy.
        content = SCRIPT.read_text()
        old = '''if [[ -n "$DIAG" ]]; then
  TMP="$(python3 "$HELPER_DIR/allocate-chroot-workdir.py" runtime 2> >(tee "$DIAG/$RUNTIME_STAGE.log" >&2))"
else
  TMP="$(python3 "$HELPER_DIR/allocate-chroot-workdir.py" runtime)"
fi'''
        self.assertIn(old, content)
        content = content.replace(old, 'TMP="$(mktemp -d -t aim-runtime-mock.XXXXXXXX)"')
        self.run_script.write_text(content)
        shutil.copy2(SCRIPT.with_name('verify-runtime-loader.py'), self.run_script_dir)
        preflight = self.run_script_dir / 'verify-target-chroot.sh'
        preflight.write_text(PREFLIGHT)
        preflight.chmod(0o755)
        self.fake_bin = self.base / 'bin'
        self.fake_bin.mkdir()
        for name, data in [('git', GIT), ('mmdebstrap', MMDEBSTRAP), ('chroot', CHROOT)]:
            tool = self.fake_bin / name
            tool.write_text(data)
            tool.chmod(0o755)
        self.payload = self.base / 'aim.zip'
        with zipfile.ZipFile(self.payload, 'w') as archive:
            archive.writestr('AIM-OS/core/aim-os-v05/bin/aim-os-node-helper-v05',
                "LLAMA_CPP_ORIGIN = 'https://github.com/ggml-org/llama.cpp.git'\n"
                "LLAMA_CPP_RELEASE = 'b10434'\n"
                f"LLAMA_CPP_COMMIT = '{PIN}'\n")
        self.output = self.base / 'output'
        self.diagnostics = self.base / 'diagnostics'
        self.cache = self.base / 'cache'

    def run_bundle(self, stage):
        env = os.environ.copy()
        env.update({
            'PATH': str(self.fake_bin) + os.pathsep + env['PATH'],
            'AIM_RUNTIME_DIAGNOSTICS_DIR': str(self.diagnostics),
            'AIM_MOCK_STAGE': stage,
            'AIM_MOCK_COMMIT': PIN,
        })
        return subprocess.run(['bash', str(self.run_script), 'trixie',
            'https://deb.debian.org/debian', str(self.payload),
            str(self.output), str(self.cache)],
            env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)

    def test_configure_error_survives_chroot_cleanup(self):
        p = self.run_bundle('configure-failure')
        self.assertEqual(p.returncode, 42, p.stderr)
        self.assertIn("stage 'cmake-configure' failed", p.stderr)
        self.assertIn('A precise test error', p.stderr)
        self.assertIn('RUNTIME_DIAGNOSTICS_DIR:', p.stderr)
        self.assertIn('CMake Error at', (self.diagnostics / 'cmake-configure.log').read_text())
        self.assertIn('LLAMA_OPENSSL', (self.diagnostics / 'CMakeCache.txt').read_text())
        self.assertTrue((self.diagnostics / 'CMakeFiles/CMakeConfigureLog.yaml').is_file())
        self.assertIn(PIN, (self.diagnostics / 'runtime-source.txt').read_text())

    def test_preflight_error_has_specific_stage_and_never_starts_cmake(self):
        p = self.run_bundle('preflight-failure')
        self.assertEqual(p.returncode, 69, p.stderr)
        self.assertIn("stage 'target-chroot-preflight' failed", p.stderr)
        self.assertIn('missing real /dev/null', p.stderr)
        log = (self.diagnostics / 'target-chroot-preflight.log').read_text()
        self.assertIn('missing real /dev/null', log)
        self.assertFalse((self.diagnostics / 'cmake-configure.log').exists())

    def test_compile_error_survives_chroot_cleanup(self):
        p = self.run_bundle('compile-failure')
        self.assertEqual(p.returncode, 47, p.stderr)
        self.assertIn("stage 'cmake-build' failed", p.stderr)
        self.assertIn('fatal error: mock build did not compile', p.stderr)
        self.assertIn('FAILED:', (self.diagnostics / 'cmake-build.log').read_text())

    def test_bootstrap_error_not_reported_as_cmake(self):
        p = self.run_bundle('bootstrap-failure')
        self.assertEqual(p.returncode, 58, p.stderr)
        self.assertIn("stage 'target-debian-bootstrap' failed", p.stderr)
        self.assertIn('Target Debian bootstrap failed', (self.diagnostics / 'target-debian-bootstrap.log').read_text())
        self.assertFalse((self.diagnostics / 'cmake-configure.log').exists())

    def test_missing_library_is_detected_before_runtime_launch(self):
        p = self.run_bundle('missing-library')
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn('Missing built server implementation library', p.stderr)
        self.assertFalse((self.diagnostics / 'runtime-version.log').exists())
        self.assertTrue((self.diagnostics / 'shared-library-verification.log').exists())

    def test_absolute_rpath_is_not_hidden_by_chroot_library_override(self):
        p = self.run_bundle('absolute-rpath')
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn('expected origin-only ELF RPATH/RUNPATH', p.stderr)
        self.assertFalse((self.diagnostics / 'runtime-version.log').exists())

    def test_missing_transitive_library_is_rejected_before_launch(self):
        p = self.run_bundle('unresolved-library')
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn('Unresolved target Debian loader closure', p.stderr)
        self.assertFalse((self.diagnostics / 'runtime-version.log').exists())

    def test_success_preserves_pinned_cpu_contract_and_hashes(self):
        p = self.run_bundle('success')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('verified portable CPU runtime', p.stdout)
        self.assertIn('Mock Ninja subprocess preflight passed', (self.diagnostics / 'target-chroot-preflight.log').read_text())
        for filename in ('llama', 'llama-server', 'llama-cli', 'ggml-rpc-server'):
            self.assertTrue((self.output / 'llama.cpp/build/bin' / filename).is_file())
        self.assertTrue((self.output / 'llama.cpp/build/bin/libllama-server-impl.so').is_file())
        self.assertIn('Validated 6 runtime ELF files', (self.diagnostics / 'shared-library-verification.log').read_text())
        self.assertTrue((self.output / 'llama.cpp/.aim-os-build-provenance.json').is_file())
        self.assertIn(PIN, (self.output / 'source-pin.json').read_text())
        self.assertEqual(0, subprocess.run(['sha256sum', '-c', 'SHA256SUMS'],
            cwd=self.output, stdout=subprocess.DEVNULL).returncode)


if __name__ == '__main__':
    unittest.main(verbosity=2)
