#!/usr/bin/env python3
import importlib.util,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
spec=importlib.util.spec_from_file_location('publish',Path(__file__).with_name('publish-iso.py'));module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)

class PublicationTest(unittest.TestCase):
 def prepare(self,base):
  stage=base/'stage';stage.mkdir();src=stage/'image.iso';dst=base/'image.iso'
  for suffix,value in [('',b'new-iso'),('.sha256',b'new-hash'),('.manifest.json',b'{"output_iso":{"path":"staged"}}')]:
   Path(str(src)+suffix).write_bytes(value);Path(str(dst)+suffix).write_bytes(b'previous'+suffix.encode())
  return src,dst
 def test_success_commits_last_manifest_and_rewrites_path(self):
  with tempfile.TemporaryDirectory() as tmp:
   src,dst=self.prepare(Path(tmp));module.publish(src,dst)
   self.assertEqual(dst.read_bytes(),b'new-iso')
   self.assertEqual(json.loads(Path(str(dst)+'.manifest.json').read_text())['output_iso']['path'],str(dst))
 def test_rename_failure_restores_entire_previous_bundle(self):
  with tempfile.TemporaryDirectory() as tmp:
   src,dst=self.prepare(Path(tmp));original=module.os.replace;count=0
   def fail_once(a,b):
    nonlocal count
    count+=1
    if count==5:raise PermissionError('publication target locked')
    return original(a,b)
   with patch.object(module.os,'replace',side_effect=fail_once):
    with self.assertRaises(PermissionError):module.publish(src,dst)
   for suffix in ('','.sha256','.manifest.json'):
    self.assertEqual(Path(str(dst)+suffix).read_bytes(),b'previous'+suffix.encode())
   self.assertTrue(src.exists())
 def test_incomplete_stage_keeps_old_iso(self):
  with tempfile.TemporaryDirectory() as tmp:
   src,dst=self.prepare(Path(tmp));Path(str(src)+'.sha256').unlink()
   with self.assertRaises(ValueError):module.publish(src,dst)
   self.assertEqual(dst.read_bytes(),b'previous')
if __name__=='__main__':unittest.main(verbosity=2)
