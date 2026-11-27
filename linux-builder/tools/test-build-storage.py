#!/usr/bin/env python3
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import build_storage as storage
import download_slim_packages as downloader


class StorageTests(unittest.TestCase):
    def test_low_space_is_rejected_before_allocation(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(storage, 'filesystem', return_value='ext4'), patch.object(storage.os, 'statvfs', return_value=SimpleNamespace(f_bavail=1, f_frsize=4096, f_files=10000, f_favail=9000)):
                with self.assertRaisesRegex(ValueError, 'Insufficient disk space'):
                    storage.allocate('iso', [td])
            self.assertEqual(list(Path(td).iterdir()), [])

    def test_tmpfs_rejected_even_with_sufficient_capacity(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(storage, 'filesystem', return_value='tmpfs'):
                with self.assertRaisesRegex(ValueError, 'not tmpfs'):
                    storage.allocate('slim', [td])
            self.assertEqual(list(Path(td).iterdir()), [])

    def test_same_filesystem_demands_are_added(self):
        with tempfile.TemporaryDirectory() as td:
            info=SimpleNamespace(f_bavail=150, f_frsize=1, f_files=10000, f_favail=9000)
            with patch.object(storage.os, 'statvfs', return_value=info):
                with self.assertRaisesRegex(ValueError, 'Insufficient'):
                    storage.check_space([(td,100),(td,100)], reserve=0)

    def test_inode_exhaustion_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(storage.os, 'statvfs', return_value=SimpleNamespace(f_bavail=100000000, f_frsize=4096, f_files=10000, f_favail=2)):
                with self.assertRaisesRegex(ValueError, 'free inodes'):
                    storage.check_space([(td,1)])

    def test_fallback_skips_ram_filesystem_and_uses_private_disk_workdir(self):
        with tempfile.TemporaryDirectory() as td:
            first=Path(td)/'first';second=Path(td)/'second'
            with patch.object(storage, 'filesystem', side_effect=lambda p:'tmpfs' if Path(p)==first else 'ext4'), patch.object(storage, 'check_space'):
                result=storage.allocate('slim',[str(first),str(second)])
            self.assertEqual(result.parent,second)
            self.assertEqual(stat.S_IMODE(result.stat().st_mode),0o700)
            self.assertFalse(list(first.iterdir()))

    def test_explicit_override_does_not_fall_back(self):
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ,{'AIM_BUILD_WORK_BASE':td}), patch.object(storage,'filesystem',return_value='tmpfs'):
            with self.assertRaisesRegex(ValueError,'No usable build workspace'):
                storage.allocate('iso')

    def test_symlink_base_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            base=Path(td)/'link';base.symlink_to(td)
            with self.assertRaisesRegex(ValueError,'symlink'):
                storage.allocate('iso',[str(base)])


class AptTests(unittest.TestCase):
    def test_isolated_status_and_configuration(self):
        with tempfile.TemporaryDirectory(prefix='apt config space ') as td, tempfile.NamedTemporaryFile(suffix='.gpg') as key_file:
            root=Path(td)/'private';key=Path(key_file.name)
            config=downloader.configuration(root,'trixie','https://deb.debian.org/debian',key)
            text=config.read_text()
            self.assertIn(str(root/'state/status'),text)
            self.assertEqual((root/'state/status').read_bytes(),b'')
            self.assertIn(str(root/'etc/apt/apt.conf.d'),text)
            self.assertIn('AllowUnauthenticated "false"',text)
            self.assertNotIn('/var/lib/dpkg/status',text)
            self.assertIn('signed-by=',(root/'etc/apt/sources.list').read_text())

    def test_plan_preserves_all_dependency_archives(self):
        plan=downloader.plan_archives("Reading...\n'http://example/a.deb' a_1_amd64.deb 123 SHA256:abcd\n'http://example/b.deb' b_1_all.deb 456 SHA256:efgh\n")
        self.assertEqual(sum(x['bytes'] for x in plan),579)
        self.assertEqual(len(plan),2)

    def test_empty_and_unsafe_plans_fail_closed(self):
        for text in ('',"'http://example/x' ../escape.deb 12 SHA256:abcd"):
            with self.subTest(text=text),self.assertRaises(ValueError):
                downloader.plan_archives(text)

    def test_capacity_failure_prevents_package_download(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);key=root/'key.gpg';key.touch();out=root/'output';out.mkdir();cache=root/'cache';cache.mkdir()
            result=SimpleNamespace(stdout="'http://example/a.deb' a_1_amd64.deb 123 SHA256:abcd\n")
            with patch.object(downloader.subprocess,'run',return_value=result) as run,patch.object(downloader,'check_space',side_effect=ValueError('Insufficient disk space')):
                with self.assertRaisesRegex(ValueError,'Insufficient'):
                    downloader.download(root/'apt','trixie','https://deb.debian.org/debian',['hello'],out,cache,key)
            self.assertEqual(run.call_count,2)
            for call in run.call_args_list:
                self.assertNotIn('--allow-unauthenticated',call.args[0])
                self.assertIn('APT_CONFIG',call.kwargs['env'])
            self.assertIn('--download-only',run.call_args_list[1].args[0])
            self.assertIn('--print-uris',run.call_args_list[1].args[0])


if __name__=='__main__':unittest.main(verbosity=2)
