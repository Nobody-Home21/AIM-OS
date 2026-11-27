"""Run the real PowerShell wrapper function against a native WSL emulator."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(sys.platform == 'linux' and shutil.which('pwsh'),
                     'Requires Linux and PowerShell to emulate the native wsl.exe child')
class NativeLogging(unittest.TestCase):
    def test_logging_and_native_exit_codes(self):
        with tempfile.TemporaryDirectory(prefix='aim wsl logging ') as td:
            path = Path(td)
            mock = path / 'wsl.exe'
            mock.write_text('''#!/usr/bin/python3
import sys
if sys.argv[1] == 'failure':
 print('args: ' + repr(sys.argv[2:]))
 for i in range(100): print('line-' + str(i))
 print('mock-child: missing-tool: command not found; private-test-password', file=sys.stderr)
 sys.exit(127)
if sys.argv[1] == 'success':
 print('success')
 sys.exit(0)
print('other error', file=sys.stderr)
sys.exit(42)
''')
            mock.chmod(0o700)
            result = subprocess.run(
                ['pwsh', '-NoProfile', '-File', str(Path(__file__).with_name('Test-WslProcess.ps1')),
                 '-TestDirectory', td],
                env={**os.environ, 'PATH': td + os.pathsep + os.environ['PATH']},
                capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('PASS WSL native logging', result.stdout)


if __name__ == '__main__':
    unittest.main(verbosity=2)
