#!/usr/bin/env python3
"""Exercise early dependency failures through the real ISO entrypoint."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

BUILDER = Path(__file__).resolve().parents[1] / 'build-aimos-iso.sh'


class BuildDependencies(unittest.TestCase):
    def test_readable_sources_do_not_need_executable_zip_permissions(self):
        with tempfile.TemporaryDirectory(prefix='aim extracted source ') as td:
            source = Path(td) / 'linux-builder'
            shutil.copytree(BUILDER.parent, source, ignore=shutil.ignore_patterns('__pycache__'))
            for path in source.rglob('*'):
                if path.is_file():
                    path.chmod(0o644)
            result = subprocess.run(['/bin/bash', str(source / 'selftest-builder.sh')],
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_empty_release_inventory_does_not_fire_error_trap(self):
        # Exercise the actual process-substitution filter, including Bash ERR
        # inheritance. Debian suite fallback must remain usable on empty matches.
        closing = next(line for line in BUILDER.read_text().splitlines()
                       if 'done < <(' in line and 'ISO_FILE_LIST' in line)
        with tempfile.TemporaryDirectory(prefix='aim suite fallback ') as td:
            inventory = Path(td) / 'files.txt'
            inventory.write_text('/.disk/info\n/install.amd/initrd.gz\n')
            script = ("set -Eeuo pipefail\ntrap 'echo UNEXPECTED_ERROR >&2; exit 9' ERR\n"
                      'ISO_FILE_LIST="$1"\nwhile read -r release_path; do printf "%s\\n" "$release_path";\n'
                      + closing + '\nprintf "fallback reached\\n"\n')
            result = subprocess.run(['/bin/bash', '-c', script, 'probe', str(inventory)],
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, 'fallback reached\n')
            self.assertEqual(result.stderr, '')

    def test_runtime_diagnostics_are_outside_disposable_publish_stage(self):
        assignment = next(line for line in BUILDER.read_text().splitlines()
                          if line.startswith('RUNTIME_DIAG_DIR="$(mktemp'))
        with tempfile.TemporaryDirectory(prefix='aim diagnostic ') as td:
            root = Path(td)
            stage = root / '.aimos-publish.test'
            stage.mkdir()
            final = root / 'requested image.iso'
            result = subprocess.run(['/bin/bash', '-eu', '-c',
                                     assignment + '; printf "%s" "$RUNTIME_DIAG_DIR"'],
                                    env={**os.environ, 'FINAL_OUTPUT': str(final),
                                         'OUTPUT': str(stage / final.name)},
                                    capture_output=True, text=True, check=True)
            diagnostic = Path(result.stdout)
            shutil.rmtree(stage)
            self.assertEqual(diagnostic.parent, root)
            self.assertTrue(diagnostic.is_dir())
            self.assertTrue(diagnostic.name.startswith(final.name + '.runtime-diagnostics.'))

    def test_missing_utilities_fail_before_selftest_or_artifact_creation(self):
        # The old builder returned 127 from selftest-builder.sh when awk was
        # absent. Other stage-only dependencies must also fail before work starts.
        required = re.search(r'for c in (bash env .*?); do', BUILDER.read_text()).group(1).split()
        for missing in ('awk', 'git', 'tee', 'mknod', 'findmnt', 'head', 'cut'):
            with self.subTest(missing=missing), tempfile.TemporaryDirectory(prefix='aim build ') as td:
                root = Path(td)
                binaries = root / 'bin'
                binaries.mkdir()
                for name in required:
                    if name != missing:
                        (binaries / name).symlink_to(shutil.which(name) or '/usr/bin/true')
                for filename in ('base.iso', 'app.zip'):
                    (root / filename).touch()
                result = subprocess.run(
                    ['/bin/bash', str(BUILDER), '--debian-iso', str(root / 'base.iso'),
                     '--aim-package', str(root / 'app.zip'), '--output', str(root / 'out.iso')],
                    env={**os.environ, 'PATH': str(binaries), 'AIM_ROOT_PASSWORD': 'test-only-password'},
                    text=True, capture_output=True, timeout=15)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn('Missing build dependency: ' + missing, result.stderr)
                self.assertNotIn('command not found', result.stderr)
                self.assertNotIn('selftest-builder.sh:', result.stderr)
                self.assertFalse((root / 'out.iso').exists())
                self.assertFalse(list(root.glob('.aimos-publish.*')))


if __name__ == '__main__':
    unittest.main(verbosity=2)
