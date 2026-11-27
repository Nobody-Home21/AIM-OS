#!/usr/bin/env python3
"""Unprivileged safety tests for real target chroot device preflight.

Normal-path chroot + mknod integration needs WSL2 root with Linux FS; the
runtime-bundle unit tests separately mock its success/error orchestration.
"""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).with_name('verify-target-chroot.sh')

class TargetChrootPreflightTest(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory(prefix='aim-target-chroot-')
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name) / 'rootfs'
        (self.root / 'dev').mkdir(parents=True)

    def run_helper(self, env=None, mode='--devices-only'):
        return subprocess.run(['bash', str(SCRIPT), str(self.root), mode],
            env=env, capture_output=True, text=True, timeout=10)

    def test_symlink_null_rejected_before_running_any_chroot_commands(self):
        (self.root / 'dev/null').symlink_to('/dev/null')
        result = self.run_helper()
        self.assertEqual(result.returncode, 1)
        self.assertIn('symlink', result.stderr)

    def test_regular_file_null_rejected_without_overwrite(self):
        node = self.root / 'dev/null'
        node.write_text('important-user-data')
        result = self.run_helper()
        self.assertEqual(result.returncode, 1)
        self.assertIn('not a character device', result.stderr)
        self.assertEqual('important-user-data', node.read_text())

    def test_refuses_symlink_dev_directory(self):
        (self.root / 'dev').rmdir()
        (self.root / 'dev').symlink_to('/dev')
        result = self.run_helper()
        self.assertEqual(result.returncode, 1)
        self.assertIn('/dev is a symlink', result.stderr)

    def test_mknod_refusal_reports_correct_next_action(self):
        with tempfile.TemporaryDirectory(prefix='aim-fake-mknod-') as commands:
            mknod = Path(commands) / 'mknod'
            mknod.write_text('#!/bin/sh\necho MOCK_MKNOD_DENIED >&2\nexit 78\n')
            mknod.chmod(0o755)
            env = dict(os.environ, PATH=commands + os.pathsep + os.environ['PATH'])
            result = self.run_helper(env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn('Cannot create /dev/null', result.stderr)
        self.assertIn('Do not substitute a regular file', result.stderr)

    def test_invalid_input_never_modifies_host_root(self):
        result = subprocess.run(['bash', str(SCRIPT), '/', '--toolchain'],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2)

if __name__ == '__main__':
    unittest.main(verbosity=2)
