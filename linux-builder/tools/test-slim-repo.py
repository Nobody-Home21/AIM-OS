#!/usr/bin/env python3
"""Real .deb metadata/index/cache tests; resolver input is supplied offline."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

TOOLS=Path(__file__).resolve().parent


@unittest.skipUnless(os.geteuid()==0 and shutil.which('dpkg-deb') and shutil.which('dpkg-scanpackages'), 'Needs root and Debian package tools')
class SlimRepository(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='aim slim storage ');self.addCleanup(self.temp.cleanup)
        self.base=Path(self.temp.name);self.tools=self.base/'tools';self.tools.mkdir()
        for name in ('build-slim-repo.sh','build_storage.py','headless_policy.py'):
            shutil.copy2(TOOLS/name,self.tools/name)
        self.fixture=self.base/'fixtures';self.fixture.mkdir()
        for name,depends in [('aim-test-lib',''),('aim-test-app','aim-test-lib (= 1.0)')]:
            pkg=self.base/name;(pkg/'DEBIAN').mkdir(parents=True)
            (pkg/'DEBIAN/control').write_text(f'Package: {name}\nVersion: 1.0\nArchitecture: all\nMaintainer: Test <test@example.test>\nDescription: storage regression\n'+(f'Depends: {depends}\n' if depends else ''))
            post=pkg/'DEBIAN/postinst';post.write_text('#!/bin/sh\ntouch "$AIM_TEST_MAINTAINER_MARKER"\n');post.chmod(0o755)
            subprocess.run(['dpkg-deb','--build',str(pkg),str(self.fixture/(name+'_1.0_all.deb'))],check=True,stdout=subprocess.DEVNULL)
        self.manifest=self.base/'packages.txt';self.manifest.write_text('aim-test-app\n')
        self.output=self.base/'output';self.cache=self.base/'cache';self.work=self.base/'disk-work'
        (self.tools/'download_slim_packages.py').write_text('''import argparse,os,shutil
from pathlib import Path
p=argparse.ArgumentParser()
for n in ('root','suite','mirror','output','cache'):p.add_argument('--'+n)
p.add_argument('packages',nargs='+');a=p.parse_args()
counter=Path(os.environ['AIM_TEST_COUNTER']);counter.write_text(counter.read_text()+'x' if counter.exists() else 'x')
if os.environ.get('AIM_TEST_FAIL'):raise SystemExit(25)
r=Path(a.root)/'archives';r.mkdir(parents=True)
for f in Path(os.environ['AIM_TEST_FIXTURES']).glob('*.deb'):shutil.copy2(f,r/f.name)
''')
        self.env={**os.environ,'AIM_BUILD_WORK_BASE':str(self.work),'AIM_TEST_FIXTURES':str(self.fixture),'AIM_TEST_COUNTER':str(self.base/'counter'),'AIM_TEST_MAINTAINER_MARKER':str(self.base/'maintainer-ran'),'PYTHONDONTWRITEBYTECODE':'1'}

    def run_repo(self,extra_env=None):
        return subprocess.run(['bash',str(self.tools/'build-slim-repo.sh'),'--suite','trixie','--output',str(self.output),'--cache-dir',str(self.cache),'--packages',str(self.manifest)],env={**self.env,**(extra_env or {})},capture_output=True,text=True,timeout=30)

    def test_repository_includes_dependency_metadata_checksums_and_cache(self):
        result=self.run_repo();self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertEqual(len(list(self.output.glob('*.deb'))),2)
        data=json.loads((self.output/'repo-info.json').read_text())
        self.assertEqual(data['deb_count'],2)
        self.assertEqual({p['package'] for p in data['resolved_packages']},{'aim-test-lib','aim-test-app'})
        self.assertFalse((self.base/'maintainer-ran').exists())
        self.assertEqual(list(self.work.iterdir()),[])
        subprocess.run(['sha256sum','-c','SHA256SUMS'],cwd=self.output,stdout=subprocess.DEVNULL,check=True)
        second=self.run_repo();self.assertEqual(second.returncode,0,second.stderr)
        self.assertEqual((self.base/'counter').read_text(),'x')

    def test_resolution_failure_does_not_publish_cache_and_cleans_workspace(self):
        result=self.run_repo({'AIM_TEST_FAIL':'1'})
        self.assertEqual(result.returncode,25,result.stderr)
        self.assertFalse(list(self.cache.glob('*.tar.gz')))
        self.assertEqual(list(self.work.iterdir()),[])
        self.assertIn('[AIM storage]',result.stderr)

    def test_prohibited_archive_blocks_repository_publication(self):
        pkg=self.base/'prohibited';(pkg/'DEBIAN').mkdir(parents=True)
        (pkg/'DEBIAN/control').write_text('Package: xserver-xorg-core\nVersion: 1.0\nArchitecture: all\nMaintainer: Test <test@example.test>\nDescription: prohibited test fixture\n')
        subprocess.run(['dpkg-deb','--build',str(pkg),str(self.fixture/'xserver-xorg-core_1.0_all.deb')],check=True,stdout=subprocess.DEVNULL)
        result=self.run_repo()
        self.assertNotEqual(result.returncode,0)
        self.assertIn('xserver-xorg-core',result.stderr)
        self.assertFalse((self.output/'Packages.gz').exists())
        self.assertFalse(list(self.cache.glob('*.tar.gz')))

    def test_corrupt_cached_payload_is_rebuilt(self):
        result=self.run_repo();self.assertEqual(result.returncode,0,result.stderr)
        # Create a cache whose archive passes tar extraction but fails payload hashes.
        deb=next(self.output.glob('*.deb'));deb.write_bytes(b'corrupt')
        archive=next(self.cache.glob('*.tar.gz'))
        subprocess.run(['tar','-czf',str(archive),'-C',str(self.output),'.'],check=True)
        result=self.run_repo();self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertEqual((self.base/'counter').read_text(),'xx')


if __name__=='__main__':unittest.main(verbosity=2)
