#!/usr/bin/env python3
"""Exercise the actual installer role hook with a simulated d-i frontend."""
import os,subprocess,tempfile,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
class RoleSelection(unittest.TestCase):
 def run_hook(self,choice='Choose on first boot',cmdline=''):
  with tempfile.TemporaryDirectory(prefix='aim-role-installer-') as raw:
   root=Path(raw);state=root/'state';binary=root/'bin';binary.mkdir()
   (root/'cmdline').write_text(cmdline)
   (root/'templates').write_text((ROOT/'installer/role.templates').read_text())
   conf=root/'confmodule';conf.write_text('db_input(){ return 0; }\ndb_go(){ return 0; }\ndb_get(){ RET="$AIM_TEST_CHOICE"; }\n')
   loader=binary/'debconf-loadtemplate'
   loader.write_text('#!/bin/sh\n[ "$1" = aim-os ] || exit 3\n[ -f "$2" ] || exit 4\nprintf "%s\\n" "$1" > "$AIM_TEST_LOADED"\n');loader.chmod(0o755)
   script=(ROOT/'installer/select-role.sh').read_text().replace('/proc/cmdline',str(root/'cmdline')).replace('/var/lib/aimos-installer',str(state)).replace('/usr/share/debconf/confmodule',str(conf)).replace('/cdrom/aimos/installer/role.templates',str(root/'templates'))
   hook=root/'hook.sh';hook.write_text(script)
   env={**os.environ,'PATH':str(binary)+':'+os.environ['PATH'],'AIM_TEST_CHOICE':choice,'AIM_TEST_LOADED':str(root/'loaded')}
   result=subprocess.run(['sh',str(hook)],env=env,capture_output=True,text=True)
   self.assertEqual(result.returncode,0,result.stderr)
   return (state/'node-role').read_text().strip(),(root/'loaded').exists()
 def test_orchestrator_choice_registers_template_and_persists_role(self):self.assertEqual(self.run_hook('Orchestrator (Master)'),('orchestrator',True))
 def test_collaborator_choice_is_cli_role(self):self.assertEqual(self.run_hook('Collaborator (Worker)'),('collaborator',True))
 def test_deferred_choice_remains_unconfigured(self):self.assertEqual(self.run_hook(),('unconfigured',True))
 def test_kernel_seed_skips_interactive_frontend(self):self.assertEqual(self.run_hook(cmdline='quiet aim_node_role=collaborator'),('collaborator',False))
if __name__=='__main__':unittest.main(verbosity=2)
