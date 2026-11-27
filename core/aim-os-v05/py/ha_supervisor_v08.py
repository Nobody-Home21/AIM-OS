#!/usr/bin/env python3
from __future__ import annotations
import json, os, ssl, subprocess, time, urllib.error, urllib.request
from pathlib import Path

ENV=Path('/etc/aim-mesh/aim.env');HELPER='/usr/local/sbin/aim-os-node-helper-v05'

def env():
    out={}
    try:
        for raw in ENV.read_text().splitlines():
            if '=' in raw and not raw.lstrip().startswith('#'):
                k,v=raw.split('=',1);out[k.strip()]=v.strip().strip('"').strip("'")
    except Exception:pass
    return out

def yes(v):return str(v or '').lower() in {'1','true','yes','on'}

def get(url,timeout=3,ctx=None,headers=None):
    req=urllib.request.Request(url,headers=headers or {})
    with urllib.request.urlopen(req,timeout=timeout,context=ctx) as r:return json.loads(r.read().decode())

def post(url,payload=None,timeout=5,ctx=None,headers=None):
    raw=json.dumps(payload or {}).encode();req=urllib.request.Request(url,data=raw,headers={'Content-Type':'application/json',**(headers or {})},method='POST')
    with urllib.request.urlopen(req,timeout=timeout,context=ctx) as r:return json.loads(r.read().decode())

def local_agent(e):
    ca=Path('/var/lib/aim-mesh/fabric/cluster-ca.crt');cert=Path('/var/lib/aim-mesh/fabric/device.crt');key=Path('/var/lib/aim-mesh/fabric/device-ed25519.pem')
    ctx=None;scheme='http'
    if ca.is_file() and cert.is_file() and key.is_file():
        ctx=ssl.create_default_context(cafile=str(ca));ctx.load_cert_chain(str(cert),str(key));scheme='https'
    return f'{scheme}://127.0.0.1:{int(e.get("AIM_AGENT_PORT") or 7811)}',ctx

def main():
    down_since=None
    while True:
        e=env();role=e.get('AIM_OS_ROLE','');mode=e.get('AIM_OS_MODE','');enabled=yes(e.get('AIM_HA_AUTO_FAILOVER'))
        from role_policy_v59 import load
        if load() or role!='worker' or mode!='cluster' or not enabled:
            down_since=None;time.sleep(5);continue
        coord=(e.get('AIM_COORDINATOR_URL') or '').rstrip('/')
        healthy=False
        if coord:
            try:
                with urllib.request.urlopen(coord+'/health',timeout=3) as r:healthy=r.status<500
            except Exception:healthy=False
        if healthy:
            down_since=None;time.sleep(3);continue
        if down_since is None:down_since=time.time()
        grace=max(10,int(e.get('AIM_HA_FAILOVER_GRACE_SECONDS') or 20))
        if time.time()-down_since<grace:time.sleep(2);continue
        if yes(e.get('AIM_HA_REQUIRE_REPLICA','1')) and not Path('/var/lib/aim-mesh/ha-replica-v15.json').is_file():
            time.sleep(5);continue
        try:
            base,ctx=local_agent(e);headers={'Authorization':'Bearer '+e.get('AIM_CLUSTER_KEY','')}
            status=get(base+'/aim/v15/ha/status',ctx=ctx,headers=headers)
            if float(status.get('leader_lease_expires') or 0)>time.time():time.sleep(2);continue
            result=post(base+'/aim/v15/ha/election/start',ctx=ctx,headers=headers)
            if result.get('elected'):
                p=subprocess.run([HELPER,'unit','promote-ha'],capture_output=True,text=True,timeout=120)
                if p.returncode==0:return
        except Exception:pass
        time.sleep(5)
if __name__=='__main__':main()
