#!/usr/bin/env python3
"""Real ELF loader regression: emulate missing /proc origin discovery in a child."""
from pathlib import Path
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(sys.platform == 'linux' and platform.machine() == 'x86_64'
                     and shutil.which('cc'), 'Requires Linux x86-64 and a C compiler')
class RuntimeOrigin(unittest.TestCase):
    def test_proc_less_origin_failure_and_scoped_library_path(self):
        with tempfile.TemporaryDirectory(prefix='aim ELF origin ') as td:
            root = Path(td)
            (root / 'library.c').write_text('int probe(void) { return 0; }\n')
            (root / 'main.c').write_text('int probe(void); int main(void) { return probe(); }\n')
            fixture = Path(__file__).with_name('fixtures') / 'deny-origin.c'
            for args in (
                ['cc', str(fixture), '-o', str(root / 'deny-origin')],
                ['cc', '-fPIC', '-shared', str(root / 'library.c'), '-o', str(root / 'libaim-probe.so')],
                ['cc', str(root / 'main.c'), '-L' + td, '-laim-probe', '-Wl,-rpath,$ORIGIN', '-o', str(root / 'probe')],
            ):
                subprocess.run(args, check=True, capture_output=True, text=True)
            clean = {k: v for k, v in os.environ.items() if k not in ('LD_LIBRARY_PATH', 'LD_PRELOAD')}
            plain = subprocess.run([str(root / 'probe')], env=clean, capture_output=True, text=True)
            self.assertEqual(plain.returncode, 0, plain.stderr)
            missing = subprocess.run([str(root / 'deny-origin'), str(root / 'probe')],
                                     env=clean, capture_output=True, text=True)
            if missing.returncode == 3:
                self.skipTest('Host forbids child seccomp filters: ' + missing.stderr)
            self.assertEqual(missing.returncode, 127, missing.stderr)
            self.assertIn('libaim-probe.so: cannot open shared object file', missing.stderr)
            recovered = subprocess.run([str(root / 'deny-origin'), '/usr/bin/env',
                                        'LD_LIBRARY_PATH=' + td, str(root / 'probe')],
                                       env=clean, capture_output=True, text=True)
            self.assertEqual(recovered.returncode, 0, recovered.stderr)
            # The probe-only override is not needed after ordinary relocation.
            moved = root / 'relocated bin'
            moved.mkdir()
            for name in ('probe', 'libaim-probe.so'):
                shutil.copy2(root / name, moved / name)
            relocated = subprocess.run([str(moved / 'probe')], env=clean,
                                       capture_output=True, text=True)
            self.assertEqual(relocated.returncode, 0, relocated.stderr)


if __name__ == '__main__':
    unittest.main(verbosity=2)
