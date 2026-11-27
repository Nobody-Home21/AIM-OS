#!/usr/bin/env python3
"""Execute late-stage banner/credential staging, without touching the host OS."""
from pathlib import Path
import os,shlex,stat,subprocess,tempfile,unittest
ROOT=Path(__file__).resolve().parents[1]
class Startup(unittest.TestCase):
    def stage(self,role,existing=False):
        source=(ROOT/'installer/late.sh').read_text()
        start=source.index('mkdir -p "$TARGET/etc/issue.d"')
        end=source.index('mkdir -p "$TARGET/opt/aim-os/bootstrap/runtime"',start)
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);(root/'role').write_text(role)
            if existing:
                key=root/'target/var/lib/aim-os/bootstrap-admin.key';key.parent.mkdir(parents=True)
                key.write_text('aim-bootstrap-'+'a'*32+'\n');key.chmod(0o600)
            script='set -eu\numask 022\nTARGET='+shlex.quote(td+'/target')+'\nfatal(){ echo "$*" >&2;exit 1; }\n'
            script+=source[start:end].replace('/var/lib/aimos-installer/node-role',td+'/role')
            # Run the real public directory staging statement following bootstrap.
            begin=source.index('mkdir -p "$TARGET/etc/aim-os"')
            finish=source.index("cat > \"$TARGET/etc/profile.d",begin)
            script+=source[begin:finish]+'\nprintf test > "$TARGET/etc/aim-os/node.json"\n'
            p=subprocess.run(['sh','-c',script],capture_output=True,text=True)
            self.assertEqual(p.returncode,0,p.stderr)
            config=root/'target/etc/aim-os'
            self.assertEqual(stat.S_IMODE(config.stat().st_mode),0o755)
            self.assertEqual(stat.S_IMODE((config/'node.json').stat().st_mode),0o644)
            banner=root/'target/etc/issue.d/90-aim-os-admin-bootstrap.issue'
            if role=='orchestrator':
                self.assertIn('http://\\4:7800/control',banner.read_text())
                self.assertNotIn('http:\\4',banner.read_text())
                key=root/'target/var/lib/aim-os/bootstrap-admin.key'
                self.assertEqual(stat.S_IMODE(key.stat().st_mode),0o600)
            else:self.assertFalse(banner.exists())
    def test_fresh_orchestrator(self):self.stage('orchestrator')
    def test_existing_key_orchestrator(self):self.stage('orchestrator',True)
    def test_collaborator(self):self.stage('collaborator')
    def repair(self,role,diagnose=False):
        repair=ROOT.parent/'repairs/Repair-AIMOS-HF12-Web.sh'
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            for name in ['etc/aim-os','etc/issue.d','var/log','run','bin']:(root/name).mkdir(parents=True,exist_ok=True)
            config=root/'etc/aim-os';config.chmod(0o700)
            (config/'node.json').write_text(__import__('json').dumps({'role':role}))
            banner=root/'etc/issue.d/90-aim-os-admin-bootstrap.issue';banner.write_text('Control: http:\\4:7800/control\n')
            commands=root/'commands'
            for command in ['systemctl','curl','ss','journalctl','hostname']:
                f=root/'bin'/command
                f.write_text('#!/bin/sh\nprintf \'%s\\n\' "'+command+' $*" >> '+shlex.quote(str(commands))+'\nexit 0\n');f.chmod(0o755)
            source=repair.read_text().replace('/etc/',td+'/etc/').replace('/var/',td+'/var/').replace('/run/',td+'/run/')
            # All paths/commands are private fixtures; emulate only the root entry gate.
            source=source.replace('[[ ${EUID:-$(id -u)} == 0 ]]', 'true')
            p=subprocess.run(['bash','-s','--','--diagnose' if diagnose else '--repair'],input=source,env={**os.environ,'PATH':str(root/'bin')+':'+os.environ['PATH']},capture_output=True,text=True,timeout=8)
            self.assertEqual(p.returncode,0,p.stderr)
            calls=commands.read_text()
            self.assertEqual('restart --no-block aim-mesh-coordinator.service' in calls,role=='orchestrator' and not diagnose)
            self.assertEqual(stat.S_IMODE(config.stat().st_mode),0o700 if diagnose else 0o755)
            self.assertEqual('http://\\4' in banner.read_text(),not diagnose)
            for log in (root/'var/log').glob('*.log'):self.assertEqual(stat.S_IMODE(log.stat().st_mode),0o600)
    def test_existing_orchestrator_repair(self):self.repair('orchestrator')
    def test_existing_collaborator_stays_cli_only(self):self.repair('collaborator')
    def test_diagnostic_mode_does_not_change_permissions(self):self.repair('orchestrator',True)
    def test_optional_baseline_is_deferred_only_after_trust(self):
        self.assertIn('openssh-server',(ROOT/'packages/slim-core.txt').read_text())
        s=(ROOT/'installer/install-slim-base.sh').read_text()
        self.assertLess(s.index('CA certificate bundle contains too few'),s.index('= --critical-only'))
        self.assertLess(s.index('= --critical-only'),s.index('install_group management 0'))
        first=(ROOT/'installer/aim-os-firstboot.sh').read_text()
        self.assertIn('"$LOCAL_INSTALLER" / /opt/aim-os/bootstrap --critical-only',first)
        self.assertIn('installing-local-network-recovery-baseline',first)
if __name__=='__main__':unittest.main(verbosity=2)
