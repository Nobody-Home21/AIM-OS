"""Offline sandbox tests; no /opt, /usr/local, or systemd modification."""
from __future__ import annotations
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

PKG=Path(__file__).resolve().parents[1]/'hotfixes/HF26-Surgical-Sanity'
HF24=PKG/'tests/fixtures/hf24-helper'
HF25=PKG/'tests/fixtures/hf25-helper'
HF26=PKG/'bin/aim-os-node-helper-v05'
OLD_STREAM=PKG/'tests/fixtures/hf25-streaming_v56.py'
NEW_STREAM=PKG/'py/streaming_v56.py'

def digest(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()

class InstallerTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='hf26r2-test-')
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.install=self.root/'installed';self.install.mkdir()
        self.helper=self.install/'aim-os-node-helper-v05'
        self.streaming=self.install/'streaming_v56.py'
        self.backs=self.root/'backups'
        self.locks=self.root/'lock';self.locks.mkdir()
        self.package=self.root/'package'
        shutil.copytree(PKG,self.package,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
        scr=self.package/'Apply-HF26-Sanity.sh'
        body=scr.read_text()
        # Inject sandbox-specific paths in the local test copy only.
        body=re.sub(r'SITE=\$\(/opt/aim-mesh/\.venv/bin/python - <<\'PYCODE\'\n.*?\nPYCODE\n\)',f'SITE={self.install}',body,flags=re.S,count=1)
        body=body.replace('/opt/aim-mesh/.venv/bin/python',sys.executable)
        body=body.replace('HELPER_TARGET=/usr/local/sbin/aim-os-node-helper-v05',f'HELPER_TARGET={self.helper}')
        body=body.replace('BACKUPS=/var/lib/aim-os/hf26-sanity-backups',f'BACKUPS={self.backs}')
        body=body.replace('mkdir -p /run/lock\n  exec 9>/run/lock/aim-os-hf26-sanity.lock',f'mkdir -p {self.locks}\n  exec 9>{self.locks}/aim-os-hf26-sanity.lock')
        scr.write_text(body)
        self.script=scr
        self.fakebin=self.root/'fakebin';self.fakebin.mkdir()
        (self.fakebin/'systemctl').write_text('#!/bin/sh\ncase "$1" in is-active) exit 1;; *) echo "UNEXPECTED systemctl" >&2; exit 1;; esac\n')
        (self.fakebin/'systemctl').chmod(0o755)
        self.env=dict(os.environ)
        self.env['PATH']=str(self.fakebin)+os.pathsep+self.env.get('PATH','')
        shutil.copyfile(OLD_STREAM,self.streaming)
        shutil.copyfile(HF24,self.helper)
    def runit(self,*args,expect=0):
        p=subprocess.run(['bash',str(self.script),*args],capture_output=True,text=True,env=self.env,timeout=30)
        if expect == 0:self.assertEqual(p.returncode,0,p.stdout+'\n'+p.stderr)
        else:self.assertNotEqual(p.returncode,0,p.stdout+'\n'+p.stderr)
        return p.stdout+'\n'+p.stderr
    def test_hf24_transition_exact(self):
        self.assertEqual(digest(HF24),'375d292045b1436b0260c9f9922c88e785e54eb8f06772e2e64e13b0465051f5')
        self.assertEqual(digest(HF25),'1dab01393dec1fcbbbaa0a64a1b754a874704afc3a32bf5907db9edc09d6366c')
        p=self.root/'patched';p.mkdir();shutil.copyfile(HF24,p/'aim-os-node-helper-v05')
        subprocess.run(['patch','--batch','--forward','--fuzz=0','--silent','-d',str(p),'-i',str(PKG/'patches/hf24-to-hf25-helper.patch')],check=True)
        self.assertEqual(digest(p/'aim-os-node-helper-v05'),digest(HF25))
    def test_coordinator_hf24_check_apply_and_rollback(self):
        before=digest(self.helper)
        out=self.runit('--check','--coordinator')
        self.assertIn('exact HF24 helper safely transitions',out)
        self.assertEqual(digest(self.helper),before)
        self.assertFalse(self.backs.exists())
        self.runit('--apply','--coordinator')
        self.assertEqual(digest(self.streaming),digest(NEW_STREAM))
        self.assertEqual(digest(self.helper),digest(HF26))
        backs=list(self.backs.iterdir());self.assertEqual(len(backs),1)
        self.runit('--check','--coordinator')
        out=self.runit('--apply','--coordinator');self.assertIn('already installed',out)
        self.assertEqual(len(list(self.backs.iterdir())),1)
        self.runit('--rollback',str(backs[0]),'--coordinator')
        self.assertEqual(digest(self.helper),before)
        self.assertEqual(digest(self.streaming),digest(OLD_STREAM))
    def test_coordinator_hf25(self):
        shutil.copyfile(HF25,self.helper)
        self.runit('--check','--coordinator')
        self.runit('--apply','--coordinator')
        self.assertEqual(digest(self.helper),digest(HF26))
        backup=next(self.backs.iterdir())
        self.runit('--rollback',str(backup),'--coordinator')
        self.assertEqual(digest(self.helper),digest(HF25))
    def test_partial_hf26_stream_old_helper(self):
        shutil.copyfile(NEW_STREAM,self.streaming)
        self.runit('--apply','--coordinator')
        self.assertEqual(digest(self.helper),digest(HF26))
        self.assertEqual(digest(self.streaming),digest(NEW_STREAM))
    def test_partial_old_stream_new_helper(self):
        shutil.copyfile(HF26,self.helper)
        self.runit('--apply','--coordinator')
        self.assertEqual(digest(self.helper),digest(HF26))
        self.assertEqual(digest(self.streaming),digest(NEW_STREAM))
    def test_worker(self):
        self.helper.unlink()
        self.runit('--check','--worker')
        self.runit('--apply','--worker')
        self.assertEqual(digest(self.streaming),digest(NEW_STREAM))
        backup=next(self.backs.iterdir())
        self.runit('--rollback',str(backup),'--worker')
        self.assertEqual(digest(self.streaming),digest(OLD_STREAM))
    def test_failed_restart_restores_original_hf24(self):
        marker=self.root/'restart-failed-once'
        script=(
            '#!/bin/sh\n'
            'case "$1" in\n'
            '  is-active) exit 0;;\n'
            '  restart) if [ ! -f '+str(marker)+' ]; then touch '+str(marker)+'; exit 1; fi; exit 0;;\n'
            'esac\n'
            'exit 1\n'
        )
        (self.fakebin/'systemctl').write_text(script)
        self.runit('--apply','--coordinator',expect=1)
        self.assertEqual(digest(self.helper),digest(HF24))
        self.assertEqual(digest(self.streaming),digest(OLD_STREAM))
    def test_cross_role_rollback_refused(self):
        self.runit('--apply','--coordinator')
        backup=next(self.backs.iterdir())
        before=digest(self.streaming)
        self.runit('--rollback',str(backup),'--worker',expect=1)
        self.assertEqual(digest(self.streaming),before)
    def test_unknown_helper_rejected(self):
        self.helper.write_text('print(1)\n')
        before=digest(self.helper)
        self.runit('--check','--coordinator',expect=1)
        self.runit('--apply','--coordinator',expect=1)
        self.assertEqual(digest(self.helper),before)
        self.assertFalse(self.backs.exists())
    def test_unknown_stream_rejected(self):
        self.streaming.write_text('print(1)\n')
        self.runit('--apply','--coordinator',expect=1)
        self.assertEqual(digest(self.helper),digest(HF24))
    def test_corrupted_hf25_patch_rejected(self):
        path=self.package/'patches/hf24-to-hf25-helper.patch'
        path.write_text(path.read_text()+'\n#changed\n')
        self.runit('--check','--coordinator',expect=1)
        self.assertEqual(digest(self.helper),digest(HF24))
    def test_corrupted_hf26_payload_rejected(self):
        path=self.package/'bin/aim-os-node-helper-v05'
        path.write_bytes(path.read_bytes()+b'\n# changed\n')
        self.runit('--check','--coordinator',expect=1)
    def test_rollback_refuses_modified_current(self):
        self.runit('--apply','--coordinator')
        backup=next(self.backs.iterdir())
        self.helper.write_bytes(b'unrecognized external modification')
        self.runit('--rollback',str(backup),'--coordinator',expect=1)
        self.assertEqual(self.helper.read_bytes(),b'unrecognized external modification')

if __name__=='__main__':unittest.main(verbosity=2)
