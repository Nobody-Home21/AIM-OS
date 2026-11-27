"""Exercise installed shell readiness with a real stalled HTTP peer."""
from pathlib import Path
import os, socket, subprocess, threading, time
ROOT=Path(__file__).resolve().parents[1]
def test_readiness_has_wall_deadline_and_bypasses_proxy():
    source=(ROOT/'installers/linux/Install-AIMOS-0.8-Linux.sh').read_text()
    function=source[source.index('wait_http(){'):source.index('\nconfigure_firewall')]
    listener=socket.socket();listener.bind(('127.0.0.1',0));listener.listen();port=listener.getsockname()[1]
    done=threading.Event();peers=[]
    def stall():
        listener.settimeout(.2)
        while not done.is_set():
            try:peer,_=listener.accept();peers.append(peer)
            except socket.timeout:continue
            except OSError:break
    worker=threading.Thread(target=stall,daemon=True);worker.start()
    started=time.monotonic()
    try:
        p=subprocess.run(['bash','-c',function+f'\nwait_http http://127.0.0.1:{port}/control'],env={**os.environ,'AIM_HTTP_READY_TIMEOUT':'1','http_proxy':'http://127.0.0.1:1','HTTP_PROXY':'http://127.0.0.1:1','ALL_PROXY':'http://127.0.0.1:1','no_proxy':'','NO_PROXY':''},timeout=7)
        assert p.returncode==1
        assert len(peers)>0, 'Local health probe incorrectly used an external proxy'
        assert time.monotonic()-started<6
    finally:
        done.set();listener.close();worker.join(1)
        for peer in peers:peer.close()
def test_readiness_rejects_invalid_timeout():
    source=(ROOT/'installers/linux/Install-AIMOS-0.8-Linux.sh').read_text();function=source[source.index('wait_http(){'):source.index('\nconfigure_firewall')]
    p=subprocess.run(['bash','-c',function+'\nwait_http http://127.0.0.1:1/control'],env={**os.environ,'AIM_HTTP_READY_TIMEOUT':'bad'},timeout=2)
    assert p.returncode==2

def test_all_install_and_repair_fingerprints_match_sealed_core():
    import hashlib,re
    helper=hashlib.sha256((ROOT/'core/aim-os-v05/bin/aim-os-node-helper-v05').read_bytes()).hexdigest()
    patcher=hashlib.sha256((ROOT/'core/aim-os-v05/patch-aim-mesh-v05.py').read_bytes()).hexdigest()
    for file in ['installers/linux/Install-AIMOS-0.8-Linux.sh','installers/linux/Repair-AIMOS-0.8-Linux.sh','installers/windows-vm/provision-windows-vm.sh']:
        source=(ROOT/file).read_text()
        archive=ROOT/('installers/windows-vm/payload/aim-os-shared-core-v08.zip' if 'windows-vm' in file else 'installers/linux/payload/aim-os-shared-core-v08.tar.gz')
        for key,value in [('EXPECTED_SHARED_CORE_SHA256',hashlib.sha256(archive.read_bytes()).hexdigest()),('EXPECTED_HELPER_SHA256',helper),('EXPECTED_PATCHER_SHA256',patcher)]:
            assert re.search(key+r'="([a-f0-9]{64})"',source)[1]==value,file+': '+key
