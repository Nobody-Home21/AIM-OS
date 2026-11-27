"""Enforce one-time administrator setup on the server, including native Mesh APIs."""
from __future__ import annotations
from fastapi import Request
from fastapi.responses import JSONResponse
SETUP_PATHS=frozenset({'/aim/v53/bootstrap/verify','/aim/v53/bootstrap/complete'})

def install_bootstrap_guard(app):
    if getattr(app.state,'bootstrap_guard_v64',False):return
    app.state.bootstrap_guard_v64=True
    @app.middleware('http')
    async def temporary_key_boundary(request:Request,call_next):
        authorization=request.headers.get('authorization','')
        if authorization.startswith('Bearer aim-bootstrap-') and not (
            request.method=='POST' and request.url.path in SETUP_PATHS
        ):
            # The root helper authenticates setup and atomically retires the key.
            # No filesystem probe or unavailable helper can turn this into admin access.
            return JSONResponse({'detail':'Replace the temporary administrator key through first-run setup before using management APIs'},status_code=403,headers={'Cache-Control':'no-store'})
        return await call_next(request)
