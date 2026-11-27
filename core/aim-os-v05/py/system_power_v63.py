"""Explicit administrative restart/poweroff; no power operation runs during installation."""
from __future__ import annotations
import fcntl,json,os,subprocess,time
from pathlib import Path
UNIT='aim-os-power-transition'
FIRSTBOOT_LOCK=Path('/run/aim-os-firstboot.lock')

def schedule(action,run,busy=lambda:False):
    if os.geteuid()!=0:raise PermissionError('Power control requires the privileged root helper')
    if action not in {'restart','shutdown'}:raise ValueError('Choose restart or shutdown')
    if busy():raise ValueError('Active workloads must finish or be drained before power control')
    fd=os.open(FIRSTBOOT_LOCK,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'a') as firstboot:
        try:fcntl.flock(firstboot,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise ValueError('Initial installation or another power request is still in progress')
        if busy():raise ValueError('Active workloads must finish or be drained before power control')
        for suffix in ('.timer','.service'):
            if subprocess.run(['systemctl','is-active','--quiet',UNIT+suffix],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0:
                raise ValueError('A power transition is already pending')
        verb='reboot' if action=='restart' else 'poweroff'
        run(['systemd-run','--unit='+UNIT,'--on-active=8s','--timer-property=AccuracySec=1s','/usr/bin/systemctl',verb])
    return {'accepted':True,'action':action,'scope':'this-node','delay_seconds':8,'scheduled_at':time.time()}

def install_api(app,require_admin):
    if getattr(app.state,'aim_power_v63_installed',False):return
    app.state.aim_power_v63_installed=True
    from fastapi import HTTPException,Request
    # Resolve Request globally for FastAPI with postponed annotations.
    globals()['Request']=Request
    @app.post('/aim/v63/system/power/{action}',status_code=202)
    async def power(action:str,request:Request):
        require_admin(app,request)
        if action not in {'restart','shutdown'}:raise HTTPException(400,'Unsupported power action')
        try:body=await request.json()
        except (ValueError,UnicodeError):raise HTTPException(400,'Power confirmation must be JSON')
        if not isinstance(body,dict) or body.get('confirmation')!=action.upper():raise HTTPException(400,'Explicit power confirmation is required')
        central=app.state.central_services_v05
        if any(j.get('state') in {'queued','running'} for j in central.jobs.list()):raise HTTPException(409,'Wait for active installation, model or maintenance jobs to finish')
        import asyncio
        from .privileged_client_v14 import run_helper
        try:result=await asyncio.to_thread(run_helper,['system','power-'+action],timeout=20)
        except (RuntimeError,OSError) as exc:raise HTTPException(503,str(exc))
        if result.returncode:raise HTTPException(409,(result.stdout+result.stderr)[-1000:] or 'Power request was not accepted')
        try:return json.loads(result.stdout.strip().splitlines()[-1])
        except (ValueError,IndexError):raise HTTPException(502,'Invalid power helper response')
