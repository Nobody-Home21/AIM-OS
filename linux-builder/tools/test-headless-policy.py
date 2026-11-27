#!/usr/bin/env python3
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import headless_policy as policy
import download_slim_packages as downloader


class HeadlessPolicy(unittest.TestCase):
    def test_all_preexisting_prohibitions_remain_enforced(self):
        expected={'cups','cups-daemon','cups-browsed','sane-utils','bluez','avahi-daemon','network-manager','task-desktop','pipewire','pulseaudio','xserver-xorg','xserver-xorg-core'}
        self.assertEqual(policy.PROHIBITED,expected)
        for name in expected:
            with self.subTest(name=name),self.assertRaises(ValueError):policy.validate([name+':amd64'])

    def test_compute_libraries_are_allowed(self):
        policy.validate(['nvidia-kernel-dkms','nvidia-vulkan-icd','nvidia-smi','libcuda1','libx11-6','libglx-nvidia0'])

    def test_transitive_xorg_dependency_is_rejected_before_download(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);key=root/'key.gpg';key.touch();output=root/'out';output.mkdir();cache=root/'cache';cache.mkdir()
            result=SimpleNamespace(stdout="'https://example/nvidia-driver.deb' nvidia-driver_1_amd64.deb 1 SHA256:abc\n'https://example/xserver.deb' xserver-xorg-core_1_amd64.deb 1 SHA256:def\n")
            with patch.object(downloader.subprocess,'run',return_value=result) as run,patch.object(downloader,'check_space') as capacity:
                with self.assertRaisesRegex(ValueError,'xserver-xorg-core'):
                    downloader.download(root/'apt','trixie','https://deb.debian.org/debian',['nvidia-driver'],output,cache,key)
            self.assertEqual(run.call_count,2)
            capacity.assert_not_called()

    def test_cli_checks_the_same_names_used_by_final_verification(self):
        with tempfile.TemporaryDirectory() as td:
            names=Path(td)/'repo-names.txt';names.write_text('libcuda1\nxserver-xorg-core\n')
            result=subprocess.run(['python3',str(Path(policy.__file__)),str(names)],text=True,capture_output=True)
            self.assertEqual(result.returncode,1)
            self.assertIn('xserver-xorg-core',result.stderr)
            verifier=(Path(__file__).resolve().parents[1]/'verify-iso.sh').read_text()
            self.assertIn('python3 "$SCRIPT_DIR/tools/headless_policy.py" "$TMP/repo-packages.txt"',verifier)


if __name__=='__main__':unittest.main(verbosity=2)
