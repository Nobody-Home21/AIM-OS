#!/usr/bin/env python3
"""Regression tests for nodev-aware allocation, independent of CAP_MKNOD/network."""
import importlib.util
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

SOURCE = Path(__file__).with_name('allocate-chroot-workdir.py')
spec = importlib.util.spec_from_file_location('aim_chroot_allocator', SOURCE)
allocator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(allocator)


class ChrootWorkdirAllocationTests(unittest.TestCase):
    def test_defaults_prefer_native_linux_state_not_windows_or_tmp(self):
        self.assertTrue(allocator.DEFAULT_CANDIDATES[0].startswith('/var/lib/'))
        self.assertNotIn('/mnt/c', allocator.DEFAULT_CANDIDATES)
        self.assertEqual(allocator.DEFAULT_CANDIDATES[-1], '/tmp')

    @unittest.skipUnless(os.geteuid() == 0, 'root-owned workdir contract')
    def test_rejects_nodev_candidate_and_uses_verified_alternative(self):
        with tempfile.TemporaryDirectory(prefix='aim-allocator-tests-') as temp:
            first, second = (Path(temp) / 'first'), (Path(temp) / 'second')
            visited = []

            def fake_probe(path):
                visited.append(path)
                if path.parent == first:
                    raise allocator.WorkspaceError('filesystem is mounted nodev')

            work, issues = allocator.allocate('runtime', [str(first), str(second)], probe=fake_probe)
            self.addCleanup(lambda: work.rmdir() if work.exists() else None)
            self.assertEqual(work.parent, second)
            self.assertEqual(len(visited), 2)
            self.assertEqual(len(issues), 1)
            self.assertIn('nodev', issues[0])
            self.assertEqual(list(first.iterdir()), [])
            self.assertEqual(stat.S_IMODE(work.stat().st_mode), 0o700)

    @unittest.skipUnless(os.geteuid() == 0, 'root-owned workdir contract')
    def test_failed_explicit_candidate_is_not_silently_replaced(self):
        with tempfile.TemporaryDirectory(prefix='aim-allocator-tests-') as temp:
            base = Path(temp) / 'explicit'
            with self.assertRaises(allocator.WorkspaceError) as cm:
                allocator.allocate('runtime', [str(base)], probe=lambda _: (_ for _ in ()).throw(allocator.WorkspaceError('open EACCES')))
            self.assertIn('open EACCES', str(cm.exception))
            self.assertEqual(list(base.iterdir()), [])

    def test_nodev_mount_flag_fails_before_mknod(self):
        with tempfile.TemporaryDirectory(prefix='aim-allocator-tests-') as temp:
            with mock.patch.object(allocator.os, 'statvfs', return_value=SimpleNamespace(f_flag=getattr(os, 'ST_NODEV', 4))):
                with mock.patch.object(allocator, 'probe_character_device', side_effect=AssertionError('never called')):
                    with self.assertRaisesRegex(allocator.WorkspaceError, 'nodev'):
                        allocator.probe_workspace(Path(temp))

    def test_noexec_mount_flag_fails_before_mknod(self):
        with tempfile.TemporaryDirectory(prefix='aim-allocator-tests-') as temp:
            with mock.patch.object(allocator.os, 'statvfs', return_value=SimpleNamespace(f_flag=getattr(os, 'ST_NOEXEC', 8))):
                with self.assertRaisesRegex(allocator.WorkspaceError, 'noexec'):
                    allocator.probe_workspace(Path(temp))

    def test_mknod_success_but_open_denied_is_not_treated_as_valid(self):
        with tempfile.TemporaryDirectory(prefix='aim-allocator-tests-') as temp:
            null_probe = Path(temp) / '.aim-chroot-dev-null-probe'
            def fake_mknod(path, *_args):
                Path(path).touch()
            real_lstat = os.lstat
            def fake_lstat(path):
                if str(path) == str(null_probe):
                    return SimpleNamespace(st_mode=stat.S_IFCHR | 0o600, st_rdev=os.makedev(1, 3))
                return real_lstat(path)
            with mock.patch.object(allocator.os, 'mknod', side_effect=fake_mknod):
                with mock.patch.object(allocator.os, 'lstat', side_effect=fake_lstat):
                    with mock.patch.object(allocator.os, 'open', side_effect=PermissionError(13, 'Permission denied')):
                        with self.assertRaisesRegex(allocator.WorkspaceError, 'cannot create/open.*nodev'):
                            allocator.probe_character_device(Path(temp))
            self.assertFalse(null_probe.exists(), 'failed probe must not leave fabricated nodes')

    def test_fake_regular_file_device_rejected(self):
        with tempfile.TemporaryDirectory(prefix='aim-allocator-tests-') as temp:
            def fake_mknod(path, *_args):
                Path(path).touch()
            with mock.patch.object(allocator.os, 'mknod', side_effect=fake_mknod):
                with self.assertRaisesRegex(allocator.WorkspaceError, 'did not produce'):
                    allocator.probe_character_device(Path(temp))

    @unittest.skipUnless(os.geteuid() == 0, 'root-owned workdir contract')
    def test_symlink_candidate_rejected_and_never_modified(self):
        with tempfile.TemporaryDirectory(prefix='aim-allocator-tests-') as temp:
            source = Path(temp) / 'real'
            source.mkdir()
            alias = Path(temp) / 'alias'
            alias.symlink_to(source, target_is_directory=True)
            with self.assertRaises(allocator.WorkspaceError) as cm:
                allocator.allocate('wheelhouse', [str(alias)], probe=lambda _: None)
            self.assertIn('symlink', str(cm.exception))
            self.assertEqual(list(source.iterdir()), [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
