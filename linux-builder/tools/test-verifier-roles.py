#!/usr/bin/env python3
"""Run final-verifier checks against the actual rendered firstboot template."""
from pathlib import Path
import os
import subprocess
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]


class VerifierRoles(unittest.TestCase):
    def checks(self):
        source=(ROOT/'verify-iso.sh').read_text()
        start=source.index("if grep -Eq '@@(DEBIAN_SUITE|DEBIAN_MIRROR)@@'")
        end=source.index('xorriso ',start)
        return source[start:end]

    def run_checks(self,text):
        with tempfile.TemporaryDirectory(prefix='aim verifier roles ') as td:
            path=Path(td)/'firstboot-r27.sh';path.write_text(text)
            result=subprocess.run(['bash','-c','set -Eeuo pipefail\n'+self.checks()],env={**os.environ,'TMP':td},capture_output=True,text=True)
            return result

    def rendered(self):
        return (ROOT/'installer/aim-os-firstboot.sh').read_text().replace('@@DEBIAN_SUITE@@','trixie').replace('@@DEBIAN_MIRROR@@','https://deb.debian.org/debian')

    def test_current_explicit_role_template_passes_actual_media_checks(self):
        result=self.run_checks(self.rendered())
        self.assertEqual(result.returncode,0,result.stderr)

    def test_implicit_solo_is_rejected(self):
        result=self.run_checks(self.rendered()+'\nROLE=solo\n')
        self.assertNotEqual(result.returncode,0)
        self.assertIn('implicit Solo',result.stderr)

    def test_missing_profile_validation_is_rejected(self):
        result=self.run_checks(self.rendered().replace('aim-os-role verify','aim-os-role status'))
        self.assertNotEqual(result.returncode,0)
        self.assertIn('profile postcondition',result.stderr)

    def test_unrendered_target_suite_is_rejected(self):
        result=self.run_checks((ROOT/'installer/aim-os-firstboot.sh').read_text())
        self.assertNotEqual(result.returncode,0)
        self.assertIn('unexpanded APT marker',result.stderr)


if __name__=='__main__':unittest.main(verbosity=2)
